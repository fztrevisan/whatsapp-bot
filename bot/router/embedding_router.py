"""Plan B router: embed the message and compare it with example utterances per route.

Uses Ollama's embedding endpoint directly (no LlamaIndex dependency in Phase 2). nomic-embed-text
expects the `search_document:` prefix for the examples and `search_query:` for the message.
The route score is the best cosine similarity among that route's examples.
"""

from __future__ import annotations

import math
import threading
from typing import Protocol, Sequence
from urllib.parse import urlparse

import httpx

from .base import RouteResult, RouterError
from .routes import ALL_ROUTES, ROUTE_EXAMPLES, Route

DEFAULT_MODEL = "nomic-embed-text"
DEFAULT_HOST = "http://localhost:11434"
DEFAULT_TIMEOUT = 30.0
QUERY_PREFIX = "search_query: "
DOCUMENT_PREFIX = "search_document: "
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one vector per input text. Raise RouterError on failure."""
        ...


class OllamaEmbedder:
    """Minimal client for Ollama's POST /api/embed."""

    def __init__(self, model: str = DEFAULT_MODEL, host: str = DEFAULT_HOST,
                 timeout: float = DEFAULT_TIMEOUT, transport: httpx.BaseTransport | None = None):
        self.model = model
        host = host.rstrip("/")
        self.trust_env = urlparse(host).hostname not in _LOCAL_HOSTS
        self._http = httpx.Client(base_url=host, timeout=timeout, transport=transport,
                                  trust_env=self.trust_env)

    def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            resp = self._http.post("/api/embed", json={"model": self.model, "input": texts})
        except httpx.ConnectError as exc:
            raise RouterError(
                f"Can't reach Ollama at {self._http.base_url} (is `ollama serve` running?): {exc}"
            ) from exc
        except httpx.TimeoutException as exc:
            raise RouterError(f"Ollama at {self._http.base_url} timed out while embedding") from exc
        except httpx.HTTPError as exc:
            raise RouterError(f"Ollama embedding request failed: {type(exc).__name__}: {exc}") from exc

        if resp.status_code == 404:
            raise RouterError(f"Ollama model '{self.model}' not found. Run: ollama pull {self.model}")
        if resp.status_code >= 400:
            raise RouterError(f"Ollama returned {resp.status_code}: {resp.text[:200]}")
        try:
            embeddings = resp.json()["embeddings"]
        except (KeyError, TypeError, ValueError) as exc:
            raise RouterError("Ollama returned an invalid embedding response") from exc
        if not isinstance(embeddings, list) or len(embeddings) != len(texts):
            raise RouterError("Ollama returned the wrong number of embeddings")
        return embeddings


class EmbeddingRouter:
    name = "embedding"

    def __init__(self, embedder: Embedder | None = None, model: str = DEFAULT_MODEL,
                 host: str = DEFAULT_HOST, timeout: float = DEFAULT_TIMEOUT,
                 transport: httpx.BaseTransport | None = None,
                 examples: dict[Route, Sequence[str]] | None = None):
        self._embedder = embedder or OllamaEmbedder(model=model, host=host, timeout=timeout,
                                                    transport=transport)
        self.model = getattr(self._embedder, "model", model)
        self._examples = examples or ROUTE_EXAMPLES
        self._vectors: dict[Route, list[tuple[float, ...]]] | None = None
        self._dimension = 0
        self._lock = threading.Lock()

    def _load(self) -> None:
        """Embed the example utterances once, lazily, on the first classification."""
        with self._lock:
            if self._vectors is not None:
                return
            pairs = [
                (route, DOCUMENT_PREFIX + example)
                for route in ALL_ROUTES
                for example in self._examples.get(route, ())
            ]
            if not pairs:
                raise RouterError("The embedding router has no example utterances")
            embeddings = self._embedder.embed([text for _, text in pairs])
            if len(embeddings) != len(pairs):
                raise RouterError("The embedder returned the wrong number of example vectors")
            dimension = len(embeddings[0])
            if dimension == 0 or any(len(vector) != dimension for vector in embeddings):
                raise RouterError("The embedder returned inconsistent vector dimensions")
            vectors: dict[Route, list[tuple[float, ...]]] = {route: [] for route in ALL_ROUTES}
            for (route, _), vector in zip(pairs, embeddings):
                vectors[route].append(_normalise(vector))
            self._dimension = dimension
            self._vectors = vectors

    def classify(self, text: str) -> RouteResult:
        self._load()
        embeddings = self._embedder.embed([QUERY_PREFIX + text])
        if len(embeddings) != 1:
            raise RouterError("The embedder returned the wrong number of query vectors")
        query = _normalise(embeddings[0])
        if not query:
            raise RouterError("The embedder returned an empty query vector")
        if len(query) != self._dimension:
            raise RouterError(
                f"The embedder returned a {len(query)}-dimension query vector, "
                f"expected {self._dimension}"
            )

        assert self._vectors is not None
        scores: dict[Route, float] = {}
        for route in ALL_ROUTES:
            route_vectors = self._vectors.get(route) or []
            if route_vectors:
                scores[route] = _clamp(max(_dot(query, vector) for vector in route_vectors))
        if not scores:
            raise RouterError("The embedding router has no scores")
        route = max(ALL_ROUTES, key=lambda r: scores.get(r, -1.0))
        return RouteResult(route=route, confidence=scores[route], scores=scores)


def _normalise(vector: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(float(value) * float(value) for value in vector))
    if norm == 0:
        return tuple(0.0 for _ in vector)
    return tuple(float(value) / norm for value in vector)


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))
