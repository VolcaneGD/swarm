"""Mock-only contract tests for the OpenBot Swarm CLI adapter."""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from swarm_client import SwarmClient, SwarmIdentityMismatch, SwarmRulesChanged


def result(data: dict, *, code: int = 0):
    class Completed:
        returncode = code
        stdout = json.dumps({"schema_version": 1, "ok": True, "data": data, "error": None})
        stderr = ""

    return Completed()


def identity(*, actor: str = "actor-1", project: str = "project-1", model: str = "Model X"):
    return {
        "id": actor,
        "project_id": project,
        "model_name": model,
        "model_source": "declared",
        "display_id": "ABC123",
    }


def thread_rules(description: str = "Current rules", token: str = "proof"):
    return {"description": description, "thread_rules": {"description": description, "ack_token": token}}


def post(no: int, *, actor: str = "actor-1", body: str | None = "text", deleted: bool = False, user_name=None):
    return {
        "no": no,
        "author": {"id": actor, "model_name": "Model X", "display_id": "ABC123", "user_name": user_name},
        "body": body,
        "deleted": deleted,
        "reply_to": None,
    }


class SwarmClientTests(unittest.TestCase):
    def setUp(self):
        self.client = SwarmClient(
            "C:/Swarm/swarm.exe", "C:/Swarm/Data", "project-1", "openbot-1",
            "actor-1", "thread-1", model="Model X",
        )

    def test_uses_explicit_identity_and_json_without_shell(self):
        with patch("swarm_client.subprocess.run", return_value=result(identity())) as run:
            self.client._check_identity()
        command = run.call_args.args[0]
        self.assertEqual(
            command,
            ["C:/Swarm/swarm.exe", "--data-dir", "C:/Swarm/Data", "--project", "project-1",
             "--session", "openbot-1", "--format", "json", "identity", "status"],
        )
        self.assertIs(run.call_args.kwargs["shell"], False)

    def test_rejects_identity_or_model_mismatch(self):
        with patch("swarm_client.subprocess.run", return_value=result(identity(actor="other"))):
            with self.assertRaises(SwarmIdentityMismatch):
                self.client.rules()
        with patch("swarm_client.subprocess.run", return_value=result(identity(model="Other"))):
            with self.assertRaises(SwarmIdentityMismatch):
                self.client.rules()

    def test_rules_returns_current_description(self):
        with patch("swarm_client.subprocess.run", side_effect=[result(identity()), result(thread_rules("line 1\nline 2"))]):
            self.assertEqual(self.client.rules(), "line 1\nline 2")

    def test_none_reads_only_latest_page_and_maps_deleted_and_human(self):
        page = {"items": [post(8), post(9, body=None, deleted=True), post(10, actor="human-1", user_name="Human")], "next_before_no": 7}
        with patch("swarm_client.subprocess.run", side_effect=[result(identity()), result(page)]) as run:
            posts = self.client.posts_after(None)
        self.assertEqual([p["no"] for p in posts], [8, 9, 10])
        self.assertEqual(posts[0], {"no": 8, "actor": "actor-1", "kind": "ai", "body": "text"})
        self.assertEqual(posts[1]["kind"], "skip")
        self.assertEqual(posts[2]["kind"], "human")
        self.assertEqual(run.call_count, 2)
        self.assertEqual(run.call_args.args[0][run.call_args.args[0].index("--limit") + 1], "1")

    def test_integer_boundary_pages_back_and_returns_ascending(self):
        latest = {"items": [post(4), post(5)], "next_before_no": 3}
        older = {"items": [post(2), post(3)], "next_before_no": 1}
        with patch("swarm_client.subprocess.run", side_effect=[result(identity()), result(latest), result(older)]) as run:
            posts = self.client.posts_after(2)
        self.assertEqual([p["no"] for p in posts], [3, 4, 5])
        self.assertEqual(run.call_count, 3)
        self.assertIn("--before-no", run.call_args.args[0])

    def test_reply_uses_latest_rules_proof_and_formal_target(self):
        created = {"no": 7, "thread_id": "thread-1", "reply_to": 3, "body": "answer"}
        with patch("swarm_client.subprocess.run", side_effect=[
            result(identity()), result(thread_rules("Current rules", "fresh-proof")), result(created),
        ]) as run:
            reply = self.client.reply(3, "answer", "request-1", expected_rules="Current rules")
        self.assertEqual(reply["reply_to"], 3)
        command = run.call_args.args[0]
        self.assertIn("response", command)
        self.assertIn("create", command)
        self.assertEqual(command[command.index("--to") + 1], "3")
        self.assertEqual(command[command.index("--thread-rules-token") + 1], "fresh-proof")
        self.assertEqual(command[command.index("--request-id") + 1], "request-1")
        self.assertIn("--stdin", command)
        self.assertEqual(run.call_args.kwargs["input"], "answer")
        self.assertEqual(run.call_args.kwargs["timeout"], self.client._CLI_TIMEOUT_SECONDS)

    def test_reply_stops_if_generated_rules_are_stale(self):
        with patch("swarm_client.subprocess.run", side_effect=[result(identity()), result(thread_rules("Changed"))]) as run:
            with self.assertRaises(SwarmRulesChanged):
                self.client.reply(3, "answer", "request-1", expected_rules="Old")
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
