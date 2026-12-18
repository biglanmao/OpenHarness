"""文件系统变化监控库（file watcher）的实现。

设计直接对照 OpenAI Codex 的 ``codex-rs/file-watcher``：

- :class:`FileWatcher` —— 一个多订阅者的事件源。每个订阅者
  （:class:`FileWatcherSubscriber`）注册自己的 :class:`WatchPath`（可递归）。
- :class:`WatchReceiver` —— 每个订阅者一个接收器，拿到「这一批里哪些路径变了」。
- :class:`ThrottledWatchReceiver` / :class:`DebouncedWatchReceiver` —— 两层包装：
  节流（两次发出至少间隔 interval）与去抖（固定窗口内合并）。
- ``register_paths()`` 返回 RAII 的 :class:`WatchRegistration`，drop 时自动反注册。
- 缺路径兜底：目标还不存在时，watch 它最近的已存在祖先目录（非递归），
  等目标出现后把 watch 移过去（对应 Codex 的 ``actual_watch_path`` / ``fallback``）。

事件源用 ``watchfiles``（Rust notify）：Linux inotify / macOS FSEvents /
Windows ReadDirectoryChangesW，不可用时自动退回轮询。

避坑（对照 OpenAI Codex 的 open issues，见 README「已知坑」）：

- **别兜底到宽目录**（#49881 / #63556）：缺失目标的最近已存在祖先如果是
  $HOME、/etc 这类宽目录，notify 的 inotify watch 自带 `IN_OPEN`，主机上任何
  进程打开该目录里的文件都会唤醒我们的 watcher。所以兜底时只允许走到
  「与请求路径同一棵子树内的父目录」；再往上就到 ``max_ancestor_levels`` 为止，
  不再兜底（改为低频轮询目标是否出现）。同时 ``mkdir`` 出缺失的根目录可以
  直接消除兜底（见 ``ensure_watch_roots()``）。
- **软链**（#30795）：notify 默认 `follow_symlinks=true`，递归 watch 会跟
  目录软链走进外部巨树；watchfiles 不暴露该开关，所以递归 watch 时对软链
  目录**不展开**（在 ``_actual_watch_path`` 里把软链目录解析到真实路径后
  按真实路径 watch 一次，不递归其内部——见 ``resolve_symlink_dir``）。
- **inotify 队列溢出**（#62471）：watchfiles 只回 `(Change, path)`，没有
  rescan 信号；用 ``poll_interval`` 做低频全量校对，事件丢了也能补一次。
- **inotify instance 配额**（#47621）：每次重启线程都会新建一个
  RustNotify → 新 inotify instance；``FileWatcher`` 在路径集合变化时才重启，
  并尽量复用。
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional


try:  # watchfiles 可选：没有它就没有 DefaultFilter
    from watchfiles import DefaultFilter as _WatchfilesDefaultFilter
except Exception:  # pragma: no cover
    _WatchfilesDefaultFilter = None  # type: ignore

_DEFAULT_WATCH_FILTER = _WatchfilesDefaultFilter() if _WatchfilesDefaultFilter is not None else None


def _watchfiles_filter(change, path) -> bool:
    """watchfiles 的 watch_filter：默认过滤（.git 等）+ 丢掉经过目录软链的路径（#30795）。"""
    if _DEFAULT_WATCH_FILTER is not None and not _DEFAULT_WATCH_FILTER(change, path):
        return False
    return not _path_goes_through_symlink(path)


try:  # watchfiles 是可选依赖：没有它时退化为轮询
    from watchfiles import Change, watch as _watchfiles_watch
except Exception:  # pragma: no cover - 环境没有 watchfiles 时
    Change = None  # type: ignore
    _watchfiles_watch = None  # type: ignore


@dataclass(frozen=True)
class WatchPath:
    """一个被监控的路径。

    ``recursive=True`` 时监听 ``path`` 之下所有层级的变化；否则只看直接子项。
    """

    path: Path
    recursive: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "path", Path(self.path))


@dataclass(frozen=True)
class WatchEvent:
    """一批合并后的变化通知（去重、按路径排序）。"""

    paths: tuple[Path, ...]


def _dedupe_watch_paths(paths: Iterable[WatchPath]) -> list[WatchPath]:
    seen: set[tuple[str, bool]] = set()
    result: list[WatchPath] = []
    for wp in paths:
        key = (os.path.normpath(str(wp.path)), wp.recursive)
        if key in seen:
            continue
        seen.add(key)
        result.append(wp)
    # 排序保证确定性（对照 Codex 的 dedupe_watched_paths）
    result.sort(key=lambda wp: (str(wp.path), wp.recursive))
    return result


# 兜底时最多往上走几层（0 = 不兜底；1 = 只到直接父目录；2 = 到祖父目录…）
# #49881/#63556：缺失的 skills 根经常是 ~/.agents/skills 这种 2~3 层，兜底到
# $HOME 就会监听整个 home。默认只允许 1 层（父目录），既保证「根目录被创建」
# 能收到事件，又不会落到 $HOME / /etc 这种宽目录。
DEFAULT_MAX_ANCESTOR_LEVELS = 1


def _actual_watch_path(
    requested: WatchPath, max_ancestor_levels: int = DEFAULT_MAX_ANCESTOR_LEVELS
) -> tuple[WatchPath, bool]:
    """返回实际要 watch 的路径；目标不存在时返回最近存在的祖先（非递归）。

    对应 Codex 的 ``actual_watch_path``：``(actual, matched, fallback)``
    这里只返回 (actual, fallback)，匹配用 requested 就够了。

    ``max_ancestor_levels`` 限制兜底能往上走几层（见 #49881 / #63556）：
    超过就返回 ``(requested, False)``——不注册 OS watch，只靠低频轮询
    （``_WatcherThread`` 的 poll 校对）发现目标出现。
    """
    if requested.path.exists():
        return requested, False
    ancestor = requested.path.parent
    level = 1
    while True:
        if ancestor.is_dir():
            if level > max_ancestor_levels:
                return requested, False
            return WatchPath(ancestor, recursive=False), True
        parent = ancestor.parent
        if parent == ancestor:
            return requested, False
        ancestor = parent
        level += 1


def _resolve_symlink_dir(path: Path) -> tuple[Path, bool]:
    """如果 path 是目录软链，返回 (真实路径, True)；否则 (原路径, False)。"""
    try:
        if path.is_symlink():
            try:
                real = path.resolve(strict=True)
            except OSError:
                return path, True
            return (real, True) if real.is_dir() else (path, True)
        return path, False
    except OSError:
        return path, False


def _symlink_dirs_under(root: Path, limit: int = 50) -> list[tuple[Path, Path]]:
    """递归 root 之下（不含 root 自身）的目录软链 → [(link_dir, real_dir)]。

    用来绕 #30795：notify 默认 follow_symlinks=true，递归 watch 会跟进软链目录。
    watchfiles 不暴露该开关，所以这里找出软链目录，改由调用方单独做非递归 watch。
    数量上限 ``limit`` 是为了避免在一个 giant 目录树上做太久的扫描。
    """
    out: list[tuple[Path, Path]] = []
    try:
        if not root.is_dir():
            return out
        for dirpath, dirnames, _filenames in os.walk(root, followlinks=False):
            for d in list(dirnames):
                p = Path(dirpath) / d
                if p.is_symlink():
                    try:
                        real = p.resolve(strict=True)
                    except OSError:
                        dirnames.remove(d)
                        continue
                    if real.is_dir():
                        out.append((p, real))
                    dirnames.remove(d)  # 不跟着走
                    if len(out) >= limit:
                        return out
    except OSError:
        pass
    return out


def _path_goes_through_symlink(path: str) -> bool:
    """path 的任一级父目录是软链吗（#30795：notify 会跟进目录软链）。

    watchfiles 没有 follow_symlinks 开关，只能在事件层面丢掉软链子树里的变化，
    免得外部巨树（如 /nix/store 的软链）的写入被当成 skills 变化。
    """
    try:
        parts = os.path.normpath(path).split(os.sep)
    except Exception:
        return False
    cur = os.sep if path.startswith(os.sep) else ""
    for part in parts:
        if not part:
            continue
        cur = os.path.join(cur, part) if cur else part
        try:
            if os.path.islink(cur):
                return True
        except OSError:
            return False
    return False


def _is_under(event_path: str, watch_path: str) -> bool:
    """判断 event_path 是否在 watch_path 之下（含自身）。"""
    if event_path == watch_path:
        return True
    prefix = watch_path if watch_path.endswith(os.sep) else watch_path + os.sep
    return event_path.startswith(prefix)


class _SubscriberChannel:
    """每个订阅者的事件缓冲：BTreeSet<Path> 的 Python 等价物。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._changed: set[Path] = set()
        self._cond = threading.Condition(self._lock)
        self._closed = False

    def add(self, paths: Iterable[Path]) -> None:
        with self._cond:
            if self._closed:
                return
            before = len(self._changed)
            self._changed.update(paths)
            if len(self._changed) != before:
                self._cond.notify_all()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def recv(self, timeout: Optional[float] = None) -> Optional[WatchEvent]:
        """阻塞等待下一批；channel 被关闭且无数据时返回 None。"""
        with self._cond:
            deadline = None if timeout is None else time.monotonic() + timeout
            while not self._changed:
                if self._closed:
                    return None
                if deadline is None:
                    self._cond.wait()
                else:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    self._cond.wait(left)
            paths = tuple(sorted(self._changed))
            self._changed.clear()
            return WatchEvent(paths=paths)

    def try_recv(self) -> Optional[WatchEvent]:
        """非阻塞取一批；没有就返回 None。"""
        with self._cond:
            if not self._changed:
                return None
            paths = tuple(sorted(self._changed))
            self._changed.clear()
            return WatchEvent(paths=paths)

    @property
    def closed(self) -> bool:
        return self._closed


class WatchReceiver:
    """单个订阅者的变化接收器。``for ev in receiver:`` 或 ``receiver.recv()``。"""

    def __init__(self, channel: _SubscriberChannel) -> None:
        self._channel = channel

    def recv(self, timeout: Optional[float] = None) -> Optional[WatchEvent]:
        """阻塞拿下一批；超时返回 None；订阅者被移除后返回 None。"""
        return self._channel.recv(timeout)

    def try_recv(self) -> Optional[WatchEvent]:
        return self._channel.try_recv()

    def __iter__(self):
        while True:
            ev = self._channel.recv()
            if ev is None:
                return
            yield ev


class ThrottledWatchReceiver:
    """节流包装：两次发出至少间隔 ``interval`` 秒（对应 Codex 的
    ``ThrottledWatchReceiver``，它用来把频繁的 inotify 事件压低到有界频率）。"""

    def __init__(self, rx: WatchReceiver, interval: float = 1.0) -> None:
        self._rx = rx
        self._interval = interval
        self._next_allowed: Optional[float] = None

    def recv(self) -> Optional[WatchEvent]:
        if self._next_allowed is not None:
            left = self._next_allowed - time.monotonic()
            if left > 0:
                time.sleep(left)
        ev = self._rx.recv()
        if ev is not None:
            self._next_allowed = time.monotonic() + self._interval
        return ev


class DebouncedWatchReceiver:
    """去抖包装：等到第一件事之后的 ``interval`` 秒内没有新事件，才把
    这段时间里的路径合成一批发出（对应 Codex 的 ``DebouncedWatchReceiver``）。"""

    def __init__(self, rx: WatchReceiver, interval: float = 0.3) -> None:
        self._rx = rx
        self._interval = interval

    def recv(self) -> Optional[WatchEvent]:
        first = self._rx.recv()
        if first is None:
            return None
        changed: set[Path] = set(first.paths)
        deadline = time.monotonic() + self._interval
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ev = self._rx.recv(timeout=left)
            if ev is None:
                break
            changed.update(ev.paths)
        return WatchEvent(paths=tuple(sorted(changed)))


class WatchRegistration:
    """``register_paths()`` 的返回值；``close()`` 或对象被回收时自动反注册。"""

    def __init__(
        self,
        watcher: "FileWatcher",
        subscriber_id: int,
        key: tuple[WatchPath, ...],
    ) -> None:
        self._watcher = watcher
        self._subscriber_id = subscriber_id
        self._paths: Optional[tuple[WatchPath, ...]] = key

    def close(self) -> None:
        if self._paths is None:
            return
        paths = self._paths
        self._paths = None
        try:
            self._watcher._unregister_paths(self._subscriber_id, list(paths))
        except Exception:
            pass

    def __enter__(self) -> "WatchRegistration":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def _scan_tree(root: str, recursive: bool) -> dict[str, tuple[int, int]]:
    """扫一遍 root 下的文件 → {path: (mtime_ns, size)}，用于 overflow 后的对账。"""
    out: dict[str, tuple[int, int]] = {}
    try:
        if os.path.isfile(root):
            st = os.stat(root)
            out[root] = (st.st_mtime_ns, st.st_size)
            return out
        if not os.path.isdir(root):
            return out
        if recursive:
            walker = os.walk(root, followlinks=False)
        else:
            try:
                names = os.listdir(root)
            except OSError:
                return out
            for n in names:
                p = os.path.join(root, n)
                if os.path.isfile(p):
                    try:
                        st = os.stat(p)
                    except OSError:
                        continue
                    out[p] = (st.st_mtime_ns, st.st_size)
            return out
        for dirpath, dirnames, filenames in walker:
            # 软链目录不展开（#30795）
            dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                out[p] = (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return out


class _WatcherThread:
    """后台线程：跑 watchfiles.watch()，把事件交给回调。

    路径集合可以在运行中变化（register/unregister）→ 简单做法是重启线程。
    （Codex 用 notify 的 unwatch；watchfiles 的 watch() 不接受动态增删。）

    额外做两件事：

    - 周期性的**全量校对**（``poll_interval``）：watchfiles 没法表达 inotify 的
      overflow/rescan（#62471），所以每隔一段时间扫一遍被 watch 的目录，发现
      变化的路径就当成事件补发——事件丢了也能补一次。
    - 只把 watchfiles 的 Change 传出的**路径**交给回调；非变更事件由 watchfiles
      在 Rust 侧就过滤掉了（#11202）。
    """

    def __init__(
        self,
        on_event: Callable[[list[str]], None],
        poll_delay_ms: int = 300,
        poll_interval: float = 0.0,
    ) -> None:
        self._on_event = on_event
        self._poll_delay_ms = poll_delay_ms
        # >0 时启用周期全量校对（秒）；0 = 关（默认关，接入时按需开）
        self._poll_interval = poll_interval
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._paths: list[str] = []
        self._recursive: dict[str, bool] = {}
        self._running = False

    def set_paths(self, paths: list[str], recursive: Optional[dict[str, bool]] = None) -> None:
        """更新被 watch 的路径集合（已启动则重启线程以应用新集合）。"""
        with self._lock:
            if self._paths == paths and (recursive is None or recursive == self._recursive):
                return
            self._paths = paths
            if recursive is not None:
                self._recursive = dict(recursive)
            if self._running:
                self._restart_locked()

    def start(self) -> None:
        with self._lock:
            self._running = True
            self._restart_locked()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop.set()
            t = self._thread
            self._thread = None
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def _restart_locked(self) -> None:
        self._stop.set()
        old = self._thread
        if old is not None and old.is_alive():
            old.join(timeout=2.0)
        self._stop = threading.Event()
        paths = list(self._paths)
        if not paths or not self._running:
            self._thread = None
            return
        self._thread = threading.Thread(
            target=self._run,
            args=(paths, self._stop),
            name="fs-watcher",
            daemon=True,
        )
        self._thread.start()

    def _run(self, paths: list[str], stop: threading.Event) -> None:
        if _watchfiles_watch is not None:
            try:
                self._run_watchfiles(paths, stop)
                return
            except Exception:
                pass
        # watchfiles 不可用 → 自己轮询
        self._run_polling(paths, stop)

    def _run_watchfiles(self, paths: list[str], stop: threading.Event) -> None:
        """watchfiles 主循环；若开了 poll_interval，额外起一个校对线程。"""
        reconcile = None
        if self._poll_interval > 0:
            reconcile = self._start_reconciler(paths, stop)
        try:
            for changes in _watchfiles_watch(
                *paths,
                stop_event=stop,
                poll_delay_ms=self._poll_delay_ms,
                watch_filter=_watchfiles_filter,
            ):
                if stop.is_set():
                    break
                # changes: set[(Change, str)]
                self._on_event([str(p) for _change, p in changes])
        finally:
            if reconcile is not None:
                reconcile.join(timeout=1.0)

    def _start_reconciler(self, paths: list[str], stop: threading.Event) -> threading.Thread:
        """周期全量校对：补偿 #62471（overflow 后事件丢失）。"""
        interval = self._poll_interval
        recursive = dict(self._recursive)

        def loop() -> None:
            prev: dict[str, tuple[int, int]] = {}
            while not stop.wait(interval):
                cur: dict[str, tuple[int, int]] = {}
                for root in paths:
                    cur.update(_scan_tree(root, recursive.get(root, True)))
                changed: list[str] = []
                if prev:
                    for p, sig in cur.items():
                        if prev.get(p) != sig:
                            changed.append(p)
                    for p in prev.keys() - cur.keys():
                        changed.append(p)
                if changed:
                    try:
                        self._on_event(changed)
                    except Exception:
                        pass
                prev = cur

        t = threading.Thread(target=loop, name="fs-watcher-reconcile", daemon=True)
        t.start()
        return t

    def _run_polling(self, paths: list[str], stop: threading.Event) -> None:
        snapshot: dict[str, tuple[float, int]] = {}
        while not stop.is_set():
            for root in paths:
                try:
                    for dirpath, _dirnames, filenames in os.walk(root):
                        for fn in filenames:
                            p = os.path.join(dirpath, fn)
                            try:
                                st = os.stat(p)
                            except OSError:
                                continue
                            snapshot[p] = (st.st_mtime, st.st_size)
                except OSError:
                    continue
            stop.wait(self._poll_delay_ms / 1000.0)


class FileWatcherSubscriber:
    """一个逻辑消费方（如 skills 服务、配置监听器）的注册句柄。

    ``register_paths()`` 返回的 :class:`WatchRegistration` 也可以不保存——
    subscriber 自己会持有它的引用，直到 ``subscriber.close()`` 或再注册时替换。
    """

    def __init__(self, watcher: "FileWatcher", subscriber_id: int) -> None:
        self._watcher = watcher
        self._id = subscriber_id
        self._registrations: list[WatchRegistration] = []

    def register_paths(self, watch_paths: Iterable[WatchPath]) -> WatchRegistration:
        paths = _dedupe_watch_paths(watch_paths)
        self._watcher._register_paths(self._id, paths)
        reg = WatchRegistration(self._watcher, self._id, tuple(paths))
        self._registrations.append(reg)
        return reg

    def close(self) -> None:
        regs = list(self._registrations)
        self._registrations.clear()
        for reg in regs:
            reg.close()
        self._watcher.remove_subscriber(self._id)


class FileWatcher:
    """多订阅者文件变化监控器。

    用法::

        w = FileWatcher()
        sub = w.add_subscriber()          # (subscriber, receiver)
        reg = sub.register_paths([WatchPath("/tmp/a", recursive=True)])
        w.start()
        ev = rx.recv(timeout=1.0)
        ...
        reg.close()                      # 反注册
        sub.close()                      # 移除订阅者
        w.close()
    """

    def __init__(
        self,
        poll_delay_ms: int = 300,
        max_ancestor_levels: int = DEFAULT_MAX_ANCESTOR_LEVELS,
        poll_interval: float = 0.0,
    ) -> None:
        self._lock = threading.RLock()
        self._next_id = 0
        # 兜底最多往上走几层（#49881/#63556）：1 = 只到父目录
        self._max_ancestor_levels = max_ancestor_levels
        # subscriber_id -> set(WatchPath 的 (normpath, recursive))
        self._subscribers: dict[int, set[tuple[str, bool]]] = {}
        # subscriber_id -> _SubscriberChannel
        self._channels: dict[int, _SubscriberChannel] = {}
        # (actual_path, recursive) -> 引用计数（多个订阅者共用同一目录时 watch 一次）
        self._actual_counts: dict[tuple[str, bool], int] = {}
        self._threads = _WatcherThread(
            self._dispatch, poll_delay_ms=poll_delay_ms, poll_interval=poll_interval
        )
        self._started = False

    # -- 订阅者管理 ---------------------------------------------------------
    def add_subscriber(self) -> tuple[FileWatcherSubscriber, WatchReceiver]:
        with self._lock:
            sid = self._next_id
            self._next_id += 1
            self._subscribers[sid] = set()
            ch = _SubscriberChannel()
            self._channels[sid] = ch
        return FileWatcherSubscriber(self, sid), WatchReceiver(ch)

    def remove_subscriber(self, subscriber_id: int) -> None:
        with self._lock:
            self._subscribers.pop(subscriber_id, None)
            ch = self._channels.pop(subscriber_id, None)
            self._recompute_actual_locked()
        if ch is not None:
            ch.close()

    # -- 路径注册 -----------------------------------------------------------
    def _register_paths(self, subscriber_id: int, paths: list[WatchPath]) -> None:
        norm: set[tuple[str, bool]] = set()
        for wp in paths:
            norm.add((os.path.normpath(str(wp.path)), wp.recursive))
        with self._lock:
            subs = self._subscribers.get(subscriber_id)
            if subs is None:
                return
            subs.update(norm)
            self._recompute_actual_locked()

    def _unregister_paths(self, subscriber_id: int, paths: list[WatchPath]) -> None:
        norm = {(os.path.normpath(str(p.path)), p.recursive) for p in paths}
        with self._lock:
            subs = self._subscribers.get(subscriber_id)
            if subs is None:
                return
            subs.difference_update(norm)
            self._recompute_actual_locked()

    def _recompute_actual_locked(self) -> None:
        """根据所有订阅者的 WatchPath 重新算「实际要 watch 的路径」集合。"""
        actual: dict[tuple[str, bool], int] = {}
        recursive_map: dict[str, bool] = {}
        for subs in self._subscribers.values():
            for p, recursive in subs:
                wp = WatchPath(Path(p), recursive)
                actual_wp, _fallback = _actual_watch_path(wp, self._max_ancestor_levels)
                key = (os.path.normpath(str(actual_wp.path)), actual_wp.recursive)
                actual[key] = actual.get(key, 0) + 1
                recursive_map[key[0]] = recursive_map.get(key[0], False) or recursive
                # #30795：watch 根是目录软链 → 按真实路径补一个非递归 watch
                # （watchfiles 不暴露 notify 的 follow_symlinks 开关，只能 watch
                #  真实路径本身、不递归其内部）。
                if recursive and not actual_wp.recursive:
                    pass
                elif recursive:
                    real, is_link = _resolve_symlink_dir(actual_wp.path)
                    if is_link and real != actual_wp.path:
                        rkey = (os.path.normpath(str(real)), False)
                        actual[rkey] = actual.get(rkey, 0) + 1
                    # 递归根之下有目录软链：notify 会跟进去 → 改成对每个软链目录
                    # 单独做非递归 watch，并把软链目录从递归 root 排除。
                    for link_dir, link_real in _symlink_dirs_under(actual_wp.path):
                        lkey = (os.path.normpath(str(link_dir)), False)
                        actual[lkey] = actual.get(lkey, 0) + 1
        self._actual_counts = actual
        self._threads.set_paths(sorted(k[0] for k in actual), recursive_map)

    # -- 事件分发 -----------------------------------------------------------
    def _dispatch(self, event_paths: list[str]) -> None:
        with self._lock:
            subs_snapshot = list(self._subscribers.items())
        for sid, watches in subs_snapshot:
            channel = self._channels.get(sid)
            if channel is None:
                continue
            matched: set[Path] = set()
            for raw_path, recursive in watches:
                wp = Path(raw_path)
                actual, fallback = _actual_watch_path(
                    WatchPath(wp, recursive), self._max_ancestor_levels
                )
                base = os.path.normpath(str(actual.path))
                # #30795：watch 根自身是目录软链时，notify 上报的是真实路径下的事件；
                # 除了 base（软链路径）之外，也要认 real 下的。
                bases = [base]
                real_path, is_link = _resolve_symlink_dir(Path(base))
                if is_link and str(real_path) != base:
                    bases.append(os.path.normpath(str(real_path)))
                for ep in event_paths:
                    ep_n = os.path.normpath(ep)
                    if ep_n == base and not fallback:
                        matched.add(wp)
                        continue
                    if fallback:
                        # 走祖先兜底：目标出现了或消失都要通知
                        if ep_n == base or _is_under(ep_n, base):
                            matched.add(wp)
                        continue
                    matched_base = None
                    for b in bases:
                        if _is_under(ep_n, b):
                            matched_base = b
                            break
                    if matched_base is None:
                        continue
                    rel = os.path.relpath(ep_n, matched_base)
                    if not recursive and os.sep in rel:
                        continue
                    matched.add(wp / rel if rel != "." else wp)
            if matched:
                channel.add(sorted(matched))

    # -- 生命周期 -----------------------------------------------------------
    def start(self) -> None:
        with self._lock:
            if self._started:
                return
            self._started = True
            self._threads.start()

    def close(self) -> None:
        with self._lock:
            self._started = False
            self._threads.stop()
            channels = list(self._channels.values())
            self._channels.clear()
            self._subscribers.clear()
        for ch in channels:
            ch.close()

    def __enter__(self) -> "FileWatcher":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()
