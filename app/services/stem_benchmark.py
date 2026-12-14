"""Offline CPU benchmark for allowlisted specialist weights (SIP-0071).

Operator-only CLI. No model downloads, application jobs, database or public API.
Run in a network-isolated container with only excerpt/model/output mounts.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import resource
import time
from fractions import Fraction
from importlib.metadata import version
from pathlib import Path

from app.services import stems
from app.services.stem_backing import BackingError, subtract

SAX_REVISION = "21b4b76b6544aa157db6ed34b9e062674e4d5f16"
SAX_FILENAME = "filosax_demucs_v3_14.22_SDR.th"
SAX_SHA256 = "4a801bc00f0e21d476edef1d9fa25dbcb088e3bae0a4092e590167ae26dbe360"
SAX_SIZE = 74_553_707
GUITAR_REVISION = "9d3ade84a6985d8e8d3cd50ba87288fc9570e2c4"
GUITAR_FILENAME = "guitar_htdemucs_6s.pt"
GUITAR_SHA256 = "4fde369e41582ba5c2759b6ab926a44af467c64d4566bf914374ab267b19260e"
GUITAR_SIZE = 329_654_071
MODELS = {
    "sax-riley-v3": (SAX_FILENAME, SAX_SHA256, SAX_SIZE, "Sax"),
    "baseline-six": (stems.MODEL_FILENAME, stems.MODEL_SHA256, stems.MODEL_SIZE, "other"),
    "guitar-ft": (GUITAR_FILENAME, GUITAR_SHA256, GUITAR_SIZE, "guitar"),
}


def target_for(model_name: str, target: str | None = None) -> str:
    if model_name not in MODELS:
        raise BackingError("Modello benchmark non ammesso.")
    selected = MODELS[model_name][3] if target is None else target
    supported = {
        "sax-riley-v3": ("Sax",),
        "guitar-ft": ("guitar",),
        "baseline-six": stems.STEM_NAMES,
    }[model_name]
    if selected not in supported:
        raise BackingError("Strumento non supportato dal modello scelto.")
    return selected


def verified_checkpoint(directory: Path, model_name: str) -> Path:
    if model_name not in MODELS:
        raise BackingError("Modello benchmark non ammesso.")
    filename, expected_hash, expected_size, _ = MODELS[model_name]
    path = directory / filename
    if not path.is_file() or path.stat().st_size != expected_size:
        raise BackingError("Checkpoint assente o dimensione non valida.")
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != expected_hash:
        raise BackingError("Checkpoint con SHA-256 non valido.")
    return path


def apply_guitar_state(model, package: dict) -> None:
    """Admit only a tensor state matching the already verified base architecture."""
    import torch

    state = package.get("model_state_dict")
    expected = model.state_dict()
    if not isinstance(state, dict) or set(state) != set(expected):
        raise BackingError("Pesi chitarra incompatibili con l'architettura verificata.")
    for key, value in state.items():
        if (
            not isinstance(value, torch.Tensor)
            or value.shape != expected[key].shape
            or not torch.isfinite(value).all()
        ):
            raise BackingError("Tensori del modello chitarra non validi.")
    model.load_state_dict(state, strict=True)


def inference_input(wav, model_name: str):
    """Follow each upstream input contract while restoring original output scale."""
    import torch

    reference = wav.mean(0)
    deviation = reference.std()
    if not torch.isfinite(deviation) or deviation <= 1e-8:
        raise BackingError("Estratto silenzioso o privo di variazione.")
    if model_name == "guitar-ft":
        return wav, 0.0, 1.0
    mean = reference.mean()
    return (wav - mean) / deviation, mean, deviation


def benchmark(
    source: Path,
    model_directory: Path,
    model_name: str,
    output: Path,
    target: str | None = None,
) -> dict:
    import numpy as np
    import soundfile as sf
    import torch
    from demucs.apply import apply_model
    from demucs.hdemucs import HDemucs
    from demucs.htdemucs import HTDemucs
    from demucs.states import load_model

    target = target_for(model_name, target)
    checkpoint = verified_checkpoint(model_directory, model_name)
    with sf.SoundFile(source) as audio:
        rate = audio.samplerate
        if rate != 44100 or audio.channels != 2 or not 0 < audio.frames <= 30 * rate:
            raise BackingError(
                "Usare un estratto WAV stereo 44.1 kHz di massimo 30 secondi."
            )
        samples = audio.read(dtype="float32", always_2d=True)
    if not np.isfinite(samples).all():
        raise BackingError("Estratto con campioni non validi.")
    architecture_checkpoint = (
        verified_checkpoint(model_directory, "baseline-six")
        if model_name == "guitar-ft"
        else checkpoint
    )
    klass = HDemucs if model_name == "sax-riley-v3" else HTDemucs
    allowed_classes = [klass] if model_name == "sax-riley-v3" else [klass, Fraction]
    expected_globals = {f"{item.__module__}.{item.__name__}" for item in allowed_classes}
    if (
        set(torch.serialization.get_unsafe_globals_in_checkpoint(architecture_checkpoint))
        != expected_globals
    ):
        raise BackingError("Checkpoint con classi non ammesse.")
    torch.set_num_threads(2)
    wall_started, cpu_started = time.monotonic(), time.process_time()
    with torch.serialization.safe_globals(allowed_classes):
        package = torch.load(
            architecture_checkpoint, map_location="cpu", weights_only=True
        )
    if package.get("klass") is not klass:
        raise BackingError("Architettura del checkpoint non ammessa.")
    model = load_model(package, strict=True)
    if model_name == "guitar-ft":
        if torch.serialization.get_unsafe_globals_in_checkpoint(checkpoint):
            raise BackingError("Checkpoint chitarra con classi non ammesse.")
        fine_tuned = torch.load(checkpoint, map_location="cpu", weights_only=True)
        apply_guitar_state(model, fine_tuned)
        del fine_tuned
    expected_sources = (
        ["Sax", "BackingMono"]
        if model_name == "sax-riley-v3"
        else ["drums", "bass", "other", "vocals", "guitar", "piano"]
    )
    if model.sources != expected_sources or model.samplerate != rate:
        raise BackingError("Sorgenti del checkpoint non compatibili.")
    torch.manual_seed(0)
    np.random.seed(0)
    random.seed(0)
    model.eval()
    wav = torch.from_numpy(samples.T.copy())
    model_input, mean, deviation = inference_input(wav, model_name)
    with torch.inference_mode():
        separated = apply_model(
            model,
            model_input[None],
            device="cpu",
            shifts=1,
            split=True,
            overlap=0.25,
            segment=6,
            progress=True,
        )[0]
        separated = separated * deviation + mean
    isolated = separated[model.sources.index(target)].T.cpu().numpy()
    if isolated.shape != samples.shape or not np.isfinite(isolated).all():
        raise BackingError("Risultato del modello non valido.")
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    original = output / "original.wav"
    stem = output / f"{target.lower()}.wav"
    # The baseline already computes every source; retain unscaled outputs so
    # further listening/minus-instrument comparisons do not need new inference.
    outputs = {target.lower(): isolated}
    if model_name == "baseline-six":
        outputs = {
            name: separated[index].T.cpu().numpy()
            for index, name in enumerate(model.sources)
        }
    if any(
        audio.shape != samples.shape or not np.isfinite(audio).all()
        for audio in outputs.values()
    ):
        raise BackingError("Risultato del modello non valido.")
    files = [
        (original, samples),
        *((output / f"{name}.wav", audio) for name, audio in outputs.items()),
    ]
    for path, audio in files:
        sf.write(path, audio, rate, subtype="FLOAT")
        path.chmod(0o600)
    separation_seconds = time.monotonic() - wall_started
    report = {
        "model": model_name,
        "checkpoint_sha256": MODELS[model_name][1],
        "checkpoint_revision": {
            "sax-riley-v3": SAX_REVISION,
            "guitar-ft": GUITAR_REVISION,
        }.get(model_name),
        "architecture_checkpoint_sha256": (
            stems.MODEL_SHA256 if model_name == "guitar-ft" else MODELS[model_name][1]
        ),
        "target": target,
        "stem_files": {name: f"{name}.wav" for name in outputs},
        "profile": {
            "shifts": 1,
            "overlap": 0.25,
            "segment": 6,
            "threads": 2,
            "seed": 0,
            "input_normalization": "none"
            if model_name == "guitar-ft"
            else "demucs-reference",
        },
        "demucs": version("demucs"),
        "torch": torch.__version__,
        "separation_seconds": separation_seconds,
        "separation_cpu_seconds": time.process_time() - cpu_started,
        "peak_memory_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "backing": subtract(original, stem, output / "without-instrument.wav"),
        "quality_evaluation": "pending listening; no reference stems / no SDR",
    }
    report_path = output / "report.json"
    report_path.write_text(json.dumps(report, indent=2))
    report_path.chmod(0o600)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark stem CPU locale, senza rete.")
    parser.add_argument("--model", choices=MODELS, required=True)
    parser.add_argument("--target", choices=(*stems.STEM_NAMES, "Sax"))
    parser.add_argument("--models-dir", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            benchmark(args.source, args.models_dir, args.model, args.output, args.target),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
