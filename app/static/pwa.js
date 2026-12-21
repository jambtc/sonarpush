/* Avviso di nuova versione e invito all'installazione (SIP-0062).
 *
 * Il service worker resta in attesa invece di prendere il controllo da solo:
 * il momento dell'aggiornamento lo sceglie l'autore, non il browser.
 */
(() => {
  const banner = document.querySelector('#pwa-update');
  const applyButton = banner?.querySelector('[data-pwa-apply]');
  const laterButton = banner?.querySelector('[data-pwa-later]');
  const installItem = document.querySelector('#pwa-install');
  let waiting = null;
  let reloading = false;
  let dismissed = false;

  // Cosa l'autore ha toccato dopo il caricamento. Confrontare un campo con il
  // proprio valore predefinito non funziona: un `<select>` reso senza
  // `selected` esplicito risulta sempre diverso, e ce ne sono ventidue nella
  // scheda di un brano. Con quel confronto l'avviso non compariva mai.
  let touched = false;
  const remember = event => {
    if (event.target.closest('#pwa-update')) return;
    touched = true;
  };
  document.addEventListener('input', remember, true);
  document.addEventListener('change', remember, true);

  // Ricaricare non interrompe una lavorazione — quella sta sul server — ma
  // interrompe chi ne guarda l'avanzamento.
  function working() {
    return [...document.querySelectorAll('[data-job-timer]')]
      .some(timer => timer.dataset.running === 'true');
  }

  function busy() {
    return touched || working();
  }

  function offerUpdate(worker) {
    waiting = worker;
    if (!banner || dismissed || busy()) return;
    banner.hidden = false;
  }

  applyButton?.addEventListener('click', () => {
    if (!waiting || reloading) return;
    reloading = true;
    applyButton.disabled = true;
    waiting.postMessage({ action: 'skipWaiting' });
    // Se il cambio di controllo non arriva, si ricarica comunque.
    window.setTimeout(() => window.location.reload(), 3000);
  });

  laterButton?.addEventListener('click', () => {
    dismissed = true;
    if (banner) banner.hidden = true;
  });

  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (reloading) window.location.reload();
    });
    window.addEventListener('load', () => {
      navigator.serviceWorker.register('/sw.js', { updateViaCache: 'none' })
        .then(registration => {
          if (registration.waiting) offerUpdate(registration.waiting);
          registration.addEventListener('updatefound', () => {
            const arriving = registration.installing;
            if (!arriving) return;
            arriving.addEventListener('statechange', () => {
              if (arriving.state === 'installed' && navigator.serviceWorker.controller) {
                offerUpdate(arriving);
              }
            });
          });
        })
        .catch(() => {});
    });
  }

  // ── invito all'installazione ────────────────────────────────────────
  const installed = window.matchMedia('(display-mode: standalone)').matches
    || window.navigator.standalone === true;
  if (!installItem || installed) return;
  const apple = /iphone|ipad|ipod/i.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const help = document.querySelector('#pwa-install-help');
  let prompt = null;

  if (apple && help) {
    installItem.hidden = false;
    installItem.setAttribute('aria-haspopup', 'dialog');
    installItem.setAttribute('aria-controls', help.id);
  }

  window.addEventListener('beforeinstallprompt', event => {
    event.preventDefault();
    prompt = event;
    installItem.hidden = false;
    installItem.removeAttribute('aria-haspopup');
    installItem.removeAttribute('aria-controls');
  });

  window.addEventListener('appinstalled', () => {
    prompt = null;
    installItem.hidden = true;
  });

  installItem.addEventListener('click', async () => {
    if (prompt) {
      const offer = prompt;
      prompt = null;
      installItem.hidden = true;
      await offer.prompt();
    } else if (apple && help) {
      help.showModal();
    }
  });
})();
