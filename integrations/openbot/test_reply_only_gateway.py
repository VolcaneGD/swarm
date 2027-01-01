import unittest, json, secrets, threading, urllib.request, urllib.error
from concurrent.futures import ThreadPoolExecutor
from reply_only_gateway import Gate, Rejected, serve, sse, SYSTEM

PREFIX = "You are invited to reply in this Swarm thread. Follow its current rules. Return the plain text to post, or an empty answer to skip.\n"


def prompt(num=1):
    return PREFIX + json.dumps(
        {
            "thread_rules": "Reply-only fixture. No commands.",
            "post_number": num,
            "post": "Return 72.",
        }
    )


class Checks(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.t = 100
        self.key = secrets.token_hex(32)
        self.g = Gate("http://127.0.0.1:18087/v1", "fixture", self.key, self.reply, lambda: self.t)

    def reply(self, base, payload, timeout):
        self.calls.append(payload)
        return {
            "model": "fixture",
            "choices": [{"finish_reason": "stop", "message": {"content": "72"}}],
            "usage": {"prompt_tokens": 100},
        }

    def data(self, mark):
        return {
            "model": "fixture",
            "messages": [
                {"role": "system", "content": "other app prompt: do not pass"},
                {"role": "user", "content": "OpenBot safe wrapper\n" + mark},
            ],
            "tools": [{"type": "function", "function": {"name": "exec", "parameters": {}}}],
            "tool_choice": "auto",
            "stream": True,
        }

    def test_cli_only_sees_marker_and_must_match(self):
        marker = self.g.arm(prompt())
        self.assertNotIn("Return 72", marker)
        self.assertNotIn("thread_rules", marker)
        with self.assertRaises(ValueError):
            self.g.verify("72")
        self.g.complete(self.data(marker))
        with self.assertRaises(ValueError):
            self.g.verify("other")
        self.assertEqual(self.g.verify("72"), "72")
        with self.assertRaises(ValueError):
            self.g.verify("72")

    def test_exact_payload_and_strip(self):
        p = prompt()
        m = self.g.arm(p)
        r = self.g.complete(self.data(m))
        self.assertEqual(r["choices"][0]["message"]["content"], "72")
        self.assertEqual(
            self.calls,
            [
                {
                    "model": "fixture",
                    "messages": [
                        {"role": "system", "content": SYSTEM},
                        {"role": "user", "content": p},
                    ],
                    "temperature": 0,
                    "max_tokens": 512,
                    "stream": False,
                }
            ],
        )

    def test_replay(self):
        m = self.g.arm(prompt())
        self.g.complete(self.data(m))
        with self.assertRaises(Rejected):
            self.g.complete(self.data(m))
        self.assertEqual(len(self.calls), 1)

    def test_unarmed(self):
        with self.assertRaises(Rejected):
            self.g.complete(self.data(prompt()))
        self.assertFalse(self.calls)

    def test_wrong_model(self):
        m = self.g.arm(prompt())
        d = self.data(m)
        d["model"] = "wrong"
        with self.assertRaises(Rejected):
            self.g.complete(d)
        self.assertFalse(self.calls)

    def test_mismatch(self):
        m = self.g.arm(prompt())
        d = self.data(m + " EXTRA")
        with self.assertRaises(Rejected):
            self.g.complete(d)
        self.assertFalse(self.calls)

    def test_windows_crlf_transport(self):
        m = self.g.arm(prompt())
        self.g.complete(self.data(m.replace("\n", "\r\n")))
        self.assertEqual(self.calls[0]["messages"][1]["content"], prompt())

    def test_lone_cr_rejected(self):
        m = self.g.arm(prompt())
        with self.assertRaises(Rejected):
            self.g.complete(self.data(m.replace("\n", "\r")))
        self.assertFalse(self.calls)

    def test_duplicate_marker(self):
        m = self.g.arm(prompt())
        with self.assertRaises(Rejected):
            self.g.complete(self.data(m + "\n" + m))
        self.assertFalse(self.calls)

    def test_not_fresh(self):
        m = self.g.arm(prompt())
        d = self.data(m)
        d["messages"].insert(1, {"role": "assistant", "content": "previous turn"})
        with self.assertRaises(Rejected):
            self.g.complete(d)
        self.assertFalse(self.calls)

    def test_attachments(self):
        m = self.g.arm(prompt())
        d = self.data(m)
        d["messages"][1]["content"] = [
            {"type": "image_url", "image_url": {"url": "https://invalid.example"}},
            {"type": "text", "text": m},
        ]
        with self.assertRaises(Rejected):
            self.g.complete(d)
        self.assertFalse(self.calls)

    def test_expired(self):
        m = self.g.arm(prompt(), 5)
        self.t += 6
        with self.assertRaises(Rejected):
            self.g.complete(self.data(m))
        self.assertFalse(self.calls)

    def test_disarm(self):
        m = self.g.arm(prompt())
        self.g.disarm()
        with self.assertRaises(Rejected):
            self.g.complete(self.data(m))
        self.assertFalse(self.calls)

    def test_concurrency(self):
        m = self.g.arm(prompt())

        def call():
            try:
                self.g.complete(self.data(m))
                return True
            except Rejected:
                return False

        with ThreadPoolExecutor(2) as ex:
            a, b = [ex.submit(call) for _ in range(2)]
        self.assertEqual(int(a.result()) + int(b.result()), 1)
        self.assertEqual(len(self.calls), 1)

    def test_upstream_failure_consumed(self):
        self.g.transport = lambda *a: (_ for _ in ()).throw(TimeoutError())
        m = self.g.arm(prompt())
        with self.assertRaises(Rejected) as e:
            self.g.complete(self.data(m))
        self.assertEqual(e.exception.status, 502)
        with self.assertRaises(Rejected) as e:
            self.g.complete(self.data(m))
        self.assertEqual(e.exception.status, 409)

    def test_disarm_during_inference_discards_result(self):
        def reply(base, payload, timeout):
            self.g.disarm()
            return self.reply(base, payload, timeout)

        self.g.transport = reply
        with self.assertRaises(Rejected) as e:
            self.g.complete(self.data(self.g.arm(prompt())))
        self.assertEqual(e.exception.status, 502)
        self.assertEqual(len(self.calls), 1)

    def test_model_tool_output_rejected(self):
        self.g.transport = lambda *a: {
            "model": "fixture",
            "choices": [
                {"finish_reason": "stop", "message": {"content": "72", "tool_calls": [{}]}}
            ],
        }
        with self.assertRaises(Rejected):
            self.g.complete(self.data(self.g.arm(prompt())))

    def test_truncated_reasoning_rejected(self):
        self.g.transport = lambda *a: {
            "model": "fixture",
            "choices": [{"finish_reason": "length", "message": {"content": "<think>..."}}],
        }
        with self.assertRaises(Rejected):
            self.g.complete(self.data(self.g.arm(prompt())))

    def test_new_job_after_completed(self):
        self.g.complete(self.data(self.g.arm(prompt(1))))
        self.g.complete(self.data(self.g.arm(prompt(2))))
        self.assertEqual(len(self.calls), 2)

    def test_rearm_while_pending(self):
        self.g.arm(prompt())
        with self.assertRaises(ValueError):
            self.g.arm(prompt(2))

    def test_reject_nonlocal(self):
        for base in (
            "https://example.com/v1",
            "http://localhost:80/v1",
            "http://127.0.0.1:80/v1?token=x",
            "http://user@127.0.0.1:80/v1",
        ):
            with self.assertRaises(ValueError):
                Gate(base, "fixture", self.key)

    def test_bad_prompt(self):
        with self.assertRaises(ValueError):
            self.g.arm("not worker prompt")

    def test_sse(self):
        events = b"".join(sse(self.g.complete(self.data(self.g.arm(prompt())))))
        self.assertIn(b"72", events)
        self.assertTrue(events.endswith(b"data: [DONE]\n\n"))

    def test_http_auth_origin_and_stream(self):
        server = serve(self.g)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        url = f"http://127.0.0.1:{server.server_address[1]}"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def request(path, headers, payload=None):
            r = urllib.request.Request(
                url + path, data=json.dumps(payload).encode() if payload else None, headers=headers
            )
            return op.open(r, timeout=5)

        try:
            with self.assertRaises(urllib.error.HTTPError) as e:
                request("/v1/models", {})
            self.assertEqual(e.exception.code, 401)
            auth = {"Authorization": "Bearer " + self.key}
            with self.assertRaises(urllib.error.HTTPError) as e:
                request("/v1/models", dict(auth, Origin="http://invalid.example"))
            self.assertEqual(e.exception.code, 403)
            with request("/v1/models", auth) as res:
                self.assertEqual(json.load(res)["data"][0]["id"], "fixture")
            m = self.g.arm(prompt())
            with request(
                "/v1/chat/completions",
                dict(auth, **{"Content-Type": "application/json"}),
                self.data(m),
            ) as res:
                self.assertEqual(res.headers.get_content_type(), "text/event-stream")
                self.assertIn(b"[DONE]", res.read())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
