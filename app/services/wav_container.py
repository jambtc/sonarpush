"""Bounded WAV inspection and sample-exact integer PCM export (SIP-0076)."""

from __future__ import annotations

import hashlib
import os
import struct
import tempfile
from pathlib import Path

import soundfile as sf

_SUBTYPES = {8: "PCM_U8", 16: "PCM_16", 24: "PCM_24", 32: "PCM_32"}
_PCM_GUID = bytes.fromhex("0100000000001000800000aa00389b71")


def inspect(path: Path) -> dict:
    """Read at most 256 chunk headers; skip payloads without decoding audio."""
    unknown = {"status": "unknown"}
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            header = stream.read(12)
            if (
                len(header) != 12
                or header[:4] != b"RIFF"
                or header[8:] != b"WAVE"
                or struct.unpack_from("<I", header, 4)[0] + 8 != size
            ):
                return unknown
            fmt = None
            payload = None
            chunks = []
            for _ in range(256):
                if stream.tell() == size:
                    break
                block = stream.read(8)
                if len(block) != 8:
                    return unknown
                tag, length = struct.unpack("<4sI", block)
                offset = stream.tell()
                end = offset + length + (length % 2)
                if end > size:
                    return unknown
                chunks.append(tag)
                if tag == b"fmt ":
                    if fmt is not None or length < 16:
                        return unknown
                    raw = stream.read(min(length, 40))
                    code, channels, rate, byte_rate, align, bits = struct.unpack_from(
                        "<HHIIHH", raw
                    )
                    if not channels or not rate or not bits or not align:
                        return unknown
                    pcm = code == 1
                    valid_bits = bits
                    if code == 0xFFFE:
                        if length < 40 or struct.unpack_from("<H", raw, 16)[0] < 22:
                            return unknown
                        pcm = raw[24:40] == _PCM_GUID
                        valid_bits = struct.unpack_from("<H", raw, 18)[0]
                    if pcm and (
                        bits not in _SUBTYPES
                        or valid_bits != bits
                        or align != channels * (bits // 8)
                        or byte_rate != rate * align
                    ):
                        return unknown
                    fmt = {
                        "format_code": code,
                        "channels": channels,
                        "sample_rate": rate,
                        "bits": bits,
                        "pcm": pcm,
                        "fmt_bytes": length,
                        "block_align": align,
                    }
                elif tag == b"data":
                    if payload is not None or fmt is None or not length:
                        return unknown
                    if length % fmt["block_align"]:
                        return unknown
                    payload = {"data_offset": offset, "data_bytes": length}
                stream.seek(end)
            else:
                return unknown
            if fmt is None or payload is None:
                return unknown
            aligned = (
                fmt["format_code"] == 1
                and fmt["fmt_bytes"] == 16
                and chunks == [b"fmt ", b"data"]
            )
            return {"status": "aligned" if aligned else "not_aligned", **fmt, **payload}
    except (OSError, ValueError, struct.error):
        return unknown


def _audio_digest(path: Path, info: dict) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        stream.seek(info["data_offset"])
        remaining = info["data_bytes"]
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise ValueError("Truncated WAV audio payload.")
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


def ensure_plain(path: Path) -> bool:
    """Replace a private generated output only, never an archived source.

    Integer samples travel through int32, never float. Float/compressed WAVs
    and multichannel layouts remain unchanged, rather than silently changing
    their signal or discarding channel-layout information.
    """
    before = inspect(path)
    if before["status"] == "unknown":
        raise ValueError("Cannot verify WAV container.")
    if not before["pcm"] or before["channels"] > 2:
        return False
    if before["status"] == "aligned":
        return True
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".wav", delete=False) as f:
        target = Path(f.name)
    try:
        with (
            sf.SoundFile(path) as source,
            sf.SoundFile(
                target,
                mode="w",
                format="WAV",
                endian="LITTLE",
                subtype=_SUBTYPES[before["bits"]],
                samplerate=source.samplerate,
                channels=source.channels,
            ) as destination,
        ):
            for block in source.blocks(blocksize=16384, dtype="int32", always_2d=True):
                destination.write(block)
        after = inspect(target)
        if (
            after["status"] != "aligned"
            or any(
                before[key] != after[key]
                for key in ("sample_rate", "bits", "channels", "data_bytes")
            )
            or _audio_digest(path, before) != _audio_digest(target, after)
        ):
            raise ValueError("WAV export changed audio samples or resolution.")
        os.replace(target, path)
        return True
    except sf.LibsndfileError as exc:
        raise ValueError("Cannot write verified PCM WAV export.") from exc
    finally:
        target.unlink(missing_ok=True)


def status_for(media) -> dict | None:
    from app.services import track_archive as archive

    if media.role != "master" or media.content_type not in {"audio/wav", "audio/x-wav"}:
        return None
    try:
        return inspect(archive.media_path(media))
    except archive.ArchiveError:
        return {"status": "unknown"}
