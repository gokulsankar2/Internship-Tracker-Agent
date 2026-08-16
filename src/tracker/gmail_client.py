"""Gmail API access: search, header/body fetch, and MIME-to-plain-text
conversion.

Two-pass design to bound API usage: `list_candidate_messages` fetches only
headers (`format="metadata"`) for messages matching the broad prefilter
query, then `fetch_body` is called only for messages that survive local
scoring (see prefilter.py) — full message bodies are the expensive fetch.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Iterator

from bs4 import BeautifulSoup
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from tracker.models import CandidateEmail
from tracker.prefilter import build_gmail_query, score_candidate

logger = logging.getLogger(__name__)

MAX_BODY_CHARS = 4000


def get_service(creds: Credentials):
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _get_header(headers: list[dict], name: str) -> str:
    for h in headers:
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


@dataclass
class ScanResult:
    candidates: list[CandidateEmail]
    # Newest internalDate (epoch ms) seen across every message the query
    # returned, regardless of whether it scored as a candidate. This is
    # what the checkpoint should advance to — it reflects "we've now
    # scanned the whole query up through this date", not just the newest
    # thing we happened to flag as a candidate.
    max_internal_date_seen: int | None


def list_candidate_messages(
    service, after_date: str | None = None, verbose: bool = False
) -> ScanResult:
    """Run the prefilter query against Gmail, fetch headers only for each
    match, score them locally, and return every candidate (strong + weak).
    Paginates through all result pages — a full backfill can be thousands
    of messages.
    """
    query = build_gmail_query(after_date=after_date)
    candidates: list[CandidateEmail] = []
    max_internal_date_seen: int | None = None

    page_token: str | None = None
    total_seen = 0
    while True:
        try:
            resp = (
                service.users()
                .messages()
                .list(userId="me", q=query, pageToken=page_token, maxResults=500)
                .execute(num_retries=3)
            )
        except HttpError as e:
            raise RuntimeError(f"Gmail search failed: {e}") from e

        message_ids = [m["id"] for m in resp.get("messages", [])]
        total_seen += len(message_ids)

        for message_id in message_ids:
            candidate, internal_date_ms = _fetch_and_score_header(service, message_id)
            if internal_date_ms is not None:
                max_internal_date_seen = max(
                    max_internal_date_seen or 0, internal_date_ms
                )
            if candidate is not None:
                candidates.append(candidate)
                if verbose:
                    logger.info(
                        "candidate [%s]: %s | %s -> %s",
                        candidate.match_strength,
                        candidate.subject[:80],
                        candidate.sender,
                        "; ".join(candidate.match_reasons),
                    )

        page_token = resp.get("nextPageToken")
        if not page_token:
            break

    if verbose:
        logger.info(
            "prefilter query matched %d messages, %d scored as candidates",
            total_seen,
            len(candidates),
        )
    return ScanResult(candidates=candidates, max_internal_date_seen=max_internal_date_seen)


def _fetch_and_score_header(
    service, message_id: str
) -> tuple[CandidateEmail | None, int | None]:
    try:
        msg = (
            service.users()
            .messages()
            .get(
                userId="me",
                id=message_id,
                format="metadata",
                metadataHeaders=["From", "Subject", "Date"],
            )
            .execute(num_retries=3)
        )
    except HttpError as e:
        logger.warning("failed to fetch headers for %s: %s", message_id, e)
        return None, None

    internal_date_ms = int(msg.get("internalDate", "0")) or None
    headers = msg.get("payload", {}).get("headers", [])
    sender = _get_header(headers, "From")
    subject = _get_header(headers, "Subject")
    date_header = _get_header(headers, "Date")

    score = score_candidate(sender=sender, subject=subject)
    if not score.is_candidate:
        return None, internal_date_ms

    candidate = CandidateEmail(
        message_id=message_id,
        thread_id=msg.get("threadId", message_id),
        sender=sender,
        subject=subject,
        date_header=date_header,
        internal_date_ms=internal_date_ms or 0,
        match_strength=score.strength,  # type: ignore[arg-type]
        match_reasons=score.reasons,
    )
    return candidate, internal_date_ms


def fetch_body(service, message_id: str) -> str:
    """Fetch the full message and return cleaned plain-text body, capped at
    MAX_BODY_CHARS (application confirmations are short; anything beyond
    that is almost certainly a signature/legal footer/quoted thread)."""
    try:
        msg = (
            service.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute(num_retries=3)
        )
    except HttpError as e:
        raise RuntimeError(f"failed to fetch body for {message_id}: {e}") from e

    text = _extract_plain_text(msg.get("payload", {}))
    text = _strip_quoted_reply(text)
    return text[:MAX_BODY_CHARS]


def _walk_parts(payload: dict) -> Iterator[dict]:
    if "parts" in payload:
        for part in payload["parts"]:
            yield from _walk_parts(part)
    else:
        yield payload


def _decode_body_data(data: str) -> str:
    padded = data + "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(padded).decode("utf-8", errors="replace")


def _extract_plain_text(payload: dict) -> str:
    """Prefer a text/plain MIME part; fall back to stripping text/html."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    for part in _walk_parts(payload):
        mime_type = part.get("mimeType", "")
        body_data = part.get("body", {}).get("data")
        if not body_data:
            continue
        decoded = _decode_body_data(body_data)
        if mime_type == "text/plain":
            plain_parts.append(decoded)
        elif mime_type == "text/html":
            html_parts.append(decoded)

    if plain_parts:
        return "\n".join(plain_parts)

    if html_parts:
        soup = BeautifulSoup("\n".join(html_parts), "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text(separator="\n")
        # Collapse repeated blank lines/whitespace left over from HTML layout.
        lines = [line.strip() for line in text.splitlines()]
        return "\n".join(line for line in lines if line)

    return ""


_QUOTE_MARKERS = (
    "-- \n",
    "-----Original Message-----",
    "On ",  # "On <date>, <name> wrote:" — checked with a suffix below
)


def _strip_quoted_reply(text: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped in ("-- ", "--"):
            return "\n".join(lines[:i])
        if stripped.startswith("-----Original Message-----"):
            return "\n".join(lines[:i])
        if stripped.startswith("On ") and stripped.rstrip().endswith("wrote:"):
            return "\n".join(lines[:i])
        if stripped.startswith("Sent from my iPhone") or stripped.startswith(
            "Sent from my Android"
        ):
            return "\n".join(lines[:i])
    return text
