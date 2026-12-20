"""Single source of truth for the resource-loading chain version switch.

The user/operator sets ``OPENHARNESS_RESOURCE_V2`` per process; unset (default)
keeps every public entry point on the legacy chain.  All version checks go
through :func:`v2_enabled` so the switch is managed uniformly while public
entry-point names stay unchanged for upper layers.
"""

from __future__ import annotations

import os

ENV_V2_SWITCH = "OPENHARNESS_RESOURCE_V2"


def v2_enabled() -> bool:
    """Return True when the user opted into the v2 resource-loading chain."""
    return os.environ.get(ENV_V2_SWITCH, "").strip().lower() in {"1", "true", "yes"}
