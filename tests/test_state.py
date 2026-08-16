from pathlib import Path

import pytest

from tracker.state import StateStore, epoch_ms_to_gmail_after_date


@pytest.fixture
def store(tmp_path: Path) -> StateStore:
    s = StateStore(tmp_path / "state.db")
    yield s
    s.close()


def test_message_dedup_roundtrip(store: StateStore):
    assert not store.is_message_processed("msg-1")
    store.mark_message_processed("msg-1", "thread-1", "confirmed", 1_700_000_000_000)
    assert store.is_message_processed("msg-1")


def test_dedup_key_normalizes_case_and_whitespace():
    key1 = StateStore.make_dedup_key("  Acme Corp ", "Software  Intern")
    key2 = StateStore.make_dedup_key("acme corp", "software intern")
    assert key1 == key2


def test_find_recent_duplicate_matches_within_window(store: StateStore):
    key = StateStore.make_dedup_key("Acme", "SWE Intern")
    store.record_application(
        dedup_key=key,
        company="Acme",
        role="SWE Intern",
        date_applied="2026-01-01",
        location="Remote",
        source_ats="Greenhouse",
        gmail_message_id="msg-1",
        gmail_thread_id="thread-1",
    )
    duplicate = store.find_recent_duplicate(key)
    assert duplicate is not None
    assert duplicate["company"] == "Acme"


def test_find_recent_duplicate_returns_none_for_unrelated_key(store: StateStore):
    key = StateStore.make_dedup_key("Acme", "SWE Intern")
    store.record_application(
        dedup_key=key,
        company="Acme",
        role="SWE Intern",
        date_applied="2026-01-01",
        location="Remote",
        source_ats="Greenhouse",
        gmail_message_id="msg-1",
        gmail_thread_id="thread-1",
    )
    other_key = StateStore.make_dedup_key("Other Co", "PM Intern")
    assert store.find_recent_duplicate(other_key) is None


def test_checkpoint_defaults_to_none(store: StateStore):
    assert store.get_checkpoint() is None


def test_checkpoint_set_and_get(store: StateStore):
    store.set_checkpoint(1_700_000_000_000)
    assert store.get_checkpoint() == 1_700_000_000_000


def test_checkpoint_only_moves_forward(store: StateStore):
    store.set_checkpoint(1_700_000_000_000)
    store.set_checkpoint(1_600_000_000_000)  # older — should not regress
    assert store.get_checkpoint() == 1_700_000_000_000


def test_epoch_ms_to_gmail_after_date_subtracts_a_day_margin():
    # 2026-01-15T00:00:00Z in epoch ms
    epoch_ms = 1_768_435_200_000
    result = epoch_ms_to_gmail_after_date(epoch_ms)
    assert result == "2026/01/14"
