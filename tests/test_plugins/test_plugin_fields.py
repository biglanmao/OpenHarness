"""Tests for plugin-layer manifest field registration (openharness.plugins.fields).

Covers:
1. Built-in legacy fields are registered through the public registration API.
2. Loading a manifest validates through pydantic (dynamic model) and runs the
   registered slot callbacks to initialize attributes + absolute-path slots.
3. User-registered fields get the same treatment (types/defaults/validators/
   slots); unknown fields stay in model_extra; duplicate registration errors.
4. Explicit `contributes` entries override legacy field slots per point.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from openharness.plugins.fields import (
    get_plugin_fields,
    load_plugin_manifest,
    register_plugin_field,
    unregister_plugin_field,
)

# Built-in manifest fields are registered by their resource domain modules at
# import time (plugin layer itself knows no domain).
import openharness.commands.loader  # noqa: E402,F401  (registers "commands")
import openharness.coordinator.agent_definitions  # noqa: E402,F401  (registers "agents")
import openharness.hooks.loader  # noqa: E402,F401  (registers "hooks_file")
import openharness.mcp.config  # noqa: E402,F401  (registers "mcp_file")
import openharness.skills.loader  # noqa: E402,F401  (registers "skills_dir")
import openharness.tools.loader  # noqa: E402,F401  (registers "tools_dir")


def _write_manifest(root: Path, payload: dict) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    path = root / "plugin.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_builtin_fields_registered():
    names = set(get_plugin_fields())
    assert {"skills_dir", "tools_dir", "hooks_file", "mcp_file", "commands", "agents"} <= names


def test_manifest_initializes_attributes_and_slots(tmp_path):
    root = tmp_path / "demo"
    manifest_path = _write_manifest(
        root,
        {
            "name": "demo",
            "skills_dir": "custom_skills",
            "commands": {
                "greet": {"description": "Hi", "content": "Inline content"},
                "fromfile": {"source": "commands/foo.md"},
            },
            "agents": "custom_agents",
        },
    )
    manifest = load_plugin_manifest(manifest_path, root)

    # attributes initialized from registered fields
    assert manifest.skills_dir == "custom_skills"
    assert manifest.agents == "custom_agents"
    # defaults applied for absent fields
    assert manifest.tools_dir == "tools"
    assert manifest.hooks_file == "hooks.json"
    assert manifest.mcp_file == "mcp.json"

    slots = manifest.slots
    assert slots["skills"] == [str((root / "custom_skills").resolve())]
    assert slots["tools"] == [str((root / "tools").resolve())]
    assert slots["hooks"] == [str((root / "hooks.json").resolve())]
    assert slots["mcp"] == [str((root / "mcp.json").resolve())]
    assert slots["agents"] == [str((root / "custom_agents").resolve())]
    commands = slots["commands"]
    assert commands["greet"] == {"description": "Hi", "content": "Inline content"}
    assert commands["fromfile"] == {"source": str((root / "commands/foo.md").resolve())}


def test_custom_field_registration_validates_and_derives_slots(tmp_path):
    def _strip(value: list[str]) -> list[str]:
        return [item.strip() for item in value]

    def _slots(value: list[str], ctx):
        return {"prompts": [str(ctx.resolve(item)) for item in value]}

    register_plugin_field(
        "prompts",
        list[str],
        default=[],
        validator=_strip,
        slots=_slots,
    )
    try:
        root = tmp_path / "custom"
        manifest_path = _write_manifest(
            root,
            {"name": "custom", "prompts": [" a ", "b"], "unknown_key": 123},
        )
        manifest = load_plugin_manifest(manifest_path, root)

        assert manifest.prompts == ["a", "b"]
        assert manifest.slots["prompts"] == [
            str((root / "a").resolve()),
            str((root / "b").resolve()),
        ]
        # unregistered fields stay untouched in model_extra
        assert manifest.model_extra["unknown_key"] == 123

        # pydantic validation failure surfaces as ValidationError
        bad_root = tmp_path / "bad"
        bad_path = _write_manifest(bad_root, {"name": "bad", "prompts": [1, 2]})
        with pytest.raises(ValidationError):
            load_plugin_manifest(bad_path, bad_root)

        # duplicate registration is rejected
        with pytest.raises(ValueError):
            register_plugin_field("prompts")
    finally:
        unregister_plugin_field("prompts")


def test_contributes_override_legacy_slots(tmp_path):
    root = tmp_path / "twin"
    manifest_path = _write_manifest(
        root,
        {
            "name": "twin",
            "skills_dir": "legacy_skills",
            "contributes": [{"point": "skills", "path": "new/skills"}],
        },
    )
    manifest = load_plugin_manifest(manifest_path, root)
    assert manifest.slots["skills"] == [str((root / "new/skills").resolve())]
    # untouched points still use legacy defaults
    assert manifest.slots["tools"] == [str((root / "tools").resolve())]


def test_validate_false_accepts_raw_legacy_values(tmp_path):
    register_plugin_field(
        "legacy_widget",
        list[int],
        default=None,
        validate=False,
        slots=lambda value, ctx: {"widgets": [] if value is None else [value]},
    )
    try:
        root = tmp_path / "legacy"
        manifest_path = _write_manifest(
            root, {"name": "legacy", "legacy_widget": "raw-string"}
        )
        manifest = load_plugin_manifest(manifest_path, root)
        assert manifest.legacy_widget == "raw-string"
        assert manifest.slots["widgets"] == ["raw-string"]
    finally:
        unregister_plugin_field("legacy_widget")
