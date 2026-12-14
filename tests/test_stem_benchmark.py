"""Benchmark model allowlist and integrity gate; no neural inference/download."""

import hashlib

import pytest

from app.services import stem_benchmark as bench
from app.services.stem_backing import BackingError


def test_only_known_models_are_allowed(tmp_path):
    with pytest.raises(BackingError, match="non ammesso"):
        bench.verified_checkpoint(tmp_path, "../../untrusted")


def test_missing_weights_are_rejected(tmp_path):
    with pytest.raises(BackingError, match="assente"):
        bench.verified_checkpoint(tmp_path, "sax-riley-v3")


def test_size_and_full_hash_must_match(tmp_path, monkeypatch):
    data = b"pinned benchmark weights"
    monkeypatch.setitem(
        bench.MODELS,
        "fixture",
        ("model.th", hashlib.sha256(data).hexdigest(), len(data), "Sax"),
    )
    path = tmp_path / "model.th"
    path.write_bytes(data)
    assert bench.verified_checkpoint(tmp_path, "fixture") == path
    path.write_bytes(data[:-1] + b"X")
    with pytest.raises(BackingError, match="SHA-256"):
        bench.verified_checkpoint(tmp_path, "fixture")
    path.write_bytes(b"truncated")
    with pytest.raises(BackingError, match="dimensione"):
        bench.verified_checkpoint(tmp_path, "fixture")


@pytest.mark.parametrize(
    "model,target,expected",
    [
        ("baseline-six", None, "other"),
        ("sax-riley-v3", None, "Sax"),
        ("baseline-six", "piano", "piano"),
        ("baseline-six", "guitar", "guitar"),
        ("sax-riley-v3", "Sax", "Sax"),
        ("guitar-ft", None, "guitar"),
        ("guitar-ft", "guitar", "guitar"),
    ],
)
def test_target_selection_preserves_defaults_and_allows_real_outputs(
    model, target, expected
):
    assert bench.target_for(model, target) == expected


@pytest.mark.parametrize(
    "model,target",
    [
        ("sax-riley-v3", "piano"),
        ("baseline-six", "Sax"),
        ("baseline-six", "acoustic-guitar"),
        ("baseline-six", "../../file"),
        ("unknown", "piano"),
        ("guitar-ft", "piano"),
        ("guitar-ft", "acoustic-guitar"),
        ("guitar-ft", "electric-guitar"),
    ],
)
def test_target_selection_rejects_unsupported_or_fictitious_instruments(model, target):
    with pytest.raises(BackingError):
        bench.target_for(model, target)


@pytest.mark.parametrize("fault", ["missing", "wrong_key", "shape", "object", "nan"])
def test_guitar_state_rejects_corrupted_or_incompatible_tensors(fault):
    import torch

    model = torch.nn.Linear(2, 1)
    state = {key: value.clone() for key, value in model.state_dict().items()}
    if fault == "missing":
        package = {}
    else:
        if fault == "wrong_key":
            state["extra"] = torch.zeros(1)
        elif fault == "shape":
            state["weight"] = torch.zeros(1, 3)
        elif fault == "object":
            state["weight"] = "not a tensor"
        elif fault == "nan":
            state["weight"][0, 0] = float("nan")
        package = {"model_state_dict": state}
    before = model.weight.detach().clone()
    with pytest.raises(BackingError):
        bench.apply_guitar_state(model, package)
    assert torch.equal(model.weight, before)


def test_guitar_state_loads_matching_tensor_state():
    import torch

    model = torch.nn.Linear(2, 1)
    state = {"weight": torch.full((1, 2), 0.25), "bias": torch.zeros(1)}
    bench.apply_guitar_state(model, {"model_state_dict": state})
    assert model(torch.ones(2)).item() == pytest.approx(0.5)


@pytest.mark.parametrize("model", ["baseline-six", "sax-riley-v3", "guitar-ft"])
def test_upstream_input_scale_is_restored_after_inference(model):
    import torch

    wav = torch.tensor([[0.1, 0.3, -0.2, 0.5], [0.2, 0.4, -0.1, 0.6]])
    normalized, mean, scale = bench.inference_input(wav, model)
    torch.testing.assert_close(normalized * scale + mean, wav)
    if model == "guitar-ft":
        assert normalized is wav
        assert mean == 0 and scale == 1
    else:
        assert not torch.equal(normalized, wav)


def test_silent_input_is_rejected_before_inference():
    import torch

    with pytest.raises(BackingError, match="silenzioso"):
        bench.inference_input(torch.zeros(2, 8), "guitar-ft")
