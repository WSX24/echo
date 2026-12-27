"""Run the isolated Android original-photo test against the local P3 API via adb."""

import argparse
import base64
import io
import os
import ssl
import uuid
import wave
import datetime as dt
import ipaddress
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from server.app import create_app
from server.storage import Settings


def certificate(root):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    host = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(host).issuer_name(host)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address("127.0.0.1"))
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    (root / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root / "key.pem").write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode("ascii")


def verify_journal(root, settings, query, output):
    import httpx
    from PIL import Image

    def key():
        return {"Idempotency-Key": str(uuid.uuid4())}

    tls = ssl.create_default_context(cafile=str(root / "cert.pem"))
    auth = {"Authorization": f"Bearer {settings.tokens['owner']}"}
    with httpx.Client(base_url=settings.public_url, headers=auth, verify=tls, trust_env=False,
                      timeout=20) as client:
        libs = client.get("/api/v1/libraries").raise_for_status().json()["items"]
        assert len(libs) == 1
        path = f"/api/v1/libraries/{libs[0]['id']}"
        deadline = time.monotonic() + 240
        while True:
            detail = client.get(path).raise_for_status().json()
            voice, = detail["voices"]
            if voice["status"] == "ready":
                break
            if voice["status"] == "failed" or time.monotonic() > deadline:
                raise RuntimeError(f"ASR did not finish: {voice['status']}")
            time.sleep(1)
        assert detail["assets"][0]["original_ready"]
        print("ASR:", voice["clean_text"])
        assert query in voice["clean_text"]
        matches = client.get("/api/v1/search", params={"q": query}).raise_for_status().json()
        assert matches["items"][0]["asset_id"] == detail["assets"][0]["id"]
        job = client.post(path + "/generations", headers=key(),
                          json={"revision": detail["revision"]}).raise_for_status().json()
        job_id = job["job_id"]
        deadline = time.monotonic() + 180
        while job["status"] != "completed":
            if job["status"] == "failed" or time.monotonic() > deadline:
                raise RuntimeError(f"Generation did not finish: {job}")
            time.sleep(1)
            job = client.get("/api/v1/generations/" + job_id).raise_for_status().json()
        result = job["result"]
        data = client.get(result["image_url"]).raise_for_status().content
        with Image.open(io.BytesIO(data)) as image:
            assert image.size == (2160, result["height_px"])
            image.verify()
        shared = client.post(f"/api/v1/artifacts/{job_id}/shares", json={},
                             headers=key()).raise_for_status().json()
        with httpx.Client(verify=tls, trust_env=False) as guest:
            page = guest.get(shared["share_url"]).raise_for_status()
            assert query in page.text
            guest.get(shared["share_url"].rstrip("/") + "/photos/0.jpg").raise_for_status()
        if output:
            output.write_bytes(data)
        print(f"Search, generation, PNG 2160x{result['height_px']} and share verified")


def run(root, speech=None, query=None, output=None):
    leaf = certificate(root)
    # These synthetic fixture accounts exist only in a temporary, loopback-only database.
    settings = Settings(root / "db", "https://127.0.0.1:18787",
                        {"owner": "local-owner-" * 4, "other": "local-other-" * 4})
    if speech:
        settings.font = Path(os.environ["ECHO_FONT"]).resolve(strict=True)
        with wave.open(str(speech), "rb") as wav:
            assert wav.getparams()[:3] == (1, 2, 16000) and wav.getnframes() > 28800
    app = create_app(settings, background=bool(speech))
    if speech:
        from fastapi.responses import FileResponse

        @app.get("/fixture.wav")
        def fixture():
            return FileResponse(speech, media_type="audio/wav")

    server = uvicorn.Server(uvicorn.Config(
        app, access_log=False, host="127.0.0.1", port=18787,
        ssl_certfile=str(root / "cert.pem"), ssl_keyfile=str(root / "key.pem"),
    ))
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            if not worker.is_alive() or time.monotonic() >= deadline:
                raise RuntimeError("Cannot start local P3 on port 18787")
            time.sleep(0.1)
        port = "tcp:18787"
        subprocess.run(["adb", "reverse", "--no-rebind", port, port], check=True)
        try:
            result = subprocess.run([
                "adb", "shell", "am", "instrument", "-w", "-e", "localCert", leaf,
                "-e", "worker", "yes" if speech else "no", "-e", "class", "echo.P3OriginalTest",
                "com.wsx24.echo.qa.test/androidx.test.runner.AndroidJUnitRunner",
            ], check=True, stdout=subprocess.PIPE, timeout=120)
            print(result.stdout.decode("utf-8", errors="replace"))
            if b"OK (1 test)" not in result.stdout:
                raise RuntimeError("Android integration test did not pass")
        finally:
            subprocess.run(["adb", "reverse", "--remove", port], check=True)
        if speech:
            verify_journal(root, settings, query, output)
    finally:
        server.should_exit = True
        worker.join(10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--speech", type=Path, help="Local synthetic PCM16 mono 16k WAV for Worker test")
    parser.add_argument("--query", help="Expected spoken search keyword")
    parser.add_argument("--output", type=Path, help="Optional path for the generated PNG")
    args = parser.parse_args()
    if args.speech and not args.query:
        parser.error("--query is required with --speech")
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory), args.speech, args.query, args.output)
