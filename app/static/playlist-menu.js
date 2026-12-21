// Modale unica per aggiungere o rimuovere un brano dalle playlist (SIP-0052).
(() => {
  const host = document.querySelector('[data-playlists]');
  if (!host) return;
  let playlists = [];
  try { playlists = JSON.parse(host.textContent) || []; } catch (_) { return; }
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';
  let modal = null;
  let opener = null;

  const node = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  async function request(url, method = 'POST', body) {
    const response = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.');
    return data;
  }
  function close() {
    if (!modal) return;
    modal.close();
    modal.remove();
    modal = null;
    document.body.classList.remove('modal-open');
    const owner = opener?.closest('[popover]');
    if (owner && !owner.matches(':popover-open')) document.querySelector('[popovertarget="track-actions"]')?.focus();
    else opener?.focus();
    opener = null;
  }
  function openFor(button) {
    close();
    opener = button;
    const trackId = Number(button.dataset.playlistMenu);
    const title = button.dataset.playlistTitle;
    const dialog = node('dialog', 'playlist-modal');
    modal = dialog;
    dialog.setAttribute('aria-labelledby', 'playlist-modal-title');
    const header = node('header');
    const heading = node('div');
    const h2 = node('h2', '', 'Aggiungi alla playlist');
    h2.id = 'playlist-modal-title';
    heading.append(h2, node('p', 'playlist-track-name', title));
    const closeButton = node('button', 'playlist-modal-close', '×');
    closeButton.type = 'button';
    closeButton.setAttribute('aria-label', 'Chiudi');
    header.append(heading, closeButton);
    const filter = node('input');
    filter.type = 'search';
    filter.placeholder = 'Filtra le playlist';
    filter.autocomplete = 'off';
    filter.setAttribute('aria-label', 'Filtra playlist');
    const list = node('div', 'playlist-modal-list');
    const status = node('p', 'playlist-modal-status sub');
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    dialog.append(header, filter, list, status);
    filter.hidden = playlists.length < 2;
    dialog.addEventListener('cancel', event => { event.preventDefault(); close(); });
    const pending = new Set();

    const render = query => {
      list.replaceChildren();
      const visible = playlists.filter(playlist => playlist.title.toLowerCase().includes(query.toLowerCase()));
      if (!visible.length) {
        list.append(node('p', 'empty', playlists.length ? 'Nessuna playlist corrisponde al filtro.' : 'Nessuna playlist. Creane una in Raccolte.'));
        return;
      }
      visible.forEach(playlist => {
        const has = playlist.track_ids.includes(trackId);
        const row = node('article', 'playlist-modal-row');
        const copy = node('div');
        copy.append(node('strong', '', playlist.title), node('small', '', `${playlist.track_ids.length} bran${playlist.track_ids.length === 1 ? 'o' : 'i'}`));
        const action = node('button', has ? 'button button-ghost is-added' : 'button button-primary', has ? 'Rimuovi' : 'Aggiungi');
        action.type = 'button';
        action.disabled = pending.has(playlist.id);
        action.dataset.playlistId = playlist.id;
        action.setAttribute('aria-label', action.textContent + ' · ' + playlist.title);
        action.onclick = async () => {
          pending.add(playlist.id);
          action.disabled = true;
          try {
            if (has) {
              await request(`/api/catalog/collections/${playlist.id}/tracks/${trackId}`, 'DELETE');
              playlist.track_ids = playlist.track_ids.filter(id => id !== trackId);
              status.textContent = `Rimosso da «${playlist.title}».`;
            } else {
              await request(`/api/catalog/collections/${playlist.id}/tracks`, 'POST', { track_id: trackId });
              playlist.track_ids.push(trackId);
              status.textContent = `Aggiunto a «${playlist.title}».`;
            }
          } catch (error) {
            status.textContent = error.message;
          } finally {
            pending.delete(playlist.id);
            if (dialog.isConnected) {
              const restore = document.activeElement === document.body || document.activeElement === action;
              render(filter.value);
              if (restore) list.querySelector(`[data-playlist-id="${playlist.id}"]`)?.focus({ preventScroll: true });
            }
          }
        };
        row.append(copy, action);
        list.append(row);
      });
    };
    closeButton.onclick = close;
    filter.addEventListener('input', () => render(filter.value));
    dialog.addEventListener('click', event => {
      if (event.target !== dialog) return;
      const rect = dialog.getBoundingClientRect();
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) close();
    });
    document.body.append(modal);
    document.body.classList.add('modal-open');
    render('');
    dialog.showModal();
    if (!filter.hidden) filter.focus();
  }
  document.querySelectorAll('[data-playlist-menu]').forEach(button => button.addEventListener('click', () => openFor(button)));
})();
