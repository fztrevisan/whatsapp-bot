"""Evaluate the intent routers against the labelled set in tests/data/router_eval.jsonl.

Usage:
    uv run python -m scripts.eval_router                 # both routers
    uv run python -m scripts.eval_router --router jev
    uv run python -m scripts.eval_router --router embedding
    uv run python -m scripts.eval_router --json

Each JSONL line is {"text": "...", "route": "...", "note": "...", "ambiguous": true}.
The set is synthetic; no WhatsApp content is used.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from bot.config import Settings
from bot.router import ALL_ROUTES, Route, Router, RouterError, get_router
from bot.router.routes import DEFAULT_THRESHOLDS, is_actionable, thresholds_from_env

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "tests" / "data" / "router_eval.jsonl"
SHORT = {
    Route.SCHEDULE_EVENT: "sched",
    Route.TAXI: "taxi",
    Route.DOCTORS: "docs",
    Route.HOUSING: "hous",
    Route.SPORTS: "spor",
    Route.IGNORE: "ign",
}


@dataclass(frozen=True)
class Case:
    text: str
    route: Route
    note: str = ""
    ambiguous: bool = False


@dataclass
class Prediction:
    case: Case
    route: Route | None
    confidence: float
    latency_ms: float
    error: str = ""


@dataclass
class Report:
    name: str
    predictions: list[Prediction]
    model: str = ""
    thresholds: dict[Route, float] = field(default_factory=lambda: dict(DEFAULT_THRESHOLDS))

    @property
    def evaluated(self) -> list[Prediction]:
        return [p for p in self.predictions if p.route is not None]

    @property
    def errors(self) -> list[Prediction]:
        return [p for p in self.predictions if p.route is None]

    @property
    def accuracy(self) -> float | None:
        if not self.evaluated:
            return None
        return sum(1 for p in self.evaluated if p.route is p.case.route) / len(self.evaluated)

    @property
    def median_ms(self) -> float:
        return percentile([p.latency_ms for p in self.evaluated], 50)

    @property
    def p95_ms(self) -> float:
        return percentile([p.latency_ms for p in self.evaluated], 95)

    @property
    def would_act(self) -> int:
        return sum(1 for p in self.evaluated if is_actionable(p.route, p.confidence, self.thresholds))

    @property
    def wrong_actions(self) -> list[Prediction]:
        """Predictions the pipeline would act on, but with the wrong route.

        These are the expensive mistakes: the bot would post an unrequested reply in the group.
        """
        return [
            p for p in self.evaluated
            if p.route is not None and p.route is not p.case.route
            and is_actionable(p.route, p.confidence, self.thresholds)
        ]

    @property
    def missed_actions(self) -> list[Prediction]:
        """Messages that should have been acted on, but wouldn't be (wrong route or low confidence)."""
        return [
            p for p in self.evaluated
            if p.case.route is not Route.IGNORE
            and not (p.route is p.case.route and is_actionable(p.route, p.confidence, self.thresholds))
        ]

    def per_route(self) -> dict[Route, dict[str, float | None]]:
        metrics: dict[Route, dict[str, float | None]] = {}
        for route in ALL_ROUTES:
            tp = sum(1 for p in self.evaluated if p.case.route is route and p.route is route)
            fp = sum(1 for p in self.evaluated if p.case.route is not route and p.route is route)
            fn = sum(1 for p in self.evaluated if p.case.route is route and p.route is not route)
            precision = tp / (tp + fp) if tp + fp else None
            recall = tp / (tp + fn) if tp + fn else None
            f1 = (2 * precision * recall / (precision + recall)
                  if precision is not None and recall is not None and precision + recall else None)
            metrics[route] = {"precision": precision, "recall": recall, "f1": f1, "support": tp + fn}
        return metrics

    def confusion(self) -> dict[tuple[Route, Route], int]:
        counts: dict[tuple[Route, Route], int] = {}
        for p in self.evaluated:
            assert p.route is not None
            counts[(p.case.route, p.route)] = counts.get((p.case.route, p.route), 0) + 1
        return counts

    def to_dict(self) -> dict:
        return {
            "router": self.name,
            "model": self.model,
            "cases": len(self.predictions),
            "evaluated": len(self.evaluated),
            "errors": len(self.errors),
            "accuracy": self.accuracy,
            "would_act": self.would_act,
            "thresholds": {route.value: value for route, value in self.thresholds.items()},
            "wrong_actions": {
                "count": len(self.wrong_actions),
                "details": [
                    {"text": p.case.text, "expected": p.case.route.value,
                     "predicted": p.route.value if p.route else None, "confidence": p.confidence}
                    for p in self.wrong_actions
                ],
            },
            "missed_actions": {
                "count": len(self.missed_actions),
                "details": [
                    {"text": p.case.text, "expected": p.case.route.value,
                     "predicted": p.route.value if p.route else None, "confidence": p.confidence}
                    for p in self.missed_actions
                ],
            },
            "latency_ms": {"median": self.median_ms, "p95": self.p95_ms},
            "per_route": {
                route.value: {
                    **metrics,
                    "support": int(metrics["support"]),
                }
                for route, metrics in self.per_route().items()
            },
            "confusion": {
                f"{expected.value}->{predicted.value}": count
                for (expected, predicted), count in self.confusion().items()
            },
            "error_details": [{"text": p.case.text, "error": p.error} for p in self.errors],
        }


def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            data = json.loads(line)
            text = data["text"].strip()
            route = Route(data["route"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ValueError(f"{path}:{lineno}: needs a non-empty text and a valid route") from exc
        if not text:
            raise ValueError(f"{path}:{lineno}: text is empty")
        cases.append(Case(text=text, route=route, note=data.get("note", ""),
                          ambiguous=bool(data.get("ambiguous", False))))
    return cases


def evaluate(router: Router, cases: list[Case], thresholds: dict[Route, float] | None = None) -> Report:
    predictions: list[Prediction] = []
    for case in cases:
        started = time.perf_counter()
        try:
            result = router.classify(case.text)
        except RouterError as exc:
            predictions.append(Prediction(case, None, 0.0, (time.perf_counter() - started) * 1000, str(exc)))
        else:
            predictions.append(Prediction(case, result.route, result.confidence,
                                          (time.perf_counter() - started) * 1000))
    return Report(router.name, predictions, getattr(router, "model", ""),
                  dict(DEFAULT_THRESHOLDS) if thresholds is None else dict(thresholds))


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * p / 100
    lower, upper = math.floor(rank), math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (rank - lower)


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def format_report(report: Report) -> str:
    total = len(report.predictions)
    correct = sum(1 for p in report.evaluated if p.route is p.case.route)
    lines = [
        f"=== {report.name} ===" + (f"  (model: {report.model})" if report.model else ""),
        f"Cases: {total} | evaluated: {len(report.evaluated)} | errors: {len(report.errors)}",
        f"Accuracy: {_pct(report.accuracy)}  ({correct}/{len(report.evaluated)})",
        f"Latency: median {report.median_ms:.1f} ms, p95 {report.p95_ms:.1f} ms",
        f"Would act: {report.would_act} | silent: {len(report.evaluated) - report.would_act} | "
        f"wrong actions: {len(report.wrong_actions)} | missed actions: {len(report.missed_actions)}",
        "",
        f"{'route':<15} {'precision':>9} {'recall':>7} {'f1':>7} {'support':>8}",
    ]
    for route, metrics in report.per_route().items():
        lines.append(
            f"{route.value:<15} {_pct(metrics['precision']):>9} {_pct(metrics['recall']):>7} "
            f"{_pct(metrics['f1']):>7} {int(metrics['support']):>8}"
        )

    lines.extend(["", "Confusion (rows = expected, columns = predicted):"])
    header = " " * 17 + "".join(f"{SHORT[r]:>7}" for r in ALL_ROUTES)
    lines.append(header)
    confusion = report.confusion()
    for expected in ALL_ROUTES:
        row = "".join(f"{confusion.get((expected, predicted), 0):>7}" for predicted in ALL_ROUTES)
        lines.append(f"{expected.value:<17}{row}")

    if report.errors:
        lines.extend(["", "Errors (first 3):"])
        for prediction in report.errors[:3]:
            lines.append(f"  {prediction.case.text!r}: {prediction.error}")

    if report.wrong_actions:
        lines.extend(["", "Wrong actions (first 5):"])
        for prediction in report.wrong_actions[:5]:
            assert prediction.route is not None
            lines.append(
                f"  {prediction.case.text!r}: expected {prediction.case.route.value}, "
                f"acted on {prediction.route.value} @ {prediction.confidence:.2f}"
            )
    if report.missed_actions:
        lines.extend(["", "Missed actions (first 5):"])
        for prediction in report.missed_actions[:5]:
            predicted = prediction.route.value if prediction.route else "error"
            lines.append(
                f"  {prediction.case.text!r}: expected {prediction.case.route.value}, "
                f"got {predicted} @ {prediction.confidence:.2f}"
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate the intent routers")
    parser.add_argument("--router", choices=("jev", "embedding", "both"), default="both")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    parser.add_argument("--json", action="store_true", help="print machine-readable results")
    args = parser.parse_args()

    Settings.from_env()  # loads .env into os.environ
    thresholds = thresholds_from_env()
    cases = load_cases(args.file)
    if not cases:
        sys.exit(f"No cases in {args.file}")

    names = ["jev", "embedding"] if args.router == "both" else [args.router]
    reports: list[Report] = []
    failed: list[str] = []
    for name in names:
        router = get_router(name)
        try:
            router.classify("warm up")
        except RouterError as exc:
            print(f"{name}: unavailable ({exc})", file=sys.stderr)
            failed.append(name)
            continue
        reports.append(evaluate(router, cases, thresholds))

    if args.json:
        print(json.dumps([report.to_dict() for report in reports], indent=2))
    else:
        for i, report in enumerate(reports):
            if i:
                print()
            print(format_report(report))

    if failed or not reports:
        sys.exit(1)


if __name__ == "__main__":
    main()
