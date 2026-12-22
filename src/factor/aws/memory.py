"""Amazon Bedrock AgentCore Memory — short-term conversation memory.

Each turn of a session is written as an event with ``CreateEvent`` and read back
with ``ListEvents``, so a Runtime session that is resumed (or lands on a fresh
microVM) still has its conversation. The Memory resource is created by
``infra/stacks/agentcore_stack.py``; this module only reads and writes events.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import boto3

from factor.config import settings

logger = logging.getLogger(__name__)

# Bedrock conversational payload text is limited; keep stored turns well inside it.
MAX_TURN_CHARS = 8000
ROLES = {"user": "USER", "assistant": "ASSISTANT"}


class AgentCoreMemory:
    """Read and write conversation turns in an AgentCore Memory resource."""

    def __init__(self, memory_id: str | None = None, region_name: str | None = None):
        self.memory_id = memory_id or settings.agentcore_memory_id
        self.region_name = region_name or settings.aws_region
        self._client = None

    @property
    def is_configured(self) -> bool:
        return bool(self.memory_id)

    @property
    def client(self):
        if self._client is None:
            self._client = boto3.client("bedrock-agentcore", region_name=self.region_name)
        return self._client

    def store_turn(self, actor_id: str, session_id: str, role: str, text: str) -> str | None:
        """Append one conversation turn to the session.

        Args:
            actor_id: The user the session belongs to.
            session_id: The Runtime session ID.
            role: ``"user"`` or ``"assistant"``.
            text: The turn's text.

        Returns:
            The event ID, or None when Memory is not configured or the text is empty.
        """
        if not self.is_configured or not text.strip():
            return None

        response = self.client.create_event(
            memoryId=self.memory_id,
            actorId=actor_id,
            sessionId=session_id,
            eventTimestamp=datetime.now(timezone.utc),
            payload=[{
                "conversational": {
                    "role": ROLES[role],
                    "content": {"text": text[:MAX_TURN_CHARS]},
                },
            }],
        )
        event_id = response.get("event", {}).get("eventId")
        logger.info("Stored %s turn for session %s (event %s)", role, session_id, event_id)
        return event_id

    def load_turns(self, actor_id: str, session_id: str, max_turns: int = 20) -> list[dict]:
        """Return the session's most recent turns, oldest first.

        Returns:
            List of ``{"role": "user" | "assistant", "text": ...}``. Empty when
            Memory is not configured or the session has no history.
        """
        if not self.is_configured:
            return []

        response = self.client.list_events(
            memoryId=self.memory_id,
            actorId=actor_id,
            sessionId=session_id,
            includePayloads=True,
            maxResults=max_turns,
        )

        events = sorted(response.get("events", []), key=lambda e: e.get("eventTimestamp") or 0)
        turns = []
        for event in events:
            for item in event.get("payload", []):
                conversational = item.get("conversational")
                if not conversational:
                    continue
                role = conversational.get("role", "").lower()
                text = conversational.get("content", {}).get("text", "")
                if role in ROLES and text:
                    turns.append({"role": role, "text": text})
        return turns

    def clear_session(self, actor_id: str, session_id: str) -> int:
        """Delete every event in a session (privacy compliance).

        Returns:
            Number of events deleted.
        """
        if not self.is_configured:
            return 0

        deleted = 0
        next_token = None
        while True:
            kwargs = {
                "memoryId": self.memory_id,
                "actorId": actor_id,
                "sessionId": session_id,
                "includePayloads": False,
            }
            if next_token:
                kwargs["nextToken"] = next_token
            response = self.client.list_events(**kwargs)
            for event in response.get("events", []):
                self.client.delete_event(
                    memoryId=self.memory_id,
                    actorId=actor_id,
                    sessionId=session_id,
                    eventId=event["eventId"],
                )
                deleted += 1
            next_token = response.get("nextToken")
            if not next_token:
                break

        logger.info("Cleared %d memory events for session %s", deleted, session_id)
        return deleted
