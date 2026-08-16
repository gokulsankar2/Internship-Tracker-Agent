"""Shared data models used across the tracker pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

from pydantic import BaseModel


@dataclass
class CandidateEmail:
    """A Gmail message that survived the rule-based prefilter and is a
    candidate for LLM classification/extraction."""

    message_id: str
    thread_id: str
    sender: str
    subject: str
    date_header: str
    internal_date_ms: int
    match_strength: Literal["strong", "weak"]
    match_reasons: list[str] = field(default_factory=list)

    # Populated only for candidates that survive to the full-body fetch step.
    body_text: Optional[str] = None


class ExtractionResult(BaseModel):
    """Structured output from the Claude classification + extraction call."""

    is_application_confirmation: bool
    confidence: Literal["high", "medium", "low"]
    company: Optional[str] = None
    role: Optional[str] = None
    date_applied: Optional[str] = None  # ISO 8601 (YYYY-MM-DD)
    location: Optional[str] = None
    source_ats: Optional[str] = None
    reasoning: Optional[str] = None


@dataclass
class TrackedApplication:
    """A fully extracted, dedup-checked application ready to be written to
    the Google Sheet."""

    company: str
    role: str
    date_applied: str
    location: str
    source_ats: str
    gmail_message_id: str
    gmail_thread_id: str
    dedup_key: str
