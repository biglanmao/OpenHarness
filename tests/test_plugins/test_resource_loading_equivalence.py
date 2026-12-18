"""Equivalence tests: new domain loaders vs legacy load_plugins.

Framework refactor (phase 1) verification, per the agreed test strategy:
1. Same plugin config -> legacy and new paths project to the same canonical
   resource inventory (known design differences are normalized: source value
   "plugin:<name>" -> "plugin"; LoadedPlugin aggregation vs per-domain
   grouping).
2. Config mutations -> both paths reflect the same changes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openharness.commands.loader import load_commands
from openharness.config.settings import Settings
from openharness.coordinator.agent_definitions import load_plugin_agents
from openharness.hooks.loader import load_flat_hooks_file, load_structured_hooks_file
from openharness.mcp.config import load_mcp_configs_from_file
from openharness.plugins import load_plugins
from openharness.plugins.fields import load_plugin_manifest
from openharness.plugins.loader import _find_manifest, discover_plugin_paths_for_settings
from openharness.skills.loader import load_plugin_skills_dir
from openharness.tools.loader import discover_tool_specs, instantiate_tool_spec

# ---------------------------------------------------------------------------
# Fixture content
# ---------------------------------------------------------------------------

TOOLS_PY = '''"""Test plugin tools."""
from pydantic import BaseModel

from openharness.tools.base import BaseTool, ToolExecutionContext, ToolResult


class _Input(BaseModel):
    text: str = ""


class DemoTool(BaseTool):
    name = "demo_tool"
    description = "Demo plugin tool"
    input_model = _Input

    async def execute(self, arguments: _Input, context: ToolExecutionContext) -> ToolResult:
        del arguments, context
        return ToolResult(output="ok")


class SecondTool(BaseTool):
    name = "second_tool"
    description = "Second plugin tool"
    input_model = _Input

    async def execute(self, arguments: _Input, context: ToolExecutionContext) -> ToolResult:
        del arguments, context
        return ToolResult(output="ok")
'''

SKILL_HELLO = """---
name: hello
description: Say hello
---
# Hello

Greet the user.
"""

SKILL_RUN = """---
name: run
description: Run a task
model: sonnet
argument-hint: <task>
user-invocable: false
disable-model-invocation: true
---
# Run

Run a task.
"""

COMMAND_FOO = """---
description: Foo command
argument-hint: [args]
---
Foo command body.
"""

COMMAND_BAR = """# Bar command

Bar command body.
"""

COMMAND_BAZ = """---
description: Baz command
---
Baz command body.
"""

COMMAND_DEPLOY_SKILL = """---
name: deploy
description: Deploy skill command
---
Deploy body.
"""

AGENT_WORKER = """---
name: worker
description: Does work
tools: Bash, Read
disallowedTools: Write
model: haiku
effort: high
background: true
skills: hello
memory: session
permissions: Bash(echo:*)
subagent_type: worker
---
Worker system prompt.
"""

AGENT_REVIEWER = """---
name: reviewer
description: Reviews work
---
Reviewer system prompt.
"""

FLAT_HOOKS = {
    "PreToolUse": [
        {"type": "command", "command": "echo pre", "matcher": "Bash", "timeout_seconds": 5},
    ],
    "SessionStart": [
        {"type": "prompt", "prompt": "ok?", "matcher": ""},
    ],
}

STRUCTURED_HOOKS = {
    "hooks": {
        "PostToolUse": [
            {
                "matcher": "Write",
                "hooks": [
                    {"type": "command", "command": "echo ${CLAUDE_PLUGIN_ROOT}/done"},
                ],
            },
        ],
    },
}

MCP_CONFIG = {
    "mcpServers": {
        "demo-srv": {"type": "stdio", "command": "python", "args": ["-m", "demo"]},
    },
}


def _write_file(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _write_plugin(root: Path, name: str = "demo", description: str = "first", **overrides):
    """Create a plugin directory with all resource domains populated."""
    plugin_dir = root / name
    manifest = {"name": name, "version": "1.0.0", "description": description}
    manifest.update(overrides)
    _write_file(plugin_dir / "plugin.json", json.dumps(manifest))
    _write_file(plugin_dir / "skills" / "hello" / "SKILL.md", SKILL_HELLO)
    _write_file(plugin_dir / "skills" / "run" / "SKILL.md", SKILL_RUN)
    _write_file(plugin_dir / "commands" / "foo.md", COMMAND_FOO)
    _write_file(plugin_dir / "commands" / "bar.md", COMMAND_BAR)
    _write_file(plugin_dir / "commands" / "nested" / "baz.md", COMMAND_BAZ)
    _write_file(plugin_dir / "commands" / "deploy" / "SKILL.md", COMMAND_DEPLOY_SKILL)
    _write_file(plugin_dir / "agents" / "worker.md", AGENT_WORKER)
    _write_file(plugin_dir / "agents" / "nested" / "reviewer.md", AGENT_REVIEWER)
    _write_file(plugin_dir / "hooks.json", json.dumps(FLAT_HOOKS))
    _write_file(plugin_dir / "mcp.json", json.dumps(MCP_CONFIG))
    _write_file(plugin_dir / "tools" / "demo_tools.py", TOOLS_PY)
    _write_file(plugin_dir / "tools" / "_private.py", "raise RuntimeError('must be skipped')\n")
    return plugin_dir


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Isolated config dir + project root with project plugin location."""
    monkeypatch.setenv("OPENHARNESS_CONFIG_DIR", str(tmp_path / "config"))
    project = tmp_path / "repo"
    plugins_root = project / ".openharness" / "plugins"
    plugins_root.mkdir(parents=True)
    return project, plugins_root


def _settings(**kwargs) -> Settings:
    kwargs.setdefault("allow_project_plugins", True)
    return Settings(**kwargs)


# ---------------------------------------------------------------------------
# New-path orchestration (test-only; mirrors the legacy load_plugin flow)
# ---------------------------------------------------------------------------

def _new_path_load(settings, cwd):
    result = []
    for path in discover_plugin_paths_for_settings(settings, cwd):
        manifest_path = _find_manifest(path)
        if manifest_path is None:
            continue
        try:
            manifest = load_plugin_manifest(manifest_path, path)
        except Exception:
            continue
        enabled = settings.enabled_plugins.get(manifest.name, manifest.enabled_by_default)
        inputs = manifest.slots
        source = f"plugin:{manifest.name}"
        skills = []
        for skills_dir in inputs["skills"]:
            skills.extend(load_plugin_skills_dir(path / str(skills_dir), source=source))
        commands_spec = inputs["commands"]
        if isinstance(commands_spec, dict):
            commands = load_commands(
                path, plugin_name=manifest.name, commands_spec=commands_spec, source=source
            )
        else:
            commands = load_commands(
                path, plugin_name=manifest.name, commands_spec=commands_spec, source=source
            )
        agents_spec = inputs["agents"]
        # Phase 1: agents keep the legacy source value — AgentDefinition.source
        # still validates against Literal["builtin","user","plugin"]; the
        # "plugin:<name>" form lands with the Literal widening in phase 3.
        agents = load_plugin_agents(
            path,
            plugin_name=manifest.name,
            agents_spec=agents_spec,
            source="plugin",
        )
        hooks: dict[str, list] = {}
        for hooks_file in inputs["hooks"]:
            hooks.update(load_flat_hooks_file(path / str(hooks_file)))
        if not hooks:
            hooks_dir_file = path / "hooks" / "hooks.json"
            if hooks_dir_file.exists():
                hooks = load_structured_hooks_file(hooks_dir_file, path)
        mcp: dict[str, object] = {}
        for mcp_file in inputs["mcp"]:
            mcp.update(load_mcp_configs_from_file(path / str(mcp_file)))
        if not mcp:
            mcp_json = path / ".mcp.json"
            if mcp_json.exists():
                mcp = load_mcp_configs_from_file(mcp_json)
        tools = []
        if enabled:
            tools = [
                instantiate_tool_spec(spec)
                for spec in discover_tool_specs(
                    [path / str(tools_dir) for tools_dir in inputs["tools"]],
                    plugin_name=manifest.name,
                    source=source,
                )
            ]
        result.append({
            "name": manifest.name,
            "version": manifest.version,
            "description": manifest.description,
            "enabled": enabled,
            "skills": skills,
            "commands": commands,
            "agents": agents,
            "hooks": hooks,
            "mcp": mcp,
            "tools": tools,
        })
    return result


# ---------------------------------------------------------------------------
# Canonical projection
# ---------------------------------------------------------------------------

def _norm_source(source: str) -> str:
    return "plugin" if source.startswith("plugin:") else source


def _skill_tuple(s):
    return (
        s.name, s.description, s.content, _norm_source(s.source), s.path, s.base_dir,
        s.command_name, s.display_name, tuple(s.aliases), s.user_invocable,
        s.disable_model_invocation, s.model, s.argument_hint,
    )


def _command_tuple(c):
    return (
        c.name, c.description, c.content, c.path, _norm_source(c.source), c.base_dir,
        c.argument_hint, c.when_to_use, c.version, c.model, c.effort,
        c.disable_model_invocation, c.user_invocable, c.is_skill, c.display_name,
    )


def _agent_tuple(a):
    return (
        a.name, a.description, a.system_prompt, tuple(a.tools or []),
        tuple(a.disallowed_tools or []), a.model, a.effort, a.permission_mode,
        a.max_turns, tuple(a.skills or []), a.mcp_servers, a.hooks, a.color,
        a.background, a.initial_prompt, a.memory, a.isolation, a.omit_claude_md,
        a.critical_system_reminder, tuple(a.required_mcp_servers or []),
        tuple(a.permissions or []), a.filename, a.base_dir, a.subagent_type,
        _norm_source(a.source),
    )


def _hook_tuple(hook):
    if isinstance(hook, dict):
        return tuple(sorted((str(k), v) for k, v in hook.items()))
    return tuple(sorted(hook.model_dump(mode="json").items()))


def _mcp_tuple(item):
    name, config = item
    return name, json.dumps(config.model_dump(mode="json"), sort_keys=True)


def _tool_tuple(t):
    return (
        t.name, t.description,
        json.dumps(t.to_api_schema()["input_schema"], sort_keys=True),
    )


def _canonical_plugin(p) -> dict:
    return {
        "name": p["name"] if isinstance(p, dict) else p.manifest.name,
        "version": p["version"] if isinstance(p, dict) else p.manifest.version,
        "description": p["description"] if isinstance(p, dict) else p.manifest.description,
        "enabled": p["enabled"] if isinstance(p, dict) else p.enabled,
        "skills": sorted(_skill_tuple(s) for s in (p["skills"] if isinstance(p, dict) else p.skills)),
        "commands": sorted(_command_tuple(c) for c in (p["commands"] if isinstance(p, dict) else p.commands)),
        "agents": sorted(_agent_tuple(a) for a in (p["agents"] if isinstance(p, dict) else p.agents)),
        "hooks": sorted(
            (event, sorted(_hook_tuple(h) for h in hooks))
            for event, hooks in (p["hooks"] if isinstance(p, dict) else p.hooks).items()
        ),
        "mcp": sorted(_mcp_tuple(item) for item in (p["mcp"] if isinstance(p, dict) else p.mcp_servers).items()),
        "tools": sorted(_tool_tuple(t) for t in (p["tools"] if isinstance(p, dict) else p.tools)),
    }


def _canonical_old(plugins) -> list[dict]:
    return [_canonical_plugin(p) for p in plugins]


def _canonical_new(plugins) -> list[dict]:
    return [_canonical_plugin(p) for p in plugins]


def _assert_equivalent(settings, cwd):
    old = _canonical_old(load_plugins(settings, cwd))
    new = _canonical_new(_new_path_load(settings, cwd))
    assert old == new, f"canonical mismatch:\nold={json.dumps(old, indent=2, default=str)}\nnew={json.dumps(new, indent=2, default=str)}"
    return old, new


# ---------------------------------------------------------------------------
# 1. Same config -> same loaded plugin info
# ---------------------------------------------------------------------------

def test_standard_plugin_equivalent(project):
    proj, root = project
    _write_plugin(root)
    _assert_equivalent(_settings(), proj)


def test_direct_skill_at_plugin_root(project):
    proj, root = project
    plugin_dir = root / "directskill"
    _write_file(plugin_dir / "plugin.json", json.dumps({"name": "directskill", "description": "d"}))
    _write_file(plugin_dir / "SKILL.md", "---\nname: directskill\ndescription: Direct skill\n---\nBody.\n")
    _assert_equivalent(_settings(), proj)


def test_structured_hooks_fallback(project):
    proj, root = project
    plugin_dir = root / "demo"
    _write_plugin(root)
    _write_file(plugin_dir / "hooks.json", json.dumps({}))
    _write_file(plugin_dir / "hooks" / "hooks.json", json.dumps(STRUCTURED_HOOKS))
    _assert_equivalent(_settings(), proj)


def test_mcp_dotfile_fallback(project):
    proj, root = project
    plugin_dir = root / "demo"
    _write_plugin(root)
    (plugin_dir / "mcp.json").unlink()
    _write_file(plugin_dir / ".mcp.json", json.dumps(MCP_CONFIG))
    _assert_equivalent(_settings(), proj)


def test_manifest_commands_dict_and_custom_dirs(project):
    proj, root = project
    plugin_dir = root / "demo"
    _write_plugin(
        root,
        commands={
            "greet": {"description": "Inline greet", "content": "Just greet."},
            "fromfile": {"source": "commands/foo.md"},
        },
        agents="custom_agents",
        skills_dir="custom_skills",
    )
    _write_file(plugin_dir / "custom_agents" / "extra.md", AGENT_REVIEWER)
    _write_file(plugin_dir / "custom_skills" / "extra" / "SKILL.md", SKILL_HELLO)
    _assert_equivalent(_settings(), proj)


def test_disabled_plugin(project):
    proj, root = project
    _write_plugin(root)
    _assert_equivalent(_settings(enabled_plugins={"demo": False}), proj)


def test_project_plugins_disallowed(project):
    proj, root = project
    _write_plugin(root)
    old, new = _assert_equivalent(_settings(allow_project_plugins=False), proj)
    assert old == [] and new == []


def test_broken_plugin_json_skipped(project):
    proj, root = project
    _write_plugin(root)
    broken = root / "broken"
    _write_file(broken / "plugin.json", "{not json")
    _assert_equivalent(_settings(), proj)


def test_broken_skill_frontmatter(project):
    proj, root = project
    plugin_dir = root / "demo"
    _write_plugin(root)
    _write_file(plugin_dir / "skills" / "bad" / "SKILL.md", "---\nname: [unclosed\ndescription: x\n---\nBody.\n")
    _assert_equivalent(_settings(), proj)


def test_new_path_sources_are_plugin_prefixed(project):
    """Known design difference: the new path marks sources as plugin:<name>."""
    proj, root = project
    _write_plugin(root)
    new = _new_path_load(_settings(), proj)
    assert new
    for p in new:
        for s in p["skills"]:
            assert s.source == f"plugin:{p['name']}"
        for c in p["commands"]:
            assert c.source == f"plugin:{p['name']}"
        # agents keep the legacy "plugin" value until phase 3 (Literal widening)
        for a in p["agents"]:
            assert a.source == "plugin"
        for spec in discover_tool_specs(
            [root / p["name"] / "tools"], plugin_name=p["name"], source=f"plugin:{p['name']}"
        ):
            assert spec.source == f"plugin:{p['name']}"


# ---------------------------------------------------------------------------
# 2. Config mutations -> same visible behavior on both paths
# ---------------------------------------------------------------------------

def test_mutate_manifest_description(project):
    proj, root = project
    plugin_dir = _write_plugin(root)
    _assert_equivalent(_settings(), proj)
    _write_file(plugin_dir / "plugin.json", json.dumps({"name": "demo", "description": "second"}))
    old, new = _assert_equivalent(_settings(), proj)
    assert old[0]["description"] == "second" and new[0]["description"] == "second"


def test_mutate_add_plugin_dir(project):
    proj, root = project
    _write_plugin(root, name="demo")
    _assert_equivalent(_settings(), proj)
    _write_plugin(root, name="new-plugin", description="brand new")
    old, new = _assert_equivalent(_settings(), proj)
    assert [p["name"] for p in old] == [p["name"] for p in new] == ["demo", "new-plugin"]


def test_mutate_delete_plugin_dir(project):
    proj, root = project
    plugin_dir = _write_plugin(root)
    _assert_equivalent(_settings(), proj)
    import shutil

    shutil.rmtree(plugin_dir)
    old, new = _assert_equivalent(_settings(), proj)
    assert old == [] and new == []


def test_mutate_add_skill_file(project):
    proj, root = project
    plugin_dir = _write_plugin(root)
    _assert_equivalent(_settings(), proj)
    _write_file(plugin_dir / "skills" / "newskill" / "SKILL.md", "---\nname: newskill\ndescription: New skill\n---\nBody.\n")
    old, new = _assert_equivalent(_settings(), proj)
    assert len(old[0]["skills"]) == len(new[0]["skills"]) == 3


def test_mutate_edit_command_content(project):
    proj, root = project
    plugin_dir = _write_plugin(root)
    _assert_equivalent(_settings(), proj)
    _write_file(plugin_dir / "commands" / "foo.md", "---\ndescription: Foo command\n---\nEdited body.\n")
    old, new = _assert_equivalent(_settings(), proj)
    foo_old = next(c for c in old[0]["commands"] if c[0] == "demo:foo")
    foo_new = next(c for c in new[0]["commands"] if c[0] == "demo:foo")
    assert foo_old[2] == "Edited body." and foo_new[2] == "Edited body."


def test_mutate_toggle_enabled(project):
    proj, root = project
    _write_plugin(root)
    _assert_equivalent(_settings(), proj)
    old, new = _assert_equivalent(_settings(enabled_plugins={"demo": False}), proj)
    assert old[0]["enabled"] is False and new[0]["enabled"] is False
    assert old[0]["tools"] == [] and new[0]["tools"] == []


# ---------------------------------------------------------------------------
# 3. contributes-form manifest (new style) — twin equivalence
# ---------------------------------------------------------------------------

def test_contributes_twin_equivalent(project):
    proj, root = project
    _write_plugin(root, name="demo")
    twin_dir = root / "demo"
    legacy_inventory = _canonical_new(_new_path_load(_settings(), proj))
    assert len(legacy_inventory) == 1

    twin = root / "twin"
    twin_manifest = {
        "name": "twin",
        "description": "first",
        "contributes": [
            {"point": "skills", "path": "skills"},
            {"point": "commands", "path": "commands"},
            {"point": "agents", "path": "agents"},
            {"point": "tools", "path": "tools"},
            {"point": "hooks", "path": "hooks.json"},
            {"point": "mcp", "path": "mcp.json"},
        ],
    }
    _write_file(twin / "plugin.json", json.dumps(twin_manifest))
    for sub in ("skills", "commands", "agents", "tools"):
        import shutil

        shutil.copytree(twin_dir / sub, twin / sub)
    _write_file(twin / "hooks.json", json.dumps(FLAT_HOOKS))
    _write_file(twin / "mcp.json", json.dumps(MCP_CONFIG))

    inventory = _canonical_new(_new_path_load(_settings(), proj))
    assert [p["name"] for p in inventory] == ["demo", "twin"]
    legacy_entry = inventory[0]
    twin_entry = inventory[1]
    assert legacy_entry["name"] == "demo" and twin_entry["name"] == "twin"

    def _relativize(obj, root: str, name: str):
        if isinstance(obj, str):
            return obj.replace(root, "<root>").replace(f"{name}:", "<plugin>:")
        if isinstance(obj, tuple):
            return tuple(_relativize(x, root, name) for x in obj)
        if isinstance(obj, list):
            return [_relativize(x, root, name) for x in obj]
        if isinstance(obj, dict):
            return {k: _relativize(v, root, name) for k, v in obj.items()}
        return obj

    for domain in ("skills", "commands", "agents", "hooks", "mcp", "tools"):
        assert _relativize(legacy_entry[domain], str(twin_dir), "demo") == _relativize(
            twin_entry[domain], str(twin), "twin"
        ), domain


def test_contributes_custom_paths_loaded(project):
    """New-style manifest with non-default paths: only the new path sees them."""
    proj, root = project
    twin = root / "styled"
    _write_file(
        twin / "plugin.json",
        json.dumps({
            "name": "styled",
            "description": "styled",
            "contributes": [
                {"point": "skills", "path": "mydir/skills"},
                {"point": "commands", "path": "mydir/commands"},
            ],
        }),
    )
    _write_file(twin / "mydir" / "skills" / "hello" / "SKILL.md", SKILL_HELLO)
    _write_file(twin / "mydir" / "commands" / "foo.md", COMMAND_FOO)
    inventory = _canonical_new(_new_path_load(_settings(), proj))
    assert len(inventory) == 1
    assert [s[0] for s in inventory[0]["skills"]] == ["hello"]
    assert [c[0] for c in inventory[0]["commands"]] == ["styled:foo"]


# ---------------------------------------------------------------------------
# 4. Runtime assembly entry (ui.runtime): new path vs legacy rollback adapter
# ---------------------------------------------------------------------------

def test_runtime_resources_match_legacy_adapter(project):
    """The assembly entry in ui.runtime produces the same resource set as the
    legacy rollback adapter (same config, same content)."""
    from openharness.ui.runtime import (
        legacy_resource_loader,
        load_resources,
    )

    proj, root = project
    _write_plugin(root)
    settings = _settings()

    new = load_resources(settings, proj)
    legacy = legacy_resource_loader(settings, proj)

    assert sorted(_skill_tuple(s) for s in new.skills) == sorted(
        _skill_tuple(s) for s in legacy.skills
    )
    assert sorted(_command_tuple(c) for c in new.commands) == sorted(
        _command_tuple(c) for c in legacy.commands
    )
    assert sorted(_agent_tuple(a) for a in new.agents) == sorted(
        _agent_tuple(a) for a in legacy.agents
    )
    assert sorted(_tool_tuple(t) for t in new.tools) == sorted(
        _tool_tuple(t) for t in legacy.tools
    )
    assert sorted(
        (name, sorted((event, sorted(_hook_tuple(h) for h in hooks)) for event, hooks in hooks_by_event.items()))
        for name, hooks_by_event in new.plugin_hooks.items()
    ) == sorted(
        (name, sorted((event, sorted(_hook_tuple(h) for h in hooks)) for event, hooks in hooks_by_event.items()))
        for name, hooks_by_event in legacy.plugin_hooks.items()
    )
    assert sorted(_mcp_tuple(item) for item in new.mcp_servers.items()) == sorted(
        _mcp_tuple(item) for item in legacy.mcp_servers.items()
    )
    assert [(m[0].name, m[2]) for m in new.manifests] == [("demo", True)]
