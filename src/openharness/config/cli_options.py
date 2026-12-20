"""Resolve CLI options into effective runtime settings.

Precedence: built-in defaults < config file < ``--settings`` < explicit CLI
flags.  This is shared by dry-run previews and real runtimes so both resolve
the same effective settings.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from openharness.config.settings import Settings, load_settings


def _parse_tool_list(values: Iterable[str] | None) -> list[str]:
    items: list[str] = []
    for value in values or ():
        for token in str(value).replace(",", " ").split():
            token = token.strip()
            if token and token not in items:
                items.append(token)
    return items


def _load_json_spec(spec: str, label: str) -> dict[str, Any]:
    expanded = Path(spec).expanduser()
    try:
        if expanded.is_file():
            text = expanded.read_text(encoding="utf-8")
        else:
            text = spec
        data = json.loads(text)
    except Exception as exc:
        raise ValueError(f"Invalid {label}: {spec!r} ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Invalid {label}: expected a JSON object")
    return data


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _merge_settings_dict(settings: Settings, raw: dict[str, Any]) -> Settings:
    payload = settings.model_dump(mode="python")
    merged = _deep_merge(payload, raw)
    return Settings.model_validate(merged)


def _parse_mcp_configs(specs: Iterable[str] | None) -> dict[str, Any]:
    servers: dict[str, Any] = {}
    for spec in specs or ():
        data = _load_json_spec(str(spec), "--mcp-config")
        raw_servers = data.get("mcpServers")
        if isinstance(raw_servers, dict):
            servers.update(raw_servers)
        else:
            servers.update(data)
    return servers


def resolve_effective_settings(
    base: Settings | None = None,
    *,
    settings_file: str | None = None,
    model: str | None = None,
    max_turns: int | None = None,
    effort: str | None = None,
    base_url: str | None = None,
    system_prompt: str | None = None,
    append_system_prompt: str | None = None,
    api_key: str | None = None,
    api_format: str | None = None,
    active_profile: str | None = None,
    permission_mode: str | None = None,
    verbose: bool = False,
    allowed_tools: Iterable[str] | None = None,
    disallowed_tools: Iterable[str] | None = None,
    bare: bool = False,
    mcp_config: Iterable[str] | None = None,
    session_name: str | None = None,
) -> Settings:
    """Return effective settings with CLI overrides applied."""
    settings = base if base is not None else load_settings()

    if settings_file:
        raw_settings = _load_json_spec(settings_file, "--settings")
        settings = _merge_settings_dict(settings, raw_settings)

    overrides: dict[str, Any] = {
        "model": model,
        "max_turns": max_turns,
        "effort": effort,
        "base_url": base_url,
        "system_prompt": system_prompt,
        "api_key": api_key,
        "api_format": api_format,
        "active_profile": active_profile,
        "permission_mode": permission_mode,
    }
    if verbose:
        overrides["verbose"] = True
    settings = settings.merge_cli_overrides(**overrides)

    if append_system_prompt:
        appended = append_system_prompt.strip()
        if appended:
            existing = settings.system_prompt or ""
            combined = f"{existing}\n\n{appended}".strip()
            settings = settings.model_copy(update={"system_prompt": combined})

    allowed = _parse_tool_list(allowed_tools)
    denied = _parse_tool_list(disallowed_tools)
    if allowed or denied:
        permission = settings.permission.model_copy(
            update={
                "allowed_tools": list(
                    dict.fromkeys([*settings.permission.allowed_tools, *allowed])
                ),
                "denied_tools": list(
                    dict.fromkeys([*settings.permission.denied_tools, *denied])
                ),
            }
        )
        settings = settings.model_copy(update={"permission": permission})

    if mcp_config:
        extra_servers = _parse_mcp_configs(mcp_config)
        if extra_servers:
            payload = settings.model_dump(mode="python")
            payload["mcp_servers"] = {**payload.get("mcp_servers", {}), **extra_servers}
            settings = Settings.model_validate(payload)

    if session_name is not None:
        settings = settings.model_copy(update={"session_name": session_name})

    if bare:
        settings = settings.model_copy(
            update={
                "bare": True,
                "hooks": {},
                "mcp_servers": {},
                "enabled_plugins": {},
                "allow_project_plugins": False,
                "allow_project_skills": False,
            }
        )

    return settings
