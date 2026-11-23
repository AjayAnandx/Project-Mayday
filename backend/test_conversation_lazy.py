"""Conversations are created by the first message, not by connecting or pressing 'New chat'."""
from backend.assistant.memory.conversation_manager import ConversationManager
from backend.core.data_store import get_store


def test_no_conversation_until_first_message():
    before = len(get_store().list_conversations())
    conv = ConversationManager()
    conv.reset()                                   # 'New chat' pressed, nothing typed
    assert conv.current_id is None and len(get_store().list_conversations()) == before
    cid = conv.ensure()                            # first message
    assert cid and conv.ensure() == cid            # idempotent within the conversation
    conv.add_message("user", "hello")
    assert len(get_store().list_conversations()) == before + 1
    conv.reset()
    assert conv.ensure() != cid                    # next message after 'New chat' -> new conversation
