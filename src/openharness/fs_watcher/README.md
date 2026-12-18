# openharness.fs_watcher

一个独立的**文件系统变化监控**库（不属于 OpenHarness 源码，单独一个包）。

设计直接对照 OpenAI Codex 的 `codex-rs/file-watcher`：

| Codex（Rust） | fs_watcher（Python） |
|---|---|
| `FileWatcher`（notify 的 `RecommendedWatcher`） | `FileWatcher`（底层 `watchfiles`） |
| `FileWatcherSubscriber` + `register_paths()` → `WatchRegistration`（Drop 时反注册） | 同名同语义（`WatchRegistration.close()` / context manager） |
| `WatchReceiver`（每个订阅者一个） | `WatchReceiver`（`recv()` / `try_recv()` / 迭代） |
| `ThrottledWatchReceiver`（两次发出至少间隔 interval） | `ThrottledWatchReceiver(rx, interval=1.0)` |
| `DebouncedWatchReceiver`（固定窗口合并） | `DebouncedWatchReceiver(rx, interval=0.3)` |
| `WatchPath{path, recursive}`、`dedupe_watched_paths` | `WatchPath`、`_dedupe_watch_paths` |
| `actual_watch_path`（目标不存在 → 祖先目录非递归兜底） | `_actual_watch_path`（同） |
| `CancellationToken` 关停 | `FileWatcher.close()`（daemon 线程 + `stop_event`） |

## 底层：watchfiles

- **Linux** → inotify；**macOS** → FSEvents；**Windows** → ReadDirectoryChangesW
  （都是内核主动上报，不是轮询）。不可用时由 notify 自己退回轮询
  （`poll_delay_ms`，默认 300ms）。
- `watchfiles>=0.20.0` 已在 OpenHarness 的依赖里；本库在 `pyproject.toml` 的
  （它现在位于 `src/openharness/fs_watcher/`，是 OpenHarness 包内的独立模块）

## 用法

```python
from openharness.fs_watcher import FileWatcher, WatchPath

watcher = FileWatcher()                # poll_delay_ms=300
watcher.start()

sub, rx = watcher.add_subscriber()     # 一个逻辑消费方一个订阅者
sub.register_paths([WatchPath("~/.openharness/plugins", recursive=True),
                    WatchPath("~/.openharness/settings.json", recursive=False)])

for ev in rx:                          # 阻塞迭代：每批是一个 WatchEvent(paths=tuple[Path,...])
    print(ev.paths)
```

其它：

- `rx.recv(timeout=1.0)` → 超时返回 `None`
- `rx.try_recv()` → 非阻塞
- `ThrottledWatchReceiver(rx, interval=1.0)` → 节流
- `DebouncedWatchReceiver(rx, interval=0.3)` → 去抖（合并一批）
- `sub.register_paths(...)` 返回 `WatchRegistration`（可 `close()` 或 `with`；
  也可以不保存——`subscriber` 自己会持有引用）
- `sub.close()` → 反注册并移除该订阅者
- `watcher.close()` → 停线程、关掉所有接收器（幂等）
- `with FileWatcher() as w:` 也行

## 语义要点

- **目标还不存在**：watch 它最近的已存在祖先（非递归），等目标出现会把事件映射回
  请求的路径（对应 Codex 的 `actual_watch_path` / fallback）。
- **递归 / 非递归**：`WatchPath(path, recursive=False)` 只看直接子项。
- **同一路径多个订阅者**：只 watch 一次（引用计数），事件各发一份。
- **去重**：同一批里重复路径只发一次、排序后发出（`WatchEvent.paths` 是 tuple）。

## 测试

```bash
.venv/bin/python -m pytest tests/test_fs_watcher/test_watcher.py -q
```

## 已知坑（对照 OpenAI Codex 的 open issues）

- **#49881 / #63556 宽目录兜底**：缺失目标的兜底只允许往上走 `max_ancestor_levels`（默认 1，只到父目录）；
  再往上不兜底（`_actual_watch_path` 返回 `(requested, False)`，不注册 OS watch）。原因是 notify 的
  inotify watch 自带 `IN_OPEN`，兜底到 $HOME / /etc 会让主机上任何进程的 open 都唤醒 watcher。
- **#30795 软链**：watchfiles 没有 `follow_symlinks=False`。递归根之下的目录软链用 `watch_filter`
  丢掉经过软链的路径（`_path_goes_through_symlink`）；watch 根自身是软链时，`_dispatch` 也认真实路径。
  注意：Rust 侧仍会 walk 软链树（CPU 开销），事件层面只是不再上报。
- **#62471 队列溢出**：watchfiles 不暴露 rescan 信号；`FileWatcher(poll_interval=…)` 会起一个
  周期全量校对线程（`_scan_tree`），发现变化补发事件。默认关闭（0），接入时按需开。
- **#47621 inotify instance 配额**：每次重启线程都会新建 RustNotify（新 instance），
  路径集合变化时才重启。
