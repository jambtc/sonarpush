#!/usr/bin/env bash
#
# Genera i segreti applicativi in .env sostituendo i placeholder.
# Idempotente: non tocca i valori gia' cambiati rispetto al default.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
    echo "manca .env — esegui prima: cp .env.example .env"
    exit 1
fi

rand() { head -c 32 /dev/urandom | base64 | tr -d '/+=' | head -c 40; }

replace_placeholder() {
    local key="$1" placeholder="$2" value="$3"
    if grep -q "^${key}=${placeholder}\$" .env; then
        # Il valore generato non contiene / grazie al tr sopra: il separatore | evita
        # comunque di dipendere da quell'assunzione.
        sed -i "s|^${key}=${placeholder}\$|${key}=${value}|" .env
        echo "  ${key} generato"
    else
        echo "  ${key} gia' impostato, lasciato invariato"
    fi
}

echo "genero i segreti in .env:"
replace_placeholder SP_SECRET_KEY "change-me-secret-key" "$(rand)"
replace_placeholder SP_ADMIN_PASSWORD "change-me-admin-password" "$(rand)"
replace_placeholder DB_PASSWORD "secret" "$(rand)"

echo
echo "fatto. Le credenziali dei provider social/LLM vanno compilate a mano."
