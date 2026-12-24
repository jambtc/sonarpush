"""Permanent, transactional removal of one concluded track."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.models import (
    Asset,
    AuditEvent,
    Campaign,
    CatalogIdentifier,
    ContentDraft,
    DistributionPackage,
    DraftRevision,
    FinalApproval,
    GenerationDelivery,
    GenerationJob,
    MasterLoudnessAnalysis,
    Release,
    ReleaseTrack,
    RightsDocument,
    Track,
    TrackCollection,
    TrackCollectionItem,
    TrackMedia,
)
from app.services import artwork, audio_preview, generation, track_archive, vault


class TrackDeletionError(ValueError):
    pass


@dataclass
class QuarantinedFile:
    original: Path
    quarantined: Path
    size: int


@dataclass
class DeletionPlan:
    files: list[QuarantinedFile]

    @property
    def bytes(self) -> int:
        return sum(item.size for item in self.files)

    def restore(self) -> None:
        for item in reversed(self.files):
            if item.quarantined.exists():
                os.replace(item.quarantined, item.original)

    def destroy(self) -> None:
        for item in self.files:
            vault.destroy(item.quarantined)


def _ids(session: Session, statement) -> list[int]:
    return list(session.scalars(statement))


def _quarantine(paths: list[Path]) -> DeletionPlan:
    moved: list[QuarantinedFile] = []
    try:
        for path in dict.fromkeys(item.resolve() for item in paths):
            if not path.is_file():
                continue
            target = path.with_name(f".{path.name}.delete-{uuid.uuid4().hex}")
            size = path.stat().st_size
            os.replace(path, target)
            moved.append(QuarantinedFile(path, target, size))
    except Exception:
        DeletionPlan(moved).restore()
        raise
    return DeletionPlan(moved)


def prepare(
    session: Session,
    track: Track,
    user_id: int,
    expected_updated_at,
    *,
    typed_consent: bool = False,
) -> DeletionPlan:
    """Quarantine owned files and stage DB removal; caller commits then destroys.

    With ``typed_consent`` (the author typed the confirmation word) an open
    track can be deleted too, and a release shared with other tracks only
    loses this track. Without it the track must be concluded and alone in its
    releases. Active jobs always block the deletion.
    """
    generation.vault_lock(session)
    session.refresh(track, with_for_update=True)
    if track.updated_at != expected_updated_at:
        raise TrackDeletionError("Il brano e' cambiato: ricarica la pagina e riprova.")
    if not track.closed_at and not typed_consent:
        raise TrackDeletionError("Concludere il brano prima di eliminarlo.")

    campaign_ids = _ids(session, select(Campaign.id).where(Campaign.track_id == track.id))
    if campaign_ids and session.scalar(
        select(GenerationJob.id).where(
            GenerationJob.campaign_id.in_(campaign_ids),
            GenerationJob.state.in_(generation.ACTIVE),
        )
    ):
        raise TrackDeletionError(
            "Lavorazioni attive: attendere o annullarle prima di eliminare."
        )

    all_release_ids = _ids(
        session,
        select(ReleaseTrack.release_id).where(ReleaseTrack.track_id == track.id),
    )
    release_ids: list[int] = []
    shared_release_ids: list[int] = []
    for release_id in all_release_ids:
        members = session.scalar(
            select(func.count(ReleaseTrack.id)).where(
                ReleaseTrack.release_id == release_id
            )
        )
        if (members or 0) > 1:
            if not typed_consent:
                raise TrackDeletionError(
                    "Rimuovere prima il brano da album o release con altre tracce."
                )
            shared_release_ids.append(release_id)
        else:
            release_ids.append(release_id)

    media = list(
        session.scalars(select(TrackMedia).where(TrackMedia.track_id == track.id))
    )
    assets = list(session.scalars(select(Asset).where(Asset.track_id == track.id)))
    paths = [Path(item.storage_path) for item in media if item.storage_path]
    paths += [Path(item.storage_path) for item in assets if item.storage_path]
    paths += [
        path
        for item in media
        if item.content_type.startswith("audio/")
        for path in audio_preview.cached_paths(item)
    ]
    paths += [
        artwork.cached_thumbnail_path(Path(item.storage_path))
        for item in media
        if item.storage_path
        and item.content_type.startswith("image/")
        and Path(item.storage_path).is_file()
    ]
    if track.artwork_path:
        legacy = Path(track.artwork_path)
        if legacy.is_file():
            paths.append(artwork.cached_thumbnail_path(legacy))
        paths.append(legacy)
    archive_root = track_archive.root()
    artwork_root = artwork.artwork_root()
    allowed_roots = {
        archive_root,
        vault.vault_root(),
        artwork_root,
        artwork_root / "audio-previews",
        artwork_root / "thumbnails",
    }
    for path in paths:
        resolved = path.resolve()
        if resolved.parent not in allowed_roots:
            raise TrackDeletionError("Percorso file del brano non valido.")

    plan = _quarantine(paths)
    try:
        _stage_database_removal(
            session,
            track,
            user_id,
            campaign_ids,
            release_ids,
            shared_release_ids,
            media,
            assets,
            plan,
        )
    except Exception:
        plan.restore()
        raise
    return plan


def _stage_database_removal(
    session: Session,
    track: Track,
    user_id: int,
    campaign_ids: list[int],
    release_ids: list[int],
    shared_release_ids: list[int],
    media: list[TrackMedia],
    assets: list[Asset],
    plan: DeletionPlan,
) -> None:
    media_ids = [item.id for item in media]
    asset_ids = [item.id for item in assets]
    draft_ids = (
        _ids(
            session,
            select(ContentDraft.id).where(ContentDraft.campaign_id.in_(campaign_ids)),
        )
        if campaign_ids
        else []
    )
    revision_ids = (
        _ids(
            session,
            select(DraftRevision.id).where(DraftRevision.draft_id.in_(draft_ids)),
        )
        if draft_ids
        else []
    )
    job_ids = (
        _ids(
            session,
            select(GenerationJob.id).where(GenerationJob.campaign_id.in_(campaign_ids)),
        )
        if campaign_ids
        else []
    )

    if job_ids:
        session.execute(
            delete(GenerationDelivery).where(GenerationDelivery.job_id.in_(job_ids))
        )
    if revision_ids or asset_ids:
        conditions = []
        if revision_ids:
            conditions.append(FinalApproval.revision_id.in_(revision_ids))
        if asset_ids:
            conditions.append(FinalApproval.asset_id.in_(asset_ids))
        session.execute(delete(FinalApproval).where(or_(*conditions)))
    if campaign_ids:
        session.execute(
            delete(GenerationJob).where(GenerationJob.campaign_id.in_(campaign_ids))
        )
    if revision_ids:
        session.execute(delete(DraftRevision).where(DraftRevision.id.in_(revision_ids)))
    if draft_ids:
        session.execute(delete(ContentDraft).where(ContentDraft.id.in_(draft_ids)))
    if campaign_ids:
        session.execute(delete(Campaign).where(Campaign.id.in_(campaign_ids)))

    session.execute(delete(RightsDocument).where(RightsDocument.track_id == track.id))
    session.execute(
        delete(TrackCollectionItem).where(TrackCollectionItem.track_id == track.id)
    )
    if media_ids:
        session.execute(
            update(TrackCollection)
            .where(TrackCollection.cover_media_id.in_(media_ids))
            .values(cover_media_id=None)
        )
        session.execute(
            update(TrackMedia)
            .where(TrackMedia.source_media_id.in_(media_ids))
            .values(source_media_id=None)
        )
        session.execute(
            update(GenerationJob)
            .where(GenerationJob.source_media_id.in_(media_ids))
            .values(source_media_id=None)
        )
        session.execute(
            update(GenerationJob)
            .where(GenerationJob.output_media_id.in_(media_ids))
            .values(output_media_id=None)
        )
        session.execute(
            update(Asset)
            .where(Asset.derived_from_media_id.in_(media_ids))
            .values(derived_from_media_id=None)
        )
        session.execute(
            delete(MasterLoudnessAnalysis).where(
                MasterLoudnessAnalysis.media_id.in_(media_ids)
            )
        )
    if asset_ids:
        session.execute(
            update(Asset)
            .where(Asset.derived_from_id.in_(asset_ids))
            .values(derived_from_id=None)
        )
        session.execute(
            update(ContentDraft)
            .where(ContentDraft.clip_asset_id.in_(asset_ids))
            .values(clip_asset_id=None)
        )
        session.execute(
            update(GenerationJob)
            .where(GenerationJob.source_id.in_(asset_ids))
            .values(source_id=None)
        )
        session.execute(
            update(GenerationJob)
            .where(GenerationJob.output_id.in_(asset_ids))
            .values(output_id=None)
        )
        session.execute(delete(Asset).where(Asset.id.in_(asset_ids)))

    track.selected_master_media_id = None
    track.selected_cover_media_id = None
    session.flush()
    if media_ids:
        session.execute(delete(TrackMedia).where(TrackMedia.id.in_(media_ids)))
    session.execute(
        delete(CatalogIdentifier).where(CatalogIdentifier.track_id == track.id)
    )
    for release_id in release_ids:
        session.execute(
            delete(DistributionPackage).where(
                DistributionPackage.release_id == release_id
            )
        )
        session.execute(
            delete(CatalogIdentifier).where(CatalogIdentifier.release_id == release_id)
        )
        session.execute(delete(ReleaseTrack).where(ReleaseTrack.release_id == release_id))
        session.execute(delete(Release).where(Release.id == release_id))

    if shared_release_ids:
        # Other tracks keep the release: only this track's link goes away.
        session.execute(
            delete(ReleaseTrack).where(
                ReleaseTrack.track_id == track.id,
                ReleaseTrack.release_id.in_(shared_release_ids),
            )
        )

    track_id = track.id
    title = track.title
    session.delete(track)
    session.add(
        AuditEvent(
            kind="track.deleted",
            subject=f"track:{track_id}",
            detail=(
                f"user={user_id} title={title!r} "
                f"files={len(plan.files)} bytes={plan.bytes}"
            ),
        )
    )
    session.flush()
