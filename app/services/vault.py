"""Asset Vault: ciclo di vita effimero degli upload (SIP-0005).

Regola: un file entra nel vault, viene consumato dai job, e viene distrutto.
Non esiste un percorso di codice che lo copi fuori dal vault, e nessuna API
lo restituisce al client.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.config import get_settings


class VaultError(RuntimeError):
    pass


@dataclass(frozen=True)
class StoredFile:
    path: Path
    size_bytes: int
    sha256: str
    expires_at: datetime


def vault_root() -> Path:
    root = Path(get_settings().sp_vault_path)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def store(stream, original_filename: str) -> StoredFile:
    """Scrive uno stream nel vault calcolando il digest in un solo passaggio.

    Il nome sul disco e' un UUID: il nome originale resta solo in database.
    Un filename fornito dall'utente non tocca mai il filesystem, cosi' non
    esiste path traversal da difendere.
    """
    settings = get_settings()
    max_bytes = settings.sp_vault_max_upload_mb * 1024 * 1024

    suffix = Path(original_filename).suffix.lower()[:16]
    target = vault_root() / f"{uuid.uuid4().hex}{suffix}"

    digest = hashlib.sha256()
    size = 0

    try:
        with open(target, "wb") as fh:
            os.chmod(target, 0o600)
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > max_bytes:
                    raise VaultError(
                        f"upload oltre il limite di {settings.sp_vault_max_upload_mb} MB"
                    )
                digest.update(chunk)
                fh.write(chunk)
    except Exception:
        # Un upload interrotto lascerebbe un file parziale nel vault senza
        # nessuna riga in database che lo referenzi: nessuno lo purgherebbe.
        destroy(target)
        raise

    return StoredFile(
        path=target,
        size_bytes=size,
        sha256=digest.hexdigest(),
        expires_at=datetime.now(UTC) + timedelta(hours=settings.sp_vault_ttl_hours),
    )


def destroy(path: Path | str | None) -> bool:
    """Sovrascrive e rimuove il file. Idempotente.

    Ritorna True se al termine il path non esiste piu', anche quando non
    esisteva gia' prima: il chiamante vuole sapere che l'asset non c'e', non
    chi lo ha rimosso.
    """
    if path is None:
        return True

    target = Path(path)
    if not target.exists():
        return True

    passes = max(1, get_settings().sp_vault_shred_passes)
    shred = shutil.which("shred")

    if shred:
        result = subprocess.run(
            [shred, "-u", "-z", "-n", str(passes), str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and not target.exists():
            return True

    # Fallback: shred assente (filesystem o immagine minimale). Sovrascrittura
    # manuale e unlink. Non equivale a shred su ogni filesystem, ma e' sempre
    # meglio di un unlink secco.
    try:
        length = target.stat().st_size
        with open(target, "r+b", buffering=0) as fh:
            for _ in range(passes):
                fh.seek(0)
                fh.write(os.urandom(length))
                fh.flush()
                os.fsync(fh.fileno())
        target.unlink()
    except FileNotFoundError:
        return True
    except OSError as exc:
        raise VaultError(f"impossibile distruggere {target}: {exc}") from exc

    return not target.exists()


def orphan_files() -> list[Path]:
    """File nella radice del vault.

    Solo i file: `.staging` e' una directory e resta fuori, altrimenti lo
    sweep cancellerebbe la parte multipart di un upload in corso.
    """
    return [p for p in vault_root().iterdir() if p.is_file()]


def staging_root() -> Path:
    """Directory dei file temporanei del parser multipart.

    Starlette scarica su disco le parti oltre ~1 MB. Tenerle qui invece che in
    `/tmp` fa si' che il contenuto di un upload non lasci mai il volume del
    vault (SIP-0005).
    """
    root = vault_root() / ".staging"
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    return root


def prune_staging_dirs(max_age_seconds: int) -> int:
    """Rimuove le directory vuote lasciate in staging.

    Il pool di `multiprocessing` di Celery crea una `pymp-*` dentro TMPDIR a
    ogni avvio e non sempre la ripulisce: una directory vuota non occupa
    spazio ma consuma un inode, e con i riavvii si accumulano.

    Rimuove solo le directory **vuote**: `rmdir` fallisce se dentro c'e'
    qualcosa, che e' la garanzia di non toccare un upload in corso.
    """
    cutoff = time.time() - max_age_seconds
    removed = 0

    for path in staging_root().iterdir():
        if not path.is_dir():
            continue
        try:
            if path.stat().st_mtime >= cutoff:
                continue
            path.rmdir()
            removed += 1
        except (FileNotFoundError, OSError):
            continue

    return removed


def stale_staging_files(max_age_seconds: int) -> list[Path]:
    """File di staging piu' vecchi della soglia.

    Normalmente Starlette li chiude e rimuove da solo. Restano indietro quando
    il processo muore a meta' richiesta: un upload non dura ore, quindi tutto
    cio' che e' piu' vecchio della soglia e' residuo.
    """
    cutoff = time.time() - max_age_seconds
    stale = []
    for path in staging_root().iterdir():
        if not path.is_file():
            continue
        try:
            if path.stat().st_mtime < cutoff:
                stale.append(path)
        except FileNotFoundError:
            continue
    return stale


def job_directory(job_id: int, token: str) -> Path:
    if job_id < 1 or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
        raise VaultError("invalid generation workspace identity")
    path = staging_root() / f"job-{job_id}-{token}"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def remove_job_directory(path: Path) -> None:
    if path.parent != staging_root() or not path.name.startswith("job-"):
        raise VaultError("invalid generation workspace")
    if path.exists():
        for file in path.rglob("*"):
            if file.is_file():
                destroy(file)
        shutil.rmtree(path, ignore_errors=True)


active_workspace: ContextVar[Path | None] = ContextVar("vault_workspace", default=None)


def temporary_root() -> Path:
    """Keep every intermediate inside the current leased generation workspace."""
    return active_workspace.get() or staging_root()
