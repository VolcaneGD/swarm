"""Human-facing configuration and validator for the Swarm OpenBot bridge."""

from __future__ import annotations

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sys
import tempfile
import time
from typing import Any, Callable
from urllib.parse import urlsplit
from openbot_api import OpenBot, OpenBotError, HubCLI, HUB_ENDPOINT


_TOP_LEVEL_FIELDS = {
    "executable",
    "data_dir",
    "project",
    "thread",
    "endpoint",
    "organization",
    "token_env",
    "agents",
}
_AGENT_FIELDS = {"bot_id", "model", "session", "actor", "enabled", "source", "tickets"}
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LOCK_WAIT_SECONDS = 10.0
_LOCK_POLL_SECONDS = 0.05


class ConfigError(ValueError):
    """Raised when an OpenBot settings file is invalid or cannot be updated."""


def _nonempty_string(value: Any, field: str, where: str = "config") -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}.{field} must be a non-empty string")
    return value


def _absolute_path(value: Any, field: str) -> str:
    result = _nonempty_string(value, field)
    if not (Path(result).is_absolute() or PureWindowsPath(result).is_absolute()):
        raise ConfigError(f"config.{field} must be an absolute path")
    return result


def _loopback_endpoint(value: Any) -> str:
    endpoint = _nonempty_string(value, "endpoint")
    try:
        parsed = urlsplit(endpoint)
        host = parsed.hostname
        # Accessing .port validates malformed ports as well.
        parsed.port
    except ValueError as exc:
        raise ConfigError("config.endpoint must be a valid loopback HTTP(S) URL") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not host:
        raise ConfigError("config.endpoint must use http(s) and include a loopback host")
    if parsed.username is not None or parsed.password is not None:
        raise ConfigError("config.endpoint must not embed credentials")
    if parsed.query or parsed.fragment:
        raise ConfigError("config.endpoint must not contain query or fragment credentials")
    try:
        is_loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_loopback = host.lower() == "localhost"
    if not is_loopback:
        raise ConfigError("config.endpoint host must be localhost or a loopback IP address")
    return endpoint


def validate_config(config: Any) -> dict[str, Any]:
    """Validate and return a config mapping, rejecting unknown fields and secrets."""
    if not isinstance(config, dict):
        raise ConfigError("configuration root must be a JSON object")
    if type(config.get("paused", False)) is not bool:
        raise ConfigError("paused must be a boolean")
    unknown = set(config) - _TOP_LEVEL_FIELDS - {"paused"}
    missing = _TOP_LEVEL_FIELDS - set(config)
    if missing:
        raise ConfigError(f"configuration is missing required fields: {', '.join(sorted(missing))}")
    if unknown:
        suspicious = sorted(
            name for name in unknown
            if any(part in name.lower() for part in ("token", "secret", "password", "authorization", "api_key", "apikey"))
        )
        if suspicious:
            raise ConfigError(f"configuration must not embed authentication fields: {', '.join(suspicious)}")
        raise ConfigError(f"configuration has unknown fields: {', '.join(sorted(unknown))}")

    normalized = dict(config)
    normalized["executable"] = _absolute_path(config["executable"], "executable")
    normalized["data_dir"] = _absolute_path(config["data_dir"], "data_dir")
    for key in ("project", "thread", "organization"):
        normalized[key] = _nonempty_string(config[key], key)
    if config["endpoint"] == HUB_ENDPOINT:
        if config["organization"] not in ("local", "fresh", "reply-only"):
            raise ConfigError("invalid local chat mode")
    else:
        normalized["endpoint"] = _loopback_endpoint(config["endpoint"])
    token_env = _nonempty_string(config["token_env"], "token_env")
    if not _ENV_NAME.fullmatch(token_env):
        raise ConfigError("config.token_env must be an environment variable name, not a token value")
    normalized["token_env"] = token_env

    agents = config["agents"]
    if not isinstance(agents, list):
        raise ConfigError("config.agents must be an array")
    bot_ids: set[str] = set()
    sessions: set[str] = set()
    actors: set[str] = set()
    normalized_agents = []
    for index, agent in enumerate(agents):
        where = f"config.agents[{index}]"
        if not isinstance(agent, dict):
            raise ConfigError(f"{where} must be an object")
        agent_missing = _AGENT_FIELDS - set(agent)
        agent_unknown = set(agent) - _AGENT_FIELDS
        if agent_missing:
            raise ConfigError(f"{where} is missing required fields: {', '.join(sorted(agent_missing))}")
        if agent_unknown:
            suspicious = sorted(
                name for name in agent_unknown
                if any(part in name.lower() for part in ("token", "secret", "password", "authorization", "api_key", "apikey"))
            )
            if suspicious:
                raise ConfigError(f"{where} must not embed authentication fields: {', '.join(suspicious)}")
            raise ConfigError(f"{where} has unknown fields: {', '.join(sorted(agent_unknown))}")

        item = dict(agent)
        for key in ("bot_id", "model", "session", "actor"):
            item[key] = _nonempty_string(agent[key], key, where)
        for key, used in (("bot_id", bot_ids), ("session", sessions), ("actor", actors)):
            if item[key] in used:
                raise ConfigError(f"{where}.{key} must be unique (duplicate {item[key]!r})")
            used.add(item[key])
        if type(agent["enabled"]) is not bool:
            raise ConfigError(f"{where}.enabled must be a JSON boolean")
        if not isinstance(agent["source"], str) or agent["source"] not in {"both", "human", "ai"}:
            raise ConfigError(f"{where}.source must be 'both', 'human', or 'ai'")
        tickets = agent["tickets"]
        if tickets is not None and (type(tickets) is not int or tickets < 0):
            raise ConfigError(f"{where}.tickets must be null or a non-negative integer")
        normalized_agents.append(item)
    if config["endpoint"] == HUB_ENDPOINT and config["organization"] == "reply-only":
        from reply_only_gateway import PROFILES
        if (len(normalized_agents) != 1 or normalized_agents[0]["model"] not in PROFILES
                or normalized_agents[0]["tickets"] is None):
            raise ConfigError("Reply-only requires one dedicated local model with finite tickets")
    normalized["agents"] = normalized_agents
    return normalized


def load_config(path: str | os.PathLike[str]) -> dict[str, Any]:
    """Load JSON settings from *path* and enforce the complete schema."""
    config_path = Path(path)
    try:
        with config_path.open("r", encoding="utf-8") as stream:
            content = json.load(stream)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{config_path}: invalid JSON: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"{config_path}: {exc}") from exc
    return validate_config(content)


def _template() -> dict[str, Any]:
    return {
        "executable": "C:/path/to/swarm.exe",
        "data_dir": "C:/path/to/swarm-data",
        "project": "REPLACE-WITH-PROJECT-ID",
        "thread": "REPLACE-WITH-THREAD-ID",
        "endpoint": "http://127.0.0.1:8765",
        "organization": "REPLACE-WITH-ORGANIZATION",
        "token_env": "SWARM_OPENBOT_TOKEN",
        "agents": [
            {
                "bot_id": "REPLACE-WITH-BOT-ID",
                "model": "REPLACE-WITH-MODEL",
                "session": "REPLACE-WITH-SESSION",
                "actor": "REPLACE-WITH-ACTOR-ID",
                "enabled": False,
                "source": "both",
                "tickets": 1,
            }
        ],
    }


class _ConfigLock:
    """Cross-platform advisory lock; the OS releases it if the process exits."""

    def __init__(self, path: Path):
        self.path = path.parent / ".settings.lock"
        self.stream: Any = None
        self.backend: str | None = None

    def __enter__(self) -> "_ConfigLock":
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS
        try:
            self.stream = self.path.open("a+b")
            self.stream.seek(0, os.SEEK_END)
            if self.stream.tell() == 0:
                self.stream.write(b"\0")
                self.stream.flush()
        except OSError as exc:
            if self.stream is not None:
                self.stream.close()
            raise ConfigError(f"cannot open settings lock {self.path}: {exc}") from exc

        while True:
            try:
                self.stream.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(self.stream.fileno(), msvcrt.LK_NBLCK, 1)
                    self.backend = "windows"
                else:
                    import fcntl

                    fcntl.flock(self.stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self.backend = "posix"
                return self
            except (BlockingIOError, OSError):
                if time.monotonic() >= deadline:
                    self.stream.close()
                    self.stream = None
                    raise ConfigError(f"timed out waiting for settings lock: {self.path}")
                time.sleep(_LOCK_POLL_SECONDS)

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self.stream is None:
            return
        try:
            self.stream.seek(0)
            if self.backend == "windows":
                import msvcrt

                msvcrt.locking(self.stream.fileno(), msvcrt.LK_UNLCK, 1)
            elif self.backend == "posix":
                import fcntl

                fcntl.flock(self.stream.fileno(), fcntl.LOCK_UN)
        finally:
            self.stream.close()
            self.stream = None


def _atomic_write(path: Path, config: dict[str, Any], *, exclusive: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(config, ensure_ascii=False, indent=2) + "\n"
    fd, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if exclusive:
            # Hard-link installation is atomic and fails if another init won.
            os.link(temporary, path)
            temporary.unlink()
        else:
            os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
        raise ConfigError(f"cannot write settings {path}: {exc}") from exc


def _update(path: Path, change: Callable[[dict[str, Any]], None], *, create: bool = False) -> dict[str, Any]:
    path = path.absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    with _ConfigLock(path):
        if create:
            if path.exists():
                raise ConfigError(f"settings already exist: {path}")
            current = validate_config(_template())
        else:
            current = load_config(path)
        change(current)
        updated = validate_config(current)
        _atomic_write(path, updated, exclusive=create)
        return updated


def _agent(config: dict[str, Any], bot_id: str) -> dict[str, Any]:
    for item in config["agents"]:
        if item["bot_id"] == bot_id:
            return item
    raise ConfigError(f"unknown bot_id: {bot_id}")


def _revision(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()


def local_status(path, config):
    """Inspect local files and the worker lock without probing a network or reading secrets."""
    candidates = [Path(os.environ[key]) / relative for key, relative in (
        ("LOCALAPPDATA", "Programs/OpenBot/OpenBot.exe"),
        ("ProgramFiles", "OpenBot/OpenBot.exe"),
        ("ProgramFiles(x86)", "OpenBot/OpenBot.exe")) if os.environ.get(key)]
    worker = False
    lock = Path(str(path) + ".worker.lock")
    if lock.exists():
        try:
            with lock.open("rb") as f:
                if os.name == "nt":
                    import msvcrt
                    try:
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBRLCK, 1)
                    except OSError:
                        worker = True
                else:
                    import fcntl
                    try:
                        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    except BlockingIOError:
                        worker = True
        except OSError:
            worker = None
    try:
        node, script, _ = HubCLI.paths()
        hub = node.is_file() and script.is_file()
    except KeyError:
        hub = False
    return {"hub": hub, "installed": any(p.is_file() for p in candidates),
            "worker": worker, "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "token": bool(os.environ.get("SWARM_OPENBOT_TOKEN", "").strip())
                     if config["token_env"] == "SWARM_OPENBOT_TOKEN" else None}


def gui_settings(path: Path, request: dict) -> dict:
    """Use the CLI lock, validator and ticket ledger location for desktop edits."""
    root = Path(request["root"])
    action = request["action"]
    existing = load_config(path) if path.exists() else None
    if existing and Path(existing["data_dir"]).resolve() != root.resolve():
        raise ConfigError("different_data_dir")
    if action == "discover":
        if request.get("endpoint") == HUB_ENDPOINT:
            return {"bots": HubCLI().list_bots()}
        # Only send the dedicated credential, never a renderer-selected env variable.
        if existing and existing["token_env"] != "SWARM_OPENBOT_TOKEN":
            raise ConfigError("custom_token")
        token = os.environ.get("SWARM_OPENBOT_TOKEN")
        if not token:
            raise ConfigError("missing_token")
        endpoint = _loopback_endpoint(request["endpoint"])
        org = _nonempty_string(request["organization"], "organization")
        return {"bots": OpenBot(endpoint, org, token).list_bots()}
    if action == "save":
        def replace(current):
            if existing and _revision(current) != request["revision"]:
                raise ConfigError("stale")
            draft = request["draft"]
            if "paused" in request:
                current["paused"] = request["paused"]
            for key in ("endpoint", "organization", "project", "thread", "agents"):
                current[key] = draft[key]
            if not existing:
                current.update(executable=request["cli"], data_dir=str(root))
            validate_config(current)
            if any(a["tickets"] is not None and a["tickets"] > 2**53 - 1 for a in current["agents"]):
                raise ConfigError("ticket_range")

        if bool(existing) != bool(request["revision"]):
            raise ConfigError("stale")
        existing = _update(path, replace, create=existing is None)
    elif action != "load":
        raise ConfigError("invalid_action")
    config = existing or dict(_template(), project="", thread="", organization="", agents=[])
    if any(a["tickets"] is not None and a["tickets"] > 2**53 - 1 for a in config["agents"]):
        raise ConfigError("ticket_range")
    return {"path": str(path), "revision": _revision(existing) if existing else None,
            "token_env": config["token_env"],
            "paused": config.get("paused", existing is None), "status": local_status(path, config),
            "draft": {k: config[k] for k in ("endpoint", "organization", "project", "thread", "agents")}}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Configure the local Swarm OpenBot bridge")
    parser.add_argument("--config", required=True, help="path to the OpenBot JSON settings file")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("gui", help="desktop settings bridge (JSON on stdin)")
    commands.add_parser("init", help="create a disabled starter configuration")
    commands.add_parser("list", help="list configured bots")
    commands.add_parser("discover", help="list Bots visible to your local OpenBot API key")
    for name in ("enable", "disable"):
        command = commands.add_parser(name, help=f"{name} a bot")
        command.add_argument("bot_id")
    tickets = commands.add_parser("tickets", help="set a bot's cumulative lifetime ticket allowance")
    tickets.add_argument("bot_id")
    tickets.add_argument("allowance", help="non-negative integer, or 'unlimited'")
    source = commands.add_parser("source", help="set a bot's accepted source")
    source.add_argument("bot_id")
    source.add_argument("value", choices=("human", "ai", "both"))
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    path = Path(args.config).expanduser()
    if args.command == "gui":
        try:
            result = gui_settings(path, json.load(sys.stdin))
        except ConfigError as exc:
            code = str(exc)
            result = {"error": code if code in {"stale", "different_data_dir", "missing_token", "ticket_range"} else "invalid"}
        except OpenBotError as exc:
            result = {"error": "denied" if str(exc) in ("OpenBot returned HTTP 401", "OpenBot returned HTTP 403") else "offline"}
        except (ValueError, KeyError, TypeError, OSError):
            result = {"error": "invalid"}
        print(json.dumps(result))
        return 0
    try:
        if args.command == "init":
            config = _update(path, lambda _: None, create=True)
            print(f"Created disabled starter settings: {path.absolute()}")
            print(json.dumps(config, ensure_ascii=False, indent=2))
            return 0
        if args.command == "list":
            config = load_config(path)
            print(json.dumps(config["agents"], ensure_ascii=False, indent=2))
            return 0
        if args.command == "discover":
            config = load_config(path)
            if config["endpoint"] == HUB_ENDPOINT:
                api = HubCLI()
            else:
                token = os.environ.get(config["token_env"])
                if not token:
                    raise ConfigError(f"set the {config['token_env']} environment variable")
                api = OpenBot(config["endpoint"], config["organization"], token)
            enabled = {a["bot_id"] for a in config["agents"] if a["enabled"]}
            for bot in api.list_bots():
                print(json.dumps({**bot, "enabled": bot["bot_id"] in enabled}, ensure_ascii=False))
            return 0

        if args.command in {"enable", "disable"}:
            def set_enabled(config: dict[str, Any]) -> None:
                _agent(config, args.bot_id)["enabled"] = args.command == "enable"
            _update(path, set_enabled)
        elif args.command == "tickets":
            if args.allowance.lower() == "unlimited":
                allowance = None
            elif re.fullmatch(r"[0-9]+", args.allowance):
                allowance = int(args.allowance)
            else:
                raise ConfigError("ticket allowance must be a non-negative integer or 'unlimited'")

            def set_tickets(config: dict[str, Any]) -> None:
                # This sets the cumulative lifetime ceiling; adding tickets is an explicit top-up.
                _agent(config, args.bot_id)["tickets"] = allowance
            _update(path, set_tickets)
        elif args.command == "source":
            def set_source(config: dict[str, Any]) -> None:
                _agent(config, args.bot_id)["source"] = args.value
            _update(path, set_source)
        return 0
    except (ConfigError, OpenBotError) as exc:
        print(f"settings: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
