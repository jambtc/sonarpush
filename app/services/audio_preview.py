"""Anteprime compresse per l'ascolto in pagina (SIP-0040).

Sei stem senza perdita di un brano intero sono centinaia di megabyte da
trasferire prima che si senta qualcosa: il banco diventerebbe inutilizzabile.
Qui nasce una copia compressa della stessa durata, solo per ascoltare.

E' una cache, non un archivio: si rigenera da sola se manca, non occupa la
capienza del brano e non compare fra le versioni. Lo scaricamento continua a
servire il file senza perdita.
"""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path

from app.config import get_settings
from app.models import TrackMedia
from app.services import media_metadata, process
from app.services import track_archive as archive

BITRATE_KBPS = 128
CONTENT_TYPE = "audio/mpeg"


class AudioPreviewError(RuntimeError):
    pass


def cache_root() -> Path:
    root = Path(get_settings().sp_artwork_path) / "audio-previews"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def _key(media: TrackMedia, clean: bool = True) -> str:
    revision = ":clean-v1" if clean else ""
    return hashlib.sha256(f"{media.sha256}:{BITRATE_KBPS}{revision}".encode()).hexdigest()


def cached_path(media: TrackMedia) -> Path:
    return cache_root() / f"{_key(media)}.mp3"


def preview_path(media: TrackMedia) -> Path:
    """Percorso dell'anteprima, creandola se manca.

    La chiave e' l'impronta del file sorgente: un file diverso produce una
    anteprima diversa, e la stessa non viene mai ricalcolata due volte.
    """
    if not media.content_type.startswith("audio/"):
        raise AudioPreviewError("Anteprima compressa disponibile solo per audio.")
    if not archive.available(media):
        raise AudioPreviewError("File non disponibile.")
    target = cached_path(media)
    if target.is_file() and target.stat().st_size > 0:
        return target

    source = archive.media_path(media)
    temporary = cache_root() / f".{_key(media)}-{uuid.uuid4().hex}.mp3"
    try:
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
                "-map",
                "0:a:0",
                *media_metadata.STRIP_OPTIONS,
                "-c:a",
                "libmp3lame",
                "-b:a",
                f"{BITRATE_KBPS}k",
                str(temporary),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode or not temporary.is_file():
            raise AudioPreviewError("Creazione anteprima compressa fallita.")
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
        (cache_root() / f"{_key(media, clean=False)}.mp3").unlink(missing_ok=True)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def forget(media: TrackMedia) -> None:
    """Rimuove l'anteprima quando il file di partenza sparisce."""
    cached_path(media).unlink(missing_ok=True)
    (cache_root() / f"{_key(media, clean=False)}.mp3").unlink(missing_ok=True)
