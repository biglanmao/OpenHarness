"""Load hooks from settings."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from openharness.hooks.events import HookEvent
from openharness.hooks.schemas import HookDefinition
from openharness.plugins.fields import register_plugin_field


class HookRegistry:
    """Store hooks grouped by event."""

    def __init__(self) -> None:
        self._hooks: dict[HookEvent, list[HookDefinition]] = defaultdict(list)

    def register(self, event: HookEvent, hook: HookDefinition) -> None:
        """Register one hook."""
        self._hooks[event].append(hook)

    def get(self, event: HookEvent) -> list[HookDefinition]:
        """Return hooks registered for an event, ordered by priority.

        Hooks with a higher ``priority`` run first. ``sorted`` is stable, so
        hooks sharing the same priority keep their registration order.
        """
        hooks = self._hooks.get(event, [])
        return sorted(hooks, key=lambda hook: -getattr(hook, "priority", 0))

    def summary(self) -> str:
        """Return a human-readable hook summary."""
        lines: list[str] = []
        for event in HookEvent:
            hooks = self.get(event)
            if not hooks:
                continue
            lines.append(f"{event.value}:")
            for hook in hooks:
                matcher = getattr(hook, "matcher", None)
                detail = getattr(hook, "command", None) or getattr(hook, "prompt", None) or getattr(hook, "url", None) or ""
                suffix = f" matcher={matcher}" if matcher else ""
                priority = getattr(hook, "priority", 0)
                if priority:
                    suffix += f" priority={priority}"
                lines.append(f"  - {hook.type}{suffix}: {detail}")
        return "\n".join(lines)


def load_hook_registry(settings, plugins=None) -> HookRegistry:
    """Load hooks from the current settings object."""
    registry = HookRegistry()
    for raw_event, hooks in settings.hooks.items():
        try:
            event = HookEvent(raw_event)
        except ValueError:
            continue
        for hook in hooks:
            registry.register(event, hook)
    for plugin in plugins or []:
        if not plugin.enabled:
            continue
        for raw_event, hooks in plugin.hooks.items():
            try:
                event = HookEvent(raw_event)
            except ValueError:
                continue
            for hook in hooks:
                registry.register(event, hook)
    return registry


def load_hook_registry_from_sources(
    settings,
    plugin_hooks: dict[str, dict[str, list]] | None = None,
) -> HookRegistry:
    """Build a hook registry from settings and per-plugin hook dicts.

    Same registration semantics as :func:`load_hook_registry`, but consumes
    hook-domain objects (keyed by plugin name, already enabled-filtered)
    instead of ``LoadedPlugin`` instances.
    """
    registry = HookRegistry()
    for raw_event, hooks in settings.hooks.items():
        try:
            event = HookEvent(raw_event)
        except ValueError:
            continue
        for hook in hooks:
            registry.register(event, hook)
    for _plugin_name, hooks_by_event in (plugin_hooks or {}).items():
        for raw_event, hooks in hooks_by_event.items():
            try:
                event = HookEvent(raw_event)
            except ValueError:
                continue
            for hook in hooks:
                registry.register(event, hook)
    return registry


def load_flat_hooks_file(path: Path) -> dict[str, list]:
    """Load hooks from a flat hooks.json file.

    Faithful port of the legacy ``plugins.loader._load_plugin_hooks``: the file
    is parsed with ``json.loads`` (no error tolerance) and each hook is
    validated into its typed HookDefinition model.
    """
    if not path.exists():
        return {}
    from openharness.hooks.schemas import (
        AgentHookDefinition,
        CommandHookDefinition,
        HttpHookDefinition,
        PromptHookDefinition,
    )

    raw = json.loads(path.read_text(encoding="utf-8"))
    parsed: dict[str, list] = {}
    for event, hooks in raw.items():
        parsed[event] = []
        for hook in hooks:
            hook_type = hook.get("type")
            if hook_type == "command":
                parsed[event].append(CommandHookDefinition.model_validate(hook))
            elif hook_type == "prompt":
                parsed[event].append(PromptHookDefinition.model_validate(hook))
            elif hook_type == "http":
                parsed[event].append(HttpHookDefinition.model_validate(hook))
            elif hook_type == "agent":
                parsed[event].append(AgentHookDefinition.model_validate(hook))
    return parsed


def load_structured_hooks_file(path: Path, plugin_root: Path) -> dict[str, list]:
    """Load hooks from structured hooks.json format.

    Faithful port of the legacy ``plugins.loader._load_plugin_hooks_structured``:
    output entries remain plain dicts with the same keys
    (type/command/matcher/timeout), including ``${CLAUDE_PLUGIN_ROOT}``
    substitution.
    """
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    hooks_data = raw.get("hooks", raw)
    if not isinstance(hooks_data, dict):
        return {}
    parsed: dict[str, list] = {}
    for event, entries in hooks_data.items():
        if not isinstance(entries, list):
            continue
        parsed[event] = []
        for entry in entries:
            hook_list = entry.get("hooks", [])
            matcher = entry.get("matcher", "")
            for hook in hook_list:
                cmd = hook.get("command", "")
                cmd = cmd.replace("${CLAUDE_PLUGIN_ROOT}", str(plugin_root))
                parsed[event].append({
                    "type": hook.get("type", "command"),
                    "command": cmd,
                    "matcher": matcher,
                    "timeout": hook.get("timeout"),
                })
    return parsed


# ---------------------------------------------------------------------------
# Plugin manifest field owned by the hooks domain (registered on import)
# ---------------------------------------------------------------------------


def _hooks_file_field_slots(value, ctx):
    return {"hooks": ctx.resolve_paths(value)}


register_plugin_field("hooks_file", default="hooks.json", slots=_hooks_file_field_slots)


# ---------------------------------------------------------------------------
# Unified hooks entry (plugin manifests -> per-plugin hook maps / registry)
# ---------------------------------------------------------------------------


def load_plugin_hooks_from_plugins(plugins) -> dict[str, dict[str, list]]:
    """Load hook dicts contributed by plugin manifests, keyed by plugin name."""
    result: dict[str, dict[str, list]] = {}
    for manifest in plugins or ():
        hooks: dict[str, list] = {}
        slots = getattr(manifest, "slots", None) or {}
        for hooks_file in slots.get("hooks", []) or []:
            hooks.update(load_flat_hooks_file(Path(str(hooks_file))))
        if not hooks:
            plugin_root = getattr(manifest, "plugin_root", None)
            if plugin_root is not None:
                hooks_dir_file = Path(str(plugin_root)) / "hooks" / "hooks.json"
                if hooks_dir_file.exists():
                    hooks = load_structured_hooks_file(hooks_dir_file, Path(str(plugin_root)))
        result[manifest.name] = hooks
    return result


def load_hook_registry_from_plugins(settings, plugins=None) -> HookRegistry:
    """Build a hook registry from settings + plugin manifests (already enabled-filtered)."""
    return load_hook_registry_from_sources(settings, load_plugin_hooks_from_plugins(plugins))
