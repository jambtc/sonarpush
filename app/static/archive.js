// Pagina Archivio: distruzione di un asset del vault (SIP-0005).
//
// Stava nel JavaScript del percorso guidato, rimosso da SIP-0045. Non e' roba
// del percorso: e' l'unica azione di questa pagina, e sarebbe sparita con lui.
(() => {
  const message = document.querySelector('#message') || document.createElement('p');
  const csrf = document.querySelector('meta[name="csrf-token"]')?.content || '';

  function show(text, error = false) {
    message.textContent = text;
    message.className = error ? 'error' : 'notice';
  }

  document.querySelectorAll('[data-destroy-asset]').forEach(button => {
    button.addEventListener('click', async () => {
      const id = button.dataset.destroyAsset;
      const agreed = await window.sonarpushConfirm(
        `L'asset #${id} viene sovrascritto ed eliminato dal disco. ` +
          "L'operazione non e' reversibile e il file non e' recuperabile."
      );
      if (!agreed) return;
      button.disabled = true;
      try {
        const response = await fetch(`/api/assets/${id}`, {
          method: 'DELETE',
          headers: { 'x-csrf-token': csrf },
        });
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.');
        }
        location.reload();
      } catch (error) {
        show(error.message, true);
        button.disabled = false;
      }
    });
  });
  document.querySelectorAll('[data-job-action]').forEach(button => {
    button.addEventListener('click', async () => {
      if (button.disabled) return;
      button.disabled = true;
      try {
        const response = await fetch(`/api/generation-jobs/${button.dataset.jobId}/${button.dataset.jobAction}`, {
          method: 'POST',
          headers: { 'x-csrf-token': csrf },
        });
        if (!response.ok) {
          const data = await response.json().catch(() => ({}));
          throw new Error(typeof data.detail === 'string' ? data.detail : 'Operazione non riuscita.');
        }
        location.reload();
      } catch (error) {
        show(error.message, true);
        button.disabled = false;
      }
    });
  });
})();
