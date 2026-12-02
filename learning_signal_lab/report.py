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
    reported_model: str | None = None
    model_source: str | None = None


class Adapter(Protocol):
    model_id: str
    backend: str

    def answer(self, evidence: tuple[Evidence, ...]) -> Answer: ...


Router = Callable[[tuple[Evidence, ...]], Adapter]


class Stub:
    model_id = "deterministic-stub"
    backend = "stub"

    def answer(self, evidence):
        ordered = sorted(evidence, key=lambda r: (
            Fraction(r.unaided, r.observed), -r.observed, r.problem_id
        ))
        return Answer(
            tuple(row.problem_id for row in ordered), Decimal(0),
            reported_model=self.model_id, model_source="local",
        )


def fixed(adapter: Adapter) -> Router:
    return lambda evidence: adapter


def by_result_size(small: Adapter, large: Adapter, cutoff: int) -> Router:
    if type(cutoff) is not int or cutoff < 0:
        raise ValueError("invalid routing cutoff")
    return lambda evidence: small if len(evidence) <= cutoff else large


REVIEW_INSTRUCTIONS = (
    "Return only a JSON array of all supplied numeric problem_id values, in curriculum "
    "review order: lowest unaided/observed first, then larger observed, then smaller problem_id."
)


def aggregate_json(evidence: tuple[Evidence, ...]) -> str:
    if type(evidence) is not tuple or any(type(row) is not Evidence for row in evidence):
        raise ValueError("only validated problem aggregates may enter a live adapter")
    return json.dumps([asdict(row) for row in evidence], separators=(",", ":"))


def decode_answer(text, cost, retries, *, reported_model=None, model_source=None) -> Answer:
    try:
        ids = json.loads(text)
        if type(ids) is not list or any(type(value) is not int for value in ids):
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        return Answer(
            (), cost, retries, valid=False, reported_model=reported_model, model_source=model_source,
        )
    return Answer(
        tuple(ids), cost, retries, reported_model=reported_model, model_source=model_source,
    )


class BedrockErgo:
    """Optional injected Converse client. No client construction or credential lookup."""

    model_id = "global.amazon.ergo-1.0"
    backend = "bedrock"

    def __init__(self, client):
        self.client = client

    def answer(self, evidence):
        payload = aggregate_json(evidence)
        response = self.client.converse(
            modelId=self.model_id,
            system=[{"text": REVIEW_INSTRUCTIONS}],
            messages=[{"role": "user", "content": [{"text": payload}]}],
            # Ergo rejects the temperature field with a ValidationException.
            inferenceConfig={"maxTokens": 8192},
        )
        # Standard Global list price as of 2026-12-02, per million uncached tokens.
        usage = response.get("usage", {})
        retries = response.get("ResponseMetadata", {}).get("RetryAttempts")
        if type(retries) is not int or retries < 0:
            retries = None
        inputs = usage.get("inputTokens")
        outputs = usage.get("outputTokens")
        cost = None
        if (retries == 0 and type(inputs) is int and inputs >= 0
                and type(outputs) is int and outputs >= 0
                and not usage.get("cacheReadInputTokens") and not usage.get("cacheWriteInputTokens")):
            cost = Decimal(inputs + 3 * outputs) / 1_000_000
        try:
            blocks = response["output"]["message"]["content"]
            text = "".join(part.get("text", "") for part in blocks)
        except (AttributeError, KeyError, TypeError):
            text = None
        # Converse does not identify the model or destination that served the profile.
        return decode_answer(text, cost, retries)


def select_rows(evidence, answer):
    lookup = {row.problem_id: row for row in evidence}
    if (not answer.valid or any(type(i) is not int for i in answer.problem_ids)
            or len(set(answer.problem_ids)) != len(answer.problem_ids)
            or set(answer.problem_ids) != lookup.keys()):
        raise ValueError("adapter returned invalid problem IDs")
    return [asdict(lookup[i]) for i in answer.problem_ids]
