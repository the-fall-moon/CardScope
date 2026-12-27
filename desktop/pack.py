"""Prepare a self-contained, allowlisted CPython payload for the WPF executable."""
import hashlib
import json
import shutil
import urllib.request
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / ".build"
CACHE = BUILD / "downloads"
PYTHON = "3.14.11"
EMBED = f"python-{PYTHON}-embed-amd64.zip"
PY_SHA256 = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"


def fetch(path, sha256, url=None):
    if not path.exists():
        if url is None:
            name, version = path.name.split("-")[:2]
            with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=45) as r:
                wheels = json.load(r)["urls"]
            url = next(item["url"] for item in wheels if item["filename"] == path.name
                       and not item["yanked"] and item["digests"]["sha256"] == sha256)
        print("Downloading", path.name, flush=True)
        partial = path.with_suffix(".part")
        with urllib.request.urlopen(url, timeout=120) as r, partial.open("wb") as f:
            shutil.copyfileobj(r, f)
        if hashlib.sha256(partial.read_bytes()).hexdigest() != sha256:
            raise ValueError(f"Download checksum mismatch: {path.name}")
        partial.replace(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != sha256:
        raise ValueError(f"Cached file checksum mismatch: {path.name}")
    return path


def add(out, name, data):
    relative = PurePosixPath(name)
    if (relative.is_absolute() or ".." in relative.parts or ":" in name
            or "\\" in name or name in out.namelist()):
        raise ValueError(f"Unsafe or duplicate name: {name}")
    out.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)


def prepare():
    (CACHE / "wheels").mkdir(parents=True, exist_ok=True)
    python = fetch(CACHE / EMBED, PY_SHA256, f"https://www.python.org/ftp/python/{PYTHON}/{EMBED}")
    pins = json.loads((ROOT / "desktop/wheels.json").read_text(encoding="utf-8"))
    for dep in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if dep and not any(w.startswith(dep.replace("==", "-") + "-") for w in pins):
            raise ValueError(f"Unmatched requirement: {dep}")
    wheels = [fetch(CACHE / "wheels" / w, digest) for w, digest in pins.items()]
    with ZipFile(BUILD / "runtime.zip", "w") as out:
        for source in [python, *wheels]:
            with ZipFile(source) as archive:
                for name in archive.namelist():
                    if name.endswith("/"):
                        continue
                    if source.suffix == ".whl" and (name.endswith((".pth", ".pyc")) or ".data/" in name):
                        raise ValueError(f"Wheel needs an installation step: {name}")
                    add(out, "python/" + name, archive.read(name))
        for name in ("app.py", "probe.py", "dcmi_probe.py"):
            add(out, name, (ROOT / name).read_bytes())
        print(f"Embedded CPython {PYTHON} and {len(wheels)} wheels, {len(out.namelist())} files.")


if __name__ == "__main__":
    prepare()
