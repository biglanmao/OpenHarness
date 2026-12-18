"""fs_watcher 单测（Linux / macOS / Windows 通用，不依赖平台特性）。"""

from __future__ import annotations

import os
import time

import pytest

from openharness.fs_watcher import FileWatcher, WatchPath
from openharness.fs_watcher.watcher import (
    DebouncedWatchReceiver,
    ThrottledWatchReceiver,
    _actual_watch_path,
    _dedupe_watch_paths,
)


def _wait_for(predicate, timeout=3.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@pytest.fixture
def watcher():
    w = FileWatcher(poll_delay_ms=30)
    yield w
    w.close()


def test_dedupe_watch_paths_dedupes_and_sorts():
    a = WatchPath("/tmp/x", recursive=True)
    b = WatchPath("/tmp/x", recursive=True)
    c = WatchPath("/tmp/y", recursive=False)
    out = _dedupe_watch_paths([a, b, c])
    assert len(out) == 2
    assert str(out[0].path) == "/tmp/x"
    assert str(out[1].path) == "/tmp/y"


def test_actual_watch_path_falls_back_to_existing_ancestor(tmp_path):
    existing = tmp_path
    wp, fallback = _actual_watch_path(WatchPath(existing, recursive=True))
    assert wp.path == existing and not fallback

    # 缺失目标的直接父目录存在 → 兜底到父目录（1 层是允许的）
    missing1 = existing / "a"
    wp1, fallback1 = _actual_watch_path(WatchPath(missing1, recursive=True))
    assert fallback1 is True
    assert wp1.path == existing
    assert wp1.recursive is False


def test_actual_watch_path_refuses_wide_ancestor(tmp_path):
    """#49881/#63556：缺失目标往上超过 max_ancestor_levels 层 → 不再兜底，
    免得 watch 到 $HOME / /etc 这种宽目录（inotify mask 带 IN_OPEN）。"""
    missing = tmp_path / "a" / "b" / "c"
    wp, fallback = _actual_watch_path(WatchPath(missing, recursive=True))
    assert fallback is False
    assert wp.path == missing            # 还是请求的路径，只是不注册 OS watch
    # 放宽到 3 层就又能兜底到 tmp_path
    wp3, fallback3 = _actual_watch_path(WatchPath(missing, recursive=True), max_ancestor_levels=3)
    assert fallback3 is True and wp3.path == tmp_path


def test_recursive_watch_reports_new_file(watcher, tmp_path):
    sub, rx = watcher.add_subscriber()
    sub.register_paths([WatchPath(tmp_path, recursive=True)])
    watcher.start()
    time.sleep(0.2)

    target = tmp_path / "x.txt"
    target.write_text("hi")

    ev = rx.recv(timeout=3.0)
    assert ev is not None
    assert any(str(p) == str(target) for p in ev.paths)


def test_non_recursive_watch_ignores_nested(tmp_path):
    nested = tmp_path / "sub"
    nested.mkdir()
    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(tmp_path, recursive=False)])
        w.start()
        time.sleep(0.2)

        (nested / "deep.txt").write_text("x")
        assert rx.try_recv() is None

        top = tmp_path / "top.txt"
        top.write_text("x")
        ev = rx.recv(timeout=3.0)
        assert ev is not None
        assert any(str(p) == str(top) for p in ev.paths)
    finally:
        w.close()


def test_register_paths_keeps_subscription_without_saving_registration(watcher, tmp_path):
    """不保存 register_paths() 返回值也不会被 GC 掉（subscriber 自己持有）。"""
    sub, rx = watcher.add_subscriber()
    sub.register_paths([WatchPath(tmp_path, recursive=True)])
    watcher.start()
    time.sleep(0.2)

    (tmp_path / "y.txt").write_text("x")
    ev = rx.recv(timeout=3.0)
    assert ev is not None


def test_unregister_stops_events(watcher, tmp_path):
    sub, rx = watcher.add_subscriber()
    reg = sub.register_paths([WatchPath(tmp_path, recursive=True)])
    watcher.start()
    time.sleep(0.2)

    reg.close()
    time.sleep(0.2)

    (tmp_path / "z.txt").write_text("x")
    assert rx.recv(timeout=0.6) is None


def test_remove_subscriber_closes_receiver(watcher, tmp_path):
    sub, rx = watcher.add_subscriber()
    sub.register_paths([WatchPath(tmp_path, recursive=True)])
    watcher.start()
    time.sleep(0.2)

    watcher.remove_subscriber(sub._id)
    assert rx.recv(timeout=0.5) is None


def test_missing_target_notifies_when_created(watcher, tmp_path):
    """目标不存在 → 兜底 watch 它的父目录；父目录被创建后要通知。"""
    missing = tmp_path / "nope"
    sub, rx = watcher.add_subscriber()
    sub.register_paths([WatchPath(missing, recursive=True)])
    watcher.start()
    time.sleep(0.2)

    missing.mkdir()
    ev = rx.recv(timeout=3.0)
    assert ev is not None
    assert any("nope" in str(p) for p in ev.paths)


def test_too_deep_missing_target_is_not_watched(tmp_path):
    """#49881/#63556：缺失目标太深（兜底会落到宽目录）→ 不注册 watch，
    也不会因为上级目录里的动静收到假事件。"""
    missing = tmp_path / "x" / "y" / "z"
    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(missing, recursive=True)])
        w.start()
        time.sleep(0.2)
        (tmp_path / "unrelated.txt").write_text("noise")
        assert rx.recv(timeout=0.8) is None
    finally:
        w.close()


def test_debounce_merges_burst(tmp_path):
    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(tmp_path, recursive=True)])
        w.start()
        time.sleep(0.2)

        d = DebouncedWatchReceiver(rx, interval=0.3)
        for i in range(3):
            (tmp_path / f"f{i}.txt").write_text("x")
        ev = d.recv()
        assert ev is not None
        assert len(ev.paths) >= 1
    finally:
        w.close()


def test_throttle_rate_limits(tmp_path):
    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(tmp_path, recursive=True)])
        w.start()
        time.sleep(0.2)

        t = ThrottledWatchReceiver(rx, interval=0.5)
        (tmp_path / "a.txt").write_text("x")
        e1 = t.recv()
        assert e1 is not None
        t0 = time.monotonic()
        (tmp_path / "b.txt").write_text("x")
        e2 = t.recv()
        elapsed = time.monotonic() - t0
        assert e2 is not None
        assert elapsed >= 0.4  # 至少等到节流窗口
    finally:
        w.close()


def test_close_is_idempotent():
    w = FileWatcher(poll_delay_ms=30)
    w.start()
    w.close()
    w.close()
    assert True


def test_subscriber_close(unused_path=None):
    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.close()
        assert rx.recv(timeout=0.3) is None
    finally:
        w.close()


def test_context_manager(tmp_path):
    with FileWatcher(poll_delay_ms=30) as w:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(tmp_path, recursive=True)])
        time.sleep(0.2)
        (tmp_path / "c.txt").write_text("x")
        ev = rx.recv(timeout=3.0)
        assert ev is not None
    # 关闭后不应再收到
    assert rx.recv(timeout=0.3) is None

def test_symlink_subtree_events_are_filtered(tmp_path):
    """#30795：递归 watch 根下有目录软链 → 软链指向的外部树里的变化不应上报。"""
    import os as _os
    root = tmp_path / "root"
    root.mkdir()
    ext = tmp_path / "ext" / "a" / "b"
    ext.mkdir(parents=True)
    _os.symlink(str(tmp_path / "ext"), str(root / "link"))

    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(root, recursive=True)])
        w.start()
        time.sleep(0.3)

        (tmp_path / "ext" / "a" / "b" / "deep.txt").write_text("q")
        assert rx.recv(timeout=0.8) is None

        (root / "normal.txt").write_text("q")
        ev = rx.recv(timeout=3.0)
        assert ev is not None
        assert any("normal.txt" in str(p) for p in ev.paths)
    finally:
        w.close()

def test_watch_root_is_symlink_to_dir(tmp_path):
    """#30795 的另一面：watch 的根自身是目录软链时，真实路径里的变化也要上报。"""
    import os as _os
    tgt = tmp_path / "tgt"
    tgt.mkdir()
    link = tmp_path / "skills"
    _os.symlink(str(tgt), str(link))

    w = FileWatcher(poll_delay_ms=30)
    try:
        sub, rx = w.add_subscriber()
        sub.register_paths([WatchPath(link, recursive=True)])
        w.start()
        time.sleep(0.3)

        (tgt / "x.md").write_text("q")
        ev = rx.recv(timeout=3.0)
        assert ev is not None
        assert any("x.md" in str(p) for p in ev.paths)
    finally:
        w.close()
