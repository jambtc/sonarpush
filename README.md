# sonarpush

Gestore self-hosted dei brani prima e dopo la distribuzione. Raccoglie dati,
crediti e file, conserva il master, prepara il pacchetto da consegnare a un
distributore esterno e registra codici e link ricevuti dopo la pubblicazione.

[Percorso del brano, scadenze e glossario](docs/ciclo-brano.md)

La homepage mostra lavorazioni aperte e concluse. Ogni brano ha una scheda per
metadati, crediti, audio, immagini, copertina, video, distribuzione, codici e
promozione e Concludi. Il tab finale riepiloga le parti sospese e permette di
chiudere la lavorazione senza eliminare i file; le operazioni attive bloccano
la chiusura. Documenti e partitura risultano pronti con almeno un elemento
per tipo. Codici e link richiedono ISRC, UPC/EAN della release, link Spotify
della traccia e distributore; i salvataggi parziali restano possibili.
Promozione è pronta con un testo salvato oppure un video promozionale o
YouTube generato, anche dopo la scadenza del relativo MP4. Profili artista,
etichette, distributori, enti, album e playlist sono anagrafiche riutilizzabili.

Audio → Eliminazione file rimuove solo originali audio, master, stem e copie
audio generate, con conferma digitata ELIMINA. Immagini, copertine, video e
documenti restano disponibili.

La lavorazione audio comprende analisi loudness, normalizzazione,
masterizzazione, equalizzatore a dieci bande, confronto A/B continuo,
separazione stem Standard o Accurata con risultati selezionabili e basi WAV temporanee senza uno strumento dalle nuove separazioni, antifruscio live leggero opzionale e download MP3 con tag e copia WAV temporanea per tastiere (44,1 kHz, 16 bit, stereo).
Il master applica antifruscio solo quando il relativo checkbox è attivo.
Audio → MIDI permette di scegliere
una separazione, vedere la forma d'onda di ogni stem, generare MIDI,
ascoltare le note sintetizzate e scaricare il file. **Scarica MIDI completo**
unisce i MIDI pronti della separazione scelta, con parti e strumenti attribuiti.
Servizio locale CPU con
Basic Pitch/ONNX, abilitato per impostazione predefinita. Se un vecchio `.env`
contiene `SP_MIDI_ENABLED=false`, impostarlo a `true` e ricreare API e worker.
MIDI e anteprima scadono dopo 24 ore; batteria tramite DrumScript DSP locale. Vedi
SIP-0069 e
SIP-0070.
Download audio, video, immagini e ZIP
eliminano i metadati ereditati dai file sorgenti; solo la copia MP3 reinserisce
i dati compilati nella scheda. Gli originali privati restano integri.
Immagini, video e Canvas si caricano
manualmente. Sonarpush adatta un'immagine compatibile a 3000x3000 su richiesta,
e monta nel subtab Video promozionale un video verticale da immagine, video
autore o Canvas e master;
il risultato si scarica anche dai materiali in Promozione.
Video → YouTube genera invece un MP4 1080p orizzontale dell'intero master,
con immagine centrale, seconda immagine di sfondo sfocata facoltativa,
artista e titolo, colore selezionabile, bordo audio-reattivo e spettro live.
Quattro sequenze: una immagine o un Canvas per tutto il brano; immagine →
Canvas; Canvas → immagine; immagine → Canvas → immagine. Sfondo sfocato
sempre facoltativo. Immagine iniziale per 15 secondi, finale negli ultimi 10;
Video autore o Canvas in loop con bordo proporzionato e senza bande nere aggiunte.
Anteprima immediata della scena selezionata, anche senza immagine iniziale.
Mostra avanzamento e timer; il risultato si ascolta, scarica ed elimina dalla
stessa sezione. MP4 YouTube e promozionali scadono dopo 24 ore: la pulizia
periodica elimina i file, conservando immagini, testi e impostazioni per
rigenerarli. Lo slider regola la sfocatura dello sfondo in entrambe le sezioni.
In Video e Canvas, Adatta a Canvas crea un nuovo MP4 muto 9:16 da un estratto
di 3–8 secondi, con anteprima del ritaglio e originale conservato.
Vedi SIP-0073.
Caricamento sul canale manuale, nessuna API YouTube.
Vedi SIP-0072. Non genera
o modifica immagini e non usa servizi video esterni.

Su iPhone/iPad con app installata, i download aprono Salva file senza lasciare
il brano: preparazione, poi Salva o condividi nel pannello iOS. File grandi o
non condivisibili si aprono separatamente nel browser.

La distribuzione agli store e la pubblicazione sui social restano manuali.
Sonarpush prepara ZIP, manifest, hash, testo promozionale e materiali raccolti;
non invia nulla a DistroKid, Spotify o ai social.

## Cosa non fa

- Non distribuisce direttamente agli store.
- Non pubblica automaticamente sui social.
- Non genera o modifica immagini e non genera video con AI.
- Non importa analytics Spotify e non contatta curatori.
- Non genera ascolti artificiali o interazioni automatiche.

I vincoli di piattaforma sono definiti in
SIP-0012.

## Stack

| Servizio | Tecnologia |
| --- | --- |
| API + Web UI | Python 3.12 + FastAPI + Jinja2 |
| Job asincroni | Celery worker |
| Scheduler | Celery beat |
| Database | PostgreSQL 16 + Alembic |
| Broker / cache | Redis 7 |
| Reverse proxy | Caddy |
| Testo promozionale | Template locali o LLM configurabile |
| Media processing | ffmpeg (nell'immagine API/worker) |

Nessuna installazione locale oltre a Docker: nessun `pip install`, nessun virtualenv,
nessun Python di sistema. Tutta la configurazione passa da `.env`.

## Quick start

```bash
cp .env.example .env
# genera i secret applicativi
./scripts/gen-secrets.sh

docker compose up -d
```

Applicazione disponibile su `http://localhost:30210`.

In production, set `SP_ENV=prod` and `SP_BASE_URL` to the public HTTPS origin.
Startup rejects local, insecure or malformed production origins. The production
workflow sets `https://sonarpush.jamprojects.it` for API, worker and beat through
Compose, overriding stale `.env` values without modifying that file. Public
canonical, Open Graph, JSON-LD, robots and sitemap URLs use this origin.

L'entrypoint attende Postgres e Redis, applica le migrazioni e crea l'utente
iniziale. Le credenziali di accesso sono `SP_ADMIN_EMAIL` e
`SP_ADMIN_PASSWORD` in `.env`, generate da `gen-secrets.sh`.

Per usare il modello linguistico locale per il solo testo promozionale:

```bash
docker compose --profile local-llm up -d
```

## Aggiornare un'installazione

```bash
git pull
docker compose build
docker compose up -d --force-recreate
```

Entrambi i comandi servono, e l'ordine conta.

`build` ricompila il pacchetto frontend dentro l'immagine. `--force-recreate`
ricrea i contenitori: senza, restano in piedi quelli vecchi e continuano a
eseguire il codice Python precedente — un tipo di lavorazione appena aggiunto
risulta "non supportato" finche' il worker non riparte.

Ricreare e' necessario anche per il solo frontend: l'entrypoint copia il
pacchetto compilato dall'immagine sopra quello presente nel volume di lavoro,
quindi una ricompilazione fatta fuori dall'immagine viene sovrascritta al primo
avvio. Se dopo un aggiornamento la pagina sembra quella di prima, il pacchetto
servito e' quello dell'immagine vecchia.

`build` senza argomenti, non `build api`: api, worker e beat sono immagini
distinte. Costruirne una sola lascia le altre indietro, e il worker si
ritrova a eseguire codice diverso da quello dell'api.

Dall'aggiornamento del 2026-09-21 la conservazione dell'audit dichiarata da
SIP-0015 viene applicata davvero: al primo passaggio giornaliero vengono
rimossi gli eventi piu' vecchi di `SP_AUDIT_RETENTION_MONTHS` (24 mesi di
default). Chi vuole conservarli deve alzare o azzerare quella variabile prima
di aggiornare.

Dall'aggiornamento del 2026-12-22 (SIP-0087) nel database restano solo gli
eventi sensibili: accessi, download, eliminazioni e consegna. Gli altri vanno
nel log dell'applicazione, e la potatura giornaliera cancella anche quelli gia'
salvati. Il default di `SP_AUDIT_RETENTION_MONTHS` scende a 12: chi lo ha
scritto a 24 nel proprio `.env` deve cambiarlo a mano. I log dei container
ruotano (5 file da 10 MB per servizio) solo dopo un `docker compose up -d`.

Elenco dei brani e playlist suonano una copia MP3 del master attivo (SIP-0086),
preparata dal worker una volta al minuto: dopo l'aggiornamento servono `worker`
e `beat` aggiornati, non solo l'api. Lo spazio occupato e' di circa 1,4 MB per
minuto di musica, una copia per brano.

Le migrazioni vengono applicate dall'entrypoint: non serve eseguirle a mano.

## Comandi di sviluppo

```bash
# test
docker compose exec api pytest

# lint + type check
docker compose exec api ruff check .
docker compose exec api mypy app

# shell applicativa
docker compose exec api python

# log dei worker
docker compose logs -f worker beat
```

## Flusso operativo

```
[ brano finale ]
      |
      +--> DistroKid  ->  Spotify / Apple Music / store   (manuale, fuori scope)
      |
      +--> sonarpush
             |
             +-- Archivio       : master, copertina, immagini, video e Canvas
             +-- Audio          : analisi, master, EQ, stem e confronto A/B
             +-- Diritti        : crediti, depositi, documenti e codici
             +-- Raccolte       : album, EP e playlist di lavoro
             +-- Distribuzione  : manifest, hash e ZIP da consegnare a mano
             +-- Video          : Canvas e video promozionali generati localmente
             +-- Promozione     : testo, download materiali e link da usare a mano
```

Homepage `/` elenca i brani con stato lavorazione (aperto/concluso) e stato
distribuzione, ricerca, filtri e paginazione (SIP-0023). Un brano si crea da
li' e si lavora nella sua scheda a tab: il percorso guidato che viveva su
`/lavorazione` e' uscito dal prodotto (SIP-0045).

La cifratura a riposo e' un residuo aperto: la sovrascrittura non garantisce
la distruzione fisica su SSD/filesystem CoW. Copertine persistenti escluse
dalla promessa di effimerita' del vault.

## Documentazione

- [`docs/architecture.md`](docs/architecture.md) — architettura tecnica di riferimento
- [`docs/testing.md`](docs/testing.md) — setup dei test

## Licenza

SonarPush è distribuito con licenza GPL-3.0-or-later: vedi [LICENSE](LICENSE). È la licenza richiesta da `matchering`, usato per il mastering.

I brani, i file audio e video e i metadati elaborati con SonarPush restano dei rispettivi titolari dei diritti.

I nuovi master WAV PCM interi e le copie WAV scaricate per la consegna usano
un’intestazione PCM semplice, verificata senza cambiare i campioni audio.
Il dossier mostra separatamente lo stato del contenitore; non predice il badge
lossless di Spotify. Gli originali archiviati restano invariati. Float e layout
multicanale non vengono convertiti implicitamente. Vedi
SIP-0076.

Per recuperare il bit depth mancante nei vecchi record audio, eseguire
`docker compose exec -T api python -m scripts.backfill_audio_metadata` per
l’anteprima, poi lo stesso comando con `--apply` per salvare soltanto i valori
mancanti. `--track-id ID` limita il recupero a un brano. File e pacchetti non
vengono riscritti. L’indicatore della risoluzione non conferma il badge Spotify.
Vedi SIP-0075.
