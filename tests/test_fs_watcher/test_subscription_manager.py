"""SubscriptionManager 单测：1 线程 + N 独立信号，路径匹配 → 置位。"""

from __future__ import annotations

import time

import pytest

from openharness.fs_watcher import FileWatcher, WatchPath
from openharness.fs_watcher.subscription_manager import Signal, SubscriptionManager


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
    w.start()
    yield w
    w.close()


def test_signal_only_set_and_reset():
    sig = Signal()
    assert sig.value is False
    sig.set()
    assert sig.value is True
    sig.set()  # 只置位：重复置位仍是 True
    assert sig.value is True
    sig.reset()
    assert sig.value is False
    sig.value = True
    assert sig.value is True
    assert bool(sig) is True


def test_register_and_event_sets_signal(watcher, tmp_path):
    target = tmp_path / "a.json"
    target.write_text("{}")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(target, recursive=False)])
    assert sig.value is False

    target.write_text('{"x": 1}')
    assert _wait_for(lambda: sig.value), "signal should be set after change"
    mgr.close()


def test_signal_independent_per_user(watcher, tmp_path):
    """N 个使用者：各自注册各自路径 → 只有命中的那个信号置位。"""
    a = tmp_path / "a.json"
    b = tmp_path / "b.json"
    a.write_text("{}")
    b.write_text("{}")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig_a = mgr.register([WatchPath(a, recursive=False)])
    sig_b = mgr.register([WatchPath(b, recursive=False)])

    a.write_text('{"changed": 1}')
    assert _wait_for(lambda: sig_a.value)
    time.sleep(0.3)
    assert sig_b.value is False, "b's signal must stay independent"
    mgr.close()


def test_recursive_watch_matches_nested_file(watcher, tmp_path):
    d = tmp_path / "plugins"
    d.mkdir()
    nested = d / "sub" / "x.json"
    nested.parent.mkdir(parents=True)
    nested.write_text("{}")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(d, recursive=True)])

    nested.write_text('{"y": 2}')
    assert _wait_for(lambda: sig.value)
    mgr.close()


def test_after_reset_new_change_sets_again(watcher, tmp_path):
    target = tmp_path / "a.json"
    target.write_text("{}")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(target, recursive=False)])

    target.write_text('{"n": 1}')
    assert _wait_for(lambda: sig.value)
    sig.reset()
    assert sig.value is False

    time.sleep(0.2)
    target.write_text('{"n": 2}')
    assert _wait_for(lambda: sig.value), "next round change must set again"
    mgr.close()


def test_close_is_idempotent(watcher, tmp_path):
    mgr = SubscriptionManager(watcher)
    mgr.start()
    mgr.register([WatchPath(tmp_path, recursive=True)])
    mgr.close()
    mgr.close()
    with pytest.raises(RuntimeError):
        mgr.register([WatchPath(tmp_path, recursive=True)])


def test_context_manager(watcher, tmp_path):
    target = tmp_path / "a.json"
    target.write_text("{}")
    with SubscriptionManager(watcher) as mgr:
        sig = mgr.register([WatchPath(target, recursive=False)])
        target.write_text('{"z": 1}')
        assert _wait_for(lambda: sig.value)
