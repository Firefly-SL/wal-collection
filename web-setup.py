#!/usr/bin/env python3
"""
This script is for to generate the thumbnails and metadata for wal-collection website.
..Yea, that's pretty much it.
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from PIL import Image, ImageOps, UnidentifiedImageError
from vercel.blob import sync as blob
from vercel.blob import BlobNotFoundError


ROOT = Path(__file__).resolve().parent
IMAGE_ROOT = (ROOT / os.getenv("IMAGE_ROOT", ".")).resolve()

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
EXCLUDED_DIRS = {".git", ".github", "thumbnails", "scripts", "node_modules"}
MAX_THUMBNAIL_DIMENSION = int(os.getenv("THUMBNAIL_MAX_DIMENSION", "800"))
THUMBNAIL_QUALITY = int(os.getenv("THUMBNAIL_QUALITY", "70"))

REPOSITORY = os.getenv("GITHUB_REPOSITORY", "Firefly-SL/wal-collection")
BRANCH = os.getenv("SOURCE_BRANCH", os.getenv("GITHUB_REF_NAME", "main"))
RAW_BASE_URL = os.getenv(
    "RAW_BASE_URL",
    f"https://raw.githubusercontent.com/{REPOSITORY}/{quote(BRANCH, safe='/')}",
).rstrip("/")

BLOB_READ_WRITE_TOKEN = os.getenv("BLOB_READ_WRITE_TOKEN", "").strip()
MANIFEST_DOC_KEY = "wallpaper_manifest"

STANDARD_RATIOS = [
    ("16:9", 16 / 9), ("16:10", 16 / 10), ("4:3", 4 / 3),
    ("3:2", 3 / 2), ("5:4", 5 / 4), ("21:9", 21 / 9),
    ("32:9", 32 / 9), ("1:1", 1), ("9:16", 9 / 16),
    ("2:3", 2 / 3), ("3:4", 3 / 4), ("10:16", 10 / 16),
]


def natural_key(value: str):
    return [
        int(part) if part.isdigit() else part.lower()
        for part in re.split(r"(\d+)", value)
    ]


def simplified_ratio(width: int, height: int) -> str:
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
        (
            p for p in folder.iterdir()
            if p.is_file() and p.suffix.lower() in SUPPORTED_EXTENSIONS
        ),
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


def make_thumbnail_bytes(source: Path) -> bytes | None:
    try:
        with Image.open(source) as original:
            image = ImageOps.exif_transpose(original)
            image.thumbnail(
                (MAX_THUMBNAIL_DIMENSION, MAX_THUMBNAIL_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA" if "transparency" in image.info else "RGB")
            buf = io.BytesIO()
            image.save(
                buf,
                format="WEBP",
                quality=THUMBNAIL_QUALITY,
                method=4,
            )
            return buf.getvalue()
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        print(f"WARNING: thumbnail failed for {source}: {exc}", file=sys.stderr)
        return None


def raw_url(path: Path) -> str:
    relative_path = path.relative_to(IMAGE_ROOT).as_posix()
    return f"{RAW_BASE_URL}/{quote(relative_path, safe='/')}"


def upload_thumbnail_to_blob(object_path: str, data: bytes) -> str:
    blob.put_blob(
        object_path,
        data,
        access="private",
        content_type="image/webp",
    )
    return f"/api/thumbnails/{quote(object_path, safe='/')}"


def thumbnail_exists_in_blob(object_path: str) -> tuple[bool, int]:
    try:
        result = blob.head_blob(object_path)
        return True, result.size
    except BlobNotFoundError:
        return False, 0

        
def upsert_manifest_to_blob(manifest: dict) -> None:
    doc_path = f"documents/{MANIFEST_DOC_KEY}.json"

    payload = json.dumps(
        {
            "key": MANIFEST_DOC_KEY,
            "data": manifest,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        ensure_ascii=False,
    ).encode("utf-8")

    blob.put_blob(
        doc_path,
        payload,
        access="private",
        content_type="application/json",
        allow_overwrite=True,
    )

    
def main() -> None:
    if not BLOB_READ_WRITE_TOKEN:
        print(
            "ERROR: BLOB_READ_WRITE_TOKEN environment variable is required.",
            file=sys.stderr,
        )
        sys.exit(1)

    collections = discover_collections()
    entries = []
    total_original_size = 0
    total_thumbnail_size = 0
    uploaded = skipped = failed = 0

    print(f"Scanning collections in: {IMAGE_ROOT}")
    print(f"Using raw image URL base: {RAW_BASE_URL}")

    for fallback_number, (collection_name, folder) in enumerate(collections, start=1):
        number = collection_number(collection_name, fallback_number)
        files = image_files(folder)
        collection_skipped = 0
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

            object_path = f"{collection_name}/{source.name}.webp"
            thumbnail_format = "webp"
            thumbnail_url = raw_url(source)

            try:
                exists, existing_size = thumbnail_exists_in_blob(object_path)

                if exists:
                    collection_skipped += 1
                    thumbnail_url = f"/api/thumbnails/{quote(object_path, safe='/')}"
                    total_thumbnail_size += existing_size
                    skipped += 1
                else:
                    thumb_bytes = make_thumbnail_bytes(source)

                    if thumb_bytes is not None:
                        thumbnail_url = upload_thumbnail_to_blob(
                            object_path, thumb_bytes
                        )
                        total_thumbnail_size += len(thumb_bytes)
                        uploaded += 1
                    else:
                        thumbnail_format = image_format
                        total_thumbnail_size += stat.st_size
                        failed += 1

            except Exception as exc:
                print(
                    f"WARNING: thumbnail processing failed for {object_path}: {exc}",
                    file=sys.stderr,
                )
                thumbnail_format = image_format
                total_thumbnail_size += stat.st_size
                failed += 1

            total_original_size += stat.st_size

            ratio_numeric = width / height
            tags: list[str] = []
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
        
        print(f"  Skipped: {collection_skipped}")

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

    print(f"Upserting manifest ({len(entries)} wallpapers) to blob['{MANIFEST_DOC_KEY}']...")
    upsert_manifest_to_blob(manifest)

    mib = 1024 * 1024
    print("\nCompleted")
    print(f"Wallpapers: {len(entries)}")
    print(f"Collections: {len(collections)}")
    print(f"Original images: {total_original_size / mib:.2f} MiB")
    print(f"Thumbnails uploaded: {total_thumbnail_size / mib:.2f} MiB")
    print(f"Uploaded: {uploaded}, Skipped: {skipped}, failed: {failed}")


if __name__ == "__main__":
    main()
