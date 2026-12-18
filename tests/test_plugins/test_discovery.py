"""Tests for the L1 plugin discovery layer and the L2 load_resources entry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openharness.config.settings import Settings
from openharness.plugins.discovery import (
    discover_enabled_plugin_manifests,
    discover_plugin_manifests,
    enabled_manifests,
)
from openharness.ui.resources import RuntimeResources, load_resources


def _write_plugin(root: Path, name: str, **extra) -> Path:
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True, exist_ok=True)
    payload = {"name": name, "description": f"{name} plugin", **extra}
    (plugin_dir / "plugin.json").write_text(json.dumps(payload), encoding="utf-8")
    return plugin_dir


def _write_skill(plugin_dir: Path, name: str) -> None:
    skill_dir = plugin_dir / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} skill\n---\nBody.\n",
        encoding="utf-8",
    )


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    repo = tmp_path / "repo"
    (repo / ".openharness" / "plugins").mkdir(parents=True)
    return tmp_path, repo


def test_discover_manifests_enabled_flag_and_slots(project):
    tmp, repo = project
    plugins_root = repo / ".openharness" / "plugins"
    _write_plugin(plugins_root, "alpha")
    _write_plugin(plugins_root, "beta", enabled_by_default=False)
    settings = Settings(allow_project_plugins=True)

    entries = discover_plugin_manifests(settings, repo)
    by_name = {manifest.name: (manifest, path, enabled) for manifest, path, enabled in entries}
    assert set(by_name) == {"alpha", "beta"}
    assert by_name["alpha"][2] is True
    assert by_name["beta"][2] is False

    alpha_manifest, alpha_path, _ = by_name["alpha"]
    # field registry initialized attributes + absolute-path slots
    assert alpha_manifest.description == "alpha plugin"
    assert alpha_manifest.slots["skills"] == [str((alpha_path / "skills").resolve())]

    assert [manifest.name for manifest in enabled_manifests(entries)] == ["alpha"]
    assert [
        manifest.name for manifest in discover_enabled_plugin_manifests(settings, repo)
    ] == ["alpha"]


def test_discover_manifests_enabled_plugins_override(project):
    tmp, repo = project
    plugins_root = repo / ".openharness" / "plugins"
    _write_plugin(plugins_root, "alpha")
    _write_plugin(plugins_root, "beta", enabled_by_default=False)
    settings = Settings(
        allow_project_plugins=True,
        enabled_plugins={"alpha": False, "beta": True},
    )
    entries = discover_plugin_manifests(settings, repo)
    assert [(m.name, e) for m, _p, e in entries] == [("alpha", False), ("beta", True)]
    assert [m.name for m in enabled_manifests(entries)] == ["beta"]


def test_project_plugins_disallowed(project):
    tmp, repo = project
    _write_plugin(repo / ".openharness" / "plugins", "alpha")
    entries = discover_plugin_manifests(Settings(allow_project_plugins=False), repo)
    assert entries == []


def test_user_and_extra_roots_discovery(project):
    tmp, repo = project
    _write_plugin(tmp / "config" / "plugins", "userp")
    extra = tmp / "extra_plugins"
    _write_plugin(extra, "extrap")
    settings = Settings(allow_project_plugins=False)
    entries = discover_plugin_manifests(settings, repo, extra_roots=[extra])
    assert [m.name for m, _p, _e in entries] == ["userp", "extrap"]


def test_bad_manifest_is_skipped(project):
    tmp, repo = project
    plugins_root = repo / ".openharness" / "plugins"
    _write_plugin(plugins_root, "good")
    broken = plugins_root / "broken"
    broken.mkdir(parents=True, exist_ok=True)
    (broken / "plugin.json").write_text("{not json", encoding="utf-8")
    entries = discover_plugin_manifests(Settings(allow_project_plugins=True), repo)
    assert [m.name for m, _p, _e in entries] == ["good"]


def test_load_resources_excludes_disabled_plugin_resources(project):
    tmp, repo = project
    plugins_root = repo / ".openharness" / "plugins"
    _write_skill(_write_plugin(plugins_root, "alpha"), "hello")
    _write_skill(_write_plugin(plugins_root, "beta"), "bye")
    settings = Settings(allow_project_plugins=True, enabled_plugins={"beta": False})

    resources = load_resources(settings, repo)

    assert isinstance(resources, RuntimeResources)
    assert [(m.name, e) for m, _p, e in resources.manifests] == [
        ("alpha", True),
        ("beta", False),
    ]
    assert [skill.name for skill in resources.skills] == ["hello"]
    assert all(skill.source == "plugin:alpha" for skill in resources.skills)
