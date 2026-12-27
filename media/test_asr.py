import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np

from media.asr import _review_paper_insert, _refine_releases, _split_internal_pause, _refine_ends, _review_suffix, transcribe


class AlignmentTests(unittest.TestCase):
    def test_joined_boundary_requires_clear_internal_pause(self):
        for quiet_ms, expected in [(0, 440), (30, 440), (80, 240)]:
            pcm = np.full(16000, 2000, dtype=np.int16)
            pcm[3200:3200 + quiet_ms * 16] = 0
            spans = [[0, 440], [440, 640]]
            _split_internal_pause(pcm, spans)
            self.assertEqual(spans, [[0, expected], [expected, 640]])
        spans = [[0, 440], [500, 640]]
        _split_internal_pause(pcm, spans)
        self.assertEqual(spans, [[0, 440], [500, 640]])

    def test_pauses_and_tail(self):
        x = np.zeros(16000, dtype=np.int16)
        x[1600:6400] = 4000
        x[9600:12000] = 3500
        spans = [[100, 280], [600, 980]]
        _refine_ends(x, spans)
        self.assertEqual(spans, [[100, 440], [600, 790]])

    def test_quiet_tail_across_old_threshold(self):
        pcm = np.full(16000, 100, dtype=np.int16)
        pcm[3200:9600] = 4000
        for end in (620, 690, 715, 720, 760):
            with self.subTest(end=end):
                spans = [[200, end]]
                _refine_ends(pcm, spans)
                self.assertEqual(spans, [[200, min(end, 640)]])

    def test_weak_release_or_short_recording_is_not_silence(self):
        pcm = np.zeros(16000, dtype=np.int16)
        pcm[3200:9600] = 4000
        for tail, end, expected in [(pcm[:11200], 700, 700), (pcm, 710, 710), (pcm, 800, 660)]:
            tail[9600:11040] = 500 if len(tail) == 16000 else 0
            spans = [[200, end]]
            _refine_ends(tail, spans)
            self.assertEqual(spans, [[200, expected]])

    def test_continuous_soft_release_and_separate_noise(self):
        pcm = np.zeros(16000, dtype=np.int16)
        pcm[3200:9600] = 4000
        soft = (800 * np.sin(2 * np.pi * 200 * np.arange(2240) / 16000)).astype(np.int16)
        for gap in (0, 80):
            x = pcm.copy()
            pos = 9600 + gap * 16
            x[pos:pos + len(soft)] = soft
            spans = [[200, 900]]
            _refine_ends(x, spans)
            if gap:
                # The later noise prevents the short quiet pad, but must stay outside.
                self.assertEqual(spans, [[200, 660]])
            else:
                self.assertTrue(740 <= spans[0][1] <= 800)

    def test_paper_insert_context(self):
        for phrase, expected in [
            ("把一张邮票加在课本里", "把一张邮票夹在课本里"),
            ("把书签加进了，笔记本中", "把书签夹进了笔记本中"),
            ("把照片加进了相册", "把照片加进了相册"),
            ("把投票加到了书里", "把投票加到了书里"),
            ("把电影票加进了收藏夹", "把电影票加进了收藏夹"),
            ("把糖加进了茶里", "把糖加进了茶里"),
        ]:
            times = [[i*100, (i+1)*100] for i in range(sum(c.isalnum() for c in phrase))]
            result = dict(clean_text=phrase, timestamps_ms=times)
            _review_paper_insert(result)
            self.assertEqual(result, dict(clean_text=expected, timestamps_ms=times))

    def test_faint_final_syllable_after_loud_speech(self):
        x = np.zeros(16000, dtype=np.int16)
        x[:6400] = 6000
        x[8000:11200] = np.tile([700, -700], 1600)
        spans = [[0, 400], [500, 950]]
        _refine_ends(x, spans)
        # Five of six frames suffice, so the window may include 10 ms of silence.
        self.assertEqual(spans[-1][0], 500)
        self.assertTrue(740 <= spans[-1][1] <= 750)

    def test_weak_tail_ignores_click_and_disconnected_runs(self):
        for blocks in ([(530, 550)], [(510, 600), (710, 790)]):
            x = np.zeros(16000, dtype=np.int16)
            x[:6400] = 6000
            for a, b in blocks:
                x[a*16:b*16] = np.tile([700, -700], (b-a)*8)
            spans = [[0, 400], [500, 950]]
            _refine_ends(x, spans)
            self.assertEqual(spans[-1], [500, 950])

    def test_local_noise_preserves_soft_release(self):
        x = np.full(16000, 500, dtype=np.int16)
        x[:6400] = 6000
        x[8000:10400] = 3000
        x[10400:12640] = np.tile([700, -700], 1120)
        x[12640:] = 100
        spans = [[0, 400], [500, 950]]
        _refine_ends(x, spans)
        self.assertTrue(790 <= spans[-1][1] <= 850)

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

    def test_fading_release_is_bounded_and_keeps_next_onset(self):
        x = (4000 * np.sin(2 * np.pi * 1000 * np.arange(24000) / 16000)).astype(np.int16)
        spans = [[0, 200], [200, 400], [403, 750], [750, 920], [920, 1120]]
        _refine_releases(x, spans)
        self.assertEqual(spans[2], [403, 750])
        x[640*16:750*16] //= 10
        _refine_releases(x, spans)
        self.assertEqual(spans, [[0, 200], [200, 400], [403, 690], [750, 920], [920, 1120]])

    def test_releases_ignore_silence_and_existing_pauses(self):
        spans = [[0, 200], [200, 400], [400, 720], [800, 960], [960, 1220]]
        before = [row[:] for row in spans]
        x = np.zeros(24000, dtype=np.int16)
        _refine_releases(x, spans)
        x[6400:9600] = 3000
        _refine_releases(x, spans)
        self.assertEqual(spans, before)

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
