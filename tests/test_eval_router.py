"""Phase 2: the eval fixture and the metrics in scripts/eval_router.py."""

from __future__ import annotations

import pytest

from bot.router import ROUTE_EXAMPLES, Route, RouterError, RouteResult
from scripts.eval_router import (
    DEFAULT_FILE,
    Case,
    evaluate,
    format_report,
    load_cases,
    percentile,
)


class FakeRouter:
    name = "fake"
    model = "fake-1"

    def __init__(self, mapping):
        self.mapping = mapping

    def classify(self, text: str) -> RouteResult:
        value = self.mapping[text]
        if isinstance(value, Exception):
            raise value
        route, confidence = value
        return RouteResult(route=route, confidence=confidence, scores={route: confidence})


def test_eval_fixture_is_well_formed():
    cases = load_cases(DEFAULT_FILE)
    assert len(cases) >= 60
    assert {case.route for case in cases} == set(Route)
    assert len({case.text for case in cases}) == len(cases)
    assert any(case.ambiguous for case in cases)
    assert all(case.text.strip() for case in cases)


def test_embedding_examples_do_not_leak_eval_cases():
    eval_texts = {case.text.casefold() for case in load_cases(DEFAULT_FILE)}
    for route, examples in ROUTE_EXAMPLES.items():
        assert examples, f"{route} has no example utterances"
        for example in examples:
            assert example.casefold() not in eval_texts, f"leaked eval case: {example!r}"


def test_load_cases_rejects_bad_lines(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text('{"text": "hi", "route": "weather"}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(bad)

    empty = tmp_path / "empty.jsonl"
    empty.write_text('{"text": "   ", "route": "taxi"}\n', encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(empty)


def test_percentile():
    assert percentile([], 50) == 0.0
    assert percentile([5], 95) == 5.0
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([1, 2, 3, 4], 95) == pytest.approx(3.85)


def test_report_metrics():
    cases = [
        Case("a", Route.TAXI),
        Case("b", Route.TAXI),
        Case("c", Route.DOCTORS),
        Case("d", Route.IGNORE),
    ]
    router = FakeRouter({
        "a": (Route.TAXI, 0.9),
        "b": (Route.DOCTORS, 0.8),
        "c": (Route.DOCTORS, 0.7),
        "d": (Route.IGNORE, 1.0),
    })
    report = evaluate(router, cases)
    assert report.accuracy == 0.75
    assert report.would_act == 3  # ignore never acts, even at 1.0

    metrics = report.per_route()
    assert metrics[Route.TAXI]["precision"] == 1.0
    assert metrics[Route.TAXI]["recall"] == 0.5
    assert metrics[Route.DOCTORS]["precision"] == 0.5
    assert metrics[Route.DOCTORS]["recall"] == 1.0
    assert metrics[Route.IGNORE]["precision"] == 1.0

    confusion = report.confusion()
    assert confusion[(Route.TAXI, Route.TAXI)] == 1
    assert confusion[(Route.TAXI, Route.DOCTORS)] == 1

    text = format_report(report)
    assert "Accuracy: 75.0%" in text
    assert "Confusion (rows = expected" in text

    data = report.to_dict()
    assert data["router"] == "fake"
    assert data["accuracy"] == 0.75
    assert data["confusion"]["taxi->doctors"] == 1


def test_report_counts_errors():
    report = evaluate(FakeRouter({"a": RouterError("down")}), [Case("a", Route.TAXI)])
    assert len(report.errors) == 1
    assert report.accuracy is None
    text = format_report(report)
    assert "errors: 1" in text
    assert "down" in text


def test_report_separates_wrong_and_missed_actions():
    cases = [
        Case("a", Route.TAXI),     # wrong route, acts
        Case("b", Route.DOCTORS),  # right route, below threshold
        Case("c", Route.IGNORE),   # chat routed to a knowledge route, acts
    ]
    router = FakeRouter({
        "a": (Route.DOCTORS, 0.9),
        "b": (Route.DOCTORS, 0.5),
        "c": (Route.SPORTS, 0.9),
    })
    report = evaluate(router, cases)

    assert [p.case.text for p in report.wrong_actions] == ["a", "c"]
    assert [p.case.text for p in report.missed_actions] == ["a", "b"]
    assert report.would_act == 2

    text = format_report(report)
    assert "wrong actions: 2" in text
    assert "missed actions: 2" in text
    assert "Wrong actions (first 5):" in text
    assert "Missed actions (first 5):" in text

    data = report.to_dict()
    assert data["wrong_actions"]["count"] == 2
    assert data["missed_actions"]["count"] == 2


def test_report_uses_custom_thresholds():
    router = FakeRouter({"a": (Route.TAXI, 0.5)})
    cases = [Case("a", Route.TAXI)]

    default = evaluate(router, cases)
    assert default.would_act == 0
    assert len(default.missed_actions) == 1

    custom = evaluate(router, cases, {Route.TAXI: 0.4})
    assert custom.would_act == 1
    assert custom.missed_actions == []
    assert custom.to_dict()["thresholds"]["taxi"] == 0.4
