import json
import unittest
from dataclasses import asdict
from decimal import Decimal
from unittest.mock import patch

from learning_signal_lab import routing
from learning_signal_lab.report import Evidence, Stub


ROWS = (Evidence(41, 8, 6, 2, 2, 3, 1, 5),)
GATEWAY = "https://gateway.example/v1"
GATEWAY_RESPONSE = {
    "model": "rewritten-model-group",
    "choices": [{"message": {"content": "[41]"}}],
}


class RoutingTest(unittest.TestCase):
    def test_offline_routes_do_not_resolve_clients_or_keys(self):
        with (
            patch.object(routing, "_bedrock_client") as bedrock,
            patch.object(routing, "_post_json") as gateway,
            patch.object(routing.os, "getenv") as getenv,
        ):
            stub = routing.make_selector("stub")(ROWS)
            self.assertEqual(stub.answer(ROWS).reported_model, Stub.model_id)
            self.assertEqual(routing.make_selector("simple", cutoff=1)(ROWS).backend, "stub")
            large = routing.make_selector("simple", cutoff=0)(ROWS)
            self.assertEqual(large.backend, "bedrock")
            with self.assertRaises(routing.RoutingError):
                large.answer(ROWS)
            for route in ("ergo", "switchyard"):
                with self.subTest(route=route), self.assertRaises(routing.RoutingError):
                    routing.make_selector(route, switchyard_url=GATEWAY)
            with self.assertRaises(routing.RoutingError):
                routing.Switchyard(GATEWAY, "switchyard").answer(ROWS)
            bedrock.assert_not_called()
            gateway.assert_not_called()
            getenv.assert_not_called()

    def test_ergo_client_is_lazy_and_invokes_global_profile(self):
        with patch.object(routing, "_bedrock_client") as factory:
            factory.return_value.converse.return_value = {
                "model": "ignored-provider-field",
                "usage": {"inputTokens": 3, "outputTokens": 4},
                "ResponseMetadata": {"RetryAttempts": 0},
                "output": {"message": {"content": [{"text": "[41]"}]}},
            }
            model = routing.make_selector("ergo", region="us-west-2", allow_live=True)(ROWS)
            factory.assert_not_called()
            result = model.answer(ROWS)
            factory.assert_called_once_with("us-west-2")
            request = factory.return_value.converse.call_args.kwargs
            self.assertEqual(request["modelId"], "global.amazon.ergo-1.0")
            payload = request["messages"][0]["content"][0]["text"]
            self.assertEqual(json.loads(payload), [asdict(ROWS[0])])
            self.assertEqual(result.problem_ids, (41,))
            self.assertEqual(result.cost_usd, Decimal("0.000015"))
            self.assertEqual(result.retries, 0)
            self.assertIsNone(result.reported_model)
            self.assertIsNone(result.model_source)

    def test_converse_failure_reports_exception_class_but_not_its_message(self):
        class ValidationException(Exception):
            pass

        with patch.object(routing, "_bedrock_client") as factory:
            factory.return_value.converse.side_effect = ValidationException("secret-detail")
            model = routing.make_selector("ergo", region="us-east-1", allow_live=True)(ROWS)
            with self.assertRaises(routing.RoutingError) as raised:
                model.answer(ROWS)
        message = str(raised.exception)
        self.assertEqual(message, "Bedrock Converse request failed (ValidationException).")
        self.assertNotIn("secret-detail", message)
        self.assertIsNone(raised.exception.__cause__)

    def test_client_construction_failure_reports_exception_class(self):
        class NoRegionError(Exception):
            pass

        with patch.object(routing, "_bedrock_client", side_effect=NoRegionError("detail")):
            model = routing.make_selector("ergo", region="us-east-1", allow_live=True)(ROWS)
            with self.assertRaises(routing.RoutingError) as raised:
                model.answer(ROWS)
        self.assertEqual(str(raised.exception), "Bedrock Converse request failed (NoRegionError).")

    def test_gateway_url_is_normalized_and_unsafe_forms_are_rejected(self):
        for url in (
            "https://gateway.example", GATEWAY, GATEWAY + "/chat/completions/",
            "http://127.0.0.1:4000/v1", "http://[::1]:4000/",
        ):
            with self.subTest(url=url):
                adapter = routing.Switchyard(url, "switchyard")
                self.assertTrue(adapter.url.endswith("/v1/chat/completions"))
        for url in (
            "gateway.example", "http://gateway.example/v1",
            "https://user:password@gateway.example/v1",
            GATEWAY + "?token=placeholder", GATEWAY + "#fragment",
            GATEWAY + "/models", "https://gateway.example\n/v1", None,
        ):
            with self.subTest(url=url), self.assertRaises(routing.RoutingError):
                routing.Switchyard(url, "switchyard")

    def test_gateway_posts_only_approved_aggregates(self):
        adapter = routing.Switchyard(GATEWAY, "switchyard", allow_live=True)
        with patch.object(routing, "_post_json", return_value=(GATEWAY_RESPONSE, {})) as post:
            with self.assertRaises(ValueError):
                adapter.answer(({"user_id": 123, "answer_text": "synthetic"},))
            post.assert_not_called()
            result = adapter.answer(ROWS)
            url, request = post.call_args.args
            self.assertEqual(url, "https://gateway.example/v1/chat/completions")
            self.assertEqual(request["model"], "switchyard")
            self.assertEqual(json.loads(request["messages"][1]["content"]), [asdict(ROWS[0])])
            self.assertEqual(result.problem_ids, (41,))

    def test_gateway_distinguishes_group_aliases_from_reported_model(self):
        adapter = routing.Switchyard(GATEWAY, "switchyard", allow_live=True)
        for headers, expected in (
            ({"X-LiteLLM-Model-Name": "bedrock/converse/nvidia.nemotron"}, "bedrock/converse/nvidia.nemotron"),
            ({"x-litellm-model-name": "Switchyard"}, None),
            ({"x-litellm-model-name": "fallback", "x-litellm-model-group": "fallback"}, None),
            ({"x-litellm-model-name": "unknown"}, None),
            ({"x-litellm-model-name": "name with spaces"}, None),
            ({"x-litellm-model-id": "config-deployment-id"}, None),
            ({}, None),
        ):
            with self.subTest(headers=headers), patch.object(
                routing, "_post_json", return_value=(GATEWAY_RESPONSE, headers),
            ):
                result = adapter.answer(ROWS)
                self.assertEqual(result.reported_model, expected)
                self.assertEqual(result.model_source, "x-litellm-model-name" if expected else None)

    def test_gateway_cost_is_unknown_when_other_attempts_may_have_cost(self):
        adapter = routing.Switchyard(GATEWAY, "switchyard", allow_live=True)
        for retry_count, fallback_count, expected in (
            ("0", "0", Decimal("0.0125")), ("1", "0", None), ("0", "1", None),
            (None, "0", None), ("0", None, None), ("invalid", "0", None),
        ):
            headers = {
                "x-litellm-response-cost": "0.0125",
                "x-litellm-attempted-retries": retry_count,
                "x-litellm-attempted-fallbacks": fallback_count,
            }
            with self.subTest(headers=headers), patch.object(
                routing, "_post_json", return_value=(GATEWAY_RESPONSE, headers),
            ):
                result = adapter.answer(ROWS)
                self.assertEqual(result.cost_usd, expected)
                expected_retries = int(retry_count) if fallback_count == "0" and retry_count in {"0", "1"} else None
                self.assertEqual(result.retries, expected_retries)

    def test_gateway_malformed_answers_are_invalid(self):
        adapter = routing.Switchyard(GATEWAY, "switchyard", allow_live=True)
        for response in ({}, {"choices": []}, {"choices": [{"message": {"content": "[true]"}}]}):
            with self.subTest(response=response), patch.object(
                routing, "_post_json", return_value=(response, {}),
            ):
                self.assertFalse(adapter.answer(ROWS).valid)

    def test_gateway_http_error_does_not_follow_redirect(self):
        with (
            patch.object(routing.http.client, "HTTPSConnection") as connection,
            patch.object(routing.os, "getenv", return_value=None),
        ):
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 307
            adapter = routing.Switchyard(GATEWAY, "switchyard", allow_live=True)
            with self.assertRaisesRegex(routing.RoutingError, "HTTP 307"):
                adapter.answer(ROWS)
            connection.assert_called_once()
            client.request.assert_called_once()
            response.read.assert_not_called()
