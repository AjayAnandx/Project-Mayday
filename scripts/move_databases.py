"""One-time move of project SQLite files into database/<name>/ (see backend/db/database.py db_home).

Stop every Mayday backend first (NSSM service, dev server): an open database must not be moved.
Run from the project root:  venv\\Scripts\\python scripts\\move_databases.py [--apply]
Without --apply it only prints the plan.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.db.database import ROOT, db_home  # noqa: E402

SKIP = {"node_modules", "venv", ".venv", ".git", "database", "frontend", "backups"}
apply = "--apply" in sys.argv

for src in sorted(ROOT.rglob("*.db")):
    if SKIP & set(src.relative_to(ROOT).parts) or src.name.count(".") > 1:  # brain.<stamp>.db = backups
        continue
    dst = db_home(src)
    print(f"{src.relative_to(ROOT)} -> {dst.relative_to(ROOT)}")
    if not apply:
        continue
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():  # made by new code before the move (re-imported from old JSON): keep it aside, never delete
        for f in dst.parent.glob(dst.name + "*"):
            f.rename(f.with_name(f.name + ".stray"))
    for ext in ("-wal", "-shm", ""):  # sidecars travel with the file; SQLite replays the WAL on next open
        side = src.with_name(src.name + ext)
        if side.exists():
            side.rename(dst.with_name(dst.name + ext))
print("done" if apply else "dry run: add --apply to move")
