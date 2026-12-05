"""The one interface every intent router implements.

A router answers one question: which route does this message belong to, and how sure is it?
The pipeline (Phase 5) uses the route and confidence to decide whether to act or stay silent.
Swapping Jev for the embedding router never touches the rest of the bot.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Protocol

from .routes import Route


class RouterError(RuntimeError):
    """The router couldn't be reached or returned something unusable."""


@dataclass(frozen=True)
class RouteResult:
    """One routing decision.

    `scores` holds the per-route score when the router provides it (Jev probabilities,
    embedding cosine similarities). `confidence` is the score for the chosen route.
    """

    route: Route
    confidence: float
    scores: Mapping[Route, float] = field(default_factory=dict)


class Router(Protocol):
    name: str  # router id, e.g. "jev"

    def classify(self, text: str) -> RouteResult:
        """Return the route for `text`. Raise RouterError on failure."""
        ...
