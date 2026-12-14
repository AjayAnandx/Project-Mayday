"""Mayday desktop sensor (Brain V3 P8). Runs in the USER session, not in the service.

    pythonw -m backend.brain.sensor_agent            # normally started at logon (scripts/install_brain_sensor.ps1)
    python  -m backend.brain.sensor_agent --once     # print one 15 s aggregate and exit (debug)

Why a separate process: the backend runs as a Windows service (session 0), which cannot see the
interactive desktop, so GetForegroundWindow there always returns nothing.

What it sends every 15 s to POST /api/brain/signals (header X-Brain-Token):
    {"kind": "desktop_window", "value": {"window_s": 15, "cat": {"code": 12, "browser": 3},
     "switches": 2, "idle_s": 0, "locked": false, "on_battery": false}}
Privacy: window titles and executable paths never leave this process. The title is read
only to tell a meeting in the browser (Meet/Zoom/Teams tab) from ordinary browsing, then
discarded. Only app CATEGORIES and counts are sent.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TOKEN_FILE = REPO / "brain_sensor.token"

DEFAULT_CATEGORIES = {
    "code": ["code.exe", "code - insiders.exe", "cursor.exe", "pycharm64.exe", "idea64.exe", "devenv.exe",
             "sublime_text.exe", "notepad++.exe", "windsurf.exe", "zed.exe"],
    "terminal": ["windowsterminal.exe", "wt.exe", "cmd.exe", "powershell.exe", "pwsh.exe", "mintty.exe",
                 "conhost.exe"],
    "docs": ["winword.exe", "powerpnt.exe", "onenote.exe", "acrobat.exe", "acrord32.exe", "obsidian.exe",
             "notion.exe", "notepad.exe", "sumatrapdf.exe"],
    "data": ["excel.exe", "tableau.exe", "jupyter-lab.exe"],
    "design": ["figma.exe", "photoshop.exe", "illustrator.exe", "blender.exe", "canva.exe"],
    "meeting": ["teams.exe", "ms-teams.exe", "zoom.exe", "webex.exe"],
    "chat": ["whatsapp.exe", "telegram.exe", "slack.exe", "discord.exe", "signal.exe"],
    "media": ["spotify.exe", "vlc.exe", "netflix.exe", "wmplayer.exe"],
    "browser": ["chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "arc.exe"],
    "system": ["explorer.exe", "lockapp.exe", "searchhost.exe", "shellexperiencehost.exe"],
}
# browser tab titles that mean "meeting" / "mayday" (title is inspected locally, never sent)
_BROWSER_MEETING = re.compile(r"\b(google meet|meet -|zoom meeting|microsoft teams|webex)\b", re.I)
_BROWSER_MAYDAY = re.compile(r"\bmayday\b", re.I)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32


class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", ctypes.c_byte), ("BatteryFlag", ctypes.c_byte),
                ("BatteryLifePercent", ctypes.c_byte), ("SystemStatusFlag", ctypes.c_byte),
                ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


def idle_seconds() -> float:
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    return max(0.0, (kernel32.GetTickCount() - lii.dwTime) / 1000.0)


def on_battery() -> bool | None:
    s = SYSTEM_POWER_STATUS()
    if not kernel32.GetSystemPowerStatus(ctypes.byref(s)):
        return None
    return s.ACLineStatus == 0


def foreground() -> tuple[str, str]:
    """(exe name lower-case, title) of the foreground window; ('', '') when none (locked)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    exe = ""
    h = kernel32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wt.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                exe = os.path.basename(buf.value).lower()
        finally:
            kernel32.CloseHandle(h)
    n = user32.GetWindowTextLengthW(hwnd)
    tbuf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, tbuf, n + 1)
    return exe, tbuf.value


def categorize(exe: str, title: str, mapping: dict[str, list[str]]) -> str:
    if not exe:
        return "none"
    for cat, exes in mapping.items():
        if exe in exes:
            if cat == "browser":
                if _BROWSER_MEETING.search(title or ""):
                    return "meeting"
                if _BROWSER_MAYDAY.search(title or ""):
                    return "mayday"
            return cat
    return "other"


def is_locked(exe: str) -> bool:
    return exe in ("", "lockapp.exe", "logonui.exe")


def load_settings() -> dict:
    url = os.environ.get("MAYDAY_URL")
    mapping = {k: list(v) for k, v in DEFAULT_CATEGORIES.items()}
    clipboard = False
    try:
        import yaml
        cfg = yaml.safe_load((REPO / "config.yaml").read_text(encoding="utf-8")) or {}
        s = ((cfg.get("brain") or {}).get("sensors") or {})
        clipboard = bool(s.get("clipboard", False)) and bool(s.get("enabled", True)) and not s.get("pause", False)
        url = url or s.get("backend_url")
        for cat, exes in (s.get("categories") or {}).items():
            mapping.setdefault(cat, [])
            mapping[cat] = list({*mapping[cat], *[e.lower() for e in exes]})
        if not url:
            port = ((cfg.get("server") or {}).get("port")) or 8771
            url = f"http://127.0.0.1:{port}"
    except Exception:
        url = url or "http://127.0.0.1:8771"
    return {"url": url.rstrip("/"), "mapping": mapping, "clipboard": clipboard}


def read_token() -> str:
    try:
        return TOKEN_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def aggregate(window_s: int, mapping: dict, sample=None, sleep=time.sleep) -> dict:
    """Sample once per second for window_s seconds; return the privacy-safe aggregate."""
    sample = sample or (lambda: (*foreground(), idle_seconds()))
    cats: dict[str, int] = {}
    switches, idle_s, locked_s = 0, 0, 0
    last_cat = None
    for _ in range(window_s):
        exe, title, idle = sample()
        cat = categorize(exe, title, mapping)
        title = None                                       # never kept
        if is_locked(exe):
            locked_s += 1
            idle_s += 1
        elif idle >= 60:
            idle_s += 1
        else:
            cats[cat] = cats.get(cat, 0) + 1
            if last_cat is not None and cat != last_cat:
                switches += 1
            last_cat = cat
        sleep(1)
    return {"window_s": window_s, "cat": cats, "switches": switches, "idle_s": idle_s,
            "locked": locked_s >= window_s * 0.9, "on_battery": on_battery()}


def post(url: str, token: str, value: dict, ts: str | None = None, timeout: float = 5.0) -> bool:
    body = json.dumps({"kind": "desktop_window", "source": "desktop", "value": value, "ts": ts}).encode()
    req = urllib.request.Request(f"{url}/api/brain/signals", data=body, method="POST",
                                 headers={"Content-Type": "application/json", "X-Brain-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


# ---------------------------------------------------------------- A1: clipboard (off unless brain.sensors.clipboard)
CF_UNICODETEXT = 13


def clipboard_sequence() -> int:
    """Windows bumps this number every time the clipboard changes, so polling it costs nothing."""
    try:
        return int(user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def read_clipboard_text() -> str:
    """The clipboard as text ('' when it holds anything else or is busy)."""
    kernel32.GlobalLock.restype = ctypes.c_void_p
    user32.GetClipboardData.restype = ctypes.c_void_p
    if not user32.OpenClipboard(None):
        return ""
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return ""
        p = kernel32.GlobalLock(ctypes.c_void_p(h))
        if not p:
            return ""
        try:
            return ctypes.wstring_at(p)[:20000]
        finally:
            kernel32.GlobalUnlock(ctypes.c_void_p(h))
    finally:
        user32.CloseClipboard()


def clipboard_payload(text: str) -> dict | None:
    """What to send for copied text, or None. A secret (password, one-time code, key, card number) is dropped HERE,
    before anything leaves this process; the backend checks again."""
    from backend.brain.page_kind import looks_secret
    t = (text or "").strip()
    if not t or looks_secret(t):
        return None
    return {"source": "clipboard", "text": t}


def post_context(url: str, token: str, body: dict, timeout: float = 5.0) -> bool:
    req = urllib.request.Request(f"{url}/api/brain/context", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Brain-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


# Documents only, never executables or scripts. Same list as backend/brain/commands.py (this file imports
# only the pure page_kind module from the backend), and the agent re-checks every command it is handed.
OPEN_EXT = {".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv", ".txt", ".md",
            ".png", ".jpg", ".jpeg", ".gif"}


def poll_commands(url: str, token: str, timeout: float = 5.0) -> list[dict]:
    req = urllib.request.Request(f"{url}/api/brain/sensor/commands", headers={"X-Brain-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return list((json.loads(r.read().decode()) or {}).get("commands") or [])
    except Exception:
        return []


def run_command(cmd: dict, opener=None) -> bool:
    """Carry out one command from the backend. Only `open` exists: a web page or a document of a known type."""
    if cmd.get("kind") != "open":
        return False
    target = str(cmd.get("target") or "").strip()
    if target.lower().startswith(("http://", "https://")):
        import webbrowser
        return bool((opener or webbrowser.open)(target))
    p = Path(target)
    if p.suffix.lower() not in OPEN_EXT or not p.is_file():
        return False
    (opener or os.startfile)(str(p))
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--window", type=int, default=15)
    a = ap.parse_args(argv)
    settings = load_settings()
    if a.once:
        print(json.dumps(aggregate(a.window, settings["mapping"]), indent=2))
        return 0
    backlog: list[dict] = []
    last_clip = clipboard_sequence()           # what is on the clipboard at start is not "copied now"
    while True:
        value = aggregate(a.window, settings["mapping"])
        from datetime import datetime, timezone
        backlog.append((datetime.now(timezone.utc).isoformat(), value))
        token = read_token()
        while backlog and post(settings["url"], token, backlog[0][1], ts=backlog[0][0]):
            backlog.pop(0)
        del backlog[:-20]                                  # keep at most 5 min while the backend is down
        if settings.get("clipboard"):
            seq = clipboard_sequence()
            if seq != last_clip:
                last_clip = seq
                body = clipboard_payload(read_clipboard_text())
                if body:
                    post_context(settings["url"], token, body)
        for cmd in poll_commands(settings["url"], token):
            try:
                run_command(cmd)
            except Exception:
                pass


if __name__ == "__main__":
    sys.exit(main())
