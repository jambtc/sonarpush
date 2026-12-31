"""Modello di dominio (SIP-0004).

Nota sugli asset: la riga `Asset` sopravvive alla distruzione del file. Serve
l'audit trail — quando e' stato caricato, quali job lo hanno usato, quando e'
stato distrutto — senza tenere il contenuto. Dopo lo shred `storage_path` e'
NULL e `purged_at` e' valorizzato.
"""

from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


class AssetKind(str, enum.Enum):
    """Distingue il master caricato dal materiale promozionale generato.

    Il vincolo di SIP-0005 vale sul sorgente: un master inedito non esce mai
    dal sistema. Una clip promozionale e' nata per essere pubblicata, quindi
    puo' essere esportata (con audit) finche' i connettori non esistono.
    """

    SOURCE = "source"
    DERIVED = "derived"


class AssetState(str, enum.Enum):
    UPLOADED = "uploaded"
    PROCESSING = "processing"
    CONSUMED = "consumed"
    PURGED = "purged"
    FAILED = "failed"


class JobState(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


class HookPosition(str, enum.Enum):
    """Dove sta l'hook rispetto alla waveform.

    Su una copertina con un volto, il testo in alto lo copre quasi sempre:
    serve poterlo spostare sotto senza cambiare la configurazione globale.
    """

    TOP = "top"
    BOTTOM = "bottom"


class Platform(str, enum.Enum):
    YOUTUBE = "youtube"
    TIKTOK = "tiktok"
    INSTAGRAM = "instagram"
    FACEBOOK = "facebook"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ArtistProfile(Base):
    """Reusable artist identity and official store profiles."""

    __tablename__ = "artist_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    existing_on_stores: Mapped[bool | None] = mapped_column(nullable=True)
    links: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    notes: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Track(Base):
    """Una registrazione, dalla bozza alla promozione dopo la distribuzione."""

    __tablename__ = "tracks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    # Un singolo e' un album con una traccia sola: il riferimento Spotify puo'
    # essere dell'uno o dell'altro tipo, e la Web API ha endpoint distinti.
    spotify_ref_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    spotify_ref_type: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Smart link DistroKid: facoltativo, non piu' richiesto dalla dashboard.
    # Se assente, la call to action usa il link Spotify.
    smartlink_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # Copertina: percorso su volume persistente, non nel vault. E' materiale
    # gia' pubblico e non ha motivo di scadere ogni 24 ore.
    artwork_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    release_date: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    catalog: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    # Profilo di mastering scelto dall'autore (SIP-0104): un riferimento
    # artistico, distinto da quello di piattaforma della normalizzazione.
    mastering_profile: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # Latest generated explanation per ordered version pair and profile.
    comparison_explanations: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    music_style_analysis: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    music_style_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    music_style_lyrics: Mapped[str | None] = mapped_column(Text, nullable=True)
    music_style_generated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    music_style_modified_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Concorrenza ottimistica per il salvataggio del catalogo (SIP-0026): il
    # client deve dichiarare la revisione attesa, cosi' un salvataggio non
    # sovrascrive alla cieca modifiche piu' recenti fatte da un'altra scheda
    # o sessione. Incrementata solo da update_catalog.
    catalog_revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    artist_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("artist_profiles.id", ondelete="SET NULL"), nullable=True, index=True
    )

    # Versione master scelta esplicitamente per nuove lavorazioni e pacchetti.
    # Una normalizzazione crea una nuova TrackMedia ma non cambia questa scelta.
    selected_master_media_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "track_media.id",
            ondelete="SET NULL",
            name="tracks_selected_master_media_fk",
            use_alter=True,
        ),
        nullable=True,
    )

    # Copertina scelta esplicitamente per la release corrente (SIP-0027): una
    # proposta di adattamento 3000x3000 crea una nuova versione ma non diventa
    # "la" copertina finche' l'autore non la sceglie qui.
    selected_cover_media_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "track_media.id",
            ondelete="SET NULL",
            name="tracks_selected_cover_media_fk",
            use_alter=True,
        ),
        nullable=True,
    )

    # Lavorazione distinta dallo stato distribuzione (SIP-0023): un brano
    # pubblicato puo' restare aperto per codici, Canvas o promozione mancanti.
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, index=True
    )
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    close_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Toccato esplicitamente dalle mutazioni di catalogo/archivio/distribuzione
    # (services.generation.touch), non solo dall'ORM sulla riga tracks.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        index=True,
    )

    campaigns: Mapped[list[Campaign]] = relationship(back_populates="track")


class Asset(Base):
    __tablename__ = "assets"
    derived_from_media_id: Mapped[int | None] = mapped_column(
        ForeignKey("track_media.id")
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True
    )
    original_filename: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[AssetKind] = mapped_column(
        Enum(AssetKind, native_enum=False), default=AssetKind.SOURCE, index=True
    )
    # Valorizzato sui derivati: la clip che nasce da un master.
    derived_from_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )

    # NULL dopo lo shred: l'unica prova che il file e' esistito resta il digest.
    storage_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)

    state: Mapped[AssetState] = mapped_column(
        Enum(AssetState, native_enum=False), default=AssetState.UPLOADED, index=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Campaign(Base):
    __tablename__ = "campaigns"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(255))
    brief: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[JobState] = mapped_column(
        Enum(JobState, native_enum=False), default=JobState.PENDING, index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    track: Mapped[Track] = relationship(back_populates="campaigns")
    drafts: Mapped[list[ContentDraft]] = relationship(back_populates="campaign")


class ContentDraft(Base):
    """Output di un agente di generazione: hook, caption, hashtag, script."""

    __tablename__ = "content_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        ForeignKey("campaigns.id", ondelete="CASCADE")
    )
    # Facoltativa da SIP-0008 (2026-09-21): un testo che vale ovunque non ha
    # una destinazione, e scriverne una falsa sarebbe un dato che mente.
    platform: Mapped[Platform | None] = mapped_column(
        Enum(Platform, native_enum=False), nullable=True
    )
    hook: Mapped[str | None] = mapped_column(Text, nullable=True)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    hashtags: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_by: Mapped[str] = mapped_column(String(64), default="template")
    hook_position: Mapped[HookPosition] = mapped_column(
        Enum(HookPosition, native_enum=False), default=HookPosition.TOP
    )
    # Clip renderizzata con questo hook. NULL finche' non e' stata generata,
    # e di nuovo NULL dopo che l'asset e' stato purgato.
    clip_asset_id: Mapped[int | None] = mapped_column(
        ForeignKey("assets.id", ondelete="SET NULL"), nullable=True
    )
    # Stato del rendering, distinto da `clip_asset_id`: senza, un rendering
    # fallito e uno mai avviato sono indistinguibili, e la UI resterebbe in
    # attesa per sempre.
    clip_state: Mapped[JobState | None] = mapped_column(
        Enum(JobState, native_enum=False), nullable=True
    )
    clip_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Hook effettivamente impresso nella clip. Se diverge da `hook`, il video
    # mostra ancora il testo vecchio: e' l'unico modo per accorgersene, perche'
    # l'hook e' bruciato nei pixel e non e' modificabile a posteriori.
    clip_hook: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Anche la posizione e' impressa nei pixel: va confrontata come il testo.
    clip_hook_position: Mapped[HookPosition | None] = mapped_column(
        Enum(HookPosition, native_enum=False), nullable=True
    )

    revision: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    clip_recipe_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    clip_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    clip_asset: Mapped[Asset | None] = relationship(foreign_keys=[clip_asset_id])
    approved: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="drafts")


# PublishJob, Curator e OutreachMessage vivevano qui. Rimossi il 2026-09-17
# con la chiusura di SIP-0009 (pubblicazione automatica abbandonata, vedi
# SIP-0037), SIP-0010 e SIP-0011: nessun codice li creava piu' e le tabelle
# erano vuote.


class AuditEvent(Base):
    """Traccia append-only delle azioni sensibili (SIP-0015)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(255))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )


class BusinessParty(Base):
    """Un soggetto con cui si lavora: etichetta, distributore, ente (SIP-0059).

    Uno solo, con piu' ruoli, invece di tre tabelle: DistroKid e' etichetta e
    distributore insieme, e due righe vorrebbero dire due indirizzi e due note
    da tenere allineati a mano.
    """

    __tablename__ = "business_parties"
    __table_args__ = (UniqueConstraint("name_key", name="uq_business_party_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    name_key: Mapped[str] = mapped_column(String(255), index=True)
    is_label: Mapped[bool] = mapped_column(default=False)
    is_distributor: Mapped[bool] = mapped_column(default=False)
    is_collecting: Mapped[bool] = mapped_column(default=False)
    website: Mapped[str] = mapped_column(String(512), default="", server_default="")
    notes: Mapped[str] = mapped_column(String(1000), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class EqPreset(Base):
    """Una regolazione salvata dall'autore (SIP-0050).

    Solo personali: i preset di sistema sono stati tolti da SIP-0044 perche'
    proponevano una curva senza dire perche'. Questo e' il contrario — la
    regolazione che l'autore ha trovato lavorando, da riapplicare a una
    versione successiva dello stesso brano.
    """

    __tablename__ = "eq_presets"
    __table_args__ = (UniqueConstraint("owner_id", "name", name="uq_eq_preset_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    gains: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DraftRevision(Base):
    """Immutable copy snapshot; never updated after insertion."""

    __tablename__ = "draft_revisions"
    __table_args__ = (UniqueConstraint("draft_id", "number"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    draft_id: Mapped[int] = mapped_column(ForeignKey("content_drafts.id"))
    number: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class FinalApproval(Base):
    __tablename__ = "final_approvals"
    __table_args__ = (UniqueConstraint("revision_id", "asset_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    revision_id: Mapped[int] = mapped_column(ForeignKey("draft_revisions.id"))
    asset_id: Mapped[int] = mapped_column(ForeignKey("assets.id"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class GenerationJob(Base):
    __tablename__ = "generation_jobs"
    __table_args__ = (
        CheckConstraint(
            "source_id IS NULL OR source_media_id IS NULL",
            name="generation_input_exclusive",
        ),
    )
    source_media_id: Mapped[int | None] = mapped_column(ForeignKey("track_media.id"))
    output_media_id: Mapped[int | None] = mapped_column(ForeignKey("track_media.id"))
    id: Mapped[int] = mapped_column(primary_key=True)
    campaign_id: Mapped[int] = mapped_column(ForeignKey("campaigns.id"), index=True)
    draft_id: Mapped[int | None] = mapped_column(ForeignKey("content_drafts.id"))
    revision_id: Mapped[int | None] = mapped_column(ForeignKey("draft_revisions.id"))
    source_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"))
    output_id: Mapped[int | None] = mapped_column(ForeignKey("assets.id"))
    kind: Mapped[str] = mapped_column(String(16))
    key: Mapped[str] = mapped_column(String(64), unique=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    state: Mapped[str] = mapped_column(String(24), default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(64), default="In coda")
    payload: Mapped[dict] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    token: Mapped[str | None] = mapped_column(String(64))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class GenerationDelivery(Base):
    """Transactional outbox, one delivery per persisted attempt."""

    __tablename__ = "generation_deliveries"
    __table_args__ = (UniqueConstraint("job_id", "attempt"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    job_id: Mapped[int] = mapped_column(ForeignKey("generation_jobs.id"))
    attempt: Mapped[int] = mapped_column(Integer)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AudioAnalysis(Base):
    __tablename__ = "audio_analyses"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class Release(Base):
    __tablename__ = "releases"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(16), default="single")
    data: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(24), default="draft")
    state_source: Mapped[str] = mapped_column(String(32), default="manual")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ReleaseTrack(Base):
    __tablename__ = "release_tracks"
    __table_args__ = (
        UniqueConstraint("release_id", "disc", "position"),
        UniqueConstraint("release_id", "track_id"),
        CheckConstraint("disc > 0 AND position > 0", name="release_track_order"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("releases.id"))
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"))
    disc: Mapped[int] = mapped_column(Integer, default=1)
    position: Mapped[int] = mapped_column(Integer)


class TrackCollection(Base):
    """Internal ordered playlist; unlike Release it is never distributed."""

    __tablename__ = "track_collections"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(255))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    cover_media_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "track_media.id",
            ondelete="SET NULL",
            use_alter=True,
            name="track_collections_cover_media_id_fkey",
        ),
        nullable=True,
    )
    revision: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class TrackCollectionItem(Base):
    __tablename__ = "track_collection_items"
    __table_args__ = (
        UniqueConstraint("collection_id", "position"),
        UniqueConstraint("collection_id", "track_id"),
        CheckConstraint("position > 0", name="track_collection_item_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(
        ForeignKey("track_collections.id", ondelete="CASCADE"), index=True
    )
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), index=True)
    position: Mapped[int] = mapped_column(Integer)


class TrackMedia(Base):
    __tablename__ = "track_media"
    __table_args__ = (UniqueConstraint("track_id", "role", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(ForeignKey("tracks.id"), index=True)
    role: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer)
    original_filename: Mapped[str] = mapped_column(String(512))
    content_type: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str] = mapped_column(String(64))
    technical: Mapped[dict] = mapped_column(JSON)
    storage_path: Mapped[str | None] = mapped_column(String(1024))
    uploader_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    source_media_id: Mapped[int | None] = mapped_column(ForeignKey("track_media.id"))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    # Solo per role="photo" (SIP-0016/0018): una foto e' un elemento della
    # collezione, non una versione che sostituisce le precedenti come master
    # o copertina. photo_role e' il ruolo narrativo (cover/ritratto/backstage/
    # live/dettaglio), distinto da `role` che resta il tipo di archiviazione.
    photo_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    caption: Mapped[str | None] = mapped_column(String(500), nullable=True)
    focal_x: Mapped[float | None] = mapped_column(Float, nullable=True)
    focal_y: Mapped[float | None] = mapped_column(Float, nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, server_default="0")

    # Solo per role="stem" (SIP-0028): quale parte separata del master
    # (vocals/drums/bass/other), stesso principio narrativo di photo_role.
    stem_role: Mapped[str | None] = mapped_column(String(16), nullable=True)


class RightsDocument(Base):
    """Prova di titolarita' allegata a un brano (SIP-0038).

    Non ha versioni: un documento sostituito e' un documento diverso. Il file
    e' facoltativo, perche' una pratica puo' essere registrata prima di avere
    l'attestato in mano.
    """

    __tablename__ = "rights_documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    document_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # SET NULL e non RESTRICT: la scheda del documento sopravvive alla perdita
    # del file, e la cancellazione del brano non dipende dall'ordine con cui il
    # database svuota le due tabelle.
    media_id: Mapped[int | None] = mapped_column(
        ForeignKey("track_media.id", ondelete="SET NULL"), nullable=True
    )
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MasterLoudnessAnalysis(Base):
    """Misura EBU R128 immutabile per una versione master e un profilo."""

    __tablename__ = "master_loudness_analyses"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_id: Mapped[int] = mapped_column(
        ForeignKey("track_media.id", ondelete="CASCADE"), index=True
    )
    profile: Mapped[str] = mapped_column(String(64))
    target_lufs: Mapped[float] = mapped_column(Float)
    true_peak_ceiling_dbtp: Mapped[float] = mapped_column(Float)
    integrated_lufs: Mapped[float] = mapped_column(Float)
    true_peak_dbtp: Mapped[float] = mapped_column(Float)
    lra_lu: Mapped[float] = mapped_column(Float)
    threshold_lufs: Mapped[float] = mapped_column(Float)
    target_offset_db: Mapped[float] = mapped_column(Float)
    loudness_status: Mapped[str] = mapped_column(String(24))
    peak_status: Mapped[str] = mapped_column(String(24))
    measured: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MasterTechnicalAnalysis(Base):
    """Misure tecniche immutabili di una versione master (SIP-0104).

    Non dipendono dal profilo di loudness: sono proprieta' del file.
    """

    __tablename__ = "master_technical_analyses"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    media_id: Mapped[int] = mapped_column(
        ForeignKey("track_media.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[str] = mapped_column(String(40))
    metrics: Mapped[dict] = mapped_column(JSON)
    # Spiegazione a parole dell'LLM (fase 8): facoltativa, rigenerabile, mai
    # una misura. Legata al profilo con cui e' stata scritta.
    explanation: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DistributionPackage(Base):
    __tablename__ = "distribution_packages"
    __table_args__ = (UniqueConstraint("release_id", "version"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    release_id: Mapped[int] = mapped_column(ForeignKey("releases.id"))
    version: Mapped[int] = mapped_column(Integer)
    manifest: Mapped[dict] = mapped_column(JSON)
    digest: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receipt: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class CatalogIdentifier(Base):
    """Proposals and accepted values share history; conflicts never overwrite silently."""

    __tablename__ = "catalog_identifiers"
    __table_args__ = (
        CheckConstraint(
            "(track_id IS NULL) <> (release_id IS NULL)", name="identifier_subject"
        ),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    track_id: Mapped[int | None] = mapped_column(ForeignKey("tracks.id"))
    release_id: Mapped[int | None] = mapped_column(ForeignKey("releases.id"))
    kind: Mapped[str] = mapped_column(String(32))
    value: Mapped[str] = mapped_column(String(1024))
    source: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(24), default="proposed")
    acquired_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    confirmed_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
