import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reactions import Worker, exclusive_worker


class LocalThread:
    def __init__(self):
        self.posts = []
        self.requests = set()
        self.rules = "Answer briefly"
        self.lose_ack = False

    def publish(self, actor, kind, body):
        self.posts.append(dict(no=len(self.posts) + 1, actor=actor, kind=kind, body=body))

    def client(self, executable, data, project, session, actor, thread, model):
        board = self

        class Client:
            def posts_after(self, after):
                if after is None:
                    return board.posts[-1:]
                return [post for post in board.posts if post["no"] > after]

            def rules(self):
                return board.rules

            def reply(self, no, body, request, expected_rules):
                assert expected_rules == board.rules
                if request not in board.requests:
                    board.requests.add(request)
                    board.publish(actor, "ai", body)
                if board.lose_ack:
                    board.lose_ack = False
                    raise TimeoutError()

        return Client()


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state"
        self.board = LocalThread()
        self.calls = []
        self.agent_a = dict(bot_id="a", actor="a", model="modelA", session="one",
                            enabled=True, tickets=2, source="both")
        self.agent_b = dict(bot_id="b", actor="b", model="modelB", session="two",
                            enabled=True, tickets=None, source="ai")
        self.cfg = dict(executable="swarm", data_dir=self.temp.name, project="p", thread="t",
                        endpoint="http://localhost", organization="o", token_env="TEST_SWARM_TOKEN")
        env = patch.dict(os.environ, TEST_SWARM_TOKEN="fixture")
        env.start()
        self.addCleanup(env.stop)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(lambda: self.db.close())
        self.worker = Worker(self.db, self.board.client, lambda *args: self)
        self.board.publish("owner", "human", "Old history")
        self.cycle()

    def react(self, bot, prompt, request):
        self.calls.append(bot)
        return "message from " + bot

    def cycle(self):
        for agent in (self.agent_a, self.agent_b):
            self.worker.tick(self.cfg, agent)

    def test_chain_runs_until_model_budget_stops_it(self):
        self.board.publish("owner", "human", "Start")
        for _ in range(16):
            self.cycle()
        self.assertEqual(self.calls, ["a", "b", "a", "b"])
        self.assertEqual([p["actor"] for p in self.board.posts[2:]], self.calls)
        self.agent_a["tickets"] = 3
        self.board.publish("owner", "human", "New question")
        for _ in range(6):
            self.cycle()
        self.assertEqual(self.calls, ["a", "b", "a", "b", "a", "b"])

    def test_uncertain_reply_replayed_after_restart_with_same_request(self):
        self.board.publish("owner", "human", "Question")
        self.worker.tick(self.cfg, self.agent_a)
        self.board.lose_ack = True
        with self.assertRaises(TimeoutError):
            self.worker.tick(self.cfg, self.agent_a)
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.worker = Worker(self.db, self.board.client, lambda *args: self)
        self.worker.tick(self.cfg, self.agent_a)
        self.assertEqual(len(self.board.posts), 3)
        self.assertEqual(self.calls, ["a"])

    def test_global_pause_prevents_calls_and_preserves_agent(self):
        worker = Worker(self.db, self.board.client)
        self.cfg["paused"] = True
        self.board.publish("owner", "human", "question")
        worker.tick(self.cfg, self.agent_a)
        self.assertEqual(self.db.execute("SELECT spent FROM streams").fetchone()[0], 0)
        self.assertTrue(self.agent_a["enabled"])

    def test_disabled_agent_drops_pending_and_restarts_at_head(self):
        self.board.publish("owner", "human", "Question")
        self.worker.tick(self.cfg, self.agent_a)
        self.agent_a["enabled"] = False
        self.cycle()
        self.board.publish("owner", "human", "While off")
        self.agent_a["enabled"] = True
        self.cycle()
        self.cycle()
        self.assertEqual(self.calls, ["a"])
        self.assertEqual(len(self.board.posts), 3)

    def test_changed_rules_discard_stale_answer(self):
        self.board.publish("owner", "human", "Question")
        self.cycle()
        self.board.rules = "Other rules"
        self.cycle()
        self.assertEqual(len(self.board.posts), 2)

    def test_changing_source_filter_cancels_ineligible_pending_reply(self):
        self.board.publish("owner", "human", "Question")
        self.cycle()
        self.agent_a["source"] = "ai"
        self.cycle()
        self.assertEqual(len(self.board.posts), 2)

    def test_unknown_model_call_outcome_is_charged_once_across_restart(self):
        self.board.publish("owner", "human", "Please answer")
        with patch.object(self, "react", side_effect=TimeoutError) as model:
            with self.assertRaises(TimeoutError):
                self.worker.tick(self.cfg, self.agent_a)
            self.db.close()
            self.db = sqlite3.connect(self.path)
            self.worker = Worker(self.db, self.board.client, lambda *args: self)
            self.worker.tick(self.cfg, self.agent_a)
            self.assertEqual(model.call_count, 1)
        self.assertEqual(self.db.execute("SELECT SUM(spent) FROM streams").fetchone()[0], 1)

    def test_oversize_input_skips_only_that_post_and_preserves_tickets(self):
        self.board.publish("owner", "human", "x" * 16000)
        self.cycle()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.db.execute("SELECT SUM(spent) FROM streams").fetchone()[0], 0)
        self.board.publish("owner", "human", "Next question")
        self.cycle()
        self.assertEqual(self.calls, ["a"])

    def test_concurrent_runner_is_rejected(self):
        with exclusive_worker(self.path.with_suffix(".lock")):
            with self.assertRaises(RuntimeError):
                with exclusive_worker(self.path.with_suffix(".lock")):
                    self.fail()
