"""Real RIFF inspection, sample-exact exports and immutable source archives."""

import hashlib
import io
import struct

import numpy as np
import pytest
import soundfile as sf

from app.config import get_settings
from app.models import Track
from app.services import media_metadata, wav_container
from app.services import track_archive as archive


def audio_bytes(path):
    info = wav_container.inspect(path)
    with path.open("rb") as stream:
        stream.seek(info["data_offset"])
        return stream.read(info["data_bytes"])


@pytest.mark.parametrize("bits", [16, 24, 32])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("rate", [44100, 48000])
def test_plain_export_preserves_integer_samples(tmp_path, bits, channels, rate):
    path = tmp_path / "source.wav"
    samples = np.random.default_rng(7).integers(
        -(2**31), 2**31, size=(20001, channels), dtype=np.int32
    )
    sf.write(path, samples, rate, subtype=f"PCM_{bits}", format="WAVEX")
    original = audio_bytes(path)
    before = wav_container.inspect(path)
    assert before["status"] == "not_aligned"
    assert wav_container.ensure_plain(path)
    after = wav_container.inspect(path)
    assert after["status"] == "aligned" and after["format_code"] == 1
    assert after["bits"] == bits and after["sample_rate"] == rate
    assert after["channels"] == channels and audio_bytes(path) == original
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert wav_container.ensure_plain(path)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == digest


def test_zero_length_unknown_chunk_is_valid_and_padding_is_honored(tmp_path):
    path = tmp_path / "padded.wav"
    sf.write(path, np.zeros((20, 2)), 44100, subtype="PCM_16")
    data = path.read_bytes()
    extra = b"JUNK" + struct.pack("<I", 0) + b"JUNK" + struct.pack("<I", 1) + b"x\0"
    result = data[:36] + extra + data[36:]
    result = result[:4] + struct.pack("<I", len(result) - 8) + result[8:]
    path.write_bytes(result)
    assert wav_container.inspect(path)["status"] == "not_aligned"
    assert wav_container.ensure_plain(path)
    assert wav_container.inspect(path)["status"] == "aligned"


@pytest.mark.parametrize("kind", ["truncated", "oversized", "empty", "rf64"])
def test_malformed_or_unsupported_header_is_unknown(tmp_path, kind):
    path = tmp_path / "bad.wav"
    sf.write(path, np.zeros((20, 2)), 44100, subtype="PCM_16")
    data = bytearray(path.read_bytes())
    if kind == "truncated":
        data = data[:20]
    elif kind == "oversized":
        data[16:20] = struct.pack("<I", 2**32 - 1)
    elif kind == "empty":
        data[16:20] = struct.pack("<I", 0)
    else:
        data[:4] = b"RF64"
    path.write_bytes(data)
    assert wav_container.inspect(path)["status"] == "unknown"
    original = path.read_bytes()
    with pytest.raises(ValueError):
        wav_container.ensure_plain(path)
    assert path.read_bytes() == original


@pytest.mark.parametrize("subtype,channels", [("FLOAT", 2), ("DOUBLE", 2), ("PCM_24", 4)])
def test_float_and_multichannel_are_not_silently_converted(tmp_path, subtype, channels):
    path = tmp_path / "keep.wav"
    sf.write(path, np.zeros((20, channels)), 48000, subtype=subtype, format="WAVEX")
    original = path.read_bytes()
    assert wav_container.ensure_plain(path) is False
    assert path.read_bytes() == original


def test_failed_verification_preserves_source_and_removes_temporary(
    tmp_path, monkeypatch
):
    path = tmp_path / "original.wav"
    sf.write(path, np.zeros((20, 2)), 48000, subtype="PCM_24", format="WAVEX")
    original = path.read_bytes()
    digests = iter(["before", "changed"])
    monkeypatch.setattr(wav_container, "_audio_digest", lambda *args: next(digests))
    with pytest.raises(ValueError, match="changed audio"):
        wav_container.ensure_plain(path)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_dossier_and_download_check_distinct_archive_and_export(
    logged_client, db_session, user, tmp_path, monkeypatch
):
    settings = get_settings()
    for name in ("sp_track_archive_path", "sp_vault_path", "sp_artwork_path"):
        monkeypatch.setattr(settings, name, str(tmp_path / name))
    path = tmp_path / "uploaded.wav"
    sf.write(path, np.zeros((44100, 2)), 44100, subtype="PCM_24", format="WAVEX")
    original = path.read_bytes()
    track = Track(title="Container check", catalog={})
    db_session.add(track)
    db_session.flush()
    media = archive.store(
        db_session, track.id, user.id, "master", io.BytesIO(original), "uploaded.wav"
    )
    db_session.commit()
    from app.api.catalog import media_dict

    assert media_dict(db_session, media)["wav_container"]["status"] == "not_aligned"
    html = logged_client.get(f"/brani/{track.id}").text
    assert 'data-wav-container="not_aligned"' in html
    assert "Fuori standard di consegna (48 kHz/24 bit)" in html
    assert "Formato WAV da allineare in esportazione" in html
    response = logged_client.get(f"/api/catalog/media/{media.id}/download")
    assert response.status_code == 200
    downloaded = tmp_path / "download.wav"
    downloaded.write_bytes(response.content)
    assert wav_container.inspect(downloaded)["status"] == "aligned"
    assert audio_bytes(downloaded) == audio_bytes(path)
    assert archive.media_path(media).read_bytes() == original
    media.content_type = "audio/flac"
    assert wav_container.status_for(media) is None
    media.content_type = "audio/wav"
    media.storage_path = None
    assert wav_container.status_for(media)["status"] == "unknown"


def test_metadata_export_also_canonicalizes_existing_wav(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "sp_vault_path", str(tmp_path / "vault"))
    source = tmp_path / "existing.wav"
    sf.write(source, np.zeros((100, 2)), 48000, subtype="PCM_24", format="WAVEX")
    original = source.read_bytes()
    with media_metadata.open_export(source, "audio/wav") as stream:
        target = tmp_path / "export.wav"
        target.write_bytes(stream.read())
    assert wav_container.inspect(target)["status"] == "aligned"
    assert audio_bytes(source) == audio_bytes(target)
    assert source.read_bytes() == original
