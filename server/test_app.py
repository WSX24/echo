import io
import json
import os
import random
import sqlite3
import time
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from .app import create_app
from .catalog import media_pipeline
from .ingest import MAX_META, combine_audio
from .journal import groups, read_journal
from .render import render_journal
from .storage import Settings
from .worker import validate_journal

STAMP = "2026-11-02T14:32:00+08:00"
OTHER = {"Authorization": "Bearer " + "b" * 40}


def wav(frames=16_000, level=1):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        audio.writeframes(level.to_bytes(2, "little", signed=True) * frames)
    return buffer.getvalue()


def photo(seed=1, *, side=240, format="JPEG"):
    buffer = io.BytesIO()
    data = random.Random(seed).randbytes(side * side * 3)
    Image.frombytes("RGB", (side, side), data).save(buffer, format=format)
    return buffer.getvalue()


def path(url):
    return urlsplit(url).path


class JournalValidationTests(unittest.TestCase):
    def test_shared_entries_preserve_counts_and_bindings(self):
        pipeline = media_pipeline()
        library = pipeline.Library.model_validate({
            "id": "lib", "name": "同图补录",
            "assets": [{"id": key, "captured_at": STAMP, "quality": .8, "fingerprint": key,
                        "phash": "0000000000000000"} for key in ("first", "second", "similar")],
            "voices": [
                {"id": str(i), "asset_ids": [key], "recorded_at": STAMP,
                 "binding_source": "manual", "clean_text": f"原话{i}"}
                for i, key in enumerate(("first", "first", "first", "second", "similar"))
            ],
        })
        original = {"library_id": "lib", "title": library.name, "version": "1.0",
                    "date_range": ["2026-11-02"] * 2, "photo_count": 2, "voice_count": 1,
                    "days": [{"date": "2026-11-02", "entries": [
                        {"time": "14:32", "voice_id": "0", "text": "原话0",
                         "layout": "split", "asset_ids": ["first", "second"]}]}]}
        library.voices[0].asset_ids.append("second")
        shared = validate_journal(pipeline, library, original)
        self.assertEqual((shared["photo_count"], shared["voice_count"]), (2, 3))
        entries = shared["days"][0]["entries"]
        self.assertEqual([e["voice_id"] for e in entries], ["0", "1", "2"])
        self.assertEqual(len(groups(entries)), 1)
        self.assertEqual(read_journal(pipeline.Journal, shared), shared)
        self.assertEqual(validate_journal(pipeline, library, shared), shared)
        self.assertEqual(len(original["days"][0]["entries"]), 1)
        for changes in ({"layout": "full"}, {"time": "14:33"}, {"voice_id": "0"},
                        {"text": "原话被替换"}, {"asset_ids": ["second"]}, {"voice_id": "3", "text": "原话3"}):
            invalid = deepcopy(shared)
            invalid["days"][0]["entries"][1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_journal(pipeline, library, invalid)
        for field in ("photo_count", "voice_count"):
            with self.subTest(field=field), self.assertRaises(ValueError):
                read_journal(pipeline.Journal, {**shared, field: 4})

    def test_requires_daily_entries_in_time_order(self):
        pipeline = media_pipeline()
        library = pipeline.Library.model_validate({
            "id": "lib", "name": "按时排序",
            "assets": [
                {"id": str(index), "captured_at": f"2026-11-02T14:3{index}:00+08:00",
                 "quality": 0.8, "fingerprint": str(index), "phash": phash}
                for index, phash in enumerate(("0000000000000000", "ffffffffffffffff"), start=1)
            ],
            "voices": [
                {"id": f"v{index}", "asset_ids": [str(index)], "recorded_at": STAMP,
                 "binding_source": "manual", "clean_text": "同一天的原话"}
                for index in (1, 2)
            ],
        })
        journal = pipeline.generate_log(library)
        self.assertEqual(validate_journal(pipeline, library, journal), journal)
        for invalid_entries in ([], list(reversed(journal["days"][0]["entries"]))):
            malformed = deepcopy(journal)
            malformed["days"][0]["entries"] = invalid_entries
            with self.subTest(entry_count=len(invalid_entries)), self.assertRaises(ValueError):
                validate_journal(pipeline, library, malformed)


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        real = media_pipeline()
        self.asr = Mock(return_value={"clean_text": "院子很安静。<script>", "timestamps_ms": [[20, 480]]})
        self.pipeline = SimpleNamespace(
            analyze=real.analyze, search=real.search, generate_log=real.generate_log,
            Library=real.Library, Journal=real.Journal, transcribe=self.asr,
        )
        self.settings = Settings(self.root, "http://testserver", {"alice": "a" * 40, "bob": "b" * 40})
        self.app = create_app(
            self.settings, pipeline=lambda: self.pipeline, background=False,
        )
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.headers["Authorization"] = "Bearer " + "a" * 40

    @contextmanager
    def running_worker(self, pipeline, renderer=render_journal):
        app = create_app(self.settings, pipeline=pipeline, renderer=renderer)
        original_client = self.client
        with TestClient(app, headers={"Authorization": original_client.headers["Authorization"]}) as active:
            self.client = active
            try:
                yield app.state.worker
            finally:
                self.client = original_client

    def wait_for_generation(self, job_id, timeout):
        endpoint = f"/api/v1/generations/{job_id}"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.client.get(endpoint).raise_for_status().json()
            if result["status"] in {"completed", "failed"}:
                self.assertEqual(result["status"], "completed", result)
                return result
            time.sleep(0.25)
        self.fail(f"Generation {job_id} did not reach a terminal state")

    def write(self, method, endpoint, *, key=None, **options):
        return self.client.request(method, "/api/v1" + endpoint, headers={
            "Idempotency-Key": key or str(uuid4()),
        }, **options)

    def library(self, name="泉州三日"):
        result = self.write("POST", "/libraries", json={"name": name})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()["id"]

    def upload(self, library, meta, data=None, *, key=None):
        parts = {"meta": (None, json.dumps(meta), "application/json")}
        if data is not None:
            parts["file"] = ("test.data", data, "application/octet-stream")
        return self.write("POST", f"/libraries/{library}/uploads", files=parts, key=key)

    def register(self, library, number=1, data=None, *, stamp=STAMP):
        meta = dict(kind="photo", client_asset_id=f"p{number}", source_fingerprint=f"fp{number}",
                    captured_at=stamp, size_bytes=5)
        result = self.upload(library, meta, data)
        self.assertIn(result.status_code, (200, 201), result.text)
        return result.json()["asset_id"]

    def detail(self, library):
        response = self.client.get(f"/api/v1/libraries/{library}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def bind_voice(self, library, assets, index=1, *, process=True, source="auto"):
        recording = f"round{index}"
        chunk = self.upload(library, dict(kind="audio_chunk", recording_id=recording, index=0, duration_ms=1000), wav())
        self.assertEqual(chunk.status_code, 200, chunk.text)
        voice = self.upload(library, dict(kind="audio_finish", recording_id=recording, chunk_count=1,
                                        recorded_at=STAMP, asset_ids=assets, binding_source=source))
        self.assertEqual(voice.status_code, 202, voice.text)
        if process:
            self.assertTrue(self.app.state.worker.step())
        return voice.json()["voice_id"]

    def test_idempotency_scope_and_focus(self):
        key = str(uuid4())
        first = self.write("POST", "/libraries", key=key, json={"name": "  泉州三日  "})
        retry = self.write("POST", "/libraries", key=key, json={"name": "泉州三日"})
        self.assertEqual(first.json(), retry.json())
        conflict = self.write("POST", "/libraries", key=key, json={"name": "另一库"})
        self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        library = first.json()["id"]
        self.library("另一库")
        cursor = self.client.get("/api/v1/libraries", params={"limit": 1}).json()["next_cursor"]
        self.assertEqual(self.client.get("/api/v1/libraries", params={"limit": 1, "cursor": cursor}).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/libraries", headers=OTHER, params={
            "limit": 1, "cursor": cursor,
        }).status_code, 422)
        self.library("改变分页")
        self.assertEqual(self.client.get("/api/v1/libraries", params={"limit": 1, "cursor": cursor}).status_code, 422)
        ids = [self.register(library, i) for i in range(3)]
        focus = self.client.get(f"/api/v1/libraries/{library}", params={"focus": ids[-1], "limit": 1})
        self.assertEqual(focus.json()["assets"][0]["id"], ids[-1])
        self.assertEqual(focus.json()["missing_originals"]["count"], 3)
        self.assertEqual(self.client.get(f"/api/v1/libraries/{library}", headers=OTHER).status_code, 404)

    def test_audio_assembly_and_retry(self):
        library = self.library()
        asset = self.register(library)
        endpoint = "/api/v1"
        finish = dict(kind="audio_finish", recording_id="reco", chunk_count=2, recorded_at=STAMP,
                      asset_ids=[asset], binding_source="auto")
        part = dict(kind="audio_chunk", recording_id="reco", index=1, duration_ms=1800)
        self.assertEqual(self.upload(library, part, wav(28_800, 2)).status_code, 200)
        result = self.upload(library, finish)
        self.assertEqual(result.json()["error"]["details"]["missing_indexes"], [0])
        self.assertEqual(self.upload(library, part, wav(28_800, 9)).status_code, 409)
        self.assertEqual(self.upload(library, dict(part, index=0), wav(28_800, 1)).status_code, 200)
        self.asr.side_effect = [RuntimeError("transient"), {"clean_text": "安静。", "timestamps_ms": [[0, 200]]}]
        voice = self.upload(library, finish)
        voice_id = voice.json()["voice_id"]
        with self.assertLogs("uvicorn.error.echo.worker", "WARNING"):
            self.app.state.worker.step()
        self.assertEqual(self.detail(library)["voices"][0]["status"], "failed")
        for _ in range(2):
            self.assertEqual(self.upload(library, dict(kind="retry_asr", voice_id=voice_id)).status_code, 202)
        self.assertTrue(self.app.state.worker.step())
        self.assertFalse(self.app.state.worker.step())
        result = self.detail(library)["voices"][0]
        self.assertEqual((result["duration_ms"], result["clean_text"]), (3600, "安静。"))
        content = self.client.get(f"{endpoint}/audio/{voice_id}").content
        with wave.open(io.BytesIO(content), "rb") as audio:
            self.assertEqual(audio.getnframes(), 57_600)
            self.assertEqual(audio.readframes(28_800), b"\x01\x00" * 28_800)
            self.assertEqual(audio.readframes(28_800), b"\x02\x00" * 28_800)
        self.assertEqual(self.client.get(f"{endpoint}/audio/{voice_id}", headers=OTHER).status_code, 404)
        self.assertEqual(self.upload(library, finish).json()["voice_id"], voice_id)

    def test_p2_capture_upload_contract(self):
        # Wire format of P2 Upload.kt at 5907f60. The fourth photo has no file.
        library = self.library()
        instant = "2026-11-02T14:32:00.123456789+08:00"
        group = str(uuid4())
        jpeg = photo()
        assets = []

        def send(meta, file=None, key=None):
            key = key or str(uuid4())
            boundary = "Echo" + key
            body = (
                f'--{boundary}\r\nContent-Disposition: form-data; name="meta"\r\n'
                f'Content-Type: application/json\r\n\r\n{json.dumps(meta)}'
            ).encode()
            if file:
                ext, mime = ("wav", "audio/wav") if meta["kind"] == "audio_chunk" else ("jpg", "image/jpeg")
                body += (
                    f'\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="part.{ext}"\r\n'
                    f'Content-Type: {mime}\r\n\r\n'
                ).encode() + file
            return self.client.post(
                f"/api/v1/libraries/{library}/uploads",
                headers={"Idempotency-Key": key, "Content-Type": f"multipart/form-data; boundary={boundary}"},
                content=body + f"\r\n--{boundary}--\r\n".encode(),
            ).raise_for_status().json()

        for index in range(4):
            local = str(uuid4()) if index else group
            meta = dict(kind="photo", client_asset_id=local, source_fingerprint=local,
                        captured_at=instant, burst_id=group, size_bytes=len(jpeg))
            assets.append(send(meta, jpeg if index < 3 else None)["asset_id"])
        recording = str(uuid4())
        for index, frames in enumerate((28800, 641)):
            send(dict(kind="audio_chunk", recording_id=recording, index=index,
                      duration_ms=max(1, frames // 16)), wav(frames))
        finish = dict(kind="audio_finish", recording_id=recording, chunk_count=2,
                      recorded_at=instant, binding_source="auto", asset_ids=assets)
        key = "d7e39f89-3837-3cb0-b152-b2f22311d754"
        voice = send(finish, key=key)["voice_id"]
        self.assertEqual(send(finish, key=key)["voice_id"], voice)
        self.assertTrue(send(dict(kind="original", asset_id=assets[-1], confirmed_at=instant), jpeg)["original_ready"])
        detail = self.detail(library)
        self.assertEqual(len(detail["voices"]), 1)
        self.assertCountEqual(detail["voices"][0]["asset_ids"], assets)
        self.assertEqual(detail["voices"][0]["duration_ms"], 1841)
        self.assertEqual({item["burst_id"] for item in detail["assets"]}, {group})
        self.assertEqual(sum(bool(item["thumbnail_url"]) for item in detail["assets"]), 3)

    def test_chunked_body_limits_are_reported_as_413(self):
        library = self.library()
        headers = {"Idempotency-Key": str(uuid4()), "Transfer-Encoding": "chunked"}
        result = self.client.post(
            f"/api/v1/libraries/{library}/generations",
            headers={**headers, "Content-Type": "application/json"},
            content=iter((b'{"revision":"', b"x" * MAX_META, b'"}')),
        )
        self.assertEqual(result.status_code, 413, result.text)
        self.assertEqual(result.json()["error"]["code"], "FILE_TOO_LARGE")
        self.assertIn("X-Request-ID", result.headers)

        multipart = (
            b'--echo-test\r\nContent-Disposition: form-data; name="meta"\r\n'
            b'Content-Type: application/json\r\n\r\n{"kind":"audio_chunk"}\r\n'
            b'--echo-test\r\nContent-Disposition: form-data; name="file"; filename="voice.wav"\r\n'
            b'Content-Type: audio/wav\r\n\r\n'
        )
        with patch("server.app.MAX_BODY", 2048):
            result = self.client.post(
                f"/api/v1/libraries/{library}/uploads",
                headers={**headers, "Content-Type": "multipart/form-data; boundary=echo-test"},
                content=iter((multipart, b"x" * 2048, b"\r\n--echo-test--\r\n")),
            )
        self.assertEqual(result.status_code, 413, result.text)
        self.assertEqual(result.json()["error"]["code"], "FILE_TOO_LARGE")

        meta_only = (
            b'--echo-test\r\nContent-Disposition: form-data; name="meta"\r\n'
            b'Content-Type: application/json\r\n\r\n'
        )
        result = self.client.post(
            f"/api/v1/libraries/{library}/uploads",
            headers={**headers, "Content-Type": "multipart/form-data; boundary=echo-test"},
            content=iter((meta_only, b"x" * (MAX_META + 1), b"\r\n--echo-test--\r\n")),
        )
        self.assertEqual(result.status_code, 413, result.text)
        self.assertEqual(result.json()["error"]["code"], "FILE_TOO_LARGE")

    def test_writes_and_concurrent_retries_during_audio_merge(self):
        library = self.library()
        asset = self.register(library)
        chunk = dict(kind="audio_chunk", recording_id="long", index=0, duration_ms=1000)
        self.assertEqual(self.upload(library, chunk, wav()).status_code, 200)
        finish = dict(kind="audio_finish", recording_id="long", chunk_count=1, recorded_at=STAMP,
                      binding_source="auto", asset_ids=[asset])
        merging = Event()
        retry_merging = Event()
        release = Event()

        def pause_merge(destination, parts):
            if merging.is_set():
                retry_merging.set()
            merging.set()
            if not release.wait(10):
                raise TimeoutError("Test did not release WAV merge")
            combine_audio(destination, parts)

        with patch("server.uploads.combine_audio", side_effect=pause_merge), ThreadPoolExecutor(3) as pool:
            first = pool.submit(self.upload, library, finish)
            try:
                self.assertTrue(merging.wait(4))
                unrelated = pool.submit(self.library, "合并期间写入另一库")
                self.assertTrue(unrelated.result(timeout=4))
                retry = pool.submit(self.upload, library, finish)
                self.assertTrue(retry_merging.wait(4))
            finally:
                release.set()
            original = first.result(timeout=8)
            repeated = retry.result(timeout=8)
        self.assertEqual(original.status_code, 202, original.text)
        self.assertEqual(repeated.json()["voice_id"], original.json()["voice_id"])
        with self.app.state.storage.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM voices WHERE library_id=?", (library,)).fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM jobs WHERE library_id=?", (library,)).fetchone()[0], 1)
        self.assertEqual(list((self.root / "staging").iterdir()), [])

    def test_background_worker_recovers_interrupted_asr_and_generation(self):
        library = self.library()
        asset = self.register(library)
        self.bind_voice(library, [asset], process=False)
        original = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), photo())
        self.assertEqual(original.status_code, 200)
        created = self.write("POST", f"/libraries/{library}/generations", json={"revision": original.json()["revision"]})
        self.assertEqual(created.status_code, 202)
        job_id = created.json()["job_id"]
        self.assertEqual(self.app.state.worker.claim()["kind"], "asr")
        self.assertEqual(self.client.get(f"/api/v1/generations/{job_id}").json()["status"], "transcribing")
        self.asr.assert_not_called()
        staging = self.root / "staging" / "interrupted.wav"
        staging.write_bytes(b"incomplete file left by previous process")

        def test_render(_journal, _photos, destination, _font):
            destination.mkdir()
            Image.new("RGB", (2160, 12)).save(destination / "journal.png")
            return 2160, 12

        renderer = Mock(side_effect=test_render)
        with patch("media.semantic.image_vectors", return_value={}), self.running_worker(
            lambda: self.pipeline, renderer
        ) as resumed:
            self.assertTrue(resumed.thread.is_alive())
            self.assertTrue(resumed.maintenance.is_alive())
            result = self.wait_for_generation(job_id, timeout=10)
            self.assertEqual(self.client.get(result["result"]["image_url"]).status_code, 200)
        self.assertFalse(resumed.thread.is_alive())
        self.assertFalse(resumed.maintenance.is_alive())
        self.assertFalse(staging.exists())
        self.asr.assert_called_once()
        renderer.assert_called_once()

        with self.running_worker(lambda: self.pipeline, renderer):
            self.assertEqual(self.wait_for_generation(job_id, timeout=3), result)
        self.asr.assert_called_once()
        renderer.assert_called_once()

    @unittest.skipUnless(
        all(os.environ.get(name) for name in ("ECHO_TEST_ASR_WAV", "ECHO_TEST_ASR_IMAGE", "ECHO_TEST_ASR_QUERY")),
        "Set ECHO_TEST_ASR_WAV, ECHO_TEST_ASR_IMAGE and ECHO_TEST_ASR_QUERY to run the real ASR smoke test",
    )
    def test_real_asr_from_reassembled_wav(self):
        library = self.library("真实转写联调")
        asset = self.register(library)
        pcm_parts = []
        with wave.open(os.environ["ECHO_TEST_ASR_WAV"], "rb") as source:
            self.assertEqual((source.getnchannels(), source.getsampwidth(), source.getframerate()), (1, 2, 16000))
            while frames := source.readframes(28_800):
                pcm_parts.append(frames)
        self.assertGreater(len(pcm_parts), 1)
        for index, pcm in reversed(list(enumerate(pcm_parts))):
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as part:
                part.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                part.writeframes(pcm)
            result = self.upload(library, dict(kind="audio_chunk", recording_id="real-asr", index=index,
                                               duration_ms=max(1, round(len(pcm) / 32))), buffer.getvalue())
            self.assertEqual(result.status_code, 200, result.text)
        finish = self.upload(library, dict(kind="audio_finish", recording_id="real-asr", chunk_count=len(pcm_parts),
                                           recorded_at=STAMP, binding_source="auto", asset_ids=[asset]))
        self.assertEqual(finish.status_code, 202, finish.text)
        original = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP),
                               Path(os.environ["ECHO_TEST_ASR_IMAGE"]).read_bytes())
        self.assertEqual(original.status_code, 200, original.text)
        queued = self.write("POST", f"/libraries/{library}/generations", json={"revision": original.json()["revision"]})
        self.assertEqual(queued.status_code, 202, queued.text)

        if font := os.environ.get("ECHO_FONT"):
            self.settings.font = Path(font).resolve(strict=True)
        with self.assertLogs("uvicorn.error.echo.worker", "INFO") as logs, self.running_worker(media_pipeline):
            completed = self.wait_for_generation(queued.json()["job_id"], timeout=180)
            detail = self.detail(library)
            voice = detail["voices"][0]
            query = os.environ["ECHO_TEST_ASR_QUERY"]
            self.assertIn(query, voice["clean_text"])
            with wave.open(io.BytesIO(self.client.get(voice["audio_url"]).raise_for_status().content), "rb") as audio:
                self.assertEqual(audio.readframes(audio.getnframes()), b"".join(pcm_parts))
            results = self.client.get("/api/v1/search", params={"q": query}).raise_for_status().json()
            self.assertEqual(results["items"][0]["asset_id"], asset)
            screenshot = self.client.get(completed["result"]["image_url"]).raise_for_status().content
            with Image.open(io.BytesIO(screenshot)) as image:
                self.assertEqual(image.width, 2160)
        if os.environ.get("ECHO_TEST_SEMANTIC") == "1":
            self.assertIn("semantic_used=True fallback_reason=None", "\n".join(logs.output))

    def test_thumbnail_is_collected_after_the_last_library_is_deleted(self):
        first, second = self.library("使用同一照片一"), self.library("使用同一照片二")
        asset = self.register(first, data=photo())
        self.assertEqual(self.register(second), asset)
        storage = self.app.state.storage
        with storage.connect() as db:
            previous = db.execute("SELECT thumbnail FROM photos WHERE id=?", (asset,)).fetchone()[0]
        self.assertIn("image/jpeg", self.client.get(f"/api/v1/thumb/{asset}").headers["Content-Type"])
        (self.root / previous).unlink()
        self.assertEqual(self.register(second, data=photo()), asset)
        with storage.connect() as db:
            replacement = db.execute("SELECT thumbnail FROM photos WHERE id=?", (asset,)).fetchone()[0]
            self.assertNotEqual(previous, replacement)
            self.assertIsNotNone(db.execute("SELECT 1 FROM garbage WHERE path=?", (previous,)).fetchone())
        self.assertEqual(self.write("DELETE", f"/libraries/{first}").status_code, 204)
        storage.sweep()
        self.assertTrue((self.root / replacement).is_file())
        self.assertEqual(self.write("DELETE", f"/libraries/{second}").status_code, 204)
        storage.sweep()
        self.assertFalse((self.root / replacement).exists())
        with storage.connect() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM photos WHERE id=?", (asset,)).fetchone())

    def test_search_folds_and_respects_library_access(self):
        library = self.library()
        photos = [self.register(library, i, photo(i) if i == 0 else None) for i in range(5)]
        self.bind_voice(library, photos)
        result = self.client.get("/api/v1/search", params={"q": "安静"}).json()["items"]
        self.assertEqual(len(result), 3)
        all_results = result + result[-1]["folded"]
        self.assertEqual({row["asset_id"] for row in all_results}, set(photos))
        self.assertIn("泉州三日", {row["library_name"] for row in all_results})
        self.assertEqual(self.client.get("/api/v1/search", headers=OTHER, params={"q": "安静"}).json()["items"], [])
        image_link = next(row["thumbnail_url"] for row in all_results if row["thumbnail_url"])
        self.assertEqual(self.client.get(image_link).status_code, 200)
        self.assertEqual(self.client.get(image_link, headers=OTHER).status_code, 404)
        other = self.library("同一账号另一库")
        self.assertEqual(self.register(other, 0), photos[0])
        self.assertEqual(self.write("DELETE", f"/libraries/{library}").status_code, 204)
        self.assertEqual(self.client.get(image_link).status_code, 200)

    def test_search_scores_available_thumbnail_without_original(self):
        library = self.library("按照片质量搜索")
        fallback = self.register(library, 1)
        with_thumbnail = self.register(library, 2, photo())
        self.pipeline.analyze = Mock(return_value={"quality": 0.75, "phash": "0123456789abcdef"})
        for _ in range(2):
            result = self.client.get("/api/v1/search", params={"q": "照片质量"})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual([row["asset_id"] for row in result.json()["items"]], [with_thumbnail, fallback])
        self.pipeline.analyze.assert_called_once()
        self.assertEqual(self.detail(library)["missing_originals"]["count"], 2)

    def test_busy_storage_returns_retry_after_and_keeps_idempotency_key(self):
        key = str(uuid4())
        with patch.object(self.app.state.storage, "connect", side_effect=sqlite3.OperationalError("database is locked")):
            result = self.write("POST", "/libraries", key=key, json={"name": "暂时繁忙"})
        self.assertEqual(result.status_code, 503, result.text)
        self.assertEqual(result.json()["error"]["code"], "SERVICE_BUSY")
        self.assertEqual(result.headers["Retry-After"], "2")
        self.assertEqual(self.write("POST", "/libraries", key=key, json={"name": "暂时繁忙"}).status_code, 201)

    def test_deleted_library_creation_key_does_not_report_success(self):
        key = str(uuid4())
        body = {"name": "需保留删除状态"}
        library = self.write("POST", "/libraries", key=key, json=body).json()["id"]
        delete_key = str(uuid4())
        for _ in range(2):
            self.assertEqual(self.write("DELETE", f"/libraries/{library}", key=delete_key).status_code, 204)
        self.assertEqual(self.write("POST", "/libraries", key=key, json=body).status_code, 404)
        self.assertEqual(self.client.get("/api/v1/libraries").json()["items"], [])

    def test_storage_worker_lock_and_orphan_recovery(self):
        library = self.library()
        self.register(library, data=photo())
        media = self.root / "media"
        thumbnail = next(media.iterdir())
        orphan = media / f"{uuid4().hex}.jpg"
        orphan.write_bytes(photo())
        storage = self.app.state.storage
        with storage.exclusive_worker():
            with self.assertRaisesRegex(RuntimeError, "Another Echo worker"):
                with storage.exclusive_worker():
                    self.fail("A second worker acquired the same directory")
        with storage.exclusive_worker():
            with storage.connect(write=True) as db:
                storage.collect_unreferenced_uploads(db)
            storage.sweep()
        self.assertFalse(orphan.exists())
        self.assertTrue(thumbnail.exists())

    def test_accepts_50_mb_original(self):
        library = self.library()
        asset = self.register(library)
        large = photo(side=4240, format="PNG")
        self.assertGreaterEqual(len(large), 50 * 1024 * 1024)
        result = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), large)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertTrue(self.detail(library)["assets"][0]["original_ready"])
        self.assertEqual(self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP),
                                     b"not a JPEG").status_code, 415)

    def test_expiration_cancels_pending_generation(self):
        library = self.library()
        asset = self.register(library)
        self.bind_voice(library, [asset])
        original = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), photo())
        queued = self.write("POST", f"/libraries/{library}/generations", json={
            "revision": original.json()["revision"],
        }).json()
        with self.app.state.storage.connect() as db:
            row = db.execute("SELECT original, original_expires FROM assets WHERE library_id=?", (library,)).fetchone()
        self.app.state.storage.sweep(now=row["original_expires"])
        failed = self.client.get(f"/api/v1/generations/{queued['job_id']}").json()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error"]["details"]["asset_ids"], [asset])
        self.assertFalse((self.root / row["original"]).exists())
        self.assertFalse(self.app.state.worker.step())

    def test_late_chunk_replay_restores_expired_recording(self):
        library = self.library()
        asset = self.register(library)
        key = str(uuid4())
        chunk = dict(kind="audio_chunk", recording_id="interrupted", index=0, duration_ms=1000)
        self.assertEqual(self.upload(library, chunk, wav(), key=key).status_code, 200)
        self.app.state.storage.sweep(now=int(time.time()) + 8 * 86400)
        self.assertEqual(self.upload(library, chunk, wav(), key=key).status_code, 200)
        finish = dict(kind="audio_finish", recording_id="interrupted", chunk_count=1,
                      recorded_at=STAMP, binding_source="manual", asset_ids=[asset])
        response = self.upload(library, finish)
        self.assertEqual(response.status_code, 202, response.text)

    def test_cleared_original_replay_requires_fresh_upload(self):
        library = self.library()
        asset = self.register(library)
        key = str(uuid4())
        meta = dict(kind="original", asset_id=asset, confirmed_at=STAMP)
        data = photo()
        self.assertEqual(self.upload(library, meta, data, key=key).status_code, 200)
        self.assertEqual(self.write("DELETE", f"/libraries/{library}/originals").status_code, 204)
        result = self.upload(library, meta, data, key=key)
        self.assertEqual(result.status_code, 409, result.text)
        self.assertEqual(result.json()["error"]["details"]["asset_ids"], [asset])
        self.assertFalse(self.detail(library)["assets"][0]["original_ready"])
        self.assertEqual(self.upload(library, meta, data).status_code, 200)

    def test_missing_original_file_is_reported_and_can_be_reuploaded(self):
        library = self.library()
        asset = self.register(library)
        self.bind_voice(library, [asset])
        meta = dict(kind="original", asset_id=asset, confirmed_at=STAMP)
        original = self.upload(library, meta, photo())
        with self.app.state.storage.connect() as db:
            file = db.execute("SELECT original FROM assets WHERE library_id=?", (library,)).fetchone()[0]
        (self.root / file).unlink()
        self.assertFalse(self.detail(library)["assets"][0]["original_ready"])
        result = self.write("POST", f"/libraries/{library}/generations", json={"revision": original.json()["revision"]})
        self.assertEqual(result.json()["error"]["details"]["asset_ids"], [asset])
        self.assertEqual(self.upload(library, meta, photo()).status_code, 200)
        self.assertTrue(self.detail(library)["assets"][0]["original_ready"])

    def test_generation_keeps_the_asr_attempt_from_its_snapshot(self):
        library = self.library()
        asset = self.register(library)
        voice_id = self.bind_voice(library, [asset], process=False)
        original = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), photo())
        queued = self.write("POST", f"/libraries/{library}/generations", json={
            "revision": original.json()["revision"],
        })
        self.assertEqual(queued.status_code, 202, queued.text)
        self.asr.side_effect = [RuntimeError("offline"), {"clean_text": "补录内容", "timestamps_ms": [[0, 200]]}]
        worker = self.app.state.worker
        worker.renderer = Mock(side_effect=RuntimeError("Unexpected render"))
        with self.assertLogs("uvicorn.error.echo.worker", "WARNING"):
            worker.step()
        self.assertEqual(self.upload(library, dict(kind="retry_asr", voice_id=voice_id)).status_code, 202)
        with self.app.state.storage.connect(write=True) as db:
            retry_job = db.execute(
                "SELECT * FROM jobs WHERE library_id=? AND kind='asr' AND status='queued'", (library,)
            ).fetchone()
            db.execute("UPDATE jobs SET status='transcribing' WHERE id=?", (retry_job["id"],))
        worker.transcribe(retry_job, voice_id)
        with self.assertLogs("uvicorn.error.echo.worker", "WARNING"):
            worker.step()
        job = self.client.get(f"/api/v1/generations/{queued.json()['job_id']}").json()
        self.assertEqual(job["error"]["code"], "ASR_FAILED")
        worker.renderer.assert_not_called()
        self.assertEqual(self.detail(library)["voices"][0]["clean_text"], "补录内容")

    def test_clearing_originals_during_render_prevents_publish(self):
        library = self.library()
        assets = [self.register(library, index) for index in range(2)]
        self.bind_voice(library, assets)
        for index, asset in enumerate(assets):
            original = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), photo(index))
            self.assertEqual(original.status_code, 200, original.text)
        queued = self.write("POST", f"/libraries/{library}/generations", json={
            "revision": original.json()["revision"],
        }).json()

        def clear_during_render(_journal, _sources, destination, _font):
            self.assertEqual(self.write("DELETE", f"/libraries/{library}/originals").status_code, 204)
            destination.mkdir()
            (destination / "journal.png").touch()
            return 2160, 2466

        worker = self.app.state.worker
        worker.renderer = Mock(side_effect=clear_during_render)
        self.assertTrue(worker.step())
        worker.renderer.assert_called_once()
        job = self.client.get(f"/api/v1/generations/{queued['job_id']}").json()
        self.assertEqual(job["status"], "failed")
        self.assertEqual(set(job["error"]["details"]["asset_ids"]), set(assets))
        self.assertFalse((self.root / "artifacts" / queued["job_id"]).exists())

    def queue_one_photo(self):
        library = self.library()
        asset = self.register(library)
        self.bind_voice(library, [asset])
        ready = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), photo())
        queued = self.write("POST", f"/libraries/{library}/generations",
                            json={"revision": ready.json()["revision"]}).raise_for_status()
        return library, queued.json()["job_id"]

    def test_clearing_originals_during_analysis_skips_semantic_ranking(self):
        library, job = self.queue_one_photo()
        analyze = self.pipeline.analyze

        def clear_after_analysis(path):
            result = analyze(path)
            self.assertEqual(self.write("DELETE", f"/libraries/{library}/originals").status_code, 204)
            return result

        self.pipeline.analyze = clear_after_analysis
        self.pipeline.generate_log = Mock()
        self.assertTrue(self.app.state.worker.step())
        self.pipeline.generate_log.assert_not_called()
        result = self.client.get(f"/api/v1/generations/{job}").json()
        self.assertEqual(result["error"]["code"], "MISSING_ORIGINALS")

    def test_unavailable_shared_photo_is_a_binding_error(self):
        _, job = self.queue_one_photo()
        self.pipeline.generate_log = Mock(side_effect=ValueError("v1 没有可用的独立或共享配图，请调整绑定"))
        with self.assertLogs("uvicorn.error.echo.worker", "WARNING"):
            self.assertTrue(self.app.state.worker.step())
        result = self.client.get(f"/api/v1/generations/{job}").json()
        self.assertEqual(result["error"]["code"], "NO_USABLE_PHOTO")
        self.assertFalse(result["error"]["retryable"])
        self.assertNotIn("v1", result["error"]["message"])

    def test_semantic_fallback_warns_and_still_renders(self):
        from media.semantic import SemanticUnavailable

        _, job = self.queue_one_photo()
        with patch("media.semantic.image_vectors", side_effect=SemanticUnavailable("offline")), \
                self.assertLogs("media.semantic", "WARNING"), \
                self.assertLogs("uvicorn.error.echo.worker", "WARNING") as logs:
            self.assertTrue(self.app.state.worker.step())
        self.assertIn(f"job={job} semantic_used=False fallback_reason=model_unavailable", "\n".join(logs.output))
        result = self.client.get(f"/api/v1/generations/{job}").json()
        self.assertEqual(result["status"], "completed")

    def test_shared_photo_with_p4_and_authorized_paths(self):
        library = self.library()
        asset = self.register(library)
        next_day = [self.register(library, i, stamp="2026-11-03T10:00:00+08:00") for i in (2, 3)]
        self.bind_voice(library, [asset], source="manual")
        self.asr.return_value = {"clean_text": "另一句 & 原话", "timestamps_ms": [[10, 800]]}
        self.bind_voice(library, [asset], index=2, source="manual")
        self.asr.return_value = {"clean_text": "第二天", "timestamps_ms": [[10, 800]]}
        self.bind_voice(library, next_day, index=3)
        for index, key in enumerate([asset, *next_day]):
            ready = self.upload(library, dict(kind="original", asset_id=key, confirmed_at=STAMP), photo(index))
            self.assertEqual(ready.status_code, 200)
        other = self.library("另一个库")
        other_asset = self.register(other, 4)
        self.upload(other, dict(kind="original", asset_id=other_asset, confirmed_at=STAMP), photo(4))
        queued = self.write("POST", f"/libraries/{library}/generations",
                            json={"revision": ready.json()["revision"]})
        job = queued.json()["job_id"]
        self.pipeline.generate_log = Mock(wraps=self.pipeline.generate_log)
        with self.assertLogs("uvicorn.error.echo.worker", "INFO") as logs:
            self.assertTrue(self.app.state.worker.step())
        options = self.pipeline.generate_log.call_args.kwargs
        self.assertEqual(set(options["image_paths"]), {asset, *next_day})
        self.assertNotIn("vectors", options)
        for index, key in enumerate([asset, *next_day]):
            self.assertTrue(options["image_paths"][key].is_relative_to(self.root / "media"))
            self.assertEqual(options["image_paths"][key].read_bytes(), photo(index))
        self.assertIn("semantic_used", options["semantic_status"])
        self.assertIn("fallback_reason", options["semantic_status"])
        self.assertIn(f"job={job} semantic_used=", "\n".join(logs.output))
        if os.environ.get("ECHO_TEST_SEMANTIC") == "1":
            self.assertEqual(options["semantic_status"], {"semantic_used": True, "fallback_reason": None})
        shared = self.write("POST", f"/artifacts/{job}/shares", json={})
        self.assertEqual(shared.status_code, 201, shared.text)
        page = self.client.get(path(shared.json()["share_url"])).raise_for_status().text
        self.assertEqual(page.count("<img "), 2)
        self.assertEqual(page.count("<article "), 2)
        self.assertEqual(page.count("<blockquote"), 3)
        self.assertEqual(page.count("第二天"), 1)
        self.assertLess(page.index("另一句"), page.index("第二天"))
        self.assertEqual(page.count("另一句 &amp; 原话"), 1)
        self.assertEqual(page.count("院子很安静。&lt;script&gt;"), 1)
        for i in (0, 1):
            self.assertEqual(self.client.get(path(shared.json()["share_url"]) + f"photos/{i}.jpg").status_code, 200)

    def test_same_fingerprint_across_uploads_and_owners(self):
        library = self.library()
        asset = self.register(library)
        alias = dict(kind="photo", client_asset_id="alias", source_fingerprint="fp1",
                     captured_at=STAMP, size_bytes=5)
        self.assertEqual(self.upload(library, alias).json()["asset_id"], asset)
        conflict = self.upload(library, {**alias, "source_fingerprint": "different"})
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["error"]["code"], "IDEMPOTENCY_CONFLICT")
        self.assertEqual(len(self.detail(library)["assets"]), 1)
        self.assertEqual(self.register(self.library("另一个库")), asset)
        self.client.headers.update(OTHER)
        self.assertNotEqual(self.register(self.library("其他用户")), asset)

    def test_complete_journal_share_and_clear(self):
        library = self.library("泉州 <三日>")
        pixels = photo()
        asset = self.register(library, data=pixels)
        self.bind_voice(library, [asset], process=False)
        endpoint = f"/libraries/{library}/generations"
        self.assertEqual(self.write("POST", endpoint, json={"revision": "r0"}).json()["error"]["code"],
                         "REVISION_CONFLICT")
        pending = self.write("POST", endpoint, json={"revision": self.detail(library)["revision"]})
        self.assertEqual(pending.json()["error"]["code"], "MISSING_ORIGINALS")
        ready = self.upload(library, dict(kind="original", asset_id=asset, confirmed_at=STAMP), pixels)
        self.assertEqual(ready.status_code, 200, ready.text)
        key = str(uuid4())
        body = {"revision": ready.json()["revision"]}
        queued = self.write("POST", endpoint, json=body, key=key)
        self.assertEqual(queued.status_code, 202, queued.text)
        self.assertEqual(self.write("POST", endpoint, json=body, key=key).json(), queued.json())
        job = queued.json()["job_id"]
        poll = f"/api/v1/generations/{job}"
        self.assertEqual(self.client.get(poll).json()["status"], "queued")
        self.app.state.worker.step()
        self.assertEqual(self.client.get(poll).json()["status"], "transcribing")
        self.app.state.worker.step()
        completed = self.client.get(poll).json()
        self.assertEqual(completed["status"], "completed", completed)
        image = completed["result"]
        result = self.client.get(image["image_url"])
        with Image.open(io.BytesIO(result.content)) as screenshot:
            self.assertEqual(screenshot.size, (2160, image["height_px"]))
        self.assertEqual(self.client.get(image["image_url"], headers=OTHER).status_code, 404)
        share_key = str(uuid4())
        shares_path = f"/artifacts/{job}/shares"
        shared = self.write("POST", shares_path, key=share_key, json={})
        self.assertEqual(shared.status_code, 201, shared.text)
        self.assertEqual(self.write("DELETE", f"/libraries/{library}/originals").status_code, 204)
        self.app.state.storage.sweep()
        self.assertFalse(self.detail(library)["assets"][0]["original_ready"])
        share = path(shared.json()["share_url"])
        link = self.client.get(share, headers=OTHER)
        self.assertEqual(link.status_code, 200)
        self.assertIn("泉州 &lt;三日&gt;", link.text)
        self.assertIn("院子很安静。&lt;script&gt;", link.text)
        self.assertIn("noindex", link.headers["X-Robots-Tag"])
        self.assertEqual(self.client.get(share + "photos/0.jpg", headers=OTHER).status_code, 200)
        with self.app.state.storage.connect(write=True) as db:
            db.execute("UPDATE shares SET expires_at=?", (int(time.time()) - 1,))
        self.assertEqual(self.client.get(share).status_code, 410)
        self.assertEqual(self.write("DELETE", f"/libraries/{library}").status_code, 204)
        self.assertEqual(self.client.get(share).status_code, 404)
        self.assertEqual(self.write("POST", endpoint, json=body, key=key).status_code, 404)
        self.assertEqual(self.write("POST", shares_path, key=share_key, json={}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
