"""场景测试：4 个使用者各监听 1 个文件，只有被改文件的那个使用者的信号置位。

场景（按用户描述）：
- 4 个使用者，分别监听 4 个文件；
- 其中一个文件变化 → 只有监听这个文件的使用者的信号置位（其他 3 个不动）；
- 该使用者读取信号发现变了 → 归位 → 打印一次「配置重新加载」。
"""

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


def test_four_users_four_files_only_changed_one_gets_signal(watcher, tmp_path, capsys):
    files = []
    for i in range(4):
        f = tmp_path / f"config_{i}.json"
        f.write_text('{"v": 0}')
        files.append(f)

    mgr = SubscriptionManager(watcher)
    mgr.start()

    # 4 个使用者，各自监听一个文件，各自拿一个信号
    users = {}
    for i, f in enumerate(files):
        users[f"user{i}"] = mgr.register([WatchPath(f, recursive=False)])

    # 都还没有变化
    assert all(sig.value is False for sig in users.values())

    # 只改第 2 个文件（user2）
    files[2].write_text('{"v": 1}')

    # 只有 user2 的信号置位
    assert _wait_for(lambda: users["user2"].value)
    time.sleep(0.3)  # 给足时间看其他人会不会被误置位
    for name in ("user0", "user1", "user3"):
        assert users[name].value is False, f"{name} must not be set"

    # 该使用者读取信号 → 归位 → 打印一次「配置重新加载」
    print("user2 读取信号: ", users["user2"].value)
    users["user2"].reset()
    print("user2 归位后: ", users["user2"].value)
    print("user2 配置重新加载")

    captured = capsys.readouterr()
    assert "user2 配置重新加载" in captured.out
    assert users["user2"].value is False

    mgr.close()
