"""Configuration loading: environment variables, paths, and defaults.

All config is resolved once at startup via `load_config()` and passed around
as a `Config` object rather than reading `os.environ` scattered throughout
the codebase.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Config:
    anthropic_api_key: str
    claude_model: str
    sheet_id: str
    sheet_tab_name: str
    google_credentials_path: Path
    google_token_path: Path
    state_db_path: Path


class ConfigError(RuntimeError):
    """Raised when required configuration is missing."""


def load_config(env_file: Path | None = None) -> Config:
    """Load configuration from `.env` (or the given path) plus process env.

    Raises ConfigError with an actionable message if required values are
    missing, rather than failing deep inside the Gmail/Sheets/Claude clients.
    """
    load_dotenv(dotenv_path=env_file or PROJECT_ROOT / ".env")

    anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    sheet_id = os.environ.get("SHEET_ID", "").strip()

    missing = []
    if not anthropic_api_key:
        missing.append("ANTHROPIC_API_KEY")
    if not sheet_id:
        missing.append("SHEET_ID")
    if missing:
        raise ConfigError(
            "Missing required .env values: "
            + ", ".join(missing)
            + ". Copy .env.example to .env and fill them in."
        )

    def _resolve_path(env_var: str, default: str) -> Path:
        raw = os.environ.get(env_var, default).strip() or default
        path = Path(raw)
        return path if path.is_absolute() else PROJECT_ROOT / path

    return Config(
        anthropic_api_key=anthropic_api_key,
        claude_model=os.environ.get("CLAUDE_MODEL", "claude-sonnet-5").strip(),
        sheet_id=sheet_id,
        sheet_tab_name=os.environ.get("SHEET_TAB_NAME", "Applications").strip(),
        google_credentials_path=_resolve_path(
            "GOOGLE_CREDENTIALS_PATH", "secrets/credentials.json"
        ),
        google_token_path=_resolve_path("GOOGLE_TOKEN_PATH", "secrets/token.json"),
        state_db_path=_resolve_path("STATE_DB_PATH", "data/state.db"),
    )
