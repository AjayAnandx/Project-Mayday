import json
import hashlib
import threading
import uuid
import logging
from pathlib import Path
from backend.core.safe_path import safe_join

from backend.core.config import load_config
from backend.core.search_index import NgramIndex
from backend.db.kv import kv_doc

logger = logging.getLogger(__name__)


class PDFStore:
    def __init__(self):
        cfg = load_config()
        base = Path(cfg.get("data", {}).get("pdfs_dir", "pdfs"))
        if not base.is_absolute():
            base = Path(__file__).resolve().parent.parent.parent / base
        self._base = base
        self._base.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._idx: list[dict] = []
        self._ngram = NgramIndex(3)

        self._load_index()

    def _index_path(self) -> Path:
        return self._base / "index.json"

    def _load_index(self):
        self._kv = kv_doc(self._index_path())  # pdfs/index.db; old index.json imported once
        raw = self._kv.read([])
        self._idx = raw if isinstance(raw, list) else []

        self._ngram = NgramIndex(3)
        for entry in self._idx:
            meta = self.read_meta(entry["id"])
            if meta:
                self._ngram.add(entry["id"], " ".join(p["text"] for p in meta.get("pages", [])))

    def _save_index(self):
        self._kv.write(self._idx)

    def read_meta(self, doc_id: str) -> dict | None:
        """Page text + PDF metadata, from SQLite; an old <id>_meta.json is imported on first read."""
        meta = self._kv.get(f"meta:{doc_id}")
        if meta is None and self._meta_path(doc_id).exists():
            try:
                meta = json.loads(self._meta_path(doc_id).read_text(encoding="utf-8"))
                self._kv.put(f"meta:{doc_id}", meta)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning("Failed to load meta for %s: %s", doc_id, e)
        return meta

    def _meta_path(self, doc_id: str) -> Path:
        return safe_join(self._base, f"{doc_id}_meta.json")

    def _pdf_path(self, doc_id: str) -> Path:
        return safe_join(self._base, f"{doc_id}.pdf")

    def upload(self, file_bytes: bytes, filename: str) -> dict:
        sha256 = hashlib.sha256(file_bytes).hexdigest()

        with self._lock:
            for existing in self._idx:
                if existing.get("sha256") == sha256:
                    return {"status": "duplicate", **existing}

            import fitz
            if not file_bytes.lstrip(b"\xef\xbb\xbf\x00\xff").startswith(b"%PDF"):
                raise ValueError(
                    "Not a valid PDF (missing %PDF header). If you have markdown, "
                    "convert it with convert_md_to_pdf first, then upload the result."
                )
            doc_id = uuid.uuid4().hex[:12]
            pdf_path = self._pdf_path(doc_id)
            with open(pdf_path, "wb") as f:
                f.write(file_bytes)

            try:
                fitz_doc = fitz.open(stream=file_bytes, filetype="pdf")
            except Exception as e:
                pdf_path.unlink(missing_ok=True)
                raise ValueError(f"Could not parse PDF: {e}")

            pages = []
            for i, page in enumerate(fitz_doc):
                text = page.get_text("text") or ""
                pages.append({"num": i + 1, "text": text})

            metadata = fitz_doc.metadata or {}
            fitz_doc.close()

            all_text = " ".join(p["text"] for p in pages)
            needs_ocr = sum(1 for p in pages if len(p["text"].strip()) < 50) == len(pages)

            preview = ""
            if pages:
                first_text = pages[0]["text"].strip()
                for para in first_text.split("\n\n"):
                    cleaned = para.strip()
                    if len(cleaned) > 60:
                        preview = cleaned[:500].rsplit(" ", 1)[0] if len(cleaned) > 500 else cleaned
                        break
                if not preview and first_text:
                    preview = first_text[:500].rsplit(" ", 1)[0] if len(first_text) > 500 else first_text

            meta = {
                "metadata": {
                    "title": metadata.get("title", ""),
                    "author": metadata.get("author", ""),
                    "subject": metadata.get("subject", ""),
                    "producer": metadata.get("producer", ""),
                    "creator": metadata.get("creator", ""),
                },
                "pages": pages,
                "needs_ocr": needs_ocr,
            }
            self._kv.put(f"meta:{doc_id}", meta)

            entry = {
                "id": doc_id,
                "filename": filename,
                "pages": len(pages),
                "title": metadata.get("title", "") or filename,
                "author": metadata.get("author", "") or "",
                "size": len(file_bytes),
                "sha256": sha256,
                "needs_ocr": needs_ocr,
                "uploaded_at": self._utcnow(),
                "summary": preview,
            }
            self._idx.append(entry)
            self._save_index()

            self._ngram.add(doc_id, all_text)

            return {"status": "created", **entry}

    def attach_transcription(self, doc_id: str, page_texts: list[str]) -> bool:
        """Give an image-only document (photos of paper) its text: ``page_texts[i]`` is page i+1.

        The text lives in the stored page data, not in the PDF, so any script (Tamil, Hindi...) works.
        Updates search and the summary; clears ``needs_ocr``."""
        with self._lock:
            entry = next((e for e in self._idx if e["id"] == doc_id), None)
            meta = self.read_meta(doc_id) if entry else None
            if meta is None:
                return False
            pages = meta.get("pages", [])
            for i, page in enumerate(pages):
                if i < len(page_texts):
                    page["text"] = page_texts[i] or ""
            has_text = any(len((p.get("text") or "").strip()) >= 50 for p in pages)
            meta["needs_ocr"] = not has_text
            self._kv.put(f"meta:{doc_id}", meta)
            entry["needs_ocr"] = meta["needs_ocr"]
            first = (pages[0].get("text") or "").strip() if pages else ""
            entry["summary"] = (first[:500].rsplit(" ", 1)[0] if len(first) > 500 else first)
            self._save_index()
            self._ngram.remove(doc_id)
            self._ngram.add(doc_id, " ".join(p.get("text", "") for p in pages))
            return True

    def rename(self, doc_id: str, new_filename: str) -> bool:
        with self._lock:
            for entry in self._idx:
                if entry["id"] == doc_id:
                    entry["filename"] = new_filename
                    self._save_index()
                    return True
            return False

    def _utcnow(self) -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()

    def get_meta(self, doc_id: str) -> dict | None:
        with self._lock:
            for entry in self._idx:
                if entry["id"] == doc_id:
                    return dict(entry)
            return None

    def get_text(self, doc_id: str, pages: list[int] | None = None) -> str | None:
        meta = self.read_meta(doc_id)
        if meta is None:
            return None
        page_list = meta.get("pages", [])
        if pages:
            page_set = set(pages)
            page_list = [p for p in page_list if p["num"] in page_set]
        if not page_list:
            return None
        parts = []
        for p in page_list:
            parts.append(f"-- Page {p['num']} --\n{p['text']}")
        return "\n\n".join(parts)

    def search(self, query: str, limit: int = 10) -> list[dict]:
        doc_ids = {doc_id for doc_id, _ in self._ngram.search(query, limit * 3)}
        results = []
        with self._lock:
            for entry in self._idx:
                if entry["id"] in doc_ids:
                    results.append(dict(entry))
                    if len(results) >= limit:
                        break
        return results

    def list_all(self) -> list[dict]:
        with self._lock:
            return [dict(entry) for entry in self._idx]

    def delete(self, doc_id: str) -> bool:
        with self._lock:
            before = len(self._idx)
            self._idx = [e for e in self._idx if e["id"] != doc_id]
            if len(self._idx) == before:
                return False
            self._ngram.remove(doc_id)
            self._save_index()
            self._pdf_path(doc_id).unlink(missing_ok=True)
            self._kv.delete(f"meta:{doc_id}")
            self._meta_path(doc_id).unlink(missing_ok=True)
            return True


_store: PDFStore | None = None


def get_pdf_store() -> PDFStore:
    global _store
    if _store is None:
        _store = PDFStore()
    return _store
