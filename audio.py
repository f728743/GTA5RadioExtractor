"""Stage two. Decode the extracted AWC snapshot and publish a verified manifest."""

import platform
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from storage import identity, inside, load, save, sha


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
    return (folder / f"{stem}__{record['offset']:x}_{record['subsong']}.m4a").as_posix()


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

    def render(record):
        relative = destination(record)
        dest = inside(out, relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        receipt = dest.with_suffix(".receipt.json")
        previous = load(receipt) if receipt.is_file() else {}
        digest = record["sha256"]
        if (
            previous.get("bank_sha256") != digest
            or not dest.is_file()
            or sha(dest) != previous.get("sha256")
        ):
            try:
                encoding = encode(record, banks[digest], dest, key, executable)
            except subprocess.TimeoutExpired as error:
                raise ValueError(f"Audio conversion timed out: {relative} ({error.timeout:g}s)") from error
            previous = {"bank_sha256": digest, "sha256": sha(dest), "encoding": encoding}
            save(receipt, previous)
        if args.verify:
            subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-xerror", "-i", dest, "-f", "null", "-"],
                check=True,
            )
        return dict(
            **previous,
            relative_file=relative,
            bytes=dest.stat().st_size,
            status="exported",
            bank=record["bank"],
            candidates=record["candidates"],
        )

    items = {}
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        for record, item in zip(records, executor.map(render, records)):
            items[identity(record)] = item
            if len(items) % 100 == 0:
                print(f"{len(items)}/{len(records)} M4A", flush=True)
    save(out / "export_manifest.json", {"items": items})
    print(f"{len(items)} M4A → {out}")
