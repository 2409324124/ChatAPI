from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass
class PendingTurn:
    request_id: str
    conversation_id: str
    owner_id: str
    model: str
    input_text: str
    request_format: str = "responses"
    event: threading.Event = field(default_factory=threading.Event)
    stream_event: threading.Event = field(default_factory=threading.Event)
    assistant_text: str = ""
    response_id: str = ""
    draft_chunks: list[str] = field(default_factory=list)
    draft_text: str = ""
    aborted: bool = False
    abort_message: str = ""
    resolved: bool = False
    response_mode: str = "assistant_message"
    response_output_items: list[dict[str, Any]] = field(default_factory=list)
    response_output_text: str = ""
    available_tool_names: set[str] = field(default_factory=set)
    available_tool_schemas: dict[str, dict[str, Any]] = field(default_factory=dict)


class PendingTurnRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_request_id: dict[str, PendingTurn] = {}
        self._by_conversation_id: dict[str, list[str]] = {}

    def register(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        model: str,
        input_text: str,
        request_format: str = "responses",
        available_tool_names: set[str] | None = None,
        available_tool_schemas: dict[str, dict[str, Any]] | None = None,
    ) -> PendingTurn:
        with self._lock:
            pending = PendingTurn(
                request_id=f"resp_{uuid.uuid4().hex}",
                conversation_id=conversation_id,
                owner_id=owner_id,
                model=model,
                input_text=input_text,
                request_format=request_format,
                available_tool_names=available_tool_names or set(),
                available_tool_schemas=available_tool_schemas or {},
            )
            self._by_request_id[pending.request_id] = pending
            self._by_conversation_id.setdefault(conversation_id, []).append(pending.request_id)
            return pending

    def get_by_conversation(self, conversation_id: str) -> PendingTurn | None:
        with self._lock:
            return self._oldest_pending_locked(conversation_id)

    def get_by_request(self, request_id: str) -> PendingTurn | None:
        with self._lock:
            return self._by_request_id.get(request_id)

    def count_by_conversation(self, conversation_id: str, *, exclude_request_id: str | None = None) -> int:
        with self._lock:
            request_ids = self._by_conversation_id.get(conversation_id, [])
            return sum(
                1
                for request_id in request_ids
                if request_id != exclude_request_id and self._by_request_id.get(request_id) is not None
            )

    def resolve(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        assistant_text: str,
        response_id: str,
        response_mode: str = "assistant_message",
        response_output_items: list[dict[str, Any]] | None = None,
        response_output_text: str | None = None,
        request_id: str | None = None,
    ) -> PendingTurn:
        with self._lock:
            pending = self._by_request_id.get(request_id) if request_id else self._oldest_pending_locked(conversation_id)
            if pending is None or pending.owner_id != owner_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.conversation_id != conversation_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.resolved or pending.event.is_set():
                raise ValueError("conversation reply is already completed")
            pending.assistant_text = assistant_text
            pending.response_id = response_id
            pending.response_mode = response_mode
            pending.response_output_items = list(response_output_items or [])
            pending.response_output_text = (
                assistant_text if response_output_text is None else response_output_text
            )
            pending.resolved = True
            pending.stream_event.set()
            pending.event.set()
            return pending

    def consume_draft_chunks(self, request_id: str) -> list[str]:
        with self._lock:
            pending = self._by_request_id.get(request_id)
            if pending is None:
                return []
            chunks = list(pending.draft_chunks)
            pending.draft_chunks.clear()
            return chunks

    def add_draft(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        chunk: str,
        request_id: str | None = None,
    ) -> PendingTurn:
        with self._lock:
            pending = self._by_request_id.get(request_id) if request_id else self._oldest_pending_locked(conversation_id)
            if pending is None or pending.owner_id != owner_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.conversation_id != conversation_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.resolved or pending.event.is_set():
                raise ValueError("conversation reply is already completed")
            pending.draft_chunks.append(chunk)
            pending.draft_text += chunk
            pending.stream_event.set()
            return pending

    def abort(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        error_message: str,
        request_id: str | None = None,
    ) -> PendingTurn:
        with self._lock:
            pending = self._by_request_id.get(request_id) if request_id else self._oldest_pending_locked(conversation_id)
            if pending is None or pending.owner_id != owner_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.conversation_id != conversation_id:
                raise ValueError("conversation is not waiting for a reply")
            if pending.resolved or pending.event.is_set():
                raise ValueError("conversation reply is already completed")
            pending.aborted = True
            pending.abort_message = error_message
            pending.stream_event.set()
            pending.event.set()
            return pending

    def discard(
        self,
        *,
        conversation_id: str,
        owner_id: str,
        request_id: str | None = None,
    ) -> PendingTurn | None:
        with self._lock:
            pending = self._by_request_id.get(request_id) if request_id else self._oldest_pending_locked(conversation_id)
            if pending is None or pending.owner_id != owner_id:
                return None
            self._remove_locked(pending.request_id, pending.conversation_id)
            return pending

    def wait(self, request_id: str) -> PendingTurn:
        with self._lock:
            pending = self._by_request_id.get(request_id)
        if pending is None:
            raise ValueError("response not found")
        pending.event.wait()
        with self._lock:
            self._remove_locked(request_id, pending.conversation_id)
        return pending

    def _oldest_pending_locked(self, conversation_id: str) -> PendingTurn | None:
        request_ids = self._by_conversation_id.get(conversation_id, [])
        while request_ids:
            pending = self._by_request_id.get(request_ids[0])
            if pending is not None:
                return pending
            request_ids.pop(0)
        self._by_conversation_id.pop(conversation_id, None)
        return None

    def _remove_locked(self, request_id: str, conversation_id: str) -> None:
        self._by_request_id.pop(request_id, None)
        request_ids = self._by_conversation_id.get(conversation_id, [])
        request_ids = [item for item in request_ids if item != request_id]
        if request_ids:
            self._by_conversation_id[conversation_id] = request_ids
        else:
            self._by_conversation_id.pop(conversation_id, None)
