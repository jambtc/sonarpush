# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Cos'e' sonarpush

Piattaforma self-hosted per la promozione organica della propria musica su
Spotify. Gli agenti AI generano contenuti promozionali, i connettori li
pubblicano sui canali social dell'artista via API ufficiali, e i file caricati
vengono **distrutti** a fine elaborazione.

La distribuzione agli store resta su DistroKid ed e' fuori scope: non esiste
una API pubblica di upload verso Spotify, e non va cercata.

## Due regole vincolanti

Prima di scrivere codice, leggi
SIP-0012 e
SIP-0005. Sono i due vincoli che
definiscono il prodotto; tutto il resto e' implementazione.

### SIP-0012 — compliance

Ha precedenza su ogni altro SIP. Una feature che lo viola va respinta anche se
corretta sotto ogni altro aspetto. Non sono implementabili, in nessuna forma:
ascolti artificiali, account multipli per piattaforma, like/follow/commenti
generati dal sistema, playlist a pagamento con traffico non verificabile, uso
di endpoint non pubblici o automazione del browser su sessioni autenticate,
aggiramento dei rate limit, contatti verso indirizzi non pubblicati per essere
contattati.

Il sistema non ha nessun modulo che riproduca audio: non e' spento da un flag,
non esiste. Non aggiungerlo.

Ogni SIP che chiama una API di terzi deve avere la sezione *Platform
compliance* compilata, altrimenti non e' approvabile.

### SIP-0005 — vault effimero

L'unica garanzia che il prodotto promette all'utente: un file caricato non
sopravvive al proprio ciclo di vita.

- **Un asset `kind = source` non e' scaricabile.** Non esiste e non va
  introdotto un endpoint che ne restituisca il contenuto: solo metadati. Un
  endpoint di lettura sul master renderebbe il modello effimero decorativo.
  Le clip generate (`kind = derived`) si esportano da
  `GET /api/assets/{id}/export`, con audit — sono nate per essere pubblicate.
  Non allargare l'eccezione ai sorgenti.
- `vault-data` e' un volume Docker dedicato, mai un bind mount sull'host, mai
  incluso in un backup.
- La riga `Asset` sopravvive al file: dopo lo shred `storage_path` e' `NULL`,
  `purged_at` e' valorizzato, il digest SHA-256 resta. Non cancellare la riga —
  e' la prova che il file e' stato distrutto.
- Un asset puo' alimentare piu' `PublishJob`. La distruzione scatta quando
  l'ultimo termina (`maybe_purge_asset`), non il primo.
- `TMPDIR` punta a `<vault>/.staging`: il parser multipart di Starlette scarica
  su disco le parti oltre ~1 MB, e senza questo il contenuto di un upload
  atterrerebbe in `/tmp`, fuori da ogni garanzia. Non spostarlo.
- **Ogni modifica a `app/services/vault.py` deve includere i test
  corrispondenti.** Una regressione li' non produce un errore visibile: produce
  file che restano.

## Comandi

Tutto gira in container. Nessuna installazione locale oltre a Docker: niente
`pip install`, niente virtualenv, niente ffmpeg sull'host.

```bash
cp .env.example .env && ./scripts/gen-secrets.sh
docker compose up -d                       # app su http://localhost:30210
docker compose --profile local-llm up -d   # + Ollama per gli agenti in locale

docker compose exec api pytest
docker compose exec api pytest tests/test_vault.py -v
docker compose exec api pytest tests/test_vault.py::test_destroy_is_idempotent
docker compose exec api ruff check .
docker compose exec api mypy app

docker compose exec api alembic revision --autogenerate -m "descrizione"
docker compose exec api alembic upgrade head
docker compose exec api alembic check      # modelli allineati alle migrazioni

docker compose logs -f api worker beat
docker compose exec worker celery -A app.workers.celery_app inspect active
docker compose exec api python -m app.cli purge-all   # irreversibile
```

## Architettura

`api` (FastAPI) accoda e risponde, non lavora mai in linea: le chiamate LLM
durano minuti e gli upload verso le piattaforme hanno rate limit. `worker`
(Celery) esegue i task ed e' l'unico componente che parla con LLM e API social.
`beat` pianifica i periodici. Redis e' il broker, con AOF attivo — senza
persistenza un restart svuota la coda e i job restano `pending` per sempre.
`api`, `worker` e `beat` condividono la stessa immagine: stesso codice, comando
diverso.

Dettaglio in [docs/architecture.md](docs/architecture.md).

### Regola di dipendenza

`app/services/` e `app/agents/` non importano mai da `app/api/` o
`app/workers/`. La dipendenza va in una direzione sola: `api` e `workers`
chiamano i servizi, i servizi non sanno chi li chiama.

- `app/api/` — solo trasporto HTTP e validazione input, nessuna logica.
- `app/services/` — logica di dominio, indipendente da HTTP e Celery.
- `app/agents/` — prompt e trasporto verso i provider LLM.
- `app/workers/` — orchestrazione. Chiama i servizi, non li duplica.

### Schema database

Lo schema e' gestito da Alembic. L'entrypoint esegue `alembic upgrade head`
solo nel ruolo `api`; worker e beat partono a schema pronto.

Una modifica ai modelli senza la migrazione corrispondente fa fallire
`alembic check` in CI. `create_all` e' ammesso solo nelle fixture dei test, su
un database monouso: in produzione crea le tabelle mancanti ma **non altera le
colonne esistenti**, quindi una modifica verrebbe ignorata senza errore.

### Autenticazione

Tutte le rotte sono protette tranne `/healthz` e `/login`. `require_user`
solleva `LoginRequired`: i browser vengono rimandati al login, le rotte sotto
`/api/` ricevono 401.

Ogni rotta che modifica stato richiede `require_csrf` — token dall'header
`X-CSRF-Token` o dal campo `csrf_token` del form. Chi aggiunge una POST/DELETE
senza quella dipendenza apre un buco.

### Pipeline contenuti

`app/services/audio.py` sceglie il segmento (media in **potenza lineare**, non
in dB: mediare i decibel sottopesa i picchi). `app/services/clip.py`
renderizza. `app/agents/content.py` scrive hook, caption e hashtag.

Trappole ffmpeg gia' risolte, da non reintrodurre:

- l'hook passa da `drawtext=textfile=`, mai inline: apostrofi, due punti e `%`
  sono metacaratteri nella sintassi dei filtri;
- serve un font sul filesystem (`fonts-dejavu-core` nell'immagine), altrimenti
  `drawtext` fallisce a runtime;
- la copertina va sfocata, desaturata e coperta da un velo scuro: su artwork
  saturo l'hook bianco sparisce, e il solo `brightness` non basta;
- `showwaves` disegna una linea da 1px, invisibile a 1080 di larghezza: si
  renderizza a un quarto e si riscala con `flags=neighbor`. `scale=cbrt` serve
  a espandere le ampiezze basse, dove sta quasi tutta la musica reale.

Le copertine (`app/services/artwork.py`) vivono su `artwork-data`, **non** nel
vault: sono gia' pubbliche sugli store, non scadono, e vanno nel backup.

I draft nascono sempre `approved = False`. Un percorso che li crea gia'
approvati viola SIP-0012.

### Configurazione

`app/config.py` e' l'unica fonte di configurazione, tutta da `.env`. Non
leggere `os.environ` altrove. `get_settings()` e' cachata con `lru_cache`: nei
test va azzerata con `get_settings.cache_clear()`, come fa la fixture
`isolated_vault`.

Ogni nuova variabile va aggiunta sia a `app/config.py` sia a `.env.example`,
con un commento che spiega cosa controlla e il range utile — `.env.example` e'
la documentazione canonica delle variabili.

### Degradazione degli agenti

`app/agents/llm.py` solleva `LlmUnavailable` se l'LLM e' disabilitato o non
risponde. Ogni agente deve gestirla usando i template deterministici e marcare
l'output con `generated_by = "template"`. Un agente che propaga
`LlmUnavailable` fino al fallimento del job e' un bug: farebbe fermare una
campagna perche' un modello locale era occupato.

`SP_LLM_TIMEOUT_MS` (default 120000) e' una guardia contro un provider
**bloccato**, non contro uno lento: un modello 3B su CPU scrive pochi token al
secondo, e sotto i 60 secondi il testo esce troncato.

### Idempotenza dei task

`acks_late` e' attivo: un worker ucciso a meta' lavoro fa riconsegnare il
messaggio. Ogni task deve essere sicuro se eseguito due volte. I connettori
devono verificare `remote_id` prima di ripubblicare.

### Flag operativi

`SP_PUBLISH_ENABLED=0` e' il default ed e' un dry-run globale: i job girano
fino in fondo, registrano il payload e non chiamano nessuna API. Vale lo stesso
per `SP_OUTREACH_ENABLED=0`, che genera bozze senza inviare. Vanno lasciati a 0
finche' le credenziali non sono state validate.

Nessun contenuto viene pubblicato senza approvazione esplicita
(`ContentDraft.approved`).

## Stato del codice

Implementato: vault ed export dei derivati (SIP-0005), migrazioni Alembic
(SIP-0004), autenticazione con guardia brute-force e CSRF (SIP-0006), pipeline
di generazione contenuti con copertina (SIP-0008), flusso guidato e archivio (SIP-0014). 180 test.

Baseline: client LLM (SIP-0007), Celery app e schedule (SIP-0013), audit model
(SIP-0015), infrastruttura Docker (SIP-0002, SIP-0003).

Non implementati: connettori social (SIP-0009), outreach (SIP-0010), ingest
Spotify (SIP-0011). I task in
`app/workers/tasks.py` hanno gia' la firma definitiva e sollevano
`NotImplementedError` citando il proprio SIP — quando implementi, parti da li'
e dal SIP corrispondente.

## Workflow SIP

Ogni feature o decisione che tocca dominio, schema dati, integrazioni esterne,
sicurezza, ciclo di vita degli asset o workflow di sviluppo ha un SIP **prima**
dell'implementazione. I SIP e gli altri documenti interni (roadmap, backlog,
deploy, idee) stanno fuori da questo repository pubblico, nella documentazione
privata del maintainer. Il percorso locale e' in `CLAUDE.local.md`, non versionato;
se manca, chiedere al maintainer. Template in `docs/sip/SIP-0000-template.md`, convenzione
`SIP-NNNN-slug-in-kebab-case.md`.

Regole documentali:

- L'indice canonico dei SIP vive **solo** in `docs/README.md` della documentazione
  privata. Non creare liste
  di stato altrove: divergono al primo aggiornamento.
- Nei SIP niente snippet di codice reale, solo descrizioni. Il codice cambia,
  il documento no.
- Date assolute, mai relative.
- Uno stato `Implemented` si dichiara dopo aver verificato il codice, non sulla
  base della descrizione del SIP.

## Convenzioni UI

Server-side Jinja2, nessun framework CSS, nessun bundler. JavaScript in file
dedicati sotto `app/static/`, **mai inline nei template**. Nessun dialog nativo
del browser per le conferme: si usa la modale dell'applicazione, cosi' il testo
dice cosa succede davvero.

Lo stato dei flag operativi e' sempre visibile in dashboard: un sistema in
dry-run che sembra attivo e' peggio di un sistema fermo.

## Logging

Non finiscono mai nei log: token OAuth, API key, password, contenuto degli
asset, indirizzi email completi. Gli errori dei provider esterni si registrano
con codice e messaggio, ma il payload della richiesta va troncato — contiene le
credenziali.
