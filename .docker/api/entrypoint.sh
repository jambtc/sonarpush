#!/usr/bin/env bash
set -euo pipefail

ROLE="${SP_ROLE:-api}"

# Compose monta il repository sopra /app. Ripristina asset frontend compilati
# nell'immagine, senza richiedere Node nel container Python o sull'host.
#
# Solo il ruolo api: worker e beat hanno immagini proprie e montano la stessa
# directory, quindi partendo dopo l'api ci riscrivevano sopra il loro dist --
# piu' vecchio se sono stati costruiti prima. Il risultato era una pagina che
# caricava il bundle della build precedente senza che niente lo segnalasse.
if [ "$ROLE" = "api" ] && [ -d /opt/sonarpush-static-dist ]; then
    mkdir -p /app/app/static/dist
    cp -a /opt/sonarpush-static-dist/. /app/app/static/dist/
fi

log() { echo "[entrypoint:${ROLE}] $*"; }

wait_for() {
    local host="$1" port="$2" label="$3" tries=0
    until (echo > "/dev/tcp/${host}/${port}") >/dev/null 2>&1; do
        tries=$((tries + 1))
        if [ "$tries" -ge 60 ]; then
            log "timeout attendendo ${label} su ${host}:${port}"
            exit 1
        fi
        sleep 1
    done
    log "${label} raggiungibile su ${host}:${port}"
}

wait_for "${DB_HOST:-postgres}" "${DB_PORT:-5432}" "postgres"
wait_for "${REDIS_HOST:-redis}" "${REDIS_PORT:-6379}" "redis"

# Il vault vive su un volume dedicato. Il permesso stretto e' parte del
# contratto di SIP-0005: nessun altro processo deve poter leggere gli asset.
VAULT="${SP_VAULT_PATH:-/vault}"
mkdir -p "$VAULT"
chmod 700 "$VAULT"

# Starlette scarica su file temporaneo la parte multipart oltre ~1 MB: senza
# questo, il contenuto di un upload atterrerebbe in /tmp, fuori dal vault e
# fuori da ogni garanzia di SIP-0005. TMPDIR lo tiene sullo stesso volume.
# `.staging` e' una directory: lo sweep degli orfani, che guarda solo i file
# nella radice del vault, non la tocca mentre un upload e' in corso.
STAGING="${VAULT}/.staging"
mkdir -p "$STAGING"
chmod 700 "$STAGING"
export TMPDIR="$STAGING"

# Le copertine stanno su un volume separato e persistente: sono materiale
# gia' pubblico e non seguono il ciclo di vita del vault.
ARTWORK="${SP_ARTWORK_PATH:-/artwork}"
mkdir -p "$ARTWORK"
chmod 700 "$ARTWORK"

if [ "$ROLE" = "worker" ]; then
    case "${SP_STEMS_ENABLED:-0}" in
        1|true|TRUE|yes|YES|on|ON)
            log "preparo e verifico pesi Demucs"
            python -m app.cli prepare-stems-model
            ;;
    esac
fi

# Solo il ruolo api migra: worker e beat partono a schema pronto e non devono
# correre in parallelo sulle stesse DDL.
if [ "$ROLE" = "api" ]; then
    log "applico le migrazioni"
    alembic upgrade head
    python -m app.cli ensure-admin
fi

log "avvio: $*"
exec "$@"
