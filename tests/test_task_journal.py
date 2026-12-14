"""Tripo journal safety, quote guards, multi-artifact recovery and offline mock API checks."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from agent3d import tripo
from agent3d.core import ToolError
from tripo_mock import start as start_tripo_mock


def plan_doc(*, estimate=110, steps=None, total=None):
    doc = {
        "valid": True,
        "model": "P2-2026-test",
        "generation_credits_estimate": estimate,
        "steps": steps if steps is not None else [{"name": "text-to-model", "task_type": "text_to_model", "payload": {}}],
        "deliverables": ["GLB"],
        "warnings": [],
        "cost_notes": [],
    }
    if total is not None:
        doc["total_credits_estimate"] = total
    return doc


class TaskJournalRegressions(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.out = self.root / "task-out"

    def generate(self, *, plan=None, wait=False, max_credits=None, candidates=1, run_json=None):
        p = plan or plan_doc()
        with patch("agent3d.tripo.key_present", return_value=True), \
             patch("agent3d.tripo.plan", return_value=p), \
             patch("agent3d.tripo.run_json", side_effect=run_json or (lambda *a, **k: {"task_id": "task-one", "status": "submitted"})):
            return tripo.tripo_generate("a small brass gear", None, None, None, None, candidates, None,
                                        str(self.out), wait, max_credits, 30.0)

    def test_corrupt_and_non_object_journals_are_never_treated_as_empty(self):
        self.out.mkdir()
        journal = self.out / tripo.JOURNAL
        for raw in (b"{not-json", b"[]", b"null", b"{}"):
            journal.write_bytes(raw)
            with self.subTest(raw=raw), self.assertRaises(ToolError) as caught:
                tripo.read_journal(str(self.out))
            self.assertEqual(caught.exception.code, "INPUT_INVALID")
            journal.unlink()
        self.assertFalse((self.out / tripo.RESERVATION).exists())

    def test_mismatched_journal_output_directory_is_rejected(self):
        self.out.mkdir()
        journal = {
            "schema": tripo.JOURNAL_SCHEMA,
            "out_dir": str(self.root / "some-other-dir"),
            "task_id": "known-task-001", "source_task_id": None, "chain_task_ids": ["known-task-001"],
            "files": [], "input": "gear prompt", "status": "submitted", "cli": tripo.TRIPO_CLI_VERSION,
        }
        (self.out / tripo.JOURNAL).write_text(json.dumps(journal), encoding="utf-8")
        with self.assertRaises(ToolError) as caught:
            tripo.read_journal(str(self.out))
        self.assertEqual(caught.exception.code, "INPUT_INVALID")
        self.assertIn("out_dir mismatch", caught.exception.message)

    def test_credit_limit_refuses_missing_generation_quote_before_reserving(self):
        with self.assertRaises(ToolError) as caught:
            self.generate(plan=plan_doc(estimate=None), max_credits=200)
        self.assertEqual(caught.exception.code, "INPUT_INVALID")
        self.assertFalse(self.out.exists())

    def test_credit_limit_refuses_unpriced_followup_steps_before_submit(self):
        chained = plan_doc(estimate=110, steps=[
            {"name": "text-to-model", "task_type": "text_to_model", "payload": {}},
            {"name": "convert", "task_type": "convert_model", "payload": {"format": "USDZ"}},
        ])
        with self.assertRaises(ToolError) as caught:
            self.generate(plan=chained, max_credits=200)
        self.assertEqual(caught.exception.code, "INPUT_INVALID")
        self.assertIn("subsequent steps are unpriced", caught.exception.message)
        self.assertFalse(self.out.exists())

    def test_cli_0116_chain_result_recovers_all_task_ids_and_candidate_files(self):
        output_dir = self.out / "tripo-out" / "gear-a1b2c3d4"
        output_dir.mkdir(parents=True)
        model_bytes = (ROOT / "sample-release" / "gear_xr.glb").read_bytes()
        (output_dir / "candidate-1.glb").write_bytes(model_bytes)
        (output_dir / "candidate-2.glb").write_bytes(model_bytes)
        (output_dir / "preview.png").write_bytes(b"preview")
        (output_dir / "task.json").write_text("{}", encoding="utf-8")
        response = {
            "task_id": "task-final-01", "type": "convert_model", "status": "success", "credits_consumed": 120,
            "credits_breakdown": [
                {"task_id": "task-source-01", "type": "text_to_model", "credits_consumed": 110},
                {"task_id": "task-final-01", "type": "convert_model", "credits_consumed": 10},
            ],
            "output_dir": "tripo-out/gear-a1b2c3d4",
            "files": ["candidate-1.glb", "candidate-2.glb", "preview.png", "task.json"],
            "model_file": "candidate-2.glb", "preview": "preview.png", "source_task_id": "task-source-01",
            "chain": [{"task_id": "task-source-01", "type": "text_to_model"},
                      {"task_id": "task-final-01", "type": "convert_model"}],
        }
        chained_plan = plan_doc(estimate=220, steps=[{"name": "text-to-model", "task_type": "text_to_model", "payload": {}}])
        with patch("agent3d.tripo.key_present", return_value=True), \
             patch("agent3d.tripo.plan", return_value=chained_plan), \
             patch("agent3d.tripo.run_json", return_value=response) as cli:
            result = tripo.tripo_generate("gear", None, None, None, None, 2, None, str(self.out), True, None, 30)
        self.assertEqual(cli.call_count, 1)
        self.assertEqual(len([p for p in result["outputs"] if p.endswith(".glb")]), 2)
        self.assertEqual(len(result["stats"]["task_ids"]), 2)
        self.assertEqual(result["stats"]["source_task_id"], "task-source-01")

        record = tripo.read_journal(str(self.out))
        self.assertEqual(record["task_id"], "task-final-01")
        self.assertEqual(record["source_task_id"], "task-source-01")
        self.assertTrue(any(path.endswith("/candidate-1.glb") for path in record["files"]))
        self.assertTrue(any(path.endswith("/candidate-2.glb") for path in record["files"]))

        def task_query(args, timeout, what):
            self.assertEqual(args[:3], ["task", "get", "task-final-01"])
            return {"task_id": "task-final-01", "status": "success"}

        with patch("agent3d.tripo.run_json", side_effect=task_query):
            resumed = tripo.tripo_task(None, str(self.out), False, False, 30)
        self.assertTrue(resumed["stats"]["journaled"])
        self.assertEqual(tripo.read_journal(str(self.out))["last_queried_task_id"], "task-final-01")

    def test_ambiguous_submit_keeps_reservation_and_prevents_retry(self):
        def lost_reply(*args, **kwargs):
            raise ToolError("EXTERNAL_UNAVAILABLE", "connection dropped after submit")

        with patch("agent3d.tripo.key_present", return_value=True), \
             patch("agent3d.tripo.plan", return_value=plan_doc()), \
             patch("agent3d.tripo.run_json", side_effect=lost_reply):
            with self.assertRaises(ToolError) as caught:
                tripo.tripo_generate("possibly submitted", None, None, None, None, 1, None,
                                     str(self.out), False, None, 30)
        self.assertEqual(caught.exception.code, "EXTERNAL_UNAVAILABLE")
        journal = tripo.read_journal(str(self.out))
        self.assertEqual(journal["status"], "submission_unknown")
        self.assertTrue((self.out / tripo.RESERVATION).is_file())
        with self.assertRaises(ToolError) as resume_error:
            tripo.tripo_task(None, str(self.out), False, False, 30)
        self.assertEqual(resume_error.exception.code, "INPUT_INVALID")
        with patch("agent3d.tripo.key_present", return_value=True), \
             patch("agent3d.tripo.plan") as second_plan:
            with self.assertRaises(ToolError):
                tripo.tripo_generate("possibly submitted", None, None, None, None, 1, None,
                                     str(self.out), False, None, 30)
            second_plan.assert_not_called()

    def test_two_threads_can_only_reserve_and_submit_once(self):
        barrier = threading.Barrier(2)
        submitted = []
        results, errors = [], []
        lock = threading.Lock()

        def concurrent_plan(*args):
            barrier.wait(timeout=10)
            return plan_doc()

        def submit(args, timeout, what):
            with lock:
                submitted.append(list(args))
            return {"task_id": "race-task-0001", "status": "submitted"}

        def invoke():
            try:
                value = tripo.tripo_generate("race prompt", None, None, None, None, 1, None,
                                             str(self.out), False, None, 30)
                results.append(value)
            except BaseException as exc:
                errors.append(exc)

        # Patch once around both threads; independently patching global functions in
        # each thread races unittest.mock's restoration of those process-global names.
        with patch("agent3d.tripo.key_present", return_value=True), \
             patch("agent3d.tripo.plan", side_effect=concurrent_plan), \
             patch("agent3d.tripo.run_json", side_effect=submit):
            threads = [threading.Thread(target=invoke) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)

        self.assertFalse(any(thread.is_alive() for thread in threads), "submit threads did not finish")
        self.assertEqual(len(results), 1, f"unexpected thread errors: {errors!r}")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], ToolError)
        self.assertEqual(len(submitted), 1)
        self.assertFalse((self.out / tripo.RESERVATION).exists())
        self.assertEqual(tripo.read_journal(str(self.out))["task_id"], "race-task-0001")


class LocalTripoMockService(unittest.TestCase):
    """Ten HTTP-level checks against tests/tripo_mock.py; never contacts the paid Tripo service."""
    def setUp(self):
        self.model = b"local mock GLB bytes"
        self.preview = b"local mock PNG bytes"
        self.server = start_tripo_mock(self.model, self.preview)
        self.base = self.server.base_url
        self.tasks = {}

    def tearDown(self):
        self.server.stop()

    def request_json(self, method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(self.base + path, data=data, method=method,
                          headers={"Content-Type": "application/json", "Authorization": "Bearer mock-test"})
        with urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read().decode())

    def new_task(self, prompt="gear", route="/v3/generation/text-to-model"):
        _, body = self.request_json("POST", route, {"prompt": prompt, "model": "P2-test"})
        task_id = body["data"]["task_id"]
        self.tasks[prompt] = task_id
        return task_id

    def test_01_balance_endpoint(self):
        _, body = self.request_json("GET", "/v3/account/balance")
        self.assertEqual(body["data"], {"balance": 1000, "frozen": 0})

    def test_02_file_upload_returns_token(self):
        _, body = self.request_json("POST", "/v3/files", {"filename": "reference.png"})
        self.assertTrue(body["data"]["file_token"].startswith("file_"))

    def test_03_text_generation_returns_task_id(self):
        task_id = self.new_task()
        self.assertTrue(task_id)
        self.assertEqual(self.server.submissions(), 1)

    def test_04_model_operation_route_returns_task_id(self):
        task_id = self.new_task(route="/v3/models/convert")
        self.assertTrue(task_id)
        self.assertEqual(self.server.submissions(), 1)

    def test_05_insufficient_credits_is_http_402(self):
        request = Request(self.base + "/v3/generation/text-to-model",
                          data=json.dumps({"prompt": "BROKE no balance"}).encode(), method="POST",
                          headers={"Content-Type": "application/json"})
        with self.assertRaises(HTTPError) as caught:
            urlopen(request, timeout=3)
        self.assertEqual(caught.exception.code, 402)
        self.assertEqual(json.loads(caught.exception.read())["code"], 2010)
        # The mock counts HTTP submit attempts, including requests rejected with 402.
        self.assertEqual(self.server.submissions(), 1)
        self.assertEqual(len(self.server.tasks), 0)

    def test_06_unknown_task_returns_not_found_code(self):
        with self.assertRaises(HTTPError) as caught:
            urlopen(self.base + "/v3/tasks/missing-task", timeout=3)
        self.assertEqual(caught.exception.code, 404)
        self.assertEqual(json.loads(caught.exception.read())["code"], 2001)

    def test_07_first_poll_reports_running(self):
        task_id = self.new_task()
        _, body = self.request_json("GET", f"/v3/tasks/{task_id}")
        self.assertEqual(body["data"]["status"], "running")

    def test_08_second_poll_reports_success_and_credit_usage(self):
        task_id = self.new_task()
        self.request_json("GET", f"/v3/tasks/{task_id}")
        _, body = self.request_json("GET", f"/v3/tasks/{task_id}")
        self.assertEqual(body["data"]["status"], "success")
        self.assertEqual(body["data"]["credits_consumed"], 110.0)
        self.assertIn("model_url", body["data"]["output"])

    def test_09_failed_task_is_reported_as_failed(self):
        task_id = self.new_task("FAIL please")
        self.request_json("GET", f"/v3/tasks/{task_id}")
        _, body = self.request_json("GET", f"/v3/tasks/{task_id}")
        self.assertEqual(body["data"]["status"], "failed")

    def test_10_artifact_urls_return_exact_mock_bytes(self):
        _, model = self.request_json("POST", "/v3/generation/text-to-model", {"prompt": "download"})
        task_id = model["data"]["task_id"]
        self.request_json("GET", f"/v3/tasks/{task_id}")
        _, complete = self.request_json("GET", f"/v3/tasks/{task_id}")
        for key, expected in (("model_url", self.model), ("rendered_image_url", self.preview)):
            with urlopen(complete["data"]["output"][key], timeout=3) as response:
                self.assertEqual(response.read(), expected)


if __name__ == "__main__":
    unittest.main()
