/* iOS installed PWA: keep the dossier open instead of navigating to a file. */
(() => {
  const installed = navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches;
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent)
    || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const dialog = document.querySelector('#download-dialog');
  if (!ios || !installed || !dialog) return;
  const status = dialog.querySelector('#download-status');
  const share = dialog.querySelector('[data-download-share]');
  const browser = dialog.querySelector('[data-download-browser]');
  const close = dialog.querySelector('[data-download-close]');
  const limit = 64 * 1024 * 1024;
  let controller, file, version = 0;

  function downloadURL(value) {
    try {
      const url = new URL(value, location.href);
      if (url.origin !== location.origin || !/^https?:$/.test(url.protocol)) return null;
      return /^\/api\/(?:catalog\/(?:media\/\d+\/download|packages\/\d+\/download|tracks\/\d+\/(?:midi-complete|music-style\/(?:prompt|lyrics)\.txt))|assets\/\d+\/export)$/.test(url.pathname) ? url : null;
    } catch { return null; }
  }
  function filename(response) {
    const header = response.headers.get('Content-Disposition') || '';
    const encoded = header.match(/filename\*=UTF-8''([^;]+)/i);
    const plain = header.match(/filename="([^"]+)"|filename=([^;]+)/i);
    let value = plain?.[1] || plain?.[2]?.trim() || 'sonarpush-file';
    if (encoded) { try { value = decodeURIComponent(encoded[1]); } catch { /* use plain name */ } }
    return value.replace(/[\/\\\x00-\x1f\x7f]/g, '_').slice(0, 255) || 'sonarpush-file';
  }
  function clear() {
    version++; controller?.abort(); controller = null; file = null;
    share.disabled = true;
  }
  close.addEventListener('click', () => { clear(); dialog.close(); });
  dialog.addEventListener('cancel', clear);
  dialog.addEventListener('close', clear);

  async function prepare(url) {
    clear();
    const current = version;
    controller = new AbortController();
    browser.href = url.href; browser.hidden = true;
    status.textContent = 'Preparazione del file… Puoi chiudere e restare sul brano.';
    if (!dialog.open) dialog.showModal();
    try {
      if (!navigator.canShare || !navigator.share) {
        throw new Error('Usa Apri nel browser per salvare il file. Il brano resta aperto qui.');
      }
      const response = await fetch(url.href, { credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: controller.signal });
      if (!response.ok) throw new Error('File non disponibile. Verifica la connessione o accedi di nuovo.');
      const total = Number(response.headers.get('Content-Length')) || 0;
      if (total > limit || !response.body?.getReader) {
        controller.abort();
        throw new Error('Per questo file usa Apri nel browser. Il brano resta aperto qui.');
      }
      const reader = response.body.getReader();
      const chunks = []; let received = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (current !== version) return;
        if (done) break;
        received += value.byteLength;
        if (received > limit) {
          controller.abort();
          throw new Error('File grande: usa Apri nel browser. Il brano resta aperto qui.');
        }
        chunks.push(value);
        status.textContent = total ? `Preparazione del file… ${Math.min(100, Math.round(received / total * 100))}%` : `Preparazione del file… ${(received / 1048576).toFixed(1)} MB`;
      }
      if (current !== version) return;
      const type = (response.headers.get('Content-Type') || 'application/octet-stream').split(';')[0];
      file = new File(chunks, filename(response), { type });
      if (!navigator.canShare({ files: [file] })) {
        file = null;
        throw new Error('Formato non condivisibile: usa Apri nel browser. Il brano resta aperto qui.');
      }
      status.textContent = `${file.name} pronto. Tocca Salva o condividi, poi scegli Salva immagine, Salva video o Salva su File tra le opzioni disponibili.`;
      share.disabled = false;
    } catch (error) {
      if (current !== version) return;
      status.textContent = error.message || 'Preparazione non riuscita. Puoi aprire il file nel browser.';
      browser.hidden = false;
    }
  }
  share.addEventListener('click', async () => {
    if (!file || share.disabled) return;
    const current = version;
    share.disabled = true;
    try {
      // Separate tap preserves user activation even after a slow download.
      await navigator.share({ files: [file] });
      if (current === version) status.textContent = 'Condivisione chiusa. Puoi salvare di nuovo oppure tornare al brano con Chiudi.';
    } catch (error) {
      if (current !== version) return;
      if (error.name === 'AbortError') status.textContent = 'Operazione annullata. Puoi riprovare oppure tornare al brano con Chiudi.';
      else { status.textContent = 'Condivisione non disponibile. Usa Apri nel browser oppure Chiudi.'; browser.hidden = false; }
    } finally { if (current === version) share.disabled = !file; }
  });
  window.sonarpushDownload = value => {
    const url = downloadURL(value);
    if (!url) return false;
    prepare(url); return true;
  };
  document.addEventListener('click', event => {
    if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    const link = event.target.closest('a[href]');
    if (!link || link === browser || !downloadURL(link.href)) return;
    event.preventDefault(); window.sonarpushDownload(link.href);
  });
})();
