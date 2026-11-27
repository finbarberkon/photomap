#!/usr/bin/env python3
"""Rename photos to sort by capture time, for reviewing near-duplicates.

Each image under the target folder (recursive) is renamed in place to

    YYYYMMDD-HHMMSS-<original name>

using the EXIF capture time, falling back to the file mtime when EXIF has none.
An existing prefix is replaced, so re-running is idempotent. Nothing is
renamed unless --apply is passed; --undo strips the prefix again instead.

This only renames files. Run `tools/prep.py --force --prune` afterwards so
photos.json picks up the new source names.
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("Pillow is not installed. Run `make setup` first.")

IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".webp"}
PREFIX = re.compile(r"^\d{8}-\d{6}-")


def read_taken(path: Path) -> tuple[datetime, str]:
    """Return (capture time, source) where source is "exif" or "mtime"."""
    with Image.open(path) as image:
        exif = image.getexif()
        raw = None
        if exif:
            try:
                ifd = exif.get_ifd(0x8769)
                raw = ifd.get(36867) or ifd.get(36868)
            except Exception:
                raw = None
            if not raw:
                raw = exif.get(306)
    if raw:
        try:
            return datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S"), "exif"
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime), "mtime"


def find_images(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.rglob("*")
        if path.is_file()
        and path.suffix.lower() in IMAGE_SUFFIXES
        and not path.name.startswith(".")
    )


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "directory", nargs="?", default="photos/source",
        help="folder to rename, recursively (default: photos/source)",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="actually rename (default is a dry-run preview)",
    )
    parser.add_argument(
        "--undo", action="store_true",
        help="strip the timestamp prefix instead of adding it",
    )
    args = parser.parse_args(argv)

    directory = Path(args.directory)
    if not directory.is_dir():
        sys.exit(f"not a directory: {directory}")

    changes: list[tuple[Path, Path, str]] = []
    fallbacks = 0
    for path in find_images(directory):
        if args.undo:
            if not PREFIX.match(path.name):
                continue
            new_name = PREFIX.sub("", path.name)
            kind = "undo"
        else:
            taken, source = read_taken(path)
            new_name = f"{taken:%Y%m%d-%H%M%S}-{PREFIX.sub('', path.name)}"
            kind = source
            if source == "mtime":
                fallbacks += 1
        if new_name == path.name:
            continue
        changes.append((path, path.with_name(new_name), kind))

    renamed = skipped = 0
    claimed: set[Path] = set()
    for path, target, kind in changes:
        rel = path.relative_to(directory)
        if target in claimed or (target.exists() and target != path):
            print(f"  skip {rel}: {target.name} already exists")
            skipped += 1
            continue
        claimed.add(target)
        print(f"  [{kind}] {rel} -> {target.name}")
        if args.apply:
            path.rename(target)
        renamed += 1

    if fallbacks:
        print(f"\nwarning: {fallbacks} file(s) had no EXIF capture time; used file mtime")
    verb = "Renamed" if args.apply else "Would rename"
    print(f"\n{verb} {renamed} file(s), skipped {skipped}.")
    if not args.apply and renamed:
        print("Dry run: pass --apply to rename.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
