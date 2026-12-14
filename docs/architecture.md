# Architettura

Riferimento tecnico. La motivazione delle scelte sta in
SIP-0002 e
SIP-0003.

## Vista d'insieme

```text
                     ┌──────────────┐
   browser  ────────▶│ web-gateway  │  Caddy, unica porta pubblicata (30210)
                     └──────┬───────┘
                            │
                     ┌──────▼───────┐
                     │     api      │  FastAPI + Jinja2
                     │              │  upload, UI, health. Accoda, non lavora.
                     └──┬────────┬──┘
                        │        │
              ┌─────────▼──┐  ┌──▼──────────┐
              │  postgres  │  │    redis    │  broker Celery (AOF on)
              └─────────▲──┘  └──▲───────┬──┘
                        │        │       │
                     ┌──┴────────┴──┐ ┌──▼─────┐
                     │    worker    │ │  beat  │  task periodici
                     └───┬──────┬───┘ └────────┘
                         │      │
              ┌──────────▼─┐  ┌──────────────────┐
              │ vault-data │  │ provider esterni │
              │ (effimero) │  │ LLM, YouTube,    │
              └────────────┘  │ TikTok, Instagram,│
                              │ Spotify, SMTP     │
                              └───────────────────┘
```

`api` e `worker` montano anche `track-archive-data`, volume dedicato e
persistente per master/copertine/Canvas (SIP-0022), separato da `vault-data`
e mai incluso nella stessa esclusione dai backup.

## Servizi

| Servizio | Immagine | Porta | Ruolo |
| --- | --- | --- | --- |
| `web-gateway` | `caddy:2-alpine` | `30210` | Unico ingresso pubblico |
| `api` | build locale | interna 8000 | HTTP, upload, UI |
| `worker` | build locale | — | Esecuzione task |
| `beat` | build locale | — | Scheduling |
| `postgres` | `postgres:16-alpine` | interna | Stato e audit |
| `redis` | `redis:7-alpine` | interna | Broker Celery |
| `ollama` | `ollama/ollama` | interna | LLM locale, profilo `local-llm` |

`api`, `worker` e `beat` condividono la stessa immagine: stesso codice, comando
diverso.

## Struttura del codice

```text
app/
├── main.py            FastAPI app
├── config.py          Settings da .env, unica fonte di configurazione
├── db.py              Engine e sessione SQLAlchemy
├── models.py          Modello di dominio (SIP-0004)
├── cli.py             Comandi amministrativi
├── api/               Solo trasporto HTTP e validazione
│   ├── health.py
│   ├── assets.py      Upload e distruzione (SIP-0005)
│   └── ui.py          Pagine Jinja2 (SIP-0014)
├── services/          Logica di dominio, indipendente da HTTP e Celery
│   └── vault.py       Asset Vault (SIP-0005)
├── agents/            Prompt e trasporto LLM (SIP-0007)
│   └── llm.py
├── workers/           Orchestrazione task
│   ├── celery_app.py  App Celery e beat schedule (SIP-0013)
│   └── tasks.py
├── templates/         Jinja2
└── static/            CSS e JS, mai inline nei template
```

Regola di dipendenza: `services/` e `agents/` non importano mai da `api/` o
`workers/`. La dipendenza va in una direzione sola, altrimenti testare un
servizio trascina dentro tutto il resto.

## Volumi

| Volume | Contenuto | Backup |
| --- | --- | --- |
| `db-data` | Postgres | sì |
| `redis-data` | Coda Celery (AOF) | no |
| `vault-data` | Asset effimeri | **mai** |
| `caddy-data`, `caddy-config` | Stato Caddy | no |
| `ollama-data` | Modelli scaricati | no |
| `artwork-data` | Copertine persistenti dell'autore | si |

## Flusso attuale di una campagna

1. Creazione brano e caricamento copertina persistente in `artwork-data`.
2. Upload master nel vault, digest SHA-256, metadati e scadenza.
3. Campagna accoda `generate_campaign_content`: hook, caption e hashtag per
   piattaforma, con fallback deterministico se il provider non e' utilizzabile.
4. UI consente modifica e approvazione dei testi; rendering accodato per draft.
5. `audio.best_segment` sceglie la finestra di maggiore energia;
   `clip.render_vertical_clip` combina audio e copertina animata con waveform.
6. Risultato registrato come Asset derived, esportabile con autenticazione e
   audit. Pubblicazione manuale; il rendering non pubblica sui social.
7. Sweep elimina asset scaduti e orfani; eliminazione manuale disponibile.
   Copertine escluse dal vault. I derivati hanno il proprio TTL.

`maybe_purge_asset` contiene il controllo sui PublishJob pendenti, ma i
connettori e il percorso completo di pubblicazione non sono implementati.
La chiusura di un render non dimostra che il master sia stato subito purgato.

## Orchestrazione generazione implementata (SIP-0017)

API salva GenerationJob e GenerationDelivery nella stessa transazione.
Dispatcher outbox consegna al worker; claim SQL impedisce doppia esecuzione.
Rendering usa workspace privato nel vault, lease/heartbeat e riserva Asset
PROCESSING prima del rename finale. Un lock PostgreSQL condiviso con sweep
coordina finalizzazione e purga; recovery marca i tentativi interrotti e
rimuove residui. Il retry conserva i tentativi precedenti.

DraftRevision conserva copy immutabile; hash ricetta registra impostazioni,
source e artwork usati. FinalApproval lega revisione, asset e utente.
La UI distingue selezione testo da approvazione finale e offre preview solo
di derivati disponibili.

## Archivio brano e distribuzione manuale (SIP-0022)

`services/track_archive.py` gestisce `TrackMedia`: upload in streaming con
limite/hash/ispezione ffprobe-ffmpeg per ruolo (master, cover, photo, video,
canvas), versione incrementale per `(track_id, role)`, storage privato su
volume `track-archive-data` separato da `vault-data` (`archive.root()`
rifiuta un percorso che coincide o annida quello del vault). Cancellazione
mostra prima le dipendenze (pacchetti, job attivi) e resta per versione o
intero archivio; i metadati restano come storico dopo lo shred.

`services/canvas.py` riusa il motore job/outbox di SIP-0017 (`GenerationJob`
con `kind="canvas"`, campi `source_media_id`/`output_media_id`) per generare
il loop muto 3–8s 9:16 da foto/copertina/video, con profilo di validazione
distinto da quello dei video social (niente audio, aspect ratio fisso).

`services/distribution.py` costruisce lo snapshot di consegna per una
`Release` (`ReleaseTrack` per ordine/disco), calcola i file richiesti dal
distributore/store selezionati, crea `DistributionPackage` immutabili con
manifest+digest (nuova versione solo se lo snapshot cambia), verifica
l'integrita' byte-per-byte in fase di export ZIP e gestisce
`CatalogIdentifier` (ISRC/UPC con checksum, ID Spotify, URL store) con
proposta/conferma e conflitti mai risolti da un merge automatico.

`app/api/catalog.py` espone la scheda brano (`/brani/{id}`, template
`track.html` + `static/catalog.js`): dati/crediti, file dell'archivio,
release/consegna, identificativi. Download e generazione Canvas passano dal
motore job esistente; nessuna riscrittura di `app/services/vault.py` o del
renderer social.

## Homepage e stato lavorazione (SIP-0023)

`services/tracklist.py` interroga `Track` con filtri whitelisted (vista
aperti/tutti/conclusi, ricerca su titolo/artista/identificativo, stato
distribuzione via `EXISTS` su `ReleaseTrack`/`Release`, ordinamento
`updated_at`/`title`) e pagina server-side (10/25/50). `Track.updated_at` non
si affida al solo `onupdate` dell'ORM: `generation.touch()` lo aggiorna
esplicitamente da `track_archive.py`, `canvas.py`, `distribution.py` e
`app/api/catalog.py` a ogni mutazione di archivio/release/identificativi, che
scrivono righe collegate e non la riga `tracks` stessa.

`Track.closed_at`/`closed_by`/`close_reason` sono lo stato lavorazione,
indipendente da `Release.state` (stato distribuzione, SIP-0022): concludere e
riaprire sono mutazioni esplicite (`tracklist.conclude`/`reopen`) con lock
condiviso, controllo di versione su `updated_at` e rifiuto se esistono
`GenerationJob`/`PublishJob` attivi sul brano.

`app/api/ui.py` espone la homepage su `/` e ha spostato il flusso guidato
esistente su `/lavorazione`; i vecchi link `/?track=...&passo=...` e
`?nuova=1` restano validi via redirect 307.

## Loudness e versioni master (SIP-0024)

`services/loudness.py` usa FFmpeg `loudnorm` per misura EBU R128 e
normalizzazione locale in due passaggi. `MasterLoudnessAnalysis` lega il
risultato immutabile all'hash della versione e al profilo Spotify; i job
`loudness` e `normalize` riusano outbox, lease, retry e workspace di
SIP-0017. L'output passa di nuovo da `track_archive.inspect()` e da una
seconda misura prima di entrare nell'archivio come nuova `TrackMedia`.

`Track.selected_master_media_id` separa la creazione di una versione dalla
sua adozione: nuove lavorazioni social e nuovi pacchetti leggono solo la
versione scelta. La migrazione inizializza i brani esistenti con l'ultima
versione master disponibile; una normalizzazione successiva non cambia la
scelta.

`app/api/catalog.py` espone analisi, normalizzazione, selezione e anteprima
privata. L'anteprima accetta un solo intervallo HTTP Range, non usa cache
pubbliche e ricontrolla la disponibilita' del media durante lo streaming.
`track.html`/`catalog.js` presentano il confronto sorgente-normalizzata con
due elementi audio: il cambio sincronizza tempo, volume, velocita' e play.

## Evoluzione prevista

[Percorso di implementazione](implementation-plan.md): SIP-0016/0018
propongono storyboard da immagini, SIP-0038 il registro dei depositi,
SIP-0021 isola l'eventuale generazione video esterna. La UI resta Jinja2 con
JavaScript dedicato; Celery resta esecutore, PostgreSQL fonte dello stato.
Nessuna migrazione a SPA, nuovo broker o provider video richiesta dalla
baseline fotografica. Questa sezione descrive destinazione progettuale, non
componenti gia' presenti.

## Stato implementato

Indice e verifiche nella documentazione privata. L'architettura di generazione
comprende oggi anche `services/audio.py`, `clip.py`, `artwork.py`,
`content_pipeline.py`, `wizard.py`, `agents/content.py` e API campagne, oltre
a `services/track_archive.py`, `distribution.py`, `canvas.py`, `loudness.py`,
`generation.py`/`generation_runner.py`, `app/api/catalog.py` per SIP-0022 e
SIP-0024 e `services/tracklist.py`/`app/api/ui.py` per SIP-0023.
Pubblicazione, outreach e ingest conservano task che sollevano
`NotImplementedError`; il dry-run publishing resta da costruire.
