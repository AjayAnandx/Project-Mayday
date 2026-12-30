"""Photos of paper -> text.

A phone photo of a question paper is normalised (rotation fixed, downscaled, JPEG) and sent ONCE to a
vision-capable chat model (default: the configured OpenAI model, gpt-4o-mini) which transcribes it.
The transcription is attached to a stored document, so everything downstream (read_pdf, search_pdfs,
the cross-check) works exactly as for a PDF and no chat model ever has to accept an image.

Only photos the user explicitly uploads are sent, with a generic transcription prompt and nothing else.
Config (config.yaml ``vision``): enabled, model, max_images, max_mb, max_side.
"""
from __future__ import annotations

import base64
import io
import logging
import re

import httpx

logger = logging.getLogger(__name__)

DEFAULTS = {"enabled": True, "model": "", "max_images": 8, "max_mb": 10, "max_side": 2000}

PROMPT = (
    "Transcribe ALL the text in this photo of a document (for example an exam question paper) exactly as "
    "written. Keep question numbers, sub-parts, marks, headings, tables and the order of the page. Write "
    "maths and symbols in plain readable text (e.g. x^2, sqrt(x), 3/4). Keep the original language and "
    "script. If a word or number cannot be read, write [illegible] in its place: never guess. Do NOT "
    "solve, explain, summarise or add anything. Output only the transcription.")


class VisionError(Exception):
    """A problem the user can act on; the message is shown as is."""


def settings() -> dict:
    try:
        from backend.core.config import load_config
        cfg = load_config()
        out = dict(DEFAULTS)
        out.update({k: v for k, v in (cfg.get("vision") or {}).items() if k in DEFAULTS})
        out["_endpoint"] = (cfg.get("openai") or {}).get("endpoint") or "https://api.openai.com/v1/chat/completions"
        out["_key"] = (cfg.get("openai") or {}).get("api_key") or ""
        out["_chat_model"] = (cfg.get("openai") or {}).get("model") or "gpt-4o-mini"
        return out
    except Exception:
        return dict(DEFAULTS, _endpoint="https://api.openai.com/v1/chat/completions", _key="", _chat_model="gpt-4o-mini")


def normalise_image(data: bytes, max_side: int = 2000) -> bytes:
    """Any common photo -> upright, RGB, <= max_side px JPEG. Raises VisionError for unreadable files."""
    try:
        from PIL import Image, ImageOps, UnidentifiedImageError
    except ImportError as e:  # pragma: no cover - Pillow ships with the project requirements
        raise VisionError("Image support needs the Pillow package.") from e
    head = data[:16]
    if head[4:12] == b"ftypheic" or head[4:12] in (b"ftypheix", b"ftypmif1", b"ftypheis"):
        raise VisionError("HEIC photos aren't supported yet. Share it as JPEG or PNG (on iPhone: Settings > Camera "
                          "> Formats > Most Compatible).")
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)  # phones store the rotation in EXIF
        img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, ValueError) as e:
        raise VisionError("I couldn't open that image. Try a JPEG or PNG photo.") from e
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def _post(endpoint: str, key: str, body: dict) -> dict:
    """Single HTTP call (kept separate so tests replace it)."""
    r = httpx.post(endpoint, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=120)
    if r.status_code == 401:
        raise VisionError("The vision model rejected the API key (OPENAI_API_KEY).")
    if r.status_code == 429:
        raise VisionError("The vision model is rate-limited right now. Try again in a minute.")
    if r.status_code >= 400:
        raise VisionError(f"The vision model returned an error ({r.status_code}).")
    return r.json()


def transcribe(jpeg: bytes) -> dict:
    """One photo -> {"text", "illegible"}. Raises VisionError."""
    cfg = settings()
    if not cfg["enabled"]:
        raise VisionError("Reading photos is switched off (vision.enabled: false in config.yaml).")
    if not cfg["_key"]:
        raise VisionError("Reading photos needs OPENAI_API_KEY set in .env.")
    body = {
        "model": cfg["model"] or cfg["_chat_model"], "temperature": 0, "max_tokens": 3500,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": PROMPT},
            {"type": "image_url", "image_url": {
                "url": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode(), "detail": "high"}}]}],
    }
    try:
        data = _post(cfg["_endpoint"], cfg["_key"], body)
        text = (data["choices"][0]["message"]["content"] or "").strip()
    except VisionError:
        raise
    except Exception as e:
        logger.warning("vision transcription failed: %s", e)
        raise VisionError("I couldn't reach the vision model. Check your connection and try again.") from e
    text = re.sub(r"(?:^```[a-z]*\n)|(?:\n```$)", "", text).strip()  # models sometimes fence the answer
    return {"text": text, "illegible": len(re.findall(r"\[illegible\]", text, re.I))}


def transcribe_many(images: list[bytes]) -> list[dict]:
    """Normalise + transcribe each photo in order. Raises VisionError (message is user-facing)."""
    cfg = settings()
    if not images:
        raise VisionError("No image received.")
    if len(images) > int(cfg["max_images"]):
        raise VisionError(f"That's {len(images)} photos; the limit is {cfg['max_images']} at a time.")
    out = []
    for i, raw in enumerate(images, 1):
        if len(raw) > int(cfg["max_mb"]) * 1048576:
            raise VisionError(f"Photo {i} is over {cfg['max_mb']} MB. Send a smaller one.")
        jpeg = normalise_image(raw, int(cfg["max_side"]))
        res = transcribe(jpeg)
        res["jpeg"] = jpeg
        out.append(res)
    return out


def images_to_pdf(jpegs: list[bytes]) -> bytes:
    """One page per photo (page = the photo), so the document looks like what the user shared."""
    import fitz
    doc = fitz.open()
    for jpeg in jpegs:
        pm = fitz.Pixmap(jpeg)
        w, h = pm.width, pm.height
        scale = 595.0 / max(w, 1) if w >= h else 842.0 / max(h, 1)
        page = doc.new_page(width=max(w * scale, 50), height=max(h * scale, 50))
        page.insert_image(page.rect, stream=jpeg)
    pdf = doc.tobytes(deflate=True)
    doc.close()
    return pdf
