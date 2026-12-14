/* Etichette, distributori ed enti di collecting (SIP-0059).
 *
 * Tre elenchi, un dato solo: leggere e modificare sono due stati della stessa
 * pagina, come per i profili artista.
 */
(() => {
  const root = document.querySelector('#party-workspace');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const message = document.querySelector('#party-message');

  function show(text, error = false) {
    message.textContent = text;
    message.className = error ? 'error' : 'notice';
    message.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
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

  const readPanel = root.querySelector('[data-party-read]');
  const editPanel = root.querySelector('[data-party-editor]');
  const editButton = document.querySelector('[data-party-edit]');
  function showEditor(editing) {
    if (!readPanel || !editPanel) return;
    readPanel.hidden = editing;
    editPanel.hidden = !editing;
    if (editButton) editButton.hidden = editing;
    if (editing) editPanel.querySelector('input[name="name"]')?.focus();
  }
  editButton?.addEventListener('click', () => showEditor(true));
  root.querySelector('[data-party-cancel]')?.addEventListener('click', () => {
    editPanel?.querySelector('form')?.reset();
    showEditor(false);
  });

  root.querySelectorAll('[data-party-form]').forEach(form => form.addEventListener('submit', async event => {
    event.preventDefault();
    const button = form.querySelector('button[type="submit"]');
    button.disabled = true;
    const id = form.dataset.partyId;
    const data = new FormData(form);
    try {
      await request(id ? `/api/catalog/parties/${id}` : '/api/catalog/parties', id ? 'PUT' : 'POST', {
        name: data.get('name'),
        website: data.get('website') || '',
        notes: data.get('notes') || '',
        roles: data.getAll('role'),
      });
      window.location.href = form.dataset.after || window.location.pathname;
    } catch (error) { show(error.message, true); button.disabled = false; }
  }));

  root.querySelectorAll('[data-delete-party]').forEach(button => button.addEventListener('click', async () => {
    if (!await window.sonarpushConfirm('Eliminare questo soggetto?')) return;
    button.disabled = true;
    try {
      await request(`/api/catalog/parties/${button.dataset.deleteParty}`, 'DELETE');
      window.location.href = button.dataset.after || '/';
    } catch (error) { show(error.message, true); button.disabled = false; }
  }));
})();
