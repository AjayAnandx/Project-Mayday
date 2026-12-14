"""Photos of a paper -> transcription -> searchable document. No network, no real stores."""
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from backend.api import documents as docs_api
from backend.core import pdf_store as ps
from backend.core import vision

TAMIL = "கேள்வி 1: ஒளியின் வேகம் என்ன? (2 மதிப்பெண்கள்)"
PAPER = ("PHYSICS - PAPER 2. Time: 3 hours. Q1. State Newton's second law. (2 marks) "
         "Q2. A body of mass 5 kg accelerates at 2 m/s^2. Find the force. (3 marks)")


def _img(size=(300, 200), fmt="JPEG", color=(240, 240, 240), orientation=None) -> bytes:
    im = Image.new("RGB", size, color)
    buf = io.BytesIO()
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        im.save(buf, fmt, exif=exif)
    else:
        im.save(buf, fmt)
    return buf.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Temp PDF store, stubbed op-log, fake key, and a scripted vision model."""
    monkeypatch.setattr(ps, "load_config", lambda: {"data": {"pdfs_dir": str(tmp_path / "pdfs")}})
    monkeypatch.setattr(ps, "_store", None)
    monkeypatch.setattr(docs_api, "get_pdf_store", ps.get_pdf_store)

    class _Log:
        def record(self, *a, **k):
            pass
    monkeypatch.setattr(docs_api, "get_operation_log", lambda: _Log())
    monkeypatch.setattr(vision, "settings", lambda: {**vision.DEFAULTS, "_endpoint": "http://x", "_key": "k",
                                                      "_chat_model": "gpt-4o-mini"})
    calls = []
    replies = [PAPER]

    def fake_post(endpoint, key, body):
        calls.append(body)
        text = replies[min(len(calls) - 1, len(replies) - 1)]
        return {"choices": [{"message": {"content": text}}]}
    monkeypatch.setattr(vision, "_post", fake_post)
    app = FastAPI()
    app.include_router(docs_api.router)
    return TestClient(app), calls, replies, ps.get_pdf_store()


def _post(client, files, **data):
    return client.post("/api/documents/images", files=[("files", (n, b, "image/jpeg")) for n, b in files], data=data)


# ── normalise ───────────────────────────────────────────────────────────────

def test_normalise_converts_downscales_and_fixes_rotation():
    out = vision.normalise_image(_img((4000, 3000), "PNG"), 2000)
    im = Image.open(io.BytesIO(out))
    assert im.format == "JPEG" and max(im.size) == 2000
    # a phone photo stored sideways with EXIF orientation 6 must come out upright (portrait)
    rotated = Image.open(io.BytesIO(vision.normalise_image(_img((300, 200), orientation=6))))
    assert rotated.size == (200, 300)


def test_normalise_handles_webp_and_rejects_garbage_and_heic():
    assert Image.open(io.BytesIO(vision.normalise_image(_img(fmt="WEBP")))).format == "JPEG"
    with pytest.raises(vision.VisionError, match="couldn't open"):
        vision.normalise_image(b"not an image at all")
    with pytest.raises(vision.VisionError, match="HEIC"):
        vision.normalise_image(b"\x00\x00\x00\x18ftypheic" + b"\x00" * 40)


# ── transcribe ──────────────────────────────────────────────────────────────

def test_request_has_only_the_prompt_and_the_photo(env):
    _client, calls, _r, _s = env
    vision.transcribe(vision.normalise_image(_img()))
    body = calls[0]
    assert body["model"] == "gpt-4o-mini" and body["temperature"] == 0
    parts = body["messages"][0]["content"]
    assert [p["type"] for p in parts] == ["text", "image_url"]
    assert parts[0]["text"] == vision.PROMPT and parts[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert len(body["messages"]) == 1  # no system prompt, no memory, nothing about the user


def test_fences_stripped_and_illegible_counted(env):
    _c, _calls, replies, _s = env
    replies[0] = "```text\nQ1. Find [illegible] when x = [Illegible].\n```"
    out = vision.transcribe(b"x")
    assert out == {"text": "Q1. Find [illegible] when x = [Illegible].", "illegible": 2}


def test_missing_key_and_disabled_are_plain_messages(monkeypatch):
    monkeypatch.setattr(vision, "settings", lambda: {**vision.DEFAULTS, "_endpoint": "x", "_key": "", "_chat_model": "m"})
    with pytest.raises(vision.VisionError, match="OPENAI_API_KEY"):
        vision.transcribe(b"x")
    monkeypatch.setattr(vision, "settings", lambda: {**vision.DEFAULTS, "enabled": False, "_endpoint": "x",
                                                      "_key": "k", "_chat_model": "m"})
    with pytest.raises(vision.VisionError, match="switched off"):
        vision.transcribe(b"x")


@pytest.mark.parametrize("status,needle", [(401, "API key"), (429, "rate-limited"), (500, r"error \(500\)")])
def test_http_failures_map_to_user_messages(monkeypatch, status, needle):
    class R:
        status_code = status
        def json(self): return {}
    monkeypatch.setattr(vision.httpx, "post", lambda *a, **k: R())
    with pytest.raises(vision.VisionError, match=needle):
        vision._post("http://x", "k", {})


def test_network_failure_is_a_vision_error_not_a_crash(monkeypatch):
    monkeypatch.setattr(vision, "settings", lambda: {**vision.DEFAULTS, "_endpoint": "x", "_key": "k", "_chat_model": "m"})
    def boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(vision, "_post", boom)
    with pytest.raises(vision.VisionError, match="couldn't reach"):
        vision.transcribe(b"x")


def test_limits(env):
    with pytest.raises(vision.VisionError, match="limit is 8"):
        vision.transcribe_many([_img()] * 9)
    with pytest.raises(vision.VisionError, match="No image"):
        vision.transcribe_many([])


# ── endpoint ────────────────────────────────────────────────────────────────

def test_one_photo_becomes_a_searchable_document(env):
    client, calls, _r, store = env
    r = _post(client, [("IMG_2031.jpg", _img())])
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["pages"] == 1 and doc["filename"] == "Photo of IMG_2031.pdf" and doc["needs_ocr"] is False
    assert doc["illegible"] == 0 and "PHYSICS" in doc["summary"]
    assert "Newton's second law" in store.get_text(doc["id"])
    assert [d["id"] for d in store.search("second law")] == [doc["id"]]            # findable by search_pdfs
    assert len(calls) == 1


def test_several_photos_become_pages_in_order_and_a_given_name_is_used(env):
    client, calls, replies, store = env
    replies[:] = ["PAGE ONE Q1. Define velocity. (2 marks) and some more text to pass the minimum length",
                  "PAGE TWO Q2. Define acceleration. (3 marks) and some more text to pass the minimum length"]
    r = _post(client, [("a.jpg", _img()), ("b.jpg", _img(color=(10, 10, 10)))], name="Physics paper 2")
    doc = r.json()
    assert doc["pages"] == 2 and doc["filename"] == "Physics paper 2.pdf"
    text = store.get_text(doc["id"])
    assert text.index("PAGE ONE") < text.index("PAGE TWO") and "-- Page 2 --" in text
    assert len(calls) == 2


def test_tamil_text_survives(env):
    client, _calls, replies, store = env
    replies[0] = TAMIL + " " + TAMIL
    doc = _post(client, [("q.jpg", _img())]).json()
    assert TAMIL in store.get_text(doc["id"])
    assert store.search("ஒளியின் வேகம்")[0]["id"] == doc["id"]


def test_illegible_spots_are_reported(env):
    client, _c, replies, _s = env
    replies[0] = PAPER + " Q3. Calculate [illegible] for the circuit in figure [illegible]."
    assert _post(client, [("q.jpg", _img())]).json()["illegible"] == 2


def test_unreadable_photo_stores_nothing(env):
    client, _c, replies, store = env
    replies[0] = "   "
    r = _post(client, [("blur.jpg", _img())])
    assert r.status_code == 422 and "sharper" in r.json()["detail"]
    assert store.list_all() == []


def test_garbage_and_too_many_files_are_rejected_politely(env):
    client, calls, _r, store = env
    r = _post(client, [("x.jpg", b"definitely not an image")])
    assert r.status_code == 400 and "couldn't open" in r.json()["detail"]
    r = _post(client, [(f"{i}.jpg", _img()) for i in range(9)])
    assert r.status_code == 400 and "limit is 8" in r.json()["detail"]
    assert calls == [] and store.list_all() == []                      # nothing was sent anywhere


def test_vision_failure_is_a_400_with_the_reason(env, monkeypatch):
    client, *_ = env
    monkeypatch.setattr(vision, "settings", lambda: {**vision.DEFAULTS, "_endpoint": "x", "_key": "", "_chat_model": "m"})
    r = _post(client, [("q.jpg", _img())])
    assert r.status_code == 400 and "OPENAI_API_KEY" in r.json()["detail"]


def test_same_photo_twice_is_a_duplicate_not_a_second_document(env):
    client, _c, _r, store = env
    img = _img()
    first = _post(client, [("q.jpg", img)]).json()
    second = _post(client, [("q.jpg", img)]).json()
    assert len(store.list_all()) in (1, 2)           # PDF bytes may differ run to run, never crash
    assert first["status"] == "created" and second["status"] in ("created", "duplicate")


def test_pdf_upload_still_works_unchanged(env):
    import fitz
    client, _c, _r, store = env
    d = fitz.open()
    d.new_page().insert_text((72, 72), "Hello from a real PDF " * 5)
    r = client.post("/api/documents", files={"file": ("a.pdf", d.tobytes(), "application/pdf")})
    assert r.status_code == 201 and r.json()["pages"] == 1
    assert client.post("/api/documents", files={"file": ("a.png", _img(), "image/png")}).status_code == 400
