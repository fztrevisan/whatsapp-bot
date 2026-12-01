"""Adapter for a local jevos-v5 server (TypeSafe Jev wire format).

Jev answers one `choice` question about the message. Its `criteria` map holds one option per
route, and the response returns the chosen option, a confidence and a probability per route.

The server is local, so HTTP(S)_PROXY settings are ignored for localhost URLs.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from .base import RouteResult, RouterError
from .routes import ROUTE_DESCRIPTIONS, Route

DEFAULT_URL = "http://127.0.0.1:8017"
DEFAULT_MODEL = "jevos-v5"
DEFAULT_TIMEOUT = 10.0
QUESTION_ID = "intent"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


def build_payload(text: str, model: str = DEFAULT_MODEL) -> dict[str, Any]:
    """The System One request: one choice question with a criterion per route."""
    return {
        "model": model,
        "state": text,
        "questions": {
            QUESTION_ID: {
                "type": "choice",
                "instructions": "Which category best describes this WhatsApp group message?",
                "criteria": {route.value: ROUTE_DESCRIPTIONS[route] for route in Route},
            }
        },
    }


class JevRouter:
    name = "jev"

    def __init__(self, url: str = DEFAULT_URL, api_key: str | None = None, model: str = DEFAULT_MODEL,
                 timeout: float = DEFAULT_TIMEOUT, transport: httpx.BaseTransport | None = None):
        self.url = url.rstrip("/")
        self.model = model
        self.trust_env = urlparse(self.url).hostname not in _LOCAL_HOSTS
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.Client(
            base_url=self.url,
            timeout=timeout,
            transport=transport,
            trust_env=self.trust_env,
            headers=headers,
        )

    def classify(self, text: str) -> RouteResult:
        try:
            resp = self._http.post("/v1/systemone", json=build_payload(text, self.model))
        except httpx.ConnectError as exc:
            raise RouterError(f"Can't reach Jev at {self.url} (is `jev serve` running?): {exc}") from exc
        except httpx.TimeoutException as exc:
            raise RouterError(f"Jev at {self.url} timed out") from exc
        except httpx.HTTPError as exc:
            raise RouterError(f"Jev request failed: {type(exc).__name__}: {exc}") from exc

        if resp.status_code in {401, 403}:
            raise RouterError("Jev rejected the request: check JEV_API_KEY")
        if resp.status_code >= 400:
            raise RouterError(f"Jev returned {resp.status_code}: {resp.text[:200]}")

        try:
            answer = resp.json()["answers"][QUESTION_ID]
            choice = answer["choice"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RouterError("Jev returned an invalid response") from exc

        try:
            route = Route(choice)
        except ValueError as exc:
            raise RouterError(f"Jev chose an unknown route '{choice}'") from exc

        raw_scores = answer.get("probabilities") or {}
        scores: dict[Route, float] = {}
        if isinstance(raw_scores, dict):
            for key, value in raw_scores.items():
                try:
                    scores[Route(key)] = _clamp(float(value))
                except (TypeError, ValueError):
                    continue

        raw_confidence = answer.get("confidence")
        if isinstance(raw_confidence, (int, float)) and not isinstance(raw_confidence, bool):
            confidence = _clamp(float(raw_confidence))
        else:
            confidence = scores.get(route, 0.0)
        return RouteResult(route=route, confidence=confidence, scores=scores)


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
