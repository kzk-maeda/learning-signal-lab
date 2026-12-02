from dataclasses import asdict
from decimal import Decimal
import json
from pathlib import Path
import unittest

from learning_signal_lab.evaluation import bundled_evaluation, evaluate
from learning_signal_lab.report import Answer, BedrockErgo, Evidence, Stub, by_result_size, fixed, select_rows


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "synthetic.csv"
ROW = Evidence(42, 8, 6, 2, 2, 3, 1, 5)


class FakeClient:
    def __init__(self, text="[42]", retries=0):
        self.text = text
        self.retries = retries
        self.request = None

    def converse(self, **kwargs):
        self.request = kwargs
        return {
            "output": {"message": {"content": [{"text": self.text}]}},
            "usage": {"inputTokens": 10, "outputTokens": 2},
            "ResponseMetadata": {"RetryAttempts": self.retries},
        }


class AdapterTest(unittest.TestCase):
    def test_only_approved_fields_cross_client_boundary(self):
        projected = Evidence.project({**asdict(ROW), "answer_text": "private", "user_id": 1234})
        client = FakeClient()
        adapter = BedrockErgo(client)
        answer = adapter.answer((projected,))
        self.assertEqual(select_rows((projected,), answer), [asdict(ROW)])
        self.assertEqual(answer.cost_usd, Decimal("0.000016"))
        self.assertEqual(client.request["modelId"], "global.amazon.ergo-1.0")
        payload = client.request["messages"][0]["content"][0]["text"]
        self.assertEqual(json.loads(payload), [asdict(ROW)])
        self.assertNotIn("private", str(client.request))
        self.assertNotIn("user_id", str(client.request))
        with self.assertRaises(ValueError):
            adapter.answer(({"answer_text": "private"},))

    def test_bedrock_request_omits_temperature_unsupported_by_ergo(self):
        client = FakeClient()
        BedrockErgo(client).answer((ROW,))
        self.assertEqual(client.request["inferenceConfig"], {"maxTokens": 8192})

    def test_release_threshold_at_boundary(self):
        with self.assertRaises(ValueError):
            Evidence.project({**asdict(ROW), "observed_learners": 4})

    def test_model_cannot_invent_omit_or_duplicate_evidence(self):
        for text in ("[]", "[99]", "[true]", "[42,42]", "text"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                select_rows((ROW,), BedrockErgo(FakeClient(text=text)).answer((ROW,)))

    def test_failed_attempt_pricing(self):
        adapter = BedrockErgo(FakeClient("invalid", retries=1))
        answer = adapter.answer(())
        self.assertFalse(answer.valid)
        self.assertIsNone(answer.cost_usd)
        self.assertEqual(answer.retries, 1)
        with self.assertRaises(ValueError):
            select_rows((), answer)

    def test_routing_contract(self):
        small, large = Stub(), Stub()
        router = by_result_size(small, large, 0)
        self.assertIs(router(()), small)
        self.assertIs(router((ROW,)), large)
        self.assertEqual(bundled_evaluation(router)["correct"], 10)

    def test_cost_per_correct_includes_failed_answers_and_handles_zero(self):
        class Metered:
            def answer(self, evidence):
                return Answer(Stub().answer(evidence).problem_ids, Decimal("0.04"), 2)

        cases = [{"id": "empty", "min_learners": 50, "limit": 10, "expected": []},
                 {"id": "wrong", "min_learners": 5, "limit": 10, "expected": []}]
        result = evaluate(FIXTURE, cases, fixed(Metered()))
        self.assertEqual((result["accuracy"], result["cost_per_correct_usd"], result["retries"]),
                         (0.5, 0.08, 4))
        self.assertIsNone(evaluate(FIXTURE, cases[1:], fixed(Metered()))["cost_per_correct_usd"])
