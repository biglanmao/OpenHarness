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
# New loading layer (forms -> hook objects with source/base_dir) and a pure
# registration layer. Existing functions above stay untouched.
# ---------------------------------------------------------------------------


def _tag_hook(hook, source: str, base_dir: str | None = None):
    """Return *hook* with its provenance fields set (pydantic copy-on-write)."""
    if hasattr(hook, "model_copy"):
        return hook.model_copy(update={"source": source, "base_dir": base_dir})
    return hook


def _load_hooks_from_flat_file(path: Path, *, source: str, base_dir: str | None = None) -> dict[str, list]:
    """Load a flat hooks.json file and tag every hook with its provenance."""
    parsed = load_flat_hooks_file(path)
    return {
        event: [_tag_hook(hook, source, base_dir) for hook in hooks]
        for event, hooks in parsed.items()
    }


def _load_hooks_from_structured_file(path: Path, plugin_root: Path, *, source: str) -> dict[str, list]:
    """Load a structured hooks.json file (entries stay plain dicts this round;
    provenance is recorded per entry under the 'source' key only when absent)."""
    parsed = load_structured_hooks_file(path, plugin_root)
    result: dict[str, list] = {}
    for event, hooks in parsed.items():
        tagged = []
        for hook in hooks:
            if isinstance(hook, dict) and "source" not in hook:
                hook = {**hook, "source": source}
            tagged.append(hook)
        result[event] = tagged
    return result


def _load_hooks_from_dir(directory: Path, *, source: str) -> dict[str, list]:
    """Load hooks from a directory (hooks.json / nested hooks dir) and tag them.

    Directory form: prefer ``<dir>/hooks.json`` (flat); fall back to
    ``<dir>/hooks/hooks.json`` (structured).
    """
    directory = Path(directory)
    flat = directory / "hooks.json"
    if flat.exists():
        return _load_hooks_from_flat_file(flat, source=source, base_dir=str(directory))
    nested = directory / "hooks" / "hooks.json"
    if nested.exists():
        return _load_hooks_from_structured_file(nested, directory, source=source)
    return {}


def _load_settings_hooks(settings) -> dict[str, list]:
    """Load hooks from settings and tag them with source='settings'."""
    result: dict[str, list] = {}
    for raw_event, hooks in (getattr(settings, "hooks", None) or {}).items():
        try:
            HookEvent(raw_event)
        except ValueError:
            continue
        result[raw_event] = [
            _tag_hook(hook, "settings") for hook in hooks
        ]
    return result


def _load_plugin_hooks_from_manifests(plugins) -> dict[str, list]:
    """Plugin form: take each enabled manifest's hooks slot and load its files,
    tagging every hook with source='plugin:<name>' (flat files) or recording
    'source' on structured entries. Returns a single event->hooks mapping (the
    per-plugin grouping is no longer needed once items carry provenance)."""
    merged: dict[str, list] = {}
    for manifest in plugins or ():
        slots = getattr(manifest, "slots", None) or {}
        source = f"plugin:{manifest.name}"
        hooks: dict[str, list] = {}
        for hooks_file in slots.get("hooks", []) or []:
            path = Path(str(hooks_file))
            if path.suffix.lower() == ".json":
                hooks.update(_load_hooks_from_flat_file(path, source=source, base_dir=str(path.parent)))
        if not hooks:
            plugin_root = getattr(manifest, "plugin_root", None)
            if plugin_root is not None:
                nested = Path(str(plugin_root)) / "hooks" / "hooks.json"
                if nested.exists():
                    hooks = _load_hooks_from_structured_file(nested, Path(str(plugin_root)), source=source)
        for event, items in hooks.items():
            merged.setdefault(event, []).extend(items)
    return merged


def load_hooks(
    settings=None,
    *,
    dirs=None,
    files=None,
    plugins=None,
) -> dict[str, list]:
    """Unified loading entry: settings / directories / files / plugin manifests.

    Every form is optional — any single form can be loaded standalone (e.g.
    ``load_hooks(plugins=manifests)``) and other forms fold into it as needed.
    Each form is loaded by its own loader and merged into one
    ``{event: [hook objects with source/base_dir]}`` mapping.  Parsing lives in
    the per-form loaders; this function only orchestrates and merges.
    """
    merged: dict[str, list] = {}
    if settings is not None:
        for event, hooks in _load_settings_hooks(settings).items():
            merged.setdefault(event, []).extend(hooks)
    for directory in dirs or ():
        for event, hooks in _load_hooks_from_dir(Path(str(directory)), source="user").items():
            merged.setdefault(event, []).extend(hooks)
    for file_path in files or ():
        for event, hooks in _load_hooks_from_flat_file(Path(str(file_path)), source="user").items():
            merged.setdefault(event, []).extend(hooks)
    for event, hooks in _load_plugin_hooks_from_manifests(plugins).items():
        merged.setdefault(event, []).extend(hooks)
    return merged


def assemble_hook_registry(
    settings=None,
    *,
    dirs=None,
    files=None,
    plugins=None,
) -> HookRegistry:
    """One-step entry: load all requested forms and register them.

    Internally: load_hooks(...) -> build_hook_registry(...). Use load_hooks
    directly when the tagged intermediate objects are needed (diff/merge).
    """
    return build_hook_registry(load_hooks(settings, dirs=dirs, files=files, plugins=plugins))


def build_hook_registry(hooks_by_event: dict[str, list]) -> HookRegistry:
    """Pure registration layer: register hook objects into a HookRegistry.

    No parsing or source handling here — just the same event registration
    semantics (unknown events skipped).
    """
    registry = HookRegistry()
    for raw_event, hooks in (hooks_by_event or {}).items():
        try:
            event = HookEvent(raw_event)
        except ValueError:
            continue
        for hook in hooks:
            registry.register(event, hook)
    return registry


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
