"""Settings read from environment variables (or a local .env file)."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

from dotenv import dotenv_values, find_dotenv, load_dotenv

from .router.routes import KB_ROUTES

# .env is the source of truth for this project. By default python-dotenv lets variables already
# exported in the shell win, so a stale `export OPENWA_SESSION_ID=...` from an earlier run silently
# overrode .env. We load with override=True and warn about every shell value that gets replaced.
_DOTENV_PATH = find_dotenv(usecwd=True)
_DOTENV = {k: v for k, v in dotenv_values(_DOTENV_PATH).items() if v is not None} if _DOTENV_PATH else {}
_SHADOWED = sorted(k for k, v in _DOTENV.items() if k in os.environ and os.environ[k] != v)
if _SHADOWED:
    print(
        f"[config] .env overrides these variables exported in your shell: {', '.join(_SHADOWED)}. "
        f"Run `unset {' '.join(_SHADOWED)}` to silence this.",
        file=sys.stderr,
    )
load_dotenv(_DOTENV_PATH, override=True)

DEFAULT_DATABASE_URL = "sqlite:///./data/events.db"
DEFAULT_KB_PERSIST_DIR = "./data/kb"
DEFAULT_OLLAMA_HOST = "http://localhost:11434"


def env_source(name: str) -> str:
    """Where a variable's current value came from: '.env', 'shell' or 'unset'."""
    if not os.environ.get(name):
        return "unset"
    return ".env" if name in _DOTENV else "shell"


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    openwa_url: str
    api_key: str
    session_id: str
    group_id: str
    webhook_secret: str
    reply_to_self: bool
    timezone: str = ""  # IANA name for resolving "tomorrow" etc.; "" = this machine's timezone
    database_url: str = DEFAULT_DATABASE_URL  # SQLAlchemy URL; swap SQLite for PostgreSQL here
    router: str = "jev"  # "jev" or "embedding"
    jev_url: str = "http://127.0.0.1:8017"
    jev_api_key: str = ""
    embed_model: str = "nomic-embed-text"
    ollama_host: str = DEFAULT_OLLAMA_HOST
    kb_persist_dir: str = DEFAULT_KB_PERSIST_DIR
    google_credentials_path: str = ""  # service-account key JSON for the knowledge base Docs
    google_doc_ids: str = ""  # raw JSON: {"taxi": "<Drive file id>", ...}

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            openwa_url=os.getenv("OPENWA_URL", "http://localhost:2785").rstrip("/"),
            api_key=os.getenv("OPENWA_API_KEY", ""),
            session_id=os.getenv("OPENWA_SESSION_ID", ""),
            group_id=os.getenv("WHATSAPP_GROUP_ID", ""),
            webhook_secret=os.getenv("WEBHOOK_SECRET", ""),
            reply_to_self=_bool("REPLY_TO_SELF", False),
            timezone=os.getenv("EVENT_TIMEZONE", "").strip(),
            database_url=os.getenv("DATABASE_URL", "").strip() or DEFAULT_DATABASE_URL,
            router=(os.getenv("ROUTER", "").strip() or "jev").lower(),
            jev_url=(os.getenv("JEV_URL", "").strip() or "http://127.0.0.1:8017").rstrip("/"),
            jev_api_key=os.getenv("JEV_API_KEY", "").strip(),
            embed_model=os.getenv("EMBED_MODEL", "").strip() or "nomic-embed-text",
            ollama_host=(os.getenv("OLLAMA_HOST", "").strip() or DEFAULT_OLLAMA_HOST).rstrip("/"),
            kb_persist_dir=os.getenv("KB_PERSIST_DIR", "").strip() or DEFAULT_KB_PERSIST_DIR,
            google_credentials_path=os.getenv("GOOGLE_CREDENTIALS_PATH", "").strip(),
            google_doc_ids=os.getenv("GOOGLE_DOC_IDS", "").strip(),
        )

    def now(self) -> datetime:
        if self.timezone:
            return datetime.now(ZoneInfo(self.timezone))
        return datetime.now().astimezone()

    def missing(self) -> list[str]:
        required = {
            "OPENWA_API_KEY": self.api_key,
            "OPENWA_SESSION_ID": self.session_id,
            "WHATSAPP_GROUP_ID": self.group_id,
            "WEBHOOK_SECRET": self.webhook_secret,
        }
        return [k for k, v in required.items() if not v]


def parse_doc_ids(raw: str | None) -> dict[str, str]:
    """Parse GOOGLE_DOC_IDS: one Google Doc per knowledge-base route, as a JSON object.

    Only the routes that retrieval filters on are allowed, so a typo such as "tax" fails loudly
    instead of quietly building a category nothing ever looks at.
    """
    if not raw or not raw.strip():
        raise ValueError(
            "GOOGLE_DOC_IDS is not set. Add a JSON object mapping each category to its Google Doc id, "
            'e.g. {"taxi": "<docId>", "doctors": "<docId>", "housing": "<docId>", "sports": "<docId>"}'
        )
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"GOOGLE_DOC_IDS must be valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        # Keep one config-error type for callers (the CLI and ingestion catch ValueError).
        raise ValueError(  # noqa: TRY004
            'GOOGLE_DOC_IDS must be a JSON object such as {"taxi": "<docId>"}'
        )
    allowed = {route.value for route in KB_ROUTES}
    doc_ids: dict[str, str] = {}
    for category, file_id in data.items():
        if category not in allowed:
            raise ValueError(
                f"GOOGLE_DOC_IDS has an unknown category '{category}'. "
                f"Use one of: {', '.join(sorted(allowed))}"
            )
        if not isinstance(file_id, str) or not file_id.strip():
            raise ValueError(f"GOOGLE_DOC_IDS['{category}'] must be a Google Doc id string")
        doc_ids[category] = file_id.strip()
    if not doc_ids:
        raise ValueError("GOOGLE_DOC_IDS is empty; add at least one category and its Doc id")
    return doc_ids
