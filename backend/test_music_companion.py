"""Music companion: artist taste learned from songs, skip/finish events, new-release watcher and its card."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from backend.core import music_releases as mr, music_taste as taste
from backend.core.music_history import MusicHistory

YEAR = str(datetime.now(timezone.utc).year)


class FakeYTM:
    """The few ytmusicapi calls the companion makes."""

    def __init__(self):
        self.song_artists = {}      # video_id -> [(artist_id, name)]
        self.releases = {}          # artist_id -> [(title, kind, year, browse_id)]
        self.calls = []

    def get_watch_playlist(self, videoId=None, limit=1, **kw):
        self.calls.append(("watch", videoId))
        return {"tracks": [{"artists": [{"id": i, "name": n} for i, n in self.song_artists.get(videoId, [])]}]}

    def search(self, q, filter=None, limit=1):
        return []

    def get_artist(self, aid):
        self.calls.append(("artist", aid))
        out = {}
        for sec, kind in (("singles", "Single"), ("albums", "Album")):
            out[sec] = {"browseId": f"{aid}-{sec}", "params": "p", "results": []}
        return out

    def get_artist_albums(self, browse_id, params, limit=100, order=None):
        aid, sec = browse_id.rsplit("-", 1)
        kind = "Single" if sec == "singles" else "Album"
        return [{"title": t, "year": y, "browseId": b, "type": k} for t, k, y, b in self.releases.get(aid, []) if k == kind]

    def get_album(self, browse_id):
        return {"thumbnails": [{"url": "http://x/t.jpg"}],
                "tracks": [{"videoId": "v-new-1", "title": "First", "artists": [{"name": "Priya"}], "duration": "3:10"},
                           {"videoId": "v-new-2", "title": "Second", "artists": [{"name": "Priya"}], "duration": "3:20"}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    hist = MusicHistory(path=tmp_path / "h.json")
    import backend.core.music_history as mh
    monkeypatch.setattr(mh, "_instance", hist)
    ytm = FakeYTM()
    monkeypatch.setattr("backend.core.youtube_client._get_ytm", lambda: ytm)
    monkeypatch.setattr(taste, "cfg", lambda: {"enabled": True, "max_artists": 20, "scan_hours": 12,
                                               "max_cards_per_day": 1, "skip_words": []})
    return hist, ytm


def _play(hist, vid, title, artist="X", times=1):
    for _ in range(times):
        hist.record_play({"video_id": vid, "title": title, "artist": artist, "language": "ta"})


def _favourite(vid, title, artist):
    from backend.memory.knowledge_graph import get_graph
    get_graph().add_node(type="favorite_song", label=f"{title} - {artist}",
                         properties={"video_id": vid, "title": title, "artist": artist})


def test_artists_come_from_repeated_and_favourite_songs_not_one_off_plays(env):
    hist, ytm = env
    ytm.song_artists = {"a": [("A1", "Anirudh")], "b": [("B1", "Once")], "c": [("C1", "Tyler, The Creator")],
                        "d": [("D1", "Duo One"), ("D2", "Duo Two")]}
    _play(hist, "a", "Repeated", times=3)
    _play(hist, "b", "One-off", times=1)               # played once, not a favourite: does not count
    _favourite("c", "Fav", "Tyler, The Creator")       # a favourite with no plays counts
    _play(hist, "d", "Twice", times=2)                 # two credited artists, both are earned
    board = taste.watchlist(hist, pause=False)
    ids = [e["artist_id"] for e in board]
    assert "B1" not in ids
    assert {"A1", "C1", "D1", "D2"} <= set(ids)
    assert next(e for e in board if e["artist_id"] == "C1")["name"] == "Tyler, The Creator"   # not split at the comma
    assert next(e for e in board if e["artist_id"] == "C1")["favs"] == 1
    assert ids[0] == "A1"                              # 3 plays x repeat bonus beats one favourite
    duo = {e["artist_id"]: e["score"] for e in board}
    assert duo["D2"] == pytest.approx(duo["D1"] / 2)   # the second credited artist earns half


def test_song_artists_are_cached_and_lookups_per_run_are_capped(env):
    hist, ytm = env
    for i in range(5):
        ytm.song_artists[f"s{i}"] = [(f"AR{i}", f"Artist {i}")]
        _play(hist, f"s{i}", f"Song {i}", times=2)
    assert len(taste.watchlist(hist, resolve_budget=2, pause=False)) == 2
    assert len([c for c in ytm.calls if c[0] == "watch"]) == 2
    taste.watchlist(hist, resolve_budget=10, pause=False)
    assert len([c for c in ytm.calls if c[0] == "watch"]) == 5      # the two known songs were not asked again


def test_early_skips_lower_a_score_and_muting_removes_the_artist(env):
    hist, ytm = env
    ytm.song_artists = {"a": [("A1", "Loved")], "b": [("B1", "Skipped")]}
    _play(hist, "a", "A", times=3)
    _play(hist, "b", "B", times=3)
    for _ in range(4):
        hist.record_event("b", "skipped", played_sec=5, duration_sec=200)
    board = {e["artist_id"]: e["score"] for e in taste.watchlist(hist, pause=False)}
    assert board["B1"] < board["A1"] * 0.6                              # at most half, here exactly half
    hist.execute("INSERT INTO music_artists(artist_id, name, muted) VALUES ('A1', 'Loved', 1)")
    assert "A1" not in [e["artist_id"] for e in taste.watchlist(hist, pause=False)]
    assert not hist.record_event("b", "exploded") and not hist.record_event("", "finished")


def _watch_one(env):
    hist, ytm = env
    ytm.song_artists = {"a": [("A1", "Priya")]}
    _play(hist, "a", "Old Hit", artist="Priya", times=3)
    ytm.releases["A1"] = [("Old Single", "Single", YEAR, "b-old")]
    return hist, ytm


def test_first_scan_only_seeds_then_a_new_release_makes_one_card(env):
    hist, ytm = _watch_one(env)
    res = mr.scan(hist, ytm, pause=lambda: None)
    assert res["seeded"] == 1 and res["new"] == 0
    assert mr.next_candidate(hist) is None                                  # nothing announced for what existed
    ytm.releases["A1"].insert(0, ("Fresh Single", "Single", YEAR, "b-fresh"))
    assert mr.scan(hist, ytm, pause=lambda: None)["new"] == 1
    c = mr.next_candidate(hist)
    assert c["type"] == "new_release" and c["surface"] == "chip" and c["mode"] == "nudge"
    assert c["text"] == 'New release: "Fresh Single" by Priya - shall I play it?'
    assert "Priya" in c["why"] and c["dedupe"] == "newrel:A1" and c["max_declines"] == 3
    assert c["action"]["kind"] == "music_play_release"
    assert mr.next_candidate(hist) is None                                  # announced once


def test_noise_old_years_and_duplicates_are_not_announced(env):
    hist, ytm = _watch_one(env)
    mr.scan(hist, ytm, pause=lambda: None)
    ytm.releases["A1"] += [("Fresh (Bass Boosted)", "Single", YEAR, "b1"), ("Fresh - Vocals Only", "Single", YEAR, "b2"),
                           ("Telugu Melody Hits", "Album", YEAR, "b3"), ("Jailer (Original Background Score)", "Album", YEAR, "b4"),
                           ("Ancient", "Single", "2019", "b5"), ("Real One", "Single", YEAR, "b6"),
                           ("Real One!", "Album", YEAR, "b7")]               # same song again (album copy)
    res = mr.scan(hist, ytm, pause=lambda: None)
    assert res["new"] == 1
    titles = [r["title"] for r in mr.pending(hist)]
    assert titles == ["Real One"]


def test_one_card_per_day_and_old_releases_expire(env):
    hist, ytm = _watch_one(env)
    mr.scan(hist, ytm, pause=lambda: None)
    ytm.releases["A1"] += [("Fresh One", "Single", YEAR, "b1"), ("Fresh Two", "Single", YEAR, "b2")]
    mr.scan(hist, ytm, pause=lambda: None)
    assert mr.next_candidate(hist) is not None
    assert mr.next_candidate(hist) is None                                  # cap: 1 per day
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1, hours=1)
    assert mr.next_candidate(hist, now=tomorrow) is not None                # the next one is offered the next day
    assert mr.pending(hist, now=datetime.now(timezone.utc) + timedelta(days=40)) == []   # nothing stale


def test_scan_is_throttled_and_stamped(env):
    hist, ytm = _watch_one(env)
    assert mr.scan_due(hist)
    mr.scan(hist, ytm, pause=lambda: None)
    assert not mr.scan_due(hist)
    assert mr.scan_due(hist, now=datetime.now(timezone.utc) + timedelta(hours=13))


def test_accepting_resolves_the_release_for_the_player_and_never_runs_alone(env, monkeypatch):
    from backend.brain import proactive
    hist, ytm = _watch_one(env)
    mr.scan(hist, ytm, pause=lambda: None)
    ytm.releases["A1"].insert(0, ("Fresh Single", "Single", YEAR, "b-fresh"))
    mr.scan(hist, ytm, pause=lambda: None)
    c = mr.next_candidate(hist)
    monkeypatch.setattr("backend.core.youtube_client.resolve_stream",
                        lambda vid: {"stream_url": f"http://s/{vid}", "is_audio_only": True})
    out = proactive.ACTIONS["music_play_release"]["exec"](c["action"]["payload"])
    m = out["music"]
    assert m["action"] == "play" and m["track"]["video_id"] == "v-new-1" and m["track"]["stream_url"] == "http://s/v-new-1"
    assert [t["video_id"] for t in m["queue"]] == ["v-new-2"] and m["track"]["thumb"] == "http://x/t.jpg"
    assert "music_play_release" in proactive.NEVER_AUTONOMOUS
    with pytest.raises(ValueError):
        mr.play_payload("A1", "missing", hist, ytm)
    monkeypatch.setattr("backend.core.youtube_client.resolve_stream", lambda vid: {"error": "blocked"})
    with pytest.raises(ValueError):
        mr.play_payload(c["action"]["payload"]["artist_id"], c["action"]["payload"]["rkey"], hist, ytm)


def test_generator_submits_the_card_and_accept_returns_music(env, monkeypatch):
    from backend.brain import generators
    hist, ytm = _watch_one(env)
    monkeypatch.setattr(mr, "maybe_scan_async", lambda *a, **k: False)
    mr.scan(hist, ytm, pause=lambda: None)
    ytm.releases["A1"].insert(0, ("Fresh Single", "Single", YEAR, "b-fresh"))
    mr.scan(hist, ytm, pause=lambda: None)
    got = generators.new_releases(datetime.now())
    assert len(got) == 1 and got[0]["type"] == "new_release"
    assert generators.new_releases(datetime.now()) == []
    assert generators.new_releases in generators.GENERATORS


def test_music_event_route_and_taste_route(env):
    from fastapi.testclient import TestClient
    from backend.api.music import router
    from fastapi import FastAPI
    hist, ytm = env
    app = FastAPI()
    app.include_router(router)
    c = TestClient(app)
    assert c.post("/api/music/events", json={"video_id": "a", "event": "skipped", "played_sec": 4, "duration_sec": 200}).status_code == 200
    assert c.post("/api/music/events", json={"video_id": "a", "event": "nope"}).status_code == 400
    assert hist.query("SELECT event, played_sec, source FROM music_events") == [
        {"event": "skipped", "played_sec": 4.0, "source": "user"}]
    ytm.song_artists = {"a": [("A1", "Priya")]}
    _play(hist, "a", "Old Hit", times=2)
    taste.watchlist(hist, pause=False)
    assert c.get("/api/music/taste").json()["artists"][0]["name"] == "Priya"
    assert c.post("/api/music/artists/A1/mute").json()["muted"] is True
    assert c.get("/api/music/taste").json()["artists"] == []


# ---- latency / queue fixes (Dec 14) ----
def test_queue_phrases_route_to_music():
    from backend.core.query_classifier import QueryClassifier
    c = QueryClassifier()
    for t in ("que the song vaathi coming", "add Believer next", "queue Believer"):
        assert c.classify(t).intent == "music", t


def test_queue_song_does_not_resolve(monkeypatch):
    from backend.functions import media_functions as m
    monkeypatch.setattr(m, "_search", lambda **k: {"tracks": [{"video_id": "v1", "title": "T", "artist": "A"}]})
    monkeypatch.setattr(m, "_resolve", lambda v: (_ for _ in ()).throw(AssertionError("resolve called")))
    out = m.queue_song(song="T")
    assert '"action": "queue"' in out and '"stream_url": ""' in out


def test_resolve_single_call_cached_no_retry_on_format(monkeypatch):
    import subprocess
    from types import SimpleNamespace as NS
    from backend.core import youtube_client as yc
    yc._RESOLVE_CACHE.clear()
    calls = []

    def fake(cmd, **k):
        calls.append(cmd)
        return NS(returncode=0, stdout="none\nhttps://x/a\n", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    r = yc.resolve_stream("vidA")
    assert r["stream_url"] == "https://x/a" and r["is_audio_only"] is True
    yc.resolve_stream("vidA")
    assert len(calls) == 1                       # second call served from cache

    def bad(cmd, **k):
        calls.append(cmd)
        return NS(returncode=1, stdout="", stderr="ERROR: [youtube] v: Requested format is not available.")
    monkeypatch.setattr(subprocess, "run", bad)
    n = len(calls)
    assert "error" in yc.resolve_stream("vidB")
    assert len(calls) - n == 2                   # one try per client, no futile retry


def test_bare_song_requests_and_queue_many(monkeypatch):
    from backend.core.query_classifier import QueryClassifier
    from backend.core.tool_router import ESSENTIAL_TOOL_NAMES
    from backend.functions import media_functions as m
    assert "music_play" in ESSENTIAL_TOOL_NAMES
    assert QueryClassifier().classify("siri xander songs").intent == "music"
    monkeypatch.setattr(m, "_search", lambda **k: {"tracks": [{"video_id": k["query"], "title": k["query"], "artist": "A"}]})
    monkeypatch.setattr(m, "_resolve", lambda v: (_ for _ in ()).throw(AssertionError("resolve called")))
    out = m.queue_song(songs=["one", "two", "three"])
    import json as _j
    p = _j.loads(out.split("\n", 1)[1])["music"]
    assert p["action"] == "queue" and p["track"]["title"] == "one" and len(p["queue"]) == 2
    assert m.queue_song().startswith("Which song") and m.play_song().startswith("Which song")


def test_queue_by_artist(monkeypatch):
    import json as _j
    from backend.functions import media_functions as m
    tr = [{"video_id": f"v{i}", "title": t, "artist": "Anirudh"} for i, t in enumerate(["A", "B", "a", "C"])]
    monkeypatch.setattr(m, "_search", lambda **k: {"tracks": tr})
    monkeypatch.setattr(m, "_resolve", lambda v: (_ for _ in ()).throw(AssertionError("resolve called")))
    out = m.queue_song(artist="Anirudh", count=3)
    p = _j.loads(out.split("\n", 1)[1])["music"]
    titles = [p["track"]["title"]] + [t["title"] for t in p["queue"]]
    assert p["action"] == "queue" and titles == ["A", "B", "C"]   # duplicate title "a" dropped
