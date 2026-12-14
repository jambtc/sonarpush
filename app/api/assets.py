"""Upload, esportazione e distruzione degli asset (SIP-0005).

Un master caricato non esce mai dal sistema: entra, viene consumato dai job e
sparisce. Le clip promozionali generate (`kind = derived`) sono un'altra cosa —
nascono per essere pubblicate — e possono essere esportate con audit finche' i
connettori di SIP-0009 non esistono.
"""

from __future__ import annotations

import os
import re
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.api.deps import require_csrf, require_user
from app.db import get_session
from app.models import Asset, AssetKind, AssetState, AuditEvent, GenerationJob, Track
from app.services import generation, media_metadata, mp3_export, vault
from app.workers.tasks import purge_asset

router = APIRouter(
    prefix="/api/assets",
    tags=["assets"],
    dependencies=[Depends(require_user)],
)

ALLOWED_TYPES = {
    "audio/mpeg",
    "audio/wav",
    "audio/x-wav",
    "audio/flac",
    "audio/mp4",
    "video/mp4",
    "video/quicktime",
}


@router.post("", dependencies=[Depends(require_csrf)])
def upload_asset(
    file: UploadFile = File(...),
    track_id: int | None = Form(default=None),
    session: Session = Depends(get_session),
) -> dict[str, object]:
    if file.content_type not in ALLOWED_TYPES:
        raise HTTPException(415, f"content type non ammesso: {file.content_type}")

    try:
        stored = vault.store(file.file, file.filename or "upload")
    except vault.VaultError as exc:
        raise HTTPException(413, str(exc)) from exc

    asset = Asset(
        track_id=track_id,
        original_filename=file.filename or "upload",
        content_type=file.content_type,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        storage_path=str(stored.path),
        state=AssetState.UPLOADED,
        expires_at=stored.expires_at,
    )
    session.add(asset)
    session.flush()
    session.add(
        AuditEvent(
            kind="asset.uploaded",
            subject=f"asset:{asset.id}",
            detail=f"{asset.original_filename} {asset.size_bytes}B",
        )
    )
    session.commit()

    return {
        "id": asset.id,
        "sha256": asset.sha256,
        "size_bytes": asset.size_bytes,
        "state": asset.state.value,
        "expires_at": asset.expires_at.isoformat(),
    }


@router.get("/{asset_id}")
def get_asset(
    asset_id: int, session: Session = Depends(get_session)
) -> dict[str, object]:
    """Metadati e stato. Mai il contenuto."""
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "asset inesistente")

    return {
        "id": asset.id,
        "original_filename": asset.original_filename,
        "sha256": asset.sha256,
        "size_bytes": asset.size_bytes,
        "kind": asset.kind.value,
        "state": asset.state.value,
        "expires_at": asset.expires_at.isoformat(),
        "purged_at": asset.purged_at.isoformat() if asset.purged_at else None,
    }


@router.get("/{asset_id}/preview", response_model=None)
@router.get("/{asset_id}/export", response_model=None)
def export_asset(
    asset_id: int, request: Request, session: Session = Depends(get_session)
) -> StreamingResponse:
    """Scarica una clip promozionale generata.

    Ammesso solo su `kind = derived`. Un master caricato non e' scaricabile:
    esporlo renderebbe decorativo tutto il modello effimero, perche'
    basterebbe riprenderselo prima della scadenza.
    """
    generation.vault_lock(session)
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "asset inesistente")

    if asset.kind is not AssetKind.DERIVED:
        raise HTTPException(403, "esportabili solo i derivati, non i file caricati")
    if not generation.available(asset):
        raise HTTPException(410, "asset scaduto, eliminato o non disponibile")
    session.refresh(asset)
    if not generation.available(asset):
        raise HTTPException(410, "asset non disponibile")
    assert asset.storage_path is not None
    try:
        # Ownership passes to streaming finally and BackgroundTask.
        job = session.scalar(
            select(GenerationJob).where(
                GenerationJob.output_id == asset.id, GenerationJob.kind == "mp3_export"
            )
        )
        tags = None
        if job is not None:
            tags = {
                **job.payload.get("tags", {}),
                "date": job.payload.get("tags", {}).get("year"),
            }
        handle = media_metadata.open_export(
            Path(asset.storage_path), asset.content_type, tags
        )
    except FileNotFoundError as exc:
        raise HTTPException(410, "asset non disponibile") from exc
    except media_metadata.MetadataError as exc:
        raise HTTPException(409, str(exc)) from exc
    preview = request.url.path.endswith("/preview")
    size = os.fstat(handle.fileno()).st_size
    start, end = 0, size - 1
    status_code = 200
    raw_range = request.headers.get("range")
    if raw_range:
        match = (
            re.fullmatch(r"bytes=(\d*)-(\d*)", raw_range)
            if len(raw_range) < 100
            else None
        )
        if not match or not any(match.groups()):
            handle.close()
            raise HTTPException(
                416, "intervallo non valido", headers={"Content-Range": f"bytes */{size}"}
            )
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        else:
            start = max(0, size - int(last))
        if start > end or start >= size:
            handle.close()
            raise HTTPException(
                416, "intervallo non valido", headers={"Content-Range": f"bytes */{size}"}
            )
        status_code = 206
    try:
        session.add(
            AuditEvent(
                kind="asset.previewed" if preview else "asset.exported",
                subject=f"asset:{asset_id}",
                detail=asset.original_filename,
            )
        )
        session.commit()
    except Exception:
        handle.close()
        raise
    bind = session.get_bind()
    headers = {"Cache-Control": "private, no-store", "Accept-Ranges": "bytes"}
    if status_code == 206:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    if not preview:
        track = session.get(Track, asset.track_id)
        prefix = (
            Path(mp3_export.safe_filename("", track.title)).stem if track else "brano"
        )
        filename = asset.original_filename
        if prefix.casefold() not in filename.casefold():
            filename = f"{prefix}-{filename}"
        headers["Content-Disposition"] = "attachment; filename*=UTF-8''" + quote(
            filename, safe=""
        )

    def chunks():
        try:
            handle.seek(start)
            remaining, next_check = end - start + 1, 0.0
            with Session(bind=bind) as reader:
                current = reader.get(Asset, asset_id)
                while remaining > 0:
                    if current is None or current.expires_at <= generation.now():
                        break
                    if time.monotonic() >= next_check:
                        reader.refresh(current)
                        if not generation.available(current):
                            break
                        next_check = time.monotonic() + 0.5
                    block = handle.read(min(65536, remaining))
                    if not block:
                        break
                    remaining -= len(block)
                    yield block
        finally:
            handle.close()

    return StreamingResponse(
        chunks(),
        media_type=asset.content_type,
        status_code=status_code,
        headers=headers,
        background=BackgroundTask(handle.close),
    )


@router.delete("/{asset_id}", dependencies=[Depends(require_csrf)])
def destroy_asset(
    asset_id: int, session: Session = Depends(get_session)
) -> dict[str, object]:
    """Distruzione immediata su richiesta, senza aspettare TTL o job."""
    asset = session.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "asset inesistente")

    generation.vault_lock(session)
    session.refresh(asset)
    asset.expires_at = generation.now()
    session.commit()
    with suppress(Exception):
        purge_asset.apply_async(args=[asset_id, "manual"], retry=False)
    return {"id": asset_id, "queued": True}
