"""Phase 1: the "!" fast path and the message pre-filter."""

from datetime import datetime, timezone

from bot.commands import (
    MIN_EVENT_TEXT_CHARS,
    SAVED_REPLY,
    USAGE_REPLY,
    Command,
    parse_command,
)
from bot.extraction import normalize
from bot.pipeline import MIN_TEXT_CHARS, MessageContext, handle_message, is_ignored

NOW = datetime(2026, 10, 6, 12, 0, tzinfo=timezone.utc)

FULL = {
    "name": "Team BBQ",
    "date": "2026-10-10",
    "time": "13:00",
    "location": "Parque Ibirapuera",
    "prices": ["Entry: R$ 40"],
    "extra_info": "Bring drinks",
}


def _unexpected(text):
    raise AssertionError(f"extractor should not be called for {text!r}")


def _ctx(session, extract=None):
    return MessageContext(author="Ana", now=NOW, session=session, extract=extract or _unexpected)


def _extractor(raw):
    return lambda text: normalize(raw)


# --- parsing --------------------------------------------------------------------------------------

def test_parse_fast_commands():
    assert parse_command("!list-events") == Command("list", fast=True)
    assert parse_command("  !LIST-EVENTS ") == Command("list", fast=True)
    assert parse_command("!schedule-event BBQ sat\nat the park") == Command(
        "schedule", "BBQ sat\nat the park", fast=True
    )
    assert parse_command("!schedule-event") == Command("schedule", "", fast=True)

    # Plain commands stay supported until Phase 6.
    assert parse_command("list-events") == Command("list")
    assert parse_command("schedule-event BBQ") == Command("schedule", "BBQ")

    # A stray "!" or a command in the middle of a sentence is not a command.
    for body in ["!", "! hello", "!!list-events", "hello !list-events", None]:
        assert parse_command(body) is None


# --- pre-filter -----------------------------------------------------------------------------------

def test_prefilter_ignores_empty_short_and_non_text():
    for body in [None, "", "   ", "ok", "hi", "👍", "a\n"]:
        assert is_ignored(body) is True
    for body in ["list", "hi!!", "taxi?", "x" * MIN_TEXT_CHARS]:
        assert is_ignored(body) is False


def test_handle_message_ignores_short_chat(session):
    ctx = _ctx(session)
    for body in [None, "", "   ", "ok", "hi"]:
        assert handle_message(body, ctx) is None


def test_handle_message_ignores_non_text(session):
    assert handle_message(123, _ctx(session)) is None  # type: ignore[arg-type]


def test_handle_message_ignores_normal_chat(session):
    # Long enough for the pre-filter, but not a command and no router yet.
    assert handle_message("hello everyone", _ctx(session)) is None


# --- fast path ------------------------------------------------------------------------------------

def test_handle_message_fast_list(session):
    reply = handle_message("!list-events", _ctx(session))
    assert reply is not None
    assert reply.startswith("*OK, here are your scheduled events:*")


def test_handle_message_fast_schedule(session):
    reply = handle_message("!schedule-event BBQ sat 1pm park", _ctx(session, _extractor(FULL)))
    assert reply is not None
    assert reply.startswith(SAVED_REPLY)
    assert "*Team BBQ*" in reply


def test_handle_message_fast_schedule_without_text_gets_usage(session):
    assert handle_message("!schedule-event", _ctx(session)) == USAGE_REPLY


def test_handle_message_short_schedule_text_gets_usage_without_extraction(session):
    # The default ctx extractor raises, so these prove the model is never called.
    short = "x" * (MIN_EVENT_TEXT_CHARS - 1)
    assert handle_message(f"!schedule-event {short}", _ctx(session)) == USAGE_REPLY
    assert handle_message(f"schedule-event {short}", _ctx(session)) == USAGE_REPLY
    assert handle_message("!schedule-event    ", _ctx(session)) == USAGE_REPLY


def test_handle_message_schedule_text_at_the_limit_is_extracted(session):
    text = "x" * MIN_EVENT_TEXT_CHARS
    reply = handle_message(f"!schedule-event {text}", _ctx(session, _extractor(FULL)))
    assert reply is not None and reply.startswith(SAVED_REPLY)


# --- legacy plain commands ------------------------------------------------------------------------

def test_handle_message_plain_commands_still_work(session):
    reply = handle_message("list-events", _ctx(session))
    assert reply is not None
    assert reply.startswith("*OK, here are your scheduled events:*")

    saved = handle_message("schedule-event BBQ sat 1pm park", _ctx(session, _extractor(FULL)))
    assert saved is not None and saved.startswith(SAVED_REPLY)
