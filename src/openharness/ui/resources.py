"""L2 assembly layer: per-domain resource loading (ResourceSnapshot draft).

The orchestration here is the new loading path's entry: plugin discovery →
manifests (absolute-path slots, enabled policy) → per-domain unified loaders →
RuntimeResources.  The legacy loader (openharness.plugins.loader.load_plugins)
remains available via :func:`legacy_resource_loader` for instant rollback.
Parsing semantics are identical to the legacy implementation (see the
per-domain loaders).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from openharness.commands.loader import load_commands_from_plugins
from openharness.coordinator.agent_definitions import AgentDefinition, load_agents
from openharness.hooks.loader import load_plugin_hooks_from_plugins
from openharness.mcp.config import load_mcp_configs, load_mcp_configs_from_file
from openharness.plugins.discovery import discover_plugin_manifests, enabled_manifests
from openharness.plugins.schemas import PluginManifestV2
from openharness.plugins.types import PluginCommandDefinition
from openharness.skills.loader import load_skills
from openharness.skills.types import SkillDefinition
from openharness.tools.base import BaseTool
from openharness.tools.loader import load_tools

#: User-set environment switch for the new (v2) resource-loading chain.
#: Code never sets or defaults this variable; the user/operator sets it per
#: process. Unset (default) means every entry point keeps the legacy chain.
_ENV_V2_SWITCH = "OPENHARNESS_RESOURCE_V2"


def v2_enabled() -> bool:
    """Return True when the user opted into the v2 resource-loading chain."""
    return os.environ.get(_ENV_V2_SWITCH, "").strip().lower() in {"1", "true", "yes"}


@dataclass
class RuntimeResources:
    """Resource set produced by the assembly layer (ResourceSnapshot draft).

    Resources are grouped by domain; each item carries its own ``source``
    marker. ``plugin_hooks`` is keyed by enabled plugin name; ``mcp_servers``
    already merges settings and plugin configs with the legacy
    ``<plugin>:<server>`` naming.
    """

    skills: list[SkillDefinition] = field(default_factory=list)
    commands: list[PluginCommandDefinition] = field(default_factory=list)
    agents: list[AgentDefinition] = field(default_factory=list)
    tools: list[BaseTool] = field(default_factory=list)
    plugin_hooks: dict[str, dict[str, list]] = field(default_factory=dict)
    mcp_servers: dict[str, object] = field(default_factory=dict)
    manifests: list[tuple[PluginManifestV2, Path, bool]] = field(default_factory=list)


def _plugin_mcp_configs(path: Path, mcp_files: list) -> dict[str, object]:
    """Load a plugin's MCP configs with the legacy fallback semantics."""
    merged: dict[str, object] = {}
    for mcp_file in mcp_files:
        merged.update(load_mcp_configs_from_file(path / str(mcp_file)))
    if not merged:
        mcp_json = path / ".mcp.json"
        if mcp_json.exists():
            merged = load_mcp_configs_from_file(mcp_json)
    return merged


def load_resources(
    settings,
    cwd: str | Path,
    *,
    extra_skill_dirs: Iterable[str | Path] = (),
    extra_plugin_roots: Iterable[str | Path] = (),
    include_tools: bool = True,
) -> RuntimeResources:
    """Assemble the runtime resource set (upper-layer, resource-oriented entry).

    Replaces the plugin-oriented ``load_plugins`` entry: the plugin layer only
    provides manifests (absolute-path slots, enabled policy applied); the upper
    layer calls each resource domain's unified loader once and groups results
    by resource domain.  Mirrors the legacy discovery flow (same roots, same
    enabled policy, same per-domain parsing).
    """
    del extra_skill_dirs  # handled by the skills registry path; kept for signature parity

    resources = RuntimeResources()

    entries = discover_plugin_manifests(settings, cwd, extra_roots=extra_plugin_roots)
    resources.manifests.extend(entries)
    enabled_plugins = enabled_manifests(entries)

    resources.skills.extend(load_skills(plugins=enabled_plugins))
    resources.commands.extend(load_commands_from_plugins(enabled_plugins))
    resources.agents.extend(load_agents(plugins=enabled_plugins))
    resources.plugin_hooks.update(load_plugin_hooks_from_plugins(enabled_plugins))
    resources.mcp_servers = load_mcp_configs(settings, enabled_plugins)
    if include_tools:
        resources.tools.extend(load_tools(plugins=enabled_plugins))
    return resources



def legacy_resource_loader(
    settings,
    cwd: str | Path,
    *,
    extra_skill_dirs: Iterable[str | Path] = (),
    extra_plugin_roots: Iterable[str | Path] = (),
    include_tools: bool = True,
) -> RuntimeResources:
    """Rollback adapter: produce a RuntimeResources from the legacy loader.

    Passing this to ``build_runtime(resource_loader=...)`` restores the exact
    legacy behavior (``load_plugins`` + ``load_mcp_server_configs`` + the old
    per-plugin registration inputs).
    """
    # Legacy loader is imported lazily so the new path's import graph has no
    # dependency on the old mechanism.
    from openharness.mcp.config import load_mcp_server_configs
    from openharness.plugins import load_plugins

    plugins = load_plugins(settings, cwd, extra_roots=extra_plugin_roots, include_tools=include_tools)
    return RuntimeResources(
        skills=[skill for plugin in plugins if plugin.enabled for skill in plugin.skills],
        commands=[command for plugin in plugins if plugin.enabled for command in plugin.commands],
        agents=[agent for plugin in plugins if plugin.enabled for agent in plugin.agents],
        tools=[tool for plugin in plugins if plugin.enabled for tool in plugin.tools],
        plugin_hooks={plugin.manifest.name: plugin.hooks for plugin in plugins if plugin.enabled},
        mcp_servers=load_mcp_server_configs(settings, plugins),
        manifests=[],
    )
