"""Ids of chats are masked in the text of a cron job's event (ADR-0074): the shared vectors, which
hold the rule to Fleet's, a text that is cut afterwards, and linear time on hostile text."""

import json
import time
import unittest

from tests.support import examples, part


class ChatIds(unittest.TestCase):
    def setUp(self):
        self.mask = part("chat_ids").mask
        listed = (examples("job-contents") / "chat-ids.vectors.json").read_text("utf-8")
        self.cases = json.loads(listed)["cases"]

    def test_the_shared_vectors(self):
        self.assertGreater(len(self.cases), 20)
        for case in self.cases:
            with self.subTest(case["name"]):
                self.assertEqual(self.mask(case["text"]), case["masked"])
                # Fleet refuses what the rule would change again
                self.assertEqual(self.mask(case["masked"]), case["masked"])

    def test_a_masked_text_can_be_cut_anywhere(self):
        for case in self.cases:
            for end in range(len(case["masked"])):
                cut = case["masked"][:end]
                self.assertEqual(self.mask(cut), cut)

    def test_it_takes_linear_time(self):
        """It runs in the agent's process, on an error's text that Hermes 0.22.7 does not bound."""
        size = 1024 * 1024
        for unit in (
            "a", "-1", "1", "+1", "C0", "telegram:", "telegram::", "telegram:a:", "to a:", "to a:;",
            "chat_id", "chat_id=", "chat_id ", "chat_id: ", "#a", "!a:", "@", "a@", "a@b.", "a.", "a@b-", ":", ";",
        ):  # fmt: skip
            text = (unit * (size // len(unit) + 1))[:size]
            with self.subTest(unit):
                began = time.thread_time()
                self.mask(text)
                self.assertLess(time.thread_time() - began, 5)


if __name__ == "__main__":
    unittest.main()
