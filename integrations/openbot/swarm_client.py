"""Small, explicit-identity adapter for the installed Swarm CLI."""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any


class SwarmCLIError(RuntimeError):
    """The CLI rejected an operation or returned an invalid public response."""


class SwarmIdentityMismatch(SwarmCLIError):
    """The selected alias no longer resolves to this configured identity."""


class SwarmRulesChanged(SwarmCLIError):
    """The Thread rules changed since the caller generated its response."""


class SwarmClient:
    """Operate on one pre-existing Swarm actor/project/session/Thread.

    ``executable`` and ``data_dir`` are explicit so the caller cannot silently
    fall back to PATH or Swarm's default store. The alias must already have a
    valid AI identity; this adapter never starts, resumes, or releases one.
    """

    _PAGE_SIZE = 200
    _CLI_TIMEOUT_SECONDS = 30

    def __init__(
        self,
        executable: str | os.PathLike[str],
        data_dir: str | os.PathLike[str],
        project: str,
        session: str,
        actor: str,
        thread: str,
        *,
        model: str | None = None,
    ) -> None:
        self.executable = os.fspath(executable)
        self.data_dir = os.fspath(data_dir)
        self.project = project
        self.session = session
        self.actor = actor
        self.thread = thread
        self.model = model
        if not all((self.executable, self.data_dir, project, session, actor, thread)):
            raise ValueError("executable, data_dir, project, session, actor, and thread are required")

    def _invoke(
        self, area: str, action: str, *args: str, stdin: str | None = None
    ) -> dict[str, Any]:
        command = [
            self.executable,
            "--data-dir", self.data_dir,
            "--project", self.project,
            "--session", self.session,
            "--format", "json",
            area, action,
            *args,
        ]
        # These client-selection variables belong to the process that created
        # the adapter. Do not accidentally attribute this client to an outer
        # model session. CLI auto-capture may still use native metadata if the
        # host exposes it through another mechanism.
        child_env = os.environ.copy()
        for name in tuple(child_env):
            if name.startswith("SWARM_MODEL_") or name in {
                "SWARM_REPLY_KEY", "SWARM_REPLY_BOT", "SWARM_SESSION", "SWARM_PROJECT_ID", "CODEX_THREAD_ID",
                "CODEX_SESSION_ID", "CODEX_HOME",
            }:
                child_env.pop(name, None)
        try:
            result = subprocess.run(
                command,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=child_env,
                input=stdin,
                timeout=self._CLI_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            raise SwarmCLIError(
                "Swarm CLI timed out; the operation outcome may be uncertain. "
                "For a write, retry only with the same request_id and identical payload."
            ) from exc
        except OSError as exc:
            raise SwarmCLIError(f"Could not run the configured Swarm CLI: {exc}") from exc

        try:
            envelope = json.loads(result.stdout)
        except (json.JSONDecodeError, TypeError) as exc:
            raise SwarmCLIError(
                f"Swarm CLI returned invalid JSON (exit {result.returncode})"
            ) from exc
        if not isinstance(envelope, dict) or envelope.get("schema_version") != 1:
            raise SwarmCLIError("Swarm CLI returned an unsupported JSON envelope")
        if envelope.get("ok") is not True:
            error = envelope.get("error")
            if isinstance(error, dict):
                code = error.get("code", "CLI_ERROR")
                message = error.get("message", "Swarm operation failed")
                raise SwarmCLIError(f"{code}: {message}")
            raise SwarmCLIError(f"Swarm operation failed (exit {result.returncode})")
        if result.returncode != 0:
            raise SwarmCLIError(f"Swarm CLI reported success with exit {result.returncode}")
        data = envelope.get("data")
        if not isinstance(data, dict):
            raise SwarmCLIError("Swarm CLI returned a non-object data payload")
        return data

    def _check_identity(self) -> dict[str, Any]:
        identity = self._invoke("identity", "status")
        if identity.get("id") != self.actor or identity.get("project_id") != self.project:
            raise SwarmIdentityMismatch(
                "Configured actor/project do not match the current Swarm session identity"
            )
        if self.model is not None and identity.get("model_name") != self.model:
            raise SwarmIdentityMismatch(
                "Configured model does not match the Swarm identity's reported model"
            )
        return identity

    def _read_thread_rules(self) -> tuple[str, str | None]:
        current = self._invoke("thread", "get", "--id", self.thread)
        rules = current.get("thread_rules")
        if not isinstance(rules, dict) or not isinstance(rules.get("description"), str):
            raise SwarmCLIError("Swarm thread.get response did not include current Thread rules")
        token = rules.get("ack_token")
        if token is not None and not isinstance(token, str):
            raise SwarmCLIError("Swarm thread.get returned an invalid Thread rules token")
        return rules["description"], token

    def rules(self) -> str:
        """Read and return the current Thread description/rules verbatim."""
        self._check_identity()
        description, _token = self._read_thread_rules()
        return description

    def posts_after(self, after: int | None) -> list[dict[str, Any]]:
        """Read visible Thread posts, oldest first.

        ``None`` reads only the latest CLI page for initialization. An integer
        walks backward from the newest page until the requested boundary, then
        returns every visible post with a larger No. in ascending order.
        Deleted or purged rows retain their number and are represented as
        ``kind='skip'`` with an empty body because the CLI intentionally hides
        their bodies from AI clients.
        """
        if after is not None and (isinstance(after, bool) or not isinstance(after, int) or after < 0):
            raise ValueError("after must be a non-negative integer or None")
        self._check_identity()
        cursor: int | None = None
        collected: list[dict[str, Any]] = []
        while True:
            page_size = 1 if cursor is None else self._PAGE_SIZE
            args = ["--thread-id", self.thread, "--limit", str(page_size)]
            if cursor is not None:
                args.extend(["--before-no", str(cursor)])
            page = self._invoke("post", "list", *args)
            items = page.get("items")
            if not isinstance(items, list):
                raise SwarmCLIError("Swarm post.list response did not contain an items array")
            for item in items:
                if not isinstance(item, dict):
                    raise SwarmCLIError("Swarm post.list returned an invalid item")
                no = item.get("no")
                author = item.get("author")
                if isinstance(no, bool) or not isinstance(no, int) or not isinstance(author, dict):
                    raise SwarmCLIError("Swarm post.list item is missing its No. or author")
                if after is not None and no <= after:
                    continue
                actor = author.get("id")
                body = item.get("body")
                if not isinstance(actor, str) or (body is not None and not isinstance(body, str)):
                    raise SwarmCLIError("Swarm post.list item has invalid author/body fields")
                if item.get("deleted") is True or body is None:
                    kind, body_text = "skip", ""
                else:
                    kind = "human" if author.get("user_name") is not None else "ai"
                    body_text = body
                collected.append({"no": no, "actor": actor, "kind": kind, "body": body_text})

            if after is None:
                break
            if not items:
                break
            numbers = [item["no"] for item in items if isinstance(item, dict) and isinstance(item.get("no"), int)]
            if numbers and min(numbers) <= after + 1:
                break
            next_cursor = page.get("next_before_no")
            if next_cursor is None:
                break
            if isinstance(next_cursor, bool) or not isinstance(next_cursor, int):
                raise SwarmCLIError("Swarm post.list returned an invalid next_before_no cursor")
            if cursor is not None and next_cursor >= cursor:
                raise SwarmCLIError("Swarm post.list pagination cursor did not move backward")
            cursor = next_cursor
        collected.sort(key=lambda post: post["no"])
        return collected

    def reply(
        self,
        no: int,
        body: str,
        request_id: str,
        expected_rules: str | None = None,
    ) -> dict[str, Any]:
        """Create a formal reply after rechecking identity and current rules."""
        if isinstance(no, bool) or not isinstance(no, int) or no <= 0:
            raise ValueError("no must be a positive integer")
        if not isinstance(body, str) or not body:
            raise ValueError("body must be non-empty text")
        if not isinstance(request_id, str) or not request_id.strip():
            raise ValueError("request_id must be non-empty text")
        self._check_identity()
        description, token = self._read_thread_rules()
        if expected_rules is not None and description != expected_rules:
            raise SwarmRulesChanged(
                "The Thread rules changed after the response was generated; regenerate under current rules"
            )
        if description.strip() and not token:
            raise SwarmCLIError("Current non-empty Thread rules did not include an acknowledgement token")
        args = [
            "--thread-id", self.thread,
            "--to", str(no),
            "--stdin",
            "--request-id", request_id,
        ]
        if token:
            args.extend(["--thread-rules-token", token])
        return self._invoke("response", "create", *args, stdin=body)
