/* Profili artista: i collegamenti agli store vivono qui, mai nel modulo di un
   brano. Da SIP-0053 ogni profilo ha la sua pagina, e leggere e modificare
   sono due stati della stessa, non due moduli sempre aperti. */
(() => {
  const root = document.querySelector('#artist-profiles');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const message = document.querySelector('#artist-message');
  const platforms = ['spotify', 'apple_music', 'youtube_music', 'amazon_music', 'deezer', 'tidal', 'website'];

  function show(text, error = false) {
    message.textContent = text;
    message.className = error ? 'error' : 'notice';
    message.scrollIntoView({ behavior: 'smooth' });
  }

  async function request(url, method, body) {
    const response = await fetch(url, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.');
    return data;
  }

  function payload(form) {
    const data = new FormData(form);
    const existing = data.get('existing_on_stores');
    return {
      name: data.get('name'),
      existing_on_stores: existing === '' ? null : existing === 'true',
      links: Object.fromEntries(platforms.map(platform => [platform, data.get(`link_${platform}`)])),
      notes: data.get('notes'),
    };
  }

  root.querySelectorAll('[data-artist-form]').forEach(form => form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const id = form.dataset.profileId;
    try {
      await request(id ? `/api/catalog/artists/${id}` : '/api/catalog/artists', id ? 'PUT' : 'POST', payload(form));
      window.location.href = form.dataset.after || window.location.pathname;
    } catch (error) {
      show(error.message, true);
      button.disabled = false;
    }
  }));

  // Modifica e lettura sono due stati della stessa pagina: chi modifica vede
  // le stesse cose nello stesso posto e non deve ritrovare dove stava.
  const readPanel = root.querySelector('[data-artist-read]');
  const editPanel = root.querySelector('[data-artist-editor]');
  const editButton = document.querySelector('[data-artist-edit]');
  function showEditor(editing) {
    if (!readPanel || !editPanel) return;
    readPanel.hidden = editing;
    editPanel.hidden = !editing;
    if (editButton) editButton.hidden = editing;
    if (editing) editPanel.querySelector('input[name="name"]')?.focus();
  }
  editButton?.addEventListener('click', () => showEditor(true));
  root.querySelector('[data-artist-cancel]')?.addEventListener('click', () => {
    // Annullare non salva: il modulo torna com'era all'apertura della pagina.
    editPanel?.querySelector('form')?.reset();
    showEditor(false);
  });

  root.querySelectorAll('[data-delete-artist]').forEach(button => button.addEventListener('click', async () => {
    if (!await window.sonarpushConfirm('Eliminare questo profilo artista?')) return;
    button.disabled = true;
    try {
      await request(`/api/catalog/artists/${button.dataset.deleteArtist}`, 'DELETE');
      window.location.href = button.dataset.after || window.location.pathname;
    } catch (error) {
      show(error.message, true);
      button.disabled = false;
    }
  }));
})();
