"""Anteprime compresse per l'ascolto in pagina (SIP-0040, SIP-0086).

Sei stem senza perdita di un brano intero sono centinaia di megabyte da
trasferire prima che si senta qualcosa: il banco diventerebbe inutilizzabile.
Qui nasce una copia compressa della stessa durata, solo per ascoltare.

Lo stesso vale per il master attivo ascoltato da elenco e playlist: la sua
copia d'ascolto si prepara in background, cosi' e' pronta prima del play.

E' una cache, non un archivio: si rigenera da sola se manca, non occupa la
capienza del brano e non compare fra le versioni. Lo scaricamento continua a
servire il file senza perdita.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Track, TrackMedia
from app.services import media_metadata, process
from app.services import track_archive as archive

BITRATE_KBPS = 128
# Streaming from the list and playlists: Spotify's "very high" level.
LISTEN_BITRATE_KBPS = 320
LISTEN_PREFIX = "listen-"
CONTENT_TYPE = "audio/mpeg"
# Saved on the phone to judge the master before release (SIP-0094): lossless.
LOSSLESS_CONTENT_TYPE = "audio/flac"
# Un giro del worker parte ogni minuto: oltre questo tempo non ne comincia
# un'altra, cosi' il giro dopo trova la strada libera.
SWEEP_BUDGET_SECONDS = 40.0


class AudioPreviewError(RuntimeError):
    pass


def _cache_dir() -> Path:
    """Where the copies live, without touching the disk.

    Asking whether a copy is ready happens on every page that lists tracks:
    it must never need write access.
    """
    return Path(get_settings().sp_artwork_path) / "audio-previews"


def cache_root() -> Path:
    """The copies folder, created when something is about to be written."""
    root = _cache_dir()
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def _key(media: TrackMedia, clean: bool = True) -> str:
    revision = ":clean-v1" if clean else ""
    return hashlib.sha256(f"{media.sha256}:{BITRATE_KBPS}{revision}".encode()).hexdigest()


def cached_path(media: TrackMedia) -> Path:
    return _cache_dir() / f"{_key(media)}.mp3"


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

    _encode(media, target, BITRATE_KBPS)
    (cache_root() / f"{_key(media, clean=False)}.mp3").unlink(missing_ok=True)
    return target


def _encode(media: TrackMedia, target: Path, bitrate_kbps: int) -> None:
    source = archive.media_path(media)
    temporary = cache_root() / f".{target.stem}-{uuid.uuid4().hex}.mp3"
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
                f"{bitrate_kbps}k",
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
    finally:
        temporary.unlink(missing_ok=True)


def cached_paths(media: TrackMedia) -> list[Path]:
    """Tutte le copie che possono esistere per un file, per la pulizia."""
    return [
        cached_path(media),
        _cache_dir() / f"{_key(media, clean=False)}.mp3",
        listening_path(media),
    ]


def forget(media: TrackMedia) -> None:
    """Rimuove le anteprime quando il file di partenza sparisce."""
    for path in cached_paths(media):
        path.unlink(missing_ok=True)


# ── copia d'ascolto del master (SIP-0086) ────────────────────────────────────────


def listening_path(media: TrackMedia) -> Path:
    digest = hashlib.sha256(
        f"{media.sha256}:listen:{LISTEN_BITRATE_KBPS}".encode()
    ).hexdigest()
    return _cache_dir() / f"{LISTEN_PREFIX}{digest}.mp3"


def needs_listening_copy(media: TrackMedia) -> bool:
    """Un master gia' MP3 e' gia' leggero: si ascolta cosi' com'e'."""
    return media.content_type.startswith("audio/") and media.content_type != CONTENT_TYPE


def listening_ready(media: TrackMedia) -> bool:
    path = listening_path(media)
    return path.is_file() and path.stat().st_size > 0


def listening_copy(media: TrackMedia) -> Path:
    """Percorso della copia d'ascolto, creandola se manca."""
    if media.role != "master" or not needs_listening_copy(media):
        raise AudioPreviewError("Copia d'ascolto disponibile solo per i master audio.")
    if not archive.available(media):
        raise AudioPreviewError("File non disponibile.")
    target = listening_path(media)
    if not listening_ready(media):
        _encode(media, target, LISTEN_BITRATE_KBPS)
    return target


# ── copia senza perdita da salvare sul telefono (SIP-0094) ───────────────────


def needs_lossless_copy(media: TrackMedia) -> bool:
    """FLAC and MP3 masters are saved as they are; the rest becomes FLAC."""
    return media.content_type.startswith("audio/") and media.content_type not in (
        LOSSLESS_CONTENT_TYPE,
        CONTENT_TYPE,
    )


def lossless_copy(media: TrackMedia) -> Path:
    """A FLAC copy of the master, bit for bit, in a temporary file.

    It is not kept on the server: the caller deletes it once sent. FLAC
    keeps sample rate and bit depth, so a 24-bit master stays 24-bit.
    """
    if media.role != "master" or not needs_lossless_copy(media):
        raise AudioPreviewError(
            "Copia senza perdita disponibile solo per i master audio."
        )
    if not archive.available(media):
        raise AudioPreviewError("File non disponibile.")
    handle, name = tempfile.mkstemp(prefix="sonarpush-lossless-", suffix=".flac")
    os.close(handle)
    target = Path(name)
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
                str(archive.media_path(media)),
                "-map",
                "0:a:0",
                *media_metadata.STRIP_OPTIONS,
                "-c:a",
                "flac",
                str(target),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode or target.stat().st_size == 0:
            raise AudioPreviewError("Creazione della copia senza perdita fallita.")
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    os.chmod(target, 0o600)
    return target


def _active_masters(session: Session) -> list[TrackMedia]:
    return list(
        session.scalars(
            select(TrackMedia)
            .join(Track, Track.selected_master_media_id == TrackMedia.id)
            .where(TrackMedia.role == "master", TrackMedia.deleted_at.is_(None))
            .order_by(Track.updated_at.desc(), Track.id)
        )
    )


def prepare_listening_copies(
    session: Session,
    budget_seconds: float = SWEEP_BUDGET_SECONDS,
    clock=time.monotonic,
) -> dict[str, int]:
    """Crea le copie mancanti dei master attivi e toglie quelle superate.

    Un giro alla volta: se il precedente sta ancora convertendo, questo esce
    subito invece di rifare lo stesso lavoro.
    """
    result = {"created": 0, "failed": 0, "pending": 0, "removed": 0, "busy": 0}
    with open(cache_root() / ".listen.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            result["busy"] = 1
            return result
        masters = _active_masters(session)
        # Le conversioni durano decine di secondi: nessuna transazione resta
        # aperta nel frattempo, o bloccherebbe le migration al rilascio.
        session.commit()
        started = clock()
        for media in masters:
            if not needs_listening_copy(media) or listening_ready(media):
                continue
            if not archive.available(media):
                continue
            if clock() - started >= budget_seconds:
                result["pending"] += 1
                continue
            try:
                _encode(media, listening_path(media), LISTEN_BITRATE_KBPS)
                result["created"] += 1
            # Un file che non si converte non deve fermare gli altri.
            except (
                AudioPreviewError,
                archive.ArchiveError,
                TimeoutError,
                subprocess.SubprocessError,
                OSError,
            ):
                result["failed"] += 1
        keep = {listening_path(media).name for media in masters}
        for path in cache_root().glob(f"{LISTEN_PREFIX}*.mp3"):
            if path.name not in keep:
                path.unlink(missing_ok=True)
                result["removed"] += 1
    return result
