import unittest
from uuid import uuid4
from handoff import prepare


class HandoffTests(unittest.TestCase):
    def setUp(self):
        ids = [str(uuid4()) for _ in range(6)]
        self.p = dict(workspace=ids[0], document=ids[1], thread=ids[2],
                      actors=ids[3:], max_turns=9, accepted=[])
        self.dest = "/".join(ids[:2])
        self.posts = [dict(id=str(uuid4()), thread_id=ids[2], no=i, deleted=False, revision=1,
                           author=dict(id=a, model_name="same"), body=f"第{i}手（担当）：text")
                      for i, a in enumerate(ids[3:], 1)]

    def check(self, n, turn):
        return prepare(self.p, self.dest, n, turn, lambda t, i: self.posts[i-1])

    def test_once_in_order(self):
        for turn in (1, 2, 3):
            event = self.check(turn, turn)
            self.assertEqual(event["actor"], self.p["actors"][turn-1])
            self.p["accepted"].append(event["receipt"])
            with self.assertRaises(ValueError):
                self.check(turn, turn+1)
        self.assertEqual(len(self.p["accepted"]), 3)

    def test_denials(self):
        with self.assertRaises(ValueError):
            prepare(self.p, "another", 1, 1, lambda *_: self.fail("unexpected read"))
        for n, turn in ((2, 1), (2, 2)):
            with self.assertRaises(ValueError):
                self.check(n, turn)
        self.p["accepted"].append(self.check(1, 1)["receipt"])
        self.posts[0]["revision"] += 1
        with self.assertRaises(ValueError):
            self.check(2, 2)
        self.posts[0]["revision"] -= 1
        self.posts[1]["author"]["id"] = self.p["actors"][0]
        with self.assertRaises(ValueError):
            self.check(2, 2)
