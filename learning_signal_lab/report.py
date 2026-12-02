"""The only data types exposed to an answer adapter or route selector."""

from dataclasses import asdict, dataclass, fields
from decimal import Decimal
from fractions import Fraction
import json
from typing import Callable, Protocol


@dataclass(frozen=True)
class Evidence:
    problem_id: int
    hinted: int
    observed: int
    missing: int
    unaided: int
    incorrect: int
    other: int
    observed_learners: int

    def __post_init__(self):
        if any(type(v) is not int or v < 0 for v in asdict(self).values()):
            raise ValueError("invalid aggregate count")
        if (self.observed_learners < 5 or self.observed_learners > self.observed
                or self.hinted != self.observed + self.missing
                or self.observed != self.unaided + self.incorrect + self.other):
            raise ValueError("aggregate outside release contract")

    @classmethod
    def project(cls, row):
        return cls(**{field.name: row[field.name] for field in fields(cls)})


@dataclass(frozen=True)
class Answer:
    """Adapters select problem IDs. Displayed counts always come from the tool."""

    problem_ids: tuple[int, ...]
    cost_usd: Decimal | None
    retries: int | None = 0
    valid: bool = True


class Adapter(Protocol):
    def answer(self, evidence: tuple[Evidence, ...]) -> Answer: ...


# A future Switchyard selector has exactly the same input and output contract.
Router = Callable[[tuple[Evidence, ...]], Adapter]


class Stub:
    def answer(self, evidence):
        ordered = sorted(evidence, key=lambda r: (
            Fraction(r.unaided, r.observed), -r.observed, r.problem_id
        ))
        return Answer(tuple(row.problem_id for row in ordered), Decimal(0))


def fixed(adapter: Adapter) -> Router:
    return lambda evidence: adapter


def by_result_size(small: Adapter, large: Adapter, cutoff: int) -> Router:
    if type(cutoff) is not int or cutoff < 0:
        raise ValueError("invalid routing cutoff")
    return lambda evidence: small if len(evidence) <= cutoff else large


class BedrockErgo:
    """Optional injected Converse client. No client construction or credential lookup."""

    model_id = "global.amazon.ergo-1.0"

    def __init__(self, client):
        self.client = client

    def answer(self, evidence):
        if any(type(row) is not Evidence for row in evidence):
            raise ValueError("only validated problem aggregates may enter Bedrock")
        response = self.client.converse(
            modelId=self.model_id,
            system=[{"text": "Return only a JSON array of all supplied numeric problem_id "
                     "values, in curriculum review order: lowest unaided/observed first, "
                     "then larger observed, then smaller problem_id."}],
            messages=[{"role": "user", "content": [
                {"text": json.dumps([asdict(row) for row in evidence])}
            ]}],
            inferenceConfig={"temperature": 0, "maxTokens": 2048},
        )
        # Standard Global list price as of 2026-12-02, per million uncached tokens.
        usage = response.get("usage", {})
        retries = response.get("ResponseMetadata", {}).get("RetryAttempts")
        cost = None
        if (retries == 0 and "inputTokens" in usage and "outputTokens" in usage
                and not usage.get("cacheReadInputTokens") and not usage.get("cacheWriteInputTokens")):
            cost = Decimal(usage["inputTokens"] + 3 * usage["outputTokens"]) / 1_000_000
        # Invalid/rejected responses score as failures, preserving reported usage.
        try:
            blocks = response["output"]["message"]["content"]
            ids = json.loads("".join(part.get("text", "") for part in blocks))
            if type(ids) is not list or any(type(i) is not int for i in ids):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            # With no candidates, an invalid response still fails evaluation.
            return Answer((), cost, retries, valid=False)
        return Answer(tuple(ids), cost, retries)


def select_rows(evidence, answer):
    lookup = {row.problem_id: row for row in evidence}
    if (not answer.valid or any(type(i) is not int for i in answer.problem_ids)
            or len(set(answer.problem_ids)) != len(answer.problem_ids)
            or set(answer.problem_ids) != lookup.keys()):
        raise ValueError("adapter returned invalid problem IDs")
    return [asdict(lookup[i]) for i in answer.problem_ids]
