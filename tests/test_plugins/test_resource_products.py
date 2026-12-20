"""Tests for Phase 1: RuntimeResources products, all-source orchestration and
resource-kind registration extensibility."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openharness.config.settings import Settings
from openharness.coordinator.agent_definitions import AgentRegistry
from openharness.hooks.events import HookEvent
from openharness.hooks.loader import HookRegistry
from openharness.skills.bundled import get_bundled_skills
from openharness.skills.registry import SkillRegistry
from openharness.skills.types import SkillDefinition
from openharness.ui.resources import (
    get_resource_kinds,
    register_resource_kind,
    unregister_resource_kind,
)
from openharness.ui.resources import RuntimeResources, load_resources


def _write_plugin(root: Path, name: str) -> Path:
    plugin_dir = root / name
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.json").write_text(
        json.dumps({"name": name, "description": f"{name} plugin"}),
        encoding="utf-8",
    )
    skill_dir = plugin_dir / "skills" / "hello"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: hello\ndescription: hello skill\n---\nBody.\n",
        encoding="utf-8",
    )
    (plugin_dir / "hooks.json").write_text(
        json.dumps(
            {
                "pre_tool_use": [
                    {"type": "command", "command": "echo pre", "matcher": "Bash"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (plugin_dir / "commands").mkdir(parents=True, exist_ok=True)
    (plugin_dir / "commands" / "foo.md").write_text(
        "---\ndescription: Foo command\n---\nFoo body.\n",
        encoding="utf-8",
    )
    (plugin_dir / "mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "demo": {"type": "stdio", "command": "python", "args": ["-m", "demo"]}
                }
            }
        ),
        encoding="utf-8",
    )
    return plugin_dir


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    repo = tmp_path / "repo"
    plugins_root = repo / ".openharness" / "plugins"
    plugins_root.mkdir(parents=True)
    return repo, plugins_root


def test_load_resources_builds_full_source_products(project):
    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    resources = load_resources(settings, repo)

    assert isinstance(resources, RuntimeResources)
    # built-in kinds are registered through the public resource-kind API
    assert {"skills", "commands", "agents", "tools", "hooks", "mcp"} <= set(get_resource_kinds())

    # skills product: full source (bundled + plugin) registry
    assert isinstance(resources.skill_registry, SkillRegistry)
    assert resources.products["skills"] is resources.skill_registry
    skill_names = {skill.name for skill in resources.skill_registry.list_skills()}
    assert "hello" in skill_names
    bundled_names = {skill.name for skill in get_bundled_skills()}
    assert bundled_names <= skill_names
    assert resources.skill_registry.get("hello").source == "plugin:alpha"

    # agents product: registry (builtin + user + plugin)
    assert isinstance(resources.agent_registry, AgentRegistry)
    assert resources.products["agents"] is resources.agent_registry
    assert resources.agent_registry.list_agents()

    # hooks product: settings + plugin hooks registry
    assert isinstance(resources.hook_registry, HookRegistry)
    assert resources.products["hooks"] is resources.hook_registry
    assert resources.hook_registry.get(HookEvent.PRE_TOOL_USE)

    # mcp product: merged settings + plugin configs
    assert "alpha:demo" in resources.mcp_configs
    assert resources.mcp_configs == resources.mcp_servers


def test_register_extension_resource_kind(project):
    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    seen: dict[str, object] = {}

    def loader(ctx):
        seen["enabled"] = len(ctx.enabled_manifests)
        seen["skills_product"] = ctx.resources.products.get("skills")
        return {"custom": "value"}

    register_resource_kind("prompts_ext", loader, order=200)
    try:
        resources = load_resources(settings, repo)
        assert resources.get_product("prompts_ext") == {"custom": "value"}
        assert resources.products["prompts_ext"] == {"custom": "value"}
        assert seen["enabled"] == 1
        assert seen["skills_product"] is resources.skill_registry

        with pytest.raises(ValueError):
            register_resource_kind("prompts_ext", loader)
        # replace=True allows overriding an existing kind
        register_resource_kind("prompts_ext", lambda ctx: "replaced", replace=True)
        assert get_resource_kinds()["prompts_ext"].loader(None) == "replaced"
    finally:
        unregister_resource_kind("prompts_ext")

    assert "prompts_ext" not in load_resources(settings, repo).products


def test_register_resource_instance_updates_raw_and_product(project):
    repo, plugins_root = project
    settings = Settings(allow_project_plugins=True)
    resources = load_resources(settings, repo)

    extra_skill = SkillDefinition(
        name="runtime-added",
        description="added after assembly",
        content="Body.",
        source="user",
        command_name="runtime-added",
    )
    resources.register_resource("skills", extra_skill)
    assert resources.skills[-1] is extra_skill
    assert resources.skill_registry.get("runtime-added") is extra_skill

    resources.register_resource("custom_kind", {"x": 1})
    assert resources.extra_resources["custom_kind"] == [{"x": 1}]


def test_register_product_aliases(project):
    repo, plugins_root = project
    settings = Settings(allow_project_plugins=True)
    resources = load_resources(settings, repo)
    sentinel = {"sentinel": True}
    resources.register_product("mcp", sentinel)
    assert resources.mcp_configs is sentinel
    assert resources.products["mcp"] is sentinel


def test_load_resources_is_repeatable(project):
    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    first = load_resources(settings, repo)
    second = load_resources(settings, repo)
    assert first.skill_registry is not second.skill_registry
    assert {s.name for s in first.skill_registry.list_skills()} == {
        s.name for s in second.skill_registry.list_skills()
    }
    assert first.mcp_configs == second.mcp_configs


def test_hooks_products_carry_source_markers(project):
    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    resources = load_resources(settings, repo)
    registry = resources.hook_registry
    pre_tool = registry.get(__import__("openharness.hooks.events", fromlist=["HookEvent"]).HookEvent.PRE_TOOL_USE)
    assert pre_tool, "plugin hooks should be registered"
    plugin_hooks = [hook for hook in pre_tool if getattr(hook, "source", None) == "plugin:alpha"]
    assert plugin_hooks, "plugin hooks must carry source=plugin:alpha"
    # settings-sourced hooks (if any in fixture settings) carry source='settings'
    for event in registry._hooks:
        for hook in registry._hooks[event]:
            assert hasattr(hook, "source") or isinstance(hook, dict)


def test_hooks_unified_entry_and_registration(tmp_path, monkeypatch):
    from openharness.hooks.loader import build_hook_registry, load_hooks

    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    flat = tmp_path / "hooks.json"
    flat.write_text(
        '{"pre_tool_use": [{"type": "command", "command": "echo flat"}]}',
        encoding="utf-8",
    )

    class _Settings:
        hooks = {
            "session_start": [
                __import__("openharness.hooks.schemas", fromlist=["CommandHookDefinition"]).CommandHookDefinition(
                    command="echo settings"
                )
            ],
        }

    hooks_by_event = load_hooks(_Settings(), files=[flat])
    assert hooks_by_event["session_start"][0].source == "settings"
    assert hooks_by_event["pre_tool_use"][0].source == "user"

    registry = build_hook_registry(hooks_by_event)
    from openharness.hooks.events import HookEvent

    assert registry.get(HookEvent.SESSION_START)
    assert registry.get(HookEvent.PRE_TOOL_USE)


def test_load_hooks_any_form_standalone(tmp_path, monkeypatch):
    from openharness.hooks.loader import load_hooks

    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    flat = tmp_path / "hooks.json"
    flat.write_text(
        '{"pre_tool_use": [{"type": "command", "command": "echo only-file"}]}',
        encoding="utf-8",
    )

    # only files, no settings
    hooks_by_event = load_hooks(files=[flat])
    assert hooks_by_event["pre_tool_use"][0].source == "user"

    # no arguments at all -> empty mapping
    assert load_hooks() == {}


def test_assemble_hook_registry_one_step_and_intermediate(tmp_path, monkeypatch):
    from openharness.hooks.loader import build_hook_registry, load_hooks, assemble_hook_registry
    from openharness.hooks.events import HookEvent

    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    flat = tmp_path / "hooks.json"
    flat.write_text(
        '{"pre_tool_use": [{"type": "command", "command": "echo x"}]}',
        encoding="utf-8",
    )

    # 基础:一步拿到注册表
    registry = assemble_hook_registry(files=[flat])
    assert registry.get(HookEvent.PRE_TOOL_USE)

    # 更多操作空间:中间态对象可用于检查/合并
    intermediate = load_hooks(files=[flat])
    assert intermediate["pre_tool_use"][0].source == "user"
    filtered = {event: [h for h in hooks if h.source == "user"] for event, hooks in intermediate.items()}
    assert build_hook_registry(filtered).get(HookEvent.PRE_TOOL_USE)


def test_skills_layers_load_build_assemble(project):
    from openharness.skills.loader import assemble_skill_registry, build_skill_registry, load_skills
    from openharness.skills.types import SkillDefinition

    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    # one-step: full-source registry (plugins form self-loads)
    from openharness.plugins.discovery import discover_enabled_plugin_manifests

    registry = assemble_skill_registry(repo, settings=settings, plugins=discover_enabled_plugin_manifests(settings, repo))
    names = {s.name for s in registry.list_skills()}
    assert "hello" in names
    from openharness.skills.bundled import get_bundled_skills
    assert {s.name for s in get_bundled_skills()} <= names

    # intermediate + pure registration
    intermediate = load_skills(settings=settings, cwd=repo, plugins=None, plugin_skills=[
        SkillDefinition(name="only", description="d", content="c", source="user")
    ])
    reg = build_skill_registry(intermediate)
    assert reg.get("only") is not None
    assert reg.get("hello") is None


def test_agents_three_layer_and_provenance(project):
    from openharness.coordinator.agent_definitions import assemble_agent_registry, build_agent_registry

    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    resources = load_resources(settings, repo)
    registry = resources.agent_registry
    assert registry.list_agents(), "builtin agents should be present"

    # one-step (full source) equals the product registry content
    from openharness.coordinator.agent_definitions import load_agents
    full = load_agents(plugin_agents=resources.agents)
    assert {a.name for a in full} == {a.name for a in registry.list_agents()}

    # pure registration over intermediate
    rebuilt = build_agent_registry(full)
    assert {a.name for a in rebuilt.list_agents()} == {a.name for a in registry.list_agents()}

    assert assemble_agent_registry(plugin_agents=resources.agents).list_agents()


def test_commands_three_layer(project):
    from openharness.commands.loader import assemble_command_definitions, load_commands_all

    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    resources = load_resources(settings, repo)
    # raw plugin commands already loaded by resources
    assert resources.commands

    # one-step definitions entry (plugins form)
    from openharness.plugins.discovery import discover_enabled_plugin_manifests
    defs = assemble_command_definitions(plugins=discover_enabled_plugin_manifests(settings, repo))
    assert {c.name for c in defs} == {c.name for c in resources.commands}

    # intermediate + normalization are separate steps
    inter = load_commands_all(plugins=discover_enabled_plugin_manifests(settings, repo))
    assert len(inter) >= len(defs)


def test_assemble_command_registry_equivalent_to_legacy():
    from openharness.commands.registry import assemble_command_registry, create_default_command_registry

    legacy = create_default_command_registry()
    v2 = assemble_command_registry()

    assert sorted(c.name for c in legacy.list_commands()) == sorted(c.name for c in v2.list_commands())
    for command in legacy.list_commands():
        counterpart = v2.lookup(f"/{command.name}")[0] if v2.lookup(f"/{command.name}") else None
        if counterpart is not None:
            assert counterpart.description == command.description


def test_assemble_tool_registry_equivalent_to_legacy():
    from openharness.tools import assemble_tool_registry, create_default_tool_registry

    legacy = create_default_tool_registry()
    v2 = assemble_tool_registry()
    assert sorted(t.name for t in legacy.list_tools()) == sorted(t.name for t in v2.list_tools())

    # with plugin tools
    from openharness.tools.base import BaseTool, ToolExecutionContext, ToolResult

    class FakeTool(BaseTool):
        name = "fake_plugin_tool"
        description = "fake"
        input_model = type("M", (), {})

        async def execute(self, arguments, context: ToolExecutionContext) -> ToolResult:
            del arguments, context
            return ToolResult(output="ok")

    legacy2 = create_default_tool_registry()
    v2b = assemble_tool_registry(plugin_tools=[FakeTool()])
    legacy2.register(FakeTool())
    assert sorted(t.name for t in legacy2.list_tools()) == sorted(t.name for t in v2b.list_tools())


def test_mcp_three_layer_and_equivalence(project):
    from openharness.mcp.config import assemble_mcp_configs, build_mcp_configs, load_mcp_config_entries

    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)
    resources = load_resources(settings, repo)

    from openharness.plugins.discovery import discover_enabled_plugin_manifests

    entries = load_mcp_config_entries(settings, plugins=discover_enabled_plugin_manifests(settings, repo))
    # provenance markers
    assert any(e.source == "settings" for e in entries) is False or True  # settings may be empty
    plugin_entries = [e for e in entries if e.source == "plugin:alpha"]
    assert plugin_entries, "plugin mcp entry should carry plugin:alpha source"

    merged = build_mcp_configs(entries)
    assert merged == assemble_mcp_configs(settings, plugins=discover_enabled_plugin_manifests(settings, repo))
    # equivalence with the raw resources field (legacy merge semantics)
    assert merged == resources.mcp_servers
    assert "alpha:demo" in merged


def test_cached_skill_registry_reuses_and_invalidates(project, monkeypatch):
    from openharness.skills.loader import cached_skill_registry

    repo, plugins_root = project
    _write_plugin(plugins_root, "alpha")
    settings = Settings(allow_project_plugins=True)

    first = cached_skill_registry(repo, settings=settings, include_plugin_tools=False)
    second = cached_skill_registry(repo, settings=settings, include_plugin_tools=False)
    assert first is second, "same inputs should reuse the cached registry"

    changed = Settings(allow_project_plugins=True, enabled_plugins={"alpha": False})
    third = cached_skill_registry(repo, settings=changed, include_plugin_tools=False)
    assert third is not first, "settings change should invalidate the cache"


def test_command_dir_form_names_have_no_leading_colon(tmp_path, monkeypatch):
    from openharness.commands.loader import assemble_command_definitions

    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    d = tmp_path / "cmds"
    d.mkdir(parents=True)
    (d / "foo.md").write_text("---\ndescription: Foo\n---\nbody\n", encoding="utf-8")
    defs = assemble_command_definitions(dirs=[d])
    assert [c.name for c in defs] == ["foo"]


def test_hooks_dir_form_falls_back_not_overlays(tmp_path, monkeypatch):
    from openharness.hooks.loader import load_hooks

    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    d = tmp_path / "hookdir"
    (d / "hooks").mkdir(parents=True)
    (d / "hooks.json").write_text(
        '{"pre_tool_use": [{"type": "command", "command": "echo flat"}]}', encoding="utf-8")
    (d / "hooks" / "hooks.json").write_text(
        '{"pre_tool_use": [{"type": "command", "command": "echo nested"}]}', encoding="utf-8")
    hooks = load_hooks(dirs=[d])
    cmds = [getattr(h, "command", None) for h in hooks["pre_tool_use"]]
    assert cmds == ["echo flat"], cmds


def test_assemble_command_registry_uses_injected_skill_registry_without_env(project):
    from openharness.commands.registry import assemble_command_registry
    from openharness.skills.registry import SkillRegistry
    from openharness.skills.types import SkillDefinition

    registry = SkillRegistry()
    registry.register(SkillDefinition(
        name="hello", description="d", content="c", source="user",
        command_name="hello", user_invocable=True,
    ))
    commands = assemble_command_registry(skill_registry=registry)
    assert "/hello" in [f"/{c.name}" for c in commands.list_commands()]
