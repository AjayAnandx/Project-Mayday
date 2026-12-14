"""Mail cleaning before any model sees it (business-email FRD 13.4, NFR-P1). Works on the format=full message the
poller already fetched; nothing is stored.

    header_gate(headers) -> "ignore" | "fyi" | None    bulk / list / auto-generated mail, decided with no model
    body_text(msg)       -> newest message text: attachments skipped, quoted history, signatures, disclaimers and
                            hidden text removed, URLs replaced by [linkN]
    clean(msg, budget)   -> {"text", "links", "gate"}

shortcut: lxml + regexes instead of inscriptis / mail-parser-reply / quotequail (not installed). The quote markers are
community-observed and change; add a fixture to test_mail_clean.py whenever a real mail slips through.
"""
from __future__ import annotations

import base64
import re

from lxml import html as lxml_html

# quoted history and signatures, per client (FRD 13.4 step 3)
_QUOTE_XPATH = (
    "//div[contains(concat(' ', normalize-space(@class), ' '), ' gmail_quote ')]",    # Gmail
    "//div[contains(concat(' ', normalize-space(@class), ' '), ' gmail_signature ')]",
    "//*[@id='appendonsend']", "//*[@id='OLK_SRC_BODY_SECTION']", "//*[@id='Signature']",  # Outlook
    "//div[contains(concat(' ', normalize-space(@class), ' '), ' yahoo_quoted ')]",     # Yahoo
    "//blockquote[@type='cite']",                                                        # Apple Mail
)
_HIDDEN_STYLE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:px|pt|em)?\s*(?:;|$)|"
                           r"max-height\s*:\s*0|opacity\s*:\s*0(?:\.0+)?\s*(?:;|$)", re.I)
_COLOR = re.compile(r"(?<![-\w])color\s*:\s*([^;]+)", re.I)
_BG = re.compile(r"background(?:-color)?\s*:\s*([^;]+)", re.I)

# plain-text reply markers: everything from the first match on is quoted history
_REPLY_HEAD = re.compile(
    r"^\s*(?:On .{4,200}?wrote:\s*$|-{2,}\s*Original Message\s*-{2,}|_{10,}\s*$|"
    r"From:\s.+\n\s*(?:Sent|Date):\s.+|Le .{4,200}a écrit\s*:|Am .{4,200}schrieb .{1,80}:|El .{4,200}escribió:)",
    re.I | re.M)
_QUOTED_LINE = re.compile(r"^\s*>.*$", re.M)
_SIG = re.compile(r"^(?:--\s*$|Sent from my \w+|Get Outlook for \w+|Sent from (?:Mail|Yahoo Mail|Outlook)\b)", re.I | re.M)
_DISCLAIMER = re.compile(r"^\s*(?:CONFIDENTIALITY|DISCLAIMER|This (?:e-?mail|message)(?: and any attachments?)? "
                         r"(?:is|are|may (?:be|contain)) (?:confidential|intended))", re.I | re.M)
_FORWARD = re.compile(r"-+\s*Forwarded message\s*-+|Begin forwarded message:", re.I)
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _decode(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except Exception:
        return ""


def _headers(msg: dict) -> dict:
    return {h.get("name", "").lower(): h.get("value", "") for h in ((msg.get("payload") or {}).get("headers") or [])}


def header_gate(hdr: dict) -> str | None:
    """Mailing lists and robots are classed without a model (step 1). X-Auto-Response-Suppress is ignored on purpose:
    ordinary Outlook mail carries it too."""
    if "list-unsubscribe" in hdr or "list-id" in hdr or hdr.get("precedence", "").strip().lower() in ("bulk", "list", "junk"):
        return "ignore"
    auto = hdr.get("auto-submitted", "").strip().lower()
    if auto and auto != "no":
        return "fyi"
    return None


def _inline_parts(payload: dict) -> list[tuple[str, str]]:
    """(mime, text) of the inline text parts; any part with a filename or attachment disposition is skipped."""
    out: list[tuple[str, str]] = []

    def walk(p: dict) -> None:
        if not isinstance(p, dict):
            return
        disp = " ".join(h.get("value", "") for h in p.get("headers") or [] if h.get("name", "").lower() == "content-disposition")
        attached = bool(p.get("filename")) or disp.lower().startswith("attachment")
        mime = (p.get("mimeType") or "").lower()
        data = (p.get("body") or {}).get("data")
        if data and not attached and mime in ("text/plain", "text/html"):
            out.append((mime, _decode(data)))
        for q in p.get("parts") or []:
            walk(q)
    walk(payload or {})
    return out


def _hidden(el) -> bool:
    style = el.get("style") or ""
    if _HIDDEN_STYLE.search(style) or el.get("hidden") is not None or el.get("aria-hidden") == "true":
        return True
    c, b = _COLOR.search(style), _BG.search(style)
    return bool(c and b and c.group(1).strip().lower() == b.group(1).strip().lower())


def html_to_text(html: str) -> str:
    """Strip quoted history, signatures and hidden text (injection defence) at the HTML level, then flatten."""
    try:
        doc = lxml_html.fromstring(html)
    except Exception:
        return re.sub(r"<[^>]+>", " ", html or "")
    for bad in doc.xpath("//script|//style|//head|//title"):
        bad.drop_tree()
    for xp in _QUOTE_XPATH:
        for el in doc.xpath(xp):
            if el.getparent() is not None:
                el.drop_tree()
    rply = doc.xpath("//*[@id='divRplyFwdMsg']")                      # Outlook: it and everything after it
    if rply and rply[0].getparent() is not None:
        el = rply[0]
        for sib in list(el.itersiblings()):
            sib.drop_tree()
        parent = el.getparent()
        el.drop_tree()
        while parent is not None and parent.getparent() is not None:   # also what follows its ancestors
            for sib in list(parent.itersiblings()):
                sib.drop_tree()
            parent = parent.getparent()
    for el in list(doc.iter()):
        if isinstance(el.tag, str) and el.getparent() is not None and _hidden(el):
            el.drop_tree()
    for a in doc.xpath("//a[@href]"):                                   # keep the URL so it becomes a [linkN]
        href = a.get("href", "")
        if href.lower().startswith("http") and href not in (a.text_content() or ""):
            a.tail = f" {href}" + (a.tail or "")
    for br in doc.xpath("//br"):
        br.tail = "\n" + (br.tail or "")
    for blk in doc.xpath("//p|//div|//tr|//li|//h1|//h2|//h3|//h4|//table"):
        blk.tail = "\n" + (blk.tail or "")
    return doc.text_content()


def strip_plain(text: str) -> str:
    """Plain-text pass: cut at the first reply header, drop '>' lines, the signature and the disclaimer."""
    for pat in (_REPLY_HEAD, _SIG, _DISCLAIMER):
        m = pat.search(text)
        if m:
            text = text[:m.start()]
    text = _QUOTED_LINE.sub("", text)
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def body_text(msg: dict) -> str:
    parts = _inline_parts(msg.get("payload") or {})
    html = "\n".join(t for m, t in parts if m == "text/html")
    plain = "\n".join(t for m, t in parts if m == "text/plain")
    text = strip_plain(html_to_text(html)) if html else ""
    if len(text) < 20 and plain:          # very short after cleaning: try the plain part (forwards, odd HTML)
        alt = strip_plain(plain)
        text = alt if len(alt) > len(text) else text
    if plain and (not text or (len(text) < 20 and _FORWARD.search(plain))):   # a forward: its text IS the content
        text = " ".join(plain.split())
    return text


def placeholder_links(text: str) -> tuple[str, list[str]]:
    links: list[str] = []

    def sub(m: re.Match) -> str:
        url = m.group(0).rstrip(".,;:!?")
        if url not in links:
            links.append(url)
        return f"[link{links.index(url) + 1}]" + m.group(0)[len(url):]
    return _URL.sub(sub, text), links


def truncate(text: str, max_chars: int) -> str:
    """Keep the head at sentence boundaries plus the last sentence (it often holds the ask)."""
    if len(text) <= max_chars:
        return text
    sentences = re.split(r"(?<=[.!?])\s+", text)
    last = sentences[-1][:max_chars // 4]
    head, room = "", max_chars - len(last) - 5
    for s in sentences[:-1]:
        if len(head) + len(s) + 1 > room:
            break
        head += s + " "
    return (head.strip() or text[:room]) + " … " + last


def clean(msg: dict, max_chars: int = 6000) -> dict:
    """~1,500 tokens ≈ 6,000 chars for the newest message (FRD 13.4 step 7)."""
    gate = header_gate(_headers(msg))
    text, links = placeholder_links(body_text(msg))
    return {"text": truncate(text, max_chars), "links": links, "gate": gate}
