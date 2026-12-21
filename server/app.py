import hmac
import json
import logging
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from starlette.datastructures import Headers, UploadFile
from starlette.exceptions import HTTPException
from starlette.formparsers import MultiPartException

from .catalog import Catalog, begin_generation, get_library, job_result, media_pipeline
from .ingest import (
    FILE_LIMITS,
    MAX_BODY,
    MAX_META,
    check_chunk,
    check_photo,
    stage,
    temporary_path,
)
from .protocol import (
    ApiError,
    GenerateBody,
    LibraryBody,
    ShareBody,
    Upload,
    digest,
    idempotency_key,
    invalid,
    not_found,
    unsupported,
)
from .render import render_journal
from .storage import Settings, Storage, identifier, json_text
from .uploads import Uploads
from .worker import Worker

log = logging.getLogger("echo.api")
BODY_TOO_LARGE = "Echo upload exceeded maximum body size"
SHARE_HEADERS = {
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; font-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    ),
}


class RequestLimits:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return
        is_upload = scope["path"].endswith("/uploads")
        limit = MAX_BODY if is_upload else MAX_META
        declared = Headers(scope=scope).get("content-length")
        if declared is not None and (len(declared) > 12 or not declared.isdecimal() or int(declared) > limit):
            await error_response(ApiError(413, "FILE_TOO_LARGE", "请求超过大小限制"))(scope, receive, send)
            return
        received = 0

        async def bounded_receive():
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                # Body parsing can wrap a receive error in HTTPException(400).
                scope.setdefault("state", {})["body_limit_exceeded"] = True
                if is_upload:
                    raise MultiPartException(BODY_TOO_LARGE)
                raise ApiError(413, "FILE_TOO_LARGE", "请求超过大小限制")
            return message

        await self.app(scope, bounded_receive, send)


def error_response(error, request_id=None):
    headers = {"X-Request-ID": request_id or identifier(), "Cache-Control": "no-store"}
    if error.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if error.status == 503:
        headers["Retry-After"] = "2"
    return JSONResponse({"error": error.payload()}, status_code=error.status, headers=headers)


def validation_error(exc):
    first = exc.errors()[0]
    location = [str(value) for value in first.get("loc", ()) if value not in {"body", "query", "path"}]
    return invalid("请求字段格式不正确", ".".join(location))


def create_app(
    settings=None, *, pipeline=media_pipeline, renderer=render_journal, background=True,
):
    settings = settings or Settings.from_env()
    storage = Storage(settings.root)
    catalog = Catalog(settings, storage, pipeline)
    uploads = Uploads(storage)
    worker = Worker(storage, settings, pipeline, renderer)

    @asynccontextmanager
    async def lifespan(_app):
        if not background:
            yield
            return
        with storage.exclusive_worker():
            pipeline()
            worker.start()
            try:
                yield
            finally:
                await run_in_threadpool(worker.close)

    app = FastAPI(title="回声 Echo · Beta API", version="0.1", lifespan=lifespan)
    app.state.worker = worker
    app.state.storage = storage
    router = APIRouter(prefix="/api/v1")
    bearer = HTTPBearer(auto_error=False)

    # Run the limiter inside the response middleware, so the multipart parser sees
    # MultiPartException directly and can close its temporary files.
    app.add_middleware(RequestLimits)

    @app.middleware("http")
    async def response_headers(request, call_next):
        request_id = request.state.request_id = identifier()
        try:
            response = await call_next(request)
        except Exception:
            log.exception("Unhandled error request_id=%s", request_id)
            response = error_response(ApiError(500, "INTERNAL_ERROR", "服务处理失败", True), request_id)
        response.headers.setdefault("X-Request-ID", request_id)
        if request.url.path.startswith(("/api/", "/share/")):
            response.headers.setdefault("Cache-Control", "no-store")
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.exception_handler(ApiError)
    async def handle_api(request, exc):
        return error_response(exc, request.state.request_id)

    @app.exception_handler(sqlite3.OperationalError)
    async def handle_database(request, exc):
        # Python 3.10 does not expose the SQLite result code on the exception.
        code = getattr(exc, "sqlite_errorcode", 0)
        sqlite_busy_or_locked = (code & 0xff) in {5, 6}
        busy = sqlite_busy_or_locked or str(exc).startswith(
            ("database is locked", "database table is locked", "database schema is locked")
        )
        if busy:
            return error_response(ApiError(503, "SERVICE_BUSY", "存储繁忙，请稍后重试", True), request.state.request_id)
        raise exc

    @app.exception_handler(RequestValidationError)
    async def handle_validation(request, exc):
        if any(error["type"] == "json_invalid" for error in exc.errors()):
            return error_response(ApiError(400, "BAD_REQUEST", "JSON 格式不正确"), request.state.request_id)
        return error_response(validation_error(exc), request.state.request_id)

    @app.exception_handler(HTTPException)
    async def handle_http(request, exc):
        oversized_form_field = (
            exc.status_code == 400 and request.url.path.endswith("/uploads")
            and exc.detail == f"Part exceeded maximum size of {MAX_META // 1024}KB."
        )
        if getattr(request.state, "body_limit_exceeded", False) or oversized_form_field:
            error = ApiError(413, "FILE_TOO_LARGE", "请求超过大小限制")
        elif exc.status_code == 404:
            error = not_found()
        elif exc.status_code == 405:
            error = ApiError(405, "BAD_REQUEST", "请求方法不受支持")
        else:
            error = ApiError(exc.status_code, "BAD_REQUEST", "请求格式不正确")
        response = error_response(error, request.state.request_id)
        for key, value in (exc.headers or {}).items():
            response.headers[key] = value
        return response

    def authenticate(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]):
        if credentials and credentials.credentials.isascii():
            token = credentials.credentials
            for owner, expected in settings.tokens.items():
                if hmac.compare_digest(token, expected):
                    return owner, token
        raise ApiError(401, "UNAUTHENTICATED", "请提供有效凭证")

    def write_scope(owner, request, key):
        return owner, request.method, request.url.path, idempotency_key(key)

    def previous_write(db, scope):
        return db.execute(
            "SELECT * FROM idempotency WHERE owner=? AND method=? AND path=? AND key=?", scope
        ).fetchone()

    def write(owner, request, raw_key, body, operation, *, replay=None):
        payload = digest(body)
        scope = write_scope(owner, request, raw_key)
        created = []
        try:
            with storage.connect(write=True) as db:
                previous = previous_write(db, scope)
                if previous:
                    if previous["payload"] != payload:
                        raise ApiError(409, "IDEMPOTENCY_CONFLICT", "该幂等键已用于不同内容")
                    status, response = previous["status"], json.loads(previous["response"])
                    if replay is not None:
                        replay(db, created, response)
                else:
                    status, response = operation(db, created)
                    db.execute(
                        "INSERT INTO idempotency VALUES (?,?,?,?,?,?,?)",
                        (*scope, payload, status, json_text(response)),
                    )
        except BaseException:
            for relative in created:
                (storage.root / relative).unlink(missing_ok=True)
            raise
        worker.notify(cleanup=request.method == "DELETE")
        return Response(status_code=204) if status == 204 else JSONResponse(response, status_code=status)

    Auth = Annotated[tuple[str, str], Depends(authenticate)]
    Key = Annotated[str | None, Header(alias="Idempotency-Key")]
    Limit = Annotated[int, Query(ge=1, le=100)]
    Cursor = Annotated[str | None, Query(max_length=512)]

    @router.post("/libraries", status_code=201)
    def create_library(request: Request, body: LibraryBody, user: Auth, key: Key = None):
        return write(
            user[0], request, key, body.model_dump(),
            lambda db, _: catalog.create(db, user[0], body.name),
            replay=lambda db, _, previous: get_library(db, user[0], previous["id"]),
        )

    @router.get("/libraries")
    def list_libraries(user: Auth, limit: Limit = 20, cursor: Cursor = None):
        return catalog.libraries(*user, limit, cursor)

    @router.get("/libraries/{library_id}")
    def library_detail(library_id: str, user: Auth, limit: Limit = 20, cursor: Cursor = None, focus: str | None = None):
        return catalog.detail(*user, library_id, limit, cursor, focus)

    def upload_file(request, owner, key, library_id, meta, source):
        body = meta.model_dump(mode="json")

        def submit(payload, prepared):
            return write(
                owner, request, key, payload,
                lambda db, created: uploads.apply(db, owner, library_id, meta, prepared, created),
                replay=lambda db, created, _: uploads.replay(db, owner, library_id, meta, prepared, created),
            )

        if source is None:
            if meta.kind == "audio_finish":
                with storage.connect() as db:
                    previous = previous_write(db, write_scope(owner, request, key))
                if previous is None:
                    with temporary_path(storage.root / "staging") as temporary:
                        prepared = uploads.prepare_finish(owner, library_id, meta, temporary)
                        return submit(body, prepared)
            return submit(body, None)
        with temporary_path(storage.root / "staging") as temporary:
            file_digest = stage(source, temporary, FILE_LIMITS[meta.kind])
            prepared = {"path": temporary, "digest": file_digest}
            if meta.kind == "audio_chunk":
                prepared["frames"] = check_chunk(temporary, meta.duration_ms)
            else:
                prepared["suffix"] = check_photo(temporary, thumbnail=meta.kind == "photo")
            return submit({"meta": body, "file_digest": file_digest}, prepared)

    @router.post(
        "/libraries/{library_id}/uploads", status_code=200,
        responses={201: {"description": "照片已登记"}, 202: {"description": "已接收，后台处理"}},
        openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {
            "schema": {
                "type": "object", "required": ["meta"],
                "properties": {
                    "meta": {"type": "string", "description": "上传元数据 JSON"},
                    "file": {"type": "string", "format": "binary"},
                },
            },
            "encoding": {"meta": {"contentType": "application/json"}},
        }}}},
    )
    async def upload(request: Request, library_id: str, user: Auth, key: Key = None):
        idempotency_key(key)
        if request.headers.get("content-type", "").split(";", 1)[0].lower().strip() != "multipart/form-data":
            raise unsupported("上传须使用 multipart/form-data")
        async with request.form(max_files=2, max_fields=2, max_part_size=MAX_META) as form:
            if (set(form) - {"meta", "file"} or len(form.getlist("meta")) != 1
                    or len(form.getlist("file")) > 1):
                raise invalid("上传只接受一个 meta 和至多一个 file", "meta")
            meta = form["meta"]
            if isinstance(meta, UploadFile):
                meta = await meta.read(MAX_META + 1)
                if len(meta) > MAX_META:
                    raise ApiError(413, "FILE_TOO_LARGE", "上传元数据超过大小限制")
            try:
                parsed = Upload.validate_json(meta)
            except ValidationError as exc:
                raise validation_error(exc) from None
            source = form.get("file")
            if source is not None and (not isinstance(source, UploadFile) or parsed.kind not in FILE_LIMITS):
                raise invalid("该操作的 file 字段无效", "file")
            if source is None and parsed.kind in {"audio_chunk", "original"}:
                raise invalid("该操作必须上传文件", "file")
            return await run_in_threadpool(
                upload_file, request, user[0], key, library_id, parsed, source.file if source else None,
            )

    @router.post("/libraries/{library_id}/generations", status_code=202)
    def generate(request: Request, library_id: str, body: GenerateBody, user: Auth, key: Key = None):
        return write(
            user[0], request, key, body.model_dump(),
            lambda db, _: begin_generation(db, storage, user[0], library_id, body.revision),
            replay=lambda db, *_: get_library(db, user[0], library_id),
        )

    @router.get("/generations/{job_id}")
    def generation(job_id: str, user: Auth):
        with storage.connect() as db:
            return job_result(db, user[0], job_id, catalog.base)

    @router.get("/search")
    def search(user: Auth, q: Annotated[str, Query(max_length=200)], limit: Limit = 20, cursor: Cursor = None):
        return catalog.search(*user, q, limit, cursor)

    @router.delete("/libraries/{library_id}/originals", status_code=204)
    def clear_originals(request: Request, library_id: str, user: Auth, key: Key = None):
        return write(user[0], request, key, {}, lambda db, _: catalog.clear(db, user[0], library_id))

    @router.delete("/libraries/{library_id}", status_code=204)
    def delete_library(request: Request, library_id: str, user: Auth, key: Key = None):
        return write(user[0], request, key, {}, lambda db, _: catalog.delete(db, user[0], library_id))

    def private_file(sql, values, media_type, artifact=False):
        with storage.connect() as db:
            record = db.execute(sql, values).fetchone()
        if not record or not record[0]:
            raise not_found()
        relative = f"artifacts/{record[0]}/journal.png" if artifact else record[0]
        path = settings.root / relative
        if not path.is_file():
            raise not_found()
        return FileResponse(path, media_type=media_type)

    artifact_owner = """SELECT a.id FROM artifacts a JOIN jobs j ON j.id=a.id
                        JOIN libraries l ON l.id=j.library_id WHERE a.id=? AND l.owner=?"""

    @router.get("/thumb/{asset_id}")
    def thumbnail(asset_id: str, user: Auth):
        return private_file(
            """SELECT thumbnail FROM photos WHERE id=? AND owner=?
               AND EXISTS (SELECT 1 FROM assets WHERE photo_id=photos.id)""", (asset_id, user[0]), "image/jpeg",
        )

    @router.get("/audio/{voice_id}")
    def audio(voice_id: str, user: Auth):
        return private_file(
            "SELECT v.audio FROM voices v JOIN libraries l ON l.id=v.library_id WHERE v.id=? AND l.owner=?",
            (voice_id, user[0]), "audio/wav",
        )

    @router.get("/artifacts/{artifact_id}/image")
    def artifact_image(artifact_id: str, user: Auth):
        return private_file(artifact_owner, (artifact_id, user[0]), "image/png", artifact=True)

    @router.post("/artifacts/{artifact_id}/shares", status_code=201)
    def create_share(request: Request, artifact_id: str, body: ShareBody, user: Auth, key: Key = None):
        def require_artifact(db):
            if not db.execute(artifact_owner, (artifact_id, user[0])).fetchone():
                raise not_found()

        def insert(db, _):
            require_artifact(db)
            token = secrets.token_urlsafe(32)
            expiry = int(time.time()) + 30 * 86400
            db.execute("INSERT INTO shares VALUES (?,?,?)", (token, artifact_id, expiry))
            return 201, {
                "share_url": f"{settings.public_url}/share/{token}/",
                "expires_at": datetime.fromtimestamp(expiry, timezone.utc).isoformat(),
            }

        return write(
            user[0], request, key, body.model_dump(), insert,
            replay=lambda db, *_: require_artifact(db),
        )

    def share_artifact(token):
        with storage.connect() as db:
            share = db.execute("SELECT * FROM shares WHERE token=?", (token,)).fetchone()
        if not share:
            raise not_found()
        if share["expires_at"] <= int(time.time()):
            raise ApiError(410, "LINK_EXPIRED", "分享链接已过期")
        return settings.root / "artifacts" / share["artifact_id"]

    def shared_file(path, media_type=None):
        if not path or not path.is_file():
            raise not_found()
        return FileResponse(path, media_type=media_type, headers=SHARE_HEADERS)

    @app.get("/share/{token}/", include_in_schema=False)
    def share_page(token: str):
        return shared_file(share_artifact(token) / "index.html", "text/html")

    @app.get("/share/{token}/photos/{photo_index}.jpg", include_in_schema=False)
    def share_photo(token: str, photo_index: int):
        if photo_index < 0:
            raise not_found()
        return shared_file(share_artifact(token) / "photos" / f"{photo_index}.jpg", "image/jpeg")

    @app.get("/share/{token}/font", include_in_schema=False)
    def share_font(token: str):
        share_artifact(token)
        return shared_file(settings.font)

    @app.get("/health", include_in_schema=False)
    def health():
        return {"status": "ok"}

    app.include_router(router)
    return app
