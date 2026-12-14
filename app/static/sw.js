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
<p>sonarpush lavora sui file del tuo archivio, che stanno sul server: senza
rete non c'è nessun brano da mostrare. Riprova quando torni in linea.</p>
</div></body></html>`;

// Solo cio' che ha l'impronta nel nome: pagine e API non si conservano mai,
// perche' dipendono dalla sessione e dai dati.
function cacheable(url) {
  return url.pathname.startsWith('/static/dist/assets/')
    || url.pathname.startsWith('/static/fonts/')
    || url.pathname.startsWith('/static/icons/');
}

// Niente skipWaiting automatico: il momento dell'aggiornamento lo sceglie
// l'autore dalla striscia di avviso (SIP-0062).
self.addEventListener('install', () => {});

self.addEventListener('message', event => {
  // Fa una cosa sola: un messaggio diverso viene ignorato.
  if (event.data && event.data.action === 'skipWaiting') self.skipWaiting();
});

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key !== VERSION) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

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

  // Tutto il resto passa dalla rete. Se manca e si stava chiedendo una
  // pagina, si dice cosa succede invece di mostrare l'errore del browser.
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).catch(() => new Response(OFFLINE, {
        status: 503,
        headers: { 'Content-Type': 'text/html; charset=utf-8' },
      })),
    );
  }
});
