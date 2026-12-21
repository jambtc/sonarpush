"""CPU-local musical descriptors and deterministic style prompt (SIP-0063)."""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import (
    AuditEvent,
    Campaign,
    GenerationDelivery,
    GenerationJob,
    Track,
    TrackMedia,
)
from app.services import generation as g
from app.services import process
from app.services import track_archive as archive

ANALYZER_VERSION = "librosa-demucs-local-v2"
KEY_NAMES = ("C", "C♯", "D", "E♭", "E", "F", "F♯", "G", "A♭", "A", "B♭", "B")
MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88]
)
MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17]
)


class MusicAnalysisError(ValueError):
    pass


# Causa del fallimento riportata fino alla scheda (SIP-0074). Prima il processo
# figlio inghiottiva l'eccezione, il chiamante scartava il suo errore standard e
# ogni guasto — memoria, timeout, file corrotto — produceva la stessa frase:
# nessuna ipotesi era verificabile dai dati.
FAILURE_REASON_CHARS = 200
_PATHS = re.compile(r"(?:/[^\s'\"]+)+")

# Marcatore della causa dentro l'errore standard del figlio. Serve perche'
# librosa e soundfile scrivono i loro warning prima che l'analisi fallisca:
# senza marcatore il messaggio riportava quei warning e troncava il motivo vero.
FAILURE_MARKER = "sonarpush-failure:"


def failure_reason(exc: BaseException) -> str:
    """Tipo e messaggio su una riga sola, senza percorsi di file."""
    text = f"{type(exc).__name__}: {exc}".replace("\n", " ")
    return _PATHS.sub("…", text).strip()[:FAILURE_REASON_CHARS]


def reported_reason(stderr: str | None) -> str:
    """La causa marcata dal figlio, ignorando i warning delle librerie."""
    for line in reversed((stderr or "").splitlines()):
        marked = line.strip()
        if marked.startswith(FAILURE_MARKER):
            return marked[len(FAILURE_MARKER) :].strip()[:FAILURE_REASON_CHARS]
    return ""


def failure_message(returncode: int, stderr: str | None) -> str:
    """Distingue il processo ucciso da quello che e' fallito da se'.

    Un codice negativo e' un segnale: e' l'unico modo di riconoscere una
    memoria davvero esaurita, che finora era indistinguibile da ogni altro
    errore.
    """
    if returncode < 0:
        detail = (
            "probabile memoria esaurita" if returncode == -9 else f"segnale {-returncode}"
        )
        return f"Analisi musicale interrotta dal sistema ({detail})."
    reason = reported_reason(stderr)
    return f"Analisi musicale locale fallita: {reason}" if reason else (
        "Analisi musicale locale fallita."
    )


def enabled() -> bool:
    return get_settings().sp_music_analysis_enabled


def _finite(value: float, digits: int = 3) -> float:
    if not math.isfinite(value):
        raise MusicAnalysisError("Audio insufficiente per l'analisi musicale.")
    return round(value, digits)


def _tempo(onset: np.ndarray, sr: int, hop: int) -> dict:
    import librosa

    settings = get_settings()
    raw, beats = librosa.beat.beat_track(
        onset_envelope=onset, sr=sr, hop_length=hop, trim=False
    )
    bpm = float(np.asarray(raw).reshape(-1)[0]) if np.size(raw) else 0.0
    while bpm and bpm < settings.sp_music_analysis_bpm_range_min:
        bpm *= 2
    while bpm > settings.sp_music_analysis_bpm_range_max:
        bpm /= 2
    beat_times = librosa.frames_to_time(beats, sr=sr, hop_length=hop)
    intervals = np.diff(beat_times)
    variation = float(np.std(intervals) / np.mean(intervals)) if len(intervals) else 1.0
    confidence = min(1.0, len(beats) / 24) * max(0.0, 1.0 - variation * 3)
    stability = "steady" if variation < 0.08 else "elastic" if variation < 0.2 else "live"
    return {
        "bpm": _finite(bpm, 1) if bpm else None,
        "stability": stability,
        "variation": _finite(variation),
        "confidence": _finite(confidence),
        "meter": None,
        "meter_confidence": 0.0,
    }


def _tonality(chroma: np.ndarray) -> dict:
    observed = np.mean(chroma, axis=1)
    norm = float(np.linalg.norm(observed))
    if norm <= 1e-9:
        return {"key": None, "mode": None, "confidence": 0.0}
    scores: list[tuple[float, int, str]] = []
    for root in range(12):
        for mode, profile in (("major", MAJOR_PROFILE), ("minor", MINOR_PROFILE)):
            template = np.roll(profile, root)
            score = float(np.dot(observed, template) / (norm * np.linalg.norm(template)))
            scores.append((score, root, mode))
    scores.sort(reverse=True)
    best, second = scores[0], scores[1]
    confidence = max(0.0, min(1.0, (best[0] - second[0]) * 5 + best[0] * 0.25))
    return {
        "key": KEY_NAMES[best[1]],
        "mode": best[2],
        "strength": _finite(best[0]),
        "confidence": _finite(confidence),
    }


def _sections(chroma: np.ndarray, duration: float, sr: int, hop: int) -> list[dict]:
    import librosa

    count = max(1, min(5, round(duration / 50)))
    if count == 1 or chroma.shape[1] < count * 2:
        return [{"label": "A", "start": 0.0, "end": round(duration, 1)}]
    boundaries = librosa.segment.agglomerative(chroma, k=count)
    times = librosa.frames_to_time(boundaries, sr=sr, hop_length=hop).tolist()
    starts = sorted({0.0, *(max(0.0, min(duration, float(t))) for t in times)})
    if len(starts) > count:
        starts = starts[:count]
    ends = [*starts[1:], duration]
    return [
        {"label": chr(65 + index), "start": round(start, 1), "end": round(end, 1)}
        for index, (start, end) in enumerate(zip(starts, ends, strict=True))
        if end > start
    ]


def _instrumentation(
    stereo: np.ndarray, sample_rate: int, duration: float, *, instrumental: bool
) -> dict:
    """Classify broad sources with the existing local Demucs model.

    A representative 45-second montage bounds CPU time. Scores are relative
    stem levels, not claims that a source is isolated perfectly.
    """
    import subprocess
    import tempfile

    import soundfile as sf

    from app.services import stems

    if not get_settings().sp_music_analysis_deep_enabled:
        return {
            "available": False,
            "reason": "disabled",
            "instrumental": instrumental,
            "detected": [],
        }
    try:
        stems.verify_model()
    except stems.StemsError:
        return {
            "available": False,
            "reason": "model_unavailable",
            "instrumental": instrumental,
            "detected": [],
        }
    clip_seconds = min(float(get_settings().sp_music_analysis_sample_seconds), duration)
    clip_frames = max(1, int(clip_seconds * sample_rate))
    if duration <= clip_seconds:
        montage = stereo[:, :clip_frames]
    else:
        part_seconds = clip_seconds / 3
        part_frames = max(1, int(part_seconds * sample_rate))
        starts = (duration * 0.08, duration * 0.45, duration * 0.78)
        pieces = []
        for position in starts:
            start = min(
                max(0, int(position * sample_rate)),
                max(0, stereo.shape[1] - part_frames),
            )
            pieces.append(stereo[:, start : start + part_frames])
        montage = np.concatenate(pieces, axis=1)
    with tempfile.TemporaryDirectory(prefix="sonarpush-style-") as temporary:
        root = Path(temporary)
        sample = root / "style-sample.wav"
        sf.write(sample, montage.T, sample_rate, subtype="PCM_16")
        output = root / "separated"
        result = subprocess.run(
            [
                "demucs",
                "-n",
                stems.MODEL,
                "--repo",
                str(stems.model_directory()),
                "--device",
                "cpu",
                "-o",
                str(output),
                str(sample),
            ],
            capture_output=True,
            check=False,
            timeout=get_settings().sp_music_analysis_deep_timeout_sec,
        )
        if result.returncode:
            return {
                "available": False,
                "reason": "separation_failed",
                "instrumental": instrumental,
                "detected": [],
            }
        produced = output / stems.MODEL / sample.stem
        levels: dict[str, float] = {}
        for role in stems.STEM_NAMES:
            path = produced / f"{role}.wav"
            if not path.is_file():
                continue
            audio, _ = sf.read(path, dtype="float32", always_2d=True)
            levels[role] = float(np.sqrt(np.mean(np.square(audio))))
    return _classify(levels, clip_seconds, instrumental)


def _classify(levels: dict[str, float], clip_seconds: float, instrumental: bool) -> dict:
    from app.services import stems

    if not levels or max(levels.values()) <= 1e-8:
        return {
            "available": False,
            "reason": "empty_output",
            "instrumental": instrumental,
            "detected": [],
        }
    reference = max(levels.values())
    relative = {
        role: _finite(20 * math.log10(max(level, 1e-9) / reference), 1)
        for role, level in levels.items()
    }
    labels = {
        "vocals": "vocals",
        "drums": "drums",
        "bass": "bass",
        "guitar": "guitar",
        "piano": "piano",
        "other": "additional melodic layers",
    }
    declared_instrumental = instrumental
    instrumental = instrumental or relative.get("vocals", -120.0) < -18.0
    detected = []
    for role in stems.STEM_NAMES:
        db = relative.get(role, -120.0)
        threshold = -9.0 if role == "other" else -12.0 if role == "vocals" else -14.0
        if role == "vocals" and instrumental:
            continue
        if db >= threshold:
            detected.append(
                {
                    "role": role,
                    "label": labels[role],
                    "relative_db": db,
                    "confidence": _finite(max(0.0, min(1.0, 1 + db / 20))),
                }
            )
    if not detected:
        strongest = max(levels, key=lambda role: levels[role])
        if strongest != "vocals" or not instrumental:
            detected.append(
                {
                    "role": strongest,
                    "label": labels[strongest],
                    "relative_db": relative[strongest],
                    "confidence": 0.5,
                }
            )
    return {
        "available": True,
        "sample_seconds": round(clip_seconds, 1),
        "instrumental": instrumental,
        "instrumental_source": (
            "catalog" if declared_instrumental else "detected" if instrumental else None
        ),
        "detected": detected,
        "relative_levels_db": relative,
    }


def stem_profile(outputs: dict[str, Path], duration: float) -> dict | None:
    """Full-track RMS, bounded memory. Missing measurements never block separation."""
    import soundfile as sf

    from app.services import stems

    levels = {}
    try:
        for role in stems.STEM_NAMES:
            energy, count = 0.0, 0
            for block in sf.blocks(outputs[role], blocksize=65536, dtype="float32"):
                energy += float(np.sum(np.square(block, dtype=np.float64)))
                count += block.size
            if not count or not np.isfinite(energy):
                return None
            levels[role] = (energy / count) ** 0.5
    except (OSError, sf.LibsndfileError):
        return None
    if max(levels.values()) <= 1e-8:
        return None
    return _classify(levels, duration, instrumental=False)


def _from_stems(session: Session, media: TrackMedia, instrumental: bool) -> dict | None:
    """Prefer accurate runs. Never combine stems from different separations."""
    from app.services import stems

    if not get_settings().sp_music_analysis_deep_enabled:
        return None
    runs = session.scalars(
        select(GenerationJob)
        .join(Campaign)
        .where(
            Campaign.track_id == media.track_id,
            GenerationJob.source_media_id == media.id,
            GenerationJob.kind == "stems",
            GenerationJob.state == "succeeded",
        )
        .order_by(GenerationJob.id.desc())
    ).all()
    for run in sorted(runs, key=lambda r: r.payload.get("quality") != "accurate"):
        data = run.payload
        ids = data.get("output_media_ids") or {}
        if (
            data.get("source_sha256") != media.sha256
            or data.get("amplitude_contract") != "source-scale-v1"
            or set(ids) != set(stems.STEM_NAMES)
        ):
            continue
        rows = session.scalars(
            select(TrackMedia).where(
                TrackMedia.id.in_(ids.values()),
                TrackMedia.track_id == media.track_id,
                TrackMedia.source_media_id == media.id,
                TrackMedia.role == "stem",
            )
        )
        paths = {}
        for row in rows:
            role = row.stem_role
            if role and ids.get(role) == row.id:
                try:
                    paths[role] = archive.media_path(row)
                except archive.ArchiveError:
                    break
        if len(paths) != len(stems.STEM_NAMES):
            continue
        profile = data.get("instrumentation") or stem_profile(
            paths, float(media.technical["duration"])
        )
        if not profile:
            continue
        result = {**profile, "stem_run_id": run.id}
        # A catalog edit after separation must still override vocal leakage.
        if instrumental:
            result["instrumental"] = True
            result["instrumental_source"] = "catalog"
            result["detected"] = [
                item for item in profile["detected"] if item["role"] != "vocals"
            ]
        return result
    return None


def _lyrics_for(analysis: dict) -> str:
    instrumentation = analysis.get("instrumentation", {})
    instruments = instrumentation.get("detected", [])
    roles = [item["role"] for item in instruments]
    labels = [item["label"] for item in instruments]
    lead = "piano" if "piano" in roles else labels[0] if labels else "main melody"
    support = [label for label in labels if label != lead and label != "vocals"]
    ensemble = ", ".join([lead, *support]) if support else lead
    header = (
        "[Instrumental]"
        if instrumentation.get("instrumental")
        else "[Lyrics not transcribed]"
    )
    lines = [header, "", "[Intro]", f"[{lead} introduces the main motif]"]
    lines.extend(["", "[Main Theme]", f"[{ensemble}]"])
    if len(analysis.get("structure", {}).get("sections", [])) >= 3:
        lines.extend(["", "[Variation]", f"[{lead} develops the melody]"])
    if support:
        lines.extend(["", "[Bridge]", f"[bridge led by {support[0]}]"])
    lines.extend(
        ["", "[Final Theme]", f"[{ensemble}]", "", "[Outro]", f"[{lead} resolves]"]
    )
    return "\n".join(lines)


def analyze(
    path: Path | str,
    max_duration: int | None = None,
    *,
    instrumental: bool = False,
    stem_profile: dict | None = None,
) -> dict:
    """Extract measured descriptors and broad sources on local CPU only."""
    import librosa

    settings = get_settings()
    limit = max_duration or settings.sp_music_analysis_max_duration_sec
    signal, sr = librosa.load(path, sr=22050, mono=False, duration=limit)
    if signal.size == 0:
        raise MusicAnalysisError("Il master non contiene audio analizzabile.")
    sample_rate = int(sr)
    stereo = np.atleast_2d(signal)
    mono = librosa.to_mono(stereo)
    if float(np.max(np.abs(mono))) < 1e-6:
        raise MusicAnalysisError("Il master è silenzioso.")
    hop = 512
    duration = float(librosa.get_duration(y=mono, sr=sample_rate))
    onset = librosa.onset.onset_strength(y=mono, sr=sample_rate, hop_length=hop)
    onset_peaks = librosa.onset.onset_detect(
        onset_envelope=onset, sr=sample_rate, hop_length=hop
    )
    harmonic, percussive = librosa.effects.hpss(mono)
    chroma = librosa.feature.chroma_cqt(y=harmonic, sr=sample_rate, hop_length=hop)
    rms = librosa.feature.rms(y=mono, hop_length=hop)[0]
    rms_db = librosa.amplitude_to_db(np.maximum(rms, 1e-9), ref=1.0)
    dynamic_range = float(np.percentile(rms_db, 95) - np.percentile(rms_db, 10))
    mean_level = float(np.mean(rms_db))
    centroid = float(np.mean(librosa.feature.spectral_centroid(y=mono, sr=sample_rate)))
    rolloff = float(np.mean(librosa.feature.spectral_rolloff(y=mono, sr=sample_rate)))
    flatness = float(np.mean(librosa.feature.spectral_flatness(y=mono)))
    zero_crossing = float(np.mean(librosa.feature.zero_crossing_rate(mono)))
    mono_rms = float(np.sqrt(np.mean(np.square(mono))))
    harmonic_rms = float(np.sqrt(np.mean(np.square(harmonic))))
    percussive_rms = float(np.sqrt(np.mean(np.square(percussive))))
    harmonic_share = harmonic_rms / (harmonic_rms + percussive_rms + 1e-9)
    crest_db = 20 * math.log10(float(np.max(np.abs(mono))) / (mono_rms + 1e-9))
    onset_rate = len(onset_peaks) / max(duration, 1) * 60
    timbre = "warm" if centroid < 2200 else "bright" if centroid > 4200 else "clear"
    dynamics = (
        "expressive"
        if dynamic_range > 18
        else "consistent"
        if dynamic_range < 8
        else "controlled"
    )
    energy = (
        "driving" if mean_level > -18 else "intimate" if mean_level < -32 else "focused"
    )
    attack = "crisp" if onset_rate > 150 else "fluid" if onset_rate < 70 else "defined"
    texture = (
        "strongly harmonic"
        if harmonic_share > 0.72
        else "rhythmic"
        if harmonic_share < 0.45
        else "layered"
    )
    if stereo.shape[0] < 2:
        width, spatiality = 0.0, "mono"
        correlation = 1.0
    else:
        mid = (stereo[0] + stereo[1]) / 2
        side = (stereo[0] - stereo[1]) / 2
        width = float(np.sqrt(np.mean(side**2)) / (np.sqrt(np.mean(mid**2)) + 1e-9))
        correlation = float(np.corrcoef(stereo[0], stereo[1])[0, 1])
        spatiality = (
            "intimate" if width < 0.15 else "spacious" if width > 0.45 else "natural"
        )
    analysis = {
        "version": ANALYZER_VERSION,
        "duration_seconds": round(duration, 2),
        "partial": duration >= limit - 0.1,
        "tempo": _tempo(onset, sample_rate, hop),
        "tonality": _tonality(chroma),
        "atmosphere": {
            "energy": energy,
            "dynamics": dynamics,
            "dynamic_range_db": _finite(dynamic_range, 1),
            "crest_factor_db": _finite(crest_db, 1),
        },
        "timbre": {
            "character": timbre,
            "attack": attack,
            "texture": texture,
            "spectral_centroid_hz": _finite(centroid, 1),
            "spectral_rolloff_hz": _finite(rolloff, 1),
            "spectral_flatness": _finite(flatness),
            "zero_crossing_rate": _finite(zero_crossing),
            "harmonic_share": _finite(harmonic_share),
            "onsets_per_minute": _finite(onset_rate, 1),
        },
        "production": {
            "spatiality": spatiality,
            "stereo_width": _finite(width),
            "stereo_correlation": _finite(correlation),
        },
        "structure": {"sections": _sections(chroma, duration, sample_rate, hop)},
        "instrumentation": stem_profile or _instrumentation(
            stereo, sample_rate, duration, instrumental=instrumental
        ),
        "unsupported": ["specific_genre", "specific_horn", "vocal_style", "chords"],
    }
    analysis["lyrics_prompt"] = _lyrics_for(analysis)
    return analysis


def _tempo_word(bpm: float | None) -> str:
    if not bpm:
        return "unmetered"
    if bpm < 70:
        return "slow"
    if bpm < 95:
        return "relaxed"
    if bpm < 120:
        return "brisk"
    if bpm < 150:
        return "up-tempo"
    return "fast"


def prompt_for(analysis: dict) -> str:
    """Build a detailed prompt using only measured or classified descriptors."""
    settings = get_settings()
    atmosphere = analysis["atmosphere"]
    timbre = analysis["timbre"]
    production = analysis["production"]
    tempo = analysis["tempo"]
    tonality = analysis["tonality"]
    detected = analysis.get("instrumentation", {}).get("detected", [])
    roles = [item["role"] for item in detected]
    labels = [item["label"] for item in detected]
    instrumental = analysis.get("instrumentation", {}).get("instrumental", False)
    opening = "Keep the melody recognizable."
    if instrumental and roles == ["piano"]:
        identity = "Solo piano performance with a natural studio-session character."
    elif instrumental:
        identity = (
            "Instrumental ensemble built around "
            + (", ".join(labels) if labels else "the original melodic arrangement")
            + "."
        )
    else:
        identity = (
            "Arrangement built around "
            + (", ".join(labels) if labels else "the original performance")
            + "."
        )
    bpm = tempo.get("bpm")
    rhythm = (
        f"The tempo is {_tempo_word(bpm)} at {bpm:g} BPM, with a "
        f"{tempo.get('stability', 'natural')} pulse."
        if bpm and tempo.get("confidence", 0) >= settings.sp_music_analysis_min_confidence
        else "Preserve the detected natural pulse and phrasing."
    )
    harmony = ""
    if tonality.get("key") and tonality.get("confidence", 0) >= 0.25:
        certainty = (
            "centered in" if tonality.get("confidence", 0) >= 0.5 else "leaning toward"
        )
        harmony = f" The harmony is {certainty} {tonality['key']} {tonality['mode']}."
    production_line = (
        f"Production is {timbre['character']} and {production['spatiality']}, "
        f"with {timbre['attack']} attacks, a {timbre['texture']} texture, and "
        "natural room detail."
    )
    dynamics_line = (
        f"Dynamics are {atmosphere['dynamics']} across approximately "
        f"{atmosphere['dynamic_range_db']:g} dB, supporting a "
        f"{atmosphere['energy']} performance."
    )
    instrument_lines: list[str] = []
    descriptions = {
        "piano": "Piano carries melodic counterpoint and fluid solo passages.",
        "drums": "Drums maintain the pulse with controlled, clearly defined transients.",
        "bass": "Bass anchors the low end with a steady supporting line.",
        "guitar": (
            "Guitar adds rhythmic and harmonic support without obscuring the melody."
        ),
        "vocals": "Vocals remain integrated with the instrumental balance.",
        "other": "Additional melodic layers provide counterpoint and section contrast.",
    }
    instrument_lines.extend(descriptions[role] for role in roles if role in descriptions)
    structure = len(analysis.get("structure", {}).get("sections", []))
    structure_line = (
        f"Shape the arrangement through {structure} contrasted sections, with a clear "
        "intro, main theme, variation, return and concise outro."
    )
    prompt = " ".join(
        [
            opening,
            identity,
            rhythm + harmony,
            production_line,
            dynamics_line,
            *instrument_lines,
            structure_line,
        ]
    )
    max_chars = settings.sp_music_prompt_max_tokens * 4
    if len(prompt) > max_chars:
        prompt = prompt[:max_chars].rsplit(" ", 1)[0].rstrip(",") + "."
    return prompt


def enqueue(
    session: Session, media: TrackMedia, user_id: int, *, force: bool = False
) -> GenerationJob:
    if not enabled():
        raise MusicAnalysisError("Analisi musicale disattivata.")
    g.vault_lock(session)
    session.refresh(media, with_for_update=True)
    if media.role != "master" or not archive.available(media):
        raise MusicAnalysisError("Selezionare una versione master disponibile.")
    payload = {"version": ANALYZER_VERSION, "source_sha256": media.sha256}
    request_key = g.digest(["music_analysis", media.id, media.sha256, ANALYZER_VERSION])
    previous = session.scalar(
        select(GenerationJob)
        .where(GenerationJob.payload["request_key"].as_string() == request_key)
        .order_by(GenerationJob.id.desc())
        .limit(1)
    )
    if previous and (
        previous.state in g.ACTIVE or (previous.state == "succeeded" and not force)
    ):
        return previous
    attempt = previous.attempt + 1 if previous else 1
    job = GenerationJob(
        campaign_id=g.material_campaign(session, media.track_id).id,
        source_media_id=media.id,
        kind="music_analysis",
        key=g.digest([request_key, attempt]),
        attempt=attempt,
        payload={
            **payload,
            "request_key": request_key,
            "uploader_id": user_id,
            "progress_percent": 0,
        },
    )
    session.add(job)
    session.flush()
    session.add(GenerationDelivery(job_id=job.id, attempt=attempt))
    session.add(AuditEvent(kind="music.analysis_queued", subject=f"job:{job.id}"))
    g.touch(session, media.track_id)
    return job


def _persist(track: Track, analysis: dict, prompt: str, lyrics: str) -> None:
    old = dict(track.music_style_analysis or {})
    history = list(old.pop("history", []))
    if old:
        history.append(old)
    analysis = {
        **analysis,
        "auto_prompt": prompt,
        "auto_lyrics": lyrics,
        "history": history[-5:],
    }
    manually_changed = track.music_style_modified_by and (
        track.music_style_prompt != prompt or track.music_style_lyrics != lyrics
    )
    if manually_changed:
        analysis["suggested_prompt"] = prompt
        analysis["suggested_lyrics"] = lyrics
    else:
        track.music_style_prompt = prompt
        track.music_style_lyrics = lyrics
        track.music_style_modified_by = None
        analysis["suggested_prompt"] = None
        analysis["suggested_lyrics"] = None
    track.music_style_analysis = analysis
    track.music_style_generated_at = g.now()


def execute(factory, job_id: int, token: str, guard) -> None:
    from app.services.generation_runner import Interrupted

    with factory() as session:
        job = session.get(GenerationJob, job_id)
        assert job is not None
        media = session.get(TrackMedia, job.source_media_id)
        if media is None or not archive.available(media):
            raise MusicAnalysisError("Master non più disponibile.")
        source_path = archive.media_path(media)
        track_id = media.track_id
        track = session.get(Track, track_id)
        instrumental = bool(track and (track.catalog or {}).get("instrumental"))
        stem_profile = _from_stems(session, media, instrumental)
        job.phase = "Estrazione ritmo, armonia e timbro"
        job.payload = {**job.payload, "progress_percent": 10}
        session.commit()
    command = [
        sys.executable,
        "-m",
        "app.services.music_analysis",
        str(source_path),
        str(get_settings().sp_music_analysis_max_duration_sec),
        "1" if instrumental else "0",
    ]

    if stem_profile:
        command.append(json.dumps(stem_profile, allow_nan=False))

    expected_seconds = max(get_settings().sp_music_analysis_sample_seconds * 4.0, 60.0)
    last_progress = 10

    def report_progress(elapsed: float) -> None:
        nonlocal last_progress
        progress = min(90, max(11, int(10 + elapsed / expected_seconds * 80)))
        if progress <= last_progress:
            return
        with factory() as progress_session:
            current = progress_session.get(GenerationJob, job_id)
            if current and current.token == token and current.state == "running":
                current.payload = {**current.payload, "progress_percent": progress}
                phase = "Analisi musicale" if stem_profile else "Riconoscimento strumenti"
                current.phase = f"{phase} · {progress}% (stima)"
                progress_session.commit()
                last_progress = progress

    result = process.run(
        command,
        capture_output=True,
        text=True,
        check=False,
        timeout=get_settings().sp_music_analysis_timeout_sec,
        _on_tick=report_progress,
    )
    if result.returncode:
        raise MusicAnalysisError(failure_message(result.returncode, result.stderr))
    try:
        analysis = json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError) as exc:
        raise MusicAnalysisError("Risultato analisi musicale non valido.") from exc
    prompt = prompt_for(analysis)
    lyrics = str(analysis.get("lyrics_prompt") or "[Instrumental]")
    guard.check()
    with factory() as session:
        g.vault_lock(session)
        job = session.scalar(
            select(GenerationJob).where(GenerationJob.id == job_id).with_for_update()
        )
        assert job is not None
        media = session.get(TrackMedia, job.source_media_id)
        track = session.get(Track, track_id)
        if (
            job.token != token
            or job.state != "running"
            or media is None
            or track is None
            or not archive.available(media)
            or media.sha256 != job.payload["source_sha256"]
        ):
            raise Interrupted()
        _persist(track, analysis, prompt, lyrics)
        job.state, job.phase = "succeeded", "Analisi musicale pronta"
        job.payload = {**job.payload, "progress_percent": 100}
        session.add(
            AuditEvent(
                kind="music.analysis_created",
                subject=f"track:{track.id}",
                detail=f"job={job.id} media={media.id}",
            )
        )
        g.touch(session, track.id)
        session.commit()


def save_prompt(
    session: Session, track: Track, prompt: str, lyrics: str, user_id: int
) -> None:
    clean = prompt.strip()
    clean_lyrics = lyrics.strip()
    if not clean or len(clean) > 4000:
        raise MusicAnalysisError("Il prompt deve contenere da 1 a 4000 caratteri.")
    if not clean_lyrics or len(clean_lyrics) > 4000:
        raise MusicAnalysisError(
            "La struttura lyrics deve contenere da 1 a 4000 caratteri."
        )
    if not track.music_style_analysis:
        raise MusicAnalysisError("Eseguire prima l'analisi musicale.")
    track.music_style_prompt = clean
    track.music_style_lyrics = clean_lyrics
    track.music_style_modified_by = user_id
    session.add(
        AuditEvent(
            kind="music.prompt_edited",
            subject=f"track:{track.id}",
            detail=f"user={user_id}",
        )
    )
    g.touch(session, track.id)


def adopt_suggestion(session: Session, track: Track, user_id: int) -> None:
    analysis = dict(track.music_style_analysis or {})
    prompt = analysis.get("suggested_prompt") or analysis.get("auto_prompt")
    lyrics = analysis.get("suggested_lyrics") or analysis.get("auto_lyrics")
    if not isinstance(prompt, str) or not prompt.strip():
        raise MusicAnalysisError("Nessun prompt automatico disponibile.")
    track.music_style_prompt = prompt.strip()
    if isinstance(lyrics, str) and lyrics.strip():
        track.music_style_lyrics = lyrics.strip()
    track.music_style_modified_by = None
    analysis["suggested_prompt"] = None
    analysis["suggested_lyrics"] = None
    track.music_style_analysis = analysis
    session.add(
        AuditEvent(
            kind="music.prompt_adopted",
            subject=f"track:{track.id}",
            detail=f"user={user_id}",
        )
    )
    g.touch(session, track.id)


def _main() -> int:
    if len(sys.argv) not in (4, 5):
        return 2
    try:
        payload = analyze(
            Path(sys.argv[1]),
            int(sys.argv[2]),
            instrumental=sys.argv[3] == "1",
            stem_profile=json.loads(sys.argv[4]) if len(sys.argv) == 5 else None,
        )
    except Exception as exc:
        # Una riga marcata, non una traccia: il chiamante la ritrova in mezzo ai
        # warning delle librerie e la riporta nel messaggio del lavoro (SIP-0074).
        sys.stderr.write(f"\n{FAILURE_MARKER} {failure_reason(exc)}\n")
        return 1
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
