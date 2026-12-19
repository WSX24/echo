import io
import json
import random
import time
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi.testclient import TestClient
from PIL import Image

from .app import create_app
from .catalog import media_pipeline
from .storage import Settings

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
        self.app = create_app(
            Settings(self.root, "http://testserver", {"alice": "a" * 40, "bob": "b" * 40}),
            pipeline=lambda: self.pipeline, background=False,
        )
        self.client = TestClient(self.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.client.headers["Authorization"] = "Bearer " + "a" * 40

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

    def register(self, library, number=1, data=None):
        meta = dict(kind="photo", client_asset_id=f"p{number}", source_fingerprint=f"fp{number}",
                    captured_at=STAMP, size_bytes=5)
        result = self.upload(library, meta, data)
        self.assertIn(result.status_code, (200, 201), result.text)
        return result.json()["asset_id"]

    def detail(self, library):
        response = self.client.get(f"/api/v1/libraries/{library}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def bind_voice(self, library, assets, index=1, *, process=True):
        recording = f"round{index}"
        chunk = self.upload(library, dict(kind="audio_chunk", recording_id=recording, index=0, duration_ms=1000), wav())
        self.assertEqual(chunk.status_code, 200, chunk.text)
        voice = self.upload(library, dict(kind="audio_finish", recording_id=recording, chunk_count=1,
                                        recorded_at=STAMP, asset_ids=assets, binding_source="auto"))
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
        with self.assertLogs("echo.worker", "WARNING"):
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
        shared = self.write("POST", f"/artifacts/{job}/shares", json={})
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


if __name__ == "__main__":
    unittest.main()
