"""Phase 2: router interface, Jev adapter, embedding router and thresholds."""

from __future__ import annotations

import json

import httpx
import pytest

from bot.router import Route, RouterError, get_router
from bot.router.embedding_router import EmbeddingRouter, OllamaEmbedder
from bot.router.jev_router import JevRouter, build_payload
from bot.router.routes import (
    DEFAULT_THRESHOLDS,
    is_actionable,
    parse_thresholds,
    thresholds_from_env,
)

CHOICE = {
    "model": "jevos-v5",
    "answers": {
        "intent": {
            "type": "choice",
            "choice": "doctors",
            "confidence": 0.82,
            "probabilities": {
                "schedule_event": 0.05,
                "taxi": 0.03,
                "doctors": 0.82,
                "housing": 0.04,
                "sports": 0.03,
                "ignore": 0.03,
            },
        }
    },
    "usage": {"input_tokens": 30, "output_tokens": 0},
}


# --- routes / thresholds --------------------------------------------------------------------------

def test_jev_payload_covers_every_route():
    payload = build_payload("hello")
    assert payload["model"] == "jevos-v5"
    assert payload["state"] == "hello"
    question = payload["questions"]["intent"]
    assert question["type"] == "choice"
    assert set(question["criteria"]) == {route.value for route in Route}
    assert all(question["criteria"].values())


def test_thresholds_defaults_and_overrides():
    assert parse_thresholds(None) == DEFAULT_THRESHOLDS
    assert parse_thresholds("  ") == DEFAULT_THRESHOLDS
    assert parse_thresholds('{"taxi": 0.7}')[Route.TAXI] == 0.7
    assert thresholds_from_env({"ROUTE_THRESHOLDS": '{"sports": 0.9}'})[Route.SPORTS] == 0.9

    for bad in ["not json", "[]", '{"nope": 0.5}', '{"taxi": 2}', '{"taxi": true}', '{"taxi": "x"}']:
        with pytest.raises(ValueError):
            parse_thresholds(bad)


def test_is_actionable():
    assert is_actionable(Route.TAXI, 0.60)
    assert not is_actionable(Route.TAXI, 0.59)
    assert not is_actionable(Route.IGNORE, 1.0)
    assert not is_actionable(Route.SCHEDULE_EVENT, 0.9, {Route.SCHEDULE_EVENT: 0.95})


# --- Jev router -----------------------------------------------------------------------------------

def test_jev_router_parses_choice_and_sends_auth():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/systemone"
        assert request.headers["authorization"] == "Bearer secret"
        body = json.loads(request.content)
        assert body["state"] == "need a dentist"
        assert body["questions"]["intent"]["type"] == "choice"
        return httpx.Response(200, json=CHOICE)

    router = JevRouter(api_key="secret", transport=httpx.MockTransport(handler))
    result = router.classify("need a dentist")
    assert result.route is Route.DOCTORS
    assert result.confidence == 0.82
    assert result.scores[Route.DOCTORS] == 0.82
    assert result.scores[Route.TAXI] == 0.03


def test_jev_router_uses_probability_when_confidence_is_missing():
    body = json.loads(json.dumps(CHOICE))
    del body["answers"]["intent"]["confidence"]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    result = JevRouter(transport=httpx.MockTransport(handler)).classify("need a dentist")
    assert result.confidence == 0.82


def test_jev_router_errors():
    def connect_error(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    with pytest.raises(RouterError, match="Can't reach Jev"):
        JevRouter(transport=httpx.MockTransport(connect_error)).classify("hi")

    def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    with pytest.raises(RouterError, match="500"):
        JevRouter(transport=httpx.MockTransport(server_error)).classify("hi")

    def malformed(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"answers": {}})

    with pytest.raises(RouterError, match="invalid response"):
        JevRouter(transport=httpx.MockTransport(malformed)).classify("hi")

    unknown = json.loads(json.dumps(CHOICE))
    unknown["answers"]["intent"]["choice"] = "weather"

    def unknown_choice(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=unknown)

    with pytest.raises(RouterError, match="unknown route"):
        JevRouter(transport=httpx.MockTransport(unknown_choice)).classify("hi")


def test_jev_router_ignores_proxies_only_for_localhost():
    assert JevRouter().trust_env is False
    assert JevRouter(url="http://jev.example.com").trust_env is True


# --- embedding router -----------------------------------------------------------------------------

class FakeEmbedder:
    model = "fake-embed"

    def __init__(self):
        self.calls: list[list[str]] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls.append(list(texts))
        vectors = []
        for text in texts:
            if "taxi" in text:
                vectors.append([1.0, 0.0])
            elif "dentist" in text:
                vectors.append([0.0, 1.0])
            else:
                vectors.append([1.0, 1.0])
        return vectors


EXAMPLES = {Route.TAXI: ("taxi",), Route.DOCTORS: ("dentist",), Route.IGNORE: ("hello",)}


def test_embedding_router_classifies_and_caches_examples():
    embedder = FakeEmbedder()
    router = EmbeddingRouter(embedder=embedder, examples=EXAMPLES)
    assert embedder.calls == []  # lazy

    result = router.classify("need a taxi")
    assert result.route is Route.TAXI
    assert result.confidence == pytest.approx(1.0)
    assert embedder.calls[0] == [
        "search_document: taxi",
        "search_document: dentist",
        "search_document: hello",
    ]
    assert embedder.calls[1] == ["search_query: need a taxi"]

    assert router.classify("hello there").route is Route.IGNORE
    assert len(embedder.calls) == 3  # examples are not re-embedded


def test_embedding_router_rejects_inconsistent_vectors():
    class Broken(FakeEmbedder):
        def embed(self, texts):
            return [[1.0, 0.0]]  # too few vectors

    router = EmbeddingRouter(embedder=Broken(), examples=EXAMPLES)
    with pytest.raises(RouterError, match="wrong number"):
        router.classify("hi")


def test_embedding_router_rejects_query_dimension_mismatch():
    class Mismatch(FakeEmbedder):
        def embed(self, texts):
            if any(text.startswith("search_query:") for text in texts):
                return [[1.0, 0.0, 0.0] for _ in texts]
            return super().embed(texts)

    router = EmbeddingRouter(embedder=Mismatch(), examples=EXAMPLES)
    with pytest.raises(RouterError, match="dimension"):
        router.classify("hi")


def test_embedding_router_propagates_errors():
    class Down:
        model = "down"

        def embed(self, texts):
            raise RouterError("embedder down")

    with pytest.raises(RouterError, match="embedder down"):
        EmbeddingRouter(embedder=Down(), examples=EXAMPLES).classify("hi")


def test_ollama_embedder_request_and_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/embed"
        assert json.loads(request.content) == {"model": "nomic-embed-text", "input": ["a", "b"]}
        return httpx.Response(200, json={"embeddings": [[1, 0], [0, 1]]})

    assert OllamaEmbedder(transport=httpx.MockTransport(handler)).embed(["a", "b"]) == [[1, 0], [0, 1]]

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="model not found")

    with pytest.raises(RouterError, match="ollama pull"):
        OllamaEmbedder(transport=httpx.MockTransport(missing)).embed(["a"])


# --- factory --------------------------------------------------------------------------------------

def test_get_router():
    assert isinstance(get_router("jev", env={}), JevRouter)
    assert isinstance(get_router(env={"ROUTER": "jev", "JEV_URL": "http://127.0.0.1:9999"}), JevRouter)

    embedding = get_router(env={"ROUTER": "embedding", "EMBED_MODEL": "custom-embed"})
    assert isinstance(embedding, EmbeddingRouter)
    assert embedding.model == "custom-embed"

    with pytest.raises(RouterError, match="Unknown ROUTER"):
        get_router("nope", env={})
