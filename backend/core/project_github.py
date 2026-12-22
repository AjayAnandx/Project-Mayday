"""Push Mayday's projects to Mayday's own GitHub account (one private repo per project).

Config: claude_code.github.owner (Mayday's GitHub user or org). Token: MAYDAY_GITHUB_TOKEN in .env,
a token for Mayday's account only, never the user's personal one. The token is sent per push as an
HTTP header and never written into the project's git config.
"""
import base64
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from backend.core.config import load_config

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
API = "https://api.github.com"


def settings() -> dict:
    gh = ((load_config().get("claude_code") or {}).get("github") or {})
    return {"owner": (gh.get("owner") or "").strip(), "is_org": bool(gh.get("is_org", False)),
            "token": os.environ.get("MAYDAY_GITHUB_TOKEN", "").strip()}


def repo_name(folder: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", folder).strip("-.") or "project"


def _api(method: str, url: str, token: str, body: dict | None = None) -> int:
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "User-Agent": "mayday-assistant"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


def ensure_repo(owner: str, name: str, token: str, is_org: bool) -> str | None:
    """Create the private repo if missing. Returns an error string or None."""
    if _api("GET", f"{API}/repos/{owner}/{name}", token) == 200:
        return None
    url = f"{API}/orgs/{owner}/repos" if is_org else f"{API}/user/repos"
    code = _api("POST", url, token, {"name": name, "private": True, "description": "Built by Mayday + Claude Code"})
    return None if code in (201, 422) else f"could not create repo {owner}/{name} (HTTP {code})"  # 422 = already exists


def push(project_dir: Path) -> str:
    """Push the project's current branch. Returns a one-line status for the chat."""
    cfg = settings()
    if not cfg["owner"]:
        return "GitHub: off (set claude_code.github.owner in config.yaml)."
    if not cfg["token"]:
        return "GitHub: skipped, MAYDAY_GITHUB_TOKEN missing in .env."
    name = repo_name(Path(project_dir).name)
    err = ensure_repo(cfg["owner"], name, cfg["token"], cfg["is_org"])
    if err:
        return f"GitHub: {err}."
    auth = base64.b64encode(f"x-access-token:{cfg['token']}".encode()).decode()
    url = f"https://github.com/{cfg['owner']}/{name}.git"
    r = subprocess.run(["git", "-c", f"http.extraheader=Authorization: Basic {auth}",
                        "push", url, "HEAD:main"],
                       cwd=project_dir, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120, creationflags=_NO_WINDOW)
    if r.returncode != 0:
        return f"GitHub: push failed: {(r.stderr or r.stdout).replace(auth, '***').strip()[-300:]}"
    return f"GitHub: pushed to {url[:-4]}"
