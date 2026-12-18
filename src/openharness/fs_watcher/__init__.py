"""fs_watcher — 一个独立的文件系统变化监控库。

设计参考 OpenAI Codex 的 ``codex-rs/file-watcher``：

- :class:`FileWatcher` 是一个**事件源**，可注册多个 :class:`FileWatcherSubscriber`
  （每个订阅者监听自己的路径，可递归）。
- 事件先经过节流（:class:`ThrottledWatchReceiver`，默认每秒最多一次）与去抖
  （:class:`DebouncedWatchReceiver`，把同一批路径合并），再分发给订阅者。
- 订阅者用 :class:`WatchReceiver` 拿到「这一批里哪些路径变了」。

底层用 ``watchfiles``（Rust 的 notify 库）——Linux inotify / macOS FSEvents /
Windows ReadDirectoryChangesW 主动上报，不可用时自动退回轮询。

最小用法::

    from fs_watcher import FileWatcher, FileWatcherSubscriber, WatchPath

    w = FileWatcher()
    sub = w.subscribe("skills", WatchPath("/home/me/.openharness/skills", recursive=True))
    w.start()
    for path in sub:
        print("changed:", path)
"""

from __future__ import annotations

from openharness.fs_watcher.watcher import (
    FileWatcher,
    FileWatcherSubscriber,
    WatchEvent,
    WatchPath,
    WatchReceiver,
)
from openharness.fs_watcher.subscription_manager import Signal, SubscriptionManager

__all__ = [
    "FileWatcher",
    "FileWatcherSubscriber",
    "WatchEvent",
    "WatchPath",
    "WatchReceiver",
    "Signal",
    "SubscriptionManager",
]
