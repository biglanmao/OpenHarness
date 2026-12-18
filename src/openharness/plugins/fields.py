"""Plugin manifest field registry (plugin layer).

Manifest fields are registered through :func:`register_plugin_field` together
with their pydantic type / default / validator and an optional slot-derivation
callback.  Each resource domain registers its own manifest field(s) at import
time through the same public API (skills -> ``skills_dir``, commands ->
``commands``, agents -> ``agents``, hooks -> ``hooks_file``, mcp ->
``mcp_file``, tools -> ``tools_dir``), so user-registered fields and built-in
fields have no privileged difference and the plugin layer does not know any
resource domain.

Loading a manifest (``load_plugin_manifest``) validates the JSON against a
dynamically generated pydantic model (core + registered fields; unknown keys
are kept in ``model_extra`` via ``extra="allow"``), then runs the registered
slot callbacks with the plugin root as context and stores the resulting
absolute-path slot declarations on ``manifest.slots``.

This module only produces attributes and slot declarations; it never imports
or invokes resource-domain loaders.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Callable, Mapping

from pydantic import AfterValidator, Field, SkipValidation, create_model

from openharness.plugins.schemas import PluginManifestV2

__all__ = [
    "FieldContext",
    "PluginField",
    "register_plugin_field",
    "unregister_plugin_field",
    "get_plugin_fields",
    "get_manifest_model",
    "load_plugin_manifest",
]


@dataclass(frozen=True)
class FieldContext:
    """Context handed to a field's slot-derivation callback."""

    plugin_name: str
    plugin_root: Path

    def resolve(self, path: object) -> Path:
        """Resolve ``path`` against the plugin root and return an absolute Path."""
        return (self.plugin_root / str(path)).resolve()

    def resolve_paths(self, value: object) -> list[str]:
        """Legacy normalization of a path-valued field.

        ``None`` -> ``[]``; a list is kept as a list; a scalar is wrapped.
        Every entry is resolved to an absolute path string.
        """
        if value is None:
            return []
        if isinstance(value, list):
            return [str(self.resolve(item)) for item in value]
        return [str(self.resolve(value))]


@dataclass(frozen=True)
class PluginField:
    """One registered manifest field.

    ``slots`` receives the validated field value plus a :class:`FieldContext`
    and returns a mapping of ``point -> slot entries`` (e.g.
    ``{"skills": ["/abs/plugin/skills"]}``).  The callback returns absolute
    paths; it does not load any resource content.

    When ``validate`` is ``False`` the field uses pydantic's native
    ``SkipValidation()`` metadata (declared type preserved, validation skipped,
    ``validator`` ignored); this is kept for legacy-compatible fields that must
    accept loosely-shaped old manifests.
    """

    name: str
    type_: Any = Any
    default: Any = None
    validator: Callable[[Any], Any] | None = None
    slots: Callable[[Any, FieldContext], Mapping[str, Any]] | None = None
    validate: bool = True


_FIELDS: dict[str, PluginField] = {}
_MODEL_CACHE: dict[int, type[PluginManifestV2]] = {}
_REGISTRY_VERSION = 0


def register_plugin_field(
    name: str,
    type_: Any = Any,
    default: Any = None,
    *,
    validate: bool = True,
    validator: Callable[[Any], Any] | None = None,
    slots: Callable[[Any, FieldContext], Mapping[str, Any]] | None = None,
    replace: bool = False,
) -> None:
    """Register (or replace) a manifest field.

    ``name`` is the key in ``plugin.json``.  ``type_`` is any pydantic
    annotation (e.g. ``list[str]``); ``default`` applies when the field is
    absent from the manifest.  ``validator`` runs after pydantic type
    validation (``AfterValidator``).  ``slots`` derives slot declarations from
    the validated value.  Pass ``validate=False`` to skip pydantic validation
    for this field via pydantic's native ``SkipValidation()`` metadata
    (``validator`` is ignored; the raw value is passed through) — kept for
    legacy-compatible fields.  Registering an existing name raises
    ``ValueError`` unless ``replace=True``.
    """
    if not name:
        raise ValueError("Plugin field name must be non-empty")
    if name in _FIELDS and not replace:
        raise ValueError(f"Plugin field '{name}' is already registered")
    _FIELDS[name] = PluginField(
        name=name,
        type_=type_,
        default=default,
        validator=validator if validate else None,
        slots=slots,
        validate=validate,
    )
    global _REGISTRY_VERSION
    _REGISTRY_VERSION += 1


def unregister_plugin_field(name: str) -> None:
    """Remove a previously registered field (primarily for tests)."""
    if name not in _FIELDS:
        return
    del _FIELDS[name]
    global _REGISTRY_VERSION
    _REGISTRY_VERSION += 1


def get_plugin_fields() -> Mapping[str, PluginField]:
    """Return a read-only view of the registered fields."""
    return dict(_FIELDS)


def get_manifest_model() -> type[PluginManifestV2]:
    """Return the pydantic manifest model including all registered fields.

    The model is rebuilt lazily whenever the field registry changes.
    """
    cached = _MODEL_CACHE.get(_REGISTRY_VERSION)
    if cached is not None:
        return cached
    field_definitions: dict[str, Any] = {}
    for name, spec in _FIELDS.items():
        annotation = spec.type_
        if not spec.validate:
            # pydantic-native per-field opt-out: keep the declared type, skip
            # validation of incoming values.
            annotation = Annotated[annotation, SkipValidation()]
        elif spec.validator is not None:
            annotation = Annotated[annotation, AfterValidator(spec.validator)]
        field_definitions[name] = (annotation, Field(default=spec.default))
    model = create_model(
        "PluginManifestV2",
        __base__=PluginManifestV2,
        **field_definitions,
    )
    _MODEL_CACHE.clear()
    _MODEL_CACHE[_REGISTRY_VERSION] = model
    return model


def load_plugin_manifest(manifest_path: Path, plugin_root: Path | None = None) -> PluginManifestV2:
    """Parse + validate a plugin manifest, then initialize attributes and slots.

    Raises ``pydantic.ValidationError`` (or ``OSError``/JSON errors) on bad
    manifests; callers keep the legacy behavior of skipping the plugin.
    """
    text = Path(manifest_path).read_text(encoding="utf-8")
    model_cls = get_manifest_model()
    manifest = model_cls.model_validate_json(text)

    root = (Path(plugin_root) if plugin_root is not None else Path(manifest_path).parent).resolve()
    ctx = FieldContext(plugin_name=manifest.name, plugin_root=root)
    manifest._set_plugin_root(root)

    slots: dict[str, Any] = {}
    for field in _FIELDS.values():
        if field.slots is None:
            continue
        value = getattr(manifest, field.name, None)
        produced = field.slots(value, ctx) or {}
        for point, entries in produced.items():
            if point in slots and isinstance(slots[point], list) and isinstance(entries, list):
                slots[point] = [*slots[point], *entries]
            else:
                slots[point] = entries

    # Explicit `contributes` entries override the legacy-field slots for that
    # point (same precedence as the previous extension_inputs merge).
    explicit: dict[str, list[str]] = {}
    for contrib in manifest.contributes:
        explicit.setdefault(contrib.point, []).append(str(ctx.resolve(contrib.path)))
    for point, paths in explicit.items():
        if paths:
            slots[point] = paths

    manifest._set_slots(slots)
    return manifest
