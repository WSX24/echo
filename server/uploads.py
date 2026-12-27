import time

from .catalog import enqueue, get_library, timestamp, touch
from .ingest import SAMPLE_RATE, combine_audio, duration_ms
from .protocol import ApiError, invalid, not_found
from .storage import identifier


class Uploads:
    def __init__(self, storage):
        self.storage = storage

    def apply(self, db, owner, library_id, meta, prepared, created):
        library = get_library(db, owner, library_id)
        if meta.kind == "photo":
            return self.photo(db, library, meta, prepared, created)
        if meta.kind == "audio_chunk":
            return self.chunk(db, library_id, meta, prepared, created)
        if meta.kind == "audio_finish":
            return self.finish(db, library_id, meta, prepared, created)
        if meta.kind == "original":
            return self.original(db, library, meta, prepared, created)
        return self.retry(db, library_id, meta)

    def replay(self, db, owner, library_id, meta, prepared, created):
        library = get_library(db, owner, library_id)
        if meta.kind == "photo" and prepared:
            self.photo(db, library, meta, prepared, created)
        elif meta.kind == "audio_chunk":
            self.chunk(db, library_id, meta, prepared, created)
        elif meta.kind == "original":
            asset = self.get_original(db, library_id, meta.asset_id)
            if not self.storage.original_available(asset, int(time.time())):
                raise ApiError(409, "MISSING_ORIGINALS", "请重新确认上传原片", True, {"asset_ids": [meta.asset_id]})

    def photo(self, db, library, meta, prepared, created):
        library_id = library["id"]
        owner = library["owner"]
        existing_client = db.execute(
            """SELECT p.fingerprint FROM asset_aliases a JOIN photos p ON p.id=a.photo_id
               WHERE a.library_id=? AND a.client_asset_id=?""",
            (library_id, meta.client_asset_id),
        ).fetchone()
        if existing_client is not None and existing_client["fingerprint"] != meta.source_fingerprint:
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "客户端照片编号已登记为其他素材")

        photo = db.execute(
            "SELECT * FROM photos WHERE owner=? AND fingerprint=?", (owner, meta.source_fingerprint)
        ).fetchone()
        photo_id = photo["id"] if photo else identifier()
        thumbnail = None
        if prepared and (not photo or not photo["thumbnail"] or not (self.storage.root / photo["thumbnail"]).is_file()):
            thumbnail = self.storage.store(prepared["path"], ".jpg", created)
        if photo is None:
            db.execute("INSERT INTO photos VALUES (?,?,?,?)", (photo_id, owner, meta.source_fingerprint, thumbnail))
        elif thumbnail:
            db.execute("UPDATE photos SET thumbnail=? WHERE id=?", (thumbnail, photo_id))
            self.storage.garbage(db, (photo["thumbnail"],))
            db.execute(
                """UPDATE libraries SET revision=revision+1 WHERE id IN
                   (SELECT library_id FROM assets WHERE photo_id=?)""",
                (photo_id,),
            )
        added = db.execute(
            """INSERT INTO assets(library_id,photo_id,client_asset_id,captured_at,size_bytes,burst_id)
               VALUES (?,?,?,?,?,?) ON CONFLICT(library_id,photo_id) DO NOTHING""",
            (library_id, photo_id, meta.client_asset_id, meta.captured_at.isoformat(), meta.size_bytes, meta.burst_id),
        ).rowcount
        db.execute(
            "INSERT OR IGNORE INTO asset_aliases VALUES (?,?,?)",
            (library_id, meta.client_asset_id, photo_id),
        )
        if added:
            touch(db, library_id)
        return (200 if photo else 201), {"asset_id": photo_id, "reused": photo is not None}

    def chunk(self, db, library_id, meta, prepared, created):
        key = (library_id, meta.recording_id)
        response = {"recording_id": meta.recording_id, "index": meta.index, "received": True}
        existing = db.execute(
            "SELECT digest,path FROM chunks WHERE library_id=? AND recording_id=? AND idx=?", (*key, meta.index)
        ).fetchone()
        if existing is not None:
            if existing["digest"] != prepared["digest"]:
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该分片编号已收到不同内容")
            if existing["path"] and not (self.storage.root / existing["path"]).is_file():
                path = self.storage.store(prepared["path"], ".wav", created)
                db.execute(
                    "UPDATE chunks SET path=? WHERE library_id=? AND recording_id=? AND idx=?",
                    (path, *key, meta.index),
                )
            db.execute("UPDATE recordings SET touched_at=? WHERE library_id=? AND id=?", (int(time.time()), *key))
            return 200, response
        if db.execute("SELECT 1 FROM voices WHERE library_id=? AND recording_id=?", key).fetchone():
            raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该录音已经结束")
        db.execute(
            """INSERT INTO recordings VALUES (?,?,?)
               ON CONFLICT(library_id,id) DO UPDATE SET touched_at=excluded.touched_at""",
            (*key, int(time.time())),
        )
        path = self.storage.store(prepared["path"], ".wav", created)
        db.execute(
            "INSERT INTO chunks VALUES (?,?,?,?,?,?)",
            (*key, meta.index, prepared["digest"], prepared["frames"], path),
        )
        return 200, response

    def finish_snapshot(self, db, library_id, meta, *, check_files=False):
        key = (library_id, meta.recording_id)
        if meta.binding_source == "manual" and len(meta.asset_ids) != 1:
            raise invalid("补录须绑定一张照片", "asset_ids")
        valid_assets = {row[0] for row in db.execute("SELECT photo_id FROM assets WHERE library_id=?", (library_id,))}
        if not set(meta.asset_ids) <= valid_assets:
            raise invalid("录音只能绑定本库照片", "asset_ids")
        chunks = db.execute(
            "SELECT idx,digest,frames,path FROM chunks WHERE library_id=? AND recording_id=? ORDER BY idx", key
        ).fetchall()
        existing = db.execute("SELECT * FROM voices WHERE library_id=? AND recording_id=?", key).fetchone()
        received = {
            row["idx"] for row in chunks
            if existing is not None or (row["path"] and (not check_files or (self.storage.root / row["path"]).is_file()))
        }
        missing = [idx for idx in range(meta.chunk_count) if idx not in received]
        if missing:
            raise ApiError(409, "MISSING_CHUNKS", "录音缺少分片", True, {
                "recording_id": meta.recording_id, "missing_indexes": missing,
            })
        if len(chunks) != meta.chunk_count:
            raise invalid("分片总数与已上传分片不符", "chunk_count")
        frames = sum(row["frames"] for row in chunks)
        duration = duration_ms(frames)
        if meta.binding_source == "manual" and not SAMPLE_RATE <= frames <= 60 * SAMPLE_RATE:
            raise invalid("补录须为 1–60 秒", "chunk_count")
        if frames * 2 > (2**32 - 45):
            raise ApiError(413, "FILE_TOO_LARGE", "录音超出 WAV 文件容量")
        if existing is not None:
            bound = {row[0] for row in db.execute("SELECT asset_id FROM bindings WHERE voice_id=?", (existing["id"],))}
            if (timestamp(existing["recorded_at"]) != meta.recorded_at
                    or existing["binding_source"] != meta.binding_source or bound != set(meta.asset_ids)):
                raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该录音已用其他参数提交")
            return chunks, duration, {"voice_id": existing["id"], "status": existing["status"]}
        return chunks, duration, None

    def prepare_finish(self, owner, library_id, meta, destination):
        with self.storage.connect() as db:
            get_library(db, owner, library_id)
            chunks, _, existing = self.finish_snapshot(db, library_id, meta)
        if existing is not None:
            return None
        try:
            parts = ((self.storage.root / row["path"], row["frames"]) for row in chunks)
            combine_audio(destination, parts)
        except FileNotFoundError:
            # A concurrent finish or the sweeper can retire the files while the copy runs.
            with self.storage.connect() as db:
                get_library(db, owner, library_id)
                _, _, existing = self.finish_snapshot(db, library_id, meta, check_files=True)
            if existing is not None:
                return None
            raise ApiError(503, "SERVICE_BUSY", "录音分片已更新，请重试结束录音", True) from None
        return destination, [tuple(row) for row in chunks]

    def finish(self, db, library_id, meta, prepared, created):
        chunks, duration, existing = self.finish_snapshot(db, library_id, meta)
        if existing is not None:
            return 202, existing
        # Commit only if the ordered indexes, digests, frame counts and paths still match the copy.
        if prepared is None or prepared[1] != [tuple(row) for row in chunks]:
            raise ApiError(503, "SERVICE_BUSY", "录音分片已更新，请重试结束录音", True)
        stored = self.storage.store(prepared[0], ".wav", created)
        key = (library_id, meta.recording_id)
        voice_id = identifier()
        db.execute(
            """INSERT INTO voices(id,library_id,recording_id,recorded_at,binding_source,duration_ms,audio,status)
               VALUES (?,?,?,?,?,?,?,'processing')""",
            (voice_id, *key, meta.recorded_at.isoformat(), meta.binding_source, duration, stored),
        )
        db.executemany(
            "INSERT INTO bindings VALUES (?,?,?)", ((library_id, voice_id, asset_id) for asset_id in meta.asset_ids)
        )
        self.storage.garbage(db, (row["path"] for row in chunks))
        db.execute("UPDATE chunks SET path=NULL WHERE library_id=? AND recording_id=?", key)
        enqueue(db, "asr", library_id, {"voice_id": voice_id})
        touch(db, library_id)
        return 202, {"voice_id": voice_id, "status": "processing"}

    @staticmethod
    def get_original(db, library_id, asset_id):
        asset = db.execute(
            "SELECT photo_id,original,original_expires FROM assets WHERE library_id=? AND photo_id=?",
            (library_id, asset_id),
        ).fetchone()
        if asset is None:
            raise not_found()
        return asset

    def original(self, db, library, meta, prepared, created):
        library_id = library["id"]
        asset = self.get_original(db, library_id, meta.asset_id)
        revision = f"r{library['revision']}"
        now = int(time.time())
        if not self.storage.original_available(asset, now):
            if asset["original"]:
                self.storage.retire_originals(db, library_id, [asset], "本次生成的原片已失效，请重新生成")
            path = self.storage.store(prepared["path"], prepared["suffix"], created)
            db.execute(
                "UPDATE assets SET original=?,original_expires=? WHERE library_id=? AND photo_id=?",
                (path, now + 7 * 86400, library_id, meta.asset_id),
            )
            revision = touch(db, library_id)
        return 200, {"asset_id": meta.asset_id, "original_ready": True, "revision": revision}

    @staticmethod
    def retry(db, library_id, meta):
        voice = db.execute(
            "SELECT status FROM voices WHERE library_id=? AND id=?", (library_id, meta.voice_id)
        ).fetchone()
        if voice is None:
            raise not_found()
        status = voice["status"]
        if status == "failed":
            status = "processing"
            db.execute("UPDATE voices SET status=? WHERE id=?", (status, meta.voice_id))
            enqueue(db, "asr", library_id, {"voice_id": meta.voice_id})
            touch(db, library_id)
        return 202, {"voice_id": meta.voice_id, "status": status}
