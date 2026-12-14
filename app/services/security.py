"""Hashing delle password (SIP-0006).

Si usa `bcrypt` direttamente invece di passlib: passlib 1.7.x non e' piu'
manutenuto e la sua rilevazione del backend si rompe con bcrypt >= 4.1.
"""

from __future__ import annotations

import bcrypt

# bcrypt tronca silenziosamente oltre 72 byte. Rifiutare e' meglio che
# accettare una password di cui solo il prefisso conta davvero.
MAX_PASSWORD_BYTES = 72


class PasswordTooLong(ValueError):
    pass


def hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise PasswordTooLong(
            f"la password supera i {MAX_PASSWORD_BYTES} byte accettati da bcrypt"
        )
    return bcrypt.hashpw(encoded, bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        return False
    try:
        return bcrypt.checkpw(encoded, password_hash.encode("ascii"))
    except ValueError:
        # Hash malformato in database: non e' una verifica riuscita.
        return False
