#!/usr/bin/env python3
"""fs_watcher 的演示/验证程序：拉起一个文件监听，把事件打到 stdout。

用法（在 /root/OpenHarness 下）::

    .venv/bin/python -m openharness.fs_watcher.monitor            # 默认监听 ~/.openharness
    .venv/bin/python -m openharness.fs_watcher.monitor /path/a /path/b
    .venv/bin/python -m openharness.fs_watcher.monitor --json     # 每行一个 JSON

它 watch 的路径集合与将来接进 `build_runtime()` 时一致（见
docs/fs_watcher-integration-plan.md）：

- 用户 settings.json
- 用户 plugins/ 与 skills/
- 兼容 skills 目录（~/.agents/skills、~/.claude/skills）
- 项目级 plugins/ 与 skills/（以 cwd 为根）

事件会经过 ``DebouncedWatchReceiver`` 合并（去抖，默认 0.3s），
每条事件打印「改了哪些路径」。

Ctrl-C 退出。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from openharness.fs_watcher import FileWatcher, WatchPath
from openharness.fs_watcher.watcher import DebouncedWatchReceiver


def default_watch_paths(cwd: Path | None = None) -> list[WatchPath]:
    """与 build_runtime 接入时要 watch 的路径集合一致。"""
    home = Path.home()
    cfg = home / ".openharness"
    cwd = (cwd or Path.cwd()).resolve()
    return [
        WatchPath(cfg / "settings.json", recursive=False),
        WatchPath(cfg / "plugins", recursive=True),
        WatchPath(cfg / "skills", recursive=True),
        WatchPath(home / ".agents" / "skills", recursive=True),
        WatchPath(home / ".claude" / "skills", recursive=True),
        WatchPath(cwd / ".openharness" / "plugins", recursive=True),
        WatchPath(cwd / ".openharness" / "skills", recursive=True),
        WatchPath(cwd / ".agents" / "skills", recursive=True),
        WatchPath(cwd / ".claude" / "skills", recursive=True),
    ]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="fs_watcher monitor")
    ap.add_argument("paths", nargs="*", help="要 watch 的路径（默认 ~/.openharness 下的配置）")
    ap.add_argument("--json", action="store_true", help="事件以 JSON 行输出")
    ap.add_argument("--debounce", type=float, default=0.3, help="去抖窗口秒数（默认 0.3）")
    ap.add_argument("--poll-delay", type=int, default=300, help="轮询兜底间隔 ms（默认 300）")
    ap.add_argument("--cwd", default=None, help="项目根（默认当前目录）")
    args = ap.parse_args(argv)

    if args.paths:
        paths = [WatchPath(p, recursive=True) for p in args.paths]
    else:
        paths = default_watch_paths(Path(args.cwd) if args.cwd else None)

    watcher = FileWatcher(poll_delay_ms=args.poll_delay)
    sub, rx = watcher.add_subscriber()
    sub.register_paths(paths)
    watcher.start()

    print(f"[fs_watcher] watching {len(paths)} path(s):", flush=True)
    for wp in paths:
        mark = "recursive" if wp.recursive else "file"
        print(f"  - {wp.path}  ({mark})", flush=True)

    deb = DebouncedWatchReceiver(rx, interval=args.debounce)
    t0 = time.time()
    try:
        while True:
            ev = deb.recv()
            if ev is None:
                break
            if args.json:
                print(json.dumps({"t": round(time.time() - t0, 3),
                                  "paths": [str(p) for p in ev.paths]}), flush=True)
            else:
                print(f"[{time.time() - t0:8.3f}s] changed: "
                      f"{', '.join(str(p) for p in ev.paths)}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        watcher.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
