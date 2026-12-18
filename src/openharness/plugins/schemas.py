"""Plugin manifest schemas."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel
from pydantic import ConfigDict, PrivateAttr


class PluginManifest(BaseModel):
    """Plugin manifest stored in plugin.json or .claude-plugin/plugin.json."""

    name: str
    version: str = "0.0.0"
    description: str = ""
    enabled_by_default: bool = True
    skills_dir: str = "skills"
    tools_dir: str = "tools"
    hooks_file: str = "hooks.json"
    mcp_file: str = "mcp.json"
    # Extended fields: optional author, commands, agents, etc.
    author: dict | None = None
    commands: str | list | dict | None = None
    agents: str | list | None = None
    skills: str | list | None = None
    hooks: str | dict | list | None = None


class Contribution(BaseModel):
    """One contribution declared by a plugin.

    ``point`` is an opaque extension-point name — the plugin discovery layer
    does not interpret it; the assembly layer resolves it against the
    extension-point registry. ``path`` is relative to the plugin root.
    """

    point: str
    path: str


class PluginManifestV2(BaseModel):
    """Extension-point based plugin manifest (coexists with legacy PluginManifest).

    Legacy manifest fields (skills_dir/tools_dir/hooks_file/mcp_file/commands/
    agents/...) are interpreted by the per-domain field registrations in
    ``openharness.plugins.fields`` (each domain registers its own legacy field
    and derives its slot declarations).  The legacy ``PluginManifest`` class
    remains in service for the old loading path until it is retired.
    """

    model_config = ConfigDict(extra="allow")

    name: str
    version: str = "0.0.0"
    description: str = ""
    enabled_by_default: bool = True
    author: dict | None = None
    contributes: list[Contribution] = []

    _slots: dict[str, object] = PrivateAttr(default_factory=dict)
    _plugin_root: Path | None = PrivateAttr(default=None)

    @property
    def plugin_root(self) -> Path | None:
        """Absolute plugin root directory (set when the manifest is loaded)."""
        return self._plugin_root

    def _set_plugin_root(self, root: Path) -> None:
        self._plugin_root = root

    @property
    def slots(self) -> dict[str, object]:
        """Slot declarations initialized by registered field callbacks.

        Populated by ``openharness.plugins.fields.load_plugin_manifest``; keys
        are slot points (e.g. ``skills``), values are absolute-path entries
        (or raw specs for ``commands`` / ``agents``).
        """
        return self._slots

    def _set_slots(self, slots: dict[str, object]) -> None:
        self._slots = slots

