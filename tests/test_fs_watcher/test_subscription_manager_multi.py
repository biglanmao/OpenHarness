"""场景测试：多个文件（多个信号）同时被触发时，各自都能被正确置位。"""

from __future__ import annotations

import time

import pytest

from openharness.fs_watcher import FileWatcher, WatchPath
from openharness.fs_watcher.subscription_manager import SubscriptionManager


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


def test_two_signals_triggered_at_the_same_time(watcher, tmp_path):
    """4 个使用者监听 4 个文件；同时改 1、2 号 → 只有 1、2 的信号置位。"""
    files = []
    for i in range(4):
        f = tmp_path / f"config_{i}.json"
        f.write_text('{"v": 0}')
        files.append(f)

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sigs = [mgr.register([WatchPath(f, recursive=False)]) for f in files]

    # 同时改 1、2 号（连在一起写，尽量落在同一个事件批次里）
    files[1].write_text('{"v": 1}')
    files[2].write_text('{"v": 2}')

    assert _wait_for(lambda: sigs[1].value and sigs[2].value)
    time.sleep(0.3)
    assert sigs[0].value is False
    assert sigs[3].value is False

    # 各自归位互不影响
    sigs[1].reset()
    assert sigs[1].value is False
    assert sigs[2].value is True   # 归位 1 不会把 2 也清掉
    sigs[2].reset()
    assert sigs[2].value is False

    mgr.close()


def test_many_signals_same_batch_all_set(watcher, tmp_path):
    """一次事件里命中多条注册 → 每条都置位（不是只置第一条）。"""
    files = []
    for i in range(4):
        f = tmp_path / f"c{i}.json"
        f.write_text("{}")
        files.append(f)

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sigs = [mgr.register([WatchPath(f, recursive=False)]) for f in files]

    # 4 个文件一起改
    for f in files:
        f.write_text('{"changed": 1}')

    assert _wait_for(lambda: all(s.value for s in sigs))
    mgr.close()
