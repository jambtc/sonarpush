"""Release validation, immutable delivery manifests and reviewed identifiers."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import shutil
import tempfile
import zipfile
from datetime import date
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    CatalogIdentifier,
    DistributionPackage,
    Release,
    ReleaseTrack,
    Track,
    TrackMedia,
)
from app.services import generation as g
from app.services import spotify, vault
from app.services import track_archive as archive
from app.web import translate, translate_format

PROFILE = {
    "id": "distrokid-manual-2026-09-08-v1",
    "verified_at": "2026-09-08",
    "sources": [
        "https://support.distrokid.com/hc/en-us/articles/4407879306643-Understanding-the-Upload-Form",
        "https://support.distrokid.com/hc/en-us/articles/360013647753-What-Audio-File-Formats-Can-I-Upload",
        "https://support.spotify.com/sg-en/artists/article/fix-spotify-canvas-upload-error/",
    ],
    "notice": (
        "Checklist di preparazione manuale. Verificare account, store "
        "e dichiarazioni nel modulo DistroKid."
    ),
}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Credit(Input):
    name: str = Field(min_length=1, max_length=255)
    role: Literal[
        "songwriter", "composer", "lyricist", "performer", "producer", "publisher"
    ]
    share: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    # Quote registrate dall'ente di collecting (SIP-0038), indipendenti fra
    # loro e da `share`: quest'ultima e' la ripartizione dichiarata fra gli
    # autori, non quella depositata. DEM = esecuzione, DRM = riproduzione.
    dem_share: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)
    drm_share: float | None = Field(default=None, ge=0, le=100, allow_inf_nan=False)


DEPOSIT_ENTITIES = ("soundreef", "siae", "lea", "altro")
DEPOSIT_STATES = ("da_avviare", "in_lavorazione", "completato", "respinto")


class Deposit(Input):
    """Deposito presso l'ente di collecting (SIP-0038).

    Due identificativi distinti e due date distinte: la pratica di deposito e
    l'opera a catalogo non sono la stessa cosa, e la data da cui maturano gli
    incassi e' quella di attivazione dell'opera.
    """

    # Il nome dell'ente, scelto dall'anagrafica o scritto (SIP-0059): era uno
    # fra quattro valori nel codice, e chi depositava altrove non aveva dove
    # metterlo se non in "Altro".
    entity: str | None = Field(default=None, max_length=255)
    entity_name: str = Field(default="", max_length=255)
    deposit_id: str = Field(default="", max_length=255)
    mandate: str = Field(default="", max_length=255)
    started_on: date | None = None
    state: Literal["da_avviare", "in_lavorazione", "completato", "respinto"] | None = None
    work_id: str = Field(default="", max_length=255)
    work_genre: str = Field(default="", max_length=255)
    work_activated_on: date | None = None

    @property
    def complete(self) -> bool:
        """Depositato davvero: l'opera esiste a catalogo ed e' attiva."""
        return bool(self.work_id and self.work_activated_on)

    @property
    def dates_out_of_order(self) -> bool:
        """L'opera non puo' attivarsi prima che il deposito inizi.

        Si segnala, non si rifiuta: la fonte di verita' e' l'ente.
        """
        return bool(
            self.started_on
            and self.work_activated_on
            and self.work_activated_on < self.started_on
        )


class Catalog(Input):
    version: str = Field(default="", max_length=255)
    artist: str = Field(default="", max_length=255)
    featured: str = Field(default="", max_length=1000)
    language: str = Field(default="", max_length=100)
    explicit: bool | None = None
    instrumental: bool | None = None
    rights_confirmed: bool = False
    credits: list[Credit] = Field(default_factory=list, max_length=100)
    deposit: Deposit = Field(default_factory=Deposit)
    # Sostituiti da `deposit` (SIP-0038). Restano una release per non perdere
    # dati su un rollback, ignorati dall'interfaccia.
    deposit_code: str = Field(default="", max_length=255)
    deposited: bool | None = None
    recording_owner: str = Field(default="", max_length=255)
    related_rights: str = Field(default="", max_length=2000)
    publisher: str = Field(default="", max_length=255)
    label: str = Field(default="", max_length=255)
    # Chi porta il brano sugli store (SIP-0059).
    distributor: str = Field(default="", max_length=255)
    available_versions: str = Field(default="", max_length=2000)
    master_location_notes: str = Field(default="", max_length=2000)
    canvas_skip_reason: str = Field(default="", max_length=1000)
    has_featured: bool | None = None
    composition_type: Literal["original", "cover"] | None = None
    cover_original_artist: str = Field(default="", max_length=255)
    cover_original_title: str = Field(default="", max_length=255)
    cover_license_confirmed: bool = False
    previously_released: bool | None = None
    original_release_date: date | None = None
    artist_profile_existing: bool | None = None
    spotify_artist_url: str = Field(default="", max_length=512)
    apple_artist_url: str = Field(default="", max_length=512)


# Matrice versionata usata da UI e validazione. Fonti verificate nel PROFILE.
FIELD_MATRIX = {
    "version": "distrokid-manual-2026-09-15-v3",
    "fields": {
        "featured": {"condition": "has_featured=true", "owner": "track"},
        "cover_original_artist": {
            "condition": "composition_type=cover",
            "owner": "track",
        },
        "cover_original_title": {"condition": "composition_type=cover", "owner": "track"},
        "cover_license_confirmed": {
            "condition": "composition_type=cover",
            "owner": "track",
        },
        "original_release_date": {
            "condition": "previously_released=true",
            "owner": "track",
        },
        "spotify_artist_url": {
            "condition": "artist_profile_existing=true+Spotify",
            "owner": "artist_profile",
        },
        "apple_artist_url": {
            "condition": "artist_profile_existing=true+Apple",
            "owner": "artist_profile",
        },
    },
}


class ReleaseData(Input):
    artist: str = Field(default="", max_length=255)
    language: str = Field(default="", max_length=100)
    genre: str = Field(default="", max_length=100)
    label: str = Field(default="", max_length=255)
    distributor: Literal["DistroKid"] = "DistroKid"
    account_notes: str = Field(default="", max_length=1000)
    planned_date: date | None = None
    actual_date: date | None = None
    stores: list[str] = Field(default_factory=lambda: ["Spotify"], max_length=50)
    territories: str = Field(default="Worldwide", max_length=1000)
    credits: list[Credit] = Field(default_factory=list, max_length=100)
    cover_media_id: int | None = Field(default=None, ge=1)

    @field_validator("stores")
    @classmethod
    def stores_valid(cls, values):
        if any(not v.strip() or len(v) > 100 for v in values):
            raise ValueError("Store non valido")
        return list(dict.fromkeys(v.strip() for v in values))


def members(session: Session, release: Release) -> list[ReleaseTrack]:
    return list(
        session.scalars(
            select(ReleaseTrack)
            .where(ReleaseTrack.release_id == release.id)
            .order_by(ReleaseTrack.disc, ReleaseTrack.position)
        )
    )


def latest(session: Session, track_id: int, role: str) -> TrackMedia | None:
    if role == "master":
        track = session.get(Track, track_id)
        return (
            session.get(TrackMedia, track.selected_master_media_id)
            if track and track.selected_master_media_id
            else None
        )
    # A deleted latest version must not silently resurrect an older visual.
    return session.scalar(
        select(TrackMedia)
        .where(TrackMedia.track_id == track_id, TrackMedia.role == role)
        .order_by(TrackMedia.version.desc())
        .limit(1)
    )


COVER_DELIVERY_FORMATS = {"image/jpeg": ".jpg", "image/png": ".png"}


def cover_delivery_ok(media: TrackMedia | None) -> bool:
    """JPG o PNG quadrato, almeno 1000 px (3000 consigliati): requisito di

    consegna, non del solo archivio — un WebP o un file più piccolo si
    archivia comunque, ma non passa qui. Verificato: i
    [requisiti ufficiali Spotify](https://support.spotify.com/us/artists/article/cover-art-requirements/)
    accettano esplicitamente "TIFF, PNG, or JPG", non solo JPG; l'autore ha
    confermato nessun problema di caricamento PNG su DistroKid o SoundCloud.
    """
    return bool(
        media
        and media.role == "cover"
        and archive.available(media)
        and media.content_type in COVER_DELIVERY_FORMATS
        and media.technical.get("width") == media.technical.get("height")
        and media.technical.get("width", 0) >= 1000
        and media.technical.get("color_mode") in (None, "RGB")
        and media.technical.get("color_space") in (None, "sRGB", "sRGB_assumed")
    )


def cover_delivery_issues(media: TrackMedia | None) -> list[str]:
    """Perche' questa immagine non e' consegnabile, in parole leggibili.

    Gli stessi criteri di `cover_delivery_ok`, ma elencati uno per uno: serve a
    dire all'autore cosa non va, non solo che qualcosa non va. Restituisce una
    lista vuota quando l'immagine e' idonea.
    """
    if media is None or media.role != "cover" or not archive.available(media):
        return ["Immagine non disponibile."]
    issues = []
    width = media.technical.get("width") or 0
    height = media.technical.get("height") or 0
    if media.content_type not in COVER_DELIVERY_FORMATS:
        issues.append("Il formato non è accettato: serve JPG o PNG.")
    if width != height:
        issues.append(f"Non è quadrata: {width}×{height} px.")
    if width < 1000:
        issues.append(f"Lato troppo piccolo: {width} px, il minimo è 1000.")
    if media.technical.get("color_mode") not in (None, "RGB"):
        issues.append("Il modo colore non è RGB.")
    if media.technical.get("color_space") not in (None, "sRGB", "sRGB_assumed"):
        issues.append("Lo spazio colore non è sRGB.")
    return issues


def snapshot(session: Session, release: Release) -> dict:
    return _snapshot(session, release)[0]


def snapshot_with_checks(session: Session, release: Release) -> tuple[dict, list[dict]]:
    """The snapshot, plus each missing item with its group (SIP-0102).

    The groups stay out of the snapshot: its digest identifies the package,
    and the checklist must not change it.
    """
    return _snapshot(session, release)


def _snapshot(session: Session, release: Release) -> tuple[dict, list[dict]]:
    data = ReleaseData(**release.data).model_dump(mode="json")
    missing, materials, files, tracks = [], [], [], []
    checks: list[dict] = []

    def need(group: str, text: str, item: str, title: str = "") -> None:
        missing.append(text)
        checks.append({"group": group, "item": item, "title": title})

    for key in ("artist", "language", "genre", "stores", "territories"):
        if not data[key]:
            need("release", f"Release: {key}", key)
    links = members(session, release)
    if not links:
        need("release", "Release: aggiungere almeno un brano", "tracks")
    if release.kind == "single" and len(links) != 1:
        need("release", "Singolo: selezionare esattamente un brano", "single_track")
    cover = (
        session.get(TrackMedia, data["cover_media_id"])
        if data["cover_media_id"]
        else None
    )
    if not (
        cover
        and cover_delivery_ok(cover)
        and cover.track_id in {r.track_id for r in links}
    ):
        need(
            "cover",
            "Release: copertina JPG o PNG quadrata, almeno 1000 px (3000 consigliati)",
            "cover",
        )
    else:
        suffix = COVER_DELIVERY_FORMATS[cover.content_type]
        files.append(file_entry(cover, f"delivery/cover{suffix}"))
    total_duration = 0
    for link in links:
        track = session.get(Track, link.track_id)
        assert track
        catalog = Catalog(**track.catalog).model_dump(mode="json")
        # Keep existing package digests stable when no owner was entered.
        if not catalog["recording_owner"]:
            catalog.pop("recording_owner")
        if not catalog["has_featured"]:
            catalog["featured"] = ""
        if catalog["composition_type"] != "cover":
            for key in (
                "cover_original_artist",
                "cover_original_title",
                "cover_license_confirmed",
            ):
                catalog[key] = False if key == "cover_license_confirmed" else ""
        if not catalog["previously_released"]:
            catalog["original_release_date"] = None
        if not catalog["artist_profile_existing"]:
            catalog["spotify_artist_url"] = ""
            catalog["apple_artist_url"] = ""
        for key in ("artist", "language", "rights_confirmed"):
            if not catalog[key]:
                group = "credits" if key == "rights_confirmed" else "track"
                need(group, f"{track.title}: {key}", key, track.title)
        for key in ("explicit", "instrumental"):
            if catalog[key] is None:
                need("track", f"{track.title}: dichiarare {key}", key, track.title)
        for key in ("has_featured", "previously_released", "artist_profile_existing"):
            if catalog[key] is None:
                need("track", f"{track.title}: dichiarare {key}", key, track.title)
        if catalog["composition_type"] is None:
            need(
                "track",
                f"{track.title}: dichiarare brano originale o cover",
                "composition_type",
                track.title,
            )
        elif catalog["composition_type"] == "cover":
            for key in ("cover_original_artist", "cover_original_title"):
                if not catalog[key]:
                    need("track", f"{track.title}: {key}", key, track.title)
            if not catalog["cover_license_confirmed"]:
                need(
                    "credits",
                    f"{track.title}: confermare percorso licenza cover",
                    "cover_license_confirmed",
                    track.title,
                )
        if catalog["has_featured"] and not catalog["featured"]:
            need("track", f"{track.title}: artista featuring", "featured", track.title)
        if catalog["previously_released"] and not catalog["original_release_date"]:
            need(
                "track",
                f"{track.title}: data pubblicazione originale",
                "original_release_date",
                track.title,
            )
        if catalog["artist_profile_existing"]:
            stores = {s.lower() for s in data["stores"]}
            if "spotify" in stores and not catalog["spotify_artist_url"]:
                need(
                    "track",
                    f"{track.title}: profilo artista Spotify",
                    "spotify_artist_url",
                    track.title,
                )
            if {"apple music", "itunes"} & stores and not catalog["apple_artist_url"]:
                need(
                    "track",
                    f"{track.title}: profilo artista Apple Music",
                    "apple_artist_url",
                    track.title,
                )
        if not any(c["role"] in ("songwriter", "composer") for c in catalog["credits"]):
            need(
                "credits", f"{track.title}: autore/compositore", "songwriter", track.title
            )
        if any(s.lower() in ("apple music", "itunes") for s in data["stores"]):
            for role in ("performer", "producer"):
                if not any(c["role"] == role for c in catalog["credits"]):
                    need(
                        "credits",
                        translate_format(
                            "{title} — Add the {role} credit in Rights for Apple/iTunes.",
                            {"title": track.title, "role": translate(role.capitalize())},
                        ),
                        role,
                        track.title,
                    )
        master = latest(session, track.id, "master")
        if not archive.available(master):
            need("master", f"{track.title}: master audio", "master", track.title)
        else:
            assert master
            total_duration += master.technical["duration"]
            if master.size_bytes > 1024**3:
                need(
                    "master",
                    f"{track.title}: master oltre 1 GB",
                    "master_size",
                    track.title,
                )
            files.append(
                file_entry(
                    master,
                    f"delivery/{link.disc:02d}-{link.position:03d}-track-{track.id}{extension(master)}",
                )
            )
        if not catalog["canvas_skip_reason"] and any(
            s.lower() == "spotify" for s in data["stores"]
        ):
            canvas = latest(session, track.id, "canvas")
            if archive.available(canvas):
                assert canvas is not None
                files.append(
                    file_entry(canvas, f"extras/spotify-canvas-track-{track.id}.mp4")
                )
            else:
                materials.append(f"{track.title}: Canvas oppure motivo per saltarlo")
        tracks.append(
            {
                "id": track.id,
                "title": track.title,
                "catalog": catalog,
                "disc": link.disc,
                "position": link.position,
                "identifiers": accepted_ids(session, track_id=track.id),
            }
        )
    if total_duration >= 36000:
        need(
            "release", "Release: durata complessiva deve essere sotto 10 ore", "duration"
        )
    if release.kind == "album" and links and total_duration / len(links) < 60:
        need(
            "release",
            "Album: durata media delle tracce almeno 60 secondi",
            "average_duration",
        )
    return {
        "profile": PROFILE,
        "release": {
            "id": release.id,
            "title": release.title,
            "kind": release.kind,
            "data": data,
            "identifiers": accepted_ids(session, release_id=release.id),
        },
        "tracks": tracks,
        "files": files,
        "missing_delivery": missing,
        "missing_materials": materials,
        "delivery_ready": not missing,
        "materials_ready": not missing and not materials,
    }, checks


def extension(media: TrackMedia) -> str:
    return {
        "audio/wav": ".wav",
        "audio/flac": ".flac",
        "audio/mpeg": ".mp3",
        "audio/mp4": ".m4a",
        "audio/aiff": ".aiff",
        "audio/x-ms-wma": ".wma",
    }.get(media.content_type, ".mp4")


def file_entry(media: TrackMedia, name: str) -> dict:
    return {
        "media_id": media.id,
        "version": media.version,
        "sha256": media.sha256,
        "bytes": media.size_bytes,
        "role": media.role,
        "name": name,
    }


def preview(session: Session, release: Release) -> DistributionPackage:
    g.vault_lock(session)
    session.refresh(release, with_for_update=True)
    manifest = snapshot(session, release)
    if not manifest["delivery_ready"]:
        raise archive.ArchiveError("Completare prima dati e file di consegna.")
    digest = g.digest(manifest)
    previous = session.scalar(
        select(DistributionPackage)
        .where(DistributionPackage.release_id == release.id)
        .order_by(DistributionPackage.version.desc())
        .limit(1)
    )
    if previous and previous.digest == digest:
        return previous
    package = DistributionPackage(
        release_id=release.id,
        version=previous.version + 1 if previous else 1,
        manifest=manifest,
        digest=digest,
    )
    session.add(package)
    session.flush()
    return package


def discard(session: Session, package: DistributionPackage, user_id: int) -> None:
    """Elimina un pacchetto approvato per errore, mai uno gia' consegnato.

    Il pacchetto resta un record immutabile solo dopo la ricevuta: prima,
    e' un'anteprima interna, cancellabile senza perdere lo storico di una
    consegna reale mai avvenuta tramite quella versione.
    """
    g.vault_lock(session)
    session.refresh(package, with_for_update=True)
    if package.receipt is not None:
        raise archive.ArchiveError(
            "Pacchetto gia' consegnato: non si puo' eliminare un record di consegna."
        )
    release = session.get(Release, package.release_id)
    assert release is not None
    session.add(
        AuditEvent(
            kind="distribution.discarded",
            subject=f"package:{package.id}",
            detail=f"user={user_id} release={release.id}",
        )
    )
    session.delete(package)
    g.touch(session, *[m.track_id for m in members(session, release)])


def check_files(session: Session, package: DistributionPackage) -> None:
    for entry in package.manifest["files"]:
        media = session.get(TrackMedia, entry["media_id"])
        if (
            media is None
            or not archive.available(media)
            or media.sha256 != entry["sha256"]
        ):
            raise archive.ArchiveError("Pacchetto non ricostruibile: file mancante.")


def approve(
    session: Session, package: DistributionPackage, digest: str, user_id: int
) -> None:
    g.vault_lock(session)
    session.refresh(package, with_for_update=True)
    release = session.get(Release, package.release_id)
    assert release is not None
    if digest != package.digest or g.digest(snapshot(session, release)) != digest:
        raise archive.ArchiveError(
            "Dati cambiati: creare e rivedere una nuova anteprima."
        )
    check_files(session, package)
    if not package.approved_at:
        package.approved_at, package.approved_by = g.now(), user_id
        if release.state in ("draft", "ready", "needs_correction"):
            release.state = "ready"
        session.add(
            AuditEvent(
                kind="distribution.approved",
                subject=f"package:{package.id}",
                detail=f"user={user_id} digest={digest}",
            )
        )
        g.touch(session, *[m.track_id for m in members(session, release)])


def export_zip(session: Session, package: DistributionPackage):
    """Anonymous temp file: unlinked immediately, closed on download/disconnect/crash."""
    g.vault_lock(session)
    session.flush()
    session.refresh(package)
    if not package.approved_at:
        raise archive.ArchiveError("Approvare prima l'anteprima.")
    check_files(session, package)
    required_bytes = sum(e["bytes"] for e in package.manifest["files"])
    if shutil.disk_usage(vault.staging_root()).free < required_bytes + 100 * 1024**2:
        raise archive.ArchiveError("Spazio temporaneo insufficiente per il pacchetto.")
    out = tempfile.TemporaryFile(dir=vault.staging_root())  # noqa: SIM115 - response owns file
    try:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_STORED) as zipout:
            manifest = copy.deepcopy(package.manifest)
            manifest["metadata_policy"] = "clean-export-v1"
            zipout.writestr(
                "LEGGIMI.txt",
                "Caricamento manuale nel distributore. "
                "Non importare questo ZIP automaticamente.\n"
                "delivery: master e copertina senza tag ereditati. "
                "extras: Canvas per Spotify for Artists.\n",
            )
            for entry in manifest["files"]:
                media = session.get(TrackMedia, entry["media_id"])
                assert media is not None
                # Approval pins canonical sources, not the disposable public copy.
                with archive.media_path(media).open("rb") as original:
                    source_digest = hashlib.file_digest(original, "sha256").hexdigest()
                if source_digest != entry["sha256"]:
                    raise archive.ArchiveError(
                        "Integrita' archivio non valida: download interrotto."
                    )
                digest = hashlib.sha256()
                size = 0
                with (
                    archive.open_download(media) as inp,
                    zipout.open(entry["name"], "w", force_zip64=True) as dest,
                ):
                    while chunk := inp.read(1024 * 1024):
                        digest.update(chunk)
                        size += len(chunk)
                        dest.write(chunk)
                entry["source_sha256"] = source_digest
                entry["sha256"] = digest.hexdigest()
                entry["bytes"] = size
            zipout.writestr(
                "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2)
            )
        out.seek(0)
        return out
    except Exception:
        out.close()
        raise


def accepted_ids(session: Session, **subject) -> dict:
    return {
        i.kind: i.value
        for i in session.scalars(
            select(CatalogIdentifier).filter_by(status="accepted", **subject)
        )
    }


STORE_HOSTS = {
    "deezer": {"deezer.com", "www.deezer.com"},
    "youtube_video": {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be"},
    "youtube_music": {"music.youtube.com"},
    "apple_music": {"music.apple.com"},
    "itunes": {"itunes.apple.com", "music.apple.com"},
}


def normalize_identifier(kind: str, value: str, is_track: bool) -> str:
    allowed = (
        {"isrc", "spotify_track", "distributor_track", "store_url", *STORE_HOSTS}
        if is_track
        else {"upc", "spotify_album", "distributor_release", "store_url"}
    )
    if kind not in allowed:
        raise archive.ArchiveError("Identificativo non adatto a brano/release.")
    value = value.strip()
    if kind == "isrc":
        value = value.replace("-", "").upper()
        if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3}[0-9]{7}", value):
            raise archive.ArchiveError("ISRC non valido.")
    elif kind == "upc":
        if not re.fullmatch(r"[0-9]{12,13}", value):
            raise archive.ArchiveError("UPC/EAN deve avere 12 o 13 cifre.")
        digits = list(map(int, value))
        if (
            sum(n * (3 if i % 2 == 0 else 1) for i, n in enumerate(reversed(digits[:-1])))
            + digits[-1]
        ) % 10:
            raise archive.ArchiveError("Cifra di controllo UPC/EAN non valida.")
    elif kind.startswith("spotify_"):
        ref = spotify.extract_ref(value)
        expected_type = kind.removeprefix("spotify_")
        if ref is None or ref.ref_type != expected_type:
            raise archive.ArchiveError(
                f"Serve un link o ID Spotify di tipo {expected_type}."
            )
        value = spotify.public_url(ref.ref_id, ref.ref_type) or value
    elif kind == "store_url" or kind in STORE_HOSTS:
        try:
            url = urlsplit(value)
            valid = (
                url.scheme == "https"
                and url.hostname
                and url.username is None
                and url.password is None
                and (kind not in STORE_HOSTS or url.hostname in STORE_HOSTS[kind])
                and (kind not in STORE_HOSTS or url.port in (None, 443))
            )
        except ValueError:
            valid = False
        if not valid:
            raise archive.ArchiveError("Serve un URL HTTPS pubblico senza credenziali.")
    return value


def propose_id(
    session: Session,
    track_id: int | None,
    release_id: int | None,
    kind: str,
    value: str,
    source: str,
) -> CatalogIdentifier:
    if (track_id is None) == (release_id is None):
        raise archive.ArchiveError("Selezionare un solo soggetto.")
    release = None
    if track_id:
        if session.get(Track, track_id) is None:
            raise archive.ArchiveError("Soggetto inesistente.")
    else:
        release = session.get(Release, release_id)
        if release is None:
            raise archive.ArchiveError("Soggetto inesistente.")
    value = normalize_identifier(kind, value, track_id is not None)
    g.vault_lock(session)
    previous = session.scalar(
        select(CatalogIdentifier).filter_by(
            track_id=track_id, release_id=release_id, kind=kind, value=value
        )
    )
    if previous:
        return previous
    row = CatalogIdentifier(
        track_id=track_id, release_id=release_id, kind=kind, value=value, source=source
    )
    session.add(row)
    session.flush()
    if track_id:
        g.touch(session, track_id)
    else:
        assert release is not None
        g.touch(session, *[m.track_id for m in members(session, release)])
    return row


def confirm_id(
    session: Session, row: CatalogIdentifier, user_id: int, replace: bool
) -> None:
    g.vault_lock(session)
    session.refresh(row)
    if row.status == "accepted":
        return
    same_kind = list(
        session.scalars(
            select(CatalogIdentifier).where(
                CatalogIdentifier.kind == row.kind, CatalogIdentifier.status == "accepted"
            )
        )
    )
    conflicts = [
        i
        for i in same_kind
        if i.track_id == row.track_id and i.release_id == row.release_id
    ]

    def same_value(candidate: CatalogIdentifier) -> bool:
        if row.kind.startswith("spotify_"):
            left = spotify.extract_ref(candidate.value)
            right = spotify.extract_ref(row.value)
            return bool(
                left
                and right
                and left.ref_type == right.ref_type
                and left.ref_id == right.ref_id
            )
        return candidate.value == row.value

    duplicates = [i for i in same_kind if same_value(i) and i not in conflicts]
    if duplicates and row.kind in ("isrc", "upc", "spotify_track", "spotify_album"):
        raise archive.ArchiveError(
            "Codice gia' associato a un altro soggetto: "
            "verificare, nessun merge automatico."
        )
    if conflicts and not replace:
        raise archive.ArchiveError(
            "Conflitto: confermare esplicitamente la sostituzione."
        )
    for old in conflicts:
        old.status = "superseded"
    row.status, row.confirmed_by = "accepted", user_id
    session.add(
        AuditEvent(
            kind="identifier.confirmed",
            subject=f"identifier:{row.id}",
            detail=f"user={user_id} replaced={[i.id for i in conflicts]}",
        )
    )
    if row.track_id:
        g.touch(session, row.track_id)
    else:
        release = session.get(Release, row.release_id)
        assert release is not None
        g.touch(session, *[m.track_id for m in members(session, release)])
