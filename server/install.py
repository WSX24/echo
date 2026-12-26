"""Install P3 and the P4 package into the active virtual environment."""

import argparse
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
P4 = "51b5c62c82dc2e81f301c69b9727207b6e130dd6"
REPO = "https://github.com/WSX24/echo.git"


def pinned_media(directory):
    # Fetch only if a shallow checkout lacks the reviewed commit. Do not switch
    # branches, write into the source tree or depend on a moving feature ref.
    git = ["git", "-C", str(ROOT)]
    if subprocess.run([*git, "cat-file", "-e", P4], stderr=subprocess.DEVNULL, check=False).returncode:
        subprocess.run([*git, "fetch", "--no-tags", "--depth=1", "--no-write-fetch-head", REPO, P4], check=True)
    archive = directory / "media.zip"
    subprocess.run([*git, "archive", "--format=zip", "-o", archive, P4, "media"], check=True)
    with ZipFile(archive) as source:
        source.extractall(directory)
    # P4's project metadata lives inside the package. Build from its parent
    # so the installed module keeps the name 'media' and relative imports.
    metadata = (directory / "media/pyproject.toml").read_text(encoding="utf-8")
    (directory / "pyproject.toml").write_text(metadata + """
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools]
packages = ["media"]

[tool.setuptools.package-data]
media = ["*.json", "p3/*.json", "lab_ui/*"]
""", encoding="utf-8")
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true", help="Install HTTP test tools without ASR or CLIP dependencies")
    args = parser.parse_args()
    if sys.prefix == sys.base_prefix:
        parser.error("Run with the Python interpreter in a virtual environment")
    install = ["uv", "pip", "install", "--python", sys.executable, "-r", ROOT / "server/requirements.txt"]
    with TemporaryDirectory() as temporary:
        project = ROOT / "media/pyproject.toml"
        if project.is_file():
            print("Using media from this checkout", flush=True)
            install.extend(["-r", project])
            if not args.test:
                install.extend(["--extra", "asr", "--extra", "semantic"])
        else:
            print(f"Installing media from {P4}", flush=True)
            package = pinned_media(Path(temporary))
            install.append(str(package) if args.test else f"{package}[asr,semantic]")
        if args.test:
            install.append("httpx")
        subprocess.run(install, check=True)


if __name__ == "__main__":
    main()
