"""A1b: understand what reaches Mayday (mail first) and make one explicit decision per event.

    inbox.py            the event log (`watch_events`): what was seen, what was decided, and why
    email_understand.py rules that turn a Gmail message into a kind + entities (no model, no body stored)
    deciders.py         per kind: zero or more candidates for `proactive.submit`, incl. the Planner conflict check
    pipeline.py         glue: `on_email(account, message_id)` is what the Gmail poller calls
    notes.py            `note(...)`: log events other features already handled (Telegram, research, dev server,
                        commute, Planner alerts, the follow-up scan); never changes behaviour, never raises

Most decisions are "ignore", and they are logged too, so "what did Mayday do with that mail?" always has an answer.
"""
from backend.brain.watch.notes import note  # noqa: F401
from backend.brain.watch.pipeline import on_email, process_message  # noqa: F401
