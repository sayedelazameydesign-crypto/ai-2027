"""Locate the sibling ``kernel-2027`` package when running from a checkout.

Mirrors ``celia_runtime/_kernel_path.py`` (same discovery logic, shared layout
assumption) so ``python3 -m security_intel`` works from a plain checkout
without installing anything.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SIBLING = Path(__file__).resolve().parent.parent / "kernel-2027"


def ensure_kernel_importable() -> bool:
    """Make ``kernel2027`` importable from the sibling checkout when uninstalled."""
    if importlib.util.find_spec("kernel2027") is not None:
        return False
    if not (_SIBLING / "kernel2027" / "__init__.py").is_file():
        return False
    entry = str(_SIBLING)
    if entry in sys.path:
        return False
    sys.path.insert(0, entry)
    return True


ensure_kernel_importable()
