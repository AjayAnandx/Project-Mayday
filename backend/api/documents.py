import asyncio
import os
import re

from fastapi import APIRouter, HTTPException, UploadFile, File, Form, Query

from backend.core.pdf_store import get_pdf_store
from backend.core.operation_log import get_operation_log
from backend.memory.knowledge_graph import get_graph

router = APIRouter(prefix="/api/documents", tags=["documents"])

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
MAX_IMAGES = 30


async def read_capped(file: UploadFile, limit: int = MAX_UPLOAD_BYTES) -> bytes:
    """Read an upload, refusing it with 413 once it passes `limit` (never loads more than limit+1)."""
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(status_code=413, detail=f"File too large (max {limit // (1024 * 1024)} MB)")
    return data


@router.post("", status_code=201)
async def upload_document(file: UploadFile = File(...)):
    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported")
    file_bytes = await read_capped(file)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Empty file")
    store = get_pdf_store()
    try:
        result = store.upload(file_bytes, file.filename)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    status = result.get("status", "created")
    get_operation_log().record(status, "document", result["id"], result["filename"],
                                details={"pages": result["pages"], "size": result["size"]})

    if status == "created":
        doc_text = store.get_text(result["id"])
        get_graph().sync_document(result, _text=doc_text)

    return result


@router.post("/images", status_code=201)
async def upload_images(files: list[UploadFile] = File(...), name: str = Form("")):
    """Photos of a paper (question paper, notes...) -> one searchable document, one page per photo.

    Each photo is transcribed by a vision model and the text is attached to a stored PDF, so the
    normal read_pdf / search_pdfs tools work on it. The response has the same shape as a PDF upload
    plus ``illegible`` (how many unreadable spots the model flagged)."""
    from backend.core import vision

    if len(files) > MAX_IMAGES:
        raise HTTPException(status_code=413, detail=f"Too many photos (max {MAX_IMAGES})")
    raws = [await read_capped(f, 20 * 1024 * 1024) for f in files]
    if not raws or not any(raws):
        raise HTTPException(status_code=400, detail="Empty file")
    loop = asyncio.get_running_loop()
    try:
        results = await loop.run_in_executor(None, vision.transcribe_many, raws)
    except vision.VisionError as e:
        raise HTTPException(status_code=400, detail=str(e))
    texts = [r["text"] for r in results]
    if not any(len(t.strip()) >= 20 for t in texts):
        raise HTTPException(status_code=422, detail="I couldn't read any text in that photo. Try a sharper, "
                                                    "well-lit photo of the whole page.")
    stem = os.path.splitext(os.path.basename(files[0].filename or ""))[0]
    title = re.sub(r"[^\w .,'()-]+", "_", (name or f"Photo of {stem}" if stem else name or "Photo of paper")).strip()[:80]
    pdf = await loop.run_in_executor(None, vision.images_to_pdf, [r["jpeg"] for r in results])
    store = get_pdf_store()
    try:
        result = store.upload(pdf, f"{title or 'Photo of paper'}.pdf")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    status = result.get("status", "created")
    if status == "created":
        store.attach_transcription(result["id"], texts)
        result = {"status": status, **(store.get_meta(result["id"]) or result)}
        get_operation_log().record(status, "document", result["id"], result["filename"],
                                   details={"pages": result["pages"], "size": result["size"], "source": "photo"})
        get_graph().sync_document(result, _text=store.get_text(result["id"]))
    result["illegible"] = sum(r["illegible"] for r in results)
    return result


@router.get("")
def list_documents():
    return get_pdf_store().list_all()


@router.get("/search")
def search_documents(q: str = Query("", min_length=1), limit: int = 10):
    return get_pdf_store().search(q, limit)


@router.get("/{doc_id}")
def get_document(doc_id: str):
    doc = get_pdf_store().get_meta(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    return doc


@router.get("/{doc_id}/text")
def get_document_text(doc_id: str, pages: str = Query("", description="Comma-separated page numbers")):
    page_list = None
    if pages:
        try:
            page_list = [int(p.strip()) for p in pages.split(",") if p.strip()]
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid page numbers, use comma-separated integers")
    text = get_pdf_store().get_text(doc_id, page_list)
    if text is None:
        raise HTTPException(status_code=404, detail="Document or page not found")
    return {"doc_id": doc_id, "text": text}


@router.delete("/{doc_id}")
def delete_document(doc_id: str):
    store = get_pdf_store()
    doc = store.get_meta(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    store.delete(doc_id)
    get_graph().delete_document_node(doc_id)
    get_operation_log().record("delete", "document", doc_id, doc.get("filename", doc_id))
    return {"deleted": True}
