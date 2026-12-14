/* Raccolte: un elenco che si apre una riga alla volta (SIP-0057).
 *
 * I brani si aggiungono da dove li si vede (SIP-0052); qui si ascoltano, si
 * riordinano e si tolgono, che e' il posto dove si vede cosa si sta facendo.
 */
(() => {
  const root = document.querySelector('#collections-workspace');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const message = document.querySelector('#collections-message');
  const player = document.querySelector('#collection-audio');
  const nowPlaying = document.querySelector('#collection-now-playing');
  let activeButton = null;

  function show(text, error = false) {
    message.textContent = text;
    message.className = error ? 'error' : 'notice';
  }

  async function request(url, method, body) {
    const response = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.');
    }
    return data;
  }

  // ── aprire una riga ──────────────────────────────────────────────────
  root.querySelectorAll('[data-collection-toggle]').forEach(button => {
    const body = document.querySelector(`#collection-${button.dataset.collectionToggle}`);
    if (!body) return;
    button.addEventListener('click', () => {
      const open = button.getAttribute('aria-expanded') === 'true';
      button.setAttribute('aria-expanded', String(!open));
      body.hidden = open;
      button.querySelector('.collection-caret').textContent = open ? '▶' : '▼';
    });
  });

  // ── creare ───────────────────────────────────────────────────────────
  const form = root.querySelector('[data-collection-form]');
  if (form) form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"], button:not([type])');
    button.disabled = true;
    try {
      // Nasce vuota: i brani si aggiungono da dove li si vede (SIP-0057).
      await request('/api/catalog/collections', 'POST', {
        title: new FormData(form).get('title'),
        description: '',
        cover_media_id: null,
        track_ids: [],
        expected_revision: null,
      });
      window.location.href = '/raccolte';
    } catch (error) { show(error.message, true); button.disabled = false; }
  });

  // ── togliere e riordinare ────────────────────────────────────────────
  function orderOf(queue) {
    return [...queue.querySelectorAll('li[data-track-id]')].map(li => Number(li.dataset.trackId));
  }

  async function saveOrder(queue, ids) {
    const id = queue.dataset.collectionId;
    const saved = await request(`/api/catalog/collections/${id}`, 'PUT', {
      title: queue.closest('.collection-row').querySelector('strong').textContent,
      description: '',
      cover_media_id: null,
      track_ids: ids,
      expected_revision: Number(queue.dataset.revision),
    });
    queue.dataset.revision = String(saved.revision ?? Number(queue.dataset.revision) + 1);
  }

  root.querySelectorAll('[data-play-queue][data-collection-id]').forEach(queue => {
    queue.querySelectorAll('[data-remove-track]').forEach(button => {
      button.addEventListener('click', async () => {
        const row = button.closest('li');
        if (!await window.sonarpushConfirm('Togliere questo brano dalla raccolta? Il brano resta nel catalogo.')) return;
        button.disabled = true;
        try {
          await saveOrder(queue, orderOf(queue).filter(id => id !== Number(row.dataset.trackId)));
          window.location.reload();
        } catch (error) { show(error.message, true); button.disabled = false; }
      });
    });
    queue.querySelectorAll('[data-move]').forEach(button => {
      button.addEventListener('click', async () => {
        const row = button.closest('li');
        const ids = orderOf(queue);
        const at = ids.indexOf(Number(row.dataset.trackId));
        const to = button.dataset.move === 'up' ? at - 1 : at + 1;
        if (to < 0 || to >= ids.length) return;
        [ids[at], ids[to]] = [ids[to], ids[at]];
        button.disabled = true;
        try { await saveOrder(queue, ids); window.location.reload(); }
        catch (error) { show(error.message, true); button.disabled = false; }
      });
    });
  });

  root.querySelectorAll('[data-delete]').forEach(button => button.addEventListener('click', async () => {
    if (!await window.sonarpushConfirm('Eliminare questa raccolta? I brani restano nel catalogo.')) return;
    button.disabled = true;
    try { await request(`/api/catalog/collections/${button.dataset.delete}`, 'DELETE'); window.location.reload(); }
    catch (error) { show(error.message, true); button.disabled = false; }
  }));

  // ── ascoltare ────────────────────────────────────────────────────────
  function play(button) {
    if (!player || !button.dataset.playUrl) return;
    activeButton = button;
    player.src = button.dataset.playUrl;
    nowPlaying.textContent = button.dataset.playTitle;
    player.play().catch(error => show(error.message, true));
  }
  // La pagina di creazione non ha riproduttore: senza questa guardia lo
  // script si ferma qui e i comandi sopra restano senza ascoltatore.
  if (!player) return;
  root.querySelectorAll('[data-play-url]').forEach(button => button.addEventListener('click', () => play(button)));
  player.addEventListener('ended', () => {
    const queue = activeButton?.closest('[data-play-queue]');
    const buttons = queue ? [...queue.querySelectorAll('[data-play-url]')] : [];
    if (!buttons.length) return;
    // Finito l'ultimo riparte il primo: la raccolta gira finche' non la si
    // ferma, ed e' la raccolta aperta, non tutte (SIP-0057).
    const next = buttons[(buttons.indexOf(activeButton) + 1) % buttons.length];
    if (next) play(next);
  });
})();
