"""L2 assembly layer: per-domain resource loading (ResourceSnapshot draft).

The orchestration here is the new loading path's entry: plugin discovery →
manifests (absolute-path slots, enabled policy) → per-domain unified loaders →
RuntimeResources.  The legacy loader (openharness.plugins.loader.load_plugins)
remains available via :func:`legacy_resource_loader` for instant rollback.
Parsing semantics are identical to the legacy implementation (see the
per-domain loaders).

RuntimeResources is the resource manager orchestrator: it collects loaded
resources from all sources and builds the usable products (registries /
lookups / merged configs).  It does not parse files itself; parsing lives in
each resource domain's own loaders.  Resource kinds are extensible through
:mod:`openharness.ui.resources`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from openharness.commands.loader import load_commands_from_plugins
from openharness.coordinator.agent_definitions import (
    AgentDefinition,
    AgentRegistry,
    load_agents_from_plugins,
)
from openharness.hooks.loader import (
    HookRegistry,
    load_hook_registry_from_sources,
    load_plugin_hooks_from_plugins,
)
from openharness.mcp.config import load_mcp_configs, load_mcp_configs_from_file
from openharness.plugins.discovery import discover_plugin_manifests, enabled_manifests
from openharness.plugins.schemas import PluginManifestV2
from openharness.plugins.types import PluginCommandDefinition
from openharness.skills.loader import load_skills_from_plugins
from openharness.skills.registry import SkillRegistry
from openharness.skills.types import SkillDefinition
from openharness.tools.base import BaseTool
from openharness.tools.loader import load_tools
from openharness.ui.resources.registry import (
    ResourceLoadContext,
    ResourceKind,
    get_resource_kinds,
    iter_resource_kinds,
    register_resource_kind,
    unregister_resource_kind,
)

logger = logging.getLogger(__name__)

#: Canonical switch lives in :mod:`openharness.config.resource_version`;
#: re-exported here for existing callers.
from openharness.config.resource_version import ENV_V2_SWITCH as _ENV_V2_SWITCH
from openharness.config.resource_version import v2_enabled


#: Explicit product attributes kept for built-in resource kinds.
_PRODUCT_ATTRS = {
    "skills": "skill_registry",
    "agents": "agent_registry",
    "hooks": "hook_registry",
    "mcp": "mcp_configs",
}


@dataclass
class RuntimeResources:
    """Resource set produced by the assembly layer (ResourceSnapshot draft).

    Raw loaded resources are grouped by domain; each item carries its own
    ``source`` marker. ``plugin_hooks`` is keyed by enabled plugin name;
    ``mcp_servers`` already merges settings and plugin configs with the legacy
    ``<plugin>:<server>`` naming.

    Usable products (assembled from all sources) are exposed separately:
    ``skill_registry``, ``agent_registry``, ``hook_registry``, ``mcp_configs``
    and ``products`` (kind name -> product, including extension kinds).
    """

    skills: list[SkillDefinition] = field(default_factory=list)
    commands: list[PluginCommandDefinition] = field(default_factory=list)
    agents: list[AgentDefinition] = field(default_factory=list)
    tools: list[BaseTool] = field(default_factory=list)
    plugin_hooks: dict[str, dict[str, list]] = field(default_factory=dict)
    mcp_servers: dict[str, object] = field(default_factory=dict)
    manifests: list[tuple[PluginManifestV2, Path, bool]] = field(default_factory=list)

    # Usable products (full-source, assembled by the orchestration layer).
    products: dict[str, object] = field(default_factory=dict)
    skill_registry: SkillRegistry | None = None
    agent_registry: AgentRegistry | None = None
    hook_registry: HookRegistry | None = None
    mcp_configs: dict[str, object] = field(default_factory=dict)
    # Items registered into this resource set after assembly (extension kinds).
    extra_resources: dict[str, list[object]] = field(default_factory=dict)

    def get_product(self, name: str, default: object = None) -> object:
        """Return the product registered for a resource kind."""
        return self.products.get(name, default)

    def register_product(self, name: str, product: object) -> None:
        """Register (or replace) a product by resource-kind name."""
        self.products[name] = product
        attr = _PRODUCT_ATTRS.get(name)
        if attr is not None:
            setattr(self, attr, product)

    def register_resource(self, kind: str, item: object) -> None:
        """Register an additional resource item into this resource set.

        Built-in kinds append to their raw list and refresh the corresponding
        product when possible; unknown kinds are stored in ``extra_resources``.
        Used for extension/hot-reload registration; items carry their own
        ``source`` marker.
        """
        if kind in ("skills", "commands", "agents", "tools"):
            raw_list = getattr(self, kind)
            raw_list.append(item)
            if kind in ("commands", "tools"):
                product = self.products.get(kind)
                if isinstance(product, list) and product is not raw_list:
                    product.append(item)
        else:
            items = self.extra_resources.setdefault(kind, [])
            items.append(item)
            product = self.products.get(kind)
            if isinstance(product, list) and product is not items:
                product.append(item)

        if kind == "skills" and self.skill_registry is not None:
            try:
                self.skill_registry.register(item)  # type: ignore[arg-type]
            except Exception:  # pragma: no cover - defensive
                logger.debug("Failed to refresh skill registry", exc_info=True)
        elif kind == "agents" and self.agent_registry is not None:
            try:
                self.agent_registry.register(item)  # type: ignore[arg-type]
            except Exception:  # pragma: no cover - defensive
                logger.debug("Failed to refresh agent registry", exc_info=True)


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

    Orchestrates plugin discovery (manifests with absolute-path slots and
    enabled policy) and the per-domain loaders, then builds the usable products
    (full-source skill registry, agent registry, hook registry, merged MCP
    configs, plus any registered extension resource kinds).  Parsing itself
    stays in each resource domain's loaders.
    """
    resources = RuntimeResources()

    entries = discover_plugin_manifests(settings, cwd, extra_roots=extra_plugin_roots)
    resources.manifests.extend(entries)
    enabled_plugins = enabled_manifests(entries)

    resources.skills.extend(load_skills_from_plugins(enabled_plugins))
    resources.commands.extend(load_commands_from_plugins(enabled_plugins))
    resources.agents.extend(load_agents_from_plugins(enabled_plugins))
    resources.plugin_hooks.update(load_plugin_hooks_from_plugins(enabled_plugins))
    resources.mcp_servers = load_mcp_configs(settings, enabled_plugins)
    if include_tools:
        resources.tools.extend(load_tools(plugins=enabled_plugins))

    ctx = ResourceLoadContext(
        settings=settings,
        cwd=str(cwd),
        extra_skill_dirs=tuple(str(path) for path in (extra_skill_dirs or ())),
        extra_plugin_roots=tuple(str(path) for path in (extra_plugin_roots or ())),
        include_tools=include_tools,
        manifests=tuple(entries),
        enabled_manifests=tuple(enabled_plugins),
        resources=resources,
    )
    for kind in iter_resource_kinds():
        if kind.loader is None:
            continue
        try:
            product = kind.loader(ctx)
        except Exception:  # pragma: no cover - defensive
            logger.debug("Resource kind %s failed to build product", kind.name, exc_info=True)
            continue
        resources.register_product(kind.name, product)

    return resources


# ---------------------------------------------------------------------------
# Built-in resource-kind loaders (registered at import through the same API
# extension kinds use).  They only orchestrate existing domain functions.
# ---------------------------------------------------------------------------


def _skills_product_loader(ctx: ResourceLoadContext) -> SkillRegistry:
    from openharness.skills.loader import assemble_skill_registry

    return assemble_skill_registry(
        ctx.cwd or None,
        extra_skill_dirs=ctx.extra_skill_dirs or None,
        settings=ctx.settings,
        plugin_skills=ctx.resources.skills,
    )


def _commands_product_loader(ctx: ResourceLoadContext) -> list[PluginCommandDefinition]:
    return list(ctx.resources.commands)


def _agents_product_loader(ctx: ResourceLoadContext) -> AgentRegistry:
    from openharness.coordinator.agent_definitions import assemble_agent_registry

    return assemble_agent_registry(plugin_agents=ctx.resources.agents)


def _tools_product_loader(ctx: ResourceLoadContext) -> list[BaseTool]:
    return list(ctx.resources.tools)


def _hooks_product_loader(ctx: ResourceLoadContext) -> HookRegistry:
    from openharness.hooks.loader import assemble_hook_registry

    return assemble_hook_registry(ctx.settings, plugins=ctx.enabled_manifests)


def _mcp_product_loader(ctx: ResourceLoadContext) -> dict[str, object]:
    from openharness.mcp.config import assemble_mcp_configs

    return assemble_mcp_configs(ctx.settings, plugins=ctx.enabled_manifests)


def _register_builtin_resource_kinds() -> None:
    register_resource_kind("skills", _skills_product_loader, order=10)
    register_resource_kind("commands", _commands_product_loader, order=20)
    register_resource_kind("agents", _agents_product_loader, order=30)
    register_resource_kind("tools", _tools_product_loader, order=40)
    register_resource_kind("hooks", _hooks_product_loader, order=50)
    register_resource_kind("mcp", _mcp_product_loader, order=60)


_register_builtin_resource_kinds()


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
