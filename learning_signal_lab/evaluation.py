"""Run the hand-scored synthetic cases through the same analysis and router as review."""

import csv
from contextlib import contextmanager
from decimal import Decimal
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
from time import perf_counter

from .analysis import analyze
from .report import Answer, Evidence, Router, select_rows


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


def evaluate(fixture: Path, cases: list, router: Router) -> dict:
    results = []
    total_cost = Decimal(0)
    total_retries = 0
    costs_known = retries_known = True
    for case in cases:
        with _input_subset(fixture, case.get("orders")) as path:
            start = perf_counter()
            answer: Answer | None = None
            try:
                evidence = evidence_for(path, case["min_learners"], case["limit"])
                answer = router(evidence).answer(evidence)
                passed = select_rows(evidence, answer) == case["expected"]
            except Exception:
                # A failed request counts toward the denominator. Its usage may be unknown.
                passed = False
            elapsed_ms = (perf_counter() - start) * 1000
        cost = answer.cost_usd if answer else None
        retries = answer.retries if answer else None
        if cost is None:
            costs_known = False
        else:
            total_cost += cost
        if retries is None:
            retries_known = False
        else:
            total_retries += retries
        results.append(dict(id=case["id"], passed=passed, latency_ms=round(elapsed_ms, 3),
                            cost_usd=float(cost) if cost is not None else None, retries=retries))
    correct = sum(result["passed"] for result in results)
    return dict(cases=results, correct=correct, total=len(results),
                accuracy=correct / len(results) if results else None,
                total_cost_usd=float(total_cost) if costs_known else None,
                cost_per_correct_usd=float(total_cost / correct) if costs_known and correct else None,
                mean_latency_ms=mean(r["latency_ms"] for r in results) if results else None,
                retries=total_retries if retries_known else None)


def bundled_evaluation(router: Router) -> dict:
    root = Path(__file__).resolve().parents[1]
    cases = json.loads((root / "eval" / "cases.json").read_text(encoding="utf-8"))
    return evaluate(root / "fixtures" / "synthetic.csv", cases, router)
