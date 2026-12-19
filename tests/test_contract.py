"""The plugin's own check of the observation contract against the shared examples Fleet's
Zod schemas are held to: both must reach the same verdict on every file."""

import copy
import json
import unittest

from tests.support import examples, part


class SharedExamples(unittest.TestCase):
    def setUp(self):
        self.contract = part("contract")
        self.cases = json.loads((examples() / "cases.json").read_text("utf-8"))["cases"]

    def verdict(self, kind, body):
        check = {"report": self.contract.check_report, "enrol": self.contract.check_enrolment}
        try:
            check[kind](body)
        except self.contract.ContractError:
            return False
        return True

    def test_every_example_gets_its_listed_verdict(self):
        listed = {case["file"] for case in self.cases}
        present = {p.name for p in examples().glob("*.json")} - {"cases.json"}
        self.assertEqual(listed, present)
        for case in self.cases:
            with self.subTest(case["file"]):
                body = json.loads((examples() / case["file"]).read_text("utf-8"))
                self.assertEqual(self.verdict(case["kind"], body), case["valid"])

    def test_each_field_is_required_and_checked(self):
        valid = json.loads((examples() / "report.valid.json").read_text("utf-8"))

        def walk(value, path=()):
            if isinstance(value, dict):
                for key, child in value.items():
                    yield path + (key,)
                    yield from walk(child, path + (key,))
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    yield from walk(child, path + (index,))

        paths = list(walk(valid))
        self.assertGreater(len(paths), 50)
        for path in paths:
            for change in ("missing", "a sentence, with spaces"):
                with self.subTest(path=path, change=change):
                    body = copy.deepcopy(valid)
                    parent = body
                    for key in path[:-1]:
                        parent = parent[key]
                    if change == "missing":
                        del parent[path[-1]]
                    else:
                        parent[path[-1]] = change
                    self.assertFalse(self.verdict("report", body))

    def test_an_error_names_the_place_and_never_the_value(self):
        body = json.loads((examples() / "report.valid.json").read_text("utf-8"))
        body["inventory"]["model"]["model"] = "SECRET value"
        with self.assertRaises(self.contract.ContractError) as caught:
            self.contract.check_report(body)
        self.assertEqual(str(caught.exception), "body.inventory.model.model: pattern")

    def test_a_trailing_newline_does_not_pass_a_pattern(self):
        self.assertFalse(self.contract.matches(self.contract.NAME, "skill\n"))
        self.assertFalse(self.contract.matches(self.contract.OBSERVE_TOKEN, "fleetobs_" + "a" * 43 + "\n"))


if __name__ == "__main__":
    unittest.main()
