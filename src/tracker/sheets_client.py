"""Google Sheets access: header bootstrap + batched row append."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from tracker.models import TrackedApplication

logger = logging.getLogger(__name__)

HEADER_ROW = [
    "Date Applied",
    "Company",
    "Role",
    "Location",
    "Source / ATS",
    "Status",
    "Gmail Link",
    "Gmail Message ID",
    "Date Added",
]


def get_service(creds: Credentials):
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def ensure_header_row(service, sheet_id: str, tab_name: str) -> None:
    """Write the header row if the sheet/tab is currently empty."""
    range_ = f"{tab_name}!A1:I1"
    try:
        result = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=sheet_id, range=range_)
            .execute(num_retries=3)
        )
    except HttpError as e:
        raise RuntimeError(
            f"Could not read sheet/tab '{tab_name}' (sheet ID {sheet_id}). "
            f"Check SHEET_ID and SHEET_TAB_NAME in .env, and that the tab exists. "
            f"Original error: {e}"
        ) from e

    if result.get("values"):
        return  # header already present

    service.spreadsheets().values().update(
        spreadsheetId=sheet_id,
        range=range_,
        valueInputOption="USER_ENTERED",
        body={"values": [HEADER_ROW]},
    ).execute(num_retries=3)
    logger.info("wrote header row to %s!A1:I1", tab_name)


def append_applications(
    service, sheet_id: str, tab_name: str, applications: list[TrackedApplication]
) -> None:
    """Append all given applications as rows in a single batched API call."""
    if not applications:
        return

    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for app in applications:
        gmail_link = f"https://mail.google.com/mail/u/0/#inbox/{app.gmail_message_id}"
        rows.append(
            [
                app.date_applied,
                app.company,
                app.role,
                app.location,
                app.source_ats,
                "Applied",
                gmail_link,
                app.gmail_message_id,
                now,
            ]
        )

    service.spreadsheets().values().append(
        spreadsheetId=sheet_id,
        range=f"{tab_name}!A:I",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": rows},
    ).execute(num_retries=3)
    logger.info("appended %d row(s) to %s", len(rows), tab_name)


def append_dummy_row(service, sheet_id: str, tab_name: str) -> None:
    """Standalone smoke test: append one obviously-fake row to confirm
    Sheets scope/Sheet ID/tab name are correct before trusting the full
    pipeline. Used by `track.py sheets-test`."""
    ensure_header_row(service, sheet_id, tab_name)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    row = [
        "2000-01-01",
        "Test Company (delete me)",
        "Test Role",
        "Nowhere",
        "Manual test",
        "Applied",
        "",
        "test-message-id",
        now,
    ]
    service.spreadsheets().values().append(
        spreadsheetId=sheet_id,
        range=f"{tab_name}!A:I",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": [row]},
    ).execute(num_retries=3)
