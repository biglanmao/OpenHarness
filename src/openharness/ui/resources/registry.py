"""Extension registry for resource kinds managed by RuntimeResources.

Built-in resource kinds (skills / commands / agents / tools / hooks / mcp) are
registered by the orchestration layer at import time through the same public
API. New resource kinds can be registered the same way; ``load_resources`` will
call their loader during assembly and expose the returned object in
``RuntimeResources.products[name]``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

__all__ = [
    "ResourceLoadContext",
    "ResourceKind",
    "register_resource_kind",
    "unregister_resource_kind",
    "get_resource_kinds",
    "iter_resource_kinds",
]


@dataclass(frozen=True)
class ResourceLoadContext:
    """Context handed to a registered resource-kind loader."""

    settings: Any
    cwd: str
    extra_skill_dirs: tuple[str, ...] = ()
    extra_plugin_roots: tuple[str, ...] = ()
    include_tools: bool = True
    manifests: tuple = ()
    enabled_manifests: tuple = ()
    resources: Any = None


@dataclass(frozen=True)
class ResourceKind:
    """One registered resource kind.

    ``loader`` receives a :class:`ResourceLoadContext` and returns the product
    for this kind (e.g. a registry, lookup or merged config). ``order`` controls
    the orchestration order (ascending); built-in kinds use low orders so
    extension kinds can consume already-built ``context.resources.products``.
    """

    name: str
    loader: Callable[[ResourceLoadContext], object] | None = None
    order: int = 100


_KINDS: dict[str, ResourceKind] = {}


def register_resource_kind(
    name: str,
    loader: Callable[[ResourceLoadContext], object] | None = None,
    *,
    order: int = 100,
    replace: bool = False,
) -> None:
    """Register (or replace) a resource kind.

    Registering an existing name raises ``ValueError`` unless ``replace=True``.
    """
    if not name:
        raise ValueError("Resource kind name must be non-empty")
    if name in _KINDS and not replace:
        raise ValueError(f"Resource kind '{name}' is already registered")
    _KINDS[name] = ResourceKind(name=name, loader=loader, order=order)


def unregister_resource_kind(name: str) -> None:
    """Remove a previously registered resource kind (primarily for tests)."""
    _KINDS.pop(name, None)


def get_resource_kinds() -> Mapping[str, ResourceKind]:
    """Return a read-only view of registered resource kinds."""
    return dict(_KINDS)


def iter_resource_kinds() -> list[ResourceKind]:
    """Return registered resource kinds ordered by orchestration order."""
    return sorted(_KINDS.values(), key=lambda kind: (kind.order, kind.name))
