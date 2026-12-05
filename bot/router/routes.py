"""Routes, per-route thresholds, Jev criteria and example utterances.

Keep this file free of I/O: both routers and the eval script import it.
"""

from __future__ import annotations

import json
import os
from enum import StrEnum


class Route(StrEnum):
    SCHEDULE_EVENT = "schedule_event"
    TAXI = "taxi"
    DOCTORS = "doctors"
    HOUSING = "housing"
    SPORTS = "sports"
    IGNORE = "ignore"


KB_ROUTES: tuple[Route, ...] = (Route.TAXI, Route.DOCTORS, Route.HOUSING, Route.SPORTS)
ALL_ROUTES: tuple[Route, ...] = (Route.SCHEDULE_EVENT, *KB_ROUTES, Route.IGNORE)

# Minimum confidence before the pipeline acts on a route. `ignore` never acts, so its 1.0
# means "a routed ignore is never treated as actionable".
DEFAULT_THRESHOLDS: dict[Route, float] = {
    Route.SCHEDULE_EVENT: 0.85,
    Route.TAXI: 0.60,
    Route.DOCTORS: 0.60,
    Route.HOUSING: 0.60,
    Route.SPORTS: 0.60,
    Route.IGNORE: 1.00,
}

# Natural-language descriptions used as Jev `choice` criteria. Keep them short: jevos-v5 reads
# the whole payload on every request, so long criteria roughly double the latency without
# improving accuracy (see docs/jev-notes.md). The wording still matters: the event route needs
# "specific ... with a date, time or place" so reminders and passing mentions don't qualify.
ROUTE_DESCRIPTIONS: dict[Route, str] = {
    Route.SCHEDULE_EVENT: "Proposes or announces a specific event with a date, time or place.",
    Route.TAXI: "Asks about taxis, cabs, ride apps or airport transfers.",
    Route.DOCTORS: "Asks about doctors, dentists, clinics or health services.",
    Route.HOUSING: "Asks about apartments, rooms, rent, leases or landlords.",
    Route.SPORTS: "Asks about sports, gyms, teams, matches or training.",
    Route.IGNORE: "Chat, greetings, reminders, complaints or anything else.",
}

# Example utterances for the embedding router. Keep them separate from the eval set so the
# eval measures generalisation rather than memorisation: no text here may appear in
# tests/data/router_eval.jsonl, and avoid close paraphrases of its cases.
ROUTE_EXAMPLES: dict[Route, tuple[str, ...]] = {
    Route.SCHEDULE_EVENT: (
        "Potluck at ours on Saturday evening",
        "Team offsite on the 12th, 9am at the office",
        "Concert on the 30th, who's in?",
        "Sunset drinks at the rooftop bar on Friday",
        "Sunday roast at the pub, 1pm",
        "Beach cleanup meetup Sunday 9am",
        "Book club at the library Thursday 7pm",
        "Ski trip in January, deposit due Friday",
        "Farewell lunch for Tom on Tuesday at 12:30",
        "Neighbourhood BBQ on the 5th from 4pm",
    ),
    Route.TAXI: (
        "Need a lift to the train station at dawn",
        "Does this city have metered cabs?",
        "Airport pickup options?",
        "Can I hail a cab on the street?",
        "Is there a flat fare to the centre?",
        "Do I need cash for the driver?",
        "Any cab company that takes dogs?",
        "Late-night ride options?",
        "Is the meter reliable here?",
        "Who do I call for a ride at 4am?",
    ),
    Route.DOCTORS: (
        "Know a GP taking new patients?",
        "Where's the nearest urgent care?",
        "Recommend an orthodontist?",
        "Is there a clinic that does X-rays?",
        "Any paediatric clinic open late?",
        "Need a referral for a specialist?",
        "Who's a good ophthalmologist?",
        "Is there a pharmacy open 24h?",
        "Recommend a cardiologist?",
        "Walk-in vaccination clinic?",
    ),
    Route.HOUSING: (
        "Is the rental market tight right now?",
        "Any leads on a studio near the centre?",
        "What's a fair price for a two-bed?",
        "Do I need a guarantor to rent?",
        "Any furnished places available?",
        "Who handles the building's maintenance?",
        "Is it normal to pay a deposit upfront?",
        "Any short-term lets around?",
        "How long does a lease usually run?",
        "Are pets allowed in most buildings?",
    ),
    Route.SPORTS: (
        "Is there a five-a-side pitch nearby?",
        "Anyone know a good personal trainer?",
        "Where's the nearest swimming pool?",
        "Do they run beginner classes?",
        "Is the local team any good?",
        "Any pickup basketball games?",
        "Where can I rent a bike?",
        "Is there a martial arts school?",
        "How much is a day pass at the gym?",
        "Anyone play padel?",
    ),
    Route.IGNORE: (
        "lol",
        "Fair enough",
        "Anyone else having trouble with the wifi?",
        "Stuck in traffic, start without me",
        "What did I miss?",
        "Can you resend that file?",
        "Traffic is terrible today",
        "My flight got delayed",
        "Let's catch up soon",
        "The new logo looks sharp",
    ),
}


def parse_thresholds(raw: str | None) -> dict[Route, float]:
    """Start from the defaults and apply a JSON object such as {"taxi": 0.7}."""
    thresholds = dict(DEFAULT_THRESHOLDS)
    if not raw or not raw.strip():
        return thresholds
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"ROUTE_THRESHOLDS must be valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("ROUTE_THRESHOLDS must be a JSON object")
    for key, value in data.items():
        try:
            route = Route(key)
        except ValueError as exc:
            raise ValueError(f"ROUTE_THRESHOLDS has an unknown route '{key}'") from exc
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1:
            raise ValueError(f"ROUTE_THRESHOLDS['{key}'] must be a number between 0 and 1")
        thresholds[route] = float(value)
    return thresholds


def thresholds_from_env(env: dict[str, str] | None = None) -> dict[Route, float]:
    env = os.environ if env is None else env
    return parse_thresholds(env.get("ROUTE_THRESHOLDS"))


def is_actionable(route: Route, confidence: float, thresholds: dict[Route, float] | None = None) -> bool:
    """Would the pipeline act on this route at this confidence?"""
    if route is Route.IGNORE:
        return False
    thresholds = thresholds or DEFAULT_THRESHOLDS
    return confidence >= thresholds.get(route, 1.0)
