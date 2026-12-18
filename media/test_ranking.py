"""CPU-only regressions, including semantic ranking without external weights."""
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from . import generate_log, Library
from .photos import quality_score
from .semantic import similarities, relative_scores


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

    def test_model_failure_preserves_baseline(self):
        with self.assertLogs("media.semantic", level="WARNING"):
            with patch("media.semantic.image_vectors", side_effect=RuntimeError):
                fallback = generate_log(self.data, image_paths={"a1": "test"})
        self.assertEqual(fallback, generate_log(self.data))

    def test_semantic_preference_and_exclusion(self):
        self.assertEqual(main_photo(generate_log(self.data)), "a1")
        trace = {}
        with patch("media.semantic.similarities", return_value={"v1": {"a1": .20, "a2": .32}}):
            picked = generate_log(self.data, vectors={"a1": 1}, diagnostics=trace)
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
        case = dict(library=self.data, voice_id="v1", acceptable_ids=["a1"], image_paths={})
        with self.assertRaisesRegex(ValueError, "无法验证"):
            evaluate({"pairs": [case]}, Path.cwd())
