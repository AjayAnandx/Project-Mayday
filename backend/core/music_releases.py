"""Music companion: notice new releases from the artists behind your favourite and repeated songs.

    scan()               every ~12 h: for each watched artist read their singles and albums from YouTube Music.
                         The FIRST scan of an artist only records what exists (seed): nothing is announced.
    next_candidate()     the one release worth a "shall I play it?" card today (max_cards_per_day), or None
    play_payload()       resolve a release into the `music` message the PlayerBar understands

YouTube Music gives a release YEAR, not a date, so "new" means "first seen after the artist was seeded". Remixes,
bass-boosted / vocals-only versions, compilations and background scores are skipped (skip_words below + config).
"""
from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from backend.core import music_taste as taste

logger = logging.getLogger(__name__)

SKIP_WORDS = ("bass boosted", "vocals only", "vocals", "vocal drop", "karaoke", "remastered", "remaster", "live", "version",
              "anniversary", "hits", "best of", "melodies", "collection", "jukebox", "original background score",
              "background score", "mashup", "slowed", "reverb", "8d", "lofi", "lo-fi", "playlist", "mix")
MAX_AGE_DAYS = 14
META_KEY = "releases_last_scan"
_scan_lock = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (title or "").lower())


def is_noise(title: str, extra: list[str] | None = None) -> bool:
    t = f" {re.sub(r'[^a-z0-9]+', ' ', (title or '').lower()).strip()} "
    return any(f" {w} " in t for w in (*SKIP_WORDS, *(extra or [])))


def _hist(hist=None):
    from backend.core.music_history import get_music_history
    return hist or get_music_history()


def fetch_releases(ytm, artist_id: str, pause=None) -> list[dict]:
    """[{title, kind, browse_id, year}] newest first, from the artist's singles and albums sections."""
    art = ytm.get_artist(artist_id) or {}
    out: list[dict] = []
    for section, kind in (("singles", "Single"), ("albums", "Album")):
        sec = art.get(section) or {}
        items = sec.get("results") or []
        if sec.get("browseId") and sec.get("params"):
            if pause:
                pause()
            try:
                items = ytm.get_artist_albums(sec["browseId"], sec["params"], limit=10, order="Recency") or items
            except Exception as e:
                logger.debug("get_artist_albums %s/%s failed: %s", artist_id, section, e)
        for it in items:
            if it.get("title"):
                out.append({"title": it["title"], "kind": kind, "browse_id": it.get("browseId") or "",
                            "year": str(it.get("year") or "")})
    return out


def scan(hist=None, ytm=None, now: datetime | None = None, pause=None) -> dict:
    """One pass over the watch list. Returns {"artists", "new", "seeded", "errors"}."""
    hist = _hist(hist)
    now = now or _now()
    if ytm is None:
        from backend.core.youtube_client import _get_ytm
        ytm = _get_ytm()
    if ytm is None:
        return {"artists": 0, "new": 0, "seeded": 0, "errors": 1, "error": "ytmusicapi unavailable"}
    cfg = taste.cfg()
    if pause is None:
        pause = lambda: time.sleep(random.uniform(0.5, 1.5))        # noqa: E731  (be gentle with YouTube Music)
    res = {"artists": 0, "new": 0, "seeded": 0, "errors": 0}
    first_year = now.year - 1
    for entry in taste.watchlist(hist, now=now):
        aid = entry["artist_id"]
        hist.execute("INSERT OR IGNORE INTO music_artists(artist_id, name) VALUES (?,?)", (aid, entry["name"]))
        row = hist.query("SELECT seeded_at FROM music_artists WHERE artist_id=?", (aid,))[0]
        first = not row["seeded_at"]
        try:
            pause()
            releases = fetch_releases(ytm, aid, pause)
        except Exception as e:
            res["errors"] += 1
            logger.debug("scan %s failed: %s", entry["name"], e)
            continue
        res["artists"] += 1
        for r in releases:
            if is_noise(r["title"], cfg["skip_words"]) or (r["year"].isdigit() and int(r["year"]) < first_year):
                continue
            key = norm(r["title"])
            if not key or hist.query("SELECT 1 FROM music_seen WHERE rkey=?", (key,)):
                continue                                              # already known (any artist): announce once
            hist.execute("INSERT INTO music_seen(artist_id, rkey, title, kind, browse_id, year, first_seen, seed) "
                         "VALUES (?,?,?,?,?,?,?,?)",
                         (aid, key, r["title"], r["kind"], r["browse_id"], r["year"], now.isoformat(), int(first)))
            res["seeded" if first else "new"] += 1
        hist.execute("UPDATE music_artists SET name=?, seeded_at=COALESCE(seeded_at, ?), last_scan=? WHERE artist_id=?",
                     (entry["name"], now.isoformat(), now.isoformat(), aid))
    hist.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (META_KEY, now.isoformat()))
    return res


def scan_due(hist=None, now: datetime | None = None) -> bool:
    hist = _hist(hist)
    rows = hist.query("SELECT value FROM meta WHERE key=?", (META_KEY,))
    last = taste._parse(rows[0]["value"]) if rows else None
    return last is None or ((now or _now()) - last) >= timedelta(hours=taste.cfg()["scan_hours"])


def maybe_scan_async(hist=None) -> bool:
    """Start a scan in the background when one is due. Never blocks the caller; at most one runs at a time."""
    hist = _hist(hist)
    if not taste.cfg()["enabled"] or not scan_due(hist) or not _scan_lock.acquire(blocking=False):
        return False
    # stamp first so a slow or failing scan is not restarted by the next tick
    hist.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (META_KEY, _now().isoformat()))

    def run():
        try:
            scan(hist)
        except Exception as e:
            logger.warning("music release scan failed: %s", e)
        finally:
            _scan_lock.release()
    threading.Thread(target=run, daemon=True, name="music-release-scan").start()
    return True


def _cards_today(hist, now: datetime) -> int:
    start = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).isoformat()
    return hist.query("SELECT COUNT(*) AS n FROM music_seen WHERE notified_at >= ?", (start,))[0]["n"]


def pending(hist=None, now: datetime | None = None) -> list[dict]:
    """Unannounced, non-seed releases from the last MAX_AGE_DAYS, best artist first."""
    hist = _hist(hist)
    now = now or _now()
    since = (now - timedelta(days=MAX_AGE_DAYS)).isoformat()
    rows = hist.query("SELECT s.*, a.name AS artist, COALESCE(a.muted, 0) AS muted FROM music_seen s "
                      "LEFT JOIN music_artists a ON a.artist_id = s.artist_id "
                      "WHERE s.seed=0 AND s.notified_at IS NULL AND s.first_seen >= ?", (since,))
    rows = [r for r in rows if not r["muted"]]
    scores = {e["artist_id"]: e for e in taste.watchlist(hist, n=200, resolve_budget=0, now=now, pause=False)}
    rows = [dict(r, entry=scores[r["artist_id"]]) for r in rows if r["artist_id"] in scores]
    rows.sort(key=lambda r: (r["entry"]["score"], r["first_seen"]), reverse=True)
    return rows


def next_candidate(hist=None, now: datetime | None = None) -> dict | None:
    """The proactive candidate for the best pending release, or None (cap reached, nothing new). The release is
    marked announced here, so it is offered once; the proactive system handles dismissals from then on."""
    hist = _hist(hist)
    now = now or _now()
    cfg = taste.cfg()
    if not cfg["enabled"] or _cards_today(hist, now) >= cfg["max_cards_per_day"]:
        return None
    rows = pending(hist, now)
    if not rows:
        return None
    r = rows[0]
    hist.execute("UPDATE music_seen SET notified_at=? WHERE artist_id=? AND rkey=?",
                 (now.isoformat(), r["artist_id"], r["rkey"]))
    return {
        "type": "new_release", "source": "music.releases", "surface": "chip", "mode": "nudge", "urgency": "low",
        "text": f"New release: \"{r['title']}\" by {r['artist']} - shall I play it?",
        "why": taste.why(r["entry"]), "evidence": [f"music:{r['artist_id']}"],
        "dedupe": f"newrel:{r['artist_id']}", "cooldown_hours": 72, "max_declines": 3,
        "value": 0.8, "confidence": 0.9, "expires_in_min": 3 * 24 * 60,
        "action": {"kind": "music_play_release", "payload": {"artist_id": r["artist_id"], "rkey": r["rkey"]}}}


def play_payload(artist_id: str, rkey: str, hist=None, ytm=None) -> dict:
    """{"music": {"action": "play", "track": ..., "queue": [...]}}: the release's first track resolved to a stream,
    the rest of the release queued. Raises ValueError when it cannot be played."""
    from backend.core.youtube_client import _get_ytm, _normalize_track, resolve_stream
    from backend.functions.media_functions import _music_payload
    hist = _hist(hist)
    rows = hist.query("SELECT s.browse_id, s.title, a.name AS artist FROM music_seen s "
                      "LEFT JOIN music_artists a ON a.artist_id = s.artist_id WHERE s.artist_id=? AND s.rkey=?",
                      (artist_id, rkey))
    if not rows or not rows[0]["browse_id"]:
        raise ValueError("release not found")
    ytm = ytm or _get_ytm()
    if ytm is None:
        raise ValueError("YouTube Music is unavailable")
    album = ytm.get_album(rows[0]["browse_id"]) or {}
    thumbs = album.get("thumbnails") or []
    tracks = []
    for t in album.get("tracks") or []:
        if t.get("videoId"):
            tracks.append(_normalize_track({**t, "thumbnails": t.get("thumbnails") or thumbs,
                                            "artists": t.get("artists") or [{"name": rows[0]["artist"] or ""}]}))
    if not tracks:
        raise ValueError("release has no playable tracks")
    stream = resolve_stream(tracks[0]["video_id"])
    if stream.get("error"):
        raise ValueError(stream["error"])
    hist.execute("UPDATE music_seen SET notified_at=COALESCE(notified_at, ?) WHERE artist_id=? AND rkey=?",
                 (_now().isoformat(), artist_id, rkey))
    return json.loads(_music_payload(tracks[0], stream["stream_url"], queue=tracks[1:15],
                                     is_audio_only=bool(stream.get("is_audio_only"))))
