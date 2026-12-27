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
                result = evaluate({"pairs": [dict(case, acceptable_ids=accepted)]}, mode="baseline")
                self.assertEqual(result["pairs"], [expected])

    def test_incomplete_or_outside_images_rejected(self):
        lib = json.loads((Path(__file__).parent / "p3/library.json").read_text("utf8"))
        case = dict(case_id="1", library=lib, voice_id="v1", acceptable_ids=["a1"])
        for names in ({}, {"a1": "library.json"}, {a["id"]: "../example.json" for a in lib["assets"]}):
            with self.subTest(names=names), self.assertRaises(ValueError):
                evaluate({"pairs": [dict(case, image_paths=names)]}, Path(__file__).parent / "p3")

    @patch("media.evaluate.generate_log")
    def test_status_must_explicitly_confirm_semantics(self, generate):
        lib = json.loads((Path(__file__).parent / "example.json").read_text("utf8"))
        case = dict(case_id="1", library=lib, voice_id="v1", acceptable_ids=["a1"],
                    image_paths={"a1": "example.json"})
        for status in ({}, {"semantic_used": True}, {"semantic_used": False, "fallback_reason": None},
                       {"semantic_used": True, "fallback_reason": "incomplete_vectors"}):
            generate.side_effect = lambda *a, **kw: kw["semantic_status"].update(status)
            with self.subTest(status=status), self.assertRaisesRegex(ValueError, "无法验证"):
                evaluate({"pairs": [case]}, Path(__file__).parent)

    @patch("media.semantic.similarities", return_value={"v1": {"a1": .2}})
    @patch("media.semantic.image_vectors", return_value={"a1": 1, "a2": 1, "a3": 1})
    @patch("media.evaluate.transcribe")
    def test_one_late_start_at_limit_fails_the_whole_recording(self, transcribe, vectors, similarities):
        fixture = Path(__file__).parent / "p3" / "library.json"
        lib = json.loads(fixture.read_text(encoding="utf-8"))
        pairs = [dict(case_id=str(i), library=lib, voice_id="v1", acceptable_ids=["a1"])
                 for i in range(20)]
        recordings = [dict(case_id=str(i), wav="sample.wav", spoken="你好",
                           timestamps_ms=[[0, 200], [200, 500]]) for i in range(10)]
        exact = dict(clean_text="你好。", timestamps_ms=[[0, 200], [200, 500]])
        cases = dict(pairs=pairs, recordings=recordings)
        transcribe.return_value = exact
        with self.assertRaises(ValueError):
            evaluate(cases)
        self.assertFalse(evaluate(cases, mode="baseline")["passed"])
        for pair in pairs:
            pair["image_paths"] = {a["id"]: fixture.name for a in lib["assets"]}
        with self.assertRaises(ValueError):
            evaluate(dict(cases, pairs=pairs[:-1] + [dict(pairs[-1], image_paths=None)]), fixture.parent)
        for offset in (149, 150):
            with self.subTest(offset=offset):
                shifted = dict(exact, timestamps_ms=[[0, 200], [200 + offset, 500]])
                transcribe.side_effect = [exact] * 9 + [shifted]
                result = evaluate(cases, fixture.parent)
                self.assertEqual(result["max_errors_ms"], [0] * 9 + [offset])
                self.assertEqual(result["passed"], offset < 150)

    def test_cli_keeps_model_notices_out_of_json(self):
        fixture = Path(__file__).parent / "p3" / "library.json"

        def noisy_model(*args, **kwargs):
            print("model ready")
            return {"passed": False}

        with (patch("sys.argv", ["media.evaluate", str(fixture)]),
              patch("media.evaluate.evaluate", side_effect=noisy_model),
              patch("sys.stdout", new_callable=io.StringIO) as output,
              patch("sys.stderr", new_callable=io.StringIO) as notices):
            main()
        self.assertEqual(json.loads(output.getvalue()), {"passed": False})
        self.assertIn("model ready", notices.getvalue())
