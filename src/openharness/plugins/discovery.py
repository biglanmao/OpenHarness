"""Plugin discovery layer (L1).

Single entry point for scanning plugin roots and parsing manifests through the
plugin-layer field registry. Discovery never interprets resource contents; it
only returns manifests (attributes + absolute-path slots) and their enabled
state.

One scan yields all ``(manifest, path, enabled)`` entries (for listing and
summary commands); :func:`enabled_manifests` filters the same scan result and
:func:`discover_enabled_plugin_manifests` returns enabled manifests only for
resource distribution — enabled filtering is performed here, in the plugin
layer.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterable

from openharness.config.paths import get_config_dir
from openharness.plugins.fields import load_plugin_manifest

logger = logging.getLogger(__name__)

__all__ = [
    "discover_plugin_manifests",
    "enabled_manifests",
    "discover_enabled_plugin_manifests",
]


def _get_user_plugins_dir() -> Path:
    path = get_config_dir() / "plugins"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _get_project_plugins_dir(cwd: str | Path) -> Path:
    path = Path(cwd).resolve() / ".openharness" / "plugins"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _find_manifest(plugin_dir: Path) -> Path | None:
    for candidate in [
        plugin_dir / "plugin.json",
        plugin_dir / ".claude-plugin" / "plugin.json",
    ]:
        if candidate.exists():
            return candidate
    return None


def _discover_plugin_paths_for_settings(
    settings,
    cwd: str | Path,
    extra_roots: Iterable[str | Path] | None = None,
) -> list[Path]:
    roots = [_get_user_plugins_dir()]
    if getattr(settings, "allow_project_plugins", False):
        roots.append(_get_project_plugins_dir(cwd))
    if extra_roots:
        for root in extra_roots:
            path = Path(root).expanduser().resolve()
            path.mkdir(parents=True, exist_ok=True)
            roots.append(path)
    paths: list[Path] = []
    seen: set[Path] = set()
    for root in roots:
        if not root.exists():
            continue
        for path in sorted(root.iterdir()):
            if path.is_dir() and _find_manifest(path) is not None and path not in seen:
                seen.add(path)
                paths.append(path)
    return paths


def _warn_if_project_plugins_disabled(settings, cwd: str | Path) -> None:
    if getattr(settings, "allow_project_plugins", False):
        return
    project_plugins_dir = _get_project_plugins_dir(cwd)
    if any(
        path.is_dir() and _find_manifest(path) is not None
        for path in sorted(project_plugins_dir.iterdir())
    ):
        logger.warning(
            "Found project-local plugins in %s, but they are disabled by default. "
            "Set allow_project_plugins=true if you trust this workspace.",
            project_plugins_dir,
        )


def discover_plugin_manifests(
    settings,
    cwd: str | Path,
    extra_roots: Iterable[str | Path] | None = None,
) -> list[tuple]:
    """Return ``(manifest, path, enabled)`` for every discovered plugin.

    Discovery is performed once: scans plugin roots (user / project if allowed
    / extra roots), parses each manifest via the plugin-layer field registry
    (giving attributes + absolute-path slots), and reads the enabled policy
    from ``settings.enabled_plugins`` / ``enabled_by_default``. Broken
    manifests are skipped (legacy error granularity).
    """
    if getattr(settings, "bare", False):
        return []
    _warn_if_project_plugins_disabled(settings, cwd)
    manifests: list[tuple] = []
    for path in _discover_plugin_paths_for_settings(settings, cwd, extra_roots=extra_roots):
        manifest_path = _find_manifest(path)
        if manifest_path is None:
            continue
        try:
            manifest = load_plugin_manifest(manifest_path, path)
        except Exception:
            continue
        enabled = settings.enabled_plugins.get(manifest.name, manifest.enabled_by_default)
        manifests.append((manifest, path, enabled))
    return manifests


def enabled_manifests(entries) -> list:
    """Filter discovered ``(manifest, path, enabled)`` entries to enabled manifests."""
    return [manifest for manifest, _path, enabled in entries if enabled]


def discover_enabled_plugin_manifests(
    settings,
    cwd: str | Path,
    extra_roots: Iterable[str | Path] | None = None,
) -> list:
    """Return enabled manifests only (plugin-layer enabled policy applied)."""
    return enabled_manifests(discover_plugin_manifests(settings, cwd, extra_roots=extra_roots))
