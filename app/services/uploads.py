"""Image upload validation, re-encoding and storage.

Every upload is fully decoded with Pillow and re-encoded before storage:
- fake images (right magic bytes, garbage body) are rejected,
- EXIF/GPS/XMP metadata and comments are stripped (photos must not leak where a student was),
- decompression bombs are capped by pixel count and dimensions,
- stored filenames are unguessable UUIDs.

Known limitation: photo URLs (/uploads/<uuid>.<ext>) are public to anyone who
has the link. The UUID makes them unguessable, but they are not authenticated;
see README "Known limitations".
"""
import io
import os
import uuid

from fastapi import HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from PIL import Image, ImageOps

# extension -> (Pillow format, save format, magic-byte prefixes)
_ALLOWED = {
    ".jpg": ("JPEG", "JPEG", [b"\xff\xd8\xff"]),
    ".jpeg": ("JPEG", "JPEG", [b"\xff\xd8\xff"]),
    ".png": ("PNG", "PNG", [b"\x89PNG\r\n\x1a\n"]),
    ".webp": ("WEBP", "WEBP", [b"RIFF"]),
}
_MAX_PIXELS = 25_000_000   # ~25 MP; phone photos are well under this
_MAX_DIMENSION = 8000
Image.MAX_IMAGE_PIXELS = _MAX_PIXELS


def _reencode(data: bytes, ext: str) -> bytes:
    """Decode, orient, strip metadata, re-encode. Raises HTTP 400 if invalid."""
    expected_format, save_format, _ = _ALLOWED[ext]
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format != expected_format:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    "File content does not match its image extension",
                )
            if img.width > _MAX_DIMENSION or img.height > _MAX_DIMENSION:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    f"Image dimensions too large (max {_MAX_DIMENSION}px per side)",
                )
            if img.width * img.height > _MAX_PIXELS:
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST, "Image has too many pixels"
                )
            img.load()  # force full decode; truncated/fake files fail here
            img = ImageOps.exif_transpose(img)  # bake orientation in
            # Pillow copies comments/XMP into the new file; keep only what affects pixels.
            img.info = {k: v for k, v in img.info.items() if k in ("transparency", "icc_profile")}
            if save_format == "JPEG" and img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            out = io.BytesIO()
            save_kwargs = {"quality": 88} if save_format in ("JPEG", "WEBP") else {}
            img.save(out, format=save_format, **save_kwargs)
            return out.getvalue()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "File is not a valid image"
        ) from None


async def read_and_validate_image(file: UploadFile, max_bytes: int) -> tuple[bytes, str]:
    """Return (re-encoded bytes, extension) or raise 400/413."""
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in _ALLOWED:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Only JPG, PNG or WEBP images are allowed",
        )
    data = await file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            f"Image is too large (max {max_bytes // (1024 * 1024)} MB)",
        )
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Empty file")
    if not any(data.startswith(prefix) for prefix in _ALLOWED[ext][2]):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "File content does not match its image extension",
        )
    if ext == ".webp" and data[8:12] != b"WEBP":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Invalid WEBP image")
    # Decoding a large photo takes CPU time; do not block other requests.
    return await run_in_threadpool(_reencode, data, ext), ext


def save_image(upload_dir: str, data: bytes, ext: str) -> str:
    os.makedirs(upload_dir, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{ext}"
    with open(os.path.join(upload_dir, filename), "wb") as fh:
        fh.write(data)
    return filename


def delete_image(upload_dir: str, filename: str) -> None:
    try:
        os.remove(os.path.join(upload_dir, os.path.basename(filename)))
    except OSError:
        pass
