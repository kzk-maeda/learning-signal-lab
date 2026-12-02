import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from learning_signal_lab.__main__ import main
from learning_signal_lab.history import recent_runs


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "synthetic.csv"


class ModelCLITest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / "runs.duckdb"

    def cli(self, *args):
        return subprocess.run([sys.executable, "-m", "learning_signal_lab", *map(str, args),
                               "--db", str(self.db)], cwd=ROOT, capture_output=True, text=True)

    def test_settings_do_not_invoke_or_record(self):
        result = self.cli("models", "--route", "ergo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["configured_targets"], ["global.amazon.ergo-1.0"])
        refused = self.cli("review", "--csv", FIXTURE, "--route", "ergo")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--allow-live", refused.stderr)
        self.assertFalse(self.db.exists())

    def test_separate_processes_share_model_history(self):
        result = self.cli("review", "--csv", FIXTURE, "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        review = json.loads(result.stdout)
        run = review["model_run"]
        self.assertEqual(run["reported_model"], "deterministic-stub")
        self.assertEqual(run["model_source"], "local")
        evaluation = self.cli("evaluate", "--route", "simple", "--cutoff", 4)
        self.assertEqual(evaluation.returncode, 0, evaluation.stderr)
        result = json.loads(evaluation.stdout)
        self.assertEqual(result["correct"], 10)
        self.assertTrue(all(c["model_run"]["status"] == "ok" for c in result["cases"]))
        history = json.loads(self.cli("history", "--json").stdout)
        self.assertEqual(len(history), 11)
        self.assertEqual(history[-1]["run_id"], run["run_id"])

    def test_switchyard_loopback_response_visible_in_duckdb(self):
        # This local HTTP fixture implements the gateway response shape. No model or AWS SDK runs.
        requests = []

        class Gateway(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, body))
                response = json.dumps({"model": "switchyard", "choices": [
                    {"message": {"content": "[300,20,100,400]"}}]}).encode()
                self.send_response(200)
                self.send_header("x-litellm-model-name", "bedrock/example-synthetic@v2")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        with ThreadingHTTPServer(("127.0.0.1", 0), Gateway) as server:
            thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {"SWITCHYARD_API_KEY": ""}):
                    result = self.cli("review", "--csv", FIXTURE, "--route", "switchyard",
                                      "--switchyard-url", f"http://127.0.0.1:{server.server_port}/v1",
                                      "--allow-live", "--json")
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(requests[0][0], "/v1/chat/completions")
        self.assertNotIn("user_id", str(requests))
        selected = json.loads(result.stdout)["model_run"]
        self.assertEqual(selected["requested_model"], "switchyard")
        self.assertEqual(selected["reported_model"], "bedrock/example-synthetic@v2")
        self.assertEqual(selected["model_source"], "x-litellm-model-name")
        self.assertEqual(recent_runs(self.db)[0]["reported_model"], selected["reported_model"])

    def test_running_selection_is_visible_and_error_retains_unknown_model(self):
        seen = []

        def fail(request_url, payload):
            seen.extend(recent_runs(self.db))
            raise OSError

        with patch("learning_signal_lab.routing._post_json", side_effect=fail), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["review", "--csv", str(FIXTURE), "--db", str(self.db), "--route", "switchyard",
                  "--switchyard-url", "https://gateway.invalid", "--allow-live"])
        self.assertEqual(seen[0]["status"], "running")
        row = recent_runs(self.db)[0]
        self.assertEqual((row["requested_model"], row["reported_model"], row["status"]),
                         ("switchyard", None, "error"))

    def test_history_write_failure_stops_evaluation_before_inference(self):
        self.db.write_bytes(b"not a DuckDB database")
        with patch("learning_signal_lab.routing._bedrock_client") as factory, \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            main(["evaluate", "--route", "ergo", "--allow-live", "--db", str(self.db)])
        self.assertEqual(error.exception.code, 2)
        factory.assert_not_called()
        self.assertEqual(self.db.read_bytes(), b"not a DuckDB database")

    def test_ergo_selected_by_simple_only_above_cutoff(self):
        class Client:
            def converse(self, **request):
                self.profile = request["modelId"]
                return {"output": {"message": {"content": [{"text": "[300,20,100,400]"}]}}}

        client = Client()
        with patch("learning_signal_lab.routing._bedrock_client", return_value=client), \
                contextlib.redirect_stdout(io.StringIO()):
            status = main(["review", "--csv", str(FIXTURE), "--db", str(self.db), "--route",
                           "simple", "--cutoff", "3", "--allow-live"])
        self.assertEqual(status, 0)
        run = recent_runs(self.db)[0]
        self.assertEqual((run["route"], run["backend"], run["requested_model"], run["reported_model"]),
                         ("simple", "bedrock", client.profile, None))
