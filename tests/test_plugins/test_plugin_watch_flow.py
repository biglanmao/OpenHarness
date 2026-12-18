"""插件的读取与监听流程测试（不改代码，验证现有能力能否走通）。

场景（按用户要求「就写怎么读取插件。监听插件的变化」）：
1. 读取插件：`load_plugins` 从项目插件目录读出 LoadedPlugin（名字/技能等）；
2. 监听：用 `SubscriptionManager` 向 `FileWatcher` 注册该插件根目录（递归）；
3. 变化：在根目录下改一个文件（如 plugin.json 的 description）→ 信号置位；
4. 归位 + 重新读取：`signal.reset()` → 再 `load_plugins` → 内容变成新的；
5. 不变时：不置位、不重读。

这些测试只用现有 API（load_plugins / FileWatcher / SubscriptionManager），不改产品代码。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from openharness.config.settings import Settings
from openharness.fs_watcher import FileWatcher, WatchPath
from openharness.fs_watcher.subscription_manager import SubscriptionManager
from openharness.plugins import load_plugins


def _write_plugin(root: Path, name: str = "demo", description: str = "first") -> Path:
    """在 root 下写一个最小插件（plugin.json + 一个 skill）。"""
    plugin_dir = root / name
    skill_dir = plugin_dir / "skills" / "deploy"
    skill_dir.mkdir(parents=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": name, "version": "1.0.0", "description": description}),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text("# Deploy\nDeploy with care\n", encoding="utf-8")
    return plugin_dir


def _wait_for(predicate, timeout=3.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


@pytest.fixture
def project(tmp_path, monkeypatch):
    """项目根 + 项目插件根（allow_project_plugins=True 才读）。"""
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    project = tmp_path / "repo"
    plugins_root = project / ".openharness" / "plugins"
    plugins_root.mkdir(parents=True)
    return project, plugins_root


@pytest.fixture
def watcher():
    w = FileWatcher(poll_delay_ms=30)
    w.start()
    yield w
    w.close()


# --- 1. 读取插件 ---------------------------------------------------------------


def test_read_plugin_from_project_root(project):
    """读：load_plugins 从项目插件根读出插件（名字 + 一个 skill）。"""
    proj, root = project
    _write_plugin(root, name="demo", description="first")

    plugins = load_plugins(Settings(allow_project_plugins=True), proj)

    assert len(plugins) == 1
    plugin = plugins[0]
    assert plugin.manifest.name == "demo"
    assert plugin.manifest.description == "first"
    assert any(s.name == "Deploy" for s in plugin.skills)


def test_project_plugin_not_read_by_default(project):
    """读：默认（allow_project_plugins=False）不读项目插件。"""
    proj, root = project
    _write_plugin(root, name="demo")

    assert load_plugins(Settings(), proj) == []


# --- 2. 监听插件的变化 ---------------------------------------------------------


def test_watch_project_root_sets_signal_on_plugin_change(project, watcher):
    """监听：对项目插件根（递归）注册信号；改 plugin.json → 信号置位。"""
    proj, root = project
    plugin_dir = _write_plugin(root, name="demo", description="first")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(root, recursive=True)])
    assert sig.value is False

    # 改 plugin.json 里的 description
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0", "description": "second"}),
        encoding="utf-8",
    )

    assert _wait_for(lambda: sig.value), "信号应被置位（plugin.json 变了）"
    mgr.close()


def test_watch_root_detects_new_plugin_dir(project, watcher):
    """监听：根下新建一个插件目录（新插件）也能置位（递归监听根）。"""
    proj, root = project
    _write_plugin(root, name="demo")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(root, recursive=True)])
    assert sig.value is False

    # 根下新建一个插件
    _write_plugin(root, name="new-plugin", description="brand new")

    assert _wait_for(lambda: sig.value), "新建插件目录也应被监听到"
    mgr.close()


def test_no_change_no_signal(project, watcher):
    """监听：没变化（不改文件）→ 信号一直是 False。"""
    proj, root = project
    _write_plugin(root, name="demo")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(root, recursive=True)])

    time.sleep(0.5)
    assert sig.value is False
    mgr.close()


# --- 3. 变化 → 归位 → 重新读取 → 拿到新内容 -----------------------------------


def test_change_then_reset_then_reload_sees_new_value(project, watcher):
    """整条流程：读 → 监听 → 变化置位 → 归位 → 再读 → 拿到新 description。"""
    proj, root = project
    plugin_dir = _write_plugin(root, name="demo", description="first")
    settings = Settings(allow_project_plugins=True)

    # 首次读取
    plugins = load_plugins(settings, proj)
    assert plugins[0].manifest.description == "first"

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(root, recursive=True)])

    # 改文件
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0", "description": "second"}),
        encoding="utf-8",
    )
    assert _wait_for(lambda: sig.value)

    # 归位（拿到信号立即归位）
    sig.reset()
    assert sig.value is False

    # 再读 → 看到新内容
    plugins2 = load_plugins(settings, proj)
    assert plugins2[0].manifest.description == "second"
    mgr.close()


def test_change_skill_file_also_sets_signal(project, watcher):
    """监听覆盖 load_plugin 读的一切：改 SKILL.md（skill 内容）也会置位。"""
    proj, root = project
    plugin_dir = _write_plugin(root, name="demo")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig = mgr.register([WatchPath(root, recursive=True)])

    (plugin_dir / "skills" / "deploy" / "SKILL.md").write_text(
        "# Deploy\nDeploy carefully.\n", encoding="utf-8"
    )

    assert _wait_for(lambda: sig.value), "SKILL.md 变化也要能监听到"
    mgr.close()


def test_two_watchers_signals_independent(project, watcher):
    """两个使用者各自注册自己的信号 → 独立（一个置位不影响另一个）。"""
    proj, root = project
    plugin_dir = _write_plugin(root, name="demo")

    mgr = SubscriptionManager(watcher)
    mgr.start()
    sig_a = mgr.register([WatchPath(root, recursive=True)])
    sig_b = mgr.register([WatchPath(root, recursive=True)])

    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0", "description": "changed"}),
        encoding="utf-8",
    )
    assert _wait_for(lambda: sig_a.value and sig_b.value)

    # 一个归位，另一个不受影响（各自独立）
    sig_a.reset()
    assert sig_a.value is False
    assert sig_b.value is True
    mgr.close()
