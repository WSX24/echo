import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from media.asr import _refine_ends, _review_suffix, transcribe


class AlignmentTests(unittest.TestCase):
    def test_pauses_and_tail(self):
        x = np.zeros(16000, dtype=np.int16)
        x[1600:6400] = 4000
        x[9600:12000] = 3500
        spans = [[100, 280], [600, 980]]
        _refine_ends(x, spans)
        self.assertEqual(spans, [[100, 440], [600, 810]])

    def test_no_evidence(self):
        for level in (0, 3000):
            spans = [[10, 200], [400, 900]]
            _refine_ends(np.full(16000, level, dtype=np.int16), spans)
            self.assertEqual(spans, [[10, 200], [400, 900]])

    def test_connected_speech_and_short_gap(self):
        spans = [[100, 200], [200, 300], [350, 500]]
        x = np.zeros(16000, dtype=np.int16)
        x[1600:8000] = 4000
        _refine_ends(x, spans)
        self.assertEqual(spans, [[100, 200], [200, 300], [350, 500]])

    def test_suffix_review(self):
        prefix = "这个地方很美"
        times = [[i * 100, i * 100 + 100] for i in range(7)]
        for second, expected in [(prefix + "呀", "呀"), ("别的地方很美呀", "X")]:
            result = dict(clean_text=prefix + "X", timestamps_ms=times)
            model = Mock()
            model.generate.side_effect = [[dict(text=t, timestamp=times)]
                                          for t in (prefix + "呀", second)]
            _review_suffix(model, np.zeros(16000, dtype=np.int16), result)
            self.assertEqual(result["clean_text"], prefix + expected)
            self.assertEqual(result["timestamps_ms"], times)

    def test_spoken_latin_suffix_is_preserved_when_recognizer_hears_it_again(self):
        # Simulate an utterance whose speaker actually said the letter B.
        original = "请选择正确答案B"
        times = [[i * 100, i * 100 + 100] for i in range(len(original))]
        result = dict(clean_text=original, timestamps_ms=times)
        model = Mock()
        model.generate.side_effect = [
            [dict(text="请选择正确答案吧", timestamp=times)],
            [dict(text=original, timestamp=times)],
        ]

        _review_suffix(model, np.zeros(16000, dtype=np.int16), result)

        self.assertEqual(model.generate.call_count, 2)
        self.assertEqual(result, dict(clean_text=original, timestamps_ms=times))

    def test_speed_variants_disagree(self):
        original = "这个地方很美X"
        times = [[i * 100, i * 100 + 100] for i in range(len(original))]
        result = dict(clean_text=original, timestamps_ms=times)
        model = Mock()
        model.generate.side_effect = [
            [dict(text="这个地方很美啊", timestamp=times)],
            [dict(text="这个地方很美呀", timestamp=times)],
        ]

        _review_suffix(model, np.zeros(16000, dtype=np.int16), result)

        self.assertEqual(model.generate.call_count, 2)
        self.assertEqual(result, dict(clean_text=original, timestamps_ms=times))

    def test_suffix_inference_failure_keeps_original_transcription(self):
        original = "这个地方很美X"
        times = [[i * 100, i * 100 + 100] for i in range(len(original))]
        model = Mock()
        model.generate.side_effect = [
            [dict(text=original, timestamp=times)],
            [dict(text="这个地方很美呀", timestamp=times)],
            RuntimeError("retry inference failed"),
        ]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "voice.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                audio.writeframes(bytes(32000))
            with patch("media.asr._model", return_value=model), self.assertLogs("media.asr"):
                result = transcribe(path)

        self.assertEqual(model.generate.call_count, 3)
        self.assertEqual(result, dict(clean_text=original, timestamps_ms=times))

    def test_no_review_for_mixed_text(self):
        model = Mock()
        _review_suffix(model, np.zeros(16000), dict(clean_text="今天去看NBA比赛"))
        model.generate.assert_not_called()
