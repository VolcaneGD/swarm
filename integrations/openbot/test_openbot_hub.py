"""Official OpenBot CLI against isolated automation files and a synthetic local agent."""
import json
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from openbot_api import HubCLI, HUB_ENDPOINT, OpenBotError
from reactions import Worker
from settings import gui_settings
from test_reactions import LocalThread
from test_settings import valid_config

BOT = "agent-12345678-1234-1234-1234-123456789abc"


class HubTest(unittest.TestCase):
    def test_access_and_result_guard(self):
        api = HubCLI()
        for access, ident, status, text in [
            ("view", BOT, "completed", "skip"),
            ("full", "wrong", "completed", "skip"),
            ("full", BOT, "failed", "skip"),
            ("full", BOT, "completed", "<think>unfinished"),
        ]:
            with patch.object(api, "_call", side_effect=[
                dict(agents=[dict(id=BOT, name="Agent", access=access)]),
                dict(agent=dict(id=ident), status=status, answer=text)
            ]) as call:
                if text.startswith("<think>"):
                    self.assertIsNone(api.react(BOT, "hello", "unique"))
                else:
                    with self.assertRaises(OpenBotError):
                        api.react(BOT, "hello", "unique")
                if access == "view":
                    self.assertEqual(call.call_count, 1)

    def test_pause_discards_pending_and_timeout_never_replays(self):
        for timeout in [True, False]:
            cfg = valid_config()
            cfg.update(endpoint=HUB_ENDPOINT, organization="local")
            agent = dict(bot_id=BOT, session="s", model="model", actor="a",
                         tickets=2, enabled=True, source="human")
            board = LocalThread()
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            w = Worker(db, board.client)
            with patch.object(HubCLI, "react", return_value="answer") as react:
                w.tick(cfg, agent)
                board.publish("owner", "human", "question")
                if timeout:
                    react.side_effect = OpenBotError("timeout")
                    with self.assertRaises(OpenBotError):
                        w.tick(cfg, agent)
                else:
                    w.tick(cfg, agent)
                    cfg["paused"] = True
                    w.tick(cfg, agent)
                    cfg["paused"] = False
                w.tick(cfg, agent)
                self.assertEqual(len(board.posts), 1)
                self.assertEqual(react.call_count, 1)

    def test_nonlocal_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with patch.object(HubCLI, "paths", return_value=(None, None, folder)), patch("subprocess.run") as run:
                for url in (None, "http://example.com:88", "http://127.0.0.1@outside:89"):
                    if url:
                        (folder / "url").write_text(url)
                    with self.assertRaises(OpenBotError):
                        HubCLI().list_bots()
                run.assert_not_called()

    def test_installed_cli_isolated(self):
        try:
            node, script, _ = HubCLI.paths()
        except KeyError:
            self.skipTest("Windows required")
        if not node.is_file() or not script.is_file():
            self.skipTest("Node.js and OpenBot required")
        requests = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.headers.get("Authorization") == "Bearer expired":
                    (folder / "token").write_text("fixture")
                    requests.append("refresh")
                    return self.send_error(401)
                if self.headers.get("Authorization") != "Bearer fixture":
                    return self.send_error(403)
                requests.append(self.path)
                if self.path == "/v1/agents":
                    data = [dict(id=BOT, name="Fixture", access="full")]
                elif self.path.endswith("/context/clear"):
                    data = {}
                elif self.path.endswith("/messages"):
                    body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    if "新着" not in body["text"] or not body["clientMessageId"].startswith("swarm-"):
                        return self.send_error(400)
                    data = dict(messageId="m", deliveries=[dict(id="d", recipientAgentId=BOT)])
                elif self.path.endswith("/pending"):
                    data = dict(prompts=[], approvals=[], browserTakeovers=[])
                elif self.path.endswith("/deliveries/d"):
                    # The real CLI checks pending approvals while a turn is running.
                    if requests.count(self.path) == 1:
                        data = dict(id="d", status="running")
                    else:
                        data = dict(id="d", status="completed", answer="回答")
                else:
                    return self.send_error(404)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            do_POST = do_GET

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as srv, tempfile.TemporaryDirectory() as tmp:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            folder = Path(tmp)
            (folder / "url").write_text("http://127.0.0.1:" + str(srv.server_port))
            (folder / "token").write_text("expired")
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            try:
                with patch.object(HubCLI, "paths", return_value=(node, script, folder)):
                    path = folder / "openbot.json"
                    req = dict(root=tmp, cli=str(folder/"swarm.exe"), action="discover", endpoint=HUB_ENDPOINT)
                    self.assertEqual(gui_settings(path, req)["bots"][0]["bot_id"], BOT)
                    self.assertEqual(requests.count("refresh"), 1)
                    draft = valid_config()
                    draft.update(endpoint=HUB_ENDPOINT, organization="fresh")
                    draft["agents"] = [dict(bot_id=BOT, session="s", model="model", actor="a",
                                            tickets=1, enabled=True, source="human")]
                    gui_settings(path, dict(req, action="save", revision=None, draft=draft, paused=False))
                    board = LocalThread()
                    w = Worker(db, board.client)
                    cfg = json.loads(path.read_text())
                    agent = cfg["agents"][0]
                    board.publish("owner", "human", "old")
                    w.tick(cfg, agent)
                    board.publish("owner", "human", "新着")
                    w.tick(cfg, agent)
                    w.tick(cfg, agent)
                    self.assertEqual(board.posts[-1]["body"], "回答")
                    cfg["organization"] = "local"
                    board.publish("owner", "human", "新着")
                    w.tick(cfg, agent)
                    self.assertEqual(tuple(db.execute("SELECT spent,outcome FROM streams").fetchone()),
                                     (1, "tickets exhausted"))
                    self.assertTrue(any(p.endswith("/pending") for p in requests))
                    self.assertEqual(sum(p.endswith("/messages") for p in requests), 1)
                    self.assertEqual(sum(p.endswith("/context/clear") for p in requests), 1)
            finally:
                srv.shutdown()
