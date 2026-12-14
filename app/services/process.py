"""Cancellable subprocess execution scoped to a generation attempt."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

from app.config import get_settings
from app.services import vault

checkpoint: ContextVar[Callable[[], None] | None] = ContextVar("checkpoint", default=None)


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    timeout = kwargs.pop("timeout", get_settings().sp_render_timeout_sec)
    on_tick = kwargs.pop("_on_tick", None)
    check = checkpoint.get()
    if check is None:
        return subprocess.run(
            command, timeout=timeout, **kwargs
        )
    check()
    # Files avoid PIPE deadlock and unbounded buffering while checking cancellation.
    with (
        tempfile.TemporaryFile(dir=vault.temporary_root()) as out,
        tempfile.TemporaryFile(dir=vault.temporary_root()) as err,
    ):
        process = subprocess.Popen(
            [
                sys.executable,
                str(Path(__file__).with_name("media_child.py")),
                str(os.getpid()),
                *command,
            ],
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        started = time.monotonic()
        deadline = started + timeout
        try:
            while process.poll() is None:
                check()
                if on_tick is not None:
                    on_tick(time.monotonic() - started)
                if time.monotonic() > deadline:
                    raise TimeoutError("Media processing timed out")
                time.sleep(0.2)
            check()
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(
                command,
                process.returncode,
                out.read().decode(errors="replace"),
                err.read().decode(errors="replace"),
            )
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
