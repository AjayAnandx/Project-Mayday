"""A1 context ingestion: what kind of page is open, and what kind of thing was copied. Pure rules, no model.

    classify_page(url, title)  -> {"domain", "kind", "topic", "entities", "compartment"}    (None for a blocked/odd URL)
    classify_clip(text)        -> {"kind", "keep"}  or None when the text must be dropped (a password, a code, a card)
    remember_page/clip(...)    what is kept IN MEMORY only (pages 2 h, clipboard 30 min); nothing here is persisted
    recent_pages() / recent_clips()

Privacy rules, in one place:
  * the full URL and the title only ever live in the in-memory store below; the saved signal has the domain, the
    kind and (for non-private kinds) a short topic;
  * health and finance pages keep no topic and no entities at all;
  * anything that looks like a secret is dropped before it is classified (never kept, never sent on).
This module imports nothing from the rest of Mayday except the sensitivity words, so the desktop sensor agent
(which runs in your session) can import it for the clipboard check.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from urllib.parse import parse_qs, urlparse

PAGE_TTL_S = 2 * 3600
CLIP_TTL_S = 30 * 60

# (kind, host fragments, title/URL patterns). First match wins, so the most specific kinds come first.
_RULES: list[tuple[str, tuple[str, ...], re.Pattern]] = [
    ("health", ("practo", "1mg.", "apollo247", "webmd", "mayoclinic", "healthline", "netmeds", "pharmeasy", "lalpath", "thyrocare"),
     re.compile(r"\b(symptom|diagnos|prescription|lab report|blood test|medical record|doctor appointment)\b", re.I)),
    ("finance", ("paypal", "zerodha", "groww", "hdfcbank", "icicibank", "sbi.co.in", "axisbank", "kotak", "paytm", "razorpay", "wise.com",
                 "coinbase", "binance", "upstox", "cred.club"),
     re.compile(r"\b(net ?banking|credit card|loan|statement|portfolio|mutual fund|tax return|\bupi\b|bank account)\b", re.I)),
    ("receipt", (), re.compile(r"\b(order (confirmation|confirmed|placed)|receipt|invoice|payment (successful|received)|thank you for your order)\b", re.I)),
    ("travel_booking", ("booking.com", "makemytrip", "goibibo", "cleartrip", "airbnb", "expedia", "skyscanner", "kayak", "agoda", "irctc",
                        "redbus", "ixigo", "tripadvisor", "trivago", "hotels.com", "vrbo", "yatra", "easemytrip"),
     re.compile(r"\b(flights?|hotels?|boarding pass|itinerary|train tickets?|bus tickets?|book (a )?(stay|trip))\b", re.I)),
    ("restaurant", ("zomato", "swiggy", "opentable", "dineout", "eazydiner", "tripadvisor.com/restaurant", "yelp"),
     re.compile(r"\b(restaurants?|menu|table reservation|reserve a table|cafes?|dine[- ]in)\b", re.I)),
    ("code_review", ("github.com", "gitlab.com", "bitbucket.org"), re.compile(r"/(pull|pulls|merge_requests|compare)/?", re.I)),
    ("shopping", ("amazon.", "flipkart", "myntra", "ebay.", "aliexpress", "meesho", "ajio", "nykaa", "bestbuy", "walmart", "etsy", "snapdeal"),
     re.compile(r"(/dp/|/product|/p/|/itm/|add to cart|buy now)", re.I)),
    ("video", ("youtube.", "youtu.be", "vimeo", "netflix", "primevideo", "hotstar", "twitch"), re.compile(r"$^")),
    ("docs", ("docs.", "readthedocs", "developer.mozilla", "stackoverflow", "notion.so", "docs.google", "learn.microsoft", "devdocs",
              "wikipedia"), re.compile(r"\b(documentation|api reference|tutorial|how to)\b", re.I)),
    ("news", ("news", "bbc.", "cnn.", "nytimes", "reuters", "thehindu", "hindustantimes", "ndtv", "theguardian", "techcrunch", "theverge"),
     re.compile(r"$^")),
]
PRIVATE_KINDS = {"health", "finance"}            # no topic, no entities, never into prompts or the cloud
_QUERY_KEYS = ("q", "query", "k", "search", "search_query", "keyword", "destination", "text", "ss", "term", "searchtext",
               "_nkw", "field-keywords", "find_desc", "city", "dest")
_MONEY = re.compile(r"(?:Rs\.?|INR|₹|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?", re.I)
_ORDER = re.compile(r"\border\s*(?:no\.?|id|number|#)\s*(?:[:#]\s*)?([A-Z0-9-]{6,24})", re.I)
_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2}|\d{1,2}\s(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(?:\s\d{4})?)\b", re.I)


def _host(url: str) -> str:
    h = (urlparse(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _blocked(url: str, blocklist: list[str] | None) -> bool:
    low = url.lower()
    return any(b.strip().lower() in low for b in (blocklist or []) if b.strip())


def _topic(url: str, title: str) -> str:
    """A short phrase for what the user is looking at: the search words in the URL, else the page title."""
    qs = parse_qs(urlparse(url).query)
    for k in _QUERY_KEYS:
        if qs.get(k) and qs[k][0].strip():
            return " ".join(qs[k][0].split())[:60]
    t = re.split(r"\s[|\-–—·:]\s", (title or "").strip())[0]
    return " ".join(t.split())[:60]


def classify_page(url: str, title: str = "", blocklist: list[str] | None = None) -> dict | None:
    """The kind of page, or None for anything that is not a normal web page or is on the blocklist."""
    u = urlparse(url or "")
    if u.scheme not in ("http", "https") or not u.hostname or _blocked(url, blocklist):
        return None
    host = _host(url)
    if host in ("localhost", "127.0.0.1") or host.endswith(".local"):
        return {"domain": host, "kind": "other", "topic": "", "entities": {}, "compartment": None}
    hay = f"{u.path} {title}"
    kind = "other"
    for k, hosts, pat in _RULES:
        if any(h in host for h in hosts) or pat.search(hay):
            kind = k
            break
    if kind in PRIVATE_KINDS:
        return {"domain": host, "kind": kind, "topic": "", "entities": {}, "compartment": kind}
    ent: dict = {}
    if kind == "receipt":
        m = _MONEY.search(title or "")
        if m:
            ent["amount"] = " ".join(m.group(0).split())
        o = _ORDER.search(title or "")
        if o:
            ent["order_id"] = o.group(1)
    d = _DATE.search(title or "")
    if d and kind in ("travel_booking", "restaurant", "receipt"):
        ent["date"] = d.group(1)
    return {"domain": host, "kind": kind, "topic": _topic(url, title) if kind != "other" else "", "entities": ent, "compartment": None}


# ── clipboard ────────────────────────────────────────────────────────────────
_PREFIXES = ("sk-", "ghp_", "gho_", "xox", "akia", "-----begin", "eyj", "ya29.", "aiza", "glpat-")


def _luhn(digits: str) -> bool:
    s, alt = 0, False
    for ch in reversed(digits):
        n = int(ch)
        if alt:
            n = n * 2 - 9 if n * 2 > 9 else n * 2
        s, alt = s + n, not alt
    return s % 10 == 0


def looks_secret(text: str) -> bool:
    """Passwords, one-time codes, API keys, card numbers, private keys: dropped before anything else happens."""
    t = (text or "").strip()
    if not t:
        return False
    low = t.lower()
    if low.startswith(_PREFIXES) or "password" in low[:40] or "passcode" in low[:40]:
        return True
    if re.fullmatch(r"\d{4,8}", t):                                   # an OTP / PIN
        return True
    digits = re.sub(r"[\s-]", "", t)
    if re.fullmatch(r"\d{13,19}", digits) and _luhn(digits):          # a card number
        return True
    if " " not in t and "\n" not in t and 8 <= len(t) <= 64 and not t.lower().startswith(("http://", "https://")):
        classes = sum(bool(re.search(p, t)) for p in (r"[a-z]", r"[A-Z]", r"\d", r"[^\w]"))
        if classes >= 3:                                              # one token that mixes cases, digits, symbols
            return True
    return False


_CLIP: list[tuple[str, re.Pattern]] = [
    ("tracking_number", re.compile(r"^(1Z[0-9A-Z]{16}|[A-Z]{2}\d{9}[A-Z]{2}|\d{12,22})$")),
    ("error_trace", re.compile(r"(Traceback \(most recent call last\)|^\s*at [^\n(]+\([^\n()]+:\d+(:\d+)?\)|\b\w*(Error|Exception):\s)", re.M)),
    ("url", re.compile(r"^https?://\S+$")),
    ("email", re.compile(r"^[\w.+-]+@[\w-]+\.[\w.-]+$")),
    ("phone", re.compile(r"^\+?[\d][\d\s().-]{8,16}\d$")),
    ("amount", re.compile(r"^(?:Rs\.?|INR|₹|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?$", re.I)),
    ("date_time", re.compile(r"^(\d{4}-\d{2}-\d{2}([ T]\d{1,2}:\d{2})?|\d{1,2}\s(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*(\s\d{4})?(,?\s\d{1,2}(:\d{2})?\s?(am|pm)?)?)$", re.I)),
    ("code", re.compile(r"(\bdef \w+\(|\bfunction\b|=>|\bclass \w+|\bimport \w+|#include|\bconst \w+ =|\bSELECT\b.+\bFROM\b)", re.S)),
]
# Kinds whose first line may be kept in memory (30 min). Phone, e-mail and plain text keep nothing but their kind.
_KEEP_VALUE = {"tracking_number", "error_trace", "url", "amount", "date_time", "code"}


def classify_clip(text: str) -> dict | None:
    """{"kind", "keep"} for something copied, or None when it must be dropped (secret) or is empty / huge."""
    t = (text or "").strip()
    if not t or len(t) > 20000 or looks_secret(t):
        return None
    kind = next((k for k, pat in _CLIP if pat.search(t)), "text")
    keep = ""
    if kind in _KEEP_VALUE:
        keep = t.splitlines()[0][:120] if kind != "url" else (_host(t) or "")[:80]
    return {"kind": kind, "keep": keep, "length": len(t)}


# ── in-memory only ───────────────────────────────────────────────────────────
_LOCK = threading.Lock()
_PAGES: deque = deque(maxlen=200)
_CLIPS: deque = deque(maxlen=50)


def remember_page(url: str, title: str, info: dict, now: float | None = None) -> None:
    with _LOCK:
        _PAGES.append({"t": now or time.time(), "url": url[:400], "title": (title or "")[:160], **info})


def remember_clip(info: dict, now: float | None = None) -> None:
    with _LOCK:
        _CLIPS.append({"t": now or time.time(), **info})


def recent_pages(now: float | None = None) -> list[dict]:
    cutoff = (now or time.time()) - PAGE_TTL_S
    with _LOCK:
        return [p for p in _PAGES if p["t"] >= cutoff]


def recent_clips(now: float | None = None) -> list[dict]:
    cutoff = (now or time.time()) - CLIP_TTL_S
    with _LOCK:
        return [c for c in _CLIPS if c["t"] >= cutoff]
