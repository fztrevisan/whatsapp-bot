"""Router factory. Pick one with ROUTER=jev or ROUTER=embedding."""

from __future__ import annotations

import os
from typing import Any

from .base import RouteResult, Router, RouterError
from .embedding_router import EmbeddingRouter
from .jev_router import JevRouter
from .routes import ALL_ROUTES, DEFAULT_THRESHOLDS, KB_ROUTES, ROUTE_DESCRIPTIONS, ROUTE_EXAMPLES, Route

__all__ = [
    "ALL_ROUTES",
    "DEFAULT_THRESHOLDS",
    "KB_ROUTES",
    "ROUTE_DESCRIPTIONS",
    "ROUTE_EXAMPLES",
    "Route",
    "RouteResult",
    "Router",
    "RouterError",
    "ROUTERS",
    "get_router",
]

ROUTERS = ("jev", "embedding")


def get_router(name: str | None = None, env: dict[str, str] | None = None, **kwargs: Any) -> Router:
    """Build the configured router. `env` defaults to os.environ; kwargs go to the router."""
    env = dict(os.environ) if env is None else env
    name = (name or env.get("ROUTER") or "jev").strip().lower()
    if name == "jev":
        return JevRouter(
            url=env.get("JEV_URL") or "http://127.0.0.1:8017",
            api_key=env.get("JEV_API_KEY") or None,
            **kwargs,
        )
    if name == "embedding":
        return EmbeddingRouter(
            model=env.get("EMBED_MODEL") or "nomic-embed-text",
            host=env.get("OLLAMA_HOST") or "http://localhost:11434",
            **kwargs,
        )
    raise RouterError(f"Unknown ROUTER '{name}'. Use one of: {', '.join(ROUTERS)}")
