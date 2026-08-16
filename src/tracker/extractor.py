"""Claude-based classification + extraction for candidate emails.

For each email that survives the rule-based prefilter, ask Claude to (a)
classify whether it's genuinely an initial "application received"
confirmation (as opposed to a later-stage email — interview/rejection/
offer — or an unrelated marketing email that happens to share phrasing),
and (b) extract structured fields. Uses `client.messages.parse()` with a
Pydantic schema so the response is validated JSON, not hand-parsed text.
"""

from __future__ import annotations

import logging

import anthropic

from tracker.models import CandidateEmail, ExtractionResult

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are extracting structured data from an email to determine whether it is an \
automated "application received" / "thank you for applying" confirmation for a \
job or internship application.

Only set is_application_confirmation to true for the INITIAL application-received \
confirmation. Set it to false for:
- Later-stage emails: interview invitations/scheduling, rejections, offers, \
status updates on an existing application. These are out of scope for this pass \
even though they relate to a job application.
- Marketing emails, job alert digests, newsletters, or recruiting spam that happen \
to contain similar phrasing ("thank you for your interest", etc.) but are not a \
direct response to an application the recipient submitted.
- Anything else that isn't clearly a transactional "we received your application" \
message.

When it IS a confirmation, extract:
- company: the actual employer/company name, NOT the ATS/platform name (e.g. \
"Greenhouse", "Lever", "Workday" are platforms, not companies — look for the \
actual employer in the sender address, signature, or body).
- role: the job/internship title as stated in the email.
- date_applied: ISO 8601 date (YYYY-MM-DD). Use the date the email itself states \
the application was submitted, if given; otherwise infer from the email's own \
Date header context provided to you.
- location: if mentioned (city/remote/etc), otherwise omit.
- source_ats: the ATS/platform name if identifiable from sender domain or footer \
branding (e.g. "Greenhouse", "Lever", "Workday"), otherwise "Company site" or omit.

Set confidence to "low" for genuinely ambiguous cases rather than guessing — do \
not force a classification you're not confident in. Briefly note your reasoning.\
"""


class ExtractionError(RuntimeError):
    """Raised when the Claude API call itself fails (network, rate limit,
    etc.) — as opposed to a successful call that classifies the email as
    not-a-confirmation, which is a normal ExtractionResult."""


def classify_and_extract(
    client: anthropic.Anthropic, model: str, candidate: CandidateEmail
) -> ExtractionResult:
    if not candidate.body_text:
        raise ValueError("candidate.body_text must be populated before extraction")

    user_content = (
        f"From: {candidate.sender}\n"
        f"Subject: {candidate.subject}\n"
        f"Date: {candidate.date_header}\n\n"
        f"Body:\n{candidate.body_text}"
    )

    try:
        response = client.messages.parse(
            model=model,
            max_tokens=1024,
            thinking={"type": "disabled"},
            system=[
                {
                    "type": "text",
                    "text": SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": user_content}],
            output_format=ExtractionResult,
        )
    except anthropic.APIStatusError as e:
        raise ExtractionError(
            f"Claude API error classifying message {candidate.message_id}: {e}"
        ) from e
    except anthropic.APIConnectionError as e:
        raise ExtractionError(
            f"Network error classifying message {candidate.message_id}: {e}"
        ) from e

    if response.stop_reason == "refusal":
        # Treat a safety refusal as "not a confirmation" rather than an error —
        # it's a valid (if unusual) outcome for a candidate email.
        return ExtractionResult(
            is_application_confirmation=False,
            confidence="low",
            reasoning="Claude declined to process this email (refusal).",
        )

    if response.parsed_output is None:
        raise ExtractionError(
            f"Claude returned no parsed output for message {candidate.message_id} "
            f"(stop_reason={response.stop_reason})"
        )

    return response.parsed_output
