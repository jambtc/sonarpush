# Testing

I test girano in container dedicati. Non serve Python sull'host.

```bash
bash scripts/check-local.sh
```

Il comando esegue build immagine, suite frontend e build, Ruff, mypy,
Alembic upgrade/check e suite Python completa. Avviarlo come utente non root.
Non apre porte HTTP: nessuna preview o istanza applicativa viene avviata.

Ogni giro usa un progetto Compose casuale, con etichette `sonarpush.test=1`
e `sonarpush.test.run=<run-id>`, PostgreSQL/Redis senza persistenza e test
applicativi non root. Non legge il file `.env` locale e non monta archivi,
socket Docker o volumi dell'applicazione. Le fixture devono mantenere ogni
percorso scrivibile sotto `tmp_path`; le directory predefinite del runner
sono comunque effimere.

Una copia dei sorgenti congela il contenuto verificato, senza Git o configurazione
locale; resta nella directory delle prove. Il container monta soltanto tale copia
in lettura e la sottodirectory di output. La validazione del Compose applicativo
usa esclusivamente i valori di esempio, senza avviare lo stack applicativo.

Log, JUnit e codice d'uscita restano nella directory temporanea stampata.
Il trap rimuove container, rete, volumi anonimi e tag immagini del solo giro,
anche dopo errore o SIGINT/SIGTERM. Un errore di cleanup rende fallita una
prova riuscita; non nasconde il codice originale di una prova fallita.
Due giri hanno identità separate, ma evitare suite pesanti contemporanee.
La rete interna usa un /28 casuale in 10.254.0.0/16, senza accesso esterno;
Docker rifiuta sovrapposizioni con reti esistenti. In caso di conflitto il
giro fallisce e ripulisce le proprie risorse; nessuna rete esistente cambia.

SIGKILL, arresto dell'host o indisponibilità Docker impediscono il cleanup.
In quel caso leggere `run-id` e `cleanup.log` nella directory delle prove;
ispezionare le sole risorse con entrambe le etichette del giro prima di
rimuoverle. Mai usare `docker system/image/volume prune` su questo host.
Le vecchie risorse prive di etichette richiedono un censimento separato;
non vengono cancellate dal runner.

In CI gli stessi comandi girano su `ubuntu-latest` con Python 3.12, con
Postgres e Redis come service container, piu' `alembic upgrade head`,
`alembic check`, la validazione del compose e la build dell'immagine.

## Cosa e' coperto oggi

Lo snapshot del 2026-08-03 riporta 180 test verdi; non e' un conteggio o
un'esecuzione nuova del 2026-09-08. `tests/test_vault.py` copre il contratto
del vault (SIP-0005):

| Test | Verifica |
| --- | --- |
| `test_store_writes_file_and_returns_digest` | Il digest corrisponde al contenuto scritto |
| `test_store_does_not_use_the_original_filename_on_disk` | Il filename utente non tocca il filesystem |
| `test_store_rejects_oversized_upload_and_leaves_no_residue` | Un upload oltre soglia non lascia file parziali |
| `test_destroy_removes_the_file` | La distruzione rimuove il file |
| `test_destroy_is_idempotent` | Purgare due volte non fallisce |
| `test_vault_root_is_private` | La directory ha permessi `0700` |
| `test_staging_root_is_private` | Lo staging multipart ha permessi `0700` |
| `test_staging_is_not_listed_as_orphan` | Lo sweep non tocca un upload in corso |
| `test_stale_staging_files_*` | Residui vecchi riconosciuti, recenti ignorati |

`tests/test_auth.py` copre autenticazione, guardia brute-force, protezione
delle rotte, CSRF e redirect aperto (SIP-0006).

`tests/test_audio_and_clip.py`, `tests/test_content_agent.py` e
`tests/test_content_pipeline.py` coprono la pipeline di generazione (SIP-0008).

`tests/test_artwork.py` copre copertine, zoom e pulsazione;
`tests/test_wizard.py` copre percorso guidato, modifica draft, posizione hook,
clip obsolete e stato rendering.

L'elenco puntuale sta nel *Test plan* di ciascun SIP. I test plan delle proposte non implementate sono verifiche future;
SIP-0017 ha la copertura e la verifica riportate sotto.
Per le tranche nuove prevedere anche concorrenza/crash su DB e worker,
fixture media sintetiche, verifiche di migrazione e ispezione visuale della
preview/video finale. Per sole modifiche Markdown verificare link relativi,
struttura SIP e `git diff --check`; non dichiarare eseguita la suite applicativa.

## Verifica SIP-0017 — 2026-09-08

208 test eseguiti e passati su PostgreSQL/Redis dedicati, separati dai dati
applicativi. `tests/test_generation_jobs.py` copre claim concorrenti, outbox
con broker indisponibile, tentativi persi, crash prima/dopo rename, sweep
concorrente, completamenti fuori ordine, cancellazione/scadenza, revisioni,
approvazione finale, preview/Range e morte del processo parent.
`tests/test_vault.py` include workspace privati e temporanei del job.

`ruff check .`, `mypy app` e controllo sintassi JavaScript eseguiti; migrazione
verificata con upgrade/check/downgrade/upgrade. Collaudo separato con Celery
beat/worker reali, FFmpeg e browser Chrome headless desktop/mobile. Nessun
provider AI o social chiamato nei test. Una deprecation warning AnyIO emessa
da Starlette resta presente.

La fixture `clean_redis` esegue `flushdb`: usare Redis di test dedicato, mai
broker di produzione o condiviso con altre applicazioni. Le fixture nuove
con transazioni concorrenti effettuano commit sul solo database di test e
ne ripuliscono le righe; non puntarle a dati applicativi.

## Verifica SIP-0022 e SIP-0023 — 2026-09-08

254 test eseguiti e passati (233 preesistenti/SIP-0017 + 21 nuovi).
`tests/test_catalog.py` copre archivio privato (upload/versione/cancellazione
con dipendenze), Canvas con profilo distinto dal video social, pacchetto di
consegna immutabile con manifest/hash, identificativi con checksum e
conflitti, trasferimento dei sorgenti legacy. `tests/test_tracklist.py`
copre vista aperti/tutti/conclusi, ricerca, filtro stato, paginazione e
parametri ostili, concludi/riapri con CSRF/versione/job attivi senza
cancellare media o identificativi, redirect dei link storici del flusso
guidato. `ruff check .` e `mypy app` puliti; migrazioni `b3276308dcda` e
`dcf66995a8fb` verificate in upgrade/downgrade.

Verifica manuale sull'istanza reale (login, homepage con dati esistenti,
filtri, concludi/riapri via API) ha trovato un bug non coperto dalla suite:
`SUM` su `TrackMedia.size_bytes` (bigint) torna `NUMERIC` in Postgres,
decodificato come `Decimal` — non serializzabile da `tojson` nella scheda
brano quando l'archivio contiene almeno un file, perche' nessun test
esistente visitava `/brani/{id}` dopo un upload reale con altri file gia'
presenti nell'archivio. Corretto in `track_archive.capacity()`, con test di
regressione (`test_capacity_used_is_json_safe_int_not_decimal`). Promemoria:
la suite automatica non sostituisce una verifica sull'istanza viva quando si
tocca una pagina server-renderizzata con dati aggregati.

## Audio nei test

SIP-0024 aggiunge `tests/test_loudness.py` e casi in `test_catalog.py`:
misura EBU R128 su segnale sintetico, job di analisi/normalizzazione reale,
output entro target, originale intatto, selezione master esplicita, endpoint
privato con range completi/parziali/suffix/invalidi e markup del confronto
A/B. Verifica del 2026-09-09: 259 test passati; `ruff check .`, `mypy app`,
sintassi JavaScript e `alembic check` puliti. La migrazione `a8407f12c9e4`
ha superato upgrade, backfill, downgrade e nuovo upgrade nel database QA.

I test di SIP-0008 sintetizzano l'audio con ffmpeg al volo invece di portarsi
dietro dei binari nel repository: il picco atteso e' noto per costruzione, e
non dipende da un file registrato che nessuno puo' piu' verificare.

Servono quindi `ffmpeg` e un font (`fonts-dejavu-core`): entrambi sono
nell'immagine e installati esplicitamente in CI. Senza il font, `drawtext`
fallisce a runtime e i test di rendering cadono con un errore che non dice
perche'.

## Isolamento

I test del vault usano `tmp_path` e non toccano il volume reale. La fixture
`isolated_vault` azzera la cache di `get_settings` prima e dopo ogni test:
senza quello il primo test che legge la configurazione la congela per tutti gli
altri, e il vault isolato non verrebbe applicato.

La fixture `clean_redis` svuota il database Redis dei contatori fra un test e
l'altro: senza, il primo test che esaurisce i tentativi di login bloccherebbe
tutti quelli successivi.

## Database nei test

I test che toccano il database usano `DB_NAME_TEST` (default `sonarpush_test`),
creato al volo se non esiste. Lo schema e' applicato una volta per sessione con
`create_all` — e' l'unico posto dove e' ammesso: il database e' monouso, e
passare da Alembic a ogni sessione allungherebbe la suite senza aggiungere
copertura, visto che le migrazioni sono gia' verificate a parte da
`alembic upgrade head` e `alembic check` in CI.

Ogni test gira dentro una transazione annullata alla fine. I `commit()` fatti
nel codice applicativo sono annidati in quella transazione esterna e non
toccano mai il database per davvero.

## Regola obbligatoria

**Ogni modifica a `app/services/vault.py` deve includere i test
corrispondenti.** E' il componente su cui poggia l'unica garanzia che il
prodotto promette all'utente: che un file caricato non sopravviva. Una
regressione li' non produce un errore visibile — produce file che restano.

## Cosa serve quando arrivano i connettori

I test dei connettori (SIP-0009) e dell'ingest Spotify (SIP-0011) non devono
chiamare le API reali:

- risposte registrate per successo, 401, 429, 5xx;
- verifica che il dry-run non emetta nessuna richiesta HTTP;
- verifica che nessun segreto compaia nei log su errore.

Un test che chiama davvero YouTube consuma quota, e' lento e fallisce quando la
rete non c'e'.
