"""Private canonical media, with 24-hour retention only for generated export videos."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageCms
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    Asset,
    AssetState,
    AuditEvent,
    DistributionPackage,
    GenerationJob,
    Track,
    TrackMedia,
)
from app.services import generation as g
from app.services import process, vault

ROLES = {"master", "cover", "photo", "canvas", "video", "stem", "document", "score"}
# Estensione da mettere sul file scaricato. Una mappa parziale con ripiego su
# un formato preciso e' peggio di nessuna mappa: un PDF di deposito usciva
# chiamato .mp4, perche' l'unica mappa disponibile era quella dei formati di
# consegna audio. Qui ci sono tutti i tipi che l'archivio accetta.
DOWNLOAD_SUFFIXES = {
    "audio/wav": ".wav",
    "audio/flac": ".flac",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/aiff": ".aiff",
    "audio/x-ms-wma": ".wma",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/pdf": ".pdf",
    "video/mp4": ".mp4",
    "audio/midi": ".mid",
    "application/vnd.recordare.musicxml+xml": ".musicxml",
    "application/vnd.recordare.musicxml": ".mxl",
}


def can_become_canvas(media: TrackMedia) -> tuple[bool, str]:
    """Se questo file puo' essere dichiarato Canvas, e altrimenti perche' no.

    Rilegge il file con la stessa funzione che valida al caricamento: i dati
    registrati non contengono la forma dei pixel ne' la rotazione, e una
    regola applicata a meta' e' peggio di una non applicata (SIP-0056).
    """
    if media.role not in ("video", "canvas") or not available(media):
        return False, "File non disponibile."
    try:
        inspect(media_path(media), "canvas")
    except ArchiveError as exc:
        return False, str(exc)
    except Exception:
        return False, "Non è stato possibile rileggere il file."
    return True, ""


def set_role(session, media: TrackMedia, role: str, user_id: int) -> TrackMedia:
    """Cambia il ruolo con cui un file e' archiviato, senza toccarlo.

    Il ruolo e' una dichiarazione dell'autore, non una proprieta' del file:
    cambiare idea non deve costare un secondo caricamento dello stesso
    contenuto. La versione non cambia, perche' il file e' lo stesso.
    """
    if role not in ("video", "canvas"):
        raise ArchiveError("Ruolo non ammesso per questa operazione.")
    if media.role not in ("video", "canvas"):
        raise ArchiveError("Solo un video o un Canvas cambiano ruolo.")
    if not available(media):
        raise ArchiveError("File non più disponibile.")
    if media.role == role:
        return media

    if role == "canvas":
        ok, reason = can_become_canvas(media)
        if not ok:
            raise ArchiveError(reason)
        mime, tech = inspect(media_path(media), "canvas")
        media.content_type = mime
        media.technical = tech
    else:
        # Tornando video cadono profilo e avvisi del Canvas: non descrivono
        # piu' niente di cio' che il file dichiara di essere.
        tech = dict(media.technical or {})
        tech.pop("profile", None)
        tech.pop("canvas_warning", None)
        media.technical = tech

    media.role = role
    session.add(
        AuditEvent(
            kind="archive.role_changed",
            subject=f"media:{media.id}",
            detail=f"role={role} user={user_id}",
        )
    )
    session.flush()
    return media


def download_suffix(media: TrackMedia) -> str:
    """Estensione coerente con il contenuto, non col formato piu' comune.

    Per un tipo che non conosciamo si guarda il nome con cui il file e'
    entrato: e' un'indicazione dell'autore, non una verita', ma vale piu' di
    un'estensione scelta a caso. Ne resta solo la forma, mai il nome.
    """
    known = DOWNLOAD_SUFFIXES.get(media.content_type)
    if known:
        return known
    suffix = Path(media.original_filename or "").suffix.lower()
    return suffix if re.fullmatch(r"\.[a-z0-9]{1,8}", suffix) else ".bin"


FORMATS = "wav,flac,mp3,mov,aiff,asf,image2,png_pipe,jpeg_pipe,webp_pipe"
# Ruolo narrativo di una foto nello storyboard (SIP-0016/0018): distinto da
# `role`, che resta il tipo di archiviazione ("photo").
PHOTO_ROLES = {"cover", "ritratto", "backstage", "live", "dettaglio"}


class ArchiveError(ValueError):
    pass


def _image_color(path: Path) -> dict:
    """Describe embedded color safely after FFmpeg has validated image pixels."""
    try:
        with Image.open(path) as image:
            mode = image.mode
            icc = image.info.get("icc_profile")
        if not icc:
            return {
                "color_mode": mode,
                "color_space": "sRGB_assumed",
                "color_profile": "sRGB assunto; profilo origine assente",
            }
        try:
            profile = ImageCms.ImageCmsProfile(BytesIO(icc))
            description = (
                ImageCms.getProfileDescription(profile).strip().replace("\x00", "")[:120]
            )
            is_srgb = "srgb" in description.casefold()
            return {
                "color_mode": mode,
                "color_space": "sRGB" if is_srgb else "other",
                "color_profile": description or "Profilo ICC incorporato",
            }
        except (OSError, ImageCms.PyCMSError):
            return {
                "color_mode": mode,
                "color_space": "invalid",
                "color_profile": "Profilo ICC incorporato non valido",
            }
    except OSError as exc:
        raise ArchiveError("Impossibile leggere il colore dell'immagine.") from exc


def root() -> Path:
    path = Path(get_settings().sp_track_archive_path).resolve()
    if (
        path == vault.vault_root().resolve()
        or vault.vault_root().resolve() in path.parents
    ):
        raise ArchiveError("Archivio e vault devono essere separati.")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path, 0o700)
    return path


def generated_video_expires_at(media: TrackMedia) -> datetime | None:
    if (
        media.role == "video"
        and media.created_at is not None
        and any(
            key in (media.technical or {}) for key in ("promo_video", "youtube_video")
        )
    ):
        return media.created_at + timedelta(hours=24)
    return None


def purge_expired_generated_videos(session: Session) -> int:
    """Run from the existing scheduled sweep; never expire original uploads."""
    g.vault_lock(session)
    count = 0
    for media in session.scalars(
        select(TrackMedia)
        .where(
            TrackMedia.role == "video",
            TrackMedia.deleted_at.is_(None),
            TrackMedia.created_at <= g.now() - timedelta(hours=24),
        )
        .with_for_update()
    ):
        expires = generated_video_expires_at(media)
        if expires is not None and expires <= g.now():
            delete(session, media, media.uploader_id)
            session.add(
                AuditEvent(kind="video.export_expired", subject=f"media:{media.id}")
            )
            count += 1
    return count


def media_path(media: TrackMedia) -> Path:
    if not media.storage_path or media.deleted_at:
        raise ArchiveError("File eliminato.")
    expires = generated_video_expires_at(media)
    if expires is not None and expires <= g.now():
        raise ArchiveError("Video scaduto dopo 24 ore. Puoi rigenerarlo.")
    path = Path(media.storage_path).resolve()
    if path.parent != root() or not path.is_file():
        raise ArchiveError("File non disponibile nell'archivio.")
    return path


def available(media: TrackMedia | None) -> bool:
    if media is None:
        return False
    try:
        media_path(media)
        return True
    except ArchiveError:
        return False


PDF_MAGIC = b"%PDF-"
# Lo spartito e il MIDI si riconoscono dai byte iniziali, mai dal nome
# (SIP-0061). Solo formati aperti: un archivio che accetta il formato proprio
# di un editor promette una conservazione che non puo' mantenere.
MIDI_MAGIC = b"MThd"
ZIP_MAGIC = b"PK\x03\x04"
SCORE_TYPES = {
    "application/pdf": "pdf",
    "audio/midi": "midi",
    "application/vnd.recordare.musicxml+xml": "musicxml",
    "application/vnd.recordare.musicxml": "mxl",
}


def _score_type(path: Path) -> tuple[str, str] | None:
    """(mime, formato) di uno spartito, oppure None se non lo e'."""
    with path.open("rb") as handle:
        head = handle.read(4096)
    if head.startswith(PDF_MAGIC):
        return "application/pdf", "pdf"
    if head.startswith(MIDI_MAGIC):
        return "audio/midi", "midi"
    if head.startswith(ZIP_MAGIC):
        # Un MusicXML compresso e' uno ZIP con un contenitore dichiarato. Si
        # riconosce dall'intestazione, senza decomprimerlo: niente percorsi da
        # attraversare e niente file scritti altrove.
        if b"META-INF/container.xml" in head or b"mimetype" in head:
            return "application/vnd.recordare.musicxml", "mxl"
        return None
    text = head.lstrip()[:2048]
    declares_score = b"score-partwise" in head or b"score-timewise" in head
    if (text.startswith(b"<?xml") or text.startswith(b"<score")) and declares_score:
        return "application/vnd.recordare.musicxml+xml", "musicxml"
    return None


def audio_bit_depth(stream: dict) -> int | None:
    """Use the same stored/raw sample-depth fields for uploads and maintenance."""
    value = stream.get("bits_per_sample") or stream.get("bits_per_raw_sample")
    if value is None:
        return None
    try:
        depth = int(value)
    except (ValueError, TypeError):
        return None
    return depth if 0 < depth <= 64 else None


def probe_bit_depth(path: Path) -> int | None:
    """Read audio metadata only; never decode or rewrite the recording."""
    result = process.run(
        [
            "ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-format_whitelist", FORMATS, "-select_streams", "a:0",
            "-show_entries", "stream=codec_name,bits_per_sample,bits_per_raw_sample",
            "-of", "json", str(path),
        ],
        capture_output=True, text=True, check=False, timeout=60,
    )
    if result.returncode:
        raise ArchiveError("Cannot read audio resolution.")
    try:
        stream = json.loads(result.stdout)["streams"][0]
        if not isinstance(stream, dict):
            raise ValueError
        codec = stream.get("codec_name", "")
        if not isinstance(codec, str):
            raise ValueError
        if not (codec.startswith("pcm_") or codec in {"flac", "alac"}):
            return None
        return audio_bit_depth(stream)
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise ArchiveError("Cannot read audio resolution.") from exc


def inspect(
    path: Path, role: str, *, generated_youtube: bool = False
) -> tuple[str, dict]:
    if generated_youtube and role != "video":
        raise ArchiveError("Profilo generato non valido.")
    if role not in ROLES:
        raise ArchiveError("Ruolo media non valido.")
    if role == "score":
        found = _score_type(path)
        if found is None:
            raise ArchiveError(
                "Servono PDF, MIDI o MusicXML. I formati propri degli editor di "
                "notazione non si conservano: rileggerli richiederebbe quel "
                "programma e quella versione."
            )
        # Nome proprio: `mime` piu' sotto accetta anche None, e assegnarlo qui
        # ne fisserebbe il tipo per tutta la funzione.
        score_mime, score_kind = found
        return score_mime, {
            "format": score_kind,
            "duration": 0.0,
            "audio_streams": 0,
        }
    if role == "document":
        # Un PDF non e' materiale multimediale: ffprobe non lo sa leggere, e
        # farglielo ingoiare per simmetria significherebbe accettare qualsiasi
        # cosa. Il tipo lo dicono i byte iniziali, mai il nome del file.
        with path.open("rb") as handle:
            head = handle.read(len(PDF_MAGIC))
        if head == PDF_MAGIC:
            return "application/pdf", {
                "format": "pdf",
                "duration": 0.0,
                "audio_streams": 0,
            }
    args = ["-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS]
    probe = process.run(
        [
            "ffprobe",
            "-v",
            "error",
            *args,
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    if probe.returncode:
        raise ArchiveError("File non riconosciuto o danneggiato.")
    data = json.loads(probe.stdout)
    streams = data.get("streams", [])
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video"]
    if role in ("video", "canvas"):
        # MP4 cover art is reported as a video stream, not a second movie.
        video = [s for s in video if not s.get("disposition", {}).get("attached_pic")]
    fmt = data.get("format", {}).get("format_name", "").split(",")[0]
    duration = float(data.get("format", {}).get("duration", 0))
    tech = {"format": fmt, "duration": duration, "audio_streams": len(audio)}
    for v in video:
        if v.get("width", 0) * v.get("height", 0) > 40_000_000:
            raise ArchiveError("Immagine/video oltre 40 megapixel.")
    if video:
        tech.update(
            width=video[0]["width"],
            height=video[0]["height"],
            video_codec=video[0]["codec_name"],
        )
    if role in ("master", "stem"):
        if len(audio) != 1 or video or not 0 < duration < 18000:
            raise ArchiveError("Serve un file audio integro, senza video, sotto 5 ore.")
        mime = {
            "wav": "audio/wav",
            "flac": "audio/flac",
            "mp3": "audio/mpeg",
            "mov": "audio/mp4",
            "aiff": "audio/aiff",
            "asf": "audio/x-ms-wma",
        }.get(fmt)
        # bits_per_sample e' 0/assente per i codec dove non si applica (es. mp3);
        # bits_per_raw_sample copre i casi (flac) dove solo quello e' valorizzato.
        tech.update(
            sample_rate=int(audio[0].get("sample_rate", 0)),
            channels=audio[0].get("channels"),
            codec=audio[0].get("codec_name"),
            bit_depth=audio_bit_depth(audio[0]),
        )
    elif role in ("photo", "cover", "document"):
        mime = {"png": "image/png", "mjpeg": "image/jpeg", "webp": "image/webp"}.get(
            video[0].get("codec_name") if len(video) == 1 else ""
        )
        if audio or duration > 0:
            mime = None
        # Una prova di titolarita' si guarda o si stampa: WebP non serve e non
        # e' fra i formati dichiarati accettabili.
        if role == "document" and mime == "image/webp":
            mime = None
    else:
        mime = "video/mp4" if fmt == "mov" and len(video) == 1 else None
        if generated_youtube:
            if (
                not 0 < duration < 18000
                or len(audio) != 1
                or len(video) != 1
                or tech.get("width") != 1920
                or tech.get("height") != 1080
                or tech.get("video_codec") != "h264"
                or audio[0].get("codec_name") != "aac"
                or int(audio[0].get("sample_rate") or 0) != 48000
                or audio[0].get("channels") != 2
                or video[0].get("pix_fmt") != "yuv420p"
            ):
                raise ArchiveError("Profilo video YouTube non valido.")
        elif not 0 < duration <= 120:
            raise ArchiveError("Il video sorgente deve durare al massimo 120 secondi.")
        if role == "canvas":
            # Un file con traccia audio e' accettato: Spotify lo mette in
            # loop mutandolo in riproduzione, non lo rifiuta al caricamento
            # (verificato dall'autore su un Canvas reale caricato con audio).
            # La documentazione ufficiale sconsiglia contenuto vocale per il
            # mancato sincrono con il brano, ma non vieta una traccia audio
            # nel file: https://support.spotify.com/us/artists/article/canvas-guidelines/
            #
            # Durata e altezza fuori soglia non bloccano l'archiviazione:
            # solo il caricamento da web di Spotify for Artists richiede
            # esattamente 3-8s/720-1080px. L'autore ha confermato che un
            # file fuori da questi limiti si carica comunque, dall'app
            # mobile, che lo taglia e adatta lei stessa. Restano bloccanti
            # solo i difetti che nessuna delle due vie puo' correggere:
            # traccia video assente/multipla, proporzioni non 9:16, pixel
            # non quadrati, rotazione nei metadati.
            reasons = []
            warnings = []
            if len(video) != 1:
                reasons.append("serve esattamente una traccia video")
            elif tech["width"] * 16 != tech["height"] * 9:
                reasons.append(f"{tech['width']}x{tech['height']} non è 9:16 (verticale)")
            else:
                if not 3 <= duration <= 8:
                    warnings.append(f"durata {duration:.1f} s (serve 3–8 s)")
                if not 720 <= tech["height"] <= 1080:
                    warnings.append(f"altezza {tech['height']} px (serve 720–1080 px)")
            if video and video[0].get("sample_aspect_ratio", "1:1") not in (
                "1:1",
                "N/A",
            ):
                reasons.append("pixel non quadrati")
            if video and any(
                s.get("rotation", 0) for s in video[0].get("side_data_list", [])
            ):
                reasons.append("rotazione nei metadati")
            if reasons:
                raise ArchiveError("Canvas non valido: " + "; ".join(reasons) + ".")
            if warnings:
                tech["canvas_warning"] = (
                    "; ".join(warnings)
                    + ". Carica questa versione da Spotify for Artists sull'app "
                    "mobile: taglia e adatta lei il video, da web non è possibile."
                )
            tech["profile"] = "spotify-canvas-2026-09-08-v1"
    if not mime:
        raise ArchiveError("Formato reale non ammesso per questo ruolo.")
    decoded = process.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-xerror",
            "-max_alloc",
            "67108864",
            *args,
            "-threads",
            "1",
            "-i",
            str(path),
            "-map",
            "0:a?",
            "-map",
            "0:v?",
            "-threads",
            "1",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=get_settings().sp_render_timeout_sec if generated_youtube else 120,
    )
    if decoded.returncode:
        raise ArchiveError("Decodifica fallita: file incompleto o danneggiato.")
    if role in ("photo", "cover"):
        tech.update(_image_color(path))
    return mime, tech


def capacity(session: Session) -> dict:
    # SUM(bigint) is NUMERIC in Postgres, decoded as Decimal: not JSON-safe
    # for the dossier's `{{ info|tojson }}`, so cast back to int explicitly.
    used = int(
        session.scalar(
            select(func.coalesce(func.sum(TrackMedia.size_bytes), 0)).where(
                TrackMedia.deleted_at.is_(None)
            )
        )
        or 0
    )
    limit = get_settings().sp_track_archive_max_gb * 1024**3
    return {"used": used, "limit": limit, "warning": used >= limit * 0.8}


def store(
    session: Session,
    track_id: int,
    user_id: int,
    role: str,
    stream,
    filename: str,
    source_media_id: int | None = None,
    select_for_delivery: bool = True,
    *,
    generated_youtube: bool = False,
) -> TrackMedia:
    """Caller commits and removes target on rollback. Never alters the source bytes."""
    if generated_youtube and role != "video":
        raise ArchiveError("Profilo generato non valido.")
    if role not in ROLES:
        raise ArchiveError("Ruolo media non valido.")
    settings = get_settings()
    limit = (
        settings.sp_track_master_max_upload_mb
        if role in ("master", "stem") or generated_youtube
        else 100
    ) * 1024**2
    staging = vault.temporary_root() / f"archive-upload-{uuid.uuid4().hex}"
    target = None
    try:
        digest, size = hashlib.sha256(), 0
        with staging.open("xb") as out:
            os.chmod(staging, 0o600)
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ArchiveError("File oltre il limite di upload.")
                digest.update(chunk)
                out.write(chunk)
        mime, technical = inspect(staging, role, generated_youtube=generated_youtube)
        g.vault_lock(session)
        cap = capacity(session)
        if cap["used"] + size > cap["limit"] or shutil.disk_usage(root()).free < size * 2:
            raise ArchiveError("Spazio archivio insufficiente.")
        version = (
            session.scalar(
                select(func.max(TrackMedia.version)).where(
                    TrackMedia.track_id == track_id, TrackMedia.role == role
                )
            )
            or 0
        ) + 1
        target = root() / uuid.uuid4().hex
        with staging.open("rb") as inp, target.open("xb") as out:
            os.chmod(target, 0o600)
            shutil.copyfileobj(inp, out)
            out.flush()
            os.fsync(out.fileno())
        # New photos append to the end of the collection instead of tying at
        # the column default: otherwise every fresh upload sorts ahead of
        # earlier ones the first time someone reorders.
        sort_order = 0
        if role == "photo":
            # `or -1` would misfire here: an existing sort_order of 0 is
            # falsy, so it must be a None check, not a truthiness check.
            current_max = session.scalar(
                select(func.max(TrackMedia.sort_order)).where(
                    TrackMedia.track_id == track_id, TrackMedia.role == "photo"
                )
            )
            sort_order = (current_max if current_max is not None else -1) + 1
        media = TrackMedia(
            track_id=track_id,
            uploader_id=user_id,
            role=role,
            version=version,
            original_filename=Path(filename).name[:512],
            content_type=mime,
            technical=technical,
            size_bytes=size,
            sha256=digest.hexdigest(),
            storage_path=str(target),
            source_media_id=source_media_id,
            sort_order=sort_order,
        )
        session.add(media)
        session.flush()
        if role == "master" and select_for_delivery:
            track = session.get(Track, track_id)
            if track is None:
                raise ArchiveError("Brano inesistente.")
            track.selected_master_media_id = media.id
        session.add(
            AuditEvent(
                kind="archive.uploaded",
                subject=f"media:{media.id}",
                detail=f"user={user_id} role={role} version={version}",
            )
        )
        g.touch(session, track_id)
        return media
    except Exception:
        if target:
            vault.destroy(target)
        raise
    finally:
        vault.destroy(staging)


def dependencies(session: Session, media: TrackMedia) -> dict:
    packages = [
        p.id
        for p in session.scalars(select(DistributionPackage))
        if any(f["media_id"] == media.id for f in p.manifest["files"])
    ]
    jobs = list(
        session.scalars(
            select(GenerationJob.id).where(
                GenerationJob.source_media_id == media.id,
                GenerationJob.state.in_(g.ACTIVE),
            )
        )
    )
    return {
        "packages": packages,
        "jobs": jobs,
        "backup_notice": get_settings().sp_track_archive_backup_notice,
    }


def delete(
    session: Session, media: TrackMedia, user_id: int, *, audio_only: bool = False
) -> None:
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if audio_only and media.role not in {"master", "stem"}:
        raise ArchiveError("Selezionare un file audio.")
    for job in session.scalars(
        select(GenerationJob).where(
            GenerationJob.source_media_id == media.id, GenerationJob.state.in_(g.ACTIVE)
        )
    ):
        g.cancel(session, job)
    for asset in session.scalars(
        select(Asset).where(Asset.derived_from_media_id == media.id)
    ):
        if audio_only and not asset.content_type.startswith("audio/"):
            continue
        vault.destroy(asset.storage_path)
        asset.storage_path, asset.state, asset.purged_at = (
            None,
            AssetState.PURGED,
            g.now(),
        )
    if media.role in {"stem", "master"}:
        # L'anteprima compressa e la copia d'ascolto sono cache del file che
        # sta sparendo: non ha senso tenerle, e nessuno le rigenererebbe piu'.
        from app.services import audio_preview

        audio_preview.forget(media)
    # Metadata is retained; download/package guards fail immediately after deletion.
    if media.storage_path:
        path = Path(media.storage_path).resolve()
        if path.parent != root():
            raise ArchiveError("Percorso archivio non valido.")
        vault.destroy(path)
    media.storage_path, media.deleted_at = None, g.now()
    track = session.get(Track, media.track_id)
    if track and track.selected_master_media_id == media.id:
        track.selected_master_media_id = None
    if track and track.selected_cover_media_id == media.id:
        track.selected_cover_media_id = None
    session.add(
        AuditEvent(
            kind="archive.deleted", subject=f"media:{media.id}", detail=f"user={user_id}"
        )
    )
    g.touch(session, media.track_id)


def select_master(session: Session, media: TrackMedia, user_id: int) -> None:
    """Select one available master for future jobs and distribution packages."""
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "master" or not available(media):
        raise ArchiveError("Selezionare una versione master disponibile.")
    track = session.get(Track, media.track_id)
    if track is None:
        raise ArchiveError("Brano inesistente.")
    # Upload can activate the first file automatically. Only this explicit
    # selection confirms it. Bind the marker to the exact version.
    media.technical = {**media.technical, "confirmed_master_id": media.id}
    track.selected_master_media_id = media.id
    session.add(
        AuditEvent(
            kind="archive.master_selected",
            subject=f"track:{track.id}",
            detail=f"media={media.id} user={user_id}",
        )
    )


def select_cover(session: Session, media: TrackMedia, user_id: int) -> None:
    """Select one available cover for the current release (SIP-0027).

    A newly generated adaptation proposal never becomes "the" cover on its
    own: it stays a version among others until chosen here, exactly like
    `select_master` for the audio master.
    """
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "cover" or not available(media):
        raise ArchiveError("Selezionare una versione copertina disponibile.")
    track = session.get(Track, media.track_id)
    if track is None:
        raise ArchiveError("Brano inesistente.")
    track.selected_cover_media_id = media.id
    session.add(
        AuditEvent(
            kind="archive.cover_selected",
            subject=f"track:{track.id}",
            detail=f"media={media.id} user={user_id}",
        )
    )


def photos_for(session: Session, track_id: int) -> list[TrackMedia]:
    """Every available photo, as a collection: no version supersedes another."""
    return list(
        session.scalars(
            select(TrackMedia)
            .where(
                TrackMedia.track_id == track_id,
                TrackMedia.role == "photo",
                TrackMedia.deleted_at.is_(None),
            )
            .order_by(TrackMedia.sort_order, TrackMedia.id)
        )
    )


def update_photo(
    session: Session,
    media: TrackMedia,
    *,
    photo_role: str | None,
    caption: str | None,
    focal_x: float | None,
    focal_y: float | None,
) -> None:
    if media.role != "photo" or not available(media):
        raise ArchiveError("Selezionare una foto disponibile.")
    if photo_role is not None and photo_role not in PHOTO_ROLES:
        raise ArchiveError("Ruolo foto non valido.")
    for value, name in ((focal_x, "orizzontale"), (focal_y, "verticale")):
        if value is not None and not 0 <= value <= 1:
            raise ArchiveError(f"Punto focale {name} deve essere tra 0 e 1.")
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    media.photo_role = photo_role
    media.caption = caption
    media.focal_x = focal_x
    media.focal_y = focal_y
    g.touch(session, media.track_id)


def reorder_photos(session: Session, track_id: int, ordered_ids: list[int]) -> None:
    g.vault_lock(session)
    current = {m.id: m for m in photos_for(session, track_id)}
    if set(ordered_ids) != set(current):
        raise ArchiveError("L'ordine deve includere esattamente le foto disponibili.")
    for position, media_id in enumerate(ordered_ids):
        current[media_id].sort_order = position
    g.touch(session, track_id)


def open_download(media: TrackMedia):
    """Clean public bytes without changing the immutable canonical archive."""
    from app.services import media_metadata

    try:
        return media_metadata.open_export(media_path(media), media.content_type)
    except media_metadata.MetadataError as exc:
        raise ArchiveError(str(exc)) from exc
