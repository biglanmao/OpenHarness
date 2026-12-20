"""Command loading for the commands resource domain.

Framework refactor (phase 1): these functions are transplanted verbatim from
``openharness.plugins.loader`` (``_load_plugin_commands`` and its helpers).
Parsing semantics are intentionally identical to the legacy implementation —
only the module location, function naming, and parameters changed. The legacy
implementation remains in service; this module is its domain-side replacement
for the new loading path.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import yaml

from openharness.plugins.fields import register_plugin_field
from openharness.plugins.types import PluginCommandDefinition

logger = logging.getLogger(__name__)


def _parse_frontmatter(content: str, path: Path) -> tuple[dict[str, Any], str]:
    if not content.startswith("---\n"):
        return {}, content
    marker = "\n---\n"
    end_index = content.find(marker, 4)
    if end_index == -1:
        return {}, content
    raw_frontmatter = content[4:end_index]
    body = content[end_index + len(marker):]
    try:
        parsed = yaml.safe_load(raw_frontmatter) or {}
    except yaml.YAMLError:
        logger.debug("Failed to parse frontmatter from %s", path, exc_info=True)
        parsed = {}
    if not isinstance(parsed, dict):
        parsed = {}
    return parsed, body.strip()


def _extract_description(frontmatter: dict[str, Any], body: str, *, fallback: str) -> str:
    description = frontmatter.get("description")
    if isinstance(description, str) and description.strip():
        return description.strip()
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            stripped = stripped.lstrip("#").strip()
        if stripped:
            return stripped
    return fallback


def _walk_command_markdown(
    root: Path,
    *,
    stop_at_skill_dir: bool,
) -> list[Path]:
    if not root.exists():
        return []
    files: list[Path] = []
    for current_root, dirnames, filenames in os.walk(root, followlinks=True):
        current = Path(current_root)
        skill_file = current / "SKILL.md"
        if stop_at_skill_dir and skill_file.exists():
            files.append(skill_file)
            dirnames[:] = []
            continue
        for filename in sorted(filenames):
            if filename.lower().endswith(".md"):
                files.append(current / filename)
    return sorted(files)


def _transform_command_files(files: list[Path]) -> list[Path]:
    files_by_dir: dict[Path, list[Path]] = {}
    for file_path in files:
        files_by_dir.setdefault(file_path.parent, []).append(file_path)
    result: list[Path] = []
    for dir_path, dir_files in files_by_dir.items():
        skill_files = [path for path in dir_files if path.name.lower() == "skill.md"]
        if skill_files:
            result.append(skill_files[0])
        else:
            result.extend(sorted(dir_files))
    return sorted(result)


def _command_name_from_file(file_path: Path, base_dir: Path, plugin_name: str) -> str:
    if file_path.name.lower() == "skill.md":
        skill_dir = file_path.parent
        parent_of_skill_dir = skill_dir.parent
        command_base_name = skill_dir.name
        relative_path = parent_of_skill_dir.relative_to(base_dir)
    else:
        command_base_name = file_path.stem
        relative_path = file_path.parent.relative_to(base_dir)
    namespace = ":".join(part for part in relative_path.parts if part and part != ".")
    parts = [part for part in (plugin_name, namespace, command_base_name) if part]
    return ":".join(parts)


def _coerce_path_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def load_commands(
    plugin_root: Path,
    *,
    plugin_name: str,
    commands_spec: Any = None,
    default_dir: str = "commands",
    source: str = "plugin",
) -> list[PluginCommandDefinition]:
    """Load slash commands contributed by one plugin.

    Faithful port of the legacy ``_load_plugin_commands``: the default commands
    directory is always loaded first, then ``commands_spec`` (the manifest's
    ``commands`` field: str | list | dict) is applied with the same semantics.
    """
    commands: list[PluginCommandDefinition] = []
    seen: set[Path] = set()
    default_commands_dir = plugin_root / default_dir
    commands.extend(
        _load_commands_from_directory(
            default_commands_dir,
            plugin_name=plugin_name,
            source=source,
            seen=seen,
        )
    )

    manifest_commands = commands_spec
    if isinstance(manifest_commands, dict):
        for command_name, metadata in manifest_commands.items():
            if not isinstance(metadata, dict):
                continue
            command_source = metadata.get("source")
            content = metadata.get("content")
            if isinstance(command_source, str):
                command_path = (plugin_root / command_source).resolve()
                if command_path.is_dir():
                    commands.extend(
                        _load_commands_from_directory(
                            command_path,
                            plugin_name=plugin_name,
                            source=source,
                            seen=seen,
                        )
                    )
                    continue
                command = _load_single_command_file(
                    command_path,
                    command_name=f"{plugin_name}:{command_name}",
                    metadata_override=metadata,
                    seen=seen,
                    source=source,
                )
                if command is not None:
                    commands.append(command)
            elif isinstance(content, str):
                description = str(metadata.get("description") or f"Plugin command from {plugin_name}").strip()
                commands.append(
                    PluginCommandDefinition(
                        name=f"{plugin_name}:{command_name}",
                        description=description,
                        content=content.strip(),
                        source=source,
                        argument_hint=metadata.get("argumentHint"),
                        model=metadata.get("model"),
                    )
                )
    else:
        for raw_path in _coerce_path_list(manifest_commands):
            command_path = (plugin_root / raw_path).resolve()
            if command_path.is_dir():
                commands.extend(
                    _load_commands_from_directory(
                        command_path,
                        plugin_name=plugin_name,
                        source=source,
                        seen=seen,
                    )
                )
            elif command_path.is_file() and command_path.suffix.lower() == ".md":
                command = _load_single_command_file(
                    command_path,
                    command_name=f"{plugin_name}:{command_path.stem}",
                    metadata_override=None,
                    seen=seen,
                    source=source,
                )
                if command is not None:
                    commands.append(command)
    return commands


def _load_commands_from_directory(
    directory: Path,
    *,
    plugin_name: str,
    source: str,
    seen: set[Path],
) -> list[PluginCommandDefinition]:
    if not directory.exists():
        return []
    raw_files = _walk_command_markdown(directory, stop_at_skill_dir=True)
    files = _transform_command_files(raw_files)
    commands: list[PluginCommandDefinition] = []
    for file_path in files:
        command_name = _command_name_from_file(file_path, directory, plugin_name)
        command = _load_single_command_file(
            file_path,
            command_name=command_name,
            metadata_override=None,
            seen=seen,
            source=source,
        )
        if command is not None:
            if file_path.name.lower() == "skill.md":
                command = PluginCommandDefinition(
                    **{
                        **command.__dict__,
                        "is_skill": True,
                        "base_dir": str(file_path.parent),
                    }
                )
            commands.append(command)
    return commands


def _load_single_command_file(
    file_path: Path,
    *,
    command_name: str,
    metadata_override: dict[str, Any] | None,
    seen: set[Path],
    source: str,
) -> PluginCommandDefinition | None:
    if not file_path.exists():
        return None
    resolved = file_path.resolve()
    if resolved in seen:
        return None
    seen.add(resolved)
    content = file_path.read_text(encoding="utf-8")
    frontmatter, body = _parse_frontmatter(content, file_path)
    if metadata_override:
        frontmatter = {
            **frontmatter,
            **{
                "description": metadata_override.get("description", frontmatter.get("description")),
                "argument-hint": metadata_override.get("argumentHint", frontmatter.get("argument-hint")),
                "model": metadata_override.get("model", frontmatter.get("model")),
                "allowed-tools": metadata_override.get("allowedTools", frontmatter.get("allowed-tools")),
            },
        }
    description = _extract_description(frontmatter, body, fallback=f"Plugin command from {command_name}")
    display_name = frontmatter.get("name")
    argument_hint = frontmatter.get("argument-hint")
    when_to_use = frontmatter.get("when_to_use")
    version = frontmatter.get("version")
    model = frontmatter.get("model")
    effort = frontmatter.get("effort")
    disable_model_invocation = bool(frontmatter.get("disable-model-invocation", False))
    user_invocable_raw = frontmatter.get("user-invocable")
    user_invocable = True if user_invocable_raw is None else bool(user_invocable_raw)
    return PluginCommandDefinition(
        name=command_name,
        description=description,
        content=body,
        path=str(file_path),
        source=source,
        base_dir=str(file_path.parent),
        argument_hint=str(argument_hint) if isinstance(argument_hint, str) else None,
        when_to_use=str(when_to_use) if isinstance(when_to_use, str) else None,
        version=str(version) if isinstance(version, str) else None,
        model=str(model) if isinstance(model, str) else None,
        effort=effort if isinstance(effort, (str, int)) else None,
        disable_model_invocation=disable_model_invocation,
        user_invocable=user_invocable,
        is_skill=file_path.name.lower() == "skill.md",
        display_name=str(display_name) if isinstance(display_name, str) else None,
    )


# ---------------------------------------------------------------------------
# Plugin manifest field owned by the commands domain (registered on import)
# ---------------------------------------------------------------------------


def _commands_field_slots(value, ctx):
    if isinstance(value, dict):
        converted: dict[str, Any] = {}
        for command_name, metadata in value.items():
            if isinstance(metadata, dict):
                source = metadata.get("source")
                if isinstance(source, str):
                    metadata = {**metadata, "source": str(ctx.resolve(source))}
            converted[command_name] = metadata
        return {"commands": converted}
    return {"commands": ctx.resolve_paths(value)}


register_plugin_field("commands", default=None, slots=_commands_field_slots)



# ---------------------------------------------------------------------------
# Unified plugin entry (manifest items -> plugin command definitions)
# ---------------------------------------------------------------------------


def load_commands_from_plugins(plugins) -> list[PluginCommandDefinition]:
    """Load commands contributed by plugin manifests (absolute slot paths)."""
    commands: list[PluginCommandDefinition] = []
    for manifest in plugins or ():
        plugin_root = getattr(manifest, "plugin_root", None)
        if plugin_root is None:
            continue
        slots = getattr(manifest, "slots", None) or {}
        commands.extend(
            load_commands(
                Path(str(plugin_root)),
                plugin_name=manifest.name,
                commands_spec=slots.get("commands", []),
                source=f"plugin:{manifest.name}",
            )
        )
    return commands


# ---------------------------------------------------------------------------
# Three-layer commands (load -> build -> assemble), mirroring skills/hooks.
# These cover the command-definition path only (plugin/builtin-command
# definitions); slash-command registry assembly including built-ins and
# skill-derived commands stays in create_default_command_registry for now.
# ---------------------------------------------------------------------------


def load_commands_all(
    dirs=None,
    plugins=None,
    *,
    source: str = "user",
) -> list[PluginCommandDefinition]:
    """Unified intermediate: assemble tagged command definitions from all forms.

    Any form is optional; order is dirs -> plugins. ``dirs`` entries are
    loaded via ``load_commands`` with an empty namespace (plain directory
    form); plugins go through ``load_commands_from_plugins``.
    """
    commands: list[PluginCommandDefinition] = []
    if dirs:
        if isinstance(dirs, (str, Path)):
            dirs = [dirs]
        for directory in dirs:
            commands.extend(
                load_commands(
                    Path(str(directory)),
                    plugin_name="",
                    commands_spec=None,
                    default_dir=".",
                    source=source,
                )
            )
    if plugins:
        commands.extend(load_commands_from_plugins(plugins))
    return commands


def _select_user_invocable_commands(commands) -> list[PluginCommandDefinition]:
    """Pure normalization step for command definitions.

    Returns only user-invocable command definitions (the filter applied when
    registering plugin commands); kept separate so callers can filter/merge
    the intermediate before handing it to the command registry assembly.
    """
    return [command for command in (commands or ()) if getattr(command, "user_invocable", True)]


def assemble_command_definitions(
    dirs=None,
    plugins=None,
    *,
    source: str = "user",
) -> list[PluginCommandDefinition]:
    """One-step entry for the command-definition path: load and normalize."""
    return _select_user_invocable_commands(
        load_commands_all(dirs=dirs, plugins=plugins, source=source)
    )
