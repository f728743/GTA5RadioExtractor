"""Publish station profiles and their artwork with a generated library."""
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def add_station_metadata(stations, output):
    resources = Path(__file__).with_name("station_profiles")
    profiles = json.loads((resources / "station_metadata.json").read_text(encoding="utf-8"))["stations"]
    for station in stations:
        profile = profiles.get(station["name"])
        if profile is None:
            continue
        metadata = {key: value for key, value in profile.items() if value is not None}
        if logo := profile.get("logo"):
            relative = Path(logo)
            if relative.parent != Path("logos") or relative.suffix != ".png":
                raise ValueError(f"Invalid station logo: {logo}")
            artwork = (resources / relative).read_bytes()
            target = output / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if not target.is_file() or target.read_bytes() != artwork:
                with NamedTemporaryFile(dir=target.parent, delete=False) as temporary:
                    temporary.write(artwork)
                Path(temporary.name).replace(target)
        station["metadata"] = metadata
