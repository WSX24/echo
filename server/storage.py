import json
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


@dataclass
class Settings:
    root: Path
    public_url: str
    tokens: dict[str, str] = field(repr=False)
    font: Path | None = None

    def __post_init__(self):
        self.root = self.root.resolve()
        self.public_url = self.public_url.rstrip("/")
        url = urlsplit(self.public_url)
        if url.scheme not in ("http", "https") or not url.netloc or any(
            (url.username, url.password, url.path, url.query, url.fragment)
        ):
            raise ValueError("ECHO_PUBLIC_URL must be an HTTP(S) origin")
        if not isinstance(self.tokens, dict) or not self.tokens or any(
            not isinstance(owner, str) or not owner
            or not isinstance(token, str) or not (32 <= len(token) <= 256)
            or not token.isascii() or any(char.isspace() for char in token)
            for owner, token in self.tokens.items()
        ) or len(set(self.tokens.values())) != len(self.tokens):
            raise ValueError("ECHO_TOKENS must map owners to distinct ASCII tokens of at least 32 characters")
        if self.font:
            self.font = self.font.resolve(strict=True)
            if self.font.suffix.lower() not in {".ttf", ".otf", ".woff2"} or not self.font.is_file():
                raise ValueError("ECHO_FONT must be a TTF, OTF or WOFF2 file")

    @classmethod
    def from_env(cls):
        font = os.environ.get("ECHO_FONT")
        return cls(
            Path(os.environ.get("ECHO_DATA_DIR", ".echo-data")),
            os.environ.get("ECHO_PUBLIC_URL", "http://127.0.0.1:8000"),
            json.loads(os.environ.get("ECHO_TOKENS", "{}")),
            Path(font) if font else None,
        )


def identifier():
    return uuid4().hex


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class Storage:
    def __init__(self, root):
        self.root = root
        for directory in ("media", "artifacts", "staging"):
            (root / directory).mkdir(parents=True, exist_ok=True)
        self.database = root / "echo.sqlite3"
        with closing(sqlite3.connect(self.database, isolation_level=None, timeout=15)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(Path(__file__).with_name("schema.sql").read_text("utf-8"))

    @contextmanager
    def exclusive_worker(self):
        # Keep a separate database locked for the worker lifetime. App transactions use echo.sqlite3.
        with closing(sqlite3.connect(self.root / "worker.sqlite3", isolation_level=None, timeout=0)) as lock:
            try:
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                if str(exc) != "database is locked":
                    raise
                raise RuntimeError("Another Echo worker is using this data directory") from exc
            yield

    @contextmanager
    def connect(self, *, write=False):
        db = sqlite3.connect(self.database, isolation_level=None, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def store(self, temporary, suffix, created):
        relative = f"media/{identifier()}{suffix}"
        temporary.replace(self.root / relative)
        created.append(relative)
        return relative

    @staticmethod
    def garbage(db, paths):
        db.executemany("INSERT OR IGNORE INTO garbage VALUES (?)", ((path,) for path in paths if path))

    def original_available(self, asset, now):
        return bool(
            asset["original"]
            and (asset["original_expires"] is None or asset["original_expires"] > now)
            and (self.root / asset["original"]).is_file()
        )

    def retire_originals(self, db, library_id, originals, message):
        ids_by_path = {row["original"]: row["photo_id"] for row in originals if row["original"]}
        if not ids_by_path:
            return
        active = db.execute(
            """SELECT id,payload FROM jobs WHERE library_id=? AND kind='journal'
               AND status IN ('queued','transcribing','selecting','rendering')""",
            (library_id,),
        ).fetchall()
        for job in active:
            affected = [
                asset["id"] for asset in json.loads(job["payload"])["assets"] if asset["original"] in ids_by_path
            ]
            if affected:
                error = json_text({
                    "code": "MISSING_ORIGINALS", "message": message, "retryable": True,
                    "details": {"asset_ids": affected},
                })
                db.execute("UPDATE jobs SET status='failed',error=? WHERE id=?", (error, job["id"]))
        db.executemany(
            """UPDATE assets SET original=NULL,original_expires=NULL
               WHERE library_id=? AND photo_id=? AND original=?""",
            ((library_id, photo_id, path) for path, photo_id in ids_by_path.items()),
        )
        db.execute("UPDATE libraries SET revision=revision+1 WHERE id=?", (library_id,))
        self.garbage(db, ids_by_path)

    def collect_unreferenced_uploads(self, db):
        referenced = {row[0] for row in db.execute(
            """SELECT thumbnail FROM photos UNION SELECT original FROM assets
               UNION SELECT path FROM chunks UNION SELECT audio FROM voices"""
        )}
        self.garbage(db, (
            f"media/{path.name}" for path in (self.root / "media").iterdir()
            if re.fullmatch(r"[0-9a-f]{32}\.(jpg|png|wav)", path.name) and f"media/{path.name}" not in referenced
        ))

    def sweep(self, now=None):
        now = int(time.time()) if now is None else now
        with self.connect(write=True) as db:
            unreferenced = db.execute(
                """DELETE FROM photos WHERE NOT EXISTS (
                       SELECT 1 FROM assets WHERE assets.photo_id=photos.id
                   ) RETURNING thumbnail"""
            ).fetchall()
            self.garbage(db, (row["thumbnail"] for row in unreferenced))

            expired = {}
            for row in db.execute(
                "SELECT library_id,photo_id,original FROM assets WHERE original_expires<=?", (now,),
            ):
                expired.setdefault(row["library_id"], []).append(row)
            for library_id, originals in expired.items():
                self.retire_originals(db, library_id, originals, "云端原片已过期，请重新确认上传")

            orphaned = db.execute(
                """SELECT c.path FROM chunks c JOIN recordings r
                   ON r.library_id=c.library_id AND r.id=c.recording_id
                   WHERE r.touched_at <= ? AND NOT EXISTS (
                       SELECT 1 FROM voices v WHERE v.library_id=r.library_id AND v.recording_id=r.id
                   )""",
                (now - 7 * 86400,),
            ).fetchall()
            self.garbage(db, (row["path"] for row in orphaned))
            db.execute(
                """DELETE FROM recordings WHERE touched_at <= ? AND NOT EXISTS (
                       SELECT 1 FROM voices v WHERE v.library_id=recordings.library_id
                       AND v.recording_id=recordings.id
                   )""",
                (now - 7 * 86400,),
            )

        with self.connect() as db:
            paths = [row["path"] for row in db.execute("SELECT path FROM garbage")]
        removed = []
        for relative in paths:
            path = self.root / relative
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                pass
            except OSError:
                continue
            removed.append((relative,))
        if removed:
            with self.connect(write=True) as db:
                db.executemany("DELETE FROM garbage WHERE path = ?", removed)
