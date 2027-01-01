"""Swarm Local's opt-in OpenBot reaction worker (Python 3.10+)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import uuid

from openbot_api import OpenBot, OpenBotError, HubCLI, HUB_ENDPOINT
from settings import load_config, local_status
from swarm_client import SwarmClient


@contextmanager
def exclusive_worker(path):
    """The OS releases the lock even when the worker is terminated."""
    with path.open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Another reaction worker owns this configuration") from exc
        yield


def digest(parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def stream_key(cfg, agent):
    return digest([os.path.normcase(os.path.realpath(cfg["data_dir"])), cfg["project"],
                   cfg["thread"], cfg["endpoint"],
                   "local" if cfg["endpoint"] == HUB_ENDPOINT else cfg["organization"], agent["bot_id"],
                   agent["actor"], agent["model"]])


# A transient row still consumes the ticket. If the owning process dies,
# never infer success or issue a second call on the next start.
INTERRUPTED = {"inferring": "reply-only stopped", "delivering": "delivery unconfirmed"}


def display_outcome(path, cfg, outcome):
    if outcome in INTERRUPTED and local_status(path, cfg)["worker"] is not True:
        return INTERRUPTED[outcome]
    return outcome


class Worker:
    def __init__(self, db, client_factory=SwarmClient, bot_factory=OpenBot):
        self.db = db
        self.client_factory = client_factory
        self.bot_factory = bot_factory
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS streams (
                id TEXT PRIMARY KEY, cursor INTEGER, spent INTEGER NOT NULL DEFAULT 0,
                pending_no INTEGER, request TEXT, answer TEXT, rules_hash TEXT, source_kind TEXT,
                outcome TEXT NOT NULL DEFAULT 'new'
            );
            PRAGMA secure_delete=ON;
        """)

    def tick(self, cfg, agent):
        db = self.db
        key = stream_key(cfg, agent)
        with db:
            db.execute("INSERT OR IGNORE INTO streams(id) VALUES (?)", (key,))
        row = db.execute("SELECT * FROM streams WHERE id=?", (key,)).fetchone()
        if cfg.get("paused", False) or not agent["enabled"]:
            with db:
                db.execute("""UPDATE streams SET cursor=NULL, pending_no=NULL, answer=NULL,
                              request=NULL, rules_hash=NULL, outcome='disabled' WHERE id=?""", (key,))
            return
        lite = cfg["endpoint"] == HUB_ENDPOINT and cfg["organization"] == "reply-only"
        if row["outcome"] in INTERRUPTED:
            # Each stream has at most one active tick. A prior incomplete
            # operation encountered here belongs to an interrupted worker.
            with db:
                db.execute("UPDATE streams SET outcome=? WHERE id=?", (INTERRUPTED[row["outcome"]], key))
            raise OpenBotError("Interrupted reply. Check status, pause for one tick before resuming.")
        if row["outcome"] in ("reply-only stopped", "delivery unconfirmed"):
            raise OpenBotError("Reply-only stopped. Check status, pause for one tick before resuming.")
        if row["answer"] is not None and (
                lite != row["request"].startswith("swarm-lite-")
                or (lite and row["spent"] > agent["tickets"])):
            with db:
                db.execute("UPDATE streams SET answer=NULL, pending_no=NULL, outcome='mode changed' WHERE id=?", (key,))
            return
        client = self.client_factory(cfg["executable"], cfg["data_dir"], cfg["project"],
                                     agent["session"], agent["actor"], cfg["thread"], model=agent["model"])
        if row["answer"] is not None:
            if lite:
                # Never replay a delivery whose acknowledgement may have been lost.
                with db:
                    db.execute("UPDATE streams SET answer=NULL, outcome='delivering' WHERE id=?", (key,))
            try:
                self.deliver(client, key, row, agent["source"])
            except Exception:
                if lite:
                    with db:
                        db.execute("UPDATE streams SET outcome='delivery unconfirmed' WHERE id=?", (key,))
                raise
            return
        exhausted = agent["tickets"] is not None and row["spent"] >= agent["tickets"]
        if row["cursor"] is None or exhausted:
            posts = client.posts_after(None)
            cursor = max([row["cursor"] or 0] + [post["no"] for post in posts])
            with db:
                db.execute("UPDATE streams SET cursor=?, outcome=? WHERE id=?",
                           (cursor, "tickets exhausted" if exhausted else "watching", key))
            return
        for post in client.posts_after(row["cursor"]):
            no = post["no"]
            if no <= row["cursor"]:
                continue
            eligible = (post["kind"] in ("ai", "human") and post["actor"] != agent["actor"]
                        and agent["source"] in ("both", post["kind"]))
            if not eligible:
                with db:
                    db.execute("UPDATE streams SET cursor=? WHERE id=?", (no, key))
                continue
            rules = client.rules()
            if cfg["endpoint"] == HUB_ENDPOINT:
                bot = HubCLI(fresh=lite or cfg["organization"] == "fresh")
            else:
                token = os.environ.get(cfg["token_env"])
                if not token:
                    raise RuntimeError("OpenBot token environment variable is unset")
                bot = self.bot_factory(cfg["endpoint"], cfg["organization"], token)
            request = ("swarm-lite-" if lite else "swarm-") + uuid.uuid4().hex
            prompt = ("You are invited to reply in this Swarm thread. Follow its current rules. "
                      "Return the plain text to post, or an empty answer to skip.\n" +
                      json.dumps({"thread_rules": rules, "post_number": no, "post": post["body"]},
                                 ensure_ascii=False))
            if len(prompt) > 16000:
                with db:
                    db.execute("UPDATE streams SET cursor=?, outcome='input exceeds OpenBot limit' WHERE id=?",
                               (no, key))
                return
            # Spend before the remote call. A lost HTTP response must never buy a second run.
            with db:
                db.execute("""UPDATE streams SET cursor=?, spent=spent+1, request=?, pending_no=?,
                              rules_hash=?, source_kind=?, outcome=? WHERE id=?""",
                           (no, request, no, digest(rules), post["kind"],
                            "inferring" if lite else "call unconfirmed", key))
            if lite:
                from reply_only_gateway import reply_only
                try:
                    answer = reply_only(bot, agent, prompt, request)
                except Exception:
                    with db:
                        db.execute("UPDATE streams SET outcome='reply-only stopped' WHERE id=?", (key,))
                    raise
            else:
                answer = bot.react(agent["bot_id"], prompt, request)
            if not answer or not answer.strip():
                with db:
                    db.execute("UPDATE streams SET outcome='no reply', pending_no=NULL WHERE id=?", (key,))
                return
            with db:
                db.execute("UPDATE streams SET answer=?, outcome='reply pending' WHERE id=?",
                           (answer, key))
            # Re-read settings on the next tick before publishing the completed answer.
            return

    def deliver(self, client, key, row, source):
        if source not in ("both", row["source_kind"]):
            outcome = "source disabled"
        else:
            rules = client.rules()
            if digest(rules) != row["rules_hash"]:
                outcome = "thread rules changed"
            else:
                client.reply(row["pending_no"], row["answer"], row["request"], expected_rules=rules)
                outcome = "replied"
        with self.db:
            self.db.execute("""UPDATE streams SET answer=NULL, pending_no=NULL, request=NULL,
                               rules_hash=NULL, outcome=? WHERE id=?""", (outcome, key))


def step_one(state, path, bot_id):
    cfg = load_config(path)
    agent = next((a for a in cfg["agents"] if a["bot_id"] == bot_id), None)
    if agent is None:
        return
    db = sqlite3.connect(state, timeout=10)
    try:
        Worker(db).tick(cfg, agent)
    finally:
        db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    parser.add_argument("--once", action="store_true", help="Process one step per agent and exit")
    parser.add_argument("--status", action="store_true", help="Show local usage without running agents")
    parser.add_argument("--interval", type=int, default=3, choices=range(1, 301), metavar="SECONDS")
    options = parser.parse_args()
    path = options.config.resolve(strict=True)
    state = Path(str(path) + ".sqlite3")
    if options.status:
        cfg = load_config(path)
        db = sqlite3.connect(state.as_uri() + "?mode=ro", uri=True) if state.exists() else None
        try:
            for agent in cfg["agents"]:
                row = db.execute("SELECT spent, outcome FROM streams WHERE id=?",
                                 (stream_key(cfg, agent),)).fetchone() if db else None
                spent, outcome = row or (0, "new")
                outcome = display_outcome(path, cfg, outcome)
                remaining = None if agent["tickets"] is None else max(0, agent["tickets"] - spent)
                print(json.dumps(dict(bot_id=agent["bot_id"], model=agent["model"], enabled=agent["enabled"],
                                      calls=spent, remaining=remaining, outcome=outcome), ensure_ascii=False))
        finally:
            if db:
                db.close()
        return 0
    with exclusive_worker(path.with_suffix(path.suffix + ".worker.lock")), ThreadPoolExecutor(max_workers=4) as pool:
        active = {}
        while True:
            current = load_config(path)
            for agent in current["agents"]:
                bot_id = agent["bot_id"]
                if bot_id not in active:
                    active[bot_id] = pool.submit(step_one, state, path, bot_id)
            failed = False
            for bot_id, task in list(active.items()):
                if not options.once and not task.done():
                    continue
                del active[bot_id]
                try:
                    task.result()
                except Exception as exc:
                    # Never echo HTTP response bodies, prompts, tokens or subprocess output.
                    reason = str(exc) if isinstance(exc, OpenBotError) else type(exc).__name__
                    print(f'{bot_id}: {reason}; check connection, '
                          'identity, permissions and available tickets.', file=sys.stderr, flush=True)
                    failed = True
            if options.once or (failed and current["endpoint"] == HUB_ENDPOINT
                                and current["organization"] == "reply-only"):
                return int(failed)
            time.sleep(options.interval)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        pass
