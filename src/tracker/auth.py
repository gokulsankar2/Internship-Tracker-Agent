"""Shared Google OAuth flow for Gmail + Sheets.

Both APIs are used by the same personal script, so we request both scopes
up front and share one `credentials.json` / `token.json` pair rather than
running two separate OAuth flows.
"""

from __future__ import annotations

import logging

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from tracker.config import Config

logger = logging.getLogger(__name__)

# gmail.readonly: the agent only ever reads mail, never sends/modifies it.
# spreadsheets: read/write, needed to append rows (spreadsheets.readonly
# isn't enough).
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
]


class AuthError(RuntimeError):
    pass


def get_credentials(config: Config, force_reauth: bool = False) -> Credentials:
    """Load cached OAuth credentials, refreshing or re-authenticating as
    needed. Writes/updates `token.json` on every successful auth.
    """
    creds: Credentials | None = None

    if not force_reauth and config.google_token_path.exists():
        creds = Credentials.from_authorized_user_file(
            str(config.google_token_path), SCOPES
        )

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token and not force_reauth:
        try:
            creds.refresh(Request())
            _save_token(config, creds)
            return creds
        except RefreshError:
            logger.warning(
                "Stored Google token could not be refreshed — re-running "
                "the browser auth flow."
            )
            creds = None

    if not config.google_credentials_path.exists():
        raise AuthError(
            f"Missing Google OAuth client file at {config.google_credentials_path}. "
            "Download it from Google Cloud Console (APIs & Services > Credentials) "
            "and place it there — see README.md for setup steps."
        )

    flow = InstalledAppFlow.from_client_secrets_file(
        str(config.google_credentials_path), SCOPES
    )
    creds = flow.run_local_server(port=0)
    _save_token(config, creds)
    return creds


def _save_token(config: Config, creds: Credentials) -> None:
    config.google_token_path.parent.mkdir(parents=True, exist_ok=True)
    config.google_token_path.write_text(creds.to_json())
