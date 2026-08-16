"""Click CLI entrypoint: `track.py scan|auth|status|sheets-test`."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import anthropic
import click

from tracker import auth, gmail_client, sheets_client, state as state_module
from tracker.config import Config, ConfigError, load_config
from tracker.extractor import ExtractionError, classify_and_extract
from tracker.models import TrackedApplication
from tracker.state import StateStore, epoch_ms_to_gmail_after_date

logger = logging.getLogger("tracker")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.INFO if verbose else logging.WARNING,
        format="%(message)s",
    )


def _require_config() -> Config:
    try:
        return load_config()
    except ConfigError as e:
        raise click.ClickException(str(e))


@click.group()
def main() -> None:
    """Internship Application Tracker — scans Gmail for application
    confirmations and logs them to a Google Sheet."""


@click.command("auth")
def auth_cmd() -> None:
    """Force the Google OAuth browser flow (e.g. after scopes change)."""
    config = _require_config()
    auth.get_credentials(config, force_reauth=True)
    click.echo("Authenticated. Token saved to " + str(config.google_token_path))


main.add_command(auth_cmd)


@main.command()
def status() -> None:
    """Print the current checkpoint, local application count, and last run
    time."""
    config = _require_config()
    with StateStore(config.state_db_path) as store:
        checkpoint = store.get_checkpoint()
        last_run = store.get_last_run_at()
        count = store.application_count()

    if checkpoint:
        checkpoint_str = datetime.fromtimestamp(
            checkpoint / 1000, tz=timezone.utc
        ).isoformat()
    else:
        checkpoint_str = "(none — no run completed yet)"

    click.echo(f"Checkpoint (newest scanned message): {checkpoint_str}")
    click.echo(f"Last run at: {last_run or '(never)'}")
    click.echo(f"Applications logged (local count): {count}")
    click.echo(f"State DB: {config.state_db_path}")


@main.command("sheets-test")
def sheets_test() -> None:
    """Append one dummy row to the configured Sheet to confirm the Sheets
    scope, Sheet ID, and tab name are correct before trusting the full
    pipeline."""
    config = _require_config()
    creds = auth.get_credentials(config)
    service = sheets_client.get_service(creds)
    sheets_client.append_dummy_row(service, config.sheet_id, config.sheet_tab_name)
    click.echo(
        f"Appended a test row to '{config.sheet_tab_name}'. "
        "Check the sheet, then delete that row."
    )


@main.command()
@click.option(
    "--full-backfill",
    is_flag=True,
    help="Ignore the checkpoint and scan the entire mailbox history.",
)
@click.option(
    "--since",
    "since_date",
    default=None,
    help="Override the checkpoint with an explicit date (YYYY-MM-DD).",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Run the full pipeline and print what would be written, without "
    "touching the Sheet, local state, or the checkpoint.",
)
@click.option("-v", "--verbose", is_flag=True, help="Log prefilter matches, "
              "LLM rejects, and dedup skips.")
def scan(full_backfill: bool, since_date: str | None, dry_run: bool, verbose: bool) -> None:
    """Scan Gmail for application confirmations and log new ones to the
    Sheet. Incremental by default (since the last checkpoint); use
    --full-backfill for the first run or --since to override."""
    _setup_logging(verbose)
    config = _require_config()

    with StateStore(config.state_db_path) as store:
        checkpoint = store.get_checkpoint()

        if since_date:
            after_date = since_date.replace("-", "/")
            mode = f"--since {since_date}"
        elif full_backfill or checkpoint is None:
            after_date = None
            mode = "full backfill" if full_backfill else "full backfill (first run)"
        else:
            after_date = epoch_ms_to_gmail_after_date(checkpoint)
            mode = f"incremental (since {after_date})"

        click.echo(f"Scanning Gmail — {mode}{' [dry run]' if dry_run else ''}")

        creds = auth.get_credentials(config)
        gmail_service = gmail_client.get_service(creds)

        scan_result = gmail_client.list_candidate_messages(
            gmail_service, after_date=after_date, verbose=verbose
        )
        candidates = scan_result.candidates
        click.echo(f"Found {len(candidates)} candidate email(s) after prefilter.")

        new_candidates = [c for c in candidates if not store.is_message_processed(c.message_id)]
        skipped_already_processed = len(candidates) - len(new_candidates)
        if skipped_already_processed and verbose:
            logger.info(
                "skipping %d candidate(s) already processed in a prior run",
                skipped_already_processed,
            )

        if not new_candidates:
            click.echo("Nothing new to process.")
            if not dry_run:
                store.touch_last_run()
                if scan_result.max_internal_date_seen:
                    store.set_checkpoint(scan_result.max_internal_date_seen)
            return

        claude_client = anthropic.Anthropic(api_key=config.anthropic_api_key)

        to_write: list[TrackedApplication] = []
        confirmed = 0
        rejected = 0
        errors = 0

        for candidate in new_candidates:
            try:
                candidate.body_text = gmail_client.fetch_body(
                    gmail_service, candidate.message_id
                )
                result = classify_and_extract(claude_client, config.claude_model, candidate)
            except (ExtractionError, RuntimeError) as e:
                errors += 1
                logger.warning("error processing %s: %s", candidate.message_id, e)
                continue

            if not result.is_application_confirmation:
                rejected += 1
                if verbose:
                    logger.info(
                        "rejected: %s | %s -- %s",
                        candidate.subject[:80],
                        result.confidence,
                        result.reasoning or "",
                    )
                if not dry_run:
                    store.mark_message_processed(
                        candidate.message_id,
                        candidate.thread_id,
                        "rejected",
                        candidate.internal_date_ms,
                    )
                continue

            company = (result.company or "Unknown company").strip()
            role = (result.role or "Unknown role").strip()
            date_applied = result.date_applied or _date_from_header(candidate.date_header)
            location = (result.location or "").strip()
            source_ats = (result.source_ats or "").strip()
            dedup_key = state_module.StateStore.make_dedup_key(company, role)

            duplicate = store.find_recent_duplicate(dedup_key)
            if duplicate is not None:
                if verbose:
                    logger.info(
                        "possible duplicate skipped: %s / %s (matches application "
                        "logged %s)",
                        company,
                        role,
                        duplicate["created_at"],
                    )
                if not dry_run:
                    store.mark_message_processed(
                        candidate.message_id,
                        candidate.thread_id,
                        "confirmed",
                        candidate.internal_date_ms,
                    )
                continue

            confirmed += 1
            to_write.append(
                TrackedApplication(
                    company=company,
                    role=role,
                    date_applied=date_applied,
                    location=location,
                    source_ats=source_ats,
                    gmail_message_id=candidate.message_id,
                    gmail_thread_id=candidate.thread_id,
                    dedup_key=dedup_key,
                )
            )
            click.echo(f"  + {company} — {role} ({date_applied})")

        click.echo(
            f"\nProcessed {len(new_candidates)} new candidate(s): "
            f"{confirmed} confirmed, {rejected} rejected, {errors} error(s)."
        )

        if dry_run:
            click.echo("[dry run] Not writing to the Sheet or updating state.")
            return

        if to_write:
            sheets_service = sheets_client.get_service(creds)
            sheets_client.ensure_header_row(sheets_service, config.sheet_id, config.sheet_tab_name)
            sheets_client.append_applications(
                sheets_service, config.sheet_id, config.sheet_tab_name, to_write
            )
            for app in to_write:
                store.record_application(
                    dedup_key=app.dedup_key,
                    company=app.company,
                    role=app.role,
                    date_applied=app.date_applied,
                    location=app.location,
                    source_ats=app.source_ats,
                    gmail_message_id=app.gmail_message_id,
                    gmail_thread_id=app.gmail_thread_id,
                )

        # Mark confirmed messages processed only after the sheet write succeeds,
        # so a failed write doesn't silently drop the application on retry.
        candidates_by_id = {c.message_id: c for c in new_candidates}
        for app in to_write:
            store.mark_message_processed(
                app.gmail_message_id,
                app.gmail_thread_id,
                "confirmed",
                candidates_by_id[app.gmail_message_id].internal_date_ms,
            )

        if scan_result.max_internal_date_seen:
            store.set_checkpoint(scan_result.max_internal_date_seen)
        else:
            store.touch_last_run()

        click.echo(f"Done. {len(to_write)} new application(s) logged to the Sheet.")


def _date_from_header(date_header: str) -> str:
    """Best-effort fallback: derive an ISO date from the email's own Date
    header when the LLM didn't extract one from the body."""
    try:
        return parsedate_to_datetime(date_header).date().isoformat()
    except Exception:
        return ""
