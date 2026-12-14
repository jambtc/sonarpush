"""rights deposit register and proof documents (SIP-0038)

Revision ID: c3f8a2d19b47
Revises: b7d41c0ae512
Create Date: 2026-09-17 21:30:00.000000
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c3f8a2d19b47"
down_revision: str | None = "b7d41c0ae512"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _tracks(bind):
    return bind.execute(
        sa.text("SELECT id, catalog FROM tracks WHERE catalog IS NOT NULL")
    ).mappings()


def _stashed(bind) -> dict[int, dict]:
    """Depositi messi da parte da un downgrade precedente, l'ultimo per brano."""
    rows = bind.execute(
        sa.text(
            "SELECT subject, detail FROM audit_events "
            "WHERE kind = 'deposit.stashed' ORDER BY id"
        )
    ).mappings()
    return {int(row["subject"].split(":")[1]): json.loads(row["detail"]) for row in rows}


def _write(bind, track_id: int, catalog: dict) -> None:
    bind.execute(
        sa.text("UPDATE tracks SET catalog = CAST(:catalog AS json) WHERE id = :id"),
        {"id": track_id, "catalog": json.dumps(catalog, ensure_ascii=False)},
    )


def upgrade() -> None:
    op.create_table(
        "rights_documents",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("track_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("document_date", sa.Date(), nullable=True),
        sa.Column("media_id", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["media_id"], ["track_media.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_rights_documents_track_id"),
        "rights_documents",
        ["track_id"],
        unique=False,
    )

    # Travaso dei due campi liberi nel deposito strutturato. Il codice diventa
    # l'ID della pratica; il flag a tre stati diventa lo stato della pratica,
    # e "non dichiarato" resta senza stato invece di inventarne uno.
    bind = op.get_bind()
    stashed = _stashed(bind)
    for row in list(_tracks(bind)):
        catalog = row["catalog"] or {}
        # Un deposito gia' compilato e messo da parte da un downgrade torna
        # intero: ricostruirlo dai due campi legacy perderebbe ente, mandato,
        # date e ID opera, che il modello vecchio non sa tenere.
        if row["id"] in stashed:
            _write(bind, row["id"], {**catalog, "deposit": stashed[row["id"]]})
            continue
        code = (catalog.get("deposit_code") or "").strip()
        flag = catalog.get("deposited")
        if not code and flag is None:
            continue
        deposit = dict(catalog.get("deposit") or {})
        deposit.setdefault("deposit_id", code)
        if flag is True:
            deposit.setdefault("state", "completato")
        elif flag is False:
            deposit.setdefault("state", "da_avviare")
        _write(bind, row["id"], {**catalog, "deposit": deposit})


def downgrade() -> None:
    bind = op.get_bind()
    for row in list(_tracks(bind)):
        catalog = row["catalog"] or {}
        deposit = catalog.get("deposit")
        if not deposit:
            continue
        restored = {**catalog}
        # I valori tornano dove stavano: chi annulla la migrazione ritrova il
        # codice e il flag, non un deposito che il modello precedente ignora.
        if deposit.get("deposit_id"):
            restored["deposit_code"] = deposit["deposit_id"]
        state = deposit.get("state")
        if state == "completato":
            restored["deposited"] = True
        elif state == "da_avviare":
            restored["deposited"] = False
        restored.pop("deposit", None)
        # Il modello precedente rifiuta le chiavi che non conosce, quindi il
        # deposito deve uscire dal catalogo. Non si perde: finisce nell'audit,
        # che e' append-only, e il prossimo upgrade lo rimette dov'era.
        bind.execute(
            sa.text(
                "INSERT INTO audit_events (kind, subject, detail) "
                "VALUES ('deposit.stashed', :subject, :detail)"
            ),
            {
                "subject": f"track:{row['id']}",
                "detail": json.dumps(deposit, ensure_ascii=False),
            },
        )
        _write(bind, row["id"], restored)

    op.drop_index(op.f("ix_rights_documents_track_id"), table_name="rights_documents")
    op.drop_table("rights_documents")
