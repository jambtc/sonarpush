/* Elenco brani: concludere/riaprire sono mutazioni esplicite (SIP-0023). */
(() => {
  const root = document.querySelector('#homepage, #track-dossier');
  if (!root) return;
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const message = document.querySelector('#homepage-message, #catalog-message');

  function show(text, error = false) {
    message.textContent = text;
    message.className = error ? 'error' : 'notice';
    message.scrollIntoView({ behavior: 'smooth' });
  }

  async function post(url, body) {
    const response = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    }
    return data;
  }

  async function remove(url, body) {
    const response = await fetch(url, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf },
      body: JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    return data;
  }

  async function createTrack() {
    const title = prompt('Titolo del nuovo brano:');
    if (!title || !title.trim()) return;
    try {
      const track = await post('/api/tracks', { title: title.trim() });
      // Va dritti alla scheda a tab: master, copertina e link Spotify si
      // caricano li', nell'archivio persistente, non nel vecchio percorso
      // guidato effimero.
      window.location.href = `/brani/${track.id}`;
    } catch (error) {
      show(error.message, true);
    }
  }
  document.querySelector('#new-track')?.addEventListener('click', createTrack);
  document.querySelector('#new-track-empty')?.addEventListener('click', createTrack);

  document.querySelectorAll('[data-conclude]').forEach(button => {
    button.addEventListener('click', async () => {
      // Il prompt e' anche il gate esplicito: annullare non conclude nulla.
      const reason = prompt('Motivo della conclusione (facoltativo):');
      if (reason === null) return;
      button.disabled = true;
      try {
        await post(`/api/tracks/${button.dataset.conclude}/conclude`, {
          reason,
          expected_updated_at: button.dataset.updatedAt,
        });
        window.location.reload();
      } catch (error) {
        show(error.message, true);
        button.disabled = false;
      }
    });
  });

  document.querySelectorAll('[data-reopen]').forEach(button => {
    button.addEventListener('click', async () => {
      if (!await window.sonarpushConfirm('Riaprire questo brano come lavorazione aperta?')) return;
      button.disabled = true;
      try {
        await post(`/api/tracks/${button.dataset.reopen}/reopen`, {
          expected_updated_at: button.dataset.updatedAt,
        });
        window.location.reload();
      } catch (error) {
        show(error.message, true);
        button.disabled = false;
      }
    });
  });

  document.querySelectorAll('[data-delete-track]').forEach(button => {
    button.addEventListener('click', async () => {
      const title = button.dataset.trackTitle || 'questo brano';
      if (!await window.sonarpushConfirm(`Eliminare definitivamente “${title}” e tutti i suoi file?`)) return;
      button.disabled = true;
      try {
        await remove(`/api/tracks/${button.dataset.deleteTrack}`, {
          expected_updated_at: button.dataset.updatedAt,
        });
        window.location.reload();
      } catch (error) {
        show(error.message, true);
        button.disabled = false;
      }
    });
  });
})();
