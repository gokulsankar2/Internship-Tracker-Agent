"""Rule-based prefilter: keyword/domain heuristics used to (a) build a broad
Gmail search query and (b) locally score fetched message headers before
paying for a full-body fetch + LLM call.

This is intentionally permissive — false positives are cheap (the LLM
classifier in extractor.py rejects them), false negatives are expensive
(a real application confirmation silently never gets logged). When in
doubt, include.
"""

from __future__ import annotations

from dataclasses import dataclass

# Phrases commonly found in "application received" confirmation emails.
# Kept lowercase; matching is case-insensitive.
KEYWORD_PHRASES: list[str] = [
    "thank you for applying",
    "thanks for applying",
    "thank you for your interest in",
    "thank you for your application",
    "thanks for your interest in",
    "we appreciate your interest in",
    "application received",
    "application has been received",
    "we received your application",
    "we've received your application",
    "we have received your application",
    "we received your job application",
    "we've received your job application",
    "we have received your job application",
    "received your job application",
    "your application has been submitted",
    "successfully submitted your application",
    "application was successfully submitted",
    "successfully submitted",
    "application was submitted",
    "submitted your application",
    "application submitted successfully",
    "has been submitted successfully",
    "confirmation of your application",
    "applying to",
    "applying for",
    "application confirmation",
    "your job application",
    "your candidacy",
    "received your resume",
]

# Sender domains belonging to common ATS (applicant tracking system)
# platforms and job boards. A match here is a strong signal even if the
# subject/body keyword match is weak, since these domains almost
# exclusively send transactional application emails.
ATS_DOMAINS: list[str] = [
    "greenhouse.io",
    "greenhouse-mail.io",
    "lever.co",
    "hire.lever.co",
    "myworkday.com",
    "myworkdayjobs.com",
    "icims.com",
    "smartrecruiters.com",
    "workable.com",
    "ashbyhq.com",
    "jobvite.com",
    "taleo.net",
    "successfactors.com",
    "bamboohr.com",
    "breezy.hr",
    "jazzhr.com",
    "paylocity.com",
    "recruiting.paylocity.com",
    "wellfound.com",
    "app.wellfound.com",
    # Oracle Recruiting Cloud / Oracle Taleo Cloud — sends from subdomains
    # like workflow.mail.us2.cloud.oracle.com, varies by tenant/region.
    "cloud.oracle.com",
    "avature.net",
    "eightfold.ai",
    "phenompeople.com",
    "phenom.com",
    "paradox.ai",
    "clearcompany.com",
    "clearcompanyats.com",
    "brassring.com",
    "ultipro.com",
    "ultirecruit.com",
    "silkroad.com",
    "cornerstoneondemand.com",
    "recruitingbypaycor.com",
    "hirebridge.com",
    "ats.rippling.com",
]

# Domains that also send confirmation emails but are noisy enough (lots of
# non-application traffic) that a domain match alone isn't a strong signal
# — require it to be paired with a keyword match.
WEAK_SIGNAL_DOMAINS: list[str] = [
    "linkedin.com",
    "indeed.com",
]


def build_gmail_query(after_date: str | None = None) -> str:
    """Build a broad Gmail search query combining keyword and domain OR
    clauses, optionally scoped to messages after `after_date`
    (YYYY/MM/DD, Gmail's expected format for `after:`).

    This query is intentionally broad (an OR of everything) — the tighter
    AND-style narrowing (keyword AND plausible sender) happens locally in
    `score_candidate` over the fetched headers, since Gmail's query syntax
    doesn't cleanly express that combination across two clause groups.
    """
    keyword_clause = " OR ".join(f'"{phrase}"' for phrase in KEYWORD_PHRASES)
    domain_clause = " OR ".join(
        f"from:{domain}" for domain in ATS_DOMAINS + WEAK_SIGNAL_DOMAINS
    )
    query = f"({keyword_clause}) OR ({domain_clause})"
    if after_date:
        query += f" after:{after_date}"
    return query


@dataclass
class ScoreResult:
    is_candidate: bool
    strength: str  # "strong" | "weak"
    reasons: list[str]


def score_candidate(sender: str, subject: str) -> ScoreResult:
    """Score a message's From/Subject headers to label match strength.

    This is only ever called on messages `build_gmail_query` already
    matched — i.e. Gmail's full-text search found a keyword phrase or ATS
    domain *somewhere* in the message (subject, body, or sender). So a lack
    of subject/sender signal here doesn't mean the message is unrelated —
    it usually just means the matching phrase was in the body, which this
    header-only pass never sees (body fetches are deferred; see
    gmail_client.py). Rejecting those outright previously caused real
    application confirmations (e.g. ones whose subject line doesn't use any
    listed phrase) to be silently dropped with no log trace at all.

    - "strong": known ATS domain, or a keyword phrase in the subject line.
    - "weak": everything else Gmail's query matched — no subject/sender
      signal locally, or only a weak-signal domain (linkedin/indeed).
      Always still a candidate: the LLM classifier is cheap enough to
      resolve the ambiguity, and a missed real application is far more
      costly than one extra API call.
    """
    sender_lower = sender.lower()
    subject_lower = subject.lower()
    reasons: list[str] = []

    is_ats_domain = any(domain in sender_lower for domain in ATS_DOMAINS)
    is_weak_domain = any(domain in sender_lower for domain in WEAK_SIGNAL_DOMAINS)
    subject_keyword_hits = [kw for kw in KEYWORD_PHRASES if kw in subject_lower]

    if is_ats_domain:
        reasons.append("sender matches known ATS domain")
    if subject_keyword_hits:
        reasons.append(f"subject matches: {', '.join(subject_keyword_hits)}")
    if is_weak_domain:
        reasons.append("sender matches weak-signal domain (linkedin/indeed)")

    if is_ats_domain or subject_keyword_hits:
        return ScoreResult(is_candidate=True, strength="strong", reasons=reasons)

    if not reasons:
        reasons.append(
            "matched Gmail search query only — no subject/sender signal, "
            "likely a body-only keyword match"
        )

    return ScoreResult(is_candidate=True, strength="weak", reasons=reasons)
