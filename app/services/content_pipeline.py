"""Pipeline di generazione contenuti (SIP-0008).

Sta qui e non nei task perche' la logica deve essere testabile senza Celery e
riusabile da una futura rotta sincrona.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from app.agents import content as content_agent
from app.config import get_settings
from app.models import (
    Asset,
    AssetKind,
    AssetState,
    AuditEvent,
    Campaign,
    ContentDraft,
    TrackMedia,
)
from app.services import spotify

log = logging.getLogger(__name__)


class PipelineError(RuntimeError):
    pass


def generate_drafts(
    session: Session, campaign_id: int, snapshot: dict | None = None
) -> list[ContentDraft]:
    """Crea i draft per ogni piattaforma configurata.

    I draft nascono non approvati: nessun contenuto viene pubblicato senza
    revisione esplicita (SIP-0012).
    """
    campaign = session.get(Campaign, campaign_id)
    if campaign is None:
        raise PipelineError(f"campagna {campaign_id} inesistente")

    track = campaign.track
    # Ordine di preferenza per la call to action: smart link del brano, smart
    # link globale, link Spotify. L'ultimo c'e' quasi sempre e vale piu' di
    # una caption senza dove andare ad ascoltare.
    smartlink = (
        track.smartlink_url
        or get_settings().sp_smartlink_url
        or spotify.public_url(track.spotify_ref_id, track.spotify_ref_type)
        or None
    )

    if snapshot is not None:
        smartlink = snapshot["smartlink"] or spotify.public_url(
            snapshot["spotify_id"], snapshot["spotify_type"]
        )
    created: list[ContentDraft] = []
    # Un testo per brano, senza destinazione (SIP-0008, revisione 2026-09-21).
    # I testi archiviati prima conservano la loro: quando sono stati prodotti
    # ce l'avevano davvero.
    result = content_agent.generate(
        title=track.title if snapshot is None else snapshot["title"],
        brief=campaign.brief if snapshot is None else snapshot["brief"],
        smartlink=smartlink,
        variants=snapshot["variants"] if snapshot else None,
        language=snapshot["language"] if snapshot else None,
    )
    for idea in result.ideas:
        draft = ContentDraft(
            campaign_id=campaign.id,
            platform=None,
            hook=idea.hook,
            caption=idea.caption,
            hashtags=idea.hashtags,
            generated_by=result.source,
            approved=False,
        )
        session.add(draft)
        created.append(draft)

    session.flush()
    session.add(
        AuditEvent(
            kind="content.generated",
            subject=f"campaign:{campaign.id}",
            detail=f"drafts={len(created)}",
        )
    )
    return created


def _register_derived(
    session: Session, path: Path, source: Asset | TrackMedia, filename: str
) -> Asset:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)

    asset = Asset(
        track_id=source.track_id,
        original_filename=filename,
        content_type="video/mp4",
        size_bytes=path.stat().st_size,
        sha256=digest.hexdigest(),
        storage_path=str(path),
        kind=AssetKind.DERIVED,
        derived_from_id=source.id if isinstance(source, Asset) else None,
        derived_from_media_id=source.id if isinstance(source, TrackMedia) else None,
        state=AssetState.UPLOADED,
        expires_at=datetime.now(UTC) + timedelta(hours=get_settings().sp_vault_ttl_hours),
    )
    session.add(asset)
    session.flush()
    return asset
