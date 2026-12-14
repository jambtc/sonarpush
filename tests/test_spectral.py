"""Profilo di banda del contenuto (SIP-0077).

L'audio e' generato con ffmpeg invece di portarsi dietro dei file: il contenuto
spettrale e' noto per costruzione, quindi la misura si verifica contro un valore
calcolato e non contro una registrazione.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import get_settings
from app.services import spectral


@pytest.fixture(autouse=True)
def isolated_vault(tmp_path, monkeypatch):
    monkeypatch.setenv("SP_VAULT_PATH", str(tmp_path / "vault"))
    get_settings.cache_clear()
    spectral._cached_profile.cache_clear()
    yield
    get_settings.cache_clear()
    spectral._cached_profile.cache_clear()


def _synth(
    path: Path,
    spec: str,
    seconds: float = 70,
    rate: int = 48000,
    gain: float | None = None,
) -> Path:
    """La sorgente `sine` di ffmpeg ha picco 0,125, non fondo scala.

    Per verificare la scala assoluta serve un segnale di ampiezza nota: `gain`
    la porta dove la vuole il test, invece di dare per scontato che il
    generatore parta a 1,0.
    """
    command = ["ffmpeg", "-y", "-hide_banner", "-nostdin", "-f", "lavfi", "-i", spec]
    if gain is not None:
        command += ["-af", f"volume={gain}"]
    command += ["-t", str(seconds), "-ar", str(rate), str(path)]
    subprocess.run(command, capture_output=True, check=True)
    return path


def _profile(path: Path) -> dict:
    return spectral.band_profile(path, path.name)


def _band(profile: dict, index: int) -> float | None:
    return profile["bands"][index]["dbfs"]


def test_full_scale_tone_measures_minus_three_dbfs(tmp_path):
    """La scala e' assoluta e nota: un seno a fondo scala vale -3,01 dBFS.

    E' il test che tiene ferma la normalizzazione. Senza il fattore NFFT/2 i
    livelli uscirebbero traslati di +36 dB e la scala non sarebbe piu'
    leggibile come dBFS.
    """
    path = _synth(
        tmp_path / "tone.wav", "sine=frequency=1000:sample_rate=48000", gain=8.0
    )
    profile = _profile(path)
    assert profile["status"] == "misurato"
    assert profile["sample_rate"] == 48000
    assert _band(profile, 0) == pytest.approx(-3.01, abs=0.3)
    # Tutto il resto dello spettro e' il fondo numerico della FFT, non segnale.
    assert _band(profile, 1) < -80


def test_level_halved_lowers_every_band_by_six_db(tmp_path):
    """Il profilo dipende dal volume, e questo test lo documenta.

    E' la ragione per cui si legge solo per confronto fra file dello stesso
    brano: un brano mixato piu' piano non ha meno banda, ha meno livello.
    """
    loud = _synth(
        tmp_path / "loud.wav", "anoisesrc=color=white:amplitude=0.5:sample_rate=48000"
    )
    quiet = _synth(
        tmp_path / "quiet.wav", "anoisesrc=color=white:amplitude=0.25:sample_rate=48000"
    )
    loud_profile, quiet_profile = _profile(loud), _profile(quiet)
    for index in range(4):
        assert _band(loud_profile, index) - _band(quiet_profile, index) == pytest.approx(
            6.02, abs=0.5
        )


def test_band_limited_source_shows_the_drop(tmp_path):
    """Un taglio a 8 kHz si vede nelle bande alte, che e' il caso reale.

    Un master pubblicato dell'archivio ha banda utile fino a 8 kHz: il profilo
    deve rendere visibile quella differenza, non appiattirla.
    """
    full = _synth(
        tmp_path / "full.wav", "anoisesrc=color=white:amplitude=0.5:sample_rate=48000"
    )
    limited = tmp_path / "limited.wav"
    # Lo stesso contenuto passato per 16 kHz e riportato a 48: e' il caso reale
    # di una sorgente a banda limitata dentro un contenitore ad alta
    # risoluzione, non un filtro a pendenza dolce.
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-nostdin",
            "-i",
            str(full),
            "-af",
            "aresample=16000",
            "-ar",
            "48000",
            str(limited),
        ],
        capture_output=True,
        check=True,
    )
    full_profile, limited_profile = _profile(full), _profile(limited)
    # Sotto gli 8 kHz i due file si somigliano; sopra, il tagliato collassa.
    assert abs(_band(full_profile, 0) - _band(limited_profile, 0)) < 3
    assert _band(full_profile, 2) - _band(limited_profile, 2) > 20


def test_bands_above_nyquist_are_not_applicable(tmp_path):
    """Un 44,1 kHz non e' tagliato a 20 kHz: oltre Nyquist la banda non esiste.

    Mostrarla vuota farebbe leggere come difetto del file una proprieta' della
    sua frequenza di campionamento.
    """
    path = _synth(
        tmp_path / "cd.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=44100",
        rate=44100,
    )
    profile = _profile(path)
    assert profile["nyquist_hz"] == pytest.approx(22050)
    assert profile["bands"][-1]["from_hz"] == 20000
    assert profile["bands"][-1]["to_hz"] == 22050
    assert profile["bands"][-1]["dbfs"] is not None
    low_rate = _synth(
        tmp_path / "narrow.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=16000",
        rate=16000,
    )
    narrow = _profile(low_rate)
    # Nyquist a 8 kHz: le quattro bande superiori non sono applicabili.
    assert narrow["bands"][0]["dbfs"] is not None
    assert [band["dbfs"] for band in narrow["bands"][1:]] == [None, None, None, None]


def test_same_content_at_two_rates_matches_on_common_bands(tmp_path):
    """Lo spettro va calcolato alla frequenza nativa del file.

    Analizzare un 44,1 kHz a 48 kHz mostrerebbe il vuoto sopra 22,05 kHz e
    sarebbe letto come un taglio inesistente.
    """
    at_48 = _synth(
        tmp_path / "at48.wav", "anoisesrc=color=white:amplitude=0.5:sample_rate=48000"
    )
    at_44 = _synth(
        tmp_path / "at44.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=44100",
        rate=44100,
    )
    first, second = _profile(at_48), _profile(at_44)
    for index in range(3):
        assert _band(first, index) == pytest.approx(_band(second, index), abs=1.5)


def test_curve_ends_at_nyquist_and_never_beyond(tmp_path):
    path = _synth(
        tmp_path / "cd.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=44100",
        rate=44100,
    )
    profile = _profile(path)
    assert len(profile["curve"]) > 40
    assert profile["curve"][-1][0] <= profile["nyquist_hz"]
    assert profile["curve"][0][0] >= spectral.CURVE_MIN_HZ
    assert all(
        later[0] > earlier[0]
        for earlier, later in zip(profile["curve"], profile["curve"][1:], strict=False)
    )


def test_silent_leading_window_falls_back_to_the_start(tmp_path):
    """Un brano piu' corto del salto iniziale si misura comunque.

    La finestra parte a 15 secondi per evitare le introduzioni in dissolvenza:
    un file breve non deve per questo risultare non misurabile.
    """
    path = _synth(
        tmp_path / "short.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=48000",
        seconds=5,
    )
    profile = _profile(path)
    assert profile["status"] == "misurato"
    assert profile["window"]["skip_seconds"] == 0


def test_unmeasurable_files_raise_instead_of_failing_the_page(tmp_path):
    # Meno di quattro finestre di analisi non e' una media: 0,5 s a 48 kHz sono
    # 24000 campioni contro i 32768 che servono.
    too_short = _synth(
        tmp_path / "tiny.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=48000",
        seconds=0.5,
    )
    with pytest.raises(spectral.SpectralError):
        _profile(too_short)
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"RIFF....WAVEnot audio at all")
    with pytest.raises(spectral.SpectralError):
        _profile(broken)
    silent = _synth(tmp_path / "silent.wav", "anullsrc=sample_rate=48000")
    with pytest.raises(spectral.SpectralError):
        _profile(silent)


def test_profile_is_cached_per_content(tmp_path, monkeypatch):
    """Aprire due volte il pannello non decodifica due volte lo stesso file."""
    path = _synth(tmp_path / "tone.wav", "sine=frequency=1000:sample_rate=48000")
    _profile(path)
    hits = spectral._cached_profile.cache_info().hits
    _profile(path)
    assert spectral._cached_profile.cache_info().hits == hits + 1
    # Una diversa impronta e' un contenuto diverso, anche a parita' di percorso.
    calls = []
    original = spectral.native_sample_rate
    monkeypatch.setattr(
        spectral,
        "native_sample_rate",
        lambda target: (calls.append(target), original(target))[1],
    )
    spectral.band_profile(path, "altra-impronta")
    assert calls == [str(path)]


def test_declared_duration_does_not_drive_the_work(tmp_path):
    """La durata decodificata la impone la finestra, non l'intestazione.

    Una durata dichiarata enorme e' un valore non fidato: se guidasse il lavoro
    sarebbe un modo per far decodificare audio senza limite.
    """
    path = _synth(
        tmp_path / "long.wav",
        "anoisesrc=color=white:amplitude=0.5:sample_rate=48000",
        seconds=240,
    )
    profile = _profile(path)
    assert profile["window"]["seconds"] == spectral.WINDOW_SECONDS
    assert spectral.WINDOW_SECONDS <= 60


def test_measure_leaves_the_file_untouched(tmp_path):
    path = _synth(tmp_path / "tone.wav", "sine=frequency=1000:sample_rate=48000")
    before = path.read_bytes()
    _profile(path)
    assert path.read_bytes() == before
