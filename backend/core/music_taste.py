"""Music companion: which artists you care about, learned from SONGS (not from a follow list).

    counted_songs(hist)      songs that count: a favourite, or played 2+ times (a repeat)
    song_artists(hist, vid)  the artists credited ON that song (channel id + name), from YouTube Music, cached
    watchlist(hist)          top artists by score, with the songs that earned the score

Artist score = sum over their counted songs of: 3 if favourite, plus every play weighted by recency (half-life
60 days), x1.5 for a song played 3+ times, scaled down by how often that song was skipped early (at most -50%).
The lead credited artist gets the full amount, co-credited artists half.
Everything is local; the only network call is asking YouTube Music who sang a song (once per song, cached).
"""
from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone

from backend.core.config import load_config

logger = logging.getLogger(__name__)

HALF_LIFE_DAYS = 60.0
FAV_WEIGHT = 3.0
REPEAT_BONUS = 1.5
MIN_SCORE = 0.9     # a co-credit on a song played twice (1.0 before decay) still counts
CO_CREDIT = 0.5
RETRY_EMPTY_DAYS = 7


def cfg() -> dict:
    c = ((load_config().get("music") or {}).get("releases") or {})
    return {"enabled": bool(c.get("enabled", True)), "max_artists": int(c.get("max_artists", 20)),
            "scan_hours": float(c.get("scan_hours", 12)), "max_cards_per_day": int(c.get("max_cards_per_day", 1)),
            "skip_words": [str(w).lower() for w in (c.get("skip_words") or [])]}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(s: str) -> datetime | None:
    try:
        d = datetime.fromisoformat((s or "").replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _favourites() -> dict[str, dict]:
    """video_id -> favourite node properties (the heart button stores favourites in the knowledge graph)."""
    out: dict[str, dict] = {}
    try:
        from backend.memory.knowledge_graph import get_graph
        for n in get_graph().get_nodes_by_type("favorite_song"):
            p = n.get("properties") or {}
            vid = (p.get("video_id") or "").strip()
            if vid:
                out[vid] = p
    except Exception as e:
        logger.debug("favourites unavailable: %s", e)
    return out


def counted_songs(hist, now: datetime | None = None) -> dict[str, dict]:
    """{video_id: {title, artist, fav, plays, weight}} for favourites and repeated songs only.
    weight = decayed play count (a play today = 1, 60 days ago = 0.5)."""
    now = now or _now()
    songs: dict[str, dict] = {}
    for p in hist.plays():
        vid = (p.get("video_id") or "").strip()
        if not vid:
            continue
        s = songs.setdefault(vid, {"title": p.get("title", ""), "artist": p.get("artist", ""), "fav": False,
                                   "plays": 0, "weight": 0.0})
        s["plays"] += 1
        when = _parse(p.get("played_at", ""))
        age = max(0.0, (now - when).total_seconds() / 86400) if when else 365.0
        s["weight"] += 0.5 ** (age / HALF_LIFE_DAYS)
    for vid, p in _favourites().items():
        s = songs.setdefault(vid, {"title": p.get("title", ""), "artist": p.get("artist", ""), "fav": False,
                                   "plays": 0, "weight": 0.0})
        s["fav"] = True
    return {v: s for v, s in songs.items() if s["fav"] or s["plays"] >= 2}


def _early_skip_rate(hist, vid: str) -> float:
    """Share of this song's recorded listens that were left early; 0 until there are 3 listens to judge from."""
    rows = hist.query("SELECT event, played_sec, duration_sec FROM music_events WHERE video_id=?", (vid,))
    if len(rows) < 3:
        return 0.0
    early = 0
    for r in rows:
        if r["event"] != "skipped":
            continue
        dur = r["duration_sec"] or 0
        if (dur and r["played_sec"] < 0.3 * dur) or (not dur and r["played_sec"] < 30):
            early += 1
    return early / len(rows)


def _resolve_song_artists(vid: str, fallback_name: str) -> list[dict]:
    from backend.core.youtube_client import _get_ytm
    ytm = _get_ytm()
    if ytm is None:
        return []
    found: list[dict] = []
    try:
        tracks = (ytm.get_watch_playlist(videoId=vid, limit=1) or {}).get("tracks") or []
        for a in (tracks[0].get("artists") if tracks else None) or []:
            if isinstance(a, dict) and a.get("id") and a.get("name"):
                found.append({"id": a["id"], "name": a["name"]})
    except Exception as e:
        logger.debug("watch playlist for %s failed: %s", vid, e)
    if not found and fallback_name and fallback_name != "Unknown":
        try:
            hit = (ytm.search(fallback_name, filter="artists", limit=1) or [None])[0]
            if hit and hit.get("browseId"):
                found.append({"id": hit["browseId"], "name": hit.get("artist") or fallback_name})
        except Exception as e:
            logger.debug("artist search for %r failed: %s", fallback_name, e)
    return found


def song_artists(hist, vid: str, fallback_name: str = "", resolve: bool = True) -> list[dict] | None:
    """[{id, name}] credited on the song. None = not known yet (and `resolve` was False or the lookup is pending).
    An empty answer is cached too and retried after a week."""
    rows = hist.query("SELECT artists, resolved_at FROM music_song_artists WHERE video_id=?", (vid,))
    if rows:
        known = json.loads(rows[0]["artists"] or "[]")
        when = _parse(rows[0]["resolved_at"])
        if known or (when and (_now() - when).days < RETRY_EMPTY_DAYS):
            return known
    if not resolve:
        return None
    found = _resolve_song_artists(vid, fallback_name)
    hist.execute("INSERT OR REPLACE INTO music_song_artists(video_id, artists, resolved_at) VALUES (?,?,?)",
                 (vid, json.dumps(found, ensure_ascii=False), _now().isoformat()))
    return found


def watchlist(hist=None, n: int | None = None, resolve_budget: int = 10, now: datetime | None = None,
              pause: bool = True) -> list[dict]:
    """Top artists by score. Songs whose artists are not cached yet are looked up (at most `resolve_budget` per call,
    with a short random pause between lookups); the rest wait for the next call."""
    from backend.core.music_history import get_music_history
    hist = hist or get_music_history()
    n = n or cfg()["max_artists"]
    now = now or _now()
    muted = {r["artist_id"] for r in hist.query("SELECT artist_id FROM music_artists WHERE muted=1")}
    board: dict[str, dict] = {}
    budget = resolve_budget
    for vid, s in counted_songs(hist, now).items():
        artists = song_artists(hist, vid, s["artist"], resolve=False)
        if artists is None and budget > 0:
            budget -= 1
            if pause:
                time.sleep(random.uniform(0.3, 1.0))
            artists = song_artists(hist, vid, s["artist"], resolve=True)
        if not artists:
            continue
        points = (FAV_WEIGHT if s["fav"] else 0.0) + s["weight"] * (REPEAT_BONUS if s["plays"] >= 3 else 1.0)
        points *= 1.0 - min(0.5, _early_skip_rate(hist, vid))
        for i, a in enumerate(artists):
            share = 1.0 if i == 0 else CO_CREDIT       # the lead artist earns the song; co-credits (feat., lyricist) half
            e = board.setdefault(a["id"], {"artist_id": a["id"], "name": a["name"], "score": 0.0, "plays": 0,
                                           "favs": 0, "songs": []})
            e["score"] += points * share
            e["plays"] += s["plays"]
            e["favs"] += int(s["fav"])
            e["songs"].append(s["title"] or vid)
    out = [dict(e, score=round(e["score"], 3)) for e in board.values()
           if e["score"] >= MIN_SCORE and e["artist_id"] not in muted]
    out.sort(key=lambda e: e["score"], reverse=True)
    return out[:n]


def why(entry: dict) -> str:
    """One honest sentence for a suggestion about this artist."""
    bits = []
    if entry.get("favs"):
        bits.append(f"{entry['favs']} favourite song{'s' if entry['favs'] != 1 else ''}")
    if entry.get("plays"):
        bits.append(f"{entry['plays']} plays")
    songs = ", ".join(f"\"{t}\"" for t in entry.get("songs", [])[:2])
    return f"You keep coming back to {entry['name']} ({' and '.join(bits) or 'your songs'}; e.g. {songs})."
