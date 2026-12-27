import json
import tempfile
import unittest
import wave
from pathlib import Path

import cv2
import numpy as np

from media import Journal, Library, Photo, analyze, generate_log, register, search, transcribe
from media.asr import parse_result
from media.core import score

ROOT = Path(__file__).resolve().parent


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.lib = json.loads((ROOT / "example.json").read_text("utf8"))
        self.photo = self.lib["assets"][0]
        self.voice = self.lib["voices"][0]

    def add(self, key, **changes):
        item = dict(self.photo, id=key, fingerprint=key, phash="0123456789abcdef")
        item.update(changes)
        self.lib["assets"].append(item)
        self.voice["asset_ids"].append(key)
        return item

    def test_render_contract(self):
        expected = json.loads((ROOT.parent / "log/data.json").read_text("utf8"))
        self.assertEqual(generate_log(self.lib), expected)
        for schema in (Library, Journal):
            path = ROOT / (schema.__name__ + ".schema.json")
            self.assertEqual(schema.model_json_schema(), json.loads(path.read_text("utf8")))

    def test_foreign_asset(self):
        self.voice["asset_ids"].append("foreign")
        with self.assertRaises(ValueError):
            search([self.lib], "院子")

    def test_empty(self):
        self.voice["clean_text"] = " "
        with self.assertRaisesRegex(ValueError, "至少"):
            generate_log(self.lib)
        self.assertFalse(search([self.lib], " "))

    def test_no_valid_candidate(self):
        self.photo["quality"] = 0
        with self.assertRaisesRegex(ValueError, "配图"):
            generate_log(self.lib)

    def test_split_and_similar(self):
        self.voice["clean_text"] *= 4
        b = self.add("b", phash=self.photo["phash"])
        self.assertEqual(generate_log(self.lib)["photo_count"], 1)
        b["phash"] = "0123456789abcdef"
        self.assertEqual(generate_log(self.lib)["days"][0]["entries"][0]["layout"], "split")

    def test_reserve(self):
        self.add("b")
        self.lib["voices"].append(dict(self.voice, id="v2", asset_ids=["a1"]))
        self.assertEqual(generate_log(self.lib)["voice_count"], 2)

    def test_manual(self):
        self.voice.update(binding_source="manual", recorded_at="2026-12-01T12:00:00+08:00")
        self.assertEqual(generate_log(self.lib)["days"][0]["date"], "2026-11-02")

    def test_time_and_quality(self):
        self.add("b", captured_at="2026-11-02T14:52:00+08:00", quality=1)
        lib = Library.model_validate(self.lib)
        a, b = lib.assets
        self.assertGreater(score(a, lib.voices[0], []), score(b, lib.voices[0], []))
        self.assertLess(score(a, lib.voices[0], [a]), 0)

    def test_multiday(self):
        self.add("b", captured_at="2026-11-03T00:01:00+08:00")
        self.lib["voices"].append(dict(self.voice, id="v2", asset_ids=["b"]))
        self.assertEqual(generate_log(self.lib)["date_range"], ["2026-11-02", "2026-11-03"])

    def test_search(self):
        self.voice.update(summary="静谧", keywords=["风光"])
        for i in range(4):
            self.add(str(i))
        other = dict(self.lib, id="lib2", name="旅程", voices=[])
        for term in ("安静", "静谧", "风光", "泉州"):
            hits = search([self.lib, other], term)
            self.assertEqual(len(hits), 3)
            self.assertEqual(len(hits[-1]["folded"]), 2)
        self.assertEqual(len(search([self.lib, other], "2026-11")), 8)
        self.assertIn("slot=afternoon", hits[0]["link"])

    def test_multiple_voices(self):
        self.lib["voices"].append(dict(self.voice, id="v2"))
        self.assertEqual(search([self.lib], "安静")[0]["more_voices"], 1)
        self.assertEqual(generate_log(self.lib)["photo_count"], 1)

    def test_text_first_and_continuations(self):
        out = generate_log(self.lib)
        rows = out["days"][0]["entries"]
        rows[0]["layout"] = "text"
        Journal.model_validate(out)
        rows.append(dict(rows[0], voice_id="v2", text="另一句"))
        out["voice_count"] = 2
        Journal.model_validate(out)
        rows[1]["time"] = "01:23" if rows[0]["time"] != "01:23" else "02:34"
        with self.assertRaises(ValueError):
            Journal.model_validate(out)

    def test_shared_photo_retains_each_source_once(self):
        self.lib["voices"].append(dict(self.voice, id="v2", clean_text="第二条"))
        out = generate_log(self.lib)
        self.assertEqual((out["photo_count"], out["voice_count"]), (1, 2))
        rows = out["days"][0]["entries"]
        self.assertEqual([(r["voice_id"], r["text"], r["layout"]) for r in rows],
                         [("v1", self.voice["clean_text"], "full"), ("v2", "第二条", "text")])
        rows[1]["layout"] = "full"
        with self.assertRaises(ValueError):
            Journal.model_validate(out)

    def test_shared_captions_stay_together_at_same_minute(self):
        self.add("b")
        self.voice["asset_ids"] = ["a1"]
        self.lib["voices"].extend([
            dict(self.voice, id="v2", asset_ids=["b"]),
            dict(self.voice, id="v3", clean_text="另一句"),
            dict(self.voice, id="v4", clean_text="第三句")])
        out = generate_log(self.lib)
        rows = out["days"][0]["entries"]
        self.assertEqual([r["voice_id"] for r in rows], ["v1", "v3", "v4", "v2"])
        self.assertEqual((out["photo_count"], out["voice_count"]), (2, 4))
        rows[2], rows[3] = rows[3], rows[2]
        with self.assertRaisesRegex(ValueError, "primary photo"):
            Journal.model_validate(out)

    def test_unusable_binding_cannot_disappear(self):
        self.add("bad", quality=0)
        self.lib["voices"].append(dict(self.voice, id="v2", asset_ids=["bad"]))
        with self.assertRaisesRegex(ValueError, "v2"):
            generate_log(self.lib)

    def test_register(self):
        index = {}
        a = Photo(**self.photo)
        self.assertIs(register(index, a), register(index, a.model_copy(update={"id": "b"})))
        self.assertEqual(len(index), 1)

    def test_quality(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "照片.png"
            img = np.random.default_rng(1).integers(0, 256, (256, 256), dtype=np.uint8)
            for pixels, ok in [(img, True), (img*0, False), (img*0+255, False),
                               (cv2.GaussianBlur(img, (35, 35), 10), False)]:
                path.write_bytes(cv2.imencode(".png", pixels)[1].tobytes())
                self.assertEqual(analyze(path)["quality"] > 0, ok)
            path.write_bytes(b"broken")
            with self.assertRaises(ValueError):
                analyze(path)

    def test_timestamps(self):
        self.assertEqual(parse_result([])["clean_text"], "")
        spans = [[10, 200], [210, 380]]
        self.assertEqual(parse_result([dict(text="你好。", timestamp=spans)])["timestamps_ms"], spans)
        for times in ([], [[50, 10]]):
            with self.assertRaises(ValueError):
                parse_result([dict(text="好", timestamp=times)])

    def test_audio_format(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "a.wav")
            with wave.open(path, "wb") as f:
                f.setparams((1, 2, 8000, 0, "NONE", ""))
            with self.assertRaises(ValueError):
                transcribe(path)

    def test_invalid_case_ids_stop_all_work(self):
        from unittest.mock import patch
        from media.evaluate import evaluate
        for field, label in (("pairs", "配图案例"), ("recordings", "录音案例")):
            for row, reason in [({}, "缺失"), ({"case_id": "  "}, "缺失"),
                                ({"case_id": 1}, "缺失"), ({"case_id": None}, "缺失"),
                                ({"case_id": " 0 "}, "重复")]:
                cases = dict(pairs=[dict(case_id=str(i)) for i in range(20)],
                             recordings=[dict(case_id=str(i)) for i in range(10)])
                cases[field][-1] = row
                with self.subTest(field=field, row=row), patch("media.evaluate.generate_log") as gen, \
                        patch("media.evaluate.transcribe") as asr:
                    with self.assertRaisesRegex(ValueError, label + ".*" + reason):
                        evaluate(cases, ROOT)
                    gen.assert_not_called()
                    asr.assert_not_called()

    def test_evaluation(self):
        from unittest.mock import patch
        from media.evaluate import evaluate
        cases = dict(
            pairs=[dict(case_id=str(i), library=self.lib, voice_id="v1", acceptable_ids=["a1"])
                   for i in range(20)],
            recordings=[dict(case_id=str(i), wav="demo.wav", spoken="好", timestamps_ms=[[0, 200]])
                        for i in range(10)])
        self.assertFalse(evaluate({})["passed"])
        for pair in cases["pairs"]:
            pair["image_paths"] = {"a1": "example.json"}
        with (patch("media.evaluate.transcribe") as asr,
              patch("media.semantic.image_vectors", return_value={"a1": 1}),
              patch("media.semantic.similarities", return_value={"v1": {"a1": .2}})):
            asr.return_value = dict(clean_text="好。", timestamps_ms=[[0, 349]])
            for case in cases["pairs"][14:]:
                case["acceptable_ids"] = ["other"]
            self.assertTrue(evaluate(cases, ROOT)["passed"])
            cases["pairs"][13]["acceptable_ids"] = ["other"]
            self.assertFalse(evaluate(cases, ROOT)["passed"])
            cases["pairs"][13]["acceptable_ids"] = ["a1"]
            asr.return_value = dict(clean_text="好。", timestamps_ms=[[0, 350]])
            self.assertFalse(evaluate(cases, ROOT)["passed"])
