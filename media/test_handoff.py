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

    def test_text_first_fixture(self):
        fixture = Path(__file__).parent / "p3/text.json"
        doc = Journal.model_validate_json(fixture.read_text("utf8"))
        self.assertEqual((doc.photo_count, doc.voice_count), (1, 2))
        self.assertEqual([e.layout for e in doc.days[0].entries], ["text", "text"])

    @unittest.skipUnless((Path(__file__).parents[1] / "server/journal.py").exists(),
                         "requires P3 checkout")
    def test_p3_text_first_template(self):
        from server.journal import groups, read_journal
        from server.render import TEMPLATES

        fixture = Path(__file__).parent / "p3/text.json"
        doc = read_journal(Journal, json.loads(fixture.read_text("utf8")))
        html = TEMPLATES.get_template("journal.html").render(
            journal=doc, photos={"a1": "0.jpg"}, groups=groups)
        self.assertEqual(html.count("<img "), 1)
        self.assertEqual(html.count("<time "), 1)
        self.assertEqual(html.count("<blockquote>"), 2)
        for entry in doc["days"][0]["entries"]:
            self.assertEqual(html.count(entry["text"]), 1)
            self.assertLess(html.index(entry["text"]), html.index("<img "))
