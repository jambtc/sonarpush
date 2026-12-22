# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Sonarpush

Gestore self-hosted di brani, diritti, master, materiali e release.
Sonarpush prepara pacchetti e contenuti. L’utente consegna i file al
distributore e pubblica manualmente sui canali. Il percorso corrente è
nella [scheda brano](docs/ciclo-brano.md).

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

Il lettore riproduce i file privati dell’utente. Resta vietata qualsiasi automazione degli ascolti sugli store.

Ogni SIP che chiama una API di terzi deve avere la sezione *Platform
compliance* compilata, altrimenti non e' approvabile.

### SIP-0005 — vault effimero

Le regole seguenti riguardano il vault e il modello `Asset`.
L’archivio privato usa `TrackMedia` e un volume separato. Consente
ascolto e download autenticati, anche dell’originale. Verifica prima
[le regole per tipo di file](docs/ciclo-brano.md#cosa-scaricare).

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
- Verifica le dipendenze e i lavori attivi prima di rimuovere file. Rispetta i lock condivisi con la pulizia periodica.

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

FastAPI gestisce pagine, validazione, operazioni sincrone e download.
Le elaborazioni lunghe passano ai worker Celery. Beat pianifica i
periodici e Redis con AOF trasporta i messaggi. PostgreSQL conserva lo
stato delle lavorazioni. I tre ruoli applicativi usano la stessa immagine.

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

Per i testi consulta `app/services/content_pipeline.py`. Per i video
promozionali e YouTube usa `app/services/promo_video.py`, per il ritaglio
verticale `app/services/canvas_adapt.py`. Conserva la separazione fra
sorgenti, impostazioni di generazione e file temporanei.

Passa il testo utente a FFmpeg tramite file e mantieni disponibili i font
nel container. Verifica contrasto e leggibilità anche su immagini chiare.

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
messaggio. Ogni task deve essere sicuro se eseguito due volte.

## Stato del codice

- **Implementato** — scheda brano, archivio privato, player e raccolte, analisi e master, materiali audio e video, pacchetti di distribuzione, codici, link e preparazione dei post. Alcune elaborazioni dipendono da configurazione e modelli locali.
- **Base tecnica** — autenticazione, CSRF, Alembic, audit, vault, coda delle elaborazioni e provider di testo opzionali.
- **Fuori dal flusso** — invio automatico agli store o ai social, outreach e automazione di account. La ricerca facoltativa dei link pubblici tramite ISRC è una consultazione.
- **Pianificato** — [nuova politica di conservazione](docs/ciclo-brano.md#cosa-scaricare). Prima delle migrazioni servono inventario e verifica delle dipendenze.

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

Jinja2 lato server, Vite per la build di `frontend/`, script dedicati
anche in `app/static/`. Mantieni JavaScript fuori dai template e usa
le modali dell’applicazione per le conferme.

## Logging

Non finiscono mai nei log: token OAuth, API key, password, contenuto degli
asset, indirizzi email completi. Gli errori dei provider esterni si registrano
con codice e messaggio, ma il payload della richiesta va troncato — contiene le
credenziali.
