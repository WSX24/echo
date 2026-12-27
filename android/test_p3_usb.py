"""Run the isolated Android original-photo test against the local P3 API via adb."""

import base64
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


def run(root):
    leaf = certificate(root)
    # These synthetic fixture accounts exist only in a temporary, loopback-only database.
    settings = Settings(root / "db", "https://127.0.0.1:18787",
                        {"owner": "local-owner-" * 4, "other": "local-other-" * 4})
    server = uvicorn.Server(uvicorn.Config(
        create_app(settings, background=False), host="127.0.0.1", port=18787,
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
                "-e", "class", "echo.P3OriginalTest",
                "com.wsx24.echo.qa.test/androidx.test.runner.AndroidJUnitRunner",
            ], check=True, stdout=subprocess.PIPE, timeout=120)
            print(result.stdout.decode("utf-8", errors="replace"))
            if b"OK (1 test)" not in result.stdout:
                raise RuntimeError("Android integration test did not pass")
        finally:
            subprocess.run(["adb", "reverse", "--remove", port], check=True)
    finally:
        server.should_exit = True
        worker.join(10)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
