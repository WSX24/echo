import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from importlib import import_module

from .protocol import ApiError, invalid, not_found, page
from .storage import identifier, json_text

log = logging.getLogger("echo.catalog")


def media_pipeline():
    try:
        return import_module("media")
    except ModuleNotFoundError as error:
        if error.name != "media":
            raise
        raise RuntimeError("Echo needs the P4 media package. See server/README.md for setup.") from error


def get_library(db, owner, library_id):
    row = db.execute("SELECT * FROM libraries WHERE id=? AND owner=?", (library_id, owner)).fetchone()
    if row is None:
        raise not_found()
    return row


def touch(db, library_id):
    db.execute("UPDATE libraries SET revision=revision+1 WHERE id=?", (library_id,))
    return "r" + str(db.execute("SELECT revision FROM libraries WHERE id=?", (library_id,)).fetchone()[0])


def asset_rows(db, library_id):
    assets = db.execute(
        """SELECT a.*, p.fingerprint, p.thumbnail FROM assets a JOIN photos p ON p.id=a.photo_id
           WHERE a.library_id=?""",
        (library_id,),
    )
    return sorted(assets, key=lambda row: (timestamp(row["captured_at"]), row["photo_id"]))


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def voice_rows(db, library_id):
    bindings = defaultdict(list)
    for row in db.execute(
        "SELECT voice_id, asset_id FROM bindings WHERE library_id=? ORDER BY asset_id", (library_id,)
    ):
        bindings[row["voice_id"]].append(row["asset_id"])
    voices = db.execute("SELECT * FROM voices WHERE library_id=?", (library_id,))
    return [
        dict(voice, asset_ids=bindings[voice["id"]])
        for voice in sorted(voices, key=lambda row: (timestamp(row["recorded_at"]), row["id"]))
    ]


class Catalog:
    def __init__(self, settings, storage, pipeline=media_pipeline):
        self.settings = settings
        self.storage = storage
        self.pipeline = pipeline
        self.base = settings.public_url + "/api/v1"
        self.thumbnail_scores = lru_cache(maxsize=2048)(self.analyze_thumbnail)

    def thumbnail(self, asset):
        if asset["thumbnail"] and (self.storage.root / asset["thumbnail"]).is_file():
            return f"{self.base}/thumb/{asset['photo_id']}"
        return None

    def analyze_thumbnail(self, relative):
        try:
            result = self.pipeline().analyze(self.storage.root / relative)
        except (OSError, ValueError):
            log.warning("Could not score thumbnail for search", exc_info=True)
            return {}
        return {"quality": result["quality"], "phash": result["phash"]}

    def summary(self, library, assets, voice_count):
        dates = sorted({timestamp(asset["captured_at"]).date().isoformat() for asset in assets})
        return {
            "id": library["id"], "name": library["name"], "created_at": library["created_at"],
            "date_range": [dates[0], dates[-1]] if dates else None,
            "cover_url": next((url for a in reversed(assets) if (url := self.thumbnail(a))), None),
            "photo_count": len(assets), "voice_count": voice_count,
        }

    def create(self, db, owner, name):
        library = {
            "id": identifier(), "owner": owner, "name": name,
            "created_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        }
        db.execute("INSERT INTO libraries(id,owner,name,created_at) VALUES (:id,:owner,:name,:created_at)", library)
        return 201, self.summary(library, [], 0)

    def libraries(self, owner, token, limit, cursor):
        with self.storage.connect() as db:
            items = []
            for library in db.execute("SELECT * FROM libraries WHERE owner=?", (owner,)):
                assets = asset_rows(db, library["id"])
                recent = assets[-1]["captured_at"] if assets else library["created_at"]
                count = db.execute(
                    "SELECT count(*) FROM voices WHERE library_id=? AND status='ready'", (library["id"],)
                ).fetchone()[0]
                items.append((-timestamp(recent).timestamp(), library["id"], self.summary(library, assets, count)))
            rows, next_cursor = page(
                [item[2] for item in sorted(items)], limit=limit, cursor=cursor, scope=[owner, "libraries"], token=token
            )
        return {"items": rows, "next_cursor": next_cursor}

    def detail(self, owner, token, library_id, limit, cursor, focus):
        if cursor is not None and focus is not None:
            raise invalid("定位时不能同时传分页游标", "focus")
        now = int(time.time())
        with self.storage.connect() as db:
            library = get_library(db, owner, library_id)
            assets = [
                {
                    "id": row["photo_id"], "client_asset_id": row["client_asset_id"],
                    "captured_at": row["captured_at"], "thumbnail_url": self.thumbnail(row),
                    "original_ready": self.storage.original_available(row, now), "size_bytes": row["size_bytes"],
                    "burst_id": row["burst_id"],
                }
                for row in asset_rows(db, library_id)
            ]
            rows, next_cursor = page(
                assets, limit=limit, cursor=cursor, scope=[owner, library_id, library["revision"]],
                token=token, focus=focus,
            )
            visible_ids = {row["id"] for row in rows}
            voices = [
                {
                    "id": voice["id"], "recorded_at": voice["recorded_at"], "asset_ids": voice["asset_ids"],
                    "binding_source": voice["binding_source"], "duration_ms": voice["duration_ms"],
                    "audio_url": (
                        f"{self.base}/audio/{voice['id']}"
                        if voice["audio"] and (self.storage.root / voice["audio"]).is_file() else None
                    ),
                    "status": voice["status"], "clean_text": voice["clean_text"],
                }
                for voice in voice_rows(db, library_id) if visible_ids.intersection(voice["asset_ids"])
            ]
        missing = [row for row in assets if not row["original_ready"]]
        return {
            "id": library_id, "name": library["name"], "revision": f"r{library['revision']}",
            "assets": rows, "voices": voices, "next_cursor": next_cursor,
            "missing_originals": {"count": len(missing), "size_bytes": sum(row["size_bytes"] for row in missing)},
        }

    def search(self, owner, token, query, limit, cursor):
        query = query.strip()
        if not query:
            raise invalid("请输入搜索关键词", "q")
        with self.storage.connect() as db:
            sources = [
                (
                    library, asset_rows(db, library["id"]),
                    [p4_voice(voice) for voice in voice_rows(db, library["id"]) if voice["status"] == "ready"],
                )
                for library in db.execute("SELECT * FROM libraries WHERE owner=?", (owner,))
            ]
        snapshots = []
        thumbnails = {}
        for library, rows, voices in sources:
            assets = []
            for row in rows:
                url = self.thumbnail(row)
                attributes = self.thumbnail_scores(row["thumbnail"]) if url else {}
                assets.append(p4_asset(row, **attributes))
                thumbnails[(library["id"], row["photo_id"])] = url
            snapshots.append({"id": library["id"], "name": library["name"], "assets": assets, "voices": voices})
        hits = self.pipeline().search(snapshots, query) if snapshots else []
        for hit in hits:
            for item in (hit, *hit["folded"]):
                item["thumbnail_url"] = thumbnails[(item["library_id"], item["asset_id"])]
        rows, next_cursor = page(hits, limit=limit, cursor=cursor, scope=[owner, "search", query], token=token)
        return {"items": rows, "next_cursor": next_cursor}

    def clear(self, db, owner, library_id):
        get_library(db, owner, library_id)
        originals = db.execute(
            "SELECT photo_id,original FROM assets WHERE library_id=? AND original IS NOT NULL", (library_id,)
        ).fetchall()
        self.storage.retire_originals(db, library_id, originals, "云端原片已清除，请重新确认上传")
        return 204, None

    def delete(self, db, owner, library_id):
        get_library(db, owner, library_id)
        for query in (
            "SELECT original FROM assets WHERE library_id=?",
            "SELECT audio FROM voices WHERE library_id=?",
            "SELECT path FROM chunks WHERE library_id=?",
            "SELECT 'artifacts/' || j.id FROM jobs j JOIN artifacts a ON a.id=j.id WHERE j.library_id=?",
        ):
            self.storage.garbage(db, (row[0] for row in db.execute(query, (library_id,))))
        db.execute("DELETE FROM libraries WHERE id=?", (library_id,))
        # Sweep reclaims thumbnails only after their last library reference has been removed.
        return 204, None


def p4_asset(row, quality=0, phash="0000000000000000"):
    return dict(
        id=row["photo_id"], captured_at=row["captured_at"], fingerprint=row["fingerprint"],
        quality=quality, phash=phash,
    )


def p4_voice(row):
    return {key: row[key] for key in ("id", "recorded_at", "asset_ids", "binding_source", "clean_text")}


def enqueue(db, kind, library_id, payload):
    job_id = identifier()
    db.execute(
        "INSERT INTO jobs(id,library_id,kind,payload,status,created_at) VALUES (?,?,?,?,'queued',?)",
        (job_id, library_id, kind, json_text(payload), time.time_ns()),
    )
    return job_id


def begin_generation(db, storage, owner, library_id, revision):
    library = get_library(db, owner, library_id)
    if revision != f"r{library['revision']}":
        raise ApiError(409, "REVISION_CONFLICT", "库内容已变化，请重新获取详情", True)
    assets = asset_rows(db, library_id)
    voices = [voice for voice in voice_rows(db, library_id) if voice["status"] in {"processing", "ready"}]
    if not assets or not voices:
        raise ApiError(422, "NO_SPEECH", "至少留一句声音")
    now = int(time.time())
    missing = [row["photo_id"] for row in assets if not storage.original_available(row, now)]
    if missing:
        raise ApiError(409, "MISSING_ORIGINALS", "生成前请先上传原片", True, {"asset_ids": missing})
    active_asr = {
        row["voice_id"]: row for row in db.execute(
            """SELECT id,status,json_extract(payload,'$.voice_id') AS voice_id FROM jobs
               WHERE library_id=? AND kind='asr' AND status IN ('queued','transcribing')""",
            (library_id,),
        )
    }
    pending = [active_asr[voice["id"]] for voice in voices if voice["status"] == "processing"]
    payload = {
        "name": library["name"],
        "assets": [dict(p4_asset(row), original=row["original"]) for row in assets],
        "voice_ids": [voice["id"] for voice in voices],
        "asr_jobs": {row["voice_id"]: row["id"] for row in pending},
    }
    job_id = enqueue(db, "journal", library_id, payload)
    if any(row["status"] == "transcribing" for row in pending):
        db.execute("UPDATE jobs SET status='transcribing',progress=20 WHERE id=?", (job_id,))
    return 202, {
        "job_id": job_id, "library_id": library_id, "status": "queued",
        "progress": 0, "result": None, "error": None,
    }


def job_result(db, owner, job_id, base):
    job = db.execute(
        """SELECT j.*, a.width_px, a.height_px FROM jobs j JOIN libraries l ON l.id=j.library_id
           LEFT JOIN artifacts a ON a.id=j.id WHERE j.id=? AND j.kind='journal' AND l.owner=?""",
        (job_id, owner),
    ).fetchone()
    if job is None:
        raise not_found()
    result = None
    if job["status"] == "completed":
        result = {
            "artifact_id": job_id, "image_url": f"{base}/artifacts/{job_id}/image",
            "width_px": job["width_px"], "height_px": job["height_px"],
        }
    return {
        "job_id": job_id, "library_id": job["library_id"], "status": job["status"],
        "progress": job["progress"], "result": result, "error": json.loads(job["error"]) if job["error"] else None,
    }
