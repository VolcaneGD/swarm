"""Small, fail-closed client for OpenBot's v2 conversation API."""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
import ipaddress
import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


_MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class OpenBotError(RuntimeError):
    """An OpenBot request failed without exposing its response or credentials."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class OpenBot:
    """Call one explicitly configured OpenBot server and one explicitly named Bot.

    A fresh one-Bot conversation is made for each request id. Its idempotency
    key makes retries of that same request reuse the same conversation and
    message; a later request gets an isolated conversation of its own.
    """

    def __init__(self, endpoint, organization, token, *, transport=None,
                 poll_attempts=120, poll_interval=1.0, poll_timeout=120.0,
                 timeout=10.0, sleeper=time.sleep, monotonic=time.monotonic):
        self._base = self._validate_endpoint(endpoint)
        if not isinstance(organization, str) or not organization.strip():
            raise ValueError("organization must be a non-empty string")
        if not isinstance(token, str) or not token.strip():
            raise ValueError("token must be a non-empty string")
        if not isinstance(poll_attempts, int) or isinstance(poll_attempts, bool) or poll_attempts < 1:
            raise ValueError("poll_attempts must be a positive integer")
        if poll_interval < 0 or timeout <= 0 or poll_timeout <= 0:
            raise ValueError("poll intervals and request timeouts must be positive")

        self.organization = organization
        self._token = token
        self._poll_attempts = poll_attempts
        self._poll_interval = poll_interval
        self._poll_timeout = poll_timeout
        self._timeout = timeout
        self._sleep = sleeper
        self._monotonic = monotonic
        if transport is None:
            host = urlsplit(self._base).hostname
            try:
                is_loopback = host.lower() == "localhost" or ipaddress.ip_address(host).is_loopback
            except ValueError:
                is_loopback = False
            opener = (build_opener(ProxyHandler({}), _NoRedirect()) if is_loopback
                      else build_opener(_NoRedirect()))
            transport = opener.open
        self._transport = transport

    @staticmethod
    def _validate_endpoint(endpoint):
        if not isinstance(endpoint, str) or not endpoint.strip():
            raise ValueError("endpoint must be an explicit HTTP(S) URL")
        parts = urlsplit(endpoint.strip())
        if (parts.scheme not in ("http", "https") or not parts.hostname
                or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment):
            raise ValueError("endpoint must be an HTTP(S) base URL without credentials, query, or fragment")
        if parts.scheme == "http":
            # Permit plain HTTP only for local OpenBot installations. Never send
            # an API key to a remote host over an unencrypted connection.
            try:
                local = parts.hostname.lower() == "localhost" or ipaddress.ip_address(parts.hostname).is_loopback
            except ValueError:
                local = False
            if not local:
                raise ValueError("remote OpenBot endpoints must use HTTPS")
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))

    def _url(self, path, query=None):
        org = quote(self.organization, safe="")
        suffix = f"/api/v2/organizations/{org}/{path.lstrip('/')}"
        url = self._base + suffix
        if query:
            url += "?" + urlencode(query)
        return url

    def _request(self, method, path, *, query=None, payload=None, idempotency_key=None, timeout=None):
        headers = {
            "Accept": "application/json",
            "X-API-Key": self._token,
        }
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        request = Request(self._url(path, query), data=body, headers=headers, method=method)
        try:
            response = self._transport(request, timeout=self._timeout if timeout is None else timeout)
            try:
                status = getattr(response, "status", None)
                if status is None:
                    status = response.getcode()
                raw = response.read(_MAX_RESPONSE_BYTES + 1)
            finally:
                close = getattr(response, "close", None)
                if close:
                    close()
        except HTTPError as exc:
            # In particular, redirects are errors: credentials never follow them.
            raise OpenBotError(f"OpenBot returned HTTP {exc.code}") from None
        except TimeoutError:
            raise OpenBotError("OpenBot request timed out") from None
        except URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise OpenBotError("OpenBot request timed out") from None
            raise OpenBotError("OpenBot request failed") from None
        except OSError:
            raise OpenBotError("OpenBot request failed") from None
        except Exception as exc:
            # Do not propagate a transport exception that might include a URL,
            # response body, or request headers.
            raise OpenBotError("OpenBot transport failed") from None

        if status < 200 or status >= 300:
            raise OpenBotError(f"OpenBot returned HTTP {status}")
        if len(raw) > _MAX_RESPONSE_BYTES:
            raise OpenBotError("OpenBot response exceeded the 4 MiB limit")
        if not raw:
            return {}
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise OpenBotError("OpenBot returned an invalid JSON response") from None
        if not isinstance(value, dict):
            raise OpenBotError("OpenBot returned an unexpected response")
        return value

    @staticmethod
    def _request_key(request_id, suffix):
        digest = hashlib.sha256(request_id.encode("utf-8")).hexdigest()
        return f"swarm-{digest}-{suffix}"

    def list_bots(self):
        """List just the identifiers and names visible to the authenticated caller."""
        bots = []
        seen = set()
        query = {}
        while True:
            page = self._request("GET", "bots", query=query)
            if not isinstance(page.get("bots"), list) or "nextCursor" not in page:
                raise OpenBotError("OpenBot returned an invalid Bot list")
            for item in page["bots"]:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                    raise OpenBotError("OpenBot returned an invalid Bot entry")
                if item.get("name") is not None and not isinstance(item["name"], str):
                    raise OpenBotError("OpenBot returned an invalid Bot name")
                bots.append({"bot_id": item["id"], "name": item.get("name")})
            cursor = page["nextCursor"]
            if cursor is None:
                return bots
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise OpenBotError("OpenBot returned an invalid Bot list cursor")
            seen.add(cursor)
            query = {"cursor": cursor}

    def react(self, bot_id, prompt, request_id):
        """Ask exactly ``bot_id`` and return only its completed reply to this turn."""
        if not isinstance(bot_id, str) or not bot_id.strip():
            raise ValueError("bot_id must be a non-empty string")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be a non-empty string")
        if len(prompt) > 16000:
            raise ValueError("prompt exceeds OpenBot's 16000-character limit")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be a non-empty string")

        conversation_key = self._request_key(request_id, "conversation")
        message_key = self._request_key(request_id, "message")
        message_id = "swarm-" + hashlib.sha256(request_id.encode("utf-8")).hexdigest()
        created = self._request(
            "POST", "conversations", payload={"botIds": [bot_id]},
            idempotency_key=conversation_key,
        )
        conversation = created.get("conversation")
        if not isinstance(conversation, dict):
            raise OpenBotError("OpenBot did not return a conversation")
        conversation_id = conversation.get("id")
        if not isinstance(conversation_id, str) or not conversation_id:
            raise OpenBotError("OpenBot did not return a conversation id")
        if conversation.get("botIds") != [bot_id]:
            raise OpenBotError("OpenBot returned a conversation for a different Bot")
        encoded_conversation = quote(conversation_id, safe="")
        base_path = f"conversations/{encoded_conversation}"

        sent = self._request(
            "POST", f"{base_path}/messages",
            payload={"id": message_id, "text": prompt, "botId": bot_id},
            idempotency_key=message_key,
        )
        if sent.get("id") not in (None, message_id) or not isinstance(sent.get("queued"), bool):
            raise OpenBotError("OpenBot did not accept the requested message")

        # `after` is the caller-chosen message id, so every polled result must
        # follow this exact turn. The fresh conversation prevents older turns
        # from being mistaken for this request's answer.
        query = {"botId": bot_id, "after": message_id, "limit": 50}
        deadline = self._monotonic() + self._poll_timeout
        for attempt in range(self._poll_attempts):
            remaining = deadline - self._monotonic()
            if remaining <= 0:
                break
            page = self._request("GET", f"{base_path}/messages", query=query,
                                 timeout=min(self._timeout, remaining))
            messages = page.get("messages")
            if not isinstance(messages, list):
                raise OpenBotError("OpenBot returned an invalid message page")
            for message in messages:
                if not isinstance(message, dict):
                    continue
                if (message.get("role") == "bot" and message.get("botId") == bot_id
                        and message.get("status") == "completed"):
                    text = message.get("text")
                    if isinstance(text, str) and text.strip():
                        # Local reasoning models may finish with a truncated thought.
                        if text.lstrip().startswith("<think>"):
                            _, end, text = text.partition("</think>")
                            if not end:
                                return None
                            text = text.strip()
                        if "<think>" in text or "</think>" in text:
                            return None
                        return text or None
                    return None
                if (message.get("role") == "bot" and message.get("botId") == bot_id
                        and message.get("status") == "failed"):
                    raise OpenBotError("OpenBot Bot run failed")
            remaining = deadline - self._monotonic()
            if attempt + 1 < self._poll_attempts and self._poll_interval and remaining > 0:
                self._sleep(min(self._poll_interval, remaining))
        raise OpenBotError("OpenBot reply timed out")


HUB_ENDPOINT = "openbot-hub://local"


class HubCLI:
    """Use only this Windows user's primary OpenBot automation server."""

    def __init__(self, fresh=False):
        self.fresh = fresh

    @staticmethod
    def paths():
        return (Path(os.environ["ProgramFiles"]) / "nodejs/node.exe",
                Path(os.environ["LOCALAPPDATA"]) / "Programs/OpenBot/resources/cli/openbot-cli.mjs",
                Path(os.environ["APPDATA"]) / "OpenBot/automation")

    def _call(self, *args, prompt=None):
        try:
            node, script, folder = self.paths()
            url = urlsplit((folder / "url").read_text("utf8").strip())
            if (url.scheme != "http" or url.hostname not in ("127.0.0.1", "::1")
                    or not url.port or url.username is not None or url.query or url.fragment):
                raise ValueError()
            # The official CLI handles the token and refreshed discovery files.
            env = {k: os.environ[k] for k in ("SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
                   if k in os.environ}
            env["OPENBOT_AUTOMATION_DIR"] = str(folder)
            proc = subprocess.run([str(node), str(script), *args, "--json"], env=env,
                                  input=prompt, capture_output=True, encoding="utf8",
                                  timeout=140 if prompt is not None else 12,
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            result = json.loads(proc.stdout)
            if proc.returncode or not isinstance(result, dict) or result.get("ok") is not True:
                raise ValueError()
            return result
        except (OSError, KeyError, ValueError, subprocess.TimeoutExpired):
            raise OpenBotError("OpenBot CLI unavailable or request incomplete") from None

    def list_bots(self):
        agents = self._call("list").get("agents")
        if not isinstance(agents, list):
            raise OpenBotError("Invalid OpenBot agent list")
        return [{"bot_id": a["id"], "name": a["name"], "read_only": a.get("access") != "full"}
                for a in agents if isinstance(a, dict) and isinstance(a.get("name"), str)
                and isinstance(a.get("id"), str) and not a.get("server")
                and re.fullmatch(r"(?:agent|bot)-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", a["id"])]

    def react(self, bot_id, prompt, request_id):
        if not any(b["bot_id"] == bot_id and not b["read_only"] for b in self.list_bots()):
            raise OpenBotError("OpenBot Local scripts Full required for the selected agent")
        if self.fresh:
            self._call("agent", "new-chat", bot_id)
        result = self._call("run", bot_id, "-", "--wait", "--timeout", "2m",
                            "--id", request_id, prompt=prompt)
        agent = result.get("agent")
        if (not isinstance(agent, dict) or agent.get("id") != bot_id
                or result.get("status") != "completed"):
            raise OpenBotError("OpenBot CLI delivery not confirmed")
        answer = result.get("answer")
        if request_id.startswith("swarm-lite-"):
            if not isinstance(answer, str):
                raise OpenBotError("Missing reply-only answer")
            return answer.strip()
        if not isinstance(answer, str) or not answer.strip():
            return None
        answer = re.sub(r"^\s*<think>.*?</think>", "", answer, count=1, flags=re.S).strip()
        if "<think>" in answer or "</think>" in answer:
            return None
        return answer or None
