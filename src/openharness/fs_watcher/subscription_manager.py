"""订阅对象管理（SubscriptionManager）。

把「向文件监听层注册路径 → 收事件 → 按路径匹配 → 置位对应信号」这套
逻辑集中在一个对象里，供多个使用者共用：

- 一个 :class:`SubscriptionManager` 内部只有 **一个线程**（``for ev in rx``
  阻塞等事件），和 **N 个信号**（每个使用者各自独立）；
- 使用者 `register(paths) -> Signal`，拿到自己的信号（bool，只置位）；
- 事件来了，按每个信号注册的路径匹配，命中就把那个信号置 True；
- 使用者看自己的信号：变了 → 自己归位（置 False）→ 重新加载配置；没变 → 不动。

用法::

    from openharness.fs_watcher import FileWatcher, WatchPath
    from openharness.fs_watcher.subscription_manager import SubscriptionManager

    watcher = FileWatcher()
    manager = SubscriptionManager(watcher)
    sig = manager.register([WatchPath(plugin_dir, recursive=True)])

    if sig.value:          # 变了
        sig.reset()        # 归位
        reload_plugins()

    manager.close()

注意：这是「订阅对象管理」这条路（见 plan）；使用者也可以自己 ``add_subscriber``
自己收事件（不实现，仅预留）。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Iterable, Optional

from openharness.fs_watcher.watcher import (
    FileWatcher,
    FileWatcherSubscriber,
    WatchPath,
    WatchReceiver,
)

__all__ = ["Signal", "SubscriptionManager"]


class Signal:
    """一个使用者的变化信号（bool，只置位）。

    - ``value``：当前是否「有变化」（True = 有变化，只置位，不清理）；
    - ``reset()`` / 赋值 ``False``：使用者的归位（拿到信号后立刻归位）；
    - 加锁：set/reset/读 都安全（跨线程）。
    """

    __slots__ = ("_value", "_lock")

    def __init__(self) -> None:
        self._value = False
        self._lock = threading.Lock()

    @property
    def value(self) -> bool:
        with self._lock:
            return self._value

    @value.setter
    def value(self, new: bool) -> None:
        with self._lock:
            self._value = bool(new)

    def set(self) -> None:
        """置位（只置位：= True，不是与/或运算）。"""
        with self._lock:
            self._value = True

    def reset(self) -> None:
        """归位（= False）。"""
        with self._lock:
            self._value = False

    def __bool__(self) -> bool:
        return self.value

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"Signal(value={self.value})"


class SubscriptionManager:
    """订阅对象管理：1 个线程 + N 个独立信号。

    ``register(paths)`` 返回一个 :class:`Signal`；内部线程
    ``for ev in rx`` 阻塞等事件，收到后按每个信号的注册路径匹配（递归看
    任意层 / 非递归看直接子项），命中就把该信号置位。
    """

    def __init__(self, watcher: FileWatcher) -> None:
        self._watcher = watcher
        self._sub, self._rx = watcher.add_subscriber()
        # (Signal, WatchPath) 列表；一个信号可以注册多条路径
        self._watchers: list[tuple[Signal, WatchPath]] = []
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._closed = False

    # -- 注册 / 信号 --------------------------------------------------------
    def register(self, paths: Iterable[WatchPath]) -> Signal:
        """注册一组路径，返回该使用者的信号（独立）。"""
        watch_paths = list(paths)
        sig = Signal()
        with self._lock:
            if self._closed:
                raise RuntimeError("SubscriptionManager is closed")
            for wp in watch_paths:
                self._watchers.append((sig, wp))
        # 把路径注册进监听者（FileWatcher），这样它才会把事件分给我们。
        self._sub.register_paths(watch_paths)
        return sig

    # -- 事件循环 -----------------------------------------------------------
    def start(self) -> None:
        """启动内部线程（幂等）。"""
        with self._lock:
            if self._closed or self._thread is not None:
                return
            t = threading.Thread(
                target=self._run, name="fs-watcher-signal-subscriber", daemon=True
            )
            self._thread = t
        t.start()

    def _run(self) -> None:
        # 阻塞在这里等（recv 会 wait），事件一来就被唤醒。
        for ev in self._rx:
            self._handle_paths(ev.paths)

    def _handle_paths(self, paths: tuple[Path, ...]) -> None:
        with self._lock:
            watchers = list(self._watchers)
        for sig, wp in watchers:
            if _matches(wp, paths):
                sig.set()

    def close(self) -> None:
        """停线程、反注册、关闭订阅（幂等）。"""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            t = self._thread
            self._thread = None
        try:
            self._sub.close()
        except Exception:
            pass
        try:
            self._rx._channel.close()  # type: ignore[attr-defined]
        except Exception:
            pass
        if t is not None and t.is_alive():
            t.join(timeout=2.0)

    def __enter__(self) -> "SubscriptionManager":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _matches(watch_path: WatchPath, changed: tuple[Path, ...]) -> bool:
    """事件里的路径是否命中该 WatchPath（递归=任意层；非递归=直接子项）。"""
    base = watch_path.path
    for p in changed:
        try:
            rel = p.relative_to(base)
        except ValueError:
            continue
        if watch_path.recursive or len(rel.parts) <= 1:
            return True
    return False
