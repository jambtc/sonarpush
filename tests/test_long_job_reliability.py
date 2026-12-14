"""SIP-0074: il contratto non scade per un inciampo, e i guasti dicono perché."""

from __future__ import annotations

import pytest

from app.config import Settings, get_settings
from app.services import generation_runner as runner
from app.services.generation_runner import Interrupted
from app.services.music_analysis import (
    FAILURE_MARKER,
    FAILURE_REASON_CHARS,
    failure_message,
    failure_reason,
)

_ABSENT = object()


class _Stop:
    """Fa girare il ciclo del battito un numero esatto di volte, senza attese.

    Il battito reale dorme quanto l'intervallo configurato: pilotarlo da qui
    rende il test deterministico e immediato.
    """

    def __init__(self, iterations: int) -> None:
        self.left = iterations

    def wait(self, _seconds: float) -> bool:
        if self.left <= 0:
            return True
        self.left -= 1
        return False

    def is_set(self) -> bool:
        return False

    def set(self) -> None:
        self.left = 0


class _Job:
    def __init__(self, token: str = "t", state: str = "running") -> None:
        self.token, self.state = token, state
        self.heartbeat_at = self.lease_until = None


class _Session:
    def __init__(self, owner: _Factory) -> None:
        self.owner = owner

    def __enter__(self) -> _Session:
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def scalar(self, _statement: object) -> _Job | None:
        owner = self.owner
        owner.attempts += 1
        index = owner.attempts - 1
        if index < len(owner.pattern) and owner.pattern[index]:
            raise RuntimeError("database non raggiungibile")
        return owner.job

    def commit(self) -> None:
        self.owner.renewals += 1


class _Factory:
    """Sessione finta: `pattern` dice a quali tentativi inciampare."""

    def __init__(self, pattern: tuple[bool, ...] = (), job: object = _ABSENT) -> None:
        self.pattern = list(pattern)
        self.job = _Job() if job is _ABSENT else job
        self.attempts = self.renewals = 0

    def __call__(self) -> _Session:
        return _Session(self)


def _guard(factory: _Factory, iterations: int) -> runner.Guard:
    guard = runner.Guard(factory, 1, "t")
    guard.stop = _Stop(iterations)  # type: ignore[assignment]
    guard.check = lambda: None  # type: ignore[method-assign]
    return guard


def test_lease_default_covers_the_longest_measured_job():
    """93 secondi misurati per l'analisi dello stile: 120 non bastavano."""
    lease = Settings.model_fields["sp_generation_lease_sec"].default
    heartbeat = Settings.model_fields["sp_generation_heartbeat_sec"].default
    assert lease == 300
    assert lease >= 3 * heartbeat
    assert lease >= 3 * 93


def test_the_running_configuration_keeps_the_lease_invariant():
    settings = get_settings()
    assert settings.sp_generation_lease_sec >= 3 * settings.sp_generation_heartbeat_sec


def test_a_single_glitch_does_not_stop_the_heartbeat():
    factory = _Factory(pattern=(True,))
    guard = _guard(factory, iterations=2)
    guard.heartbeat()
    assert factory.attempts == 2
    assert factory.renewals == 1
    assert not guard.failed.is_set()


def test_a_successful_beat_resets_the_glitch_count():
    """Inciampi distanti non sono un database perso: non devono sommarsi."""
    factory = _Factory(pattern=(True, False, True, False, True, False))
    guard = _guard(factory, iterations=6)
    guard.heartbeat()
    assert factory.attempts == 6
    assert factory.renewals == 3
    assert not guard.failed.is_set()


def test_glitches_in_a_row_beyond_the_limit_give_up():
    factory = _Factory(pattern=(True,) * runner.HEARTBEAT_GLITCH_LIMIT)
    guard = _guard(factory, iterations=10)
    guard.heartbeat()
    assert factory.attempts == runner.HEARTBEAT_GLITCH_LIMIT
    assert factory.renewals == 0
    assert guard.failed.is_set()


def test_a_real_interruption_stops_at_the_first_beat():
    factory = _Factory()
    guard = _guard(factory, iterations=5)

    def revoked() -> None:
        raise Interrupted("Job cancelled or reclaimed")

    guard.check = revoked  # type: ignore[method-assign]
    guard.heartbeat()
    assert factory.attempts == 0
    assert guard.failed.is_set()


def test_a_vanished_job_stops_without_retrying_forever():
    factory = _Factory(job=None)
    guard = _guard(factory, iterations=5)
    guard.heartbeat()
    assert factory.attempts == 1
    assert factory.renewals == 0
    assert not guard.failed.is_set()


def test_a_reclaimed_token_stops_the_beat():
    factory = _Factory(job=_Job(token="altro"))
    guard = _guard(factory, iterations=5)
    guard.heartbeat()
    assert factory.attempts == 1
    assert factory.renewals == 0


@pytest.mark.parametrize(
    ("code", "expected"),
    [(-9, "probabile memoria esaurita"), (-15, "segnale 15")],
)
def test_a_killed_process_is_told_apart_from_one_that_failed(code, expected):
    message = failure_message(code, "")
    assert "interrotta dal sistema" in message
    assert expected in message


def test_the_reported_cause_reaches_the_message():
    stderr = f"{FAILURE_MARKER} MemoryError: niente memoria"
    assert "MemoryError" in failure_message(1, stderr)


def test_library_warnings_do_not_displace_the_real_cause():
    """librosa e soundfile scrivono prima che l'analisi fallisca."""
    stderr = (
        "UserWarning: PySoundFile failed. Trying audioread instead.\n"
        "FutureWarning: deprecated and slated for removal\n"
        f"{FAILURE_MARKER} ValueError: master troppo breve\n"
    )
    message = failure_message(1, stderr)
    assert "master troppo breve" in message
    assert "PySoundFile" not in message
    assert "FutureWarning" not in message


def test_an_unmarked_stderr_falls_back_to_the_plain_sentence():
    """Solo warning e nessuna causa marcata: non si riporta rumore."""
    for stderr in ("", None, "UserWarning: qualcosa di innocuo"):
        assert failure_message(1, stderr) == "Analisi musicale locale fallita."


def test_file_paths_never_reach_the_card():
    reason = failure_reason(
        FileNotFoundError("file assente: /track-archive/9697fb9f/master.wav")
    )
    assert "/track-archive" not in reason
    assert "FileNotFoundError" in reason
    marked = f"{FAILURE_MARKER} {failure_reason(OSError('boom /var/secret/key.pem'))}"
    assert "/var/secret" not in failure_message(1, marked)


def test_the_cause_is_one_line_and_bounded():
    reason = failure_reason(RuntimeError("riga uno\nriga due " + "x" * 400))
    assert "\n" not in reason
    assert len(reason) <= FAILURE_REASON_CHARS
