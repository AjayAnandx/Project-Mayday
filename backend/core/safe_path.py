"""Join untrusted name parts under a base dir, refusing anything that escapes it."""
import os
from pathlib import Path


def safe_join(base, *parts) -> Path:
    """Return realpath(base/parts); raise ValueError if it is outside base (../, absolute, sibling prefix)."""
    base_r = os.path.realpath(base)
    p = os.path.realpath(os.path.join(base_r, *[str(x) for x in parts]))
    if p != base_r and not p.startswith(base_r.rstrip(os.sep) + os.sep):
        raise ValueError(f"path escapes base directory: {parts!r}")
    return Path(p)
