"""File manager LLM tools: find / create / copy / move / rename / delete / zip / send.

Every tool returns a string (never raises). Safety lives in core/file_policy.py (what is
allowed) and core/file_confirm.py (destructive ops need a user-approved token).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
import uuid
import zipfile
from pathlib import Path

from backend.core import file_confirm, file_policy as fp

_SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", "$recycle.bin",
              "appdata", "windows", "program files", "program files (x86)", ".mayday_trash"}
_FIND_SECONDS = 10.0
_FIND_CAP = 2000


# ── helpers ─────────────────────────────────────────────────────────────────

def _p(path: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path).strip().strip('"'))))


def _human(n: int) -> str:
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024 or u == "GB":
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n} B"


def _uploads_dir() -> Path:
    from backend.functions.data_export import _uploads_dir as u
    return u()


def _size(p: Path) -> int:
    if p.is_file():
        return p.stat().st_size
    total = 0
    for root, _d, files in os.walk(p):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def _log(action: str, path: Path, **details) -> None:
    try:
        from backend.core.operation_log import get_operation_log
        get_operation_log().record(action, "file", str(path), path.name, details=details or None)
    except Exception:
        pass


def _gate(path, op: str):
    d = fp.check(path, op)
    return d


def _deny(d: fp.Decision) -> str:
    return f"Not allowed: {d.reason}."


def _roots() -> list[Path]:
    home = Path.home()
    out = [home / n for n in ("Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "OneDrive")]
    out += [Path(r) for r in fp.settings()["allowed_roots"]]
    seen, res = set(), []
    for r in out:
        k = os.path.normcase(str(r))
        if k not in seen and r.exists():
            seen.add(k)
            res.append(r)
    return res


# ── read side ───────────────────────────────────────────────────────────────

def fs_find(query: str = "", root: str = "", kind: str = "any", modified_after: str = "",
            min_size_mb: float = 0, limit: int = 15) -> str:
    """Find files/folders by name words (all must match), type, date or size."""
    try:
        words = [w for w in re.split(r"[\s_\-\.]+", query.lower()) if w]
        ext = ""
        if kind and kind.lower() not in ("any", "file", "folder", "dir"):
            ext = "." + kind.lower().lstrip(".")
        after = 0.0
        if modified_after:
            from datetime import datetime
            after = datetime.fromisoformat(modified_after).timestamp()
        starts = [_p(root)] if root else _roots()
        cfg = fp.settings()  # once: settings() re-parses config.yaml (~0.17 s) on every call
        deadline = time.time() + _FIND_SECONDS
        hits, seen, truncated, found = [], 0, False, set()
        for start in starts:
            if fp.check(start, "find", cfg).verdict == fp.DENY:
                continue
            for cur, dirs, files in os.walk(start):
                dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not d.startswith(".")  # hidden tool dirs: noise
                           and not fp.is_protected(os.path.join(cur, d), cfg)]
                names = ([(d, True) for d in dirs] if kind.lower() in ("any", "folder", "dir") else []) + \
                        ([(f, False) for f in files] if kind.lower() not in ("folder", "dir") else [])
                for name, is_dir in names:
                    seen += 1
                    low = name.lower()
                    if words and not all(w in low for w in words):
                        continue
                    if ext and not low.endswith(ext):
                        continue
                    full = Path(cur) / name
                    try:
                        st = full.stat()
                    except OSError:
                        continue
                    if after and st.st_mtime < after:
                        continue
                    if min_size_mb and not is_dir and st.st_size < min_size_mb * 1048576:
                        continue
                    key = os.path.normcase(str(full))
                    if key in found:  # a favourite folder is walked again inside the home root
                        continue
                    found.add(key)
                    hits.append((full, is_dir, st))
                if time.time() > deadline or seen > _FIND_CAP * 50 or len(hits) >= _FIND_CAP:
                    truncated = True
                    break
            if truncated:
                break
        # rank: shorter name (closer to query) first, then newest
        hits.sort(key=lambda h: (len(h[0].name), -h[2].st_mtime))
        limit = max(1, min(int(limit), 50))
        top = hits[:limit]
        if not top:
            return f"No files found for '{query}'." + (" (search hit its time limit; try a narrower folder)" if truncated else "")
        from datetime import datetime
        lines = [f"{'[DIR] ' if d else ''}{p}  ({'folder' if d else _human(st.st_size)}, "
                 f"{datetime.fromtimestamp(st.st_mtime):%Y-%m-%d})" for p, d, st in top]
        more = f"\n(+{len(hits) - limit} more; narrow the query)" if len(hits) > limit else ""
        note = "\n(search hit its time limit, results may be incomplete)" if truncated else ""
        amb = "\nSeveral matches: ask the user which one before acting." if len(top) > 1 else ""
        return f"Found {len(hits)} match(es):\n" + "\n".join(lines) + more + note + amb
    except Exception as e:
        return f"Search failed: {e}"


def fs_info(path: str) -> str:
    try:
        p = _p(path)
        d = fp.check(p, "info")
        if d.verdict == fp.DENY:
            return _deny(d)
        if not p.exists():
            return f"Not found: {p}"
        st = p.stat()
        from datetime import datetime
        out = [f"Path: {p}", f"Type: {'folder' if p.is_dir() else 'file'}",
               f"Size: {_human(_size(p))}", f"Modified: {datetime.fromtimestamp(st.st_mtime):%Y-%m-%d %H:%M}"]
        if p.is_dir():
            n = sum(len(f) for _r, _d, f in os.walk(p))
            out.append(f"Files inside: {n}")
        return "\n".join(out)
    except Exception as e:
        return f"Info failed: {e}"


def fs_tree(path: str, depth: int = 2) -> str:
    try:
        p = _p(path)
        d = fp.check(p, "tree")
        if d.verdict == fp.DENY:
            return _deny(d)
        if not p.is_dir():
            return f"Not a folder: {p}"
        depth = max(1, min(int(depth), 4))
        lines, count = [str(p)], 0

        def walk(cur: Path, level: int):
            nonlocal count
            try:
                entries = sorted(cur.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
            except OSError:
                return
            for e in entries:
                if count >= 150:
                    return
                count += 1
                lines.append("  " * level + ("[DIR] " if e.is_dir() else "") + e.name)
                if e.is_dir() and level < depth and e.name.lower() not in _SKIP_DIRS:
                    walk(e, level + 1)

        walk(p, 1)
        if count >= 150:
            lines.append("… (truncated)")
        return "\n".join(lines)
    except Exception as e:
        return f"Tree failed: {e}"


# ── create / copy / move / rename ───────────────────────────────────────────

def fs_create_folder(path: str, confirm: str = "") -> str:
    try:
        p = _p(path)
        d = _gate(p, "create")
        if d.verdict == fp.DENY:
            return _deny(d)
        if d.verdict == fp.CONFIRM and not file_confirm.consume(confirm, "create", [str(p)]):
            return file_confirm.request("create", [str(p)], f"Create folder {p} (outside your usual folders)?")
        p.mkdir(parents=True, exist_ok=True)
        _log("create", p, kind="folder")
        return f"Created folder: {p}"
    except Exception as e:
        return f"Could not create folder: {e}"


def fs_create_file(path: str, content: str = "", confirm: str = "") -> str:
    try:
        p = _p(path)
        d = _gate(p, "create")
        if d.verdict == fp.DENY:
            return _deny(d)
        exists = p.exists()
        op = "overwrite" if exists else "create"
        if exists or d.verdict == fp.CONFIRM:
            if not file_confirm.consume(confirm, op, [str(p)]):
                msg = f"Overwrite existing file {p}?" if exists else f"Create {p} (outside your usual folders)?"
                return file_confirm.request(op, [str(p)], msg)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content or "", encoding="utf-8")
        _log("create" if not exists else "update", p, kind="file", bytes=len(content or ""))
        return f"{'Overwrote' if exists else 'Created'} file: {p}"
    except Exception as e:
        return f"Could not create file: {e}"


def _dest_for(src: Path, dest: Path) -> Path:
    """`dest` that is an existing folder means 'into it'."""
    return dest / src.name if dest.is_dir() else dest


def fs_copy(source: str, destination: str, confirm: str = "") -> str:
    try:
        s, dst = _p(source), _p(destination)
        target = _dest_for(s, dst)
        for path, op in ((s, "read"), (target, "copy")):
            d = _gate(path, op)
            if d.verdict == fp.DENY:
                return _deny(d)
        if not s.exists():
            return f"Not found: {s}"
        if _gate(target, "copy").verdict == fp.CONFIRM or target.exists():
            op = "overwrite" if target.exists() else "copy"
            if not file_confirm.consume(confirm, op, [str(s), str(target)]):
                msg = f"{target} already exists. Overwrite it with a copy of {s}?" if target.exists() \
                    else f"Copy {s} to {target} (outside your usual folders)?"
                return file_confirm.request(op, [str(s), str(target)], msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _trash(target)  # replaced item stays recoverable
        if s.is_dir():
            # skip nested secrets (.env, .ssh, tokens...) and symlinks: only the top folder was checked
            def _skip(d, names):
                return {n for n in names if os.path.islink(os.path.join(d, n)) or fp.is_protected(os.path.join(d, n))}
            shutil.copytree(s, target, ignore=_skip)
        else:
            shutil.copy2(s, target)
        _log("create", target, kind="copy", source=str(s))
        return f"Copied {s} → {target}"
    except Exception as e:
        return f"Copy failed: {e}"


def fs_move(source: str, destination: str, confirm: str = "") -> str:
    try:
        s, dst = _p(source), _p(destination)
        target = _dest_for(s, dst)
        for path in (s, target):
            d = _gate(path, "move")
            if d.verdict == fp.DENY:
                return _deny(d)
        if not s.exists():
            return f"Not found: {s}"
        needs = target.exists() or _gate(target, "move").verdict == fp.CONFIRM or _gate(s, "move").verdict == fp.CONFIRM
        if needs:
            op = "overwrite" if target.exists() else "move"
            if not file_confirm.consume(confirm, op, [str(s), str(target)]):
                msg = f"{target} already exists. Replace it by moving {s} there?" if target.exists() \
                    else f"Move {s} to {target}? (path is outside your usual folders)"
                return file_confirm.request(op, [str(s), str(target)], msg)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            _trash(target)
        shutil.move(str(s), str(target))
        _log("update", target, kind="move", source=str(s))
        return f"Moved {s} → {target}"
    except Exception as e:
        return f"Move failed: {e}"


def fs_rename(path: str, new_name: str, confirm: str = "") -> str:
    try:
        s = _p(path)
        if not new_name or any(c in new_name for c in '\\/:*?"<>|'):
            return "Invalid new name: give just a file name, no folders or special characters."
        return fs_move(str(s), str(s.with_name(new_name)), confirm)
    except Exception as e:
        return f"Rename failed: {e}"


# ── delete (Recycle Bin / .mayday_trash, never permanent) ───────────────────

def _trash(p: Path) -> str:
    """Reversible delete. Uses the OS Recycle Bin when send2trash exists, else a trash folder."""
    if fp.settings()["use_recycle_bin"]:
        try:
            from send2trash import send2trash  # type: ignore
            send2trash(str(p))
            return "Recycle Bin"
        except ImportError:
            pass
    trash = Path.home() / ".mayday_trash"
    trash.mkdir(exist_ok=True)
    dest = trash / f"{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:4]}_{p.name}"
    shutil.move(str(p), str(dest))
    return str(dest)


def fs_delete(paths: str, confirm: str = "") -> str:
    """paths: one path, or several separated by newlines or ' | '."""
    try:
        items = [_p(x) for x in re.split(r"\n|\s\|\s", paths) if x.strip()]
        if not items:
            return "No path given."
        for p in items:
            d = _gate(p, "delete")
            if d.verdict == fp.DENY:
                return _deny(d)
        missing = [str(p) for p in items if not p.exists()]
        if missing:
            return "Not found: " + ", ".join(missing)
        strs = [str(p) for p in items]
        if not file_confirm.consume(confirm, "delete", strs):
            sizes = [f"{p}  ({'folder' if p.is_dir() else 'file'}, {_human(_size(p))})" for p in items]
            return file_confirm.request(
                "delete", strs,
                f"Delete {len(items)} item(s)? They go to the Recycle Bin, so you can restore them.", lines=sizes)
        where = []
        for p in items:
            where.append(_trash(p))
            _log("delete", p, to=where[-1])
        return f"Deleted {len(items)} item(s), recoverable from {where[0]}: " + ", ".join(p.name for p in items)
    except Exception as e:
        return f"Delete failed: {e}"


# ── zip & send ──────────────────────────────────────────────────────────────

def _zip_to_uploads(items: list[Path], name: str = "") -> Path:
    base = re.sub(r"[^\w\-. ]+", "_", name or (items[0].stem if len(items) == 1 else "files")).strip() or "files"
    out = _uploads_dir() / f"{uuid.uuid4().hex[:12]}_{base}.zip"
    cfg = fp.settings()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for it in items:
            if it.is_dir():
                for root, dirs, files in os.walk(it):
                    dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not fp.is_protected(os.path.join(root, d), cfg)]
                    for f in files:
                        fp_ = Path(root) / f
                        if fp.is_protected(fp_, cfg):
                            continue
                        z.write(fp_, Path(it.name) / fp_.relative_to(it))
            else:
                z.write(it, it.name)
    return out


def _split_list(paths: str) -> list[Path]:
    return [_p(x) for x in re.split(r"\n|\s\|\s", paths) if x.strip()]


def _too_big(label: str, raw: int) -> str:
    """Checked before copying/zipping: every send/zip leaves a copy in uploads/, so a huge folder would fill the disk."""
    cap = fp.settings()["max_download_mb"]
    if raw > cap * 1048576:
        return (f"{label} is {_human(raw)}, over the {cap:.0f} MB limit for sending or zipping "
                "(file_manager.max_download_mb). Pick a smaller folder or specific files.")
    return ""


def fs_zip(paths: str, name: str = "") -> str:
    try:
        items = _split_list(paths)
        for p in items:
            d = _gate(p, "zip")
            if d.verdict == fp.DENY:
                return _deny(d)
            if not p.exists():
                return f"Not found: {p}"
        big = _too_big("That selection", sum(_size(p) for p in items))
        if big:
            return big
        z = _zip_to_uploads(items, name)
        return _delivery_json(z, f"Zipped {len(items)} item(s) → {z.name} ({_human(z.stat().st_size)})")
    except Exception as e:
        return f"Zip failed: {e}"


def _delivery_json(f: Path, message: str, original: Path | None = None) -> str:
    from backend.core.openui_builder import file_ui
    url = f"/uploads/{f.name}"
    fmt = f.suffix.lstrip(".").upper() or "FILE"
    return json.dumps({
        "message": message,
        "file_path": str(f),
        "files": [{"format": fmt.lower(), "file_id": f.name, "name": f.name, "url": url, "path": str(f)}],
        "ui": file_ui(f.name, url, fmt, _human(f.stat().st_size), str(original or f)),
    })


def fs_send(path: str, via: str = "chat") -> str:
    """Retrieve a file/folder and deliver it. via: chat (download card), telegram."""
    try:
        s = _p(path)
        d = _gate(s, "send")
        if d.verdict == fp.DENY:
            return _deny(d)
        if not s.exists():
            return f"Not found: {s}"
        cfg = fp.settings()
        limit = cfg["max_send_mb"] * 1048576
        raw = _size(s)
        big = _too_big(s.name, raw)
        if big:
            return big
        zipped = False
        if s.is_dir() or raw > cfg["zip_threshold_mb"] * 1048576:
            out = _zip_to_uploads([s])
            zipped = True
        else:
            out = _uploads_dir() / f"{uuid.uuid4().hex[:12]}_{s.name}"
            shutil.copy2(s, out)
        size = out.stat().st_size
        if via.lower() == "telegram":
            if size > limit:
                out.unlink(missing_ok=True)  # the oversized copy is useless
                return (f"{s.name} is {_human(size)} even after zipping, over the {cfg['max_send_mb']:.0f} MB Telegram limit. "
                        "Offer the download link in chat instead (via='chat').")
            from backend.telegram.push import push_file
            ok, why = push_file(str(out), f"{s.name}")
            if not ok:
                return f"Could not send to Telegram: {why}"
            _log("update", s, kind="send", via="telegram")
            return f"Sent {s.name} to your Telegram ({_human(size)}{', zipped' if zipped else ''})."
        _log("update", s, kind="send", via="chat")
        return _delivery_json(out, f"Ready: {s.name}{' (zipped)' if zipped else ''} ({_human(size)}).", s)
    except Exception as e:
        return f"Send failed: {e}"


# ── organize (bulk, one confirm) ────────────────────────────────────────────

_TYPE_FOLDERS = {
    "Images": {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "heic", "tiff"},
    "Documents": {"pdf", "doc", "docx", "txt", "rtf", "odt", "md", "ppt", "pptx", "key"},
    "Spreadsheets": {"xls", "xlsx", "csv", "ods", "tsv"},
    "Videos": {"mp4", "mkv", "mov", "avi", "webm", "wmv"},
    "Audio": {"mp3", "wav", "flac", "m4a", "aac", "ogg"},
    "Archives": {"zip", "rar", "7z", "tar", "gz"},
    "Installers": {"exe", "msi", "dmg", "apk"},
    "Code": {"py", "js", "ts", "tsx", "json", "html", "css", "java", "cpp", "c", "go", "rs"},
}


def _organize_target(f: Path, rule: str) -> str:
    ext = f.suffix.lower().lstrip(".")
    if rule == "date":
        return time.strftime("%Y-%m", time.localtime(f.stat().st_mtime))
    if rule == "extension":
        return (ext.upper() + " files") if ext else "No extension"
    for folder, exts in _TYPE_FOLDERS.items():
        if ext in exts:
            return folder
    return "Other"


def _free_name(dest: Path) -> Path:
    if not dest.exists():
        return dest
    for i in range(2, 1000):
        cand = dest.with_name(f"{dest.stem} ({i}){dest.suffix}")
        if not cand.exists():
            return cand
    return dest.with_name(f"{dest.stem}-{uuid.uuid4().hex[:6]}{dest.suffix}")


def fs_organize(folder: str, rule: str = "type", confirm: str = "") -> str:
    """Sort the files directly inside `folder` into sub-folders by type, date (YYYY-MM) or extension."""
    try:
        root = _p(folder)
        d = _gate(root, "move")
        if d.verdict == fp.DENY:
            # a top-level allowed root (e.g. the home folder) is denied for move, but organizing inside is fine
            if "top-level allowed root" not in d.reason:
                return _deny(d)
        if not root.is_dir():
            return f"Not a folder: {root}"
        rule = (rule or "type").lower()
        if rule not in ("type", "date", "extension"):
            return "rule must be one of: type, date, extension."
        plan: list[tuple[Path, Path]] = []
        cfg = fp.settings()
        for f in sorted(root.iterdir()):
            if not f.is_file() or f.name.startswith(".") or fp.is_protected(f, cfg):
                continue
            plan.append((f, root / _organize_target(f, rule) / f.name))
        if not plan:
            return f"Nothing to organize in {root} (no loose files)."
        key = [str(root), rule] + [str(a) for a, _ in plan]
        if not file_confirm.consume(confirm, "organize", key):
            by: dict[str, int] = {}
            for _a, b in plan:
                by[b.parent.name] = by.get(b.parent.name, 0) + 1
            lines = [f"{n} file(s) → {name}/" for name, n in sorted(by.items())]
            return file_confirm.request(
                "organize", key,
                f"Organize {len(plan)} loose file(s) in {root} into sub-folders by {rule}? Nothing is deleted or overwritten.",
                lines=lines)
        moved = 0
        for src, dst in plan:
            if not src.exists():
                continue
            dst.parent.mkdir(exist_ok=True)
            final = _free_name(dst)
            shutil.move(str(src), str(final))
            moved += 1
            _log("update", final, kind="organize", source=str(src))
        return f"Organized {moved} file(s) in {root} by {rule}."
    except Exception as e:
        return f"Organize failed: {e}"


# ── registry glue ───────────────────────────────────────────────────────────

def _tool(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
        "type": "object", "properties": {k: {"type": v[0], "description": v[1]} for k, v in props.items()},
        "required": required}}}


_CONFIRM = ("string", "Approval token from a previous needs_confirmation result. Only pass it after the user said yes.")

FS_TOOL_DEFINITIONS = [
    _tool("fs_find", "Find files or folders anywhere on the user's computer by name words, type, date or size. "
          "Use for 'where is my X', 'find the invoice from last month', before moving, sending or deleting.",
          {"query": ("string", "Words in the file name"), "root": ("string", "Folder to search (default: Desktop, Documents, Downloads, Pictures...)"),
           "kind": ("string", "any | folder | an extension like pdf, docx, jpg"),
           "modified_after": ("string", "ISO date, only files changed after it"),
           "min_size_mb": ("number", "Only files at least this large"), "limit": ("integer", "Max results (default 15)")}, []),
    _tool("fs_info", "Size, type, modified date and file count of a file or folder.", {"path": ("string", "File or folder")}, ["path"]),
    _tool("fs_tree", "Show the folder structure of a directory (depth 1-4).",
          {"path": ("string", "Folder"), "depth": ("integer", "Levels to show (default 2)")}, ["path"]),
    _tool("fs_create_folder", "Create a folder (and parents) anywhere on the computer.",
          {"path": ("string", "Folder path to create"), "confirm": _CONFIRM}, ["path"]),
    _tool("fs_create_file", "Create a new text file with content. Overwriting an existing file needs the user's approval.",
          {"path": ("string", "File path"), "content": ("string", "File content"), "confirm": _CONFIRM}, ["path"]),
    _tool("fs_copy", "Copy a file or folder to another location. Asks approval before overwriting.",
          {"source": ("string", "What to copy"), "destination": ("string", "Target folder or full target path"), "confirm": _CONFIRM},
          ["source", "destination"]),
    _tool("fs_move", "Move a file or folder to another location. Asks approval before replacing something.",
          {"source": ("string", "What to move"), "destination": ("string", "Target folder or full target path"), "confirm": _CONFIRM},
          ["source", "destination"]),
    _tool("fs_rename", "Rename a file or folder (new name only, no path).",
          {"path": ("string", "Current path"), "new_name": ("string", "New name"), "confirm": _CONFIRM}, ["path", "new_name"]),
    _tool("fs_delete", "Delete files or folders (sent to the Recycle Bin, recoverable). ALWAYS asks the user for approval first: "
          "the first call returns needs_confirmation; call again with confirm only after the user says yes.",
          {"paths": ("string", "One path, or several separated by newlines"), "confirm": _CONFIRM}, ["paths"]),
    _tool("fs_organize", "Tidy a folder: sort the loose files inside it into sub-folders by type (Images, Documents...), date (YYYY-MM) or extension. "
          "Shows the plan and needs ONE approval for the whole batch; nothing is deleted or overwritten. Use for 'clean up / organize my Downloads'.",
          {"folder": ("string", "Folder to organize"), "rule": ("string", "type (default) | date | extension"), "confirm": _CONFIRM}, ["folder"]),
    _tool("fs_zip", "Zip files and/or folders into one .zip and return a download card.",
          {"paths": ("string", "One or more paths separated by newlines"), "name": ("string", "Zip name (optional)")}, ["paths"]),
    _tool("fs_send", "Retrieve a file or folder from the computer and send it to the user. Large files and folders are zipped automatically. "
          "via='chat' gives a download card; via='telegram' sends it to the user's Telegram.",
          {"path": ("string", "File or folder to send"), "via": ("string", "chat (default) or telegram")}, ["path"]),
]

FS_FUNCTIONS = {
    "fs_find": fs_find, "fs_info": fs_info, "fs_tree": fs_tree,
    "fs_create_folder": fs_create_folder, "fs_create_file": fs_create_file,
    "fs_copy": fs_copy, "fs_move": fs_move, "fs_rename": fs_rename,
    "fs_delete": fs_delete, "fs_organize": fs_organize, "fs_zip": fs_zip, "fs_send": fs_send,
}
FS_TOOL_NAMES = set(FS_FUNCTIONS)

FS_PARAM_ALIASES = {
    "fs_find": {"name": "query", "q": "query", "keyword": "query", "folder": "root", "directory": "root", "type": "kind", "ext": "kind"},
    "fs_info": {"file": "path", "folder": "path"},
    "fs_tree": {"folder": "path", "directory": "path"},
    "fs_create_folder": {"folder": "path", "directory": "path", "name": "path"},
    "fs_create_file": {"file": "path", "filename": "path", "text": "content"},
    "fs_copy": {"src": "source", "from": "source", "path": "source", "dest": "destination", "to": "destination", "target": "destination"},
    "fs_move": {"src": "source", "from": "source", "path": "source", "dest": "destination", "to": "destination", "target": "destination"},
    "fs_rename": {"file": "path", "name": "new_name", "newname": "new_name"},
    "fs_delete": {"path": "paths", "file": "paths", "files": "paths", "items": "paths"},
    "fs_organize": {"path": "folder", "directory": "folder", "by": "rule", "sort_by": "rule"},
    "fs_zip": {"path": "paths", "files": "paths", "folder": "paths", "source": "paths"},
    "fs_send": {"file": "path", "folder": "path", "channel": "via", "to": "via", "method": "via"},
}
