#!/usr/bin/env bash
set -euo pipefail

# Modelli scaricati al primo boot del profilo local-llm.
# llama3.2:3b entra in ~3 GB di RAM: e' il compromesso fra qualita' del
# copy generato e macchine senza GPU.
MODELS="${SP_OLLAMA_MODELS:-llama3.2:3b}"

/bin/ollama serve &
SERVE_PID=$!

until curl -sf http://127.0.0.1:11434/api/tags >/dev/null 2>&1; do
    sleep 1
done

for model in $MODELS; do
    if ! /bin/ollama list | grep -q "^${model}"; then
        echo "[ollama] pull ${model}"
        /bin/ollama pull "$model"
    fi
done

wait "$SERVE_PID"
