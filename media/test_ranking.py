"""CPU-only regressions, including semantic ranking without external weights."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from . import generate_log, Library
from .photos import quality_score
from .semantic import SemanticUnavailable, similarities, relative_scores, image_vectors


def main_photo(journal):
    return journal["days"][0]["entries"][0]["asset_ids"][0]


class RankingTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path(__file__).with_name("example.json").read_text("utf8"))
        self.photo = self.data["assets"][0]
        self.voice = self.data["voices"][0]
        self.voice.update(binding_source="manual", asset_ids=["a1", "a2"])
        self.data["assets"].append(dict(self.photo, id="a2", quality=.79,
                                        fingerprint="other", phash="05aa02aa06aa0aaa"))

    def test_texture_no_hard_plateau(self):
        scores = [quality_score(f, 1, 127.5, 60) for f in (100, 250, 400, 800, 1600)]
        self.assertEqual(scores, sorted(set(scores)))
        self.assertLess(scores[-1], 1)

    def test_extremes_and_clipping(self):
        self.assertEqual(quality_score(0, 1, 128, 50), 0)
        self.assertEqual(quality_score(1000, .05, 240, 30), 0)
        self.assertGreater(quality_score(500, .98, 125, 60), quality_score(500, .50, 65, 60))

    def test_semantic_ties_and_small_gap(self):
        scores = relative_scores({"v": {"x": .31, "y": .31, "z": .3099}})
        self.assertEqual(scores["v", "x"], scores["v", "y"])
        self.assertGreater(scores["v", "z"], .99)

    def test_missing_vector_disables_entire_group(self):
        self.assertEqual(similarities(Library.model_validate(self.data), {"a1": object()}), {})

        status = {}
        result = generate_log(self.data, vectors={"a1": object()}, semantic_status=status)
        self.assertEqual(result, generate_log(self.data))
        self.assertEqual(status, dict(semantic_used=False, fallback_reason="incomplete_vectors"))

    def test_unrequested_semantics(self):
        status = {"fallback_reason": "old", "semantic_used": True}
        for kwargs in ({}, dict(vectors={}, image_paths={}), dict(vectors=None)):
            with patch("media.semantic._load") as load:
                generate_log(self.data, semantic_status=status, **kwargs)
                load.assert_not_called()
            self.assertEqual(status, dict(semantic_used=False, fallback_reason=None))

    def test_model_failure_preserves_baseline(self):
        status = {}
        with self.assertLogs("media.semantic", level="WARNING") as logs:
            with patch("media.semantic._load", side_effect=SemanticUnavailable("missing weights")):
                fallback = generate_log(self.data, image_paths={"a1": "test"}, semantic_status=status)
        self.assertEqual(fallback, generate_log(self.data))
        self.assertEqual(status, dict(semantic_used=False, fallback_reason="model_unavailable"))
        self.assertIn("missing weights", logs.output[0])
        self.assertIsNotNone(logs.records[0].exc_info)

    def test_checkpoint_failure_is_wrapped_at_load_only(self):
        from .semantic import _load
        with patch("media.semantic._load_checkpoint", side_effect=FileNotFoundError):
            with self.assertRaises(SemanticUnavailable):
                _load.__wrapped__()

    def test_explicit_empty_vectors_skip_extraction(self):
        status = {}
        with patch("media.semantic.image_vectors") as extract:
            result = generate_log(self.data, image_paths={"a1": Path("a1.jpg")},
                                  vectors={}, semantic_status=status)
        extract.assert_not_called()
        self.assertEqual(result, generate_log(self.data))
        self.assertEqual(status, dict(semantic_used=False, fallback_reason="no_vectors"))

    def test_no_vectors(self):
        status = {}
        with patch("media.semantic.image_vectors", return_value={}):
            result = generate_log(self.data, image_paths={"a1": "test"}, semantic_status=status)
        self.assertEqual(result, generate_log(self.data))
        self.assertEqual(status, dict(semantic_used=False, fallback_reason="no_vectors"))

    def test_bad_image_does_not_abort_batch(self):
        import tempfile
        from unittest.mock import MagicMock
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "broken.jpg"
            bad.write_bytes(b"not an image")
            good = Path(folder) / "valid.png"
            import cv2
            import numpy as np
            cv2.imencode(".png", np.zeros((10, 10, 3), np.uint8))[1].tofile(good)
            with patch("media.semantic._load", return_value=(MagicMock(), None, MagicMock())), \
                    patch("media.semantic._unit", return_value=[1]), \
                    self.assertLogs("media.semantic", level="WARNING") as logs:
                result = image_vectors({"a1": bad, "a2": good, "a3": bad.with_suffix(".missing")})
            self.assertEqual(result, {"a2": 1})
            self.assertEqual(len(logs.records), 2)
            self.assertTrue(all(row.exc_info for row in logs.records))

    def test_mixed_group_status(self):
        self.data["voices"].append(dict(self.voice, id="v2", asset_ids=["a1"]))
        trace, status = {}, {}
        with patch("media.semantic.similarities", return_value={"v2": {"a1": .25}}):
            generate_log(self.data, vectors={"a1": 1}, diagnostics=trace, semantic_status=status)
        self.assertEqual(status, dict(semantic_used=True, fallback_reason="incomplete_vectors"))
        self.assertEqual(set(trace), {("v1", "a1"), ("v1", "a2"), ("v2", "a1")})
        self.assertIsNone(trace["v1", "a1"]["cosine"])
        self.assertEqual(trace["v2", "a1"]["semantic_points"], .2)

    def test_unexpected_errors_propagate(self):
        for error in (KeyError, TypeError, RuntimeError):
            with patch("media.semantic.similarities", side_effect=error):
                with self.assertRaises(error):
                    generate_log(self.data, vectors={"a1": 1, "a2": 2})

    def test_semantic_preference_and_exclusion(self):
        self.assertEqual(main_photo(generate_log(self.data)), "a1")
        trace = {}
        with patch("media.semantic.similarities", return_value={"v1": {"a1": .20, "a2": .32}}):
            status = {}
            picked = generate_log(self.data, vectors={"a1": 1, "a2": 2}, diagnostics=trace,
                                  semantic_status=status)
            self.assertEqual(status, dict(semantic_used=True, fallback_reason=None))
            self.assertEqual(main_photo(picked), "a2")
            self.assertGreater(trace["v1", "a2"]["primary"], trace["v1", "a1"]["primary"])
            self.data["assets"][1]["quality"] = 0
            self.assertEqual(main_photo(generate_log(self.data, vectors={"a1": 1})), "a1")

    def test_auto_time_can_outweigh_semantics(self):
        self.voice["binding_source"] = "auto"
        self.data["assets"][1]["captured_at"] = "2026-11-02T16:32:00+08:00"
        with patch("media.semantic.similarities", return_value={"v1": {"a1": .10, "a2": .36}}):
            self.assertEqual(main_photo(generate_log(self.data, vectors={"a1": 1})), "a1")

    def test_evaluation_cannot_silently_fall_back(self):
        from .evaluate import evaluate
        case = dict(case_id="check", library=self.data, voice_id="v1", acceptable_ids=["a1"], image_paths={})
        with self.assertRaisesRegex(ValueError, "无法验证"):
            evaluate({"pairs": [case]}, Path.cwd())
