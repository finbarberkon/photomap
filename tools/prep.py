#!/usr/bin/env python3
"""Build web-sized photo copies and photos.json.

Usage:
    python tools/prep.py [--force] [--prune] [--dry-run] [--allow-empty]

Photos are read from photos/source/ (any nesting depth, originals ignored by
git). Served copies are written to photos/web/ and the map index to
photos.json. Photos without GPS are listed in photos/skipped.txt.

Served names are the capture day plus a short hash of the source bytes, e.g.
2026-07-02-9f3a1c7d.jpg, so they sort chronologically in Finder and survive a
move or rename of the original.

Photos carry no captions or place names: the map shows the picture alone, so
there is nothing to keep in sync as the library grows.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image, ImageCms, ImageOps
except ImportError:
    sys.exit(
        "Pillow is not installed.\n"
        "Run `make setup` (or `pip install -r tools/requirements.txt`) first."
    )

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_SUPPORT = True
except ImportError:  # pragma: no cover - optional dependency
    HEIF_SUPPORT = False


ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "photos" / "source"
WEB_DIR = ROOT / "photos" / "web"
THUMB_DIR = WEB_DIR / "thumbs"
MANIFEST = ROOT / "photos.json"
SKIPPED_FILE = ROOT / "photos" / "skipped.txt"

IMAGE_SUFFIXES = {
    ".jpg",
    ".jpeg",
    ".png",
    ".heic",
    ".heif",
    ".tif",
    ".tiff",
    ".webp",
}

MAX_EDGE = 1600
JPEG_QUALITY = 80

# Small square thumbnails used as map markers and in cluster stacks.
THUMB_SIZE = 144
THUMB_QUALITY = 72

MTIME_SLACK = 1e-6

# Hex characters of the source SHA-256 used in served filenames.
HASH_LENGTH = 8


# --------------------------------------------------------------------------- #
# small helpers
# --------------------------------------------------------------------------- #


def short_hash(path: Path) -> str:
    """Full SHA-256 of the source bytes; callers trim it to HASH_LENGTH."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def to_float(value):
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            return float(value.numerator) / float(value.denominator)
        except (AttributeError, ValueError, ZeroDivisionError):
            return None


def dms_to_degrees(value, ref) -> float | None:
    if not value or len(value) != 3:
        return None
    parts = [to_float(part) for part in value]
    if any(part is None for part in parts):
        return None
    degrees = parts[0] + parts[1] / 60.0 + parts[2] / 3600.0
    if isinstance(ref, str) and ref.strip().upper() in ("S", "W"):
        degrees = -degrees
    return round(degrees, 6)


def read_metadata(path: Path) -> dict:
    """Return {"lat", "lon", "date"} for an image. Raises if unreadable."""
    with Image.open(path) as image:
        exif = image.getexif()
        gps = {}
        if exif:
            try:
                gps = exif.get_ifd(0x8825) or {}
            except Exception:
                gps = {}

        lat = dms_to_degrees(gps.get(2), gps.get(1))
        lon = dms_to_degrees(gps.get(4), gps.get(3))
        if lat == 0 and lon == 0:
            lat = lon = None

        raw_date = None
        try:
            exif_ifd = exif.get_ifd(0x8769) if exif else {}
            raw_date = exif_ifd.get(36867) or exif_ifd.get(36868)
        except Exception:
            raw_date = None
        if not raw_date and exif:
            raw_date = exif.get(306)

    taken = None
    if raw_date:
        try:
            taken = datetime.strptime(str(raw_date).strip()[:19], "%Y:%m:%d %H:%M:%S")
        except ValueError:
            taken = None

    return {"lat": lat, "lon": lon, "taken": taken}


def square_crop(image: Image.Image) -> Image.Image:
    """Centre square, so portrait and landscape photos both make good markers."""
    width, height = image.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    return image.crop((left, top, left + side, top + side))


def write_image(
    source: Path, destination: Path, thumbnail: Path
) -> tuple[tuple[int, int], tuple[int, int]]:
    with Image.open(source) as opened:
        opened.seek(0)
        icc = opened.info.get("icc_profile")
        image = ImageOps.exif_transpose(opened)

        if image.mode in ("RGBA", "LA") or (
            image.mode == "P" and "transparency" in image.info
        ):
            image = image.convert("RGBA")
            background = Image.new("RGB", image.size, (255, 255, 255))
            background.paste(image, mask=image.getchannel("A"))
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")

        # Downscale first: the colour conversion below is per-pixel, so doing it
        # on the small image is much faster across a large library.
        image.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)

        # Wide-gamut phone photos (Display P3) look oversaturated when a
        # browser assumes sRGB, so convert to sRGB when a profile is present.
        if icc:
            try:
                source_profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
                description = (source_profile.profile.profile_description or "").lower()
                if "srgb" in description:
                    icc = None
                else:
                    image = ImageCms.profileToProfile(
                        image,
                        source_profile,
                        ImageCms.createProfile("sRGB"),
                        outputMode="RGB",
                    )
                    icc = None
            except Exception:
                pass  # unreadable profile: keep the pixels and embed the original

        destination.parent.mkdir(parents=True, exist_ok=True)
        save_kwargs = {
            "format": "JPEG",
            "quality": JPEG_QUALITY,
            "optimize": True,
            "progressive": True,
        }
        if icc:
            save_kwargs["icc_profile"] = icc
        image.save(destination, **save_kwargs)

        thumbnail.parent.mkdir(parents=True, exist_ok=True)
        thumb = square_crop(image).resize((THUMB_SIZE, THUMB_SIZE), Image.LANCZOS)
        thumb.save(
            thumbnail,
            format="JPEG",
            quality=THUMB_QUALITY,
            optimize=True,
            progressive=True,
        )
        return image.size, thumb.size


def load_manifest() -> list[dict]:
    if not MANIFEST.exists():
        return []
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        sys.exit(f"photos.json is not valid JSON: {exc}")
    return data if isinstance(data, list) else []


def collect_sources() -> list[Path]:
    if not SOURCE_DIR.exists():
        return []
    files = [
        path
        for path in SOURCE_DIR.rglob("*")
        if path.is_file()
        and path.suffix.lower() in IMAGE_SUFFIXES
        and not path.name.startswith(".")
    ]
    return sorted(files, key=lambda path: path.relative_to(SOURCE_DIR).as_posix())


def dump_manifest(entries: list[dict]) -> str:
    if not entries:
        return "[]\n"
    lines = [json.dumps(entry, ensure_ascii=False, sort_keys=True) for entry in entries]
    return "[\n  " + ",\n  ".join(lines) + "\n]\n"


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--force",
        action="store_true",
        help="re-encode every photo, even if the web copy is current",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="delete web copies and entries whose source photo was removed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report what would happen without writing anything",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow running with no photos in photos/source (protects the manifest)",
    )
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    if not SOURCE_DIR.exists():
        SOURCE_DIR.mkdir(parents=True, exist_ok=True)

    previous_list = load_manifest()
    previous = {entry["src"]: entry for entry in previous_list if "src" in entry}
    # Served ids are content hashes, so they survive a source rename. Reusing the
    # previous entry by id keeps width/height without needing to re-encode.
    previous_by_id = {entry["id"]: entry for entry in previous_list if "id" in entry}

    sources = collect_sources()
    if not sources and previous_list and not args.allow_empty:
        sys.exit(
            "No photos found in photos/source, but photos.json has entries.\n"
            "Refusing to wipe the manifest. Copy your originals into "
            "photos/source, or pass --allow-empty if you really want an empty site."
        )

    skipped: list[tuple[str, str]] = []
    entries: list[dict] = []
    pending: list[tuple[Path, str, dict]] = []
    taken_by_id: dict[str, str] = {}

    # Served names are content-addressed: the capture day plus a short hash of
    # the source bytes, so Finder sorts them in capture order and moving or
    # renaming a source keeps the same name.
    used_names: dict[str, str] = {}
    for source in sources:
        rel = source.relative_to(SOURCE_DIR).as_posix()
        try:
            meta = read_metadata(source)
        except Exception as exc:
            skipped.append((rel, f"cannot read image ({exc.__class__.__name__})"))
            continue

        if meta["lat"] is None or meta["lon"] is None:
            skipped.append((rel, "no GPS coordinates in EXIF"))
            continue

        taken = meta["taken"] or datetime.fromtimestamp(source.stat().st_mtime)
        date = taken.date().isoformat()
        digest = short_hash(source)
        name = f"{date}-{digest[:HASH_LENGTH]}"

        if name in used_names:
            if used_names[name] == digest:
                skipped.append((rel, "duplicate of an earlier photo"))
            else:
                skipped.append((rel, f"filename clash on {name}"))
            continue
        used_names[name] = digest

        old = previous.get(rel) or previous_by_id.get(name, {})
        entry = {
            "id": name,
            "src": rel,
            "file": f"photos/web/{name}.jpg",
            "thumb": f"photos/web/thumbs/{name}.jpg",
            "lat": meta["lat"],
            "lon": meta["lon"],
            "date": date,
        }
        if old.get("width") and old.get("height"):
            entry["width"] = old["width"]
            entry["height"] = old["height"]
        entries.append(entry)
        taken_by_id[name] = taken.isoformat()

        output = WEB_DIR / f"{name}.jpg"
        thumbnail = THUMB_DIR / f"{name}.jpg"
        source_mtime = source.stat().st_mtime - MTIME_SLACK
        fresh = all(
            path.exists() and path.stat().st_mtime >= source_mtime
            for path in (output, thumbnail)
        )
        if args.force or not fresh:
            pending.append((source, name, entry))

    # Encode the photos that need work.
    failures: list[tuple[str, str]] = []
    encoded = 0
    if pending and args.dry_run:
        print(f"\nWould encode {len(pending)} photo(s):")
        for _source, name, entry in pending:
            print(f"  {entry['src']} -> photos/web/{name}.jpg + thumbs/{name}.jpg")
    elif pending:
        workers = min(8, (os.cpu_count() or 4))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(
                    write_image,
                    source,
                    WEB_DIR / f"{name}.jpg",
                    THUMB_DIR / f"{name}.jpg",
                ): (
                    source,
                    name,
                    entry,
                )
                for source, name, entry in pending
            }
            done = 0
            total = len(futures)
            for future, (source, name, entry) in futures.items():
                rel = entry["src"]
                try:
                    (width, height), _thumb_size = future.result()
                except Exception as exc:
                    failures.append((rel, f"could not encode ({exc.__class__.__name__})"))
                    if entry in entries:
                        entries.remove(entry)
                    continue
                entry["width"] = width
                entry["height"] = height
                done += 1
                encoded += 1
                print(f"  [{done}/{total}] {rel} -> photos/web/{name}.jpg")

    for rel, reason in failures:
        skipped.append((rel, reason))

    # Drop entries whose served copies are missing; optionally prune removed
    # sources.
    pending_ids = {entry["id"] for _source, _name, entry in pending}
    pruned = 0
    kept: list[dict] = []
    for entry in entries:
        copies = (ROOT / entry["file"], ROOT / entry["thumb"])
        if all(path.exists() for path in copies) or entry["id"] in pending_ids:
            kept.append(entry)
        else:
            skipped.append((entry["src"], "web copy missing; re-run to rebuild"))
            pruned += 1
    entries = kept

    if args.prune:
        live_sources = {entry["src"] for entry in entries}
        referenced = {entry["file"] for entry in entries}
        referenced_thumbs = {entry["thumb"] for entry in entries}
        in_use = referenced | referenced_thumbs
        stale_paths: set[str] = set()
        for rel, entry in previous.items():
            if rel in live_sources:
                continue
            for key in ("file", "thumb"):
                if key not in entry or entry[key] in in_use:
                    continue
                stale = ROOT / entry[key]
                if stale.exists():
                    print(f"  prune {entry[key]}")
                    if not args.dry_run:
                        stale.unlink()
                    stale_paths.add(entry[key])
                    pruned += 1

        for directory, keep in ((WEB_DIR, referenced), (THUMB_DIR, referenced_thumbs)):
            if not directory.exists():
                continue
            for path in directory.glob("*.jpg"):
                rel_path = path.relative_to(ROOT).as_posix()
                if rel_path in keep or rel_path in stale_paths:
                    continue
                print(f"  prune orphan {rel_path}")
                if not args.dry_run:
                    path.unlink()
                pruned += 1

    entries.sort(key=lambda entry: (taken_by_id.get(entry["id"], ""), entry["id"]))
    unchanged = sum(1 for entry in entries if entry["id"] not in pending_ids)

    if args.dry_run:
        print("\nDry run: nothing written.")
    else:
        WEB_DIR.mkdir(parents=True, exist_ok=True)
        MANIFEST.write_text(dump_manifest(entries), encoding="utf-8")
        if skipped:
            SKIPPED_FILE.parent.mkdir(parents=True, exist_ok=True)
            lines = [f"{rel}\t{reason}" for rel, reason in skipped]
            SKIPPED_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        elif SKIPPED_FILE.exists():
            SKIPPED_FILE.unlink()

    if args.dry_run:
        work = f"{len(pending)} would be encoded, {unchanged} already current"
    else:
        work = f"{encoded} ({unchanged} already current)"
    print(
        "\n"
        f"photos:    {len(entries)} on the map\n"
        f"encoded:   {work}\n"
        f"skipped:   {len(skipped)}\n"
        f"pruned:    {pruned}"
    )
    if not HEIF_SUPPORT and any(
        str(source.suffix).lower() in (".heic", ".heif") for source in sources
    ):
        print("hint: install pillow-heif (see tools/requirements.txt) to read HEIC files")
    if skipped:
        print(f"details:   {SKIPPED_FILE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
