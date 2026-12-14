"""Comandi amministrativi invocati dall'entrypoint e a mano.

    docker compose exec api python -m app.cli ensure-admin
    docker compose exec api python -m app.cli purge-all

Lo schema non si applica da qui: e' Alembic a farlo (`alembic upgrade head`).
"""

from __future__ import annotations

import sys

from app.config import get_settings
from app.db import SessionLocal
from app.models import Asset, AssetState, User
from app.services import vault
from app.services.security import hash_password


def ensure_admin() -> None:
    settings = get_settings()
    with SessionLocal() as session:
        if session.query(User).count():
            return
        session.add(
            User(
                email=settings.sp_admin_email,
                password_hash=hash_password(settings.sp_admin_password),
            )
        )
        session.commit()
        print(f"utente iniziale creato: {settings.sp_admin_email}")


def purge_all() -> None:
    """Distrugge ogni asset presente nel vault. Operazione irreversibile."""
    count = 0
    with SessionLocal() as session:
        assets = (
            session.query(Asset).filter(Asset.storage_path.isnot(None)).all()
        )
        for asset in assets:
            vault.destroy(asset.storage_path)
            asset.storage_path = None
            asset.state = AssetState.PURGED
            count += 1
        session.commit()

    for path in vault.orphan_files():
        vault.destroy(path)
        count += 1

    print(f"{count} file distrutti")


def prepare_stems_model() -> None:
    from app.services.stems import prepare_model

    path = prepare_model()
    print(f"pesi Demucs verificati: {path}")


COMMANDS = {
    "ensure-admin": ensure_admin,
    "purge-all": purge_all,
    "prepare-stems-model": prepare_stems_model,
}


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"comandi: {', '.join(COMMANDS)}")
        return 1
    COMMANDS[sys.argv[1]]()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
