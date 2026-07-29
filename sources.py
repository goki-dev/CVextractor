"""
Message sources for the CV extractor.

A "source" is anything that can hand back a stream of MailMessage objects.
Two exist: MboxSource (a local Google Takeout .mbox) and GmailSource (the live
Gmail API). CVExtractor consumes the abstraction and doesn't care which it got.

The important design point is that Attachment.fetch is *lazy*. Downloading an
attachment body from Gmail costs a separate HTTP round-trip (20 quota units), so
the extractor filters on filename/extension/keywords first and only calls fetch()
on the survivors.
"""

import base64
import email.message
import mailbox
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator, Optional, Protocol

try:
    from googleapiclient.errors import HttpError
except ImportError:  # pragma: no cover - Gmail mode unavailable, mbox still works
    HttpError = None


# ---------------------------------------------------------------------------
# The shared shape
# ---------------------------------------------------------------------------

@dataclass
class Attachment:
    filename: str
    content_type: str
    fetch: Callable[[], bytes]  # lazy — call only after cheap filters pass


@dataclass
class MailMessage:
    subject: str
    sender: str
    date: str
    attachments: list = field(default_factory=list)


class MessageSource(Protocol):
    """Structural interface — a class satisfies this just by having the methods.

    (Python's equivalent of a C# interface, but with no `: IMessageSource`
    declaration needed anywhere.)
    """

    def messages(self) -> Iterator[MailMessage]:
        ...

    def count(self) -> Optional[int]:
        """Total messages, or None if unknown (used for the progress bar)."""
        ...


# ---------------------------------------------------------------------------
# Local .mbox
# ---------------------------------------------------------------------------

class MboxSource:
    """Reads a Google Takeout .mbox file from disk. No network, no auth."""

    label = "mbox"

    def __init__(self, mbox_path: str):
        self.mbox_path = mbox_path
        self._mbox = None

    def _open(self):
        if self._mbox is None:
            self._mbox = mailbox.mbox(self.mbox_path)
        return self._mbox

    def count(self) -> Optional[int]:
        return len(self._open())

    def messages(self) -> Iterator[MailMessage]:
        for message in self._open():
            yield self._to_mail_message(message)

    def close(self):
        """Release the file handle.

        Windows keeps the .mbox locked while it's open, so leaving this dangling
        would stop the user moving or deleting their Takeout export until the
        app exits.
        """
        if self._mbox is not None:
            self._mbox.close()
            self._mbox = None

    @staticmethod
    def _to_mail_message(message: email.message.Message) -> MailMessage:
        attachments = []
        for part in message.walk():
            filename = part.get_filename()
            if not filename:
                continue
            attachments.append(
                Attachment(
                    filename=filename,
                    content_type=part.get_content_type(),
                    # Already in memory; the closure just defers the decode.
                    # `p=part` binds the current part — without it, every closure
                    # would capture the same final loop variable.
                    fetch=lambda p=part: p.get_payload(decode=True) or b"",
                )
            )
        return MailMessage(
            subject=str(message.get("Subject", "")),
            sender=str(message.get("From", "")),
            date=str(message.get("Date", "")),
            attachments=attachments,
        )


# ---------------------------------------------------------------------------
# Gmail API
# ---------------------------------------------------------------------------

DEFAULT_QUERY = (
    "has:attachment (filename:pdf OR filename:doc OR filename:docx) "
    "(cv OR resume OR curriculum OR vitae)"
)

_MAX_RETRIES = 6
_MAX_BACKOFF = 64


def _execute(request):
    """Run a Gmail API request, backing off exponentially on rate limits.

    Gmail allows 6,000 quota units/minute/user; messages.get and
    attachments.get cost 20 each, so a broad query can bump the ceiling.
    """
    for attempt in range(_MAX_RETRIES):
        try:
            return request.execute()
        except Exception as exc:
            if HttpError is None or not isinstance(exc, HttpError):
                raise
            status = getattr(exc.resp, "status", None)
            retryable = status in (429, 500, 502, 503, 504) or (
                status == 403 and "rateLimit" in str(exc)
            )
            if not retryable or attempt == _MAX_RETRIES - 1:
                raise
            time.sleep(min(2 ** attempt + random.random(), _MAX_BACKOFF))


def _decode_b64url(data: str) -> bytes:
    """Gmail returns base64url (- and _ instead of + and /), sometimes unpadded."""
    if not data:
        return b""
    padding = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _walk_parts(part: dict) -> Iterator[dict]:
    """Depth-first walk of Gmail's nested payload parts."""
    yield part
    for sub_part in part.get("parts") or []:
        yield from _walk_parts(sub_part)


def _header(payload: dict, name: str) -> str:
    """Headers arrive as a list of {name, value} dicts, with unreliable casing."""
    wanted = name.lower()
    for entry in payload.get("headers") or []:
        if entry.get("name", "").lower() == wanted:
            return entry.get("value", "")
    return ""


class GmailSource:
    """Streams messages matching a Gmail search query over the Gmail API."""

    label = "gmail"

    def __init__(self, service, query: str = DEFAULT_QUERY, max_messages: int = 0):
        self.service = service
        self.query = query
        self.max_messages = max_messages  # 0 = no cap
        self._ids = None

    def _message_ids(self) -> list:
        """Page through messages.list collecting ids. Cheap: 5 quota units/page."""
        if self._ids is not None:
            return self._ids

        ids = []
        page_token = None
        while True:
            response = _execute(
                self.service.users().messages().list(
                    userId="me",
                    q=self.query,
                    maxResults=100,
                    pageToken=page_token,
                )
            )
            ids.extend(m["id"] for m in response.get("messages", []))
            if self.max_messages and len(ids) >= self.max_messages:
                ids = ids[: self.max_messages]
                break
            page_token = response.get("nextPageToken")
            if not page_token:
                break

        self._ids = ids
        return ids

    def count(self) -> Optional[int]:
        return len(self._message_ids())

    def messages(self) -> Iterator[MailMessage]:
        for message_id in self._message_ids():
            raw = _execute(
                self.service.users().messages().get(
                    userId="me", id=message_id, format="full"
                )
            )
            yield self._to_mail_message(message_id, raw)

    def _to_mail_message(self, message_id: str, raw: dict) -> MailMessage:
        payload = raw.get("payload", {})

        attachments = []
        for part in _walk_parts(payload):
            filename = part.get("filename")
            if not filename:
                continue
            attachments.append(
                Attachment(
                    filename=filename,
                    content_type=part.get("mimeType", ""),
                    fetch=self._make_fetch(message_id, part),
                )
            )

        return MailMessage(
            subject=_header(payload, "Subject"),
            sender=_header(payload, "From"),
            date=_header(payload, "Date"),
            attachments=attachments,
        )

    def _make_fetch(self, message_id: str, part: dict) -> Callable[[], bytes]:
        """Build the deferred download for one attachment.

        Small attachments come back inline in body.data; larger ones only give
        us an attachmentId and need a second call.
        """
        body = part.get("body", {}) or {}
        inline_data = body.get("data")
        attachment_id = body.get("attachmentId")

        def fetch() -> bytes:
            if inline_data:
                return _decode_b64url(inline_data)
            if not attachment_id:
                return b""
            response = _execute(
                self.service.users().messages().attachments().get(
                    userId="me", messageId=message_id, id=attachment_id
                )
            )
            return _decode_b64url(response.get("data", ""))

        return fetch
