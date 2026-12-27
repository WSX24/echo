"""Photo import and visual similarity. No persistent file access after analysis."""
import hashlib
import os
from pathlib import Path

import cv2
import numpy as np

from .models import Photo


def fingerprint(path):
    path = Path(path).resolve()
    stat = path.stat()
    key = f"{stat.st_size}:{stat.st_mtime_ns}:{os.path.normcase(str(path))}"
    return hashlib.sha256(key.encode()).hexdigest()


def quality_score(focus, exposure, brightness, contrast):
    """Smooth saturation avoids tying all textured photos above a hard cutoff."""
    if focus < 12 or exposure < .12:
        return 0.
    sharpness = focus / (focus + 180.)
    # A broad neutral range leaves intentionally light/dark scenes usable.
    balance = max(0., 1 - (abs(brightness - 127.5) / 127.5) ** 2)
    tonal_range = contrast / (contrast + 20.)
    return .55 * sharpness + .25 * exposure * balance + .20 * tonal_range


def analyze(path):
    data = np.fromfile(path, dtype=np.uint8)
    gray = cv2.imdecode(data, cv2.IMREAD_GRAYSCALE) if data.size else None
    if gray is None or min(gray.shape) < 3:
        raise ValueError("invalid photo")
    if max(gray.shape) > 1024:
        scale = 1024 / max(gray.shape)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    focus = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    exposure = float(np.mean((gray > 12) & (gray < 244)))
    quality = quality_score(focus, exposure, float(gray.mean()), float(gray.std()))
    low = cv2.dct(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA)
                  .astype(np.float32))[:8, :8].ravel()
    bits = np.packbits(low > np.median(low[1:]))
    return dict(quality=round(quality, 5), phash=bits.tobytes().hex(),
                fingerprint=fingerprint(path))


def distance(a: Photo, b: Photo):
    if a.id == b.id or a.fingerprint == b.fingerprint:
        return 0
    return (int(a.phash, 16) ^ int(b.phash, 16)).bit_count()


def register(index: dict[str, Photo], photo: Photo):
    """Return existing asset on reimport. Persist with UNIQUE in P3."""
    return index.setdefault(photo.fingerprint, photo)
