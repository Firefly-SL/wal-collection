#!/usr/bin/env python3
"""
This script is for to generate the thumbnails and metadata for wal-collection website.
..Yea, that's pretty much it.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps, UnidentifiedImageError


ROOT = Path(__file__).resolve().parent
IMAGE_ROOT = (ROOT / os.getenv("IMAGE_ROOT", ".")).resolve()
THUMBNAIL_ROOT = ROOT / "thumbnails"
MANIFEST_PATH = ROOT / "metadata.json"
ARCHIVE_PATH = ROOT / "thumbnails.tar.gz"

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
EXCLUDED_DIRS = { ".git", ".github", "thumbnails" }
MAX_THUMBNAIL_DIMENSION = int(os.getenv("THUMBNAIL_MAX_DIMENSION", "800"))
THUMBNAIL_QUALITY = int(os.getenv("THUMBNAIL_QUALITY", "70"))

REPOSITORY = os.getenv("GITHUB_REPOSITORY", "Firefly-SL/wal-collection")
BRANCH = os.getenv("SOURCE_BRANCH", os.getenv("GITHUB_REF_NAME", "main"))
RAW_BASE_URL = os.getenv(
    "RAW_BASE_URL",
    f"https://raw.githubusercontent.com/{REPOSITORY}/{quote(BRANCH, safe='/')}",
).rstrip("/")

STANDARD_RATIOS = [
    ("16:9", 16 / 9), ("16:10", 16 / 10), ("4:3", 4 / 3),
    ("3:2", 3 / 2), ("5:4", 5 / 4), ("21:9", 21 / 9),
    ("32:9", 32 / 9), ("1:1", 1), ("9:16", 9 / 16),
    ("2:3", 2 / 3), ("3:4", 3 / 4), ("10:16", 10 / 16),
]


def natural_key(value: str):
    return [int(part) if part.isdigit() else part.lower()
            for part in re.split(r"(\d+)", value)]


def simplified_ratio(width: int, height: int) -> str:
    import math
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def normalized_ratio(width: int, height: int) -> str:
    actual = width / height
    candidates = sorted(STANDARD_RATIOS, key=lambda item: item[1])
    match = candidates[0]
    for item in candidates:
        if item[1] <= actual + 0.005:
            match = item
        else:
            break
    return match[0]


def collection_number(name: str, fallback: int) -> int:
    match = re.search(r"(\d+)$", name)
    return int(match.group(1)) if match else fallback


def image_files(folder: Path) -> list[Path]:
    return sorted(
        (p for p in folder.iterdir()
         if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS),
        key=lambda p: natural_key(p.name),
    )


def discover_collections() -> list[tuple[str, Path]]:
    if not IMAGE_ROOT.is_dir():
        raise FileNotFoundError(f"Image root does not exist: {IMAGE_ROOT}")

    found = []
    for folder in IMAGE_ROOT.iterdir():
        if not folder.is_dir() or folder.name in EXCLUDED_DIRS:
            continue
        if folder.name.startswith("."):
            continue
        if image_files(folder):
            found.append((folder.name, folder))

    found.sort(key=lambda item: (
        collection_number(item[0], 0),
        natural_key(item[0]),
    ))
    return found


def make_thumbnail(source: Path, destination: Path) -> bool:
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as original:
            image = ImageOps.exif_transpose(original)
            image.thumbnail(
                (MAX_THUMBNAIL_DIMENSION, MAX_THUMBNAIL_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "transparency" in image.info else "RGB")
            image.save(
                destination,
                format="WEBP",
                quality=THUMBNAIL_QUALITY,
                method=4,
            )
        return True
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        print(f"WARNING: thumbnail failed for {source}: {exc}", file=sys.stderr)
        return False


def raw_url(path: Path) -> str:
    relative_path = path.relative_to(ROOT).as_posix()
    return f"{RAW_BASE_URL}/{quote(relative_path, safe='/')}"


def main() -> None:
    THUMBNAIL_ROOT.mkdir(parents=True, exist_ok=True)
    collections = discover_collections()
    entries = []
    total_original_size = 0
    total_thumbnail_size = 0
    generated = skipped = failed = 0
    valid_thumbnail_paths: set[Path] = set()

    print(f"Scanning collections in: {IMAGE_ROOT}")
    print(f"Using raw image URL base: {RAW_BASE_URL}")

    for fallback_number, (collection_name, folder) in enumerate(collections, start=1):
        number = collection_number(collection_name, fallback_number)
        files = image_files(folder)
        print(f"Processing {collection_name}: {len(files)} image(s)")

        for source in files:
            try:
                stat = source.stat()
                with Image.open(source) as image:
                    width, height = image.size
                    image_format = (image.format or source.suffix.lstrip(".")).lower()
                if not width or not height:
                    raise ValueError("image has no dimensions")
            except Exception as exc:
                print(f"WARNING: cannot read {source}: {exc}", file=sys.stderr)
                failed += 1
                continue

            thumb_relative = Path("thumbnails") / collection_name / f"{source.name}.webp"
            thumb_path = ROOT / thumb_relative
            valid_thumbnail_paths.add(thumb_path)
            thumb_path.parent.mkdir(parents=True, exist_ok=True)

            regenerate = (
                not thumb_path.exists()
                or stat.st_mtime_ns > thumb_path.stat().st_mtime_ns
            )
            thumbnail_format = "webp"
            thumbnail_url = "/" + thumb_relative.as_posix()

            if regenerate:
                if make_thumbnail(source, thumb_path):
                    generated += 1
                else:
                    thumbnail_url = raw_url(source)
                    thumbnail_format = image_format
                    failed += 1
            else:
                skipped += 1

            thumb_size = thumb_path.stat().st_size if thumb_path.exists() else stat.st_size
            total_original_size += stat.st_size
            total_thumbnail_size += thumb_size

            ratio_numeric = width / height
            tags = []
            if width >= 7680 or height >= 4320:
                tags.append("8K")
            elif width >= 3840 or height >= 2160:
                tags.append("4K")
            if ratio_numeric > 1:
                tags.append("Landscape")
            elif ratio_numeric < 1:
                tags.append("Portrait")
            else:
                tags.append("Square")

            entries.append({
                "id": f"{collection_name}-{source.name}",
                "name": source.stem,
                "filename": source.name,
                "collection": number,
                "src": raw_url(source),
                "thumbnailSrc": thumbnail_url,
                "width": width,
                "height": height,
                "resolution": f"{width}x{height}",
                "ratio": simplified_ratio(width, height),
                "ratioNumeric": ratio_numeric,
                "normalizedRatio": normalized_ratio(width, height),
                "format": image_format,
                "thumbnailFormat": thumbnail_format,
                "tags": tags,
            })

    for existing in THUMBNAIL_ROOT.rglob("*"):
        if existing.is_file() and existing not in valid_thumbnail_paths:
            existing.unlink()
            print(f"Removed orphaned thumbnail: {existing.relative_to(ROOT)}")
    for directory in sorted(
        (p for p in THUMBNAIL_ROOT.rglob("*") if p.is_dir()),
        key=lambda p: len(p.parts),
        reverse=True,
    ):
        try:
            directory.rmdir()
        except OSError:
            pass

    entries.sort(key=lambda item: (
        item["collection"], natural_key(item["filename"])
    ))

    manifest = {
        "version": "1.0.0",
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "totalWallpapers": len(entries),
        "totalCollections": len(collections),
        "totalOriginalSize": total_original_size,
        "totalThumbnailSize": total_thumbnail_size,
        "wallpapers": entries,
    }

    temp_manifest = MANIFEST_PATH.with_suffix(".json.tmp")
    temp_manifest.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    temp_manifest.replace(MANIFEST_PATH)

    with tarfile.open(ARCHIVE_PATH, "w:gz") as archive:
        if THUMBNAIL_ROOT.exists():
            archive.add(THUMBNAIL_ROOT, arcname="thumbnails")

    archive_size = ARCHIVE_PATH.stat().st_size if ARCHIVE_PATH.exists() else 0
    mib = 1024 * 1024
    print("\nCompleted")
    print(f"Wallpapers: {len(entries)}")
    print(f"Collections: {len(collections)}")
    print(f"Original images: {total_original_size / mib:.2f} MiB")
    print(f"Thumbnails: {total_thumbnail_size / mib:.2f} MiB")
    print(f"Generated: {generated}, skipped: {skipped}, failed: {failed}")
    print(f"Manifest: {MANIFEST_PATH}")
    print(f"Archive: {ARCHIVE_PATH}")

if __name__ == "__main__":
    main()