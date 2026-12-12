"""Atomic writes and content checks shared by the three stages."""

import hashlib
import json
import tempfile
from pathlib import Path


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def save(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf8") as file:
        json.dump(obj, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
    Path(file.name).replace(path)


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def inside(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"Unsafe path: {relative}")
    return path


def identity(record):
    return f"{record['archive']}/{record['offset']:x}/{record['subsong']}"


def capture(file, records, base):
    """Store each shared speech bank once, including all its subsongs."""
    saved = {}
    folder = base / "banks"
    folder.mkdir(parents=True, exist_ok=True)
    with file.open("rb") as src:
        for record in records:
            offset = record["offset"]
            if offset not in saved:
                src.seek(offset)
                remaining = record["size"]
                digest = hashlib.sha256()
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
                    while remaining:
                        chunk = src.read(min(remaining, 1 << 20))
                        if not chunk:
                            raise ValueError(f"Truncated {file} at {offset}")
                        digest.update(chunk)
                        tmp.write(chunk)
                        remaining -= len(chunk)
                saved[offset] = digest.hexdigest()
                Path(tmp.name).replace(folder / (saved[offset] + ".awc"))
            record["sha256"] = saved[offset]
