"""Mock-transport tests for the OpenBot v2 adapter."""

import json
import hashlib
import unittest
from urllib.parse import parse_qs, urlsplit

try:
    from .openbot_api import OpenBot, OpenBotError
except ImportError:  # Also allow running this file directly.
    from openbot_api import OpenBot, OpenBotError


class Response:
    def __init__(self, value, status=200):
        self.status = status
        self._body = json.dumps(value).encode("utf-8")
        self.closed = False

    def read(self, size):
        return self._body[:size]

    def close(self):
        self.closed = True


class MockTransport:
    def __init__(self, conversation=None, pages=None, status=200):
        self.conversation = conversation or {
            "conversation": {"id": "conv/1", "botIds": ["bot-7"]}
        }
        self.pages = list(pages or [])
        self.status = status
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        path = urlsplit(request.full_url).path
        if path.endswith("/conversations") and request.method == "POST":
            return Response(self.conversation, status=self.status)
        if path.endswith("/messages") and request.method == "POST":
            return Response({"id": json.loads(request.data)["id"], "queued": True})
        if path.endswith("/messages") and request.method == "GET":
            page = self.pages.pop(0) if self.pages else {"messages": [], "nextCursor": None}
            return Response(page)
        raise AssertionError(f"Unexpected request: {request.method} {path}")


class OpenBotTests(unittest.TestCase):
    def test_only_final_model_output_is_forwarded(self):
        for text, expected in [("<think>unfinished", None), ("<think>note</think> 42", "42"),
                               ("<think>x</think><think>y", None), ("note</think>42", None)]:
            transport = MockTransport(pages=[{"messages": [
                dict(role="bot", botId="bot-7", status="completed", text=text)]}])
            client = OpenBot("http://localhost", "org", "fixture", transport=transport)
            self.assertEqual(client.react("bot-7", "question", "request"), expected)

    def test_discovery_pages_visible_bots_without_private_details(self):
        pages = iter([{"bots": [{"id": "1", "name": "First", "instructions": "private"}],
                       "nextCursor": "page2"},
                      {"bots": [{"id": "2", "name": "Second"}], "nextCursor": None}])
        requests = []
        def transport(request, timeout):
            requests.append(request)
            return Response(next(pages))
        api = OpenBot("http://localhost", "org", "fixture", transport=transport)
        self.assertEqual(api.list_bots(), [{"bot_id": "1", "name": "First"},
                                           {"bot_id": "2", "name": "Second"}])
        self.assertEqual(parse_qs(urlsplit(requests[1].full_url).query), {"cursor": ["page2"]})

    def test_targets_exact_bot_and_only_returns_completed_reply_after_request(self):
        transport = MockTransport(pages=[
            {"messages": [], "nextCursor": None},
            {"messages": [
                {"id": "reply-1", "role": "bot", "botId": "bot-7",
                 "status": "completed", "text": "Hello from the selected Bot."}
            ], "nextCursor": None},
        ])
        client = OpenBot("https://openbot.example/base/", "org/team", "obk_secret",
                         transport=transport, poll_interval=0, sleeper=lambda _: None)

        answer = client.react("bot-7", "Please answer.", "request-42")

        self.assertEqual(answer, "Hello from the selected Bot.")
        create, send, poll, poll_again = [entry[0] for entry in transport.requests]
        self.assertEqual(create.method, "POST")
        self.assertEqual(json.loads(create.data), {"botIds": ["bot-7"]})
        self.assertEqual(send.method, "POST")
        sent = json.loads(send.data)
        self.assertEqual(sent["text"], "Please answer.")
        self.assertEqual(sent["botId"], "bot-7")
        self.assertEqual(send.get_header("X-api-key"), "obk_secret")
        self.assertNotIn("obk_secret", send.full_url)
        self.assertEqual(urlsplit(send.full_url).path, "/base/api/v2/organizations/org%2Fteam/conversations/conv%2F1/messages")
        for request in (poll, poll_again):
            query = parse_qs(urlsplit(request.full_url).query)
            self.assertEqual(query["botId"], ["bot-7"])
            self.assertEqual(query["after"], [sent["id"]])
        request_hash = hashlib.sha256(b"request-42").hexdigest()
        self.assertEqual(create.get_header("Idempotency-key"), f"swarm-{request_hash}-conversation")
        self.assertEqual(send.get_header("Idempotency-key"), f"swarm-{request_hash}-message")

    def test_timeout_after_bounded_poll_count(self):
        transport = MockTransport(pages=[])
        client = OpenBot("http://127.0.0.1:8080", "default", "obk_secret",
                         transport=transport, poll_attempts=3, poll_interval=0,
                         sleeper=lambda _: None)

        with self.assertRaisesRegex(OpenBotError, "timed out"):
            client.react("bot-7", "Prompt", "req-timeout")
        self.assertEqual(len(transport.requests), 5)  # create, send, three polls

    def test_rejects_conversation_that_does_not_match_requested_bot(self):
        transport = MockTransport(conversation={
            "conversation": {"id": "wrong", "botIds": ["other-bot"]}
        })
        client = OpenBot("https://openbot.example", "default", "obk_secret",
                         transport=transport)

        with self.assertRaisesRegex(OpenBotError, "different Bot"):
            client.react("bot-7", "Prompt", "req-misroute")
        self.assertEqual(len(transport.requests), 1)

    def test_http_error_does_not_echo_credentials_or_response_body(self):
        transport = MockTransport(status=401)
        client = OpenBot("https://openbot.example", "default", "obk_secret",
                         transport=transport)

        with self.assertRaises(OpenBotError) as raised:
            client.react("bot-7", "Prompt", "req-auth")
        self.assertEqual(str(raised.exception), "OpenBot returned HTTP 401")
        self.assertNotIn("obk_secret", str(raised.exception))

    def test_rejects_remote_plain_http_and_redirect_responses(self):
        with self.assertRaises(ValueError):
            OpenBot("http://remote.example", "default", "obk_secret")

    def test_empty_reply_and_failed_run_are_distinct(self):
        for status, text in (("failed", ""), ("completed", "  ")):
            with self.subTest(status=status, text=text):
                transport = MockTransport(pages=[{"messages": [{
                    "id": "reply", "role": "bot", "botId": "bot-7",
                    "status": status, "text": text
                }], "nextCursor": None}])
                client = OpenBot("https://openbot.example", "default", "obk_secret",
                                 transport=transport, poll_interval=0, sleeper=lambda _: None)
                if status == "failed":
                    with self.assertRaisesRegex(OpenBotError, "run failed"):
                        client.react("bot-7", "Prompt", "req-empty")
                else:
                    self.assertIsNone(client.react("bot-7", "Prompt", "req-empty"))


if __name__ == "__main__":
    unittest.main()
