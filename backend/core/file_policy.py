"""File-manager safety policy: decides allow / confirm / deny for a path + operation.

Pure functions, no side effects. Config section ``file_manager:`` in config.yaml
(all optional; see DEFAULTS).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

ALLOW, CONFIRM, DENY = "allow", "confirm", "deny"

READ_OPS = {"read", "find", "info", "tree", "zip", "send"}
WRITE_OPS = {"create", "copy", "move", "rename"}
DESTRUCTIVE_OPS = {"delete", "overwrite"}

# Always refused (matched against the resolved, normcased path).
_DENY_NAMES = {".ssh", ".gnupg", ".env", "config.yaml", "brain.db", "database", "tokens", "planner",
               "agent_token.json", "user_token.json", "credentials.json"}
_DENY_PARTS = {"appdata", "$recycle.bin", "system volume information"}


def _win_dirs() -> list[str]:
    out = []
    for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(var)
        if v:
            out.append(v)
    return out or ([r"C:\Windows", r"C:\Program Files"] if os.name == "nt" else ["/etc", "/usr", "/bin", "/sys", "/proc"])


def _norm(p) -> str:
    n = os.path.realpath(os.path.expanduser(str(p)))
    if os.name == "nt":  # Windows ignores trailing dots/spaces: "Mayday.\x" opens "Mayday\x"
        n = re.sub(r"[. ]+(?=[\\/]|$)", "", n)
    return os.path.normcase(n)


def _cfg() -> dict:
    try:
        from backend.core.config import load_config
        return load_config().get("file_manager") or {}
    except Exception:
        return {}


def settings() -> dict:
    c = _cfg()
    return {
        "allowed_roots": c.get("allowed_roots") or [str(Path.home())],
        "deny_roots": list(c.get("deny_roots") or []),
        "max_send_mb": float(c.get("max_send_mb", 50)),
        "max_download_mb": float(c.get("max_download_mb", 500)),
        "zip_threshold_mb": float(c.get("zip_threshold_mb", 15)),
        "confirm_ttl_s": int(c.get("confirm_ttl_s", 600)),
        "bulk_threshold": int(c.get("bulk_threshold", 10)),
        "use_recycle_bin": bool(c.get("use_recycle_bin", True)),
    }


@dataclass
class Decision:
    verdict: str
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.verdict == ALLOW


def _is_under(child: str, root: str) -> bool:
    return child == root or child.startswith(root.rstrip("\\/") + os.sep)


def is_protected(path, cfg: dict | None = None) -> str:
    """Return a reason string if the path is never touchable, else ''."""
    cfg = cfg or settings()
    n = _norm(path)
    drive, tail = os.path.splitdrive(n)
    if tail in ("", os.sep):
        return "drive root"
    for d in _win_dirs() + list(cfg["deny_roots"]):
        if _is_under(n, _norm(d)):
            return "system or denied folder"
    if ":" in tail:  # ".env::$DATA" opens ".env"
        return "alternate data stream"
    parts = {x for x in n.replace("/", os.sep).split(os.sep) if x}
    if parts & _DENY_PARTS:
        return "application data folder"
    if parts & _DENY_NAMES:
        return "secrets or Mayday internal data"
    # Mayday's own source/data directory must not be modified through chat.
    repo = _norm(Path(__file__).resolve().parent.parent.parent)
    if _is_under(n, repo) and not _is_under(n, os.path.join(repo, "uploads")):
        return "Mayday's own project folder"
    return ""


def is_allowed_root(path, cfg: dict | None = None) -> bool:
    cfg = cfg or settings()
    n = _norm(path)
    return any(n == _norm(r) for r in cfg["allowed_roots"])


def _in_allowed(path, cfg: dict) -> bool:
    n = _norm(path)
    return any(_is_under(n, _norm(r)) for r in cfg["allowed_roots"])


def check(path, op: str, cfg: dict | None = None) -> Decision:
    """Decide what to do for `op` on `path`."""
    cfg = cfg or settings()
    why = is_protected(path, cfg)
    if why:
        return Decision(DENY, f"'{path}' is protected ({why})")
    if op in ("delete", "move", "rename") and is_allowed_root(path, cfg):
        return Decision(DENY, "refusing to delete or move a top-level allowed root")
    inside = _in_allowed(path, cfg)
    if op in DESTRUCTIVE_OPS:
        return Decision(CONFIRM, "destructive operation needs your approval")
    if not inside:
        return Decision(CONFIRM, "path is outside the folders Mayday may use freely")
    return Decision(ALLOW)
