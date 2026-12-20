"""Load MCP server config from settings and plugins."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from openharness.plugins.fields import register_plugin_field
from openharness.plugins.types import LoadedPlugin


def load_mcp_server_configs(settings, plugins: list[LoadedPlugin]) -> dict[str, object]:
    """Merge settings and plugin MCP server configs."""
    servers = dict(settings.mcp_servers)
    for plugin in plugins:
        if not plugin.enabled:
            continue
        for name, config in plugin.mcp_servers.items():
            servers.setdefault(f"{plugin.manifest.name}:{name}", config)
    return servers


def load_mcp_configs_from_file(path: Path) -> dict[str, object]:
    """Load MCP server configuration from one JSON file.

    Faithful port of the legacy ``plugins.loader._load_plugin_mcp``: returns an
    empty dict when the file does not exist, otherwise the parsed
    ``mcpServers`` mapping.
    """
    if not path.exists():
        return {}
    from openharness.mcp.types import McpJsonConfig

    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed = McpJsonConfig.model_validate(raw)
    return parsed.mcpServers


# ---------------------------------------------------------------------------
# Plugin manifest field owned by the mcp domain (registered on import)
# ---------------------------------------------------------------------------


def _mcp_file_field_slots(value, ctx):
    return {"mcp": ctx.resolve_paths(value)}


register_plugin_field("mcp_file", default="mcp.json", slots=_mcp_file_field_slots)


# ---------------------------------------------------------------------------
# Unified mcp entry (settings + plugin manifests -> merged server table)
# ---------------------------------------------------------------------------


def load_mcp_configs(settings, plugins=None) -> dict[str, object]:
    """Merge settings and plugin MCP configs with legacy semantics.

    Settings entries win (``setdefault``); plugin entries are namespaced as
    ``<plugin>:<server>``; each plugin falls back to ``<root>/.mcp.json`` when
    its declared mcp files yield nothing.
    """
    servers: dict[str, object] = dict(settings.mcp_servers)
    for manifest in plugins or ():
        configs: dict[str, object] = {}
        slots = getattr(manifest, "slots", None) or {}
        for mcp_file in slots.get("mcp", []) or []:
            configs.update(load_mcp_configs_from_file(Path(str(mcp_file))))
        if not configs:
            plugin_root = getattr(manifest, "plugin_root", None)
            if plugin_root is not None:
                dotfile = Path(str(plugin_root)) / ".mcp.json"
                if dotfile.exists():
                    configs = load_mcp_configs_from_file(dotfile)
        for name, config in configs.items():
            servers.setdefault(f"{manifest.name}:{name}", config)
    return servers


# ---------------------------------------------------------------------------
# Three-layer mcp configs (load entries with provenance -> pure merge -> assemble)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class McpConfigEntry:
    """One MCP server config with provenance (new loading path)."""

    name: str
    config: object
    source: str  # "settings" | "user" | "plugin:<name>"
    base_dir: str | None = None


def load_mcp_config_entries(settings=None, *, files=None, plugins=None) -> list[McpConfigEntry]:
    """Unified intermediate: load MCP server config entries from every form.

    Settings form first (source="settings"), then files (source="user"), then
    plugin manifests (source="plugin:<name>", including the legacy .mcp.json
    fallback). No merging/namespacing happens here.
    """
    entries: list[McpConfigEntry] = []
    if settings is not None:
        for name, config in (getattr(settings, "mcp_servers", None) or {}).items():
            entries.append(McpConfigEntry(name=name, config=config, source="settings"))
    for file_path in files or ():
        for name, config in load_mcp_configs_from_file(Path(str(file_path))).items():
            entries.append(McpConfigEntry(name=name, config=config, source="user", base_dir=str(Path(file_path).parent)))
    for manifest in plugins or ():
        slots = getattr(manifest, "slots", None) or {}
        configs: dict[str, object] = {}
        for mcp_file in slots.get("mcp", []) or []:
            configs.update(load_mcp_configs_from_file(Path(str(mcp_file))))
        if not configs:
            plugin_root = getattr(manifest, "plugin_root", None)
            if plugin_root is not None:
                dotfile = Path(str(plugin_root)) / ".mcp.json"
                if dotfile.exists():
                    configs = load_mcp_configs_from_file(dotfile)
        for name, config in configs.items():
            entries.append(McpConfigEntry(name=name, config=config, source=f"plugin:{manifest.name}"))
    return entries


def build_mcp_configs(entries) -> dict[str, object]:
    """Pure merge layer with legacy semantics.

    Settings entries are assigned first (settings win), then user files with
    setdefault, then plugin entries namespaced as ``<plugin>:<name>`` with
    setdefault (plugins never override existing keys).
    """
    merged: dict[str, object] = {}
    for entry in entries or ():
        if entry.source == "settings":
            merged[entry.name] = entry.config
        elif entry.source.startswith("plugin:"):
            plugin_name = entry.source[len("plugin:"):]
            merged.setdefault(f"{plugin_name}:{entry.name}", entry.config)
        else:
            merged.setdefault(entry.name, entry.config)
    return merged


def assemble_mcp_configs(settings=None, *, files=None, plugins=None) -> dict[str, object]:
    """v2 one-step entry: load all MCP config forms and merge them."""
    return build_mcp_configs(load_mcp_config_entries(settings=settings, files=files, plugins=plugins))
