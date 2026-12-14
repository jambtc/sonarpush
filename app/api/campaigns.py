"""Brani, campagne e draft (SIP-0008).

Superficie minima per pilotare la pipeline. Le pagine complete sono SIP-0014.
"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.api.deps import require_csrf, require_user
from app.db import get_session
from app.models import (
    AuditEvent,
    Campaign,
    GenerationJob,
    HookPosition,
    Track,
    TrackMedia,
)
from app.services import artwork, generation, media_metadata, spotify
from app.workers.tasks import dispatch_generation

router = APIRouter(
    prefix="/api",
    tags=["campaigns"],
    dependencies=[Depends(require_user)],
)


class TrackIn(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    # Accetta il link copiato da Spotify (traccia o album, anche con prefisso
    # di lingua e query string), l'URI `spotify:...` o l'id nudo.
    spotify_url: str | None = Field(default=None, max_length=512)
    # Facoltativo: la dashboard non lo chiede piu'. Senza, la call to action
    # usa il link Spotify.
    smartlink_url: str | None = Field(default=None, max_length=512)
    notes: str | None = None


class TrackPatch(BaseModel):
    """Aggiornamento parziale: tutto opzionale, niente default applicati.

    I campi non presenti nel corpo restano invariati — vedi `exclude_unset`
    in `update_track`.
    """

    title: str | None = Field(default=None, min_length=1, max_length=255)
    spotify_url: str | None = Field(default=None, max_length=512)
    smartlink_url: str | None = Field(default=None, max_length=512)
    notes: str | None = None


class CampaignIn(BaseModel):
    track_id: int
    name: str = Field(min_length=1, max_length=255)
    brief: str | None = None


class ClipIn(BaseModel):
    source_asset_id: int | None = Field(default=None, ge=1)
    source_media_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def one_source(self):
        if (self.source_asset_id is None) == (self.source_media_id is None):
            raise ValueError("Selezionare esattamente una sorgente")
        return self


class DraftPatch(BaseModel):
    """Correzione dei testi generati. Aggiornamento parziale, come TrackPatch."""

    hook: str | None = None
    caption: str | None = None
    hashtags: str | None = None
    hook_position: HookPosition = HookPosition.TOP


def _track_payload(track: Track) -> dict[str, object]:
    return {
        "id": track.id,
        "title": track.title,
        "spotify_ref_id": track.spotify_ref_id,
        "spotify_ref_type": track.spotify_ref_type,
        "spotify_url": spotify.public_url(track.spotify_ref_id, track.spotify_ref_type),
        "smartlink_url": track.smartlink_url,
        "has_artwork": track.artwork_path is not None,
    }


@router.post("/tracks", dependencies=[Depends(require_csrf)])
def create_track(
    payload: TrackIn, session: Session = Depends(get_session)
) -> dict[str, object]:
    data = payload.model_dump()
    raw_link = data.pop("spotify_url")

    ref = spotify.extract_ref(raw_link)
    if raw_link and ref is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "link Spotify non riconosciuto: serve un link a un brano o a un "
            "album/singolo",
        )

    track = Track(
        **data,
        spotify_ref_id=ref.ref_id if ref else None,
        spotify_ref_type=ref.ref_type if ref else None,
    )
    session.add(track)
    session.commit()
    return _track_payload(track)


@router.patch("/tracks/{track_id}", dependencies=[Depends(require_csrf)])
def update_track(
    track_id: int, payload: TrackPatch, session: Session = Depends(get_session)
) -> dict[str, object]:
    """Correzione dei dati del brano.

    Serve piu' di quanto sembri: un refuso nel titolo finisce in ogni hook e
    in ogni caption gia' generata, e senza questa rotta l'unico rimedio era
    ricominciare da capo.

    Aggiornamento parziale vero: i campi assenti dal corpo restano invariati.
    Sovrascriverli con i default azzererebbe il link Spotify di chi ha voluto
    correggere solo il titolo.
    """
    track = session.get(Track, track_id)
    if track is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "brano inesistente")

    data = payload.model_dump(exclude_unset=True)

    if "spotify_url" in data:
        raw_link = data.pop("spotify_url")
        ref = spotify.extract_ref(raw_link)
        if raw_link and ref is None:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "link Spotify non riconosciuto: serve un link a un brano o a "
                "un album/singolo",
            )
        # `spotify_url: null` esplicito significa "togli il link": e' diverso
        # da non averlo nominato affatto.
        track.spotify_ref_id = ref.ref_id if ref else None
        track.spotify_ref_type = ref.ref_type if ref else None

    for field, value in data.items():
        setattr(track, field, value)

    session.add(
        AuditEvent(kind="track.updated", subject=f"track:{track_id}", detail=track.title)
    )
    session.commit()
    return _track_payload(track)


@router.get("/tracks")
def list_tracks(session: Session = Depends(get_session)) -> list[dict[str, object]]:
    return [
        _track_payload(track)
        for track in session.query(Track).order_by(Track.created_at.desc()).all()
    ]


@router.post("/tracks/{track_id}/artwork", dependencies=[Depends(require_csrf)])
def upload_artwork(
    track_id: int,
    file: UploadFile = File(...),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    """Copertina del brano, usata come sfondo delle clip (SIP-0008)."""
    track = session.get(Track, track_id)
    if track is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "brano inesistente")

    try:
        stored = artwork.store(file.file, file.content_type or "")
    except artwork.ArtworkError as exc:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, str(exc)) from exc

    previous = track.artwork_path
    track.artwork_path = str(stored.path)
    session.add(
        AuditEvent(
            kind="artwork.uploaded",
            subject=f"track:{track_id}",
            detail=f"{stored.size_bytes}B",
        )
    )
    session.commit()

    # Solo dopo il commit: se la transazione fallisse, la vecchia copertina
    # sarebbe gia' sparita e la riga punterebbe ancora a lei.
    if previous and previous != str(stored.path):
        artwork.remove(previous)

    return _track_payload(track)


@router.get("/tracks/{track_id}/artwork", response_model=None)
def get_artwork(
    track_id: int,
    thumbnail: bool = False,
    session: Session = Depends(get_session),
) -> StreamingResponse:
    """Serve la copertina, per la miniatura in dashboard.

    Nessuna restrizione come sul vault: e' materiale gia' pubblico sugli
    store, non un master inedito.
    """
    track = session.get(Track, track_id)
    if track is None or generation.track_cover(track) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "copertina assente")

    cover_path = generation.track_cover(track)
    assert cover_path is not None
    path = Path(cover_path)
    if not path.exists():
        raise HTTPException(status.HTTP_410_GONE, "copertina non piu' sul disco")
    if thumbnail:
        try:
            path = artwork.thumbnail(path)
        except artwork.ArtworkError as exc:
            raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, str(exc)) from exc
    try:
        stream = media_metadata.open_export(path, _media_type(path))
    except media_metadata.MetadataError as exc:
        raise HTTPException(409, str(exc)) from exc

    def chunks():
        try:
            while block := stream.read(1024 * 1024):
                yield block
        finally:
            stream.close()

    return StreamingResponse(
        chunks(),
        media_type=_media_type(path),
        headers={"Cache-Control": "private, no-store"},
        background=BackgroundTask(stream.close),
    )


def _media_type(path: Path) -> str:
    return {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(path.suffix.lower(), "application/octet-stream")


def kick_dispatcher() -> None:
    # Beat retries durable outbox delivery; the accepted request is not lost.
    with suppress(Exception):
        dispatch_generation.apply_async(retry=False)


class FinalApprovalIn(BaseModel):
    revision: int = Field(ge=1)
    asset_id: int = Field(ge=1)


@router.post("/generation-jobs/{job_id}/cancel", dependencies=[Depends(require_csrf)])
def cancel_generation(job_id: int, session: Session = Depends(get_session)) -> dict:
    job = session.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "lavorazione inesistente")
    generation.cancel(session, job)
    session.commit()
    kick_dispatcher()
    return generation.job_payload(job)


@router.post("/generation-jobs/{job_id}/retry", dependencies=[Depends(require_csrf)])
def retry_generation(job_id: int, session: Session = Depends(get_session)) -> dict:
    """Riaccoda una lavorazione fallita, con i dati con cui era stata chiesta.

    Ogni tipo ha il proprio accodamento e i propri argomenti: la prima stesura
    li ignorava e chiamava sempre quello dei testi, quindi ripetere uno stem o
    un export MP3 sollevava un errore invece di rifarli. Restava anche un ramo
    per i Canvas, il cui servizio non esiste piu' da SIP-0042.
    """
    job = session.get(GenerationJob, job_id)
    if job is None:
        raise HTTPException(404, "lavorazione inesistente")

    media = session.get(TrackMedia, job.source_media_id) if job.source_media_id else None
    payload = job.payload or {}
    user_id = payload.get("uploader_id")

    def on_media(call, *extra):
        from app.services import track_archive

        if media is None or user_id is None:
            raise HTTPException(409, "Sorgente della lavorazione non disponibile.")
        try:
            return call(session, media, user_id, *extra)
        except track_archive.ArchiveError as exc:
            raise HTTPException(409, str(exc)) from exc

    from app.services import (
        cover_adapt,
        eq_mastering,
        loudness,
        mp3_export,
        stem_backing_jobs,
        stem_midi,
        stems,
    )

    try:
        if job.kind == "loudness":
            new = on_media(loudness.enqueue_analysis)
        elif job.kind == "normalize":
            new = on_media(loudness.enqueue_normalization)
        elif job.kind == "remaster_24bit":
            new = on_media(loudness.enqueue_remaster_container)
        elif job.kind == "stems":
            new = on_media(stems.enqueue)
        elif job.kind == "cover_adapt":
            new = on_media(cover_adapt.enqueue, payload.get("recipe"))
        elif job.kind == "eq_master":
            new = on_media(eq_mastering.enqueue, payload.get("gains") or {})
        elif job.kind == "stem_backing":
            if media is None or user_id is None:
                raise HTTPException(409, "Sorgente della lavorazione non disponibile.")
            new = stem_backing_jobs.enqueue(
                session,
                media.track_id,
                payload["run_id"],
                payload["target"],
                user_id,
                payload.get("bits", 24),
                payload.get("speed_percent", 100),
            )
        elif job.kind == "stem_midi":
            new = on_media(stem_midi.enqueue)
        elif job.kind == "keyboard_export":
            new = on_media(mp3_export.enqueue_keyboard)
        elif job.kind == "mp3_export":
            new = on_media(mp3_export.enqueue, payload.get("release_id"))
        elif job.kind == "copy":
            campaign = session.get(Campaign, job.campaign_id)
            assert campaign is not None
            new = generation.enqueue(session, campaign)
        else:
            # La masterizzazione su riferimento nasce da un file caricato in
            # quel momento: senza quel file non c'e' niente da ripetere, e
            # fingere il contrario produrrebbe un master diverso.
            raise HTTPException(
                409, "Questa lavorazione va richiesta di nuovo dalla sua sezione."
            )
    except (generation.GenerationError, stem_backing_jobs.BackingError) as exc:
        raise HTTPException(409, str(exc)) from exc

    session.commit()
    kick_dispatcher()
    return generation.job_payload(new)
