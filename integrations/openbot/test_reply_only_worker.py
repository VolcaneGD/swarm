"""Offline acceptance checks for the explicit, dedicated local worker mode."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

from openbot_api import HUB_ENDPOINT, OpenBotError
from reactions import Worker, display_outcome, exclusive_worker
from settings import ConfigError, gui_settings, validate_config
from test_openbot_hub import BOT
from test_reactions import LocalThread
from test_settings import valid_config
import reply_only_gateway as gateway


class ReplyOnlyWorker(unittest.TestCase):
    def setUp(self):
        self.cfg = valid_config()
        self.cfg.update(endpoint=HUB_ENDPOINT, organization="reply-only")
        self.agent = self.cfg["agents"][0]
        self.agent.update(bot_id=BOT, model="OCC-4B-Q5_K_M", tickets=3, enabled=True)
        self.board = LocalThread()
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.worker = Worker(self.db, self.board.client)
        self.tick()

    def tick(self):
        self.worker.tick(self.cfg, self.agent)

    def test_explicit_gui_round_trip(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "settings.json"
            req = dict(root=root, cli=str(Path(root) / "swarm.exe"), action="save", draft=self.cfg, revision=None)
            with patch.dict(os.environ, SWARM_REPLY_KEY="a" * 64):
                gui_settings(path, req)
                result = gui_settings(path, dict(root=root, action="load"))
            self.assertEqual(result["draft"]["organization"], "reply-only")
            self.assertNotIn("a" * 64, path.read_text("utf8") + json.dumps(result))

    def test_reject_unsafe_profile(self):
        for field, value in (("model", "unknown"), ("tickets", None)):
            with self.assertRaises(ConfigError):
                validate_config(dict(self.cfg, agents=[dict(self.agent, **{field: value})]))
        with self.assertRaises(ConfigError):
            validate_config(dict(self.cfg, agents=[]))
        validate_config(dict(self.cfg, agents=[dict(self.agent, model="LFM3-1.7B-Q4_K_M")]))
        validate_config(
            dict(self.cfg, organization="fresh", agents=[dict(self.agent, tickets=None)])
        )

    def test_no_cli_without_pinned_bot_key_and_model(self):
        hub = Mock()
        for bot, key in ((BOT, ""), ("wrong", "a" * 64), (BOT, "a" * 64)):
            with (
                patch.dict(os.environ, SWARM_REPLY_BOT=bot, SWARM_REPLY_KEY=key),
                patch.object(gateway, "verify_model", side_effect=ValueError()) as verify,
            ):
                with self.assertRaises(OpenBotError):
                    gateway.reply_only(hub, self.agent, "prompt", "id")
                self.assertEqual(verify.called, bot == BOT and bool(key))
        hub.react.assert_not_called()

    def test_wrong_local_server_model(self):
        response = Mock()
        response.read.return_value = b'{"data":[{"id":"wrong"}]}'
        with patch.object(gateway.urllib.request, "build_opener") as op:
            op.return_value.open.return_value.__enter__.return_value = response
            with self.assertRaises(ValueError):
                gateway.verify_model("http://127.0.0.1:18088/v1", self.agent["model"])

    def test_stop_persists_across_restart_until_paused_tick(self):
        self.board.publish("owner", "human", "one")
        with patch.object(gateway, "reply_only", side_effect=OpenBotError("failed")) as call:
            with self.assertRaises(OpenBotError):
                self.tick()
            self.worker = Worker(self.db, self.board.client)
            self.board.publish("owner", "human", "two")
            with self.assertRaises(OpenBotError):
                self.tick()
            self.cfg["paused"] = True
            self.tick()
            self.cfg["paused"] = False
            self.tick()
            self.assertEqual(call.call_count, 1)
        self.assertEqual(self.db.execute("SELECT spent FROM streams").fetchone()[0], 1)
        self.assertFalse(self.board.requests)

    def test_progress_and_failure_are_distinct(self):
        def outcome():
            return self.db.execute("SELECT outcome FROM streams").fetchone()[0]

        def infer(*args):
            self.assertEqual(outcome(), "inferring")
            return "ok"

        def deliver(*args):
            self.assertEqual(outcome(), "delivering")
            raise TimeoutError()

        self.board.publish("owner", "human", "question")
        with patch.object(gateway, "reply_only", side_effect=infer):
            self.tick()
        self.assertEqual(outcome(), "reply pending")
        with patch.object(self.worker, "deliver", side_effect=deliver), self.assertRaises(TimeoutError):
            self.tick()
        self.assertEqual(outcome(), "delivery unconfirmed")

    def test_live_lock_and_interruption(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            for active, stopped in (("inferring", "reply-only stopped"), ("delivering", "delivery unconfirmed")):
                with exclusive_worker(Path(str(path) + ".worker.lock")):
                    self.assertEqual(display_outcome(path, self.cfg, active), active)
                self.assertEqual(display_outcome(path, self.cfg, active), stopped)
                self.db.execute("UPDATE streams SET outcome=?", (active,))
                with self.assertRaises(OpenBotError):
                    self.tick()
                self.assertEqual(self.db.execute("SELECT outcome FROM streams").fetchone()[0], stopped)

    def test_no_replay_after_lost_ack(self):
        self.board.publish("owner", "human", "one")
        with patch.object(gateway, "reply_only", return_value="ok"):
            self.tick()
        self.board.lose_ack = True
        with self.assertRaises(TimeoutError):
            self.tick()
        with self.assertRaises(OpenBotError):
            self.tick()
        self.assertEqual(len(self.board.requests), 1)

    def test_lowered_limit_drops_pending(self):
        self.board.publish("owner", "human", "one")
        with patch.object(gateway, "reply_only", return_value="ok"):
            self.tick()
        self.agent["tickets"] = 0
        self.tick()
        self.assertFalse(self.board.requests)
        self.assertEqual(self.db.execute("SELECT answer FROM streams").fetchone()[0], None)

    def test_switch_drops_pending_and_keeps_spent(self):
        self.board.publish("owner", "human", "one")
        with patch.object(gateway, "reply_only", return_value="ok"):
            self.tick()
        self.cfg["organization"] = "fresh"
        self.tick()
        self.assertFalse(self.board.requests)
        self.assertEqual(
            tuple(self.db.execute("SELECT spent,answer FROM streams").fetchone()), (1, None)
        )
