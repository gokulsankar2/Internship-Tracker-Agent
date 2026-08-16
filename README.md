# Internship Application Tracker

A CLI agent that scans your Gmail for "thank you for applying" / "application
received" internship confirmation emails and automatically logs each one
(company, role, date, etc.) to a Google Sheet — no manual data entry.

It uses a hybrid detection approach: a cheap rule-based keyword/sender-domain
prefilter narrows down candidate emails, then the Claude API classifies and
extracts structured fields from each one, since email formatting varies a lot
across ATS platforms (Greenhouse, Lever, Workday, custom company sites, ...).

## How it works

1. **Prefilter** (`prefilter.py`): searches Gmail with a broad query combining
   application-related keyword phrases and known ATS sender domains.
2. **Extract** (`extractor.py`): sends each candidate email's cleaned body to
   Claude, which classifies whether it's genuinely an initial application
   confirmation (not an interview/rejection/offer email, not marketing) and
   extracts company, role, date, location, and ATS/platform.
3. **Dedup + write** (`state.py`, `sheets_client.py`): every processed Gmail
   message ID is tracked locally so nothing is re-sent to the LLM twice;
   confirmed applications are deduped by normalized company+role before being
   appended to the Sheet.
4. **Checkpoint**: each run records the newest scanned message date, so the
   next run only looks at new mail — pass `--full-backfill` to scan your
   entire mailbox history instead (this happens automatically on the first
   run).

## One-time setup

### 1. Python environment

Requires Python 3.11+. If you only have an older system Python, install a
newer one first (macOS: `brew install python@3.12`).

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Google Cloud project (Gmail + Sheets access)

1. Create a project at [console.cloud.google.com](https://console.cloud.google.com).
2. Under **APIs & Services → Library**, enable the **Gmail API** and the
   **Google Sheets API**.
3. Under **APIs & Services → OAuth consent screen**: choose **External** user
   type (unless you have Google Workspace), name the app anything, and add
   your own Google account under **Test users** (the app stays in "Testing"
   status — no verification needed for personal use).
4. Under **APIs & Services → Credentials → Create Credentials → OAuth client
   ID**, choose **Desktop app**, and download the resulting JSON.
5. Save that file as `secrets/credentials.json` in this project (the
   `secrets/` folder is already git-ignored).

### 3. Anthropic API key

Get one from [console.anthropic.com](https://console.anthropic.com/settings/keys).

### 4. Destination Google Sheet

Create an empty Google Sheet (any name). Copy its ID out of the URL:

```
https://docs.google.com/spreadsheets/d/THIS_PART_IS_THE_SHEET_ID/edit
```

### 5. Configure `.env`

```bash
cp .env.example .env
```

Fill in `ANTHROPIC_API_KEY` and `SHEET_ID`. The other values have sensible
defaults (see comments in `.env.example`).

### 6. First-run authentication

```bash
python track.py auth
```

This opens a browser for the Google OAuth consent flow and saves a token to
`secrets/token.json` — subsequent runs won't prompt again unless the token is
revoked or scopes change.

## Usage

```bash
# Incremental scan: only mail since the last checkpoint (or a full
# backfill automatically, on the very first run)
python track.py scan

# Force a full mailbox history scan
python track.py scan --full-backfill

# Override the checkpoint with an explicit date
python track.py scan --since 2026-01-01

# Preview what would be written without touching the Sheet or local state
python track.py scan --dry-run -v

# Check current checkpoint / local application count / last run time
python track.py status

# Re-run the Google OAuth flow (e.g. after changing scopes)
python track.py auth

# Confirm Sheets access works before trusting the full pipeline
python track.py sheets-test
```

**Recommended first real run:**

```bash
python track.py scan --dry-run --since 2026-08-01 -v   # narrow window, inspect output
python track.py sheets-test                              # confirm Sheet write works
python track.py scan --since 2026-08-01                  # real run, narrow window
# once satisfied:
python track.py scan --full-backfill
```

## Sheet columns

| Date Applied | Company | Role | Location | Source / ATS | Status | Gmail Link | Gmail Message ID | Date Added |
|---|---|---|---|---|---|---|---|---|

`Status` is currently always `"Applied"` — it's a placeholder for a future
phase that tracks interview/rejection/offer status by re-scanning threads.

## Local state

`data/state.db` (SQLite, git-ignored) tracks:
- every Gmail message ID ever processed, so re-scanning an overlapping date
  range never re-sends the same email to the LLM;
- a normalized `company|role` dedup key for every logged application, so
  duplicate confirmation emails (e.g. company site + a LinkedIn relay) don't
  create duplicate rows;
- the checkpoint (newest scanned message date).

Delete `data/state.db` to reset everything (you'll need `--full-backfill`
again afterward — this does **not** clear the Sheet itself).

## Running tests

```bash
pytest
```

Tests cover the prefilter scoring logic, dedup/checkpoint logic in
`state.py`, and the extractor's handling of Claude API responses (mocked —
no real API calls). They don't cover live Gmail/Sheets/Claude integration;
use `--dry-run` and `sheets-test` for that.

## Not yet built (future phases)

- **Scheduler**: currently manual-only (`python track.py scan`). The
  incremental checkpoint design already supports adding a cron job or macOS
  `launchd` entry without any core logic changes.
- **Status tracking**: detecting interview/rejection/offer emails and
  updating existing rows instead of just logging new applications. The
  `Status` column and `gmail_thread_id` tracking in `state.py` are
  intentional hooks for this.
