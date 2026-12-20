"""Plugin tool discovery for the tools resource domain.

Framework refactor (phase 1): discovery logic transplanted from
``openharness.plugins.loader`` (``_load_plugin_tools``). The module import
semantics are identical to the legacy implementation; the only change is that
this module produces ``ToolSpec`` descriptors instead of instantiating tools —
instantiation is deferred to registration (``instantiate_tool_spec``).
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

from openharness.plugins.fields import register_plugin_field

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ToolSpec:
    """A discovered plugin tool class descriptor.

    Carries the provenance of the tool and the entry point needed to
    instantiate it later; no ``BaseTool`` instance is created at load time.
    """

    name: str
    description: str
    module_name: str
    module_path: str
    entry_point: str
    source: str = "plugin"
    base_dir: str = ""


def discover_tool_specs(
    dirs,
    *,
    plugin_name: str = "plugin",
    source: str = "plugin",
) -> list[ToolSpec]:
    """Discover BaseTool subclasses in ``*.py`` files under ``dirs``.

    Faithful port of the legacy ``_load_plugin_tools`` discovery loop: modules
    are imported with the same naming scheme (``_plugin_tools_<name>_<stem>``),
    underscore-prefixed files are skipped, and per-file/per-class failures are
    logged and skipped. No tool is instantiated here.
    """
    from openharness.tools.base import BaseTool

    specs: list[ToolSpec] = []
    for tools_dir in dirs:
        if not Path(tools_dir).is_dir():
            continue
        for py_file in sorted(Path(tools_dir).glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            module_name = f"_plugin_tools_{plugin_name}_{py_file.stem}"
            try:
                module_spec = importlib.util.spec_from_file_location(module_name, py_file)
                if module_spec is None or module_spec.loader is None:
                    continue
                module = importlib.util.module_from_spec(module_spec)
                sys.modules[module_name] = module
                module_spec.loader.exec_module(module)
            except Exception:
                logger.debug("Failed to load plugin tool module %s", py_file, exc_info=True)
                continue

            for attr_name in dir(module):
                attr = getattr(module, attr_name, None)
                if (
                    isinstance(attr, type)
                    and issubclass(attr, BaseTool)
                    and attr is not BaseTool
                    and hasattr(attr, "name")
                    and hasattr(attr, "description")
                ):
                    specs.append(
                        ToolSpec(
                            name=attr.name,
                            description=attr.description,
                            module_name=module_name,
                            module_path=str(py_file),
                            entry_point=attr_name,
                            source=source,
                            base_dir=str(tools_dir),
                        )
                    )
                    logger.debug("Discovered plugin tool spec: %s from %s", attr.name, py_file)
    return specs


def instantiate_tool_spec(tool_spec: ToolSpec):
    """Instantiate a ``ToolSpec`` at registration time (deferred from discovery).

    The instance carries the spec provenance as dynamic attributes
    (``_plugin_source`` / ``_plugin_base_dir``) so consumers can group tools
    back to their origin plugin without re-discovering them.
    """
    module = sys.modules.get(tool_spec.module_name)
    if module is None:
        raise RuntimeError(f"Tool module not loaded: {tool_spec.module_name}")
    cls = getattr(module, tool_spec.entry_point)
    tool = cls()
    setattr(tool, "_plugin_source", tool_spec.source)
    setattr(tool, "_plugin_base_dir", tool_spec.base_dir)
    return tool


# ---------------------------------------------------------------------------
# Plugin manifest field owned by the tools domain (registered on import)
# ---------------------------------------------------------------------------


def _tools_dir_field_slots(value, ctx):
    return {"tools": ctx.resolve_paths(value)}


register_plugin_field("tools_dir", default="tools", slots=_tools_dir_field_slots)


# ---------------------------------------------------------------------------
# Unified tools entry (dirs and/or plugin manifests) -> instantiated tools
# ---------------------------------------------------------------------------


def load_tools_from_plugins(plugins) -> list:
    """Discover + instantiate tools contributed by plugin manifests."""
    specs: list[ToolSpec] = []
    for manifest in plugins or ():
        slots = getattr(manifest, "slots", None) or {}
        specs.extend(
            discover_tool_specs(
                slots.get("tools", []) or [],
                plugin_name=manifest.name,
                source=f"plugin:{manifest.name}",
            )
        )
    return [instantiate_tool_spec(spec) for spec in specs]


def load_tools_from_dirs(dirs, *, source: str = "plugin") -> list:
    """Discover + instantiate tools from plain directories."""
    if not dirs:
        return []
    if isinstance(dirs, (str, Path)):
        dirs = [dirs]
    specs = discover_tool_specs(dirs, plugin_name="plugin", source=source)
    return [instantiate_tool_spec(spec) for spec in specs]


def load_tools(dirs=None, plugins=None):
    """Unified tools entry: directories and/or plugin manifests -> BaseTool instances."""
    tools: list = []
    if dirs:
        tools.extend(load_tools_from_dirs(dirs))
    if plugins:
        tools.extend(load_tools_from_plugins(plugins))
    return tools
