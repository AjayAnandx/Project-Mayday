"""Shared provider primitives: spec, errors, body/header builders."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


def _tool_call_id(tc: dict, fallback_index: int) -> str:
    tid = tc.get("id")
    if not tid:
        tid = f"call_{fallback_index}"
        tc["id"] = tid
    return tid


def sanitize_messages(messages: list[dict]) -> list[dict]:
    """Return a provider-safe copy of an OpenAI-style message list.

    OpenAI-compatible APIs reject the whole request (HTTP 400, e.g.
    "messages with role 'tool' must be a response to a preceding message with
    'tool_calls'") when tool protocol invariants break. A rolling context
    window, a crashed turn, or legacy data on disk can all break them:

      * ``role: tool`` with no preceding assistant ``tool_calls`` (window
        truncation cut the parent turn off);
      * an assistant ``tool_calls`` id that never received a ``tool`` reply
        (turn aborted mid-loop), or a block interrupted by another role;
      * duplicate / missing ``tool_call_id`` values;
      * ``function.arguments`` stored as an object instead of a JSON string.

    These are repaired here rather than raising, because one malformed
    history entry otherwise kills every later turn in the conversation.
    """
    out: list[dict] = []
    pending: list[str] = []          # ids declared by the current tool block
    answered: set[str] = set()
    block_at: int | None = None      # index in ``out`` of the declaring assistant msg

    def close_block() -> None:
        nonlocal pending, answered, block_at
        if block_at is not None:
            msg = out[block_at]
            tcs = msg.get("tool_calls") or []
            kept = [tc for tc in tcs if tc.get("id") in answered]
            dropped = len(tcs) - len(kept)
            if kept:
                msg["tool_calls"] = kept
                if dropped:
                    logger.debug("sanitize: dropped %d unanswered tool_call id(s)", dropped)
            else:
                msg.pop("tool_calls", None)
                logger.debug("sanitize: removed tool_calls with no tool replies")
                if msg.get("content") is None:
                    msg["content"] = ""
        pending, answered, block_at = [], set(), None

    for raw in messages:
        if not isinstance(raw, dict):
            continue
        msg = dict(raw)
        role = msg.get("role")

        if role == "tool":
            tid = msg.get("tool_call_id")
            if not tid and len(pending) == 1:
                tid = pending[0]
                msg["tool_call_id"] = tid
            if not tid or tid not in pending or tid in answered:
                continue  # orphan / duplicate reply — unanswerable, drop
            answered.add(tid)
            if msg.get("content") is None:
                msg["content"] = ""
            out.append(msg)
            continue

        # Any non-tool message ends the current tool block.
        close_block()

        if role == "assistant" and msg.get("tool_calls"):
            tcs = []
            for i, tc in enumerate(msg["tool_calls"]):
                if not isinstance(tc, dict):
                    continue
                tc = dict(tc)
                tc.setdefault("type", "function")
                fn = tc.get("function")
                if isinstance(fn, dict):
                    fn = dict(fn)
                    args = fn.get("arguments")
                    if isinstance(args, (dict, list)):
                        fn["arguments"] = json.dumps(args, ensure_ascii=False)
                    elif args is None:
                        fn["arguments"] = "{}"
                    tc["function"] = fn
                tcs.append(tc)
            if not tcs:
                msg.pop("tool_calls", None)
                out.append(msg)
                continue
            msg["tool_calls"] = tcs
            pending = [_tool_call_id(tc, i) for i, tc in enumerate(tcs)]
            answered = set()
            if msg.get("content") is None:
                # Native tool-call turns keep null content where a provider
                # supports it; some Ollama models require null, not "".
                msg["content"] = None
            block_at = len(out)
            out.append(msg)
            continue

        if msg.get("content") is None:
            msg["content"] = ""
        if role == "assistant":
            msg.pop("tool_calls", None)
        out.append(msg)

    close_block()
    return out


class ProviderError(Exception):
    """Raised when a provider request fails in a classifiable way."""

    def __init__(self, provider: str, message: str, status_code: int | None = None,
                 error_type: str = "provider_error"):
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.error_type = error_type

    @property
    def failover(self) -> bool:
        """True when the router should try the next provider in the chain."""
        if self.status_code in (401, 402, 429, 502, 503, 504):
            return True
        if self.error_type in ("timeout", "connect", "mid_stream"):
            return True
        return False

    @property
    def retryable(self) -> bool:
        """True when a single immediate retry on the SAME provider is worth it."""
        if self.status_code in (429, 502, 503, 504):
            return True
        return self.error_type in ("timeout", "mid_stream")


@dataclass
class ProviderSpec:
    """Everything needed to send one OpenAI-compatible chat request."""

    name: str
    endpoint: str
    model: str
    api_key: str = ""
    # Ollama-local only: pin model in VRAM. Never sent to cloud providers.
    keep_alive: int | None = None
    supports_tool_choice: bool = True
    supports_keep_alive: bool = False
    requires_api_key: bool = False
    omit_empty_tools: bool = False
    # OpenRouter attribution headers (optional, rankings only).
    referer: str = ""
    title: str = ""
    # OpenRouter provider routing object, e.g. {"require_parameters": True}.
    provider_routing: dict = field(default_factory=dict)
    read_timeout: float = 600.0

    def build_headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.name == "openrouter":
            if self.referer:
                headers["HTTP-Referer"] = self.referer
            if self.title:
                headers["X-OpenRouter-Title"] = self.title
        return headers

    def build_body(self, messages: list[dict], tools: list[dict] | None,
                   tool_choice: str | None = None,
                   max_tokens: int | None = None,
                   temperature: float | None = None,
                   stream: bool = False) -> dict:
        body: dict = {
            "model": self.model,
            "messages": sanitize_messages(messages),
            "stream": stream,
        }
        # Parity wire format (legacy client): the tools key is ALWAYS sent,
        # tool_choice passed through when truthy — on every provider.
        body["tools"] = tools if tools is not None else []
        if tool_choice and self.supports_tool_choice:
            body["tool_choice"] = tool_choice
        elif tool_choice and not self.supports_tool_choice:
            logger.debug("%s does not support tool_choice — omitting", self.name)
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        if temperature is not None:
            body["temperature"] = temperature
        if self.supports_keep_alive and self.keep_alive is not None:
            body["keep_alive"] = self.keep_alive
        if self.name == "openrouter" and self.provider_routing:
            body["provider"] = dict(self.provider_routing)
        return body

    def check_ready(self) -> None:
        """Raise ProviderError when a required credential is missing."""
        if self.requires_api_key and not self.api_key:
            key_names = {
                "openrouter": "OPENROUTER_API_KEY",
                "ollama_cloud": "OLLAMA_API_KEY",
                "openai": "OPENAI_API_KEY",
            }
            raise ProviderError(
                self.name,
                f"{self.name} needs an API key "
                f"({key_names.get(self.name, 'API_KEY')} "
                "env var or config block) — skipping to next provider",
                status_code=401,
                error_type="missing_key",
            )
