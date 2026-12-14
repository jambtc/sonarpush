"""Copertine dei brani.

L'artwork **non** vive nel vault e non e' effimero. Il vault protegge i master
inediti; una copertina di un brano gia' distribuito e' pubblica su tutti gli
store, quindi non c'e' niente da proteggere e farla scadere ogni 24 ore
significherebbe solo ricaricarla a ogni campagna.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.config import get_settings
from app.services import media_metadata, process

ALLOWED_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


class ArtworkError(RuntimeError):
    pass


@dataclass(frozen=True)
class StoredArtwork:
    path: Path
    size_bytes: int


def artwork_root() -> Path:
    root = Path(get_settings().sp_artwork_path)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def store(stream, content_type: str) -> StoredArtwork:
    settings = get_settings()

    suffix = ALLOWED_TYPES.get(content_type)
    if suffix is None:
        raise ArtworkError(f"formato immagine non ammesso: {content_type}")

    max_bytes = settings.sp_artwork_max_upload_mb * 1024 * 1024
    target = artwork_root() / f"{uuid.uuid4().hex}{suffix}"
    size = 0

    try:
        with open(target, "wb") as fh:
            os.chmod(target, 0o600)
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise ArtworkError(
                        f"immagine oltre il limite di "
                        f"{settings.sp_artwork_max_upload_mb} MB"
                    )
                fh.write(chunk)
    except Exception:
        remove(target)
        raise

    return StoredArtwork(path=target, size_bytes=size)


def remove(path: Path | str | None) -> bool:
    """Rimuove la copertina. Niente shred: il contenuto e' gia' pubblico."""
    if path is None:
        return True

    target = Path(path)
    try:
        target.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise ArtworkError(f"impossibile rimuovere {target}: {exc}") from exc

    return True


def thumbnail(source: Path, size: int = 640) -> Path:
    """Create a bounded local preview; never send full 3000px covers to lists."""
    target = cached_thumbnail_path(source, size)
    root = artwork_root() / "thumbnails"
    root.mkdir(mode=0o700, exist_ok=True)
    if target.is_file():
        return target
    temporary = root / f".{target.stem}-{uuid.uuid4().hex}.jpg"
    result = process.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            "-v",
            "error",
            "-y",
            "-i",
            str(source),
            *media_metadata.STRIP_OPTIONS,
            "-vf",
            f"scale={size}:{size}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={size}:{size}",
            "-frames:v",
            "1",
            "-q:v",
            "4",
            str(temporary),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode or not temporary.is_file():
        temporary.unlink(missing_ok=True)
        raise ArtworkError("impossibile creare miniatura copertina")
    os.chmod(temporary, 0o600)
    os.replace(temporary, target)
    return target


def cached_thumbnail_path(source: Path, size: int = 640) -> Path:
    stat = source.stat()
    key = hashlib.sha256(
        f"{source}:{stat.st_size}:{stat.st_mtime_ns}:{size}:clean-v1".encode()
    ).hexdigest()
    return artwork_root() / "thumbnails" / f"{key}.jpg"
