from tracker.prefilter import build_gmail_query, score_candidate


def test_build_gmail_query_includes_keywords_and_domains():
    query = build_gmail_query()
    assert "thank you for applying" in query
    assert "from:greenhouse.io" in query


def test_build_gmail_query_appends_after_date():
    query = build_gmail_query(after_date="2026/01/01")
    assert query.endswith("after:2026/01/01")


def test_score_strong_match_on_ats_domain():
    result = score_candidate(
        sender="no-reply@greenhouse.io", subject="Your application to Acme Corp"
    )
    assert result.is_candidate
    assert result.strength == "strong"


def test_score_strong_match_on_subject_keyword():
    result = score_candidate(
        sender="jobs@acme.com", subject="Thank you for applying to Acme Internship"
    )
    assert result.is_candidate
    assert result.strength == "strong"


def test_score_weak_match_on_weak_domain_without_keyword():
    result = score_candidate(sender="jobs-noreply@linkedin.com", subject="New jobs for you")
    assert result.is_candidate
    assert result.strength == "weak"


def test_score_no_header_signal_still_a_weak_candidate():
    # score_candidate only ever runs on messages Gmail's query already
    # matched, so a lack of subject/sender signal here means the match came
    # from the body (which this header-only pass can't see) — it must stay
    # a candidate rather than be silently dropped. See prefilter.py.
    result = score_candidate(sender="friend@example.com", subject="Dinner tonight?")
    assert result.is_candidate
    assert result.strength == "weak"
    assert "matched Gmail search query only" in result.reasons[0]


def test_score_is_case_insensitive():
    result = score_candidate(
        sender="NoReply@Greenhouse.IO", subject="THANK YOU FOR APPLYING"
    )
    assert result.is_candidate
    assert result.strength == "strong"
