"""Message-handling pipeline: command fast path, pre-filter, and (later) the intent router.

Keeping the stages in one function makes it easy to test the bot without FastAPI, and it gives the
router a single place to plug into in Phase 5.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from .commands import Extractor, execute, parse_command

MIN_TEXT_CHARS = 4


@dataclass(frozen=True)
class MessageContext:
    author: str
    now: datetime
    session: Session
    extract: Extractor


def is_ignored(text: str | None) -> bool:
    """Cheap pre-filter: no text, whitespace, or too short to be worth routing."""
    if not text:
        return True
    return len(text.strip()) < MIN_TEXT_CHARS


def handle_message(text: str | None, ctx: MessageContext) -> str | None:
    """Run one message through the pipeline. Return the reply, or None to stay silent.

    Stages:
      1. fast path / legacy command -> deterministic handler (no model call)
      2. pre-filter -> ignore empty, whitespace, under-4-character, non-text messages
      3. router -> wired in Phase 5
    """
    if not isinstance(text, str):
        return None

    # Stage 1: "!" fast path and the legacy plain commands. Parsing is cheap and runs inline.
    cmd = parse_command(text)
    if cmd is not None:
        return execute(cmd, ctx.author, ctx.session, ctx.extract, ctx.now)

    # Stage 2: pre-filter. Commands were handled above, so nothing that matched a command is dropped.
    if is_ignored(text):
        return None

    # Stage 3: router. Wired in Phase 5; for now, normal chat is ignored.
    return None
