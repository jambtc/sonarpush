FROM node:24-alpine AS frontend-build

WORKDIR /build
COPY package.json package-lock.json /build/
RUN npm ci
COPY frontend /build/frontend
COPY app/static/app.css /build/app/static/app.css
COPY vite.config.js /build/vite.config.js
RUN npm run build

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# ffmpeg: analisi audio, masterizzazione e adattamento copertina
# shred (coreutils): distruzione asset (SIP-0005)
# postgresql-client: attesa del DB nell'entrypoint
RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        coreutils \
        postgresql-client \
        curl \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install -r /app/requirements.txt

# Esperimento MIDI: modello ufficiale con ONNX CPU, nessun download a runtime.
COPY requirements-midi-runtime.txt requirements-midi-model.txt /app/
RUN pip install -r /app/requirements-midi-runtime.txt \
    && pip install --no-deps --require-hashes -r /app/requirements-midi-model.txt

COPY . /app
COPY --from=frontend-build /build/app/static/dist /opt/sonarpush-static-dist

RUN chmod +x /app/.docker/api/entrypoint.sh

EXPOSE 8000
