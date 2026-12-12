"""Stage two. Decode the extracted AWC snapshot and publish a verified manifest."""

import platform
import shutil
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Lock

from storage import identity, inside, load, progress, save, sha


CHECKPOINT_EVERY = 25


def decoder():
    installed = shutil.which("vgmstream-cli")
    if installed:
        return installed
    local = Path(__file__).parent / "bin" / "vgmstream-cli-macos-arm64"
    if platform.system() == "Darwin" and platform.machine() == "arm64" and local.is_file():
        return str(local)
    raise ValueError("Install vgmstream-cli and add it to PATH")


def destination(record):
    names = record["candidates"]
    stem = names[0].rsplit("/", 1)[-1] if len(names) == 1 else record.get("recovered_name")
    if not stem:
        stem = f"{record['channels'][0][0]:08x}"
    folder = Path(record["archive"]).with_suffix("")
    return (folder / f"{stem}.m4a").as_posix()


def plan_paths(records):
    paths = {identity(record): destination(record) for record in records}
    counts = Counter(path.casefold() for path in paths.values())
    for record in records:
        clip_id = identity(record)
        relative = paths[clip_id]
        if counts[relative.casefold()] > 1:
            path = Path(relative)
            suffix = f"__{record['offset']:x}_{record['subsong']}"
            paths[clip_id] = path.with_name(path.stem + suffix + path.suffix).as_posix()
    if len({path.casefold() for path in paths.values()}) != len(records):
        raise ValueError("Two recordings would share an output path")
    return paths


def encode(record, bank, target, key, executable):
    channels = record["channels"]
    bitrate = min(96000, 4 * channels[0][2]) if len(channels) == 1 else 192000
    duration = max(samples / rate for _, samples, rate, _ in channels)
    timeout = max(120, duration)
    tmp = target.parent
    local = tmp / "bank.awc"
    try:
        local.hardlink_to(bank)
    except (AttributeError, OSError):
        shutil.copyfile(bank, local)
    if record["encrypted"]:
        shutil.copyfile(key, tmp / ".awckey")
    wav = tmp / "decoded.wav"
    subprocess.run(
        [executable, "-i", "-s", str(record["subsong"]), "-o", wav, local],
        check=True,
        stdout=subprocess.DEVNULL,
        timeout=timeout,
    )
    subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", wav,
         "-c:a", "aac", "-b:a", str(bitrate), target],
        check=True,
        timeout=timeout,
    )
    return {"encoder": "ffmpeg-aac", "bitrate": bitrate}


def matches_file(item, file):
    digest = item.get("sha256")
    return bool(digest and file.is_file() and sha(file) == digest)


def build(args):
    base, out = args.base.resolve(), args.output.resolve()
    index = load(base / "index.json")
    records = index["records"]
    if not records:
        raise ValueError("Empty extraction")
    paths = plan_paths(records)
    key = base / ".awckey"
    if any(r["encrypted"] for r in records) and (not key.is_file() or key.stat().st_size != 16):
        raise ValueError(f"Missing PC audio key: {key}")
    executable = decoder()
    if not shutil.which("ffmpeg"):
        raise ValueError("Install FFmpeg")
    banks = {}
    digests = sorted({r["sha256"] for r in records})
    with progress("Checking AWC", len(digests)) as show:
        for count, digest in enumerate(digests, 1):
            bank = inside(base, "banks/" + digest + ".awc")
            if sha(bank) != digest:
                raise ValueError(f"Damaged extracted bank: {bank}")
            banks[digest] = bank
            show(count)

    manifest_path = out / "export_manifest.json"
    pending_path = out / ".export-pending.json"
    previous_items = load(manifest_path)["items"] if manifest_path.is_file() else {}
    if pending_path.is_file():
        for clip_id, item in load(pending_path)["items"].items():
            if matches_file(item, inside(out, item["relative_file"])):
                previous_items[clip_id] = item
        save(manifest_path, {"items": previous_items})
        pending_path.unlink()
    items = previous_items.copy()
    pending_items = {}
    publish_lock = Lock()

    def update_pending():
        if pending_items:
            save(pending_path, {"items": pending_items})
        else:
            pending_path.unlink(missing_ok=True)

    def checkpoint():
        save(manifest_path, {"items": items})
        with publish_lock:
            for clip_id in list(pending_items):
                if pending_items[clip_id] == items.get(clip_id):
                    del pending_items[clip_id]
            update_pending()

    def render(record):
        clip_id = identity(record)
        relative = paths[clip_id]
        dest = inside(out, relative)
        digest = record["sha256"]
        previous = previous_items.get(clip_id, {})
        old = inside(out, previous["relative_file"]) if previous.get("relative_file") else None

        def finish(source, cached, *, replace=False):
            item = dict(
                cached,
                relative_file=relative,
                bytes=source.stat().st_size,
                status="exported",
                bank=record["bank"],
                candidates=record["candidates"],
            )
            if not item["bytes"]:
                raise ValueError(f"Empty M4A: {relative}")
            if args.verify and not item.get("decode_verified"):
                subprocess.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", source, "-f", "null", "-"],
                    check=True,
                )
                item["decode_verified"] = True
            if source != dest:
                # Persist the hash before the complete M4A becomes visible.
                with publish_lock:
                    if not replace and dest.exists():
                        raise ValueError(f"Destination already contains audio: {dest}")
                    pending_items[clip_id] = item
                    update_pending()
                    source.replace(dest)
            return item

        if previous.get("bank_sha256") == digest and matches_file(previous, dest):
            return finish(dest, previous)
        if old is not None and old != dest and previous.get("bank_sha256") == digest and matches_file(previous, old):
            dest.parent.mkdir(parents=True, exist_ok=True)
            return finish(old, previous)

        receipt = dest.with_suffix(".receipt.json")
        legacy = load(receipt) if dest.is_file() and receipt.is_file() else {}
        if legacy.get("bank_sha256") == digest and matches_file(legacy, dest):
            return finish(dest, legacy)
        replace = bool((old == dest and previous.get("sha256")) or legacy.get("sha256"))
        if dest.exists() and not replace:
            raise ValueError(f"Existing M4A is missing a matching export record: {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            encoded = Path(tmp) / "audio.m4a"
            try:
                encoding = encode(record, banks[digest], encoded, key, executable)
            except subprocess.TimeoutExpired as error:
                raise ValueError(f"Audio conversion timed out: {relative} ({error.timeout:g}s)") from error
            return finish(encoded, {"bank_sha256": digest, "sha256": sha(encoded), "encoding": encoding},
                          replace=replace)

    changed = 0
    with progress("Building M4A", len(records)) as show, ThreadPoolExecutor(max_workers=args.jobs) as executor:
        pending = {executor.submit(render, record): identity(record) for record in records}
        try:
            for count, future in enumerate(as_completed(pending), 1):
                clip_id = pending[future]
                item = future.result()
                if item != items.get(clip_id):
                    items[clip_id] = item
                    changed += 1
                if changed >= CHECKPOINT_EVERY:
                    checkpoint()
                    changed = 0
                show(count)
        except BaseException:
            for future in pending:
                future.cancel()
            if changed:
                checkpoint()
            raise

    items = {identity(record): items[identity(record)] for record in records}
    checkpoint()
    for item in items.values():
        inside(out, item["relative_file"]).with_suffix(".receipt.json").unlink(missing_ok=True)
    print(f"{len(items)} M4A → {out}")
