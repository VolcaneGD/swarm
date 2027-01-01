import json
import multiprocessing
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import settings


def valid_config():
    return {
        "executable": "C:/Swarm/swarm.exe",
        "data_dir": "C:/Swarm/Data",
        "project": "project-id",
        "thread": "thread-id",
        "endpoint": "http://127.0.0.1:8765",
        "organization": "example-org",
        "token_env": "SWARM_OPENBOT_TOKEN",
        "agents": [
            {
                "bot_id": "bot-one",
                "model": "model-one",
                "session": "session-one",
                "actor": "actor-one",
                "enabled": False,
                "source": "both",
                "tickets": None,
            }
        ],
    }


def _concurrent_source_update(path, bot_id, source):
    def update(config):
        next(agent for agent in config["agents"] if agent["bot_id"] == bot_id)["source"] = source
    settings._update(Path(path), update)


def _hold_settings_lock(path, acquired):
    with settings._ConfigLock(Path(path)):
        acquired.set()
        while True:
            time.sleep(1)


class DesktopSettingsTests(unittest.TestCase):
    def test_cli_and_desktop_share_one_revision(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "openbot.json"
            config = dict(valid_config(), data_dir=root, executable=str(Path(root) / "swarm.exe"))
            path.write_text(json.dumps(config), encoding="utf-8")
            loaded = settings.gui_settings(path, {"action": "load", "root": root})
            self.assertNotIn("executable", loaded["draft"])
            request = dict(loaded, root=root, action="save")
            request["draft"]["agents"][0].update(tickets=0, source="human", enabled=True)
            updated = settings.gui_settings(path, request)
            self.assertEqual(settings.load_config(path)["agents"], updated["draft"]["agents"])
            self.assertEqual(settings.main(["--config", str(path), "tickets", "bot-one", "unlimited"]), 0)
            with self.assertRaisesRegex(settings.ConfigError, "stale"):
                settings.gui_settings(path, dict(request, revision=updated["revision"]))
            self.assertIsNone(settings.load_config(path)["agents"][0]["tickets"])
            with self.assertRaisesRegex(settings.ConfigError, "different_data_dir"):
                settings.gui_settings(path, {"action": "load", "root": str(Path(root) / "other")})

    def test_discovery_only_uses_dedicated_token_and_loopback(self):
        with tempfile.TemporaryDirectory() as root, patch.object(settings, "OpenBot") as api:
            path = Path(root) / "openbot.json"
            request = dict(root=root, action="discover", endpoint="http://localhost:8765", organization="org")
            with patch.dict(settings.os.environ, {}, clear=True):
                with self.assertRaisesRegex(settings.ConfigError, "missing_token"):
                    settings.gui_settings(path, request)
            with patch.dict(settings.os.environ, SWARM_OPENBOT_TOKEN="test"):
                with self.assertRaises(settings.ConfigError):
                    settings.gui_settings(path, dict(request, endpoint="https://example.org"))
                api.return_value.list_bots.return_value = [{"bot_id": "A", "name": "Local"}]
                result = settings.gui_settings(path, request)
                api.assert_called_once_with(request["endpoint"], "org", "test")
                self.assertEqual(result, {"bots": [{"bot_id": "A", "name": "Local"}]})
            self.assertFalse(path.exists())


class ConfigValidationTests(unittest.TestCase):
    def test_valid_config_and_unlimited_tickets(self):
        self.assertEqual(settings.validate_config(valid_config())["agents"][0]["tickets"], None)

    def test_accepts_nonnegative_cumulative_allowance(self):
        config = valid_config()
        config["agents"][0]["tickets"] = 0
        self.assertEqual(settings.validate_config(config)["agents"][0]["tickets"], 0)

    def test_rejects_relative_paths(self):
        config = valid_config()
        config["data_dir"] = "relative/data"
        with self.assertRaisesRegex(settings.ConfigError, "absolute"):
            settings.validate_config(config)

    def test_rejects_non_loopback_endpoint(self):
        config = valid_config()
        config["endpoint"] = "https://example.com/api"
        with self.assertRaisesRegex(settings.ConfigError, "loopback"):
            settings.validate_config(config)

    def test_accepts_ipv6_loopback_and_localhost(self):
        for endpoint in ("http://localhost:90", "https://[::1]:443/local"):
            config = valid_config()
            config["endpoint"] = endpoint
            settings.validate_config(config)

    def test_rejects_credentials_in_endpoint_and_config(self):
        for endpoint in ("http://user:pass@localhost:80", "http://localhost/?token=secret"):
            config = valid_config()
            config["endpoint"] = endpoint
            with self.subTest(endpoint=endpoint), self.assertRaises(settings.ConfigError):
                settings.validate_config(config)
        config = valid_config()
        config["token"] = "secret"
        with self.assertRaisesRegex(settings.ConfigError, "authentication"):
            settings.validate_config(config)

    def test_rejects_non_boolean_enabled(self):
        config = valid_config()
        config["agents"][0]["enabled"] = 1
        with self.assertRaisesRegex(settings.ConfigError, "JSON boolean"):
            settings.validate_config(config)

    def test_rejects_duplicate_bot_session_and_actor(self):
        for field in ("bot_id", "session", "actor"):
            config = valid_config()
            second = dict(config["agents"][0])
            second["bot_id"] = "bot-two"
            second["session"] = "session-two"
            second["actor"] = "actor-two"
            second[field] = config["agents"][0][field]
            config["agents"].append(second)
            with self.subTest(field=field), self.assertRaisesRegex(settings.ConfigError, "unique"):
                settings.validate_config(config)

    def test_rejects_bool_and_negative_ticket_counts(self):
        for count in (True, -1, 1.5, "1"):
            config = valid_config()
            config["agents"][0]["tickets"] = count
            with self.subTest(count=count), self.assertRaisesRegex(settings.ConfigError, "non-negative"):
                settings.validate_config(config)

    def test_requires_all_fields_and_source_vocabulary(self):
        config = valid_config()
        del config["organization"]
        with self.assertRaisesRegex(settings.ConfigError, "missing"):
            settings.validate_config(config)
        config = valid_config()
        config["agents"][0]["source"] = "automatic"
        with self.assertRaisesRegex(settings.ConfigError, "source"):
            settings.validate_config(config)
        config["agents"][0]["source"] = []
        with self.assertRaisesRegex(settings.ConfigError, "source"):
            settings.validate_config(config)

    def test_load_config_validates_json(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            path.write_text(json.dumps(valid_config()), encoding="utf-8")
            self.assertEqual(settings.load_config(path)["project"], "project-id")
            path.write_text("{bad", encoding="utf-8")
            with self.assertRaisesRegex(settings.ConfigError, "invalid JSON"):
                settings.load_config(path)


class SettingsCliTests(unittest.TestCase):
    def test_init_creates_valid_disabled_template_and_will_not_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            self.assertEqual(settings.main(["--config", str(path), "init"]), 0)
            config = settings.load_config(path)
            self.assertFalse(config["agents"][0]["enabled"])
            self.assertTrue(config["agents"][0]["bot_id"].startswith("REPLACE"))
            self.assertEqual(config["agents"][0]["tickets"], 1)
            before = path.read_text(encoding="utf-8")
            self.assertEqual(settings.main(["--config", str(path), "init"]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), before)

    def test_cli_mutations_and_list_preserve_schema(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            path.write_text(json.dumps(valid_config()), encoding="utf-8")
            for args in (
                ["enable", "bot-one"],
                ["tickets", "bot-one", "12"],
                ["source", "bot-one", "human"],
                ["disable", "bot-one"],
                ["tickets", "bot-one", "unlimited"],
            ):
                self.assertEqual(settings.main(["--config", str(path), *args]), 0)
            agent = settings.load_config(path)["agents"][0]
            self.assertFalse(agent["enabled"])
            self.assertIsNone(agent["tickets"])
            self.assertEqual(agent["source"], "human")
            self.assertEqual(settings.main(["--config", str(path), "list"]), 0)

    def test_unknown_bot_and_bad_allowance_fail_without_mutating(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            path.write_text(json.dumps(valid_config()), encoding="utf-8")
            original = path.read_text(encoding="utf-8")
            self.assertEqual(settings.main(["--config", str(path), "enable", "missing"]), 2)
            self.assertEqual(settings.main(["--config", str(path), "tickets", "bot-one", "-1"]), 2)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_concurrent_updates_preserve_both_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "settings.json"
            config = valid_config()
            second = dict(config["agents"][0])
            second.update(bot_id="bot-two", model="model-two", session="session-two", actor="actor-two")
            config["agents"].append(second)
            path.write_text(json.dumps(config), encoding="utf-8")
            workers = [
                multiprocessing.Process(target=_concurrent_source_update, args=(str(path), "bot-one", "human")),
                multiprocessing.Process(target=_concurrent_source_update, args=(str(path), "bot-two", "ai")),
            ]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(15)
                self.assertFalse(worker.is_alive(), "concurrent settings update hung")
                self.assertEqual(worker.exitcode, 0)
            sources = {agent["bot_id"]: agent["source"] for agent in settings.load_config(path)["agents"]}
            self.assertEqual(sources, {"bot-one": "human", "bot-two": "ai"})

    def test_os_lock_is_released_when_holder_is_terminated(self):
        with tempfile.TemporaryDirectory() as temp:
            config_path = Path(temp) / "settings.json"
            acquired = multiprocessing.Event()
            worker = multiprocessing.Process(target=_hold_settings_lock, args=(str(config_path), acquired))
            worker.start()
            try:
                self.assertTrue(acquired.wait(10), "child process did not acquire the settings lock")
                worker.terminate()
                worker.join(10)
                self.assertFalse(worker.is_alive(), "lock holder did not terminate")
                with settings._ConfigLock(config_path):
                    self.assertTrue((config_path.parent / ".settings.lock").exists())
            finally:
                if worker.is_alive():
                    worker.terminate()
                    worker.join(10)


    def test_status_tracks_live_worker_not_stale_file(self):
        from reactions import exclusive_worker
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "openbot.json"
            def read():
                return settings.gui_settings(path, dict(action="load", root=temp))
            self.assertTrue(read()["paused"])
            with exclusive_worker(Path(str(path) + ".worker.lock")):
                self.assertTrue(read()["status"]["worker"])
            self.assertFalse(read()["status"]["worker"])


if __name__ == "__main__":
    unittest.main()
