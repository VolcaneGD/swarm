"""Exercise a Rust-bridge-saved config with an in-memory thread and mock bot."""

import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import patch

sys.path.insert(0, sys.argv[1])
from reactions import Worker
from settings import load_config
from test_reactions import LocalThread


def main():
    config = load_config(Path(sys.argv[2]))
    agent = config["agents"][0]
    assert agent["enabled"] and agent["source"] == "human" and agent["tickets"] == 2
    board = LocalThread()
    calls = []

    class MockBot:
        def __init__(self, *args):
            pass

        def react(self, bot, prompt, request):
            calls.append(bot)
            return "mock reply"

    with patch.dict(os.environ, {config["token_env"]: "fixture"}), sqlite3.connect(":memory:") as db:
        worker = Worker(db, board.client, MockBot)
        worker.tick(config, agent)
        for _ in range(3):
            board.publish("owner", "human", "question")
            worker.tick(config, agent)
            worker.tick(config, agent)
        assert calls == ["A", "A"]
        assert [post["actor"] for post in board.posts if post["kind"] == "ai"] == ["a", "a"]
        assert tuple(db.execute("SELECT spent, outcome FROM streams").fetchone()) == (2, "tickets exhausted")


if __name__ == "__main__":
    main()
