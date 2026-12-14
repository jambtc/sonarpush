"""Private, disposable exports without inherited descriptive metadata.

Canonical archives and their hashes are immutable. FFmpeg remuxes audio/video
without encoding; Pillow emits images from pixels after orientation/ICC handling.
Only the dedicated MP3 export may receive explicitly supplied catalog tags.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from PIL import Image

from app.services import process, vault, wav_container

SUFFIXES = {
    "audio/wav": ".wav", "audio/x-wav": ".wav",
    "audio/flac": ".flac", "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a", "audio/aiff": ".aiff",
    "audio/x-ms-wma": ".wma", "video/mp4": ".mp4",
    "video/quicktime": ".mov", "image/jpeg": ".jpg",
    "image/png": ".png", "image/webp": ".webp",
}
STRIP_OPTIONS = [
    "-map_metadata", "-1", "-map_metadata:s", "-1",
    "-map_chapters", "-1", "-fflags", "+bitexact", "-bitexact",
]
MP3_TAGS = ("title", "artist", "album", "album_artist", "track", "disc", "date")


class MetadataError(ValueError):
    pass


def open_export(source: Path, content_type: str, mp3_tags: dict | None = None):
    """Return an owned, seekable, unlinked clean export; fail closed on errors.

    Source paths must already pass the caller's archive/vault availability checks.
    Unknown non-media types (scores/documents) pass through unchanged. Unknown
    audio/video/image formats cannot bypass sanitization.
    """
    if content_type == "audio/midi":  # musical score, not an audio recording
        return source.open("rb")
    suffix = SUFFIXES.get(content_type)
    if suffix is None:
        if content_type.startswith(("audio/", "video/", "image/")):
            raise MetadataError("Formato non supportato per la pulizia dei metadati.")
        return source.open("rb")
    try:
        with tempfile.TemporaryDirectory(dir=vault.temporary_root()) as directory:
            target = Path(directory) / f"export{suffix}"
            if content_type.startswith("image/"):
                from app.services import cover_adapt

                # Existing color/orientation conversion; never copy Image.info,
                # EXIF, XMP, comments, timestamps or the original ICC description.
                with Image.open(source) as original:
                    if original.width * original.height > 40_000_000:
                        raise MetadataError("Immagine oltre il limite di 40 megapixel.")
                prepared = Path(directory) / "pixels.png"
                cover_adapt._prepare_srgb(source, prepared)
                with Image.open(prepared) as image:
                    image.load()
                    pixels = Image.new(image.mode, image.size)
                    pixels.paste(image)
                    options: dict[str, Any] = {}
                    if suffix == ".jpg":
                        options = {"quality": 95, "subsampling": 0}
                    elif suffix == ".webp":
                        options = {"lossless": True}
                    pixels.save(target, **options)
            else:
                maps = ["-map", "0:a:0"]
                if content_type.startswith("video/"):
                    maps = ["-map", "0:v:0", "-map", "0:a?"]
                elif content_type == "audio/mpeg" and mp3_tags is not None:
                    maps += ["-map", "0:v?"]  # user MP3 album art only
                command = [
                    "ffmpeg", "-hide_banner", "-nostats", "-v", "error", "-y",
                    "-protocol_whitelist", "file,pipe",
                    "-format_whitelist", "wav,flac,mp3,mov,aiff,asf",
                    "-i", str(source), *maps, "-c", "copy", *STRIP_OPTIONS,
                ]
                if suffix == ".mp3":
                    command += ["-write_id3v1", "0", "-id3v2_version", "3"]
                if content_type == "audio/mpeg" and mp3_tags is not None:
                    for key in MP3_TAGS:
                        value = mp3_tags.get(key)
                        if value:
                            command += ["-metadata", f"{key}={value}"]
                result = process.run(
                    [*command, str(target)], capture_output=True, text=True,
                    check=False, timeout=120,
                )
                if result.returncode or not target.is_file():
                    raise MetadataError(
                        "Pulizia dei metadati fallita; download annullato."
                    )
            if suffix == ".wav":
                wav_container.ensure_plain(target)
            # Docker/Linux: cleanup unlinks the file, while its open descriptor
            # remains valid for the response. No second full-size temporary copy.
            os.chmod(target, 0o600)
            return target.open("rb")
    except (
        OSError, ValueError, subprocess.SubprocessError, Image.DecompressionBombError
    ) as exc:
        raise MetadataError("Pulizia dei metadati fallita; download annullato.") from exc
