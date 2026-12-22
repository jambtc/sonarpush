# Architettura

Il [percorso del brano](ciclo-brano.md) descrive stati, scadenze e glossario.
Il catalogo è il punto di ingresso. Distribuzione e pubblicazione sono manuali.

## Vista d'insieme

```text
                     ┌──────────────┐
   browser  ────────▶│ web-gateway  │  Caddy, unica porta pubblicata (30210)
                     └──────┬───────┘
                            │
                     ┌──────▼───────┐
                     │     api      │  FastAPI + Jinja2
                     │              │  UI, upload, download e accodamento.
                     └──┬────────┬──┘
                        │        │
              ┌─────────▼──┐  ┌──▼──────────┐
              │  postgres  │  │    redis    │  broker Celery (AOF on)
              └─────────▲──┘  └──▲───────┬──┘
                        │        │       │
                     ┌──┴────────┴──┐ ┌──▼─────┐
                     │    worker    │ │  beat  │  task periodici
                     └──────────────┘ └─────────┘
```

API e worker accedono a volumi distinti per archivio, artwork e vault.
La generazione dei testi può usare un provider LLM. La ricerca facoltativa
dei collegamenti pubblici per ISRC passa da `services/store_links.py`
e MusicFetch. Nessuno dei due percorsi pubblica contenuti.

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
│   ├── catalog.py     Scheda brano, materiali e release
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
| `artwork-data` | Copertine persistenti dell'autore | sì |
| `track-archive-data` | Archivio privato del catalogo, inclusi originali e master | sì, coordinato con il database |
| `model-cache` | Cache dei modelli | ricostruibile |

## Confini dei dati

- **Catalogo** — `TrackMedia` associa file e versioni al brano. Il download autenticato passa dalle API del catalogo. Sono disponibili anche i file originali.
- **Vault** — per `Asset` la rotta di export è riservata ai derivati. Conservare il digest dopo la pulizia permette di identificare il contenuto rimosso.
- **Promozione** — testi e dati di generazione restano separati dagli MP4. Un file scaduto può richiedere nuove sorgenti. La disponibilità del file e lo stato di preparazione sono distinti.

## Orchestrazione generazione implementata (SIP-0017)

API salva GenerationJob e GenerationDelivery nella stessa transazione.
Dispatcher outbox consegna al worker; claim SQL impedisce doppia esecuzione.
Il worker usa workspace privati, lease e heartbeat. Il lock condiviso
con la pulizia coordina la finalizzazione. Il tipo di lavorazione
determina se il risultato viene registrato come `Asset` o `TrackMedia`.
Le revisioni dei testi e le approvazioni restano nel database.

## Archivio brano e distribuzione manuale (SIP-0022)

`services/track_archive.py` gestisce `TrackMedia`: upload in streaming con
limite/hash/ispezione ffprobe-ffmpeg per ruolo (master, cover, photo, video,
canvas), versione incrementale per `(track_id, role)`, storage privato su
volume `track-archive-data` separato da `vault-data` (`archive.root()`
rifiuta un percorso che coincide o annida quello del vault). Cancellazione
mostra prima le dipendenze (pacchetti, job attivi) e resta per versione o
intero archivio; i metadati restano come storico dopo lo shred.

`services/canvas_adapt.py` adatta il video sorgente a un loop verticale
9:16 muto di 3–8 secondi. `services/promo_video.py` genera l’estratto
verticale o il video YouTube orizzontale dell’intero brano.
`track_archive.generated_video_expires_at` riconosce i due MP4 tramite
i metadati e calcola 24 ore dalla creazione. Lo sweep esclude i video
caricati dall’utente da questa regola.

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
esplicitamente da `track_archive.py`, `canvas_adapt.py`, `distribution.py` e
`app/api/catalog.py` a ogni mutazione di archivio/release/identificativi, che
scrivono righe collegate e non la riga `tracks` stessa.

`Track.closed_at`/`closed_by`/`close_reason` sono lo stato lavorazione,
indipendente da `Release.state` (stato distribuzione, SIP-0022): concludere e
riaprire sono mutazioni esplicite (`tracklist.conclude`/`reopen`) con lock
condiviso, controllo di versione su `updated_at` e rifiuto se esistono
lavori attivi sul brano.

`app/api/ui.py` espone la homepage. La scheda `/brani/{id}` ha sostituito il
vecchio percorso `/lavorazione`; la pagina `/archivio` e la ricerca rapida
sono uscite dal prodotto (SIP-0087).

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

Elenco dei brani e playlist non trasmettono il master: suonano una copia MP3
a 320 kbps (`services/audio_preview.py`, SIP-0086) servita da
`/api/catalog/media/{id}/listen`. Il task periodico `prepare_listening_copies`
la crea ogni minuto per i master attivi, un giro alla volta e con un tempo
massimo, e toglie quelle dei master non piu' attivi. Finche' la copia non e'
pronta si suona il master. La copia e' una cache: non pesa sulla capienza e
sparisce con il file e con il brano.

Un brano si puo' salvare sul telefono per giudicare il master prima della
pubblicazione (SIP-0094). Si salva una copia senza perdita: FLAC creato a
richiesta da `/api/catalog/media/{id}/lossless` in un file temporaneo,
cancellato appena inviato, oppure il master stesso se e' gia' FLAC o MP3.
La pagina lo conserva in Cache Storage (`sonarpush-offline-v1`), che il
service worker non svuota ai rilasci. Un brano salvato suona dal telefono:
il service worker lo serve da `/__offline__/audio/{id}`, anche a
intervalli, senza passare dal server.

La pagina `/scaricati` (SIP-0095) elenca i brani salvati leggendo solo
Cache Storage: non chiede niente al server, quindi non richiede l'accesso.
Il service worker la conserva con i file che usa a ogni installazione e a
ogni visita, e la serve senza rete; senza rete anche ogni altra pagina
apre direttamente i brani salvati (SIP-0096). All'uscita dall'account la pagina cancella i brani salvati prima di
inviare il modulo di logout.

## Audit (SIP-0015, SIP-0087)

Nella tabella `audit_events` entrano solo le operazioni sensibili elencate in
`services/audit_policy.py`: accessi, download, eliminazioni, consegna e
identita' della release, potatura del registro. Un listener `before_flush`
sulla sessione toglie gli altri eventi dal salvataggio e li scrive nel log
dell'applicazione (`sonarpush.audit`). La potatura giornaliera rimuove gli
eventi sensibili oltre `SP_AUDIT_RETENTION_MONTHS` (12 di default) e quelli
non sensibili di qualsiasi data. Ogni servizio del compose ruota i propri log.

## Materiali e copie

- `stems.py` registra le separazioni come media del brano. `stem_midi.py` gestisce trascrizioni e anteprime. `stem_backing_jobs.py` genera basi senza uno strumento.
- `mp3_export.py` produce MP3 con tag e WAV per tastiere. Le copie usano la durata configurata per gli export MP3.
- `distribution.export_zip` richiede approvazione, verifica le sorgenti e crea un file temporaneo. `catalog.stream_download` limita la durata del trasferimento tramite `SP_DISTRIBUTION_PACKAGE_TTL_HOURS` e chiude lo stream anche in caso di disconnessione. Il pacchetto logico, il manifest e i digest restano nel database.

## Limiti e prossime modifiche

La base tecnica comprende il broker, i job, il vault e i provider opzionali.
Restano fuori ambito i connettori di pubblicazione automatica e l’outreach.
Le [scadenze approvate](ciclo-brano.md#cosa-scaricare) richiedono ancora
inventario, simulazione e migrazione. Non applicare retroattivamente
i nuovi termini a partire dalle date storiche.
