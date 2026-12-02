"""Run the hand-scored synthetic cases through the same analysis and router as review."""

import csv
from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Literal, Protocol

from .analysis import analyze
from .observation import HistoryUnavailable
from .report import Answer, Evidence, Router, select_rows


class EvaluationObserver(Protocol):
    def invoke(self, evidence: tuple[Evidence, ...], case_id: str) -> Answer: ...

    def finish(self, status: Literal["ok", "error"], passed: bool) -> dict | None: ...


def evidence_for(path, min_learners, limit):
    # Preserve the SQL top-k selection but withhold its answer ordering from the adapter.
    rows = sorted(analyze(path, min_learners, limit), key=lambda row: row["problem_id"])
    return tuple(Evidence.project(row) for row in rows)


@contextmanager
def _input_subset(fixture, orders):
    if orders is None:
        yield fixture
        return
    wanted = set(orders)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "case.csv"
        with fixture.open(newline="", encoding="utf-8") as source, path.open(
            "w", newline="", encoding="utf-8"
        ) as destination:
            reader = csv.DictReader(source)
            writer = csv.DictWriter(destination, fieldnames=reader.fieldnames)
            writer.writeheader()
            writer.writerows(row for row in reader if int(row["order_id"]) in wanted)
        yield path


def evaluate(fixture: Path, cases: list, router: Router, *,
             observer: EvaluationObserver | None = None) -> dict:
    results = []
    total_cost = Decimal(0)
    total_retries = 0
    costs_known = retries_known = True
    for case in cases:
        start = perf_counter()
        answer: Answer | None = None
        observed_invocation = False
        status: Literal["ok", "error"] = "error"
        passed = False
        try:
            with _input_subset(fixture, case.get("orders")) as path:
                # Exclude synthetic fixture preparation from successful-path latency.
                start = perf_counter()
                evidence = evidence_for(path, case["min_learners"], case["limit"])
                if observer is None:
                    answer = router(evidence).answer(evidence)
                else:
                    observed_invocation = True
                    answer = observer.invoke(evidence, case["id"])
                rows = select_rows(evidence, answer)
                status = "ok"
                passed = rows == case["expected"]
        except HistoryUnavailable:
            raise
        except Exception:
            # Both input and provider failures count against overall accuracy.
            passed = False
        elapsed_ms = (perf_counter() - start) * 1000
        model_run = observer.finish(status, passed) if observed_invocation else None
        cost = getattr(answer, "cost_usd", None)
        retries = getattr(answer, "retries", None)
        if cost is None:
            costs_known = False
        else:
            total_cost += cost
        if retries is None:
            retries_known = False
        else:
            total_retries += retries
        result = dict(id=case["id"], passed=passed, latency_ms=round(elapsed_ms, 3),
                      cost_usd=float(cost) if cost is not None else None, retries=retries)
        if model_run is not None:
            result["model_run"] = model_run
        results.append(result)
    correct = sum(result["passed"] for result in results)
    return dict(cases=results, correct=correct, total=len(results),
                accuracy=correct / len(results) if results else None,
                total_cost_usd=float(total_cost) if costs_known else None,
                cost_per_correct_usd=float(total_cost / correct) if costs_known and correct else None,
                mean_latency_ms=mean(r["latency_ms"] for r in results) if results else None,
                retries=total_retries if retries_known else None)


def bundled_evaluation(router: Router, *, observer: EvaluationObserver | None = None) -> dict:
    root = Path(__file__).resolve().parents[1]
    cases = json.loads((root / "eval" / "cases.json").read_text(encoding="utf-8"))
    return evaluate(root / "fixtures" / "synthetic.csv", cases, router, observer=observer)
