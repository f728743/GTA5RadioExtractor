"""Build a GTA V PC library for RPFRadio.iOS."""

import argparse
import subprocess
from pathlib import Path

from audio import build
from radio import publish

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"


def copy_to_simulator(args):
    import sys

    sibling = ROOT.parents[1] / "GTA6Radio" / "GTA6RadioExtractor"
    if not (sibling / "gta6radio" / "simulator.py").is_file():
        raise ValueError(f"Simulator helper unavailable: {sibling}")
    sys.path.insert(0, str(sibling))
    from gta6radio.simulator import install

    install(args.output, args.device, args.dry_run)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    p = subs.add_parser("extract-base", help="Save offline AWC, key, names and game metadata")
    source = ROOT.parent / "GTA5RadioSource"
    default_game = source if (source / "GTA5.exe").is_file() else Path("/Volumes/GTAV")
    p.add_argument("--game", type=Path, default=default_game, help="Windows installation root")
    p.add_argument(
        "--source",
        type=Path,
        default=None,
        help="Local mirror of audio packs from the same installation",
    )
    b = subs.add_parser("build", help="Encode extracted banks to M4A")
    b.add_argument("--jobs", type=int, default=4)
    b.add_argument("--verify", action="store_true", help="Decode every M4A with FFmpeg")
    d = subs.add_parser("describe", help="Publish rpf_radio.json without encoding")
    c = subs.add_parser("copy", help="Install the library in an iOS Simulator")
    c.add_argument("--device")
    c.add_argument("--dry-run", action="store_true")
    for command in (p, b, d):
        command.add_argument("--base", type=Path, default=DATA / "Extracted")
    for command in (b, d, c):
        command.add_argument("--output", type=Path, default=DATA / "Exports" / "M4A")
    args = parser.parse_args()
    if args.command == "extract-base":
        from extract import extract

        extract(args)
    else:
        {"build": build, "describe": publish, "copy": copy_to_simulator}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
