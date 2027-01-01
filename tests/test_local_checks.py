"""Exercise local CI lifecycle without granting tests access to a Docker socket."""

from __future__ import annotations

import json
import signal
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-local.sh"
FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["CHECK_TRACE"], "a") as out:
    out.write(json.dumps(args) + "\\n")
step = ("build" if "build" in args else
        "frontend" if args[-1:] == ["frontend"] else
        "api" if args[-1:] == ["api"] else
        "startup" if "up" in args else
        "cleanup" if "down" in args else "")
if step == os.environ.get("CHECK_BLOCK"):
    Path(os.environ["CHECK_READY"]).touch()
    parent = os.getppid()
    while os.getppid() == parent:
        time.sleep(0.1)
if step and step == os.environ.get("CHECK_FAIL"):
    sys.exit(23)
if step == "cleanup" and os.environ.get("CHECK_BAD_CLEANUP"):
    sys.exit(17)
"""


@pytest.fixture
def runner(tmp_path, monkeypatch):
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    docker.write_text(FAKE_DOCKER)
    # /tmp may be noexec: import a Bash function that interprets the stub.
    monkeypatch.setenv("CHECK_FAKE_DOCKER", str(docker))
    monkeypatch.setenv("BASH_FUNC_docker%%",
                       '() { python3 "$CHECK_FAKE_DOCKER" "$@"; }')
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("CHECK_TRACE", str(tmp_path / "trace.jsonl"))
    monkeypatch.setenv("CHECK_READY", str(tmp_path / "ready"))
    # Deliberately hostile inherited Compose settings must not select app services.
    monkeypatch.setenv("COMPOSE_FILE", "/nonexistent/application.yml")
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "application")
    return tmp_path


def evidence(root):
    directories = list(root.glob("sonarpush-check.*"))
    assert len(directories) == 1
    directory = directories[0]
    calls = [json.loads(line) for line in (root / "trace.jsonl").read_text().splitlines()]
    run_id = (directory / "run-id").read_text().strip()
    assert run_id.startswith("sptest-")
    assert all(call[call.index("-p") + 1] == run_id for call in calls)
    configs = [call for call in calls if "config" in call]
    assert len(configs) == 2
    operations = [call for call in calls if "config" not in call]
    assert all(call[call.index("--env-file") + 1] == "/dev/null" for call in operations)
    assert all(call[call.index("-f") + 1].endswith("/.docker/ci/compose.yml")
               for call in operations)
    cleanup = [call for call in calls if "down" in call]
    assert len(cleanup) == 1
    assert "--volumes" in cleanup[0] and "--rmi" in cleanup[0]
    assert not any("prune" in call for call in calls)
    return directory, calls


@pytest.mark.parametrize("failure", ["", "build", "frontend", "startup", "api"])
def test_local_ci_always_cleans_its_own_project(runner, monkeypatch, failure):
    monkeypatch.setenv("CHECK_FAIL", failure)
    result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, timeout=15)
    assert result.returncode == (23 if failure else 0)
    directory, calls = evidence(runner)
    assert int((directory / "exit-code").read_text()) == result.returncode
    assert (directory / "services.log").exists()
    assert (directory / "cleanup.log").exists()
    if not failure:
        runs = [call for call in calls if "run" in call]
        assert len(runs) == 2 and all("--rm" in call for call in runs)


@pytest.mark.parametrize("failed_test", [False, True])
def test_local_ci_reports_cleanup_failure(runner, monkeypatch, failed_test):
    monkeypatch.setenv("CHECK_BAD_CLEANUP", "1")
    if failed_test:
        monkeypatch.setenv("CHECK_FAIL", "api")
    result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, timeout=15)
    assert result.returncode == (23 if failed_test else 1)
    directory, _ = evidence(runner)
    assert b"Cleanup or evidence capture failed" in result.stderr
    assert int((directory / "exit-code").read_text()) == result.returncode


def test_local_ci_sigterm_cleans_partial_run(runner, monkeypatch):
    monkeypatch.setenv("CHECK_BLOCK", "build")
    process = subprocess.Popen(
        ["bash", str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while not (runner / "ready").exists():
            assert process.poll() is None
            if time.monotonic() >= deadline:
                pytest.fail("Runner did not reach blocked build")
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=10)
        assert process.returncode == 143
        directory, _ = evidence(runner)
        assert (directory / "exit-code").read_text().strip() == "143"
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)


def test_local_ci_concurrent_runs_keep_separate_projects(runner, monkeypatch):
    first, second = runner / "first", runner / "second"
    first.mkdir()
    second.mkdir()
    monkeypatch.setenv("TMPDIR", str(first))
    monkeypatch.setenv("CHECK_TRACE", str(first / "trace.jsonl"))
    monkeypatch.setenv("CHECK_READY", str(first / "ready"))
    monkeypatch.setenv("CHECK_BLOCK", "build")
    process = subprocess.Popen(
        ["bash", str(SCRIPT)], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while not (first / "ready").exists():
            assert process.poll() is None
            if time.monotonic() >= deadline:
                pytest.fail("First runner did not reach blocked build")
            time.sleep(0.02)
        monkeypatch.delenv("CHECK_BLOCK")
        monkeypatch.setenv("TMPDIR", str(second))
        monkeypatch.setenv("CHECK_TRACE", str(second / "trace.jsonl"))
        result = subprocess.run(["bash", str(SCRIPT)], capture_output=True, timeout=15)
        assert result.returncode == 0
        assert process.poll() is None
        process.send_signal(signal.SIGTERM)
        process.communicate(timeout=10)
        assert process.returncode == 143
        one, _ = evidence(first)
        two, _ = evidence(second)
        assert (one / "run-id").read_text() != (two / "run-id").read_text()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)
