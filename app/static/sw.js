/* Service worker (SIP-0060).
 *
 * Serve all'installabilita', ma soprattutto non deve fare danni. Pochi giorni
 * fa un browser serviva uno script vecchio dalla cache e un comando restava
 * senza il suo ascoltatore, senza che dal server si vedesse niente: qui si
 * conservano solo i file con l'impronta nel nome, per i quali un contenuto
 * nuovo ha un indirizzo nuovo.
 */
// Sostituita a ogni richiesta con l'impronta del pacchetto costruito: una
// costante scritta a mano non cambierebbe a ogni rilascio, il file resterebbe
// identico e il browser non vedrebbe nessun aggiornamento da annunciare
// (SIP-0062).
const VERSION = '__SONARPUSH_BUILD__';
const OFFLINE = `
<!doctype html><html lang="it"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Senza connessione · sonarpush</title>
<style>
  body { margin:0; min-height:100vh; display:grid; place-items:center; padding:24px;
         background:#0b0e16; color:#f0f4f8; font:16px/1.5 system-ui, sans-serif; text-align:center; }
  p { color:#9aa3b2; max-width:28rem; }
</style></head><body><div>
<h1>Serve la connessione</h1>
<p>sonarpush lavora sui file del tuo archivio, che stanno sul server.
Riprova quando torni in linea.</p>
<p><a href="/scaricati" style="color:#a5b4fc">Ascolta i brani salvati sul telefono</a></p>
</div></body></html>`;

// La pagina dei brani salvati (SIP-0095) si apre anche senza rete: il worker
// la conserva con i file che usa, a ogni rilascio.
const SAVED_PAGE = '/scaricati';

function pageAssets(html) {
  const found = new Set();
  // Senza frammento ne' query: icons.svg#play e icons.svg#music sono un file.
  for (const match of html.matchAll(/(?:href|src)="(\/(?:static\/[^"?#]+|manifest\.webmanifest))[^"]*"/g)) {
    found.add(match[1]);
  }
  return [...found];
}

async function keepSavedPage(response) {
  const cache = await caches.open(VERSION);
  const html = await response.clone().text();
  await cache.put(SAVED_PAGE, response);
  await Promise.all(pageAssets(html).map(asset => cache.add(asset).catch(() => {})));
}

function offlinePage() {
  return new Response(OFFLINE, {
    status: 503,
    headers: { 'Content-Type': 'text/html; charset=utf-8' },
  });
}

// I brani salvati sul telefono (SIP-0094) stanno in un loro contenitore,
// riempito dalla pagina e mai svuotato dai rilasci.
const OFFLINE_CACHE = 'sonarpush-offline-v1';
const OFFLINE_AUDIO = /^\/__offline__\/audio\/(\d+)$/;

// Un solo intervallo "bytes=a-b", come fa il server: il lettore audio di
// iPhone non suona senza risposte parziali.
function byteRange(header, size) {
  const match = /^bytes=(\d*)-(\d*)$/.exec(header || '');
  if (!match || (match[1] === '' && match[2] === '')) return null;
  let start;
  let end;
  if (match[1] === '') {
    start = Math.max(0, size - Number(match[2]));
    end = size - 1;
  } else {
    start = Number(match[1]);
    end = match[2] === '' ? size - 1 : Math.min(Number(match[2]), size - 1);
  }
  if (start >= size || start > end) return { invalid: true };
  return { start, end };
}

async function offlineAudio(request, trackId) {
  const cache = await caches.open(OFFLINE_CACHE);
  const record = await cache.match(`/__offline__/tracks/${trackId}.json`);
  const saved = record ? await record.json().catch(() => null) : null;
  const stored = saved ? await cache.match(saved.audio) : null;
  if (!stored) return new Response('', { status: 404 });
  const blob = await stored.blob();
  const type = stored.headers.get('Content-Type') || 'audio/flac';
  const range = byteRange(request.headers.get('Range'), blob.size);
  const headers = { 'Content-Type': type, 'Accept-Ranges': 'bytes', 'Cache-Control': 'no-store' };
  if (!range) {
    return new Response(blob, { status: 200, headers: { ...headers, 'Content-Length': String(blob.size) } });
  }
  if (range.invalid) {
    return new Response('', { status: 416, headers: { 'Content-Range': `bytes */${blob.size}` } });
  }
  return new Response(blob.slice(range.start, range.end + 1), {
    status: 206,
    headers: {
      ...headers,
      'Content-Length': String(range.end - range.start + 1),
      'Content-Range': `bytes ${range.start}-${range.end}/${blob.size}`,
    },
  });
}

// Solo cio' che ha l'impronta nel nome: pagine e API non si conservano mai,
// perche' dipendono dalla sessione e dai dati.
function cacheable(url) {
  return url.pathname.startsWith('/static/dist/assets/')
    || url.pathname.startsWith('/static/fonts/')
    || url.pathname.startsWith('/static/icons/');
}

// Niente skipWaiting automatico: il momento dell'aggiornamento lo sceglie
// l'autore dalla striscia di avviso (SIP-0062).
self.addEventListener('install', event => {
  event.waitUntil(
    fetch(SAVED_PAGE, { credentials: 'same-origin', cache: 'no-store' })
      .then(response => (response.ok ? keepSavedPage(response) : null))
      .catch(() => {}),
  );
});

self.addEventListener('message', event => {
  // Fa una cosa sola: un messaggio diverso viene ignorato.
  if (event.data && event.data.action === 'skipWaiting') self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key !== VERSION && key !== OFFLINE_CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  // Un brano salvato suona dal telefono, senza passare dal server.
  const saved = OFFLINE_AUDIO.exec(url.pathname);
  if (saved) {
    event.respondWith(offlineAudio(request, saved[1]));
    return;
  }
  // La copertina di un brano salvato, quando la rete non risponde.
  if (url.pathname.startsWith('/api/tracks/') && url.pathname.endsWith('/artwork')) {
    event.respondWith(fetch(request).catch(async () => {
      const hit = await (await caches.open(OFFLINE_CACHE)).match(request);
      return hit || Response.error();
    }));
    return;
  }

  if (cacheable(url)) {
    event.respondWith((async () => {
      const hit = await caches.match(request);
      if (hit) return hit;
      const response = await fetch(request);
      if (response.ok) (await caches.open(VERSION)).put(request, response.clone());
      return response;
    })());
    return;
  }

  // La pagina dei brani salvati: dalla rete quando c'e', aggiornando la copia;
  // senza rete, la copia conservata.
  if (request.mode === 'navigate' && url.pathname === SAVED_PAGE) {
    event.respondWith((async () => {
      try {
        const response = await fetch(request);
        if (response.ok) event.waitUntil(keepSavedPage(response.clone()).catch(() => {}));
        return response;
      } catch {
        return (await caches.match(SAVED_PAGE)) || offlinePage();
      }
    })());
    return;
  }

  // I file statici che la pagina dei salvati usa, quando la rete manca.
  if (url.pathname.startsWith('/static/') || url.pathname === '/manifest.webmanifest') {
    event.respondWith(fetch(request).catch(async () => (await caches.match(request)) || Response.error()));
    return;
  }

  // Tutto il resto passa dalla rete. Senza rete qualunque pagina apre i
  // brani salvati, che sono la sola cosa utilizzabile (SIP-0096): aprire
  // l'app in modalita' aereo porta subito a cosa si puo' ascoltare.
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(async () => (await caches.match(SAVED_PAGE)) || offlinePage()));
  }
});
