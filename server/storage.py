import json
import os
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

    def sweep(self, now=None):
        now = int(time.time()) if now is None else now
        with self.connect(write=True) as db:
            expired = db.execute(
                """SELECT a.library_id, a.photo_id, a.original
                   FROM assets a WHERE a.original_expires <= ?""",
                (now,),
            ).fetchall()
            for row in expired:
                error = json_text({
                    "code": "MISSING_ORIGINALS", "message": "云端原片已过期，请重新确认上传",
                    "retryable": True, "details": {"asset_ids": [row["photo_id"]]},
                })
                db.execute(
                    """UPDATE jobs SET status='failed',error=? WHERE library_id=? AND kind='journal'
                       AND status IN ('queued','transcribing','selecting','rendering')
                       AND ? IN (SELECT json_extract(value,'$.original') FROM json_each(payload,'$.assets'))""",
                    (error, row["library_id"], row["original"]),
                )
            db.executemany(
                "UPDATE assets SET original = NULL, original_expires = NULL WHERE library_id = ? AND photo_id = ?",
                ((row["library_id"], row["photo_id"]) for row in expired),
            )
            db.executemany(
                "UPDATE libraries SET revision = revision + 1 WHERE id = ?",
                ((key,) for key in {row["library_id"] for row in expired}),
            )
            self.garbage(db, (row["original"] for row in expired))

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
