"""Track a model invocation without retaining its input or output."""

from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from .history import append_run, finish_run


class HistoryUnavailable(ValueError):
    """The invocation could not be recorded; no model request was issued."""


class ModelObserver:
    def __init__(self, db, route, command, selector):
        self.db = db
        self.route = route
        self.command = command
        self.selector = selector
        self.record = None

    def invoke(self, evidence, case_id=None):
        self.record = None
        adapter = self.selector(evidence)
        record = dict(run_id=str(uuid4()), started_at=datetime.now(timezone.utc).isoformat(),
                      command=self.command, case_id=case_id, route=self.route,
                      backend=adapter.backend, requested_model=adapter.model_id,
                      reported_model=None, model_source=None, status="running", passed=None,
                      latency_ms=None, retries=None, cost_usd=None)
        # Commit the selected route before invoking a potentially billable backend.
        try:
            append_run(self.db, record)
        except ValueError as error:
            raise HistoryUnavailable(str(error)) from error
        self.record = record
        self.started = perf_counter()
        answer = adapter.answer(evidence)
        self.record.update(reported_model=answer.reported_model, model_source=answer.model_source,
                           retries=answer.retries,
                           cost_usd=float(answer.cost_usd) if answer.cost_usd is not None else None)
        return answer

    def finish(self, status, passed=None):
        if self.record is None:
            return None
        record = {**self.record, "latency_ms": round((perf_counter() - self.started) * 1000, 3),
                  "status": status, "passed": passed}
        finish_run(self.db, record)
        self.record = None
        return record
