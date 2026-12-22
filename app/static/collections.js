/* Raccolte: un elenco che si apre una riga alla volta (SIP-0057).
 *
 * I brani si aggiungono da dove li si vede (SIP-0052). L'elenco si ascolta e
 * basta; rinominare, riordinare, togliere ed eliminare stanno nella pagina
 * di modifica di ogni playlist (SIP-0091).
 */
(() => {
  const root = document.querySelector('#collections-workspace');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const message = document.querySelector('#collections-message');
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
      if (!open) history.replaceState(null, '', '#' + body.id);
      else if (location.hash === '#' + body.id) history.replaceState(null, '', location.pathname + location.search);
      button.querySelector('.collection-caret').textContent = open ? '▶' : '▼';
    });
  });

  // An address like /raccolte#collection-3 opens that collection (SIP-0085).
  const wanted = /^#collection-\d+$/.test(window.location.hash)
    ? root.querySelector(`[data-collection-toggle="${window.location.hash.slice(12)}"]`)
    : null;
  if (wanted && wanted.getAttribute('aria-expanded') !== 'true') {
    wanted.click();
    wanted.scrollIntoView({ block: 'start' });
  }

  // ▶ accanto al nome: apre la playlist e parte dal primo brano con l'audio.
  root.querySelectorAll('[data-collection-play]').forEach(button => {
    button.addEventListener('click', () => {
      const id = button.dataset.collectionPlay;
      const toggle = root.querySelector(`[data-collection-toggle="${id}"]`);
      if (toggle && toggle.getAttribute('aria-expanded') !== 'true') toggle.click();
      const first = document.querySelector(`#collection-${id} [data-play-url]:not([disabled])`);
      if (first && first.getAttribute('aria-pressed') !== 'true') first.click();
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

  async function saveOrder(queue, ids, title = queue.dataset.title) {
    const id = queue.dataset.collectionId;
    const saved = await request(`/api/catalog/collections/${id}`, 'PUT', {
      title,
      description: '',
      cover_media_id: null,
      track_ids: ids,
      expected_revision: Number(queue.dataset.revision),
    });
    queue.dataset.revision = String(saved.revision ?? Number(queue.dataset.revision) + 1);
  }

  const rename = root.querySelector('[data-collection-rename]');
  const editQueue = root.querySelector('[data-collection-id]');
  if (rename && editQueue) rename.addEventListener('submit', async event => {
    event.preventDefault();
    const button = rename.querySelector('button');
    button.disabled = true;
    try {
      await saveOrder(editQueue, orderOf(editQueue), String(new FormData(rename).get('title')).trim());
      window.location.reload();
    } catch (error) { show(error.message, true); button.disabled = false; }
  });

  root.querySelectorAll('ol[data-collection-id]').forEach(queue => {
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
    try { await request(`/api/catalog/collections/${button.dataset.delete}`, 'DELETE'); window.location.href = '/raccolte'; }
    catch (error) { show(error.message, true); button.disabled = false; }
  }));
})();
