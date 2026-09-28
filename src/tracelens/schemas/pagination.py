"""Keyset (cursor) pagination for the events timeline.

Events are ordered by ``(timestamp DESC, id DESC)``. A cursor encodes the last
row of a page; the next page is everything strictly *before* that position.
Unlike OFFSET pagination this stays O(page) however deep the client goes and
is stable while new events keep arriving.
"""

from __future__ import annotations

import base64
import json
from datetime import timezone
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ValidationError

from tracelens.core.exceptions import BadRequestError


class Cursor(BaseModel):
    timestamp: AwareDatetime
    id: UUID

    def encode(self) -> str:
        payload = {"t": self.timestamp.astimezone(timezone.utc).isoformat(), "i": str(self.id)}
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @classmethod
    def decode(cls, token: str) -> Cursor:
        try:
            padded = token + "=" * (-len(token) % 4)
            data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
            return cls(timestamp=data["t"], id=data["i"])
        except (ValueError, KeyError, TypeError, ValidationError) as exc:
            # binascii.Error, JSONDecodeError and UnicodeError are all ValueErrors.
            raise BadRequestError("Invalid pagination cursor") from exc
