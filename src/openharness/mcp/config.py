"""Load MCP server config from settings and plugins."""

from __future__ import annotations

import json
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
