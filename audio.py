"""Stage two. Decode the extracted AWC snapshot and publish a verified manifest."""

import platform
import shutil
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from storage import identity, inside, load, save, sha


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
    stem = names[0].rsplit("/", 1)[-1] if len(names) == 1 else f"{record['channels'][0][0]:08x}"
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
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        tmp = Path(tmp)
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
        encoded = tmp / "audio.m4a"
        subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-i",
                wav,
                "-c:a",
                "aac",
                "-b:a",
                str(bitrate),
                encoded,
            ],
            check=True,
            timeout=timeout,
        )
        encoded.replace(target)
    return {"encoder": "ffmpeg-aac", "bitrate": bitrate}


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
    for digest in sorted({r["sha256"] for r in records}):
        bank = inside(base, "banks/" + digest + ".awc")
        if sha(bank) != digest:
            raise ValueError(f"Damaged extracted bank: {bank}")
        banks[digest] = bank

    manifest_path = out / "export_manifest.json"
    previous_items = load(manifest_path)["items"] if manifest_path.is_file() else {}
    items = previous_items.copy()

    def render(record):
        relative = paths[identity(record)]
        dest = inside(out, relative)
        receipt = dest.with_suffix(".receipt.json")
        digest = record["sha256"]
        output_hash = sha(dest) if dest.is_file() else None
        previous = previous_items.get(identity(record), {})
        if (
            previous.get("relative_file") != relative
            or previous.get("bank_sha256") != digest
            or previous.get("sha256") != output_hash
        ):
            previous = load(receipt) if output_hash and receipt.is_file() else {}
        if not output_hash or previous.get("bank_sha256") != digest or previous.get("sha256") != output_hash:
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                encoding = encode(record, banks[digest], dest, key, executable)
            except subprocess.TimeoutExpired as error:
                raise ValueError(f"Audio conversion timed out: {relative} ({error.timeout:g}s)") from error
            previous = {"bank_sha256": digest, "sha256": sha(dest), "encoding": encoding}
        if args.verify:
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", dest, "-f", "null", "-"],
                check=True,
            )
        return dict(
            previous,
            relative_file=relative,
            bytes=dest.stat().st_size,
            status="exported",
            bank=record["bank"],
            candidates=record["candidates"],
        )

    changed = 0
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        pending = {executor.submit(render, record): identity(record) for record in records}
        try:
            for count, future in enumerate(as_completed(pending), 1):
                clip_id = pending[future]
                item = future.result()
                if item != items.get(clip_id):
                    items[clip_id] = item
                    changed += 1
                if changed >= CHECKPOINT_EVERY:
                    save(manifest_path, {"items": items})
                    changed = 0
                if count % 100 == 0:
                    print(f"{count}/{len(records)} M4A", flush=True)
        except BaseException:
            for future in pending:
                future.cancel()
            if changed:
                save(manifest_path, {"items": items})
            raise

    ordered = {identity(record): items[identity(record)] for record in records}
    save(manifest_path, {"items": ordered})
    for item in ordered.values():
        inside(out, item["relative_file"]).with_suffix(".receipt.json").unlink(missing_ok=True)
    print(f"{len(ordered)} M4A → {out}")
