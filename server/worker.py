import json
import logging
import os
import shutil
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from pydantic import ValidationError

from .catalog import media_pipeline, p4_voice, touch, voice_rows
from .journal import read_journal, restore_shared_voices
from .protocol import ApiError
from .render import render_journal
from .storage import json_text

log = logging.getLogger("uvicorn.error.echo.worker")


class Worker:
    def __init__(self, storage, settings, pipeline=media_pipeline, renderer=render_journal):
        self.storage = storage
        self.settings = settings
        self.pipeline = pipeline
        self.renderer = renderer
        self.stop = Event()
        self.wakeup = Event()
        self.cleanup_requested = Event()

    def start(self):
        with self.storage.connect(write=True) as db:
            db.execute(
                """UPDATE jobs SET status='queued', progress=0
                   WHERE status IN ('transcribing','selecting','rendering')"""
            )
            known = {row[0] for row in db.execute("SELECT id FROM artifacts")}
            self.storage.garbage(db, (
                f"artifacts/{path.name}" for path in (self.storage.root / "artifacts").iterdir()
                if path.name not in known
            ))
            self.storage.garbage(db, (
                f"staging/{path.name}" for path in (self.storage.root / "staging").iterdir()
            ))
            self.storage.collect_unreferenced_uploads(db)
        self.storage.sweep()
        self.thread = Thread(target=self.run, daemon=True, name="echo-jobs")
        self.maintenance = Thread(target=self.clean, daemon=True, name="echo-storage")
        self.thread.start()
        self.maintenance.start()

    def close(self):
        self.stop.set()
        self.wakeup.set()
        self.cleanup_requested.set()
        self.thread.join()
        self.maintenance.join()

    def notify(self, cleanup=False):
        self.wakeup.set()
        if cleanup:
            self.cleanup_requested.set()

    def clean(self):
        while not self.stop.is_set():
            self.cleanup_requested.wait(30)
            self.cleanup_requested.clear()
            if self.stop.is_set():
                return
            try:
                self.storage.sweep()
            except Exception:
                log.exception("Cloud copy cleanup failed")

    def run(self):
        while not self.stop.is_set():
            try:
                if self.step():
                    continue
            except Exception:
                log.exception("Queue operation failed")
            self.wakeup.wait(1)
            self.wakeup.clear()

    def claim(self):
        with self.storage.connect() as db:
            pending = db.execute(
                """SELECT 1 FROM jobs WHERE status='queued' OR (kind='journal' AND status='transcribing') LIMIT 1"""
            ).fetchone()
        if not pending:
            return None
        with self.storage.connect(write=True) as db:
            job = db.execute(
                """SELECT * FROM jobs WHERE status='queued' OR (kind='journal' AND status='transcribing')
                   ORDER BY rowid LIMIT 1"""
            ).fetchone()
            if job is None:
                return None
            status, progress = ("transcribing", 20) if job["kind"] == "asr" else ("selecting", 50)
            db.execute("UPDATE jobs SET status=?, progress=? WHERE id=?", (status, progress, job["id"]))
            if job["kind"] == "asr":
                voice_id = json.loads(job["payload"])["voice_id"]
                changed = db.execute(
                    """UPDATE jobs SET status='transcribing', progress=20 WHERE kind='journal'
                       AND status='queued' AND library_id=?
                       AND (? IN (SELECT value FROM json_each(payload,'$.asr_jobs'))
                            OR (json_type(payload,'$.asr_jobs') IS NULL AND created_at>=?
                                AND ? IN (SELECT value FROM json_each(payload,'$.voice_ids'))))
                       RETURNING id""",
                    (job["library_id"], job["id"], job["created_at"], voice_id),
                ).fetchall()
                for row in changed:
                    log.info("job=%s status=transcribing", row["id"])
        log.info("job=%s status=%s", job["id"], status)
        return job

    def step(self):
        job = self.claim()
        if job is None:
            return False
        payload = json.loads(job["payload"])
        try:
            if job["kind"] == "asr":
                self.transcribe(job, payload["voice_id"])
            else:
                self.generate(job, payload)
        except ApiError as error:
            self.fail(job, payload, error)
        except Exception:
            log.exception("Job processing failed job=%s", job["id"])
            code = "ASR_FAILED" if job["kind"] == "asr" else "INTERNAL_ERROR"
            self.fail(job, payload, ApiError(500, code, "任务处理失败", True))
        return True

    def transcribe(self, job, voice_id):
        with self.storage.connect() as db:
            voice = db.execute("SELECT audio FROM voices WHERE id=?", (voice_id,)).fetchone()
        if voice is None:
            return
        outcome = self.pipeline().transcribe(self.storage.root / voice["audio"])
        text = outcome["clean_text"].strip()
        timestamps = outcome["timestamps_ms"] if text else []
        if text and not timestamps:
            raise ValueError("ASR returned text without timing information")
        with self.storage.connect(write=True) as db:
            if not db.execute(
                """UPDATE voices SET status=?,clean_text=?,timestamps=?
                   WHERE id=? AND status='processing'""",
                ("ready" if text else "silent", text, json_text(timestamps), voice_id),
            ).rowcount:
                return
            touch(db, job["library_id"])
            db.execute("UPDATE jobs SET status='completed',progress=100 WHERE id=?", (job["id"],))
        log.info("job=%s status=completed", job["id"])

    def generate(self, job, payload):
        with self.storage.connect() as db:
            voice_ids = set(payload["voice_ids"])
            voices = [
                voice for voice in voice_rows(db, job["library_id"]) if voice["id"] in voice_ids
            ]
            asr_status = self.snapshot_asr_status(db, job, payload)
        failed = any(asr_status.get(voice["id"], voice["status"]) == "failed" for voice in voices)
        usable = [
            p4_voice(voice) for voice in voices
            if voice["status"] == "ready" and asr_status.get(voice["id"], "completed") == "completed"
        ]
        if not usable:
            if failed:
                raise ApiError(422, "ASR_FAILED", "转写失败，请重试转写后重新生成", True)
            raise ApiError(422, "NO_SPEECH", "至少留一句声音")
        pipeline = self.pipeline()
        photos = []
        sources = self.authorized_originals(job, payload)
        if sources is None:
            return
        for asset in payload["assets"]:
            path = sources[asset["id"]]
            try:
                scores = pipeline.analyze(path)
                photos.append(dict(
                    {key: asset[key] for key in ("id", "captured_at", "fingerprint")},
                    quality=scores["quality"], phash=scores["phash"],
                ))
            except Exception:
                log.exception("Photo analysis failed job=%s asset=%s", job["id"], asset["id"])
                raise ApiError(500, "ANALYSIS_FAILED", "原片分析失败", True) from None
        library = pipeline.Library.model_validate(
            dict(id=job["library_id"], name=payload["name"], assets=photos, voices=usable)
        )
        # Originals may have expired or been cleared while analyzing the photos.
        if self.authorized_originals(job, payload) is None:
            return
        semantic = {}
        try:
            output = pipeline.generate_log(library, image_paths=sources, semantic_status=semantic)
        except ValidationError:
            raise
        except ValueError as exc:
            if str(exc).endswith("没有可用的独立或共享配图，请调整绑定"):
                raise ApiError(422, "NO_USABLE_PHOTO", "没有可用的独立或共享配图，请调整绑定") from None
            if str(exc) == "没有可用的配图":
                raise ApiError(422, "NO_USABLE_PHOTO", str(exc)) from None
            if str(exc) == "至少留一句声音":
                raise ApiError(422, "NO_SPEECH", str(exc)) from None
            raise
        finally:
            used, reason = semantic.get("semantic_used"), semantic.get("fallback_reason")
            level = logging.INFO if used and reason is None else logging.WARNING
            log.log(level, "job=%s semantic_used=%s fallback_reason=%s", job["id"], used, reason)
        journal = validate_journal(pipeline, library, output)
        with self.storage.connect(write=True) as db:
            if not db.execute(
                "UPDATE jobs SET status='rendering',progress=80 WHERE id=? AND status='selecting'", (job["id"],)
            ).rowcount:
                return
        log.info("job=%s status=rendering", job["id"])
        with TemporaryDirectory(dir=self.storage.root / "staging") as temporary:
            target = Path(temporary) / "journal"
            try:
                width, height = self.renderer(journal, sources, target, self.settings.font)
            except Exception:
                log.exception("Journal rendering failed job=%s", job["id"])
                raise ApiError(500, "RENDER_FAILED", "图文日志渲染失败", True) from None
            self.publish(job, payload, target, width, height)

    def authorized_originals(self, job, payload):
        with self.storage.connect() as db:
            if not db.execute("SELECT 1 FROM jobs WHERE id=? AND status='selecting'", (job["id"],)).fetchone():
                return None
            current = {row["photo_id"]: row for row in db.execute(
                "SELECT photo_id,original,original_expires FROM assets WHERE library_id=?", (job["library_id"],)
            )}
        now = int(time.time())
        sources = {}
        missing = []
        for asset in payload["assets"]:
            row = current.get(asset["id"])
            if (row is None or row["original"] != asset["original"]
                    or not self.storage.original_available(row, now)):
                missing.append(asset["id"])
            else:
                sources[asset["id"]] = self.storage.root / row["original"]
        if missing:
            raise ApiError(409, "MISSING_ORIGINALS", "生成所需原片不可用，请重新确认上传", True, {"asset_ids": missing})
        return sources

    @staticmethod
    def snapshot_asr_status(db, job, payload):
        if "asr_jobs" in payload:
            attempts = payload["asr_jobs"]
            status = {row["id"]: row["status"] for row in db.execute(
                """SELECT id,status FROM jobs WHERE library_id=? AND kind='asr'
                   AND id IN (SELECT value FROM json_each(?))""",
                (job["library_id"], json_text(list(attempts.values()))),
            )}
            return {voice_id: status.get(attempt_id, "failed") for voice_id, attempt_id in attempts.items()}

        # Queued jobs written before ASR attempts were recorded can use the latest attempt at submission.
        return {row["voice_id"]: row["status"] for row in db.execute(
            """SELECT status,json_extract(payload,'$.voice_id') AS voice_id FROM jobs
               WHERE library_id=? AND kind='asr' AND created_at<=? ORDER BY created_at,id""",
            (job["library_id"], job["created_at"]),
        )}

    def publish(self, job, payload, target, width, height):
        destination = self.storage.root / "artifacts" / job["id"]
        moved = False
        try:
            with self.storage.connect(write=True) as db:
                if not db.execute(
                    "UPDATE jobs SET status='completed',progress=100 WHERE id=? AND status='rendering'",
                    (job["id"],),
                ).rowcount:
                    return
                os.replace(target, destination)
                moved = True
                db.execute("INSERT INTO artifacts VALUES (?,?,?)", (job["id"], width, height))
                deadline = int(time.time()) + 24 * 3600 - 30
                db.executemany(
                    """UPDATE assets SET original_expires=MIN(COALESCE(original_expires, ?), ?)
                       WHERE library_id=? AND photo_id=? AND original=?""",
                    ((deadline, deadline, job["library_id"], a["id"], a["original"]) for a in payload["assets"]),
                )
        except BaseException:
            if moved:
                shutil.rmtree(destination)
            raise
        log.info("job=%s status=completed", job["id"])

    def fail(self, job, payload, error):
        with self.storage.connect(write=True) as db:
            if not db.execute(
                """UPDATE jobs SET status='failed',error=?
                   WHERE id=? AND status IN ('transcribing','selecting','rendering')""",
                (json_text(error.payload()), job["id"]),
            ).rowcount:
                return
            if job["kind"] == "asr":
                db.execute("UPDATE voices SET status='failed' WHERE id=?", (payload["voice_id"],))
                touch(db, job["library_id"])
        log.warning("job=%s status=failed code=%s", job["id"], error.code)


def validate_journal(pipeline, library, output):
    journal = read_journal(pipeline.Journal, output)
    if journal["library_id"] != library.id or journal["title"] != library.name:
        raise ValueError("Journal does not match the source library")
    assets = {photo.id: photo for photo in library.assets}
    voices = {voice.id: voice for voice in library.voices}
    for day in journal["days"]:
        times = [entry["time"] for entry in day["entries"]]
        if times != sorted(times):
            raise ValueError("Journal entries are out of chronological order")
        for entry in day["entries"]:
            voice = voices.get(entry["voice_id"])
            if (voice is None or entry["text"] != voice.clean_text.strip()
                    or not set(entry["asset_ids"]) <= set(voice.asset_ids)):
                raise ValueError("Journal entry does not match its source voice")
            stamps = [assets[asset_id].captured_at for asset_id in entry["asset_ids"]]
            if (any(stamp.date().isoformat() != day["date"] for stamp in stamps)
                    or stamps[0].strftime("%H:%M") != entry["time"]):
                raise ValueError("Journal entry time does not match source photos")
    restore_shared_voices(journal, library.voices)
    return journal
