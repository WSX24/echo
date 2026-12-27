import base64
import binascii
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    field_validator,
)

from .storage import json_text


@dataclass
class ApiError(Exception):
    status: int
    code: str
    message: str
    retryable: bool = False
    details: dict | None = None

    def payload(self):
        return {
            "code": self.code, "message": self.message,
            "retryable": self.retryable, "details": self.details or {},
        }


def invalid(message, field=None):
    return ApiError(422, "INVALID_INPUT", message, details={"field": field} if field else None)


def not_found():
    return ApiError(404, "NOT_FOUND", "找不到该资源")


def unsupported(message):
    return ApiError(415, "UNSUPPORTED_MEDIA", message)


def idempotency_key(raw):
    try:
        if raw is None or len(raw) != 36:
            raise ValueError
        return str(UUID(raw))
    except ValueError:
        raise invalid("请提供有效的 Idempotency-Key", "Idempotency-Key") from None


def digest(value):
    return hashlib.sha256(json_text(value).encode()).hexdigest()


def page(items, *, limit, cursor, scope, token, focus=None):
    stamp = digest([scope, limit, items])
    offset = 0
    if cursor is not None:
        try:
            raw = base64.urlsafe_b64decode(cursor.encode("ascii") + b"=" * (-len(cursor) % 4))
            encoded, signature = raw[:-32], raw[-32:]
            expected = hmac.digest(token.encode("ascii"), b"echo-cursor:" + encoded, "sha256")
            if not hmac.compare_digest(signature, expected):
                raise ValueError
            version, offset = json.loads(encoded)
            if version != stamp or not isinstance(offset, int) or not 0 < offset < len(items):
                raise ValueError
        except (ValueError, TypeError, binascii.Error):
            raise invalid("分页已失效，请从首屏重取", "cursor") from None
    elif focus is not None:
        index = next((i for i, item in enumerate(items) if item["id"] == focus), None)
        if index is None:
            raise not_found()
        offset = index // limit * limit

    end = offset + limit
    next_cursor = None
    if end < len(items):
        encoded = json_text([stamp, end]).encode()
        signature = hmac.digest(token.encode("ascii"), b"echo-cursor:" + encoded, "sha256")
        next_cursor = base64.urlsafe_b64encode(encoded + signature).rstrip(b"=").decode("ascii")
    return items[offset:end], next_cursor


Identifier = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Size = Annotated[int, Field(strict=True, ge=0, le=2**63 - 1)]


def check_time(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T.+(?:Z|[+-]\d\d:\d\d)", value):
        raise ValueError("expected ISO 8601 timestamp with offset")
    return value


Timestamp = Annotated[AwareDatetime, BeforeValidator(check_time)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibraryBody(Body):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20)]


class GenerateBody(Body):
    revision: Identifier


class ShareBody(Body):
    pass


class PhotoUpload(Body):
    kind: Literal["photo"]
    client_asset_id: Identifier
    captured_at: Timestamp
    source_fingerprint: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    size_bytes: Size
    burst_id: Identifier | None = None


class ChunkUpload(Body):
    kind: Literal["audio_chunk"]
    recording_id: Identifier
    index: Annotated[int, Field(strict=True, ge=0, lt=100_000)]
    duration_ms: Annotated[int, Field(strict=True, ge=1, le=30_000)]


class FinishUpload(Body):
    kind: Literal["audio_finish"]
    recording_id: Identifier
    chunk_count: Annotated[int, Field(strict=True, ge=1, le=100_000)]
    recorded_at: Timestamp
    binding_source: Literal["auto", "manual"]
    asset_ids: Annotated[list[Identifier], Field(min_length=1)]

    @field_validator("asset_ids")
    @classmethod
    def check_unique(cls, ids):
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate asset IDs")
        return ids


class OriginalUpload(Body):
    kind: Literal["original"]
    asset_id: Identifier
    confirmed_at: Timestamp


class RetryUpload(Body):
    kind: Literal["retry_asr"]
    voice_id: Identifier


Upload = TypeAdapter(
    Annotated[PhotoUpload | ChunkUpload | FinishUpload | OriginalUpload | RetryUpload, Field(discriminator="kind")]
)
