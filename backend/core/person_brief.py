from backend.core.user_awareness import get_awareness_store


def get_person_brief(name: str, max_chars: int = 400) -> str:
    """Return Mayday's aggregated, free-form brief about a named person.

    Assembles the relationship type, first/last mentioned dates, source chats,
    any linked situational notes, and personal notes that reference them.
    Sourced from the shared knowledge graph (single source of truth).
    """
    text = get_awareness_store().person_brief(name, max_chars=max_chars)
    try:  # linked mail contacts add their 3-line client brief (local tables only)
        from backend.brain.watch import contacts
        mail = [ln for c in contacts.for_person(name)[:2] for ln in (contacts.brief(h=c["hash"]) or {}).get("lines", [])]
        if mail:
            text = (text + "\nMail: " + " ".join(mail)).strip()[:max_chars + 300]
    except Exception:
        pass
    return text


def list_people() -> list[dict]:
    """Return every person Mayday has learned about, with their brief."""
    return get_awareness_store().list_people()
