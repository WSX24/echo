"""Regression tests for the P4 acceptance rules, using synthetic fixtures."""
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from media.evaluate import evaluate, main


class AcceptanceTests(unittest.TestCase):
    def test_second_photo_must_also_be_accepted(self):
        fixture = Path(__file__).parent / "p3" / "library.json"
        library = json.loads(fixture.read_text(encoding="utf-8"))
        case = dict(case_id="pair", library=library, voice_id="v2")
        for accepted, expected in [(["a2"], False), (["a3"], False), (["a2", "a3"], True)]:
            with self.subTest(accepted=accepted):
                result = evaluate({"pairs": [dict(case, acceptable_ids=accepted)]})
                self.assertEqual(result["pairs"], [expected])

    @patch("media.evaluate.transcribe")
    def test_one_late_start_at_limit_fails_the_whole_recording(self, transcribe):
        fixture = Path(__file__).parent / "p3" / "library.json"
        lib = json.loads(fixture.read_text(encoding="utf-8"))
        pairs = [dict(case_id=str(i), library=lib, voice_id="v1", acceptable_ids=["a1"])
                 for i in range(20)]
        recordings = [dict(case_id=str(i), wav="sample.wav", spoken="你好",
                           timestamps_ms=[[0, 200], [200, 500]]) for i in range(10)]
        exact = dict(clean_text="你好。", timestamps_ms=[[0, 200], [200, 500]])
        for offset in (149, 150):
            with self.subTest(offset=offset):
                shifted = dict(exact, timestamps_ms=[[0, 200], [200 + offset, 500]])
                transcribe.side_effect = [exact] * 9 + [shifted]
                result = evaluate(dict(pairs=pairs, recordings=recordings))
                self.assertEqual(result["max_errors_ms"], [0] * 9 + [offset])
                self.assertEqual(result["passed"], offset < 150)

    def test_cli_keeps_model_notices_out_of_json(self):
        fixture = Path(__file__).parent / "p3" / "library.json"

        def noisy_model(*args):
            print("model ready")
            return {"passed": False}

        with (patch("sys.argv", ["media.evaluate", str(fixture)]),
              patch("media.evaluate.evaluate", side_effect=noisy_model),
              patch("sys.stdout", new_callable=io.StringIO) as output,
              patch("sys.stderr", new_callable=io.StringIO) as notices):
            main()
        self.assertEqual(json.loads(output.getvalue()), {"passed": False})
        self.assertIn("model ready", notices.getvalue())
