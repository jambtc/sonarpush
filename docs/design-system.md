# Design system

Sistema visivo operativo di sonarpush, ispirato a `Dark Data Command
Center` (uno dei dieci archetipi di una raccolta di temi visivi) e adattata a un pannello operativo mono-utente, non
a un sito di marketing. Accettato il 2026-09-09, **rivisto il 2026-09-12**
su richiesta dell'autore: stessa direzione (nessun cambio di archetipo),
nuova palette e nuova tipografia. Implementazione in `app/static/app.css` e
nei template e in `frontend/styles/app.css`, compilato da Vite nel container.

## Perche' questo archetipo (invariato dal 9 settembre)

sonarpush non ha una landing page da vendere: ha un operatore che decide se
un master e' pronto, se un pacchetto va approvato, se un job e' bloccato.
Tra i dieci archetipi di riferimento, `Dark Data Command Center` — "un
centro di comando professionale per chi prende decisioni ad alto rischio" —
resta l'unico pensato per un'interfaccia di lavoro densa di dati e stati,
non per convertire un visitatore. Verificato di nuovo il 2026-09-12
guardando gli altri nove uno per uno (Glassmorphism SaaS, Neo-Brutalist,
Luxury Editorial, Apple-Style Product Launch, Bento Grid SaaS,
Retro-Futurist 3D, Japanese Minimalism, Organic Editorial, High-End Digital
Studio): tutti orientati a hero/CTA/pricing/testimonial per convincere un
visitatore. sonarpush e' un pannello autenticato mono-utente, non li ha e
non deve averli.

## Tipografia (rivista 2026-09-12)

`Inter` per interfaccia e testo, `JetBrains Mono` per tutto cio' che e' dato
tecnico: ID, hash, timestamp, LUFS/dBTP, stati dei job, codici ISRC/UPC —
con `font-variant-numeric: tabular-nums` cosi' le cifre si allineano in
colonna invece di "ballare" a larghezza variabile.

| Ruolo | Font-stack |
| --- | --- |
| Interfaccia (prosa, form, bottoni, titoli) | `"Inter", ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif` |
| Dati tecnici (ID, hash, timestamp, LUFS, codici, stato job) | `"JetBrains Mono", ui-monospace, "SF Mono", "Cascadia Code", "Roboto Mono", monospace` |

Font auto-ospitati in `app/static/fonts/` (licenza SIL Open Font,
redistribuibile — stessa famiglia di licenza gia' verificata per Geist,
verificata di nuovo per Inter e JetBrains Mono), nessuna chiamata a Google
Fonts o CDN a runtime: stessa logica gia' in vigore (SIP-0012, non chiamare
terzi senza necessita').

Precedente: `Geist Sans`/`Geist Mono`. Cambiati su richiesta esplicita
dell'autore il 2026-09-12, non per un difetto dei precedenti (che restavano
tecnicamente validi). File installati: `Inter-Variable.woff2` (352 KB,
release ufficiale `rsms/inter` v4.1), `JetBrainsMono-Variable.woff2`
(114 KB, convertito da TTF a WOFF2 con `fonttools` dalla release ufficiale
`JetBrains/JetBrainsMono` v2.304 — quella release non pubblica un woff2
diretto).

## Colore (rivisto 2026-09-12)

Base confermata, valori aggiornati su richiesta dell'autore:

| Token | Valore | Uso |
| --- | --- | --- |
| `--bg` | `#0f1117` | Sfondo pagina |
| `--panel` | `#181b24` | Pannelli, card |
| `--line` | `#2a2f3d` | Bordi, separatori |
| `--text` | `#f0f4f8` | Testo primario |
| `--muted` | `#8b949e` | Testo secondario, etichette (invariato) |

Colori di stato:

| Token | Valore | Significato |
| --- | --- | --- |
| `--success` | `#10b981` | Concluso, pubblicato, accettato, disponibile |
| `--info` | `#3b82f6` | In coda, proposto, bozza, in attesa |
| `--progress` | `#f59e0b` | In elaborazione, in corso, da correggere |
| `--danger` | `#ef4444` | Fallito, cancellato, eliminato, conflitto |
| `--signal` | `#06b6d4` | Lettura di una misura (loudness/LUFS), non uno stato di job — colore apposta distinto dai quattro sopra, cosi' un meter non si legge per errore come un badge di stato |

Accento di marca, **con una correzione rispetto alla richiesta originale**
(vedi *Verifica di contrasto* sotto): la tinta unica richiesta (indigo
`#6366f1`) risulta 3.85:1 su `--panel` come testo diretto, sotto la soglia
AA 4.5:1 per testo normale. Risolto con due toni invece di uno:

| Token | Valore | Uso |
| --- | --- | --- |
| `--accent` | `#818cf8` (indigo-400) | Testo, link, bordi, focus ring, tab attiva — dove l'accento e' testo o linea sottile su sfondo scuro |
| `--accent-fill` | `#4f46e5` (indigo-600) | Sfondi pieni (bottone primario, scelta attiva del player A/B) con testo chiaro sopra |

Il viola (`#8b5cf6`) offerto come alternativa non e' stato adottato come
secondo accento: due accenti "di marca" in competizione indebolirebbero
proprio la gerarchia visiva che un accento dovrebbe risolvere. Resta
un'opzione se in futuro serve un colore dedicato a contenuti generati da AI,
distinto dall'azione primaria.

`--warn` resta alias di `--progress` per compatibilita' con le regole
esistenti (nessuna rinomina forzata di ogni selettore in un solo
passaggio — stesso principio gia' scritto il 9 settembre).

Ogni badge di stato abbina colore e testo (mai il solo colore), incluso il
nuovo blocco "Stato del sistema" in `/archivio`, prima testo semplice
colorato via `.on`/`.off`, ora badge `.state` con pallino — stessa forma
gia' in uso per job/asset/release, non una forma nuova per i servizi.
(Dal 2026-12-22 la pagina `/archivio` non esiste piu', SIP-0087: il blocco
"Stato del sistema" e' uscito con lei.)

### Perche' non i badge SIP in interfaccia

La proposta originale chiedeva chip tipo "[SIP-0022]" visibili in UI.
Confermato con l'autore: no. Regola gia' in vigore per questo progetto —
i numeri SIP sono governance interna (per chi legge `docs/sip/`), non
informazione per chi usa il pannello. Le etichette restano funzionali
("Loudness verificato", "Archivio persistente", "Copia scaricabile"), mai
un riferimento a un numero di proposta.

## Verifica di contrasto (ricalcolata 2026-09-12, WCAG relative luminance)

Non riproposta per fiducia nella palette precedente: ricalcolata da zero
sui valori nuovi, perche' la richiesta originale non la includeva.

| Coppia | Rapporto | Soglia | Esito |
| --- | --- | --- | --- |
| `--text` su `--bg` | 17.07:1 | AA testo normale (4.5:1) | supera ampiamente |
| `--text` su `--panel` | 15.56:1 | AA testo normale | supera ampiamente |
| `--muted` su `--bg` | 6.14:1 | AA testo normale | supera |
| `--muted` su `--panel` | 5.59:1 | AA testo normale | supera |
| `--success` su `--panel` | 6.78:1 | AA testo normale | supera |
| `--info` su `--panel` | 4.68:1 | AA testo normale | supera (di poco) |
| `--progress` su `--panel` | 8.01:1 | AA testo normale | supera ampiamente |
| `--danger` su `--panel` | 4.57:1 | AA testo normale | supera (di poco) |
| `--signal` su `--panel` | 7.08:1 | AA testo normale | supera |
| `--accent` (indigo-400) su `--panel` | 5.77:1 | AA testo normale | supera |
| **indigo `#6366f1` (richiesta originale) su `--panel`, come testo** | **3.85:1** | AA testo normale | **non supera — per questo esiste `--accent`/`--accent-fill` distinti, non un solo valore** |
| `--text` su `--accent-fill` (bottone primario) | 5.69:1 | AA testo normale | supera |
| `--danger` (bottone), testo scuro `#2a0a0a` sopra | 4.87:1 | AA testo normale | supera (pattern gia' esistente, riverificato sul nuovo rosso) |
| `--success` (bottone), testo scuro `#06210f` sopra | 6.72:1 | AA testo normale | supera (pattern gia' esistente, riverificato sul nuovo verde) |

Nota per chi riusa questa palette altrove: il rosso/verde "pieni" reggono
meglio con testo scuro sopra che con testo chiaro (`--text` su `--danger` da'
solo 3.4:1, su `--success` solo 2.3:1) — l'indigo e' il caso opposto, regge
meglio con testo chiaro. Non e' un'inconsistenza nella palette, e' una
proprieta' reale delle tinte (l'indigo e' piu' scuro percettivamente a
parita' di saturazione): usare il pattern gia' verificato sopra per ognuna,
non assumere che lo stesso trattamento vada bene per tutte.

## Spaziatura e layout v2

Scala 4/8/12/16/24/32/48px. Shell desktop con rail da 240px e contenuto fino
a 1480px; sotto 900px il rail diventa navigazione inferiore. Card e pannelli
usano raggi semantici 10/16/24px. A 320px contenuto e azioni restano su una
colonna senza dipendere da hover.

## Componenti

**Badge di stato**: pallino colorato (8px, uno dei cinque token di stato) +
testo, mai il solo colore o bordo. Applicato a `.state` e ora anche al
blocco "Stato del sistema" (`/archivio`, rimosso con SIP-0087), prima solo
testo colorato.

**Stato servizi** (`.service-status`): variante orizzontale dei badge di
stato per un elenco corto di flag (ambiente, pubblicazione, agenti AI,
outreach, TTL vault) — stessa forma `.state`, disposizione a riga invece che
a colonna.

**Meter loudness** (`.loudness-meter`): barra orizzontale con marcatore
target, colore `--signal` (ciano) invece di uno dei quattro colori di
stato — la misura non e' "in coda" o "fallita", e' un valore su una scala.
Implementato per davvero nella tab Audio della scheda brano (non solo
qui come esempio): mostra dove cade il loudness integrato rispetto al
target Spotify su una scala -24..0 LUFS.

**Pannelli**: bordo (`1px solid var(--line)`) piu' un'ombra leggera
(`0 1px 2px rgba(0,0,0,.4)`) sul pannello di primo livello — non applicata
ai riquadri annidati dentro un pannello (una seconda ombra dentro una gia'
presente appesantisce senza aggiungere profondita' percepita).

**Bottoni**: primario pieno (`--accent-fill` con testo `--text` sopra),
ghost secondario (invariato), danger — pieno rosso con testo scuro sopra,
stesso pattern gia' verificato per il verde.

## Esempio: Card Brano

Card reale della homepage (`app/templates/homepage.html`): copertina 16:9,
stato, avanzamento per fasi e singola prossima azione.

```jinja
<li class="track-card" data-track-row="{{ row.track.id }}">
  <a class="track-cover" href="/brani/{{ row.track.id }}">
    {% if row.has_cover %}
    <img src="/api/tracks/{{ row.track.id }}/artwork" alt="Copertina di {{ row.track.title }}">
    {% else %}
    <span class="cover-empty">Copertina mancante</span>
    {% endif %}
  </a>
  <div class="track-card-body">
    <h2>{{ row.track.title }}</h2>
    <div class="progress-line"><span style="--progress: {{ row.progress }}%"></span></div>
    <a class="next-step" href="{{ row.next_href }}">{{ row.next_action }}</a>
  </div>
</li>
```

## Esempio: meter Loudness / confronto A/B

Anche questo e' markup reale (`app/templates/track.html`, tab Audio), non
un mockup: il confronto A/B esisteva gia' da SIP-0024, il meter e' quanto
aggiunto in questa revisione.

```jinja
<div class="loudness-meter" role="img" aria-label="Integrato {{ lufs }} LUFS su un target di {{ target }} LUFS">
  <div class="loudness-meter-track">
    <div class="loudness-meter-fill" style="width: {{ measured_pct }}%"></div>
    <div class="loudness-meter-target" style="left: {{ target_pct }}%" title="Target {{ target }} LUFS"></div>
  </div>
  <div class="loudness-meter-scale"><span>-24 LUFS</span><span>0 LUFS</span></div>
</div>
```

Il player A/B stesso (originale/normalizzata/masterizzata/equalizzata, con
un solo audio alla volta e stato sincronizzato) e' invariato da SIP-0024/
0025/0030: cambia solo il colore della scelta attiva, ora `--accent-fill`
invece del vecchio `--accent` unico.

## Cosa resta escluso

Niente hero di marketing, pricing, testimonial, logo cloud, badge SIP in interfaccia:
non e' un sito da convertire e i numeri di proposta sono governance interna.
Niente glow permanente, gradient ambientali, blob decorativi, cursori
custom, scroll-jacking. Niente tema chiaro: il buio resta la scelta
esistente e coerente con l'archetipo.

## Migrazione

Additiva sui token CSS e i due file font (sostituiti, non aggiunti accanto
ai precedenti — Geist rimosso da `app/static/fonts/`). Nessuna migrazione
dati: solo `app/static/app.css`, i due nuovi file font, `LICENSE.txt`
aggiornato con entrambe le attribuzioni, e i pochi selettori dove
`--accent` era usato come sfondo pieno (bottone primario, scelta attiva del
player A/B, radio nativo, barra di progresso) — spostati su `--accent-fill`
per restare dentro la soglia di contrasto verificata sopra; i selettori
dove `--accent` era testo/bordo restano su `--accent` (ora piu' chiaro,
ancora conforme).

Verificato: 328 test, `ruff`/`mypy` puliti, font serviti con
`content-type: font/woff2` corretto sull'istanza reale, meter loudness
verificato con dati reali (`/brani/8`: -15.11 LUFS su un target di -14 LUFS
→ 37.0% di riempimento, marcatore target al 41.7%), badge di stato servizi
verificati su `/archivio` con dati reali.

## Decisioni (2026-09-12)

1. **Sostituzione, non convivenza**: la palette/tipografia precedenti
   (accettate il 9 settembre) sono sostituite per intero su richiesta
   esplicita dell'autore, non affiancate come tema alternativo.
2. **Due toni per l'accento**, non uno solo: la tinta unica richiesta non
   supera l'AA come testo diretto su `--panel` (3.85:1 misurato); risolto
   con `--accent`/`--accent-fill` invece di accettare un accento sotto
   soglia o snaturarlo schiarendolo fino a renderlo irriconoscibile.
3. **Niente badge SIP in interfaccia**: confermato che la regola esistente
   resta in vigore, la proposta originale su questo punto non e' stata
   adottata.
4. **Niente secondo accento viola**: tenuto come opzione futura per
   contenuti generati da AI, non introdotto ora per non competere con
   l'accento primario.

Proposta di revisione accettata con queste decisioni.
