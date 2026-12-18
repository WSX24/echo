"""Loopback-only test bench for Echo P4. Run from repo root: python -m media.lab."""
from collections import OrderedDict
from threading import Lock
from .semantic import image_vectors
import hashlib
import json
import os
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import Library, analyze, generate_log, search, transcribe
from .core import score
from .photos import distance

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / ".cache"
os.environ.setdefault("MODELSCOPE_CACHE", str(CACHE / "modelscope"))
HOST = "127.0.0.1"
PORT = int(os.environ.get("ECHO_LAB_PORT", "8765"))
# Store embeddings only, never the uploaded files. Evict older entries.
_embeddings = OrderedDict()
_cache_lock = Lock()


def remember(key, file):
    with _cache_lock:
        if key in _embeddings:
            _embeddings.move_to_end(key)
            return
    try:
        vec = image_vectors({key: file}).get(key)
    except Exception as exc:
        print(f"Semantic model unavailable: {type(exc).__name__}", flush=True)
        return
    if vec is not None:
        with _cache_lock:
            _embeddings[key] = vec
            if len(_embeddings) > 512:
                _embeddings.popitem(last=False)


FILES = {"/": ("index.html", "text/html; charset=utf-8"),
         "/lab.js": ("lab.js", "text/javascript; charset=utf-8"),
         "/lab.css": ("lab.css", "text/css; charset=utf-8")}


def preview(data):
    lib = Library.model_validate(data)
    with _cache_lock:
        vectors = {a.id: _embeddings[a.fingerprint] for a in lib.assets
                   if a.fingerprint in _embeddings}
    trace = {}
    journal = generate_log(lib, vectors=vectors, diagnostics=trace)
    photos = {p.id: p for p in lib.assets}
    chosen = {e["voice_id"]: e["asset_ids"] for d in journal["days"] for e in d["entries"]}
    rows = []
    for voice in lib.voices:
        for key in voice.asset_ids:
            p = photos[key]
            similar = [i for i in voice.asset_ids if i != key and distance(photos[i], p) <= 5]
            rows.append(dict(voice=voice.id, photo=key, quality=p.quality, similar=similar,
                             initial_score=round(score(p, voice, []), 4),
                             **trace.get((voice.id, key), {}),
                             selected=key in chosen.get(voice.id, [])))
    return dict(journal=journal, diagnostics=rows)


class Handler(BaseHTTPRequestHandler):
    def send_data(self, data, mime="application/json; charset=utf-8", status=200):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def allowed(self):
        host = f"{HOST}:{self.server.server_port}"
        return self.headers.get("Host") == host and self.headers.get("Origin", "http://" + host) == "http://" + host

    def do_GET(self):
        if not self.allowed():
            return self.send_error(403)
        if self.path in FILES:
            name, mime = FILES[self.path]
            return self.send_data((ROOT / "lab_ui" / name).read_bytes(), mime)
        if self.path == "/demo.wav" and (CACHE / "demo.wav").exists():
            return self.send_data((CACHE / "demo.wav").read_bytes(), "audio/wav")
        self.send_error(404)

    def do_POST(self):
        if not self.allowed() or self.headers.get("X-Echo-Lab") != "1":
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 50 * 1024**2:
                return self.send_data({"error": "文件为空或超过 50 MiB"}, status=413)
            body = self.rfile.read(size)
            if self.path in ("/photo", "/audio"):
                with tempfile.TemporaryDirectory(dir=CACHE) as folder:
                    file = Path(folder) / ("clip.wav" if self.path == "/audio" else "photo.jpg")
                    file.write_bytes(body)
                    if self.path == "/photo":
                        result = analyze(file)
                        # Temporary upload paths change. Use stable content IDs in this UI only.
                        result["fingerprint"] = hashlib.sha256(body).hexdigest()
                        if result["quality"]:
                            remember(result["fingerprint"], file)
                    else:
                        result = transcribe(file)
            elif self.path == "/generate":
                result = preview(json.loads(body))
            elif self.path == "/search":
                data = json.loads(body)
                result = search(data["libraries"], data["query"])
            else:
                return self.send_error(404)
        except Exception as exc:
            reason = str(exc) if str(exc) in ("没有可用的配图", "至少留一句声音") else {
                "/photo": "图片无法解析，请使用 JPG 或 PNG。",
                "/audio": "转写失败，请检查模型缓存、音频和终端日志。"
            }.get(self.path, "数据格式异常，请检查时间与照片绑定。")
            self.log_error("%s: %s", self.path, type(exc).__name__)
            return self.send_data({"error": reason}, status=422)
        self.send_data(result)


if __name__ == "__main__":
    CACHE.mkdir(exist_ok=True)
    with ThreadingHTTPServer((HOST, PORT), Handler) as server:
        print(f"Echo P4  http://{HOST}:{PORT}/   Ctrl+C to stop", flush=True)
        server.serve_forever()
