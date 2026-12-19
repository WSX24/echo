import json
import unittest
from pathlib import Path

from media import Journal, generate_log


class HandoffTest(unittest.TestCase):
    def test_p3_fixture(self):
        root = Path(__file__).parent / "p3"
        snapshot = json.loads((root / "library.json").read_text("utf8"))
        expected = json.loads((root / "journal.json").read_text("utf8"))
        Journal.model_validate(expected)
        self.assertEqual(generate_log(snapshot), expected)
        entries = [entry for day in expected["days"] for entry in day["entries"]]
        self.assertEqual([entry["layout"] for entry in entries], ["full", "split"])
