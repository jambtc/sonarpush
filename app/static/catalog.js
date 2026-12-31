/* Track dossier: explicit review before destructive or distribution actions. */
(() => {
  const root = document.querySelector('#track-dossier');
  if (!root) return;
  const track = Number(root.dataset.trackId);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const catalog = JSON.parse(document.querySelector('#catalog-data').textContent);
  const info = JSON.parse(document.querySelector('#dossier-data').textContent);
  const message = document.querySelector('#catalog-message');
  const dirtyForms = new Set();
  let submitting = false;
  root.addEventListener('input', event => {
    const form = event.target.closest('form');
    if (form && !event.target.matches('[data-youtube-seek]')) dirtyForms.add(form);
  });
  root.addEventListener('change', event => {
    const form = event.target.closest('form');
    if (form && !event.target.matches('[data-youtube-seek]')) dirtyForms.add(form);
  });
  window.addEventListener('beforeunload', event => {
    if (!submitting && dirtyForms.size) { event.preventDefault(); event.returnValue = ''; }
  });
  function show(text, error = false) { message.textContent = text; message.className = error ? 'error' : 'notice'; }

  const tabs = [...document.querySelectorAll('.dossier-tabs .tab')];
  const mobileTabs = [...document.querySelectorAll('[data-mobile-tab]')];
  const panels = [...document.querySelectorAll('.dossier-panel')];
  const tools = document.getElementById('track-actions');
  tools?.querySelector('[data-playlist-menu]')?.addEventListener('click', () => tools.hidePopover());
  document.addEventListener('keydown', event => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
      tools?.showPopover?.();
    }
  }, true);
  const picker = root.querySelector('#section-list');
  const rail = root.querySelector('.dossier-tabs');
  const allSections = root.querySelector('.desktop-sections .section-picker');
  function fitNav() {
    if (!rail?.clientWidth || !allSections) return;
    allSections.hidden = true;
    allSections.hidden = rail.scrollWidth <= rail.clientWidth + 1;
    const active = rail.querySelector('.active');
    if (active) revealTab(active);
  }
  function revealTab(tab) {
    const list = tab.closest('[role="tablist"]');
    if (!list?.clientWidth) return;
    const bounds = list.getBoundingClientRect();
    const item = tab.getBoundingClientRect();
    if (item.left < bounds.left || item.right > bounds.right) {
      list.scrollLeft += item.left - bounds.left + (item.width - bounds.width) / 2;
    }
  }
  if (rail && window.ResizeObserver) new ResizeObserver(fitNav).observe(rail.parentElement);
  document.fonts?.ready.then(fitNav);
  root.querySelectorAll('[data-open-sections]').forEach(button => {
    button.addEventListener('click', () => {
      picker.showModal();
      picker.querySelector('[aria-current="true"]')?.focus();
    });
  });
  function navigate(id) {
    if (location.hash !== '#' + id) history.pushState(null, '', '#' + id);
    activateTab(id);
  }
  function activateTab(id) {
    // Un'ancora che non e' una tab puo' essere una sezione interna a un
    // pannello (SIP-0043). In quel caso si apre il pannello che la contiene e
    // ci si porta sopra; ricadere sul primo tab significava uscire da dove si
    // stava guardando.
    if (id && !tabs.some(t => t.dataset.tab === id)) {
      const inner = document.getElementById(id);
      const owner = inner && inner.closest('.dossier-panel');
      if (owner && owner.id !== id) {
        activateTab(owner.id);
        // Una sezione interna non si raggiunge scorrendo: si apre.
        if (typeof window.sonarpushShowSection !== 'function'
            || !window.sonarpushShowSection(id)) {
          requestAnimationFrame(() => inner.scrollIntoView({ block: 'start' }));
        }
        return;
      }
      if (tabs.some(t => t.classList.contains('active'))) return;
    }
    const target = tabs.some(t => t.dataset.tab === id) ? id : tabs[0]?.dataset.tab;
    picker?.querySelectorAll('[data-goto-tab]').forEach(button => {
      button.setAttribute('aria-current', String(button.dataset.gotoTab === target));
    });
    tabs.forEach(t => {
      const active = t.dataset.tab === target;
      t.classList.toggle('active', active);
      t.setAttribute('aria-selected', String(active));
      t.tabIndex = active ? 0 : -1;
      if (active) revealTab(t);
    });
    mobileTabs.forEach(t => {
      const active = t.dataset.mobileTab === target;
      t.classList.toggle('active', active);
      t.setAttribute('aria-selected', String(active));
      t.tabIndex = active ? 0 : -1;
      if (active) revealTab(t);
    });
    panels.forEach(p => {
      p.hidden = p.id !== target;
      p.setAttribute('aria-labelledby', `tab-${p.id}`);
    });
  }
  tabs.forEach(t => t.addEventListener('click', () => {
    navigate(t.dataset.tab);
  }));
  tabs.forEach((tab, index) => tab.addEventListener('keydown', event => {
    const keys = ['ArrowDown', 'ArrowRight', 'ArrowUp', 'ArrowLeft', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    event.preventDefault();
    let next = index;
    if (['ArrowDown', 'ArrowRight'].includes(event.key)) next = (index + 1) % tabs.length;
    if (['ArrowUp', 'ArrowLeft'].includes(event.key)) next = (index - 1 + tabs.length) % tabs.length;
    if (event.key === 'Home') next = 0;
    if (event.key === 'End') next = tabs.length - 1;
    history.replaceState(null, '', `#${tabs[next].dataset.tab}`);
    activateTab(tabs[next].dataset.tab);
    tabs[next].focus();
  }));
  window.addEventListener('hashchange', () => activateTab(location.hash.slice(1)));
  mobileTabs.forEach((tab, index) => {
    tab.addEventListener('click', () => {
      navigate(tab.dataset.mobileTab);
    });
    tab.addEventListener('keydown', event => {
      const keys = ['ArrowRight', 'ArrowLeft', 'Home', 'End'];
      if (!keys.includes(event.key)) return;
      event.preventDefault();
      let next = index;
      if (event.key === 'ArrowRight') next = (index + 1) % mobileTabs.length;
      if (event.key === 'ArrowLeft') next = (index - 1 + mobileTabs.length) % mobileTabs.length;
      if (event.key === 'Home') next = 0;
      if (event.key === 'End') next = mobileTabs.length - 1;
      history.replaceState(null, '', `#${mobileTabs[next].dataset.mobileTab}`);
      activateTab(mobileTabs[next].dataset.mobileTab);
      mobileTabs[next].focus();
    });
  });
  if (tabs.length) activateTab(location.hash.slice(1));
  async function api(url, body, method = 'POST', signal) {
    const headers = { 'X-CSRF-Token': csrf };
    if (!(body instanceof FormData)) headers['Content-Type'] = 'application/json';
    const response = await fetch(url, { method, headers, signal, body: body === undefined ? undefined : body instanceof FormData ? body : JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) {
      const issue = Array.isArray(data.detail) ? data.detail[0] : null;
      const error = new Error(typeof data.detail === 'string' ? data.detail : root.dataset.validationError);
      error.field = issue?.loc?.at(-1);
      error.code = issue?.type;
      throw error;
    }
    return data;
  }
  function upload(url, form) {
    const wrap = form.querySelector('[data-upload-progress]');
    const meter = wrap?.querySelector('[role="progressbar"]');
    const bar = wrap?.querySelector('[data-upload-progress-bar]');
    const value = wrap?.querySelector('[data-upload-progress-value]');
    const status = wrap?.querySelector('[data-upload-progress-status]');
    if (wrap) wrap.hidden = false;
    const update = (percent, text) => {
      if (bar) bar.style.setProperty('--progress', `${percent}%`);
      if (value) value.textContent = `${percent}%`;
      if (meter) meter.setAttribute('aria-valuenow', String(percent));
      if (status) status.textContent = text;
    };
    update(0, 'Preparazione caricamento…');
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open('POST', url);
      request.setRequestHeader('X-CSRF-Token', csrf);
      request.responseType = 'json';
      request.upload.addEventListener('progress', event => {
        if (!event.lengthComputable) {
          if (status) status.textContent = 'Caricamento in corso…';
          return;
        }
        const percent = Math.min(100, Math.round((event.loaded / event.total) * 100));
        const loaded = (event.loaded / 1048576).toFixed(1);
        const total = (event.total / 1048576).toFixed(1);
        update(percent, `${loaded} MB di ${total} MB caricati`);
      });
      request.upload.addEventListener('load', () => {
        update(100, 'Upload completato. Verifica del file in corso…');
      });
      request.addEventListener('load', () => {
        const data = request.response || {};
        if (request.status >= 200 && request.status < 300) resolve(data);
        else reject(new Error(typeof data.detail === 'string' ? data.detail : 'Caricamento non riuscito.'));
      });
      request.addEventListener('error', () => reject(new Error('Connessione interrotta durante il caricamento.')));
      request.addEventListener('abort', () => reject(new Error('Caricamento annullato.')));
      request.send(new FormData(form));
    });
  }
  function action(el, fn) {
    el.addEventListener(el.tagName === 'FORM' ? 'submit' : 'click', async event => {
      event.preventDefault();
      const button = el.tagName === 'FORM' ? event.submitter || el.querySelector('button[type=submit]') || el.querySelector('button') : el;
      // Disabilitato dal server durante una lavorazione: non riaccenderlo.
      if (button.disabled) return;
      button.disabled = true;
      submitting = true;
      const localError = el.querySelector?.('[data-form-error]');
      if (localError) { localError.hidden = true; localError.textContent = ''; }
      try { await fn(); dirtyForms.delete(el); }
      catch (error) {
        if (!localError || !el.matches('.receipt-form')) show(error.message, true);
        if (localError) {
          localError.textContent = error.message;
          localError.hidden = false;
          localError.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        } else message.scrollIntoView({ behavior: 'smooth' });
      }
      finally { submitting = false; button.disabled = false; }
    });
  }
  function creditRow(credit = {}, index = -1) {
    const row = document.createElement('div'); row.className = 'inline credit-row';
    const name = nameChooser(credit.name || '', 'Nome credito');
    const role = document.createElement('select'); role.setAttribute('aria-label', 'Ruolo credito');
    const labels = { songwriter: 'Autore', composer: 'Compositore', lyricist: 'Paroliere', performer: 'Interprete', producer: 'Produttore', publisher: 'Editore' };
    Object.entries(labels).forEach(([value, text]) => role.add(new Option(text, value)));
    role.value = credit.role || 'songwriter';
    const share = document.createElement('input'); share.type = 'number'; share.min = '0'; share.max = '100'; share.step = '.01'; share.placeholder = 'Quota % facoltativa'; share.setAttribute('aria-label', 'Quota percentuale'); share.value = credit.share ?? '';
    const remove = document.createElement('button'); remove.type = 'button'; remove.className = 'ghost'; remove.textContent = 'Rimuovi'; remove.onclick = () => { row.remove(); creditsForm.dispatchEvent(new Event('input', { bubbles: true })); };
    row.append(name, role, share, remove);
    // L'indice lega la riga al credito salvato: le quote depositate vivono in
    // un altro tab e non devono sparire salvando i crediti.
    row.dataset.creditIndex = String(index);
    document.querySelector('#credits').append(row);
  }
  // Un nome si sceglie dall'anagrafica invece di riscriverlo (SIP-0049): lo
  // stesso autore scritto in due modi e' un'opera attribuita a due soggetti.
  // L'elenco non e' chiuso: un coautore puo' non essere in anagrafica, e
  // impedirlo farebbe perdere il credito, non guadagnare un profilo.
  const ALTRO = '\u0000altro';
  function nameChooser(value, label, fieldName, source) {
    // L'elenco dipende da cosa si sta nominando (SIP-0059): un'etichetta non
    // e' un artista, e metterla fra gli artisti sporcava quell'anagrafica.
    const names = source
      ? ((info.parties || {})[source] || [])
      : (info.artist_profiles || []).map(profile => profile.name);
    const wrap = document.createElement('span');
    wrap.className = 'name-chooser';
    const select = document.createElement('select');
    select.setAttribute('aria-label', label);
    select.add(new Option('Scegli un nome…', ''));
    names.forEach(name => select.add(new Option(name, name)));
    select.add(new Option('Altro nome…', ALTRO));
    const free = document.createElement('input');
    free.maxLength = 255;
    free.placeholder = 'Nome e cognome';
    free.setAttribute('aria-label', `${label}, nome libero`);
    if (fieldName) free.name = fieldName;

    // Un nome salvato che non e' in anagrafica si vede, non sparisce.
    const known = value && names.includes(value);
    select.value = known ? value : (value ? ALTRO : '');
    free.value = known ? '' : value;
    free.hidden = known || !value ? select.value !== ALTRO : false;

    select.addEventListener('change', () => {
      free.hidden = select.value !== ALTRO;
      if (!free.hidden) free.focus();
      wrap.dispatchEvent(new Event('input', { bubbles: true }));
    });
    // `value` dice sempre il nome scelto, da qualunque dei due campi venga.
    Object.defineProperty(wrap, 'value', {
      get: () => (select.value === ALTRO || select.value === '' ? free.value.trim() : select.value),
      set: next => { select.value = names.includes(next) ? next : ALTRO; free.value = names.includes(next) ? '' : next; free.hidden = select.value !== ALTRO; },
    });
    wrap.append(select, free);
    return wrap;
  }

  function creditOf(index) {
    const credit = catalog.credits[Number(index)];
    return credit ? { dem_share: credit.dem_share ?? null, drm_share: credit.drm_share ?? null } : {};
  }
  const creditsForm = document.querySelector('#crediti-form');
  const depositoForm = document.querySelector('#deposito-form');
  catalog.credits.forEach(creditRow);
  if (!catalog.credits.length) creditRow({ role: 'composer' });
  document.querySelector('#add-credit').onclick = () => creditRow({}, catalog.credits.length);
  const standaloneChoosers = new Map();
  document.querySelectorAll('[data-name-chooser]').forEach(host => {
    const field = host.dataset.nameChooser;
    const chooser = nameChooser(host.dataset.value || '', host.closest('label')?.textContent.trim() || field, undefined, host.dataset.source);
    // Il selettore prende il posto del segnaposto: senza questo, dopo il
    // montaggio non si distingue piu' quale campo sta nominando.
    chooser.dataset.chooser = field;
    if (host.dataset.source) chooser.dataset.source = host.dataset.source;
    host.replaceWith(chooser);
    standaloneChoosers.set(field, chooser);
  });
  document.querySelectorAll('[data-condition-control]').forEach(control => {
    const name = control.dataset.conditionControl;
    const update = () => {
      const visible = control.value === ({ cover: 'cover', language: '__other' }[name] || 'true');
      document.querySelectorAll(`[data-condition="${name}"]`).forEach(el => { el.hidden = !visible; });
    };
    control.addEventListener('change', update);
    update();
  });
  const declaration = value => value === '' ? null : value === 'true';
  action(document.querySelector('#brano-form'), async () => {
    const form = new FormData(document.querySelector('#brano-form'));
    const profile = Number(form.get('artist_profile_id')) || null;
    const branoPayload = {
      title: form.get('title'),
      featured: form.get('featured'),
      version: form.get('version'), language: form.get('language') === '__other' ? form.get('other_language') : form.get('language'),
      instrumental: declaration(form.get('instrumental')),
      has_featured: declaration(form.get('has_featured')),
      expected_revision: info.track.catalog_revision,
    };
    if (profile !== info.track.artist_profile_id) branoPayload.artist_profile_id = profile;
    await api(`/api/catalog/tracks/${track}/brano`, branoPayload, 'PUT');
    location.reload();
  });
  function creditsPayload(deposited = []) {
    const form = new FormData(creditsForm);
    const payload = { ...Object.fromEntries(form), expected_revision: info.track.catalog_revision };
    payload.composition_type = form.get('composition_type') || null;
    payload.cover_license_confirmed = form.has('cover_license_confirmed');
    payload.rights_confirmed = form.has('rights_confirmed');
    payload.credits = [...creditsForm.querySelectorAll('.credit-row')]
      .filter(row => row.children[0].value || row.children[2].value || row.dataset.creditIndex !== '-1')
      .map(row => ({
        ...creditOf(row.dataset.creditIndex),
        ...deposited[row.dataset.creditIndex],
        name: row.children[0].value, role: row.children[1].value,
        share: row.children[2].value === '' ? null : Number(row.children[2].value),
      }));
    // I selettori non sono campi di modulo: il loro valore va messo a mano.
    standaloneChoosers.forEach((chooser, field) => {
      // Solo i campi che appartengono a questo modulo: gli altri hanno il
      // loro comando di salvataggio (SIP-0058).
      if (field === 'label') payload[field] = chooser.value;
    });
    return payload;
  }
  // Il motivo per saltare il Canvas si salva dal tab Video (SIP-0051): e' un
  // campo dei crediti, ma si compila guardando i video.
  // Il ruolo e' una dichiarazione dell'autore, non una proprieta' del file:
  // cambiarla non deve costare un secondo caricamento (SIP-0056).
  document.querySelectorAll('[data-media-role]').forEach(el => action(el, async () => {
    const toCanvas = el.dataset.mediaRole === 'canvas';
    if (!toCanvas && !await window.sonarpushConfirm('Questo file smette di essere il Canvas del brano. Il tab Video tornerà da completare se era l\'unico.')) return;
    await api(`/api/catalog/media/${el.dataset.mediaId}/ruolo`, { role: el.dataset.mediaRole });
    location.reload();
  }));

  // I codici si salvano tutti insieme (SIP-0058): erano quattro decisioni per
  // scrivere un ISRC, e per rileggerli servivano due posti.
  const codiciForm = document.querySelector('#codici-form');
  function validateCodeInput(input) {
    const value = input.value.trim();
    const kind = input.dataset.code;
    const error = input.parentElement.querySelector('[data-code-error]');
    let reason = '';
    if (value && kind === 'isrc' && !/^[A-Za-z]{2}[A-Za-z0-9]{3}[0-9]{7}$/.test(value.replaceAll('-', ''))) {
      reason = 'ISRC non valido: servono 2 lettere, 3 caratteri e 7 cifre.';
    }
    if (value && kind === 'upc' && !/^[0-9]{12,13}$/.test(value)) {
      reason = 'UPC/EAN non valido: servono 12 o 13 cifre.';
    }
    if (value && (kind === 'spotify_track' || kind === 'spotify_album')) {
      const expected = kind === 'spotify_track' ? 'track' : 'album';
      const bare = /^[A-Za-z0-9]{22}$/.test(value);
      const match = value.match(/open\.spotify\.com\/(?:intl-[a-z-]+\/)?(track|album)\/([A-Za-z0-9]{22})/i);
      if (!bare && !match) reason = `Serve un link o ID Spotify di tipo ${expected}.`;
      else if (match && match[1].toLowerCase() !== expected) reason = `Questo campo richiede un link Spotify ${expected}.`;
    }
    if (value && kind === 'store_url') {
      try {
        const url = new URL(value);
        if (url.protocol !== 'https:' || url.username || url.password) throw new Error();
      } catch (_) { reason = 'Serve un URL pubblico che inizi con https://.'; }
    }
    input.toggleAttribute('aria-invalid', Boolean(reason));
    error.textContent = reason;
    error.hidden = !reason;
    return !reason;
  }
  function bindStoreLookup(form) {
    const isrc = form.querySelector('[data-code="isrc"]');
    const button = form.querySelector('[data-find-links]');
    const status = form.querySelector('[data-lookup]');
    const fields = new Map([...form.querySelectorAll('[data-code]')].map(input => [input.dataset.code, input]));
    let revision = 0;
    isrc.addEventListener('input', () => {
      revision++;
      status.hidden = true;
      status.replaceChildren();
      validateCodeInput(isrc);
    });
    button.addEventListener('click', async () => {
      if (!isrc.value.trim() || !validateCodeInput(isrc)) {
        isrc.focus();
        if (!isrc.value.trim()) {
          isrc.required = true;
          isrc.reportValidity();
          isrc.required = false;
        }
        return;
      }
      const current = revision;
      button.disabled = true;
      status.hidden = false;
      status.textContent = status.dataset.busy;
      try {
        const result = await api(`/api/catalog/tracks/${track}/store-links`, { isrc: isrc.value.trim() });
        if (current !== revision) return;
        const suggestions = Object.entries(result.links).filter(([kind]) => {
          const field = fields.get(kind);
          return field && !field.value.trim();
        });
        const text = suggestions.length ? status.dataset.found : status.dataset.empty;
        status.textContent = [result.title, text, result.partial ? status.dataset.partial : ''].filter(Boolean).join(' · ');
        for (const [kind, url] of suggestions) {
          const field = fields.get(kind);
          const row = document.createElement('div');
          const link = document.createElement('a');
          link.href = url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = field.labels[0].firstChild.textContent.trim() + ' ↗';
          if (result.apple_artist && ['apple_music', 'itunes'].includes(kind)) {
            link.textContent += ' · ⚠ ' + result.apple_artist;
          }
          const use = document.createElement('button');
          use.type = 'button';
          use.className = 'ghost';
          use.textContent = status.dataset.use;
          use.addEventListener('click', () => {
            if (current === revision && !field.value.trim()) {
              field.value = url;
              field.dispatchEvent(new Event('input', { bubbles: true }));
              validateCodeInput(field);
            }
            row.remove();
            if (!status.childElementCount) status.hidden = true;
          });
          row.append(link, use);
          status.append(row);
        }
      } catch {
        if (current === revision) status.textContent = status.dataset.error;
      } finally {
        button.disabled = false;
      }
    });
  }
  const formSpotifyWasSet = Boolean(codiciForm?.elements.spotify_url.defaultValue);
  if (codiciForm) bindStoreLookup(codiciForm);
  if (codiciForm) action(codiciForm, async () => {
    const values = new FormData(codiciForm);
    const inputs = [...codiciForm.querySelectorAll('[data-code]')];
    const invalid = inputs.filter(input => !validateCodeInput(input));
    if (invalid.length) {
      invalid[0].focus();
      throw new Error('Correggi i campi indicati prima di salvare.');
    }
    await api(`/api/catalog/tracks/${track}/codici`, {
      release_id: Number(codiciForm.dataset.releaseId) || null,
      distributor: standaloneChoosers.get('distributor')?.value ?? '',
      spotify_url: values.get('spotify_url').trim() || (formSpotifyWasSet ? '' : null),
      smartlink_url: values.get('smartlink_url').trim(),
      codes: inputs.map(input => ({
        kind: input.dataset.code, value: input.value,
      })),
    }, 'PUT');
    location.reload();
  });

  // Lo spartito si conserva e basta: non viene suonato ne' convertito
  // (SIP-0061).
  const partitura = document.querySelector('#partitura-form');
  if (partitura) action(partitura, async () => {
    await api(`/api/catalog/tracks/${track}/partitura`, new FormData(partitura));
    location.reload();
  });

  const canvasSkip = document.querySelector('#canvas-skip-form');
  if (canvasSkip) action(canvasSkip, async () => {
    // Solo il campo di questo modulo: l'endpoint aggiorna cio' che riceve, e
    // rispedirgli tutto il catalogo significa mandargli campi che non sono
    // suoi — che rifiuta, giustamente.
    await api(`/api/catalog/tracks/${track}/crediti`, {
      canvas_skip_reason: new FormData(canvasSkip).get('canvas_skip_reason'),
      expected_revision: info.track.catalog_revision,
    }, 'PUT');
    location.reload();
  });

  const sharesHost = document.querySelector('#shares');
  if (sharesHost) {
    catalog.credits.forEach((credit, index) => {
      const row = document.createElement('div');
      row.className = 'inline share-row';
      row.dataset.shareIndex = String(index);
      const who = document.createElement('span');
      who.className = 'share-name';
      who.textContent = credit.name;
      const build = (kind, value) => {
        const label = document.createElement('label');
        label.className = 'share-field';
        label.append(kind.toUpperCase() + ' %');
        const input = document.createElement('input');
        input.type = 'number'; input.min = '0'; input.max = '100'; input.step = '.1';
        input.dataset.share = kind;
        input.value = value ?? '';
        label.append(input);
        return label;
      };
      row.append(who, build('dem', credit.dem_share), build('drm', credit.drm_share));
      sharesHost.append(row);
    });
    const totals = () => {
      ['dem', 'drm'].forEach(kind => {
        const values = [...sharesHost.querySelectorAll(`[data-share="${kind}"]`)]
          .map(input => input.value).filter(value => value !== '').map(Number);
        const target = document.querySelector(`[data-${kind}-total]`);
        if (target) target.textContent = values.length ? String(Math.round(values.reduce((a, b) => a + b, 0) * 10) / 10) : '—';
      });
    };
    sharesHost.addEventListener('input', totals);
    totals();
  }
  function depositPayload() {
    const form = new FormData(depositoForm);
    const text = key => (form.get(key) || '').trim();
    const shareOf = (index, kind) => {
      const input = sharesHost?.querySelector(`[data-share-index="${index}"] [data-share="${kind}"]`);
      return input && input.value !== '' ? Number(input.value) : null;
    };
    const payload = {
      expected_revision: info.track.catalog_revision,
      deposit: {
        // L'ente viene dall'anagrafica o si scrive (SIP-0059): non e' piu'
        // uno fra quattro valori con un campo libero accanto.
        entity: (standaloneChoosers.get('entity')?.value || '') || null,
        entity_name: '',
        deposit_id: text('deposit_id'),
        mandate: text('mandate'),
        started_on: text('started_on') || null,
        state: text('state') || null,
        work_id: text('work_id'),
        work_genre: text('work_genre'),
        work_activated_on: text('work_activated_on') || null,
      },
      credits: catalog.credits.map((credit, index) => ({
        ...credit,
        dem_share: shareOf(index, 'dem'),
        drm_share: shareOf(index, 'drm'),
      })),
    };
    return payload;
  }

  // The two visible forms share one catalog revision. Save simultaneous edits
  // together, matching the deposited shares by original index, never by name.
  for (const form of [creditsForm, depositoForm]) {
    const other = form === creditsForm ? depositoForm : creditsForm;
    const submit = form.querySelector('[type=submit]');
    const label = submit.textContent;
    const updateLabel = () => {
      submit.textContent = dirtyForms.has(other) ? 'Salva crediti e pratica' : label;
    };
    root.addEventListener('input', updateLabel);
    root.addEventListener('change', updateLabel);
    action(form, async () => {
      const both = dirtyForms.has(other);
      if (both && !other.reportValidity()) throw new Error('Verifica i dati evidenziati.');
      const credits = form === creditsForm || both;
      const deposit = both || !credits ? depositPayload() : null;
      const payload = credits ? creditsPayload(deposit?.credits) : deposit;
      if (both) payload.deposit = deposit.deposit;
      const endpoint = credits ? 'crediti' : 'depositi';
      await api(`/api/catalog/tracks/${track}/${endpoint}`, payload, 'PUT');
      location.reload();
    });
  }
  const documentoForm = document.querySelector('#documento-form');
  if (documentoForm) action(documentoForm, async () => {
    await api(`/api/catalog/tracks/${track}/documenti`, new FormData(documentoForm));
    location.reload();
  });
  document.querySelectorAll('[data-delete-document]').forEach(button => action(button, async () => {
    if (!await window.sonarpushConfirm('Eliminare questo documento? Se ha un file allegato viene eliminato anche quello.')) return;
    await api(`/api/catalog/documenti/${button.dataset.deleteDocument}`, { confirm: true }, 'DELETE');
    location.reload();
  }));
  const audioUpload = document.querySelector('#media-form');
  const audioFile = audioUpload.elements.file;
  audioUpload.querySelector('[data-pick-audio]').addEventListener('click', () => audioFile.click());
  const photoUploadForm = document.querySelector('#photo-upload-form');
  const visualUpload = document.querySelector('#visual-upload');
  document.querySelectorAll('[data-add-visual]').forEach(button => {
    button.addEventListener('click', () => visualUpload.elements.file.click());
  });
  for (const form of [audioUpload, photoUploadForm, visualUpload]) {
    const input = form.elements.file;
    input.addEventListener('change', () => { if (input.files.length) form.requestSubmit(); });
    action(form, async () => {
      if (input.files.length !== 1) throw new Error('Scegli un solo file.');
      if (form === visualUpload) {
        form.hidden = false;
        form.elements.role.value = input.files[0].type.startsWith('image/') ? 'photo' : 'video';
      }
      try {
        const result = await upload(`/api/catalog/tracks/${track}/media`, form);
        if (form === photoUploadForm) {
          const url = new URL(location.href);
          url.searchParams.set('photo', result.id);
          history.replaceState(null, '', url);
        }
        location.reload();
      } catch (error) {
        input.value = '';
        form.querySelector('[data-upload-progress]')?.setAttribute('hidden', '');
        throw error;
      }
    });
  }
  photoUploadForm.querySelector('[data-add-photo]').addEventListener('click', () => photoUploadForm.elements.file.click());
  const videoUploadForm = document.querySelector('#video-upload-form');
  if (videoUploadForm) action(videoUploadForm, async () => {
    await upload(`/api/catalog/tracks/${track}/media`, videoUploadForm); location.reload();
  });
  const mp3Button = document.querySelector('[data-mp3-generate]');
  const mp3Album = document.querySelector('[data-mp3-album]');
  const mp3TrackNumber = document.querySelector('[data-mp3-track-number]');
  const mp3Year = document.querySelector('[data-mp3-year]');
  const mp3Selection = () => {
    const [kind, rawId] = (mp3Album?.value || '').split(':');
    const id = Number(rawId) || null;
    return {
      release_id: kind === 'release' ? id : null,
      collection_id: kind === 'collection' ? id : null,
    };
  };
  if (mp3Album && mp3Button) mp3Album.addEventListener('change', async () => {
    // Il cambio album ricalcola valori iniziali; numero e anno restano poi
    // modificabili per questa specifica copia MP3.
    try {
      const params = new URLSearchParams();
      const selection = mp3Selection();
      if (selection.release_id) params.set('release_id', selection.release_id);
      if (selection.collection_id) params.set('collection_id', selection.collection_id);
      const review = await api(`/api/catalog/media/${mp3Button.dataset.mp3Generate}/mp3-review?${params}`, undefined, 'GET');
      Object.entries(review.tags).forEach(([key, value]) => {
        const cell = document.querySelector(`[data-mp3-field="${key}"]`);
        if (cell) cell.innerHTML = value ? String(value).replace(/[<>&]/g, c => ({'<':'&lt;','>':'&gt;','&':'&amp;'}[c])) : '<span class="muted">non presente</span>';
      });
      if (mp3TrackNumber) mp3TrackNumber.value = String(review.tags.track || '').split('/')[0];
      if (mp3Year) mp3Year.value = review.tags.year || '';
      mp3Button.dataset.mp3HasCover = review.cover_media_id ? 'true' : 'false';
    } catch (error) { show(error.message, true); }
  });
  if (mp3Button) action(mp3Button, async () => {
    if (mp3Button.dataset.mp3HasCover !== 'true') {
      const proceed = window.sonarpushConfirm
        ? await window.sonarpushConfirm('Nessuna copertina sarà inclusa nel file MP3. Vuoi generarlo comunque?')
        : window.confirm('Nessuna copertina sarà inclusa nel file MP3. Vuoi generarlo comunque?');
      if (!proceed) return;
    }
    history.replaceState(null, '', '#audio-mp3');
    show('Preparazione della copia MP3…');
    await api(`/api/catalog/media/${mp3Button.dataset.mp3Generate}/mp3`, {
      ...mp3Selection(),
      track_number: mp3TrackNumber?.value ? Number(mp3TrackNumber.value) : null,
      year: mp3Year?.value ? Number(mp3Year.value) : null,
    });
    location.reload();
  });
  const keyboardButton = document.querySelector('[data-keyboard-generate]');
  if (keyboardButton) action(keyboardButton, async () => {
    history.replaceState(null, '', '#audio-keyboards');
    show('Preparazione WAV per tastiere…');
    await api(`/api/catalog/media/${keyboardButton.dataset.keyboardGenerate}/keyboard-wav`, {});
    location.reload();
  });
  // Il testo si scrive da dove si usa (SIP-0037): il percorso guidato, dove
  // stava prima, e' in via di rimozione.
  const midiRun = document.querySelector('[data-midi-run]');
  if (midiRun) midiRun.addEventListener('change', () => {
    const url = new URL(location.href);
    url.searchParams.set('midi_run', midiRun.value);
    url.searchParams.set('stem_run', midiRun.value);
    url.hash = 'audio-midi';
    location.assign(url);
  });
  document.querySelectorAll('[data-midi-generate]').forEach(button => action(button, async () => {
    history.replaceState(null, '', '#audio-midi');
    await api(`/api/catalog/media/${button.dataset.midiGenerate}/midi`, {});
    location.reload();
  }));
  const textButton = document.querySelector('[data-generate-text]');
  if (textButton) action(textButton, async () => {
    const brief = document.querySelector('[data-publish-brief]');
    show('Scrittura del testo in corso…');
    await api(`/api/catalog/tracks/${track}/testo`, {
      brief: brief ? brief.value.trim() || null : null,
    });
    location.reload();
  });

  // SIP-0060: un solo percorso, da estratto e immagine al minivideo.
  // SIP-0073: extract and frame an uploaded video without replacing it.
  document.querySelectorAll('[data-canvas-adapt]').forEach(form => {
    const clip = form.querySelector('[data-adapt-preview]');
    const start = form.elements.start, duration = form.elements.duration;
    let endTimer;
    const stop = () => { clip.pause(); clearTimeout(endTimer); };
    const update = event => {
      if (event?.type !== 'loadedmetadata') stop();
      start.max = String(Math.max(0, Number(form.dataset.duration) - Number(duration.value)));
      if (Number(start.value) > Number(start.max)) start.value = start.max;
      form.querySelector('[data-adapt-start]').textContent = `${Number(start.value).toFixed(1)} s`;
      const crop = form.elements.mode.value === 'crop';
      clip.style.objectFit = crop ? 'cover' : 'contain';
      form.elements.focal_x.disabled = form.elements.focal_y.disabled = !crop;
      clip.style.objectPosition = crop ? `${Number(form.elements.focal_x.value) * 100}% ${Number(form.elements.focal_y.value) * 100}%` : '50% 50%';
      clip.currentTime = Number(start.value);
    };
    form.addEventListener('input', update); form.addEventListener('change', update);
    clip.addEventListener('loadedmetadata', update);
    clip.addEventListener('timeupdate', () => { if (clip.currentTime >= Number(start.value) + Number(duration.value)) stop(); });
    form.querySelector('[data-adapt-play]').addEventListener('click', async () => {
      stop(); clip.currentTime = Number(start.value);
      try { await clip.play(); endTimer = setTimeout(stop, Number(duration.value) * 1000); }
      catch { show('Anteprima video non disponibile.', true); }
    });
    window.addEventListener('pagehide', stop);
    document.addEventListener('visibilitychange', () => { if (document.hidden) stop(); });
    document.addEventListener('click', event => { if (event.target.closest('[data-tab],[data-mobile-tab],[data-section]')) stop(); });
    form.closest('details')?.addEventListener('toggle', () => {
      if (!form.closest('details').open) stop();
      else {
        form.closest('article')?.querySelector('.clip-preview')?.pause();
        if (clip.readyState === 0) { clip.preload = 'metadata'; clip.load(); }
      }
    });
    update();
    action(form, async () => {
      stop();
      await api(`/api/catalog/media/${form.dataset.canvasAdapt}/adapt-canvas`, {
        start: Number(start.value), duration: Number(duration.value), mode: form.elements.mode.value,
        focal_x: Number(form.elements.focal_x.value), focal_y: Number(form.elements.focal_y.value),
      });
      location.hash = 'video-files'; location.reload();
    });
  });
  const youtubeForm = document.querySelector('[data-youtube-form]');
  if (youtubeForm) {
    const choices = [...youtubeForm.querySelectorAll('[data-youtube-image]')];
    const button = youtubeForm.querySelector('[data-youtube-generate]');
    const color = youtubeForm.elements.color;
    const title = youtubeForm.elements.overlay_title;
    const blur = youtubeForm.elements.background_blur;
    const blurValue = youtubeForm.querySelector('[data-youtube-blur-value]');
    const canvas = youtubeForm.querySelector('[data-youtube-preview]');
    const notice = youtubeForm.querySelector('[data-youtube-message]');
    const audio = youtubeForm.querySelector('[data-youtube-audio]');
    const play = youtubeForm.querySelector('[data-youtube-play]');
    const playStatus = youtubeForm.querySelector('[data-youtube-play-status]');
    const seek = youtubeForm.querySelector('[data-youtube-seek]');
    const mute = youtubeForm.querySelector('[data-youtube-mute]');
    const scene = youtubeForm.querySelector('[data-youtube-scene]');
    const sequence = youtubeForm.elements.sequence;
    const loopVideo = document.createElement('video');
    loopVideo.muted = true; loopVideo.loop = true; loopVideo.playsInline = true; loopVideo.preload = 'auto';
    loopVideo.style.display = 'none'; loopVideo.setAttribute('aria-hidden', 'true'); youtubeForm.append(loopVideo);
    let canvasPoster = null;
    let clipRaf, frameBox = { x: 620, y: 120, width: 680, height: 680 };
    const layout = () => sequence?.value || (chosen('canvas') ? 'image_canvas_image' : 'single');
    const previewVisible = () => !document.hidden && !youtubeForm.closest('[hidden]');
    const canvasScene = () => !!chosen('canvas') && (scene?.value === 'canvas' || layout() === 'single');
    let position = 0, playbackId = 0;
    const sceneStart = () => canvasScene() ? (['image_canvas', 'image_canvas_image'].includes(layout()) ? 15 : 0)
      : scene?.value === 'outro' && Number.isFinite(audio?.duration) ? Math.max(0, audio.duration - 10) : 0;
    const composition = document.createElement('canvas');
    composition.width = 1920; composition.height = 1080;
    let audioContext, analyser, raf;
    let ready = false, playing = false;
    const frequencies = new Uint8Array(1024), samples = new Uint8Array(2048);
    function draw(energy = 0, spectrum = false) {
      if (!ready) return;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(composition, 0, 0);
      if (canvasScene() && loopVideo.readyState >= 2 && loopVideo.videoWidth && loopVideo.videoHeight) {
        const ratio = Math.min(680 / loopVideo.videoWidth, 680 / loopVideo.videoHeight);
        const width = Math.max(2, Math.floor(loopVideo.videoWidth * ratio / 2) * 2);
        const height = Math.max(2, Math.floor(loopVideo.videoHeight * ratio / 2) * 2);
        frameBox = { x: (1920 - width) / 2, y: 120 + (680 - height) / 2, width, height };
        ctx.drawImage(loopVideo, frameBox.x, frameBox.y, width, height);
      } else if (canvasScene() && canvasPoster) {
        // The thumbnail is a temporary fallback, never baked beneath live video.
        const ratio = Math.max(frameBox.width / canvasPoster.width, frameBox.height / canvasPoster.height);
        const width = frameBox.width / ratio, height = frameBox.height / ratio;
        ctx.drawImage(canvasPoster, (canvasPoster.width - width) / 2, (canvasPoster.height - height) / 2,
          width, height, frameBox.x, frameBox.y, frameBox.width, frameBox.height);
      }
      ctx.strokeStyle = ctx.fillStyle = color.value;
      ctx.lineWidth = 4 + 14 * energy;
      ctx.strokeRect(frameBox.x - 12, frameBox.y - 12, frameBox.width + 24, frameBox.height + 24);
      if (spectrum) for (let bar = 0; bar < 72; bar++) {
        const bin = Math.min(1023, Math.floor(Math.pow(1024, bar / 72)));
        const height = 110 * Math.pow(frequencies[bin] / 255, 0.6);
        ctx.fillRect(360 + bar * 1200 / 72, 1040 - height, 1200 / 72 - 3, height);
      }
    }
    function previewLength() {
      const limit = scene?.value === 'outro' ? 10 : 15;
      if (!Number.isFinite(audio?.duration)) return limit;
      return Math.min(limit, Math.max(0, audio.duration - sceneStart()));
    }
    function displayPosition(seconds) {
      if (!seek) return;
      const length = previewLength();
      position = Math.min(length, Math.max(0, seconds));
      seek.max = length;
      seek.value = position;
      const clock = value => '0:' + String(Math.floor(value)).padStart(2, '0');
      const text = clock(position) + ' / ' + clock(length);
      if (playStatus.textContent !== text) {
        playStatus.textContent = text;
        seek.setAttribute('aria-valuetext', text);
      }
    }
    function setPlaying(active) {
      playing = active;
      play?.setAttribute('aria-pressed', String(active));
      play?.setAttribute('aria-label', active ? 'Pausa anteprima' : 'Ascolta anteprima');
    }
    function stopPreview(reset = true) {
      playbackId++;
      setPlaying(false);
      audio?.pause(); loopVideo.pause();
      if (raf) cancelAnimationFrame(raf);
      if (clipRaf) cancelAnimationFrame(clipRaf);
      raf = clipRaf = null;
      displayPosition(reset ? 0 : audio.currentTime - sceneStart());
      draw();
    }
    function syncPosition() {
      if (!playing) return;
      const elapsed = audio.currentTime - sceneStart();
      if (elapsed >= previewLength() || audio.ended) stopPreview();
      else displayPosition(elapsed);
    }
    function animate() {
      syncPosition();
      if (!playing) return;
      analyser.getByteFrequencyData(frequencies); analyser.getByteTimeDomainData(samples);
      const rms = Math.sqrt(samples.reduce((sum, value) => sum + ((value - 128) / 128) ** 2, 0) / samples.length);
      draw(Math.min(1, rms * 6), true);
      raf = requestAnimationFrame(animate);
    }
    function animateClip() {
      if (playing || !canvasScene() || loopVideo.paused || !previewVisible()) return;
      draw(); clipRaf = requestAnimationFrame(animateClip);
    }
    loopVideo.addEventListener('loadeddata', () => { if (canvasScene()) { draw(); if (!playing && !clipRaf) animateClip(); } });
    loopVideo.addEventListener('error', () => { if (canvasScene()) notice.textContent = 'Video non riproducibile. Prova Ascolta anteprima o verifica il formato del file.'; });
    function syncClip() {
      if (canvasScene() && Number.isFinite(loopVideo.duration) && loopVideo.duration > 0) {
        loopVideo.currentTime = position % loopVideo.duration;
      }
    }
    mute?.addEventListener('click', () => {
      audio.muted = !audio.muted;
      mute.setAttribute('aria-pressed', String(audio.muted));
      mute.setAttribute('aria-label', audio.muted ? 'Attiva audio' : 'Disattiva audio');
    });
    seek?.addEventListener('input', () => {
      displayPosition(seek.valueAsNumber);
      if (playing && position >= previewLength()) { stopPreview(); return; }
      if (playing) audio.currentTime = sceneStart() + position;
      syncClip();
    });
    play?.addEventListener('click', async () => {
      if (play.disabled) return;
      if (playing) { stopPreview(false); return; }
      const id = ++playbackId;
      play.disabled = true;
      try {
        if (!audio) return;
        if (!audioContext) {
          const Context = window.AudioContext || window.webkitAudioContext;
          if (!Context) throw new Error('Anteprima audio animata non supportata da questo browser.');
          audioContext = new Context(); analyser = audioContext.createAnalyser(); analyser.fftSize = 2048;
          audioContext.createMediaElementSource(audio).connect(analyser); analyser.connect(audioContext.destination);
        }
        document.querySelectorAll('audio,video').forEach(other => { if (other !== audio) other.pause(); });
        await audioContext.resume();
        if (id !== playbackId) return;
        if (scene && scene.value !== 'intro' && !Number.isFinite(audio.duration)) {
          await new Promise((resolve, reject) => {
            const cleanup = () => { audio.removeEventListener('loadedmetadata', loaded); audio.removeEventListener('error', failed); };
            const loaded = () => { cleanup(); resolve(); };
            const failed = () => { cleanup(); reject(new Error('Durata audio non disponibile.')); };
            audio.addEventListener('loadedmetadata', loaded, { once: true });
            audio.addEventListener('error', failed, { once: true });
            audio.load();
          });
        }
        if (id !== playbackId) return;
        if (position >= previewLength()) displayPosition(0);
        audio.currentTime = sceneStart() + position;
        if (canvasScene()) {
          if (clipRaf) cancelAnimationFrame(clipRaf);
          clipRaf = null;
          syncClip();
          await loopVideo.play();
        }
        if (id !== playbackId) return;
        await audio.play();
        if (id !== playbackId) { audio.pause(); return; }
        setPlaying(true);
        animate();
      } catch (error) {
        if (id === playbackId) { stopPreview(); notice.textContent = error.message; }
      } finally { play.disabled = false; }
    });
    audio?.addEventListener('loadedmetadata', () => displayPosition(position));
    audio?.addEventListener('timeupdate', syncPosition);
    audio?.addEventListener('pause', () => { if (playing && audio.paused) stopPreview(audio.ended); });
    audio?.addEventListener('ended', () => stopPreview());
    audio?.addEventListener('error', () => { stopPreview(); notice.textContent = 'Audio anteprima non disponibile.'; });
    document.addEventListener('click', event => {
      const navigation = event.target.closest('[data-tab],[data-mobile-tab],[data-section]');
      if (navigation) {
        stopPreview();
        if (navigation.dataset.section === 'video-youtube' || navigation.dataset.tab === 'video' || navigation.dataset.mobileTab === 'video') requestAnimationFrame(() => { if (previewVisible()) preview(); });
      }
    });
    window.addEventListener('hashchange', () => { stopPreview(); if (location.hash === '#video-youtube') requestAnimationFrame(() => { if (previewVisible()) preview(); }); });
    document.addEventListener('visibilitychange', () => { if (document.hidden) stopPreview(); else if (previewVisible()) preview(); });
    window.addEventListener('pagehide', () => { stopPreview(); audioContext?.close(); });
    let revision = 0;
    const chosen = role => choices.find(select => select.value === role);
    const load = url => new Promise((resolve, reject) => {
      const image = new Image();
      image.onload = () => resolve(image);
      image.onerror = () => reject(new Error('Anteprima immagine non disponibile.'));
      image.src = url;
    });
    async function preview() {
      const version = ++revision;
      const central = scene?.value === 'outro' ? chosen('final') || chosen('central') : chosen('central');
      const background = chosen('background'), clip = chosen('canvas');
      if (scene) scene.querySelector('option[value="canvas"]').disabled = !clip;
      blur.disabled = !background || youtubeForm.dataset.busy === 'true';
      blurValue.textContent = blur.value;
      try {
        if (canvasScene() && clip && previewVisible()) {
          if (loopVideo.getAttribute('src') !== clip.dataset.videoUrl) loopVideo.src = clip.dataset.videoUrl;
          if (loopVideo.paused) {
            loopVideo.play().then(() => { if (version === revision && canvasScene() && !playing) { if (clipRaf) cancelAnimationFrame(clipRaf); clipRaf = null; animateClip(); } }).catch(() => {
              if (version === revision) notice.textContent = 'Tocca Ascolta anteprima per avviare il video.';
            });
          }
        }
        const [photo, backdrop] = await Promise.all([
          canvasScene() ? (clip?.dataset.posterUrl ? load(clip.dataset.posterUrl) : null) : central ? load(central.dataset.imageUrl) : null,
          background ? load(background.dataset.imageUrl) : null,
        ]);
        if (version !== revision) return;
        const ctx = composition.getContext('2d');
        ctx.fillStyle = '#000000'; ctx.fillRect(0, 0, 1920, 1080);
        if (backdrop) {
          ctx.save(); ctx.filter = `blur(${Number(blur.value)}px) brightness(30%)`;
          const ratio = Math.max(1920 / backdrop.width, 1080 / backdrop.height);
          ctx.drawImage(backdrop, (1920 - backdrop.width * ratio) / 2, (1080 - backdrop.height * ratio) / 2, backdrop.width * ratio, backdrop.height * ratio);
          ctx.restore();
        }
        frameBox = { x: 620, y: 120, width: 680, height: 680 };
        if (canvasScene()) {
          const width = Number(clip?.dataset.videoWidth) || loopVideo.videoWidth || 680;
          const height = Number(clip?.dataset.videoHeight) || loopVideo.videoHeight || 680;
          const ratio = 680 / Math.max(width, height);
          const w = Math.max(2, Math.floor(width * ratio / 2) * 2), h = Math.max(2, Math.floor(height * ratio / 2) * 2);
          frameBox = { x: (1920 - w) / 2, y: 120 + (680 - h) / 2, width: w, height: h };
        }
        canvasPoster = canvasScene() ? photo : null;
        if (photo && !canvasScene()) {
          const ratio = Math.min(680 / photo.width, 680 / photo.height);
          ctx.drawImage(photo, (1920 - photo.width * ratio) / 2, 120 + (680 - photo.height * ratio) / 2, photo.width * ratio, photo.height * ratio);
        }
        ctx.strokeStyle = ctx.fillStyle = color.value; ctx.lineWidth = 4;
        ctx.textAlign = 'center'; ctx.textBaseline = 'top';
        const text = (value, y, size) => {
          value = value.replace(/\s+/g, ' ').trim();
          do { ctx.font = `bold ${size}px sans-serif`; size--; } while (ctx.measureText(value).width > 1760 && size >= 10);
          ctx.fillText(value, 960, y);
        };
        text(youtubeForm.dataset.artist, 40, 48);
        if (title.value.trim()) text(title.value, 840, 52);
        ready = true; draw();
        notice.textContent = '';
      } catch (error) { if (version === revision) notice.textContent = error.message; }
    }
    function updateChoices(changed = null) {
      stopPreview();
      const mode = layout();
      if (mode === 'single') {
        if (chosen('final')) { const last = chosen('final'); last.value = chosen('central') ? '' : 'central'; }
        if (chosen('canvas') && chosen('central')) {
          if (changed?.value === 'central') chosen('canvas').value = '';
          else chosen('central').value = '';
        }
      } else if (mode === 'canvas_image') {
        if (chosen('central')) { const first = chosen('central'); first.value = chosen('final') ? '' : 'final'; }
      } else if (mode === 'image_canvas' && chosen('final')) {
        const last = chosen('final'); last.value = chosen('central') ? '' : 'central';
      }
      if (sequence) choices.forEach(select => {
        const first = select.querySelector('option[value="central"]');
        const last = select.querySelector('option[value="final"]');
        if (first) { first.disabled = mode === 'canvas_image'; first.textContent = mode === 'single' ? 'Immagine' : 'Immagine iniziale'; }
        if (last) last.disabled = !['canvas_image', 'image_canvas_image'].includes(mode);
      });
      const valid = mode === 'single' ? !!(chosen('canvas') || chosen('central'))
        : !!chosen('canvas') && (mode === 'canvas_image' ? !!chosen('final') : !!chosen('central'));
      button.disabled = button.dataset.ready !== 'true' || youtubeForm.dataset.busy === 'true' || !valid;
      button.classList.toggle('disabled', button.disabled);
      if (scene) {
        scene.querySelector('option[value="intro"]').textContent = mode === 'single' ? 'Immagine · tutto il brano' : 'Inizio · primi 15 secondi';
        scene.querySelector('option[value="canvas"]').textContent = mode === 'single' ? 'Video / Canvas · tutto il brano' : mode === 'canvas_image' ? 'Video / Canvas · dall’inizio' : 'Video / Canvas · dal secondo 15';
        scene.querySelector('option[value="intro"]').disabled = mode === 'canvas_image' || (mode === 'single' && !!chosen('canvas'));
        scene.querySelector('option[value="outro"]').disabled = !['canvas_image', 'image_canvas_image'].includes(mode);
        if (mode === 'single') scene.value = chosen('canvas') ? 'canvas' : 'intro';
        else if (changed?.value === 'canvas' || (mode === 'canvas_image' && scene.value === 'intro')) scene.value = 'canvas';
        else if (scene.selectedOptions[0]?.disabled) scene.value = 'intro';
      }
      displayPosition(0);
      preview();
    }
    choices.forEach(select => select.addEventListener('change', () => {
      if (select.value) choices.forEach(other => { if (other !== select && other.value === select.value) other.value = ''; });
      updateChoices(select);
    }));
    sequence?.addEventListener('change', () => updateChoices());
    scene?.addEventListener('change', () => { stopPreview(); preview(); });
    color.addEventListener('input', preview); title.addEventListener('input', preview);
    blur.addEventListener('input', preview);
    if (sequence) updateChoices(); else { displayPosition(0); preview(); }
    youtubeForm.addEventListener('submit', async event => {
      event.preventDefault();
      const central = chosen('central'), background = chosen('background');
      if (button.disabled || (!central && !chosen('canvas'))) return;
      stopPreview();
      const pending = youtubeForm.querySelector('[data-youtube-pending]');
      revision++;
      pending.hidden = false; notice.textContent = ''; button.disabled = true;
      const fields = [...youtubeForm.querySelectorAll('input,select,fieldset')];
      fields.forEach(field => { field.disabled = true; });
      const started = Date.now();
      const ticker = setInterval(() => {
        const seconds = Math.floor((Date.now() - started) / 1000);
        youtubeForm.querySelector('[data-youtube-start-timer]').textContent = `${String(Math.floor(seconds / 60)).padStart(2,'0')}:${String(seconds % 60).padStart(2,'0')}`;
      }, 1000);
      try {
        await api(`/api/catalog/tracks/${track}/youtube-video`, {
          image_id: central ? Number(central.dataset.youtubeImage) : null,
          sequence: layout(),
          background_image_id: background ? Number(background.dataset.youtubeImage) : null,
          canvas_id: chosen('canvas') ? Number(chosen('canvas').dataset.youtubeImage) : null,
          final_image_id: chosen('final') ? Number(chosen('final').dataset.youtubeImage) : null,
          color: color.value, title: title.value, background_blur: Number(blur.value),
        });
        dirtyForms.delete(youtubeForm);
        const url = new URL(location.href); url.hash = 'video-youtube';
        history.replaceState(null, '', url); location.reload();
      } catch (error) {
        notice.textContent = error.message; notice.className = 'error';
        pending.hidden = true; button.disabled = false;
        fields.forEach(field => { field.disabled = false; });
      } finally { clearInterval(ticker); }
    });
  }
  const promoForm = document.querySelector('[data-promo-video-form]');
  if (promoForm) {
    const start = promoForm.querySelector('[data-promo-start]');
    const audio = promoForm.querySelector('[data-promo-audio]');
    const canvas = promoForm.querySelector('[data-promo-waveform]');
    const startLabel = promoForm.querySelector('[data-promo-start-label]');
    const rangeLabel = promoForm.querySelector('[data-promo-range-label]');
    const preview = promoForm.querySelector('[data-promo-layout-preview]');
    const previewImage = promoForm.querySelector('[data-promo-preview-image]');
    const previewBackdrop = promoForm.querySelector('[data-promo-preview-backdrop]');
    const ctaText = promoForm.querySelector('[name="promo_cta_text"]');
    const promoBlur = promoForm.querySelector('[name="promo_background_blur"]');
    const promoBlurValue = promoForm.querySelector('[data-promo-blur-value]');
    const imageRoles = [...promoForm.querySelectorAll('[data-promo-image-role]')];
    let peaks = null;
    let duration = Number(start?.max || 0) + 6;
    let promoRestartTimer = null;
    const selectedDuration = () => Number(promoForm.elements.promo_duration?.value || 15);
    const title = promoForm.elements.promo_title;
    title.addEventListener('input', () => {
      promoForm.querySelector('.promo-preview-title').textContent = title.value.trim();
    });
    const clock = value => {
      const minutes = Math.floor(value / 60);
      const seconds = (value % 60).toFixed(1).padStart(4, '0');
      return `${String(minutes).padStart(2, '0')}:${seconds}`;
    };
    const drawPromoWaveform = () => {
      if (!canvas || !peaks) return;
      const context = canvas.getContext('2d');
      const ratio = window.devicePixelRatio || 1;
      const width = canvas.clientWidth || 900;
      const height = canvas.clientHeight || 150;
      if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio);
      if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, width, height);
      context.fillStyle = '#111521'; context.fillRect(0, 0, width, height);
      const from = Number(start?.value || 0);
      const to = Math.min(duration, from + selectedDuration());
      context.fillStyle = 'rgba(99,102,241,.24)';
      context.fillRect(from / duration * width, 0, (to - from) / duration * width, height);
      const columns = Math.floor(peaks.length / 2);
      const middle = height / 2;
      context.strokeStyle = '#7c83ff'; context.lineWidth = Math.max(1, width / columns * .55);
      context.beginPath();
      for (let index = 0; index < columns; index += 1) {
        const x = index / Math.max(1, columns - 1) * width;
        context.moveTo(x, middle + peaks[index * 2] * middle * .9);
        context.lineTo(x, middle + peaks[index * 2 + 1] * middle * .9);
      }
      context.stroke();
    };
    const updatePromoRange = () => {
      if (!start) return;
      const clipDuration = selectedDuration();
      promoForm.querySelector('[data-promo-seconds]').textContent = clipDuration + ' s';
      start.max = String(Math.max(0, duration - clipDuration));
      if (Number(start.value) > Number(start.max)) start.value = start.max;
      const from = Number(start.value);
      const to = Math.min(duration, from + clipDuration);
      if (startLabel) startLabel.textContent = clock(from);
      if (rangeLabel) rangeLabel.textContent = `${clock(from)}–${clock(to)}`;
      drawPromoWaveform();
    };
    const restartPromoAudio = (delay = 0) => {
      if (!audio || !start) return;
      window.clearTimeout(promoRestartTimer);
      audio.pause();
      const from = Number(start.value);
      const restart = () => {
        audio.currentTime = from;
        const playing = audio.play();
        if (playing) playing.catch(() => {});
      };
      if (audio.readyState >= 1) {
        audio.currentTime = from;
        promoRestartTimer = window.setTimeout(restart, delay);
      } else {
        audio.addEventListener('loadedmetadata', restart, { once: true });
      }
    };
    if (audio) {
      audio.addEventListener('loadedmetadata', () => {
        duration = audio.duration;
        updatePromoRange();
      });
      audio.addEventListener('timeupdate', () => {
        if (!start) return;
        const from = Number(start.value);
        const to = Math.min(duration, from + selectedDuration());
        if (audio.currentTime >= to) {
          audio.pause();
          audio.currentTime = from;
        }
      });
      audio.addEventListener('play', () => {
        if (!start) return;
        const from = Number(start.value);
        const to = Math.min(duration, from + selectedDuration());
        if (audio.currentTime < from || audio.currentTime >= to) audio.currentTime = from;
      });
    }
    if (start) {
      start.addEventListener('input', () => {
        updatePromoRange();
        restartPromoAudio(100);
      });
      start.addEventListener('change', () => restartPromoAudio());
    }
    canvas?.closest('details')?.addEventListener('toggle', drawPromoWaveform);
    if (canvas) fetch(canvas.dataset.promoWaveform)
      .then(response => response.ok ? response.json() : Promise.reject(new Error('Forma d’onda non disponibile.')))
      .then(data => { peaks = data.data[0]; duration = data.duration; drawPromoWaveform(); })
      .catch(error => show(error.message, true));
    const refreshPromoPreview = () => {
      const image = imageRoles.find(input => input.value === 'central');
      const background = imageRoles.find(input => input.value === 'background');
      const gradient = promoForm.querySelector('[name="promo_gradient"]:checked');
      const clip = promoForm.querySelector('[data-promo-preview-video]');
      const cover = promoForm.querySelector('.promo-preview-cover');
      const videoURL = image?.dataset.promoVideoUrl;
      if (previewImage) {
        previewImage.style.display = image && !videoURL ? 'block' : 'none';
        if (image && !videoURL) { previewImage.src = image.dataset.promoPreviewUrl; previewImage.alt = image.dataset.previewAlt || ''; }
      }
      if (clip) {
        clip.pause(); clip.style.display = videoURL ? 'block' : 'none';
        if (videoURL) {
          if (clip.getAttribute('src') !== videoURL) clip.src = videoURL;
          if (!promoForm.closest('[hidden]')) clip.play().catch(() => {});
        }
      }
      if (cover) {
        const w = (clip?.readyState >= 1 && clip.videoWidth) || Number(image?.dataset.width) || 1;
        const h = (clip?.readyState >= 1 && clip.videoHeight) || Number(image?.dataset.height) || 1;
        cover.style.width = `${100 * (videoURL ? Math.min(1, w / h) : 1)}%`;
        cover.style.aspectRatio = videoURL ? `${w} / ${h}` : '1';
      }
      const generate = promoForm.querySelector('button[type="submit"]');
      if (generate) generate.disabled = promoForm.dataset.busy === 'true' || !image || !promoForm.querySelector('[data-promo-audio]');
      if (previewBackdrop) {
        previewBackdrop.style.backgroundImage = background?.dataset.promoPreviewUrl
          ? `url("${background.dataset.promoPreviewUrl}")`
          : 'none';
        previewBackdrop.classList.toggle('has-image', Boolean(background?.dataset.promoPreviewUrl));
        const width = preview?.getBoundingClientRect().width || 320;
        previewBackdrop.style.filter = `blur(${Number(promoBlur.value) * width / 1080}px) brightness(.42) saturate(.75)`;
        promoBlur.disabled = !background || promoForm.dataset.busy === 'true';
        promoBlurValue.textContent = promoBlur.value;
      }
      if (preview && gradient) {
        preview.style.setProperty('--promo-gradient-start', gradient.dataset.gradientStart);
        preview.style.setProperty('--promo-gradient-end', gradient.dataset.gradientEnd);
      }
      const previewCta = promoForm.querySelector('.promo-preview-cta');
      if (previewCta && ctaText) previewCta.textContent = ctaText.value.trim() || 'LISTEN TO SPOTIFY';
    };
    promoForm.querySelectorAll('[name="promo_gradient"]').forEach(input => {
      input.addEventListener('change', refreshPromoPreview);
    });
    imageRoles.forEach(input => input.addEventListener('change', () => {
      if (input.value !== 'none') {
        imageRoles.forEach(other => {
          if (other !== input && other.value === input.value) other.value = 'none';
        });
      }
      imageRoles.forEach(role => {
        role.closest('.promo-thumb')?.classList.toggle('is-central', role.value === 'central');
        role.closest('.promo-thumb')?.classList.toggle('is-background', role.value === 'background');
      });
      refreshPromoPreview();
    }));
    promoForm.querySelectorAll('[name="promo_duration"]').forEach(input => {
      input.addEventListener('input', () => {
        updatePromoRange();
        restartPromoAudio(120);
      });
    });
    if (ctaText) ctaText.addEventListener('input', refreshPromoPreview);
    promoBlur?.addEventListener('input', refreshPromoPreview);
    updatePromoRange();
    refreshPromoPreview();
    const previewClip = promoForm.querySelector('[data-promo-preview-video]');
    previewClip?.addEventListener('loadedmetadata', () => {
      const cover = promoForm.querySelector('.promo-preview-cover');
      if (cover && previewClip.videoWidth && previewClip.videoHeight) {
        cover.style.width = `${100 * Math.min(1, previewClip.videoWidth / previewClip.videoHeight)}%`;
        cover.style.aspectRatio = `${previewClip.videoWidth} / ${previewClip.videoHeight}`;
      }
    });
    audio?.addEventListener('play', () => { if (previewClip?.getAttribute('src') && previewClip.style.display !== 'none') { previewClip.currentTime = 0; previewClip.play().catch(() => {}); } });
    window.addEventListener('pagehide', () => previewClip?.pause());
    document.addEventListener('visibilitychange', () => { if (document.hidden) previewClip?.pause(); });
    document.addEventListener('click', event => {
      const navigation = event.target.closest('[data-tab],[data-mobile-tab],[data-section]');
      if (navigation) { previewClip?.pause(); if (navigation.dataset.section === 'video-promotion' || navigation.dataset.tab === 'video') requestAnimationFrame(refreshPromoPreview); }
    });
    action(promoForm, async () => {
      const image = imageRoles.find(input => input.value === 'central');
      const background = imageRoles.find(input => input.value === 'background');
      const gradient = promoForm.querySelector('[name="promo_gradient"]:checked');
      if (!image || !start) throw new Error('Scegli un’immagine o video e un estratto audio.');
      const progressWrap = document.querySelector('[data-promo-progress-wrap]');
      const progressBar = document.querySelector('[data-promo-progress-bar]');
      const progressValue = document.querySelector('[data-promo-progress]');
      const progressPhase = document.querySelector('[data-promo-phase]');
      if (progressWrap) progressWrap.hidden = false;
      if (progressBar) progressBar.style.setProperty('--progress', '0%');
      if (progressValue) progressValue.textContent = '0%';
      if (progressPhase) progressPhase.textContent = 'Avvio generazione…';
      try {
        await api(`/api/catalog/tracks/${track}/promo-video`, {
          image_id: Number(image.dataset.mediaId),
          background_image_id: background ? Number(background.dataset.mediaId) : null,
          start: Number(start.value),
          duration: selectedDuration(),
          overlay_title: title.value.trim(),
          gradient: gradient?.value || 'spotify',
          cta_text: ctaText?.value.trim() || 'LISTEN TO SPOTIFY',
          background_blur: Number(promoBlur.value),
        });
      } catch (error) {
        if (progressWrap) progressWrap.hidden = true;
        throw error;
      }
      // Ricaricare davvero: la pagina e' gia' su questo brano, quindi
      // cambiare la sola ancora non la rilegge, la lavorazione appena
      // accodata resta fuori dall'elenco che la pagina ha in mano e
      // l'avanzamento non parte finche' non si ricarica a mano.
      window.location.hash = 'video-promotion';
      window.location.reload();
    });
  }
  const generatedPlayers = document.querySelectorAll('.video-result video');
  generatedPlayers.forEach(player => player.addEventListener('play', () => {
    generatedPlayers.forEach(other => { if (other !== player) other.pause(); });
  }));

  // ── Sezioni interne a un pannello (SIP-0043, generalizzate da SIP-0046) ──
  // Una sezione alla volta: scorrendo si vedeva tutto insieme, e le parti
  // tornavano a essere una colonna sola. L'indice sceglie, e le altre sezioni
  // non sono in pagina. Un meccanismo solo per tutti i pannelli che le usano:
  // due copie uguali diventano due comportamenti diversi al primo ritocco.
  const sectionGroups = new Map();
  document.querySelectorAll('[data-section-index]').forEach(index => {
    const group = index.dataset.sectionIndex;
    const buttons = [...index.querySelectorAll('[data-section]')];
    const panels = [...document.querySelectorAll(`[data-section-of="${group}"]`)];
    if (!buttons.length || !panels.length) return;

    function show(id) {
      const target = buttons.some(b => b.dataset.section === id)
        ? id
        : buttons[0].dataset.section;
      buttons.forEach(button => {
        const active = button.dataset.section === target;
        button.classList.toggle('current', active);
        button.setAttribute('aria-selected', String(active));
        button.tabIndex = active ? 0 : -1;
      });
      panels.forEach(panel => { panel.hidden = panel.id !== target; });
    }

    buttons.forEach((button, position) => {
      button.addEventListener('click', () => {
        history.replaceState(null, '', `#${button.dataset.section}`);
        show(button.dataset.section);
      });
      button.addEventListener('keydown', event => {
        const keys = ['ArrowRight', 'ArrowLeft', 'Home', 'End'];
        if (!keys.includes(event.key)) return;
        event.preventDefault();
        let next = position;
        if (event.key === 'ArrowRight') next = (position + 1) % buttons.length;
        if (event.key === 'ArrowLeft') next = (position - 1 + buttons.length) % buttons.length;
        if (event.key === 'Home') next = 0;
        if (event.key === 'End') next = buttons.length - 1;
        show(buttons[next].dataset.section);
        buttons[next].focus();
      });
    });
    sectionGroups.set(group, { show, ids: buttons.map(b => b.dataset.section) });
    // L'ancora viene letta prima che questa funzione esista, quindi il link
    // diretto a una sezione va onorato qui invece di ripartire dalla prima.
    show(location.hash.slice(1));
  });
  // Usata da activateTab per aprire il pannello sulla sezione richiesta.
  window.sonarpushShowSection = id => {
    for (const group of sectionGroups.values()) {
      if (group.ids.includes(id)) { group.show(id); return true; }
    }
    return false;
  };

  document.querySelectorAll('.studio-technical').forEach(card => {
    const versions = card.querySelectorAll('[data-technical-version]');
    card.querySelectorAll('input[name="technical-version"]').forEach(radio => {
      radio.addEventListener('change', () => {
        versions.forEach(panel => { panel.hidden = panel.dataset.technicalVersion !== radio.value; });
      });
    });
  });

  // Spiegazione a parole (SIP-0104 fase 8): chiesta dall'autore, scritta
  // dall'IA dalle misure gia' calcolate. Il server scarta i valori inventati.
  document.querySelectorAll('[data-explain]').forEach(block => {
    const run = block.querySelector('[data-explain-run]');
    const text = block.querySelector('[data-explain-text]');
    const note = block.querySelector('[data-explain-note]');
    const context = block.querySelector('[data-explain-context]');
    const error = block.querySelector('[data-explain-error]');
    run.addEventListener('click', async () => {
      const label = run.textContent;
      run.disabled = true;
      run.textContent = run.dataset.labelBusy;
      error.hidden = true;
      try {
        // The comparison of two versions brings its own address and pair.
        const url = block.dataset.explainUrl || `/api/catalog/media/${block.dataset.explain}/explanation`;
        const data = await api(url, JSON.parse(block.dataset.explainBody || '{}'));
        text.textContent = data.text;
        text.hidden = false;
        note.hidden = false;
        if (context) {
          context.textContent = data.context_label || '';
          context.hidden = !data.context_label;
        }
      } catch (failure) {
        error.textContent = failure.message;
        error.hidden = false;
      } finally {
        run.disabled = false;
        run.textContent = label;
      }
    });
  });

  // Confronto tra versioni (SIP-0104 fase 6): scegliere una versione ricarica
  // la pagina sulla coppia nuova; non e' una modifica da salvare.
  document.querySelectorAll('[data-compare-form]').forEach(form => {
    form.addEventListener('change', () => {
      dirtyForms.delete(form);
      submitting = true;
      form.submit();
    });
  });

  // Ascolto A/B a volume compensato: la versione piu' forte si abbassa fino al
  // loudness dell'altra. Il passaggio fra A e B tiene il punto di ascolto.
  document.querySelectorAll('[data-ab]').forEach(box => {
    const players = {
      a: box.querySelector('[data-ab-track="a"]'),
      b: box.querySelector('[data-ab-track="b"]'),
    };
    const gains = { a: Number(box.dataset.gainA) || 0, b: Number(box.dataset.gainB) || 0 };
    const play = box.querySelector('[data-ab-play]');
    const seek = box.querySelector('[data-ab-seek]');
    const time = box.querySelector('[data-ab-time]');
    const picks = box.querySelectorAll('[data-ab-pick]');
    const clock = seconds => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;
    let current = 'a';
    let context = null;
    // Il guadagno passa da Web Audio: su iPhone il volume dell'elemento audio
    // non si puo' cambiare. Senza Web Audio si ripiega sul volume.
    const route = () => {
      if (context) return;
      const Context = window.AudioContext || window.webkitAudioContext;
      if (!Context) {
        Object.entries(players).forEach(([side, audio]) => { audio.volume = Math.min(1, 10 ** (gains[side] / 20)); });
        context = {};
        return;
      }
      context = new Context();
      Object.entries(players).forEach(([side, audio]) => {
        const gain = context.createGain();
        gain.gain.value = 10 ** (gains[side] / 20);
        context.createMediaElementSource(audio).connect(gain).connect(context.destination);
      });
    };
    const showPlaying = playing => {
      play.setAttribute('aria-label', playing ? play.dataset.labelPause : play.dataset.labelPlay);
      play.querySelector('use').setAttribute('href', `/static/icons.svg#${playing ? 'pause' : 'play'}`);
    };
    play.addEventListener('click', async () => {
      route();
      if (context.state === 'suspended') await context.resume();
      const audio = players[current];
      if (audio.paused) await audio.play(); else audio.pause();
    });
    picks.forEach(button => button.addEventListener('click', async () => {
      const next = button.dataset.abPick;
      if (next === current) return;
      const from = players[current];
      const to = players[next];
      const playing = !from.paused;
      from.pause();
      to.currentTime = from.currentTime;
      current = next;
      picks.forEach(item => item.setAttribute('aria-pressed', String(item === button)));
      if (playing) await to.play();
    }));
    Object.entries(players).forEach(([side, audio]) => {
      audio.addEventListener('loadedmetadata', () => {
        seek.max = String(Math.max(Number(seek.max), audio.duration || 0));
      });
      audio.addEventListener('timeupdate', () => {
        if (side !== current) return;
        seek.value = String(audio.currentTime);
        time.value = clock(audio.currentTime);
      });
      audio.addEventListener('play', () => { if (side === current) showPlaying(true); });
      audio.addEventListener('pause', () => { if (side === current) showPlaying(false); });
    });
    seek.addEventListener('input', () => {
      Object.values(players).forEach(audio => { audio.currentTime = Number(seek.value); });
      time.value = clock(Number(seek.value));
    });
  });

  // Kit di pubblicazione manuale (SIP-0037): la copia avviene solo su gesto
  // esplicito, con l'API standard del browser.
  document.querySelectorAll('[data-publish-block]').forEach(block => {
    const button = block.querySelector('[data-publish-copy]');
    const save = block.querySelector('[data-publish-save]');
    const text = block.querySelector('[data-publish-text]');
    const brief = block.querySelector('[data-publish-brief]');
    const feedback = block.querySelector('[data-publish-feedback]');
    if (save) action(save, async () => {
      await api(`/api/catalog/tracks/${track}/promotion-copy`, {
        text: text?.value.trim() || null,
        brief: brief ? brief.value : null,
      }, 'PUT');
      if (feedback) feedback.textContent = 'Salvato';
      location.reload();
    });
    if (!button || !text) return;
    button.addEventListener('click', async () => {
      const value = text.value;
      try {
        if (navigator.clipboard && window.isSecureContext) {
          await navigator.clipboard.writeText(value);
        } else {
          // Senza appunti disponibili si seleziona il testo: l'autore copia
          // con la sua scorciatoia invece di restare senza via d'uscita.
          text.focus();
          text.select();
          throw new Error('selezionato');
        }
        feedback.textContent = 'Copiato';
      } catch (_) {
        feedback.textContent = 'Testo selezionato: copialo con la tastiera';
      }
      setTimeout(() => { feedback.textContent = ''; }, 4000);
    });
  });
  document.querySelectorAll('[data-goto-tab]').forEach(button => {
    button.addEventListener('click', () => {
      if (picker?.open) picker.close();
      const id = button.dataset.gotoTab;
      const tab = tabs.find(item => item.dataset.tab === id);
      if (!tab && id !== 'copertina') return navigate(id);
      // Dispatch the same event as a direct selection so video previews stop.
      if (tab) tab.click(); else navigate(id);
      const panel = document.getElementById(id);
      panel.tabIndex = -1;
      panel.focus({ preventScroll: true });
      panel.scrollIntoView({ block: 'start' });
    });
  });

  const bench = document.querySelector('[data-stem-bench]');
  if (bench && bench.querySelector('[data-stem-row]')) {
    const rows = [...bench.querySelectorAll('[data-stem-row]')];
    const playBtn = bench.querySelector('[data-stem-play]');
    const playIcon = bench.querySelector('[data-stem-icon="play"]');
    const pauseIcon = bench.querySelector('[data-stem-icon="pause"]');
    const seek = bench.querySelector('[data-stem-seek]');
    const masterVolume = bench.querySelector('[data-stem-master-volume]');
    const clock = bench.querySelector('[data-stem-clock]');
    const state = bench.querySelector('[data-stem-state]');
    // Un solo orologio per tutte le sorgenti: sei riproduttori avviati in
    // sequenza accumulano uno sfasamento udibile dopo pochi secondi.
    const players = rows.map(row => {
      // L'elemento sta nel DOM e non in una variabile: cosi' il browser lo
      // tratta come un media della pagina e resta ispezionabile.
      const audio = document.createElement('audio');
      audio.src = `/api/catalog/media/${row.dataset.stemId}/preview-compact`;
      audio.preload = 'auto';
      audio.hidden = true;
      audio.dataset.stemPlayer = row.dataset.stemId;
      row.append(audio);
      return { row, audio, volume: 1, muted: false, solo: false };
    });
    const fmt = seconds => {
      const s = Math.max(0, Math.floor(seconds || 0));
      return `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
    };
    // Il volume di banco moltiplica quelli di riga invece di sostituirli: i
    // rapporti impostati sorgente per sorgente devono restare quelli.
    let bankVolume = masterVolume ? Number(masterVolume.value) / 100 : 1;
    const applyLevels = () => {
      const soloed = players.some(p => p.solo);
      players.forEach(p => {
        const audible = soloed ? p.solo : !p.muted;
        p.audio.volume = audible ? Math.min(1, p.volume) * bankVolume : 0;
      });
    };
    const warning = root.querySelector('[data-stem-warning]');
    const loadingTimer = setTimeout(() => { warning.hidden = false; }, 30000);
    let failed = false;
    let ready = 0;
    players.forEach(p => {
      p.audio.addEventListener('canplaythrough', () => {
        if (failed) return;
        ready += 1;
        // Un banco che parte con quattro sorgenti su sei da' un'idea sbagliata
        // del risultato: si aspetta che ci siano tutte.
        state.textContent = `Pronte ${ready} di ${players.length}`;
        if (ready === players.length) {
          clearTimeout(loadingTimer);
          warning.hidden = true;
          playBtn.disabled = false;
          seek.disabled = false;
          state.textContent = 'Pronto';
        }
      }, { once: true });
      p.audio.addEventListener('error', () => {
        failed = true;
        clearTimeout(loadingTimer);
        warning.hidden = false;
        players.forEach(player => player.audio.pause());
        showPlaying(false);
        playBtn.disabled = seek.disabled = true;
        state.textContent = 'Una sorgente non si carica: il banco resta fermo.';
      });
    });
    const master = players[0];
    // Il comando ha la forma del riproduttore del browser ma resta un comando
    // unico per sei sorgenti: sei riproduttori nativi sarebbero sei
    // riproduzioni indipendenti, cioe' il contrario di un banco.
    const showPlaying = playing => {
      // `hidden` come proprieta' non esiste su un elemento SVG: assegnarla
      // crea un campo che non nasconde niente. Va scritto l'attributo.
      const toggle = (node, hide) => {
        if (!node) return;
        if (hide) node.setAttribute('hidden', ''); else node.removeAttribute('hidden');
      };
      toggle(playIcon, playing);
      toggle(pauseIcon, !playing);
      playBtn.setAttribute(
        'aria-label',
        playing ? 'Ferma tutte le sorgenti' : 'Ascolta tutte le sorgenti',
      );
    };
    players.forEach(p => p.audio.load());
    playBtn.addEventListener('click', async () => {
      if (master.audio.paused) {
        const from = master.audio.currentTime;
        players.forEach(p => { p.audio.currentTime = from; });
        await Promise.all(players.map(p => p.audio.play()));
        showPlaying(true);
      } else {
        players.forEach(p => p.audio.pause());
        showPlaying(false);
      }
    });
    if (masterVolume) {
      masterVolume.addEventListener('input', () => {
        bankVolume = Number(masterVolume.value) / 100;
        applyLevels();
      });
    }
    master.audio.addEventListener('timeupdate', () => {
      const d = master.audio.duration || 0;
      clock.textContent = `${fmt(master.audio.currentTime)} / ${fmt(d)}`;
      if (d) seek.value = String(Math.round((master.audio.currentTime / d) * 1000));
    });
    master.audio.addEventListener('ended', () => showPlaying(false));
    seek.addEventListener('input', () => {
      const d = master.audio.duration || 0;
      const to = (Number(seek.value) / 1000) * d;
      players.forEach(p => { p.audio.currentTime = to; });
      clock.textContent = `${fmt(to)} / ${fmt(d)}`;
    });

    players.forEach(p => {
      const volume = p.row.querySelector('[data-stem-volume]');
      const readout = p.row.querySelector('[data-stem-volume-value]');
      const mute = p.row.querySelector('[data-stem-mute]');
      const solo = p.row.querySelector('[data-stem-solo]');
      volume.addEventListener('input', () => {
        p.volume = Number(volume.value) / 100;
        readout.textContent = `${volume.value}%`;
        applyLevels();
      });
      mute.addEventListener('click', () => {
        p.muted = !p.muted;
        mute.setAttribute('aria-pressed', String(p.muted));
        p.row.classList.toggle('stem-muted', p.muted);
        applyLevels();
      });
      solo.addEventListener('click', () => {
        p.solo = !p.solo;
        solo.setAttribute('aria-pressed', String(p.solo));
        p.row.classList.toggle('stem-solo', p.solo);
        // Togliendo l'ultimo isolamento si torna allo stato precedente, non a
        // tutto acceso: i silenziamenti restano quelli che erano.
        applyLevels();
      });
    });
    applyLevels();
  }
  document.querySelectorAll('[data-job-timer]').forEach(timer => {
    const startedAt = Date.now();
    const base = Number(timer.dataset.seconds || 0);
    const render = () => {
      const seconds = base + (timer.dataset.running === 'true' ? Math.floor((Date.now() - startedAt) / 1000) : 0);
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor((seconds % 3600) / 60);
      const rest = seconds % 60;
      timer.textContent = `${hours ? `${hours}:` : ''}${String(minutes).padStart(2, '0')}:${String(rest).padStart(2, '0')}`;
    };
    render();
    if (timer.dataset.running === 'true') setInterval(render, 1000);
  });
  document.querySelectorAll('[data-music-analyze]').forEach(el => action(el, async () => {
    show('Analisi musicale avviata…');
    await api(`/api/catalog/tracks/${track}/music-style/analyze`, {});
    location.hash = 'audio-style';
    location.reload();
  }));
  document.querySelectorAll('[data-music-style-form]').forEach(form => action(form, async () => {
    const prompt = form.querySelector('[data-music-prompt]').value;
    const lyrics = form.querySelector('[data-music-lyrics]').value;
    await api(`/api/catalog/tracks/${track}/music-style/prompt`, { prompt, lyrics }, 'PUT');
    dirtyForms.delete(form);
    show('Prompt salvato.');
  }));
  document.querySelectorAll('[data-music-copy]').forEach(button => action(button, async () => {
    const kind = button.dataset.musicCopy;
    const value = document.querySelector(kind === 'lyrics' ? '[data-music-lyrics]' : '[data-music-prompt]')?.value || '';
    await navigator.clipboard.writeText(value);
    show(kind === 'lyrics' ? 'Lyrics copiate.' : 'Prompt copiato.');
  }));
  document.querySelectorAll('[data-music-adopt]').forEach(button => action(button, async () => {
    await api(`/api/catalog/tracks/${track}/music-style/adopt`, {});
    location.hash = 'audio-style';
    location.reload();
  }));
  document.querySelectorAll('[data-loudness]').forEach(el => action(el, async () => {
    await api(`/api/catalog/media/${el.dataset.loudness}/loudness`, {}); location.reload();
  }));
  // Mastering reference of the track (SIP-0104): a listed profile is saved as
  // soon as it is picked; Custom first asks for its three values.
  document.querySelectorAll('[data-mastering-profile]').forEach(form => {
    const select = form.querySelector('select[name="id"]');
    const custom = form.querySelector('[data-profile-custom]');
    const save = async body => {
      await api(`/api/catalog/tracks/${form.dataset.masteringProfile}/mastering-profile`, body, 'PUT');
      dirtyForms.delete(form);
      submitting = true;
      location.reload();
    };
    select?.addEventListener('change', async () => {
      if (select.value === 'custom') {
        custom.hidden = false;
        custom.querySelector('input')?.focus();
        return;
      }
      custom.hidden = true;
      select.disabled = true;
      try { await save({ id: select.value }); }
      catch (error) { select.disabled = false; show(error.message, true); }
    });
    action(form, async () => {
      const data = new FormData(form);
      await save({
        id: 'custom',
        loudness_min: Number(data.get('loudness_min')),
        loudness_max: Number(data.get('loudness_max')),
        true_peak_ceiling: Number(data.get('true_peak_ceiling')),
      });
    });
  });
  const backingRoot = document.querySelector('[data-stem-backing]');
  const backingButton = backingRoot?.querySelector('[data-backing-generate]');
  const backingSelect = backingRoot?.querySelector('[data-backing-target]');
  const backingBits = backingRoot?.querySelector('[data-backing-bits]');
  const backingSpeed = backingRoot?.querySelector('[data-backing-speed]');
  if (backingButton && backingSelect && backingBits && backingSpeed) {
    backingBits.disabled = backingSpeed.disabled = !backingSelect.value || backingButton.disabled;
    backingSelect.addEventListener('change', () => {
      backingButton.textContent = backingSelect.value ? 'Genera base' : 'Scarica completa';
      backingBits.disabled = backingSpeed.disabled = !backingSelect.value;
    });
    backingButton.addEventListener('click', async () => {
      if (!backingSelect.value) {
        const downloadURL = `/api/catalog/media/${backingRoot.dataset.source}/download`;
        if (!window.sonarpushDownload?.(downloadURL)) location.assign(downloadURL);
        return;
      }
      const notice = backingRoot.querySelector('[data-backing-message]');
      const pending = backingRoot.querySelector('[data-backing-start]');
      const timer = backingRoot.querySelector('[data-backing-start-timer]');
      const started = Date.now();
      notice.textContent = '';
      pending.hidden = false;
      backingButton.disabled = backingSelect.disabled = backingBits.disabled = backingSpeed.disabled = true;
      const ticker = setInterval(() => {
        const seconds = Math.floor((Date.now() - started) / 1000);
        timer.textContent = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
      }, 1000);
      try {
        await api(`/api/catalog/tracks/${track}/stem-backing`, { run_id: Number(backingRoot.dataset.run), target: backingSelect.value, bits: Number(backingBits.value), speed_percent: Number(backingSpeed.value) });
        const url = new URL(location.href);
        url.hash = 'audio-stem';
        url.searchParams.set('stem_run', backingRoot.dataset.run);
        history.replaceState(null, '', url);
        location.reload();
      } catch (error) {
        pending.hidden = true;
        notice.className = 'error';
        notice.textContent = error.message;
        backingButton.disabled = backingSelect.disabled = backingBits.disabled = backingSpeed.disabled = false;
      } finally {
        clearInterval(ticker);
      }
    });
  }
  document.querySelector('[data-stem-run]')?.addEventListener('change', event => {
    const url = new URL(location.href);
    url.searchParams.set('stem_run', event.target.value);
    url.searchParams.set('midi_run', event.target.value);
    url.hash = 'audio-stem'; location.assign(url);
  });
  async function startStems(el) {
    const quality = document.querySelector(`[data-stems-quality="${el.dataset.stems}"]`).value;
    if (!await window.sonarpushConfirm(`Avviare una nuova separazione ${quality === 'accurate' ? 'accurata (più lenta)' : 'standard'}? I risultati precedenti restano disponibili.`)) return;
    const previous = info.stem_runs?.find(run => run.source_media_id === Number(el.dataset.stems) && run.quality === quality);
    const pending = document.querySelector('[data-stems-start]');
    const phase = pending.querySelector('[data-stems-start-phase]');
    const timer = pending.querySelector('[data-stems-start-timer]');
    pending.hidden = false;
    phase.textContent = 'Avvio separazione…';
    phase.classList.remove('error');
    timer.textContent = '00:00';
    const startedAt = Date.now();
    const clock = setInterval(() => {
      const seconds = Math.floor((Date.now() - startedAt) / 1000);
      timer.textContent = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    }, 1000);
    try {
      const job = await api(`/api/catalog/media/${el.dataset.stems}/stems`, { quality, regenerate_after: previous?.id || null });
      phase.textContent = job.phase || 'Separazione in coda';
      const url = new URL(location.href);
      url.searchParams.delete('stem_run');
      url.searchParams.delete('midi_run');
      url.hash = 'audio-stem';
      // Same-fragment navigation does not reload the dossier or start job polling.
      history.replaceState(null, '', url);
      location.reload();
    } catch (error) {
      phase.textContent = `Separazione non avviata: ${error.message}`;
      phase.classList.add('error');
    } finally {
      clearInterval(clock);
    }
  }
  document.querySelectorAll('[data-stems]').forEach(el => action(el, () => startStems(el)));
  document.querySelectorAll('[data-cover-adapt-form]').forEach(form => {
    const studio = form.closest('#copertina');
    const stage = studio.querySelector('.cover-editor-stage');
    const image = stage.querySelector('img');
    const editing = studio.querySelector('[data-cover-edit]');
    const done = studio.querySelector('[data-cover-done]');
    const status = studio.querySelector('[data-art-status]');
    const caption = studio.querySelector('[data-cover-hint]');
    const submit = form.querySelector('[type=submit]');
    const remove = studio.querySelector('[data-delete-media]');
    const choices = [...studio.querySelectorAll('[data-art-source]')];
    const current = studio.dataset.selected;
    const { mode, background, focal_x: horizontal, focal_y: vertical, zoom } = form.elements;
    const sliders = [zoom, horizontal, vertical];
    const roundPixel = n => n % 2 === 0.5 ? Math.floor(n) : Math.round(n);
    let drag;
    const update = () => {
      const contain = mode.value === 'contain';
      const fixed = editing.hidden || contain;
      const width = image.naturalWidth;
      const height = image.naturalHeight;
      const scale = contain ? 1 : Number(zoom.value);
      const side = Math.max(1, roundPixel(Math.min(width, height) / scale));
      const x = roundPixel((width - side) * Number(horizontal.value));
      const y = roundPixel((height - side) * Number(vertical.value));
      stage.style.backgroundColor = background.value;
      zoom.disabled = contain;
      horizontal.disabled = contain || width <= side;
      vertical.disabled = contain || height <= side;
      form.querySelector('[data-art-sliders]').hidden = contain;
      form.querySelector('[data-art-color]').hidden = !contain;
      form.querySelectorAll('[data-mode]').forEach(button => {
        button.setAttribute('aria-pressed', String(mode.value === button.dataset.mode));
      });
      sliders.forEach(el => {
        const value = el === zoom ? scale.toFixed(2).replace('.', ',') + '×' : Math.round(el.value * 100) + '%';
        el.nextElementSibling.value = el.disabled ? '—' : value;
      });
      if (!image.complete || !width || !height) return;
      const canMove = !fixed && (width > side || height > side);
      stage.classList.toggle('movable', canMove);
      caption.textContent = fixed ? '' : canMove ? 'Trascina la foto per spostarla' : 'Aumenta lo zoom per spostare la foto';
      const percent = pixels => (100 * pixels / side) + '%';
      Object.assign(image.style, contain
        ? { width: '100%', height: '100%', left: '0', top: '0' }
        : { width: percent(width), height: percent(height), left: percent(-x), top: percent(-y) });
      // The API expects the crop centre in source coordinates.
      return {
        mode: mode.value, background: background.value, zoom: scale, confirm: true,
        focal_x: contain || horizontal.value === '0.5' ? 0.5 : (x + side / 2) / width,
        focal_y: contain || vertical.value === '0.5' ? 0.5 : (y + side / 2) / height,
      };
    };
    image.addEventListener('load', () => { submit.disabled = false; update(); });
    image.addEventListener('error', () => {
      caption.textContent = 'Anteprima non disponibile. Scegli un’altra immagine.';
      submit.disabled = true;
    });
    function choose(id) {
      form.reset();
      mode.value = 'crop';
      dirtyForms.delete(form);
      form.dataset.coverMedia = remove.dataset.deleteMedia = id;
      choices.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.artSource === id)));
      form.querySelector('[data-form-error]').hidden = true;
      if (image.dataset.source !== id) {
        submit.disabled = true;
        image.dataset.source = id;
        image.src = '/api/catalog/media/' + id + '/download';
      }
      update();
    }
    function edit(isEditing) {
      editing.hidden = !isEditing;
      if (done) done.hidden = isEditing;
      status.textContent = isEditing ? 'Da confermare' : 'Confermata';
      status.classList.toggle('ready', !isEditing);
      choose(current || choices[0].dataset.artSource);
    }
    studio.querySelector('[data-art-modify]')?.addEventListener('click', () => edit(true));
    studio.querySelector('[data-art-cancel]')?.addEventListener('click', () => edit(false));
    choices.forEach(button => button.addEventListener('click', () => choose(button.dataset.artSource)));
    form.querySelector('[data-cover-reset]').addEventListener('click', () => choose(form.dataset.coverMedia));
    form.querySelectorAll('[data-mode]').forEach(button => button.addEventListener('click', () => {
      mode.value = button.dataset.mode;
      mode.dispatchEvent(new Event('input', { bubbles: true }));
    }));
    form.addEventListener('input', update);
    form.addEventListener('change', update);
    stage.addEventListener('pointerdown', event => {
      if (!stage.classList.contains('movable') || !event.isPrimary || event.button !== 0) return;
      stage.setPointerCapture(event.pointerId);
      drag = { x: event.clientX, y: event.clientY, left: +horizontal.value, top: +vertical.value };
    });
    stage.addEventListener('pointermove', event => {
      if (!drag || !stage.hasPointerCapture(event.pointerId)) return;
      if (!horizontal.disabled) horizontal.value = drag.left - (event.clientX - drag.x) / (image.clientWidth - stage.clientWidth);
      if (!vertical.disabled) vertical.value = drag.top - (event.clientY - drag.y) / (image.clientHeight - stage.clientHeight);
      dirtyForms.add(form);
      update();
    });
    stage.addEventListener('lostpointercapture', () => { drag = null; });
    const requested = new URLSearchParams(location.search).get('photo');
    const uploaded = choices.find(button => button.dataset.photoCard === requested);
    if (studio.querySelector('.cover-work-progress')) {
      choose(current || choices[0].dataset.artSource);
    } else if (uploaded) {
      edit(true);
      choose(uploaded.dataset.artSource);
      const url = new URL(location.href);
      url.searchParams.delete('photo');
      history.replaceState(null, '', url);
    } else edit(!current);
    action(form, async () => {
      const values = update();
      if (!values) throw new Error('Attendi il caricamento della foto.');
      await api('/api/catalog/media/' + form.dataset.coverMedia + '/adapt-cover', values);
      location.reload();
    });
  });
  document.querySelectorAll('[data-ab-player]').forEach(player => {
    const choices = [...player.querySelectorAll('[data-ab-switch]')];
    const audio = Object.fromEntries(
      [...player.querySelectorAll('[data-ab-audio]')].map(el => [el.dataset.abAudio, el])
    );
    const status = player.querySelector('[data-ab-status]');
    let activeKey = 'source';
    let switching = false;
    choices.forEach(choice => choice.addEventListener('click', async () => {
      const nextKey = choice.dataset.abSwitch;
      if (switching || nextKey === activeKey || !audio[nextKey]) return;
      switching = true;
      const current = audio[activeKey];
      const next = audio[nextKey];
      next.volume = current.volume;
      next.muted = current.muted;
      next.playbackRate = current.playbackRate;
      try {
        if (next.readyState < 1) {
          await new Promise((resolve, reject) => {
            next.addEventListener('loadedmetadata', resolve, { once: true });
            next.addEventListener('error', reject, { once: true });
            next.load();
          });
        }
        const position = Number.isFinite(current.currentTime) ? current.currentTime : 0;
        const wasPlaying = !current.paused && !current.ended;
        next.currentTime = Math.min(position, Number.isFinite(next.duration) ? next.duration : position);
        if (wasPlaying) await next.play();
        current.pause();
        current.hidden = true;
        next.hidden = false;
        activeKey = nextKey;
        choices.forEach(button => {
          const selected = button.dataset.abSwitch === activeKey;
          button.classList.toggle('active', selected);
          button.setAttribute('aria-pressed', String(selected));
        });
        status.textContent = `In ascolto: ${choice.textContent.trim()}`;
      } catch (_) {
        status.textContent = 'Cambio traccia non riuscito. Riprova dopo il caricamento.';
      } finally {
        switching = false;
      }
    }));
  });
  document.querySelectorAll('[data-delete-stem-run]').forEach(el => action(el, async () => {
    if (!await window.sonarpushConfirm('Eliminare definitivamente gli stem di questa separazione e i relativi MIDI e basi? Originale, master e altre separazioni resteranno.')) return;
    await api(`/api/catalog/tracks/${track}/stem-runs/${el.dataset.deleteStemRun}`, { confirm: true }, 'DELETE');
    const url = new URL(location.href);
    url.searchParams.delete('stem_run');
    url.searchParams.delete('midi_run');
    url.hash = 'audio-stem';
    history.replaceState(null, '', url);
    location.reload();
  }));
  document.querySelectorAll('[data-delete-media]').forEach(el => action(el, async () => {
    const id = el.dataset.deleteMedia;
    const deps = await api(`/api/catalog/media/${id}/dependencies`, undefined, 'GET');
    if (!await window.sonarpushConfirm(`Eliminare definitivamente questa versione? Pacchetti coinvolti: ${deps.packages.join(', ') || 'nessuno'}. Job da annullare: ${deps.jobs.join(', ') || 'nessuno'}. Backup: ${deps.backup_notice}`)) return;
    await api(`/api/catalog/media/${id}`, { confirm: true }, 'DELETE'); location.reload();
  }));
  const deleteAll = document.querySelector('#delete-archive');
  if (deleteAll) action(deleteAll, async () => {
    const deps = await api(`/api/catalog/tracks/${track}/archive-dependencies`, undefined, 'GET');
    if (!await window.sonarpushConfirm(`Eliminare definitivamente tutti i file audio del brano? ${deps.length} originali audio, master e stem, con relative copie audio generate. Immagini, copertine, video e documenti resteranno. L'operazione non può essere annullata.`, { requiredText: 'ELIMINA' })) return;
    await api(`/api/catalog/tracks/${track}/archive`, { confirm: true, confirmation: 'ELIMINA' }, 'DELETE'); location.reload();
  });
  const deleteTrack = document.querySelector('#delete-track');
  if (deleteTrack) action(deleteTrack, async () => {
    const title = deleteTrack.dataset.trackTitle || 'questo brano';
    if (!await window.sonarpushConfirm(`Eliminare definitivamente “${title}” con tutti i suoi file, versioni e collegamenti? L'operazione non può essere annullata.`, { requiredText: 'ELIMINA' })) return;
    await api(`/api/tracks/${track}`, { expected_updated_at: deleteTrack.dataset.updatedAt, confirmation: 'ELIMINA' }, 'DELETE');
    location.assign('/');
  });
  document.querySelectorAll('[data-transfer]').forEach(el => action(el, async () => {
    if (!await window.sonarpushConfirm('Confermi archivio persistente e download del master? La copia legacy conserva la scadenza originale.')) return;
    await api(`/api/catalog/tracks/${track}/transfer/${el.dataset.transfer}`, { confirm: true }); location.reload();
  }));
  document.querySelectorAll('[data-transfer-artwork]').forEach(el => action(el, async () => {
    await api(`/api/catalog/tracks/${track}/transfer-artwork`, { confirm: true }); location.reload();
  }));
  ['cancel', 'retry'].forEach(kind => document.querySelectorAll(`[data-${kind}]`).forEach(el => action(el, async () => { await api(`/api/generation-jobs/${el.dataset[kind]}/${kind}`, {}); location.reload(); })));
  const releaseForm = document.querySelector('#release-form');
  let releaseExtra = {};
  const releaseKind = releaseForm.elements.kind;
  const releaseTrackList = releaseForm.querySelector('[data-release-track-list]');
  const releaseSubmit = releaseForm.querySelector('[data-release-submit]');
  const releaseMembers = [...releaseForm.querySelectorAll('.release-member')];
  const declarations = releaseForm.querySelector('[data-track-declarations]');
  const currentMember = releaseMembers.find(row => Number(row.dataset.trackId) === Number(track));
  currentMember?.querySelector('[data-member-selected]').addEventListener('change', updateReleaseMode);
  function updateReleaseMode() {
    const single = releaseKind.value === 'single';
    releaseTrackList.hidden = single;
    declarations.hidden = !single && !currentMember?.querySelector('[data-member-selected]').checked;
    if (releaseForm.elements.tracks) releaseForm.elements.tracks.required = !single;
    releaseSubmit.textContent = releaseForm.elements.release_id.value
      ? 'Salva release'
      : single ? 'Prepara singolo' : 'Crea release';
  }
  releaseKind.addEventListener('change', updateReleaseMode);
  action(releaseForm, async () => {
    const fields = Object.fromEntries(new FormData(releaseForm));
    const tracks = fields.kind === 'single'
      ? [{ track_id: Number(releaseForm.dataset.singleTrackId), disc: 1, position: 1 }]
      : releaseMembers.filter(row => row.querySelector('[data-member-selected]').checked).map(row => ({
        track_id: Number(row.dataset.trackId),
        disc: Number(row.querySelector('[data-member-disc]').value),
        position: Number(row.querySelector('[data-member-position]').value),
      }));
    if (!tracks.length) throw new Error('Seleziona almeno un brano.');
    const data = { ...releaseExtra };
    ['artist','language','genre','label','territories','account_notes'].forEach(k => data[k] = fields[k]);
    data.stores = fields.stores.split(',').map(s => s.trim()).filter(Boolean);
    data.planned_date = fields.planned_date || null; data.cover_media_id = Number(fields.cover_media_id) || null;
    const trackDeclarations = declarations.hidden ? null : {
      track_id: Number(track),
      expected_revision: info.track.catalog_revision,
      explicit: declaration(fields.explicit),
      previously_released: declaration(fields.previously_released),
      original_release_date: fields.original_release_date || null,
    };
    if (fields.territories === releaseForm.dataset.worldwide) data.territories = 'Worldwide';
    const saved = await api(`/api/catalog/releases${fields.release_id ? '/' + fields.release_id : ''}`, { title: fields.title, kind: fields.kind, data, tracks, declarations: trackDeclarations }, fields.release_id ? 'PUT' : 'POST');
    location.assign(`/brani/${track}?release_id=${saved.id}#release`);
  });
  async function editRelease(id, reveal = false) {
    const snapshot = await api(`/api/catalog/releases/${id}`, undefined, 'GET');
    const r = snapshot.release; releaseExtra = r.data;
    const fields = { ...r.data, release_id: id, title: r.title, kind: r.kind, stores: r.data.stores.join(', ') };
    if (fields.territories === 'Worldwide') fields.territories = releaseForm.dataset.worldwide;
    const cover = releaseForm.elements.cover_media_id;
    if (r.data.cover_media_id && ![...cover.options].some(o => Number(o.value) === r.data.cover_media_id)) cover.add(new Option(releaseForm.dataset.savedCover, r.data.cover_media_id));
    Object.entries(fields).forEach(([k, v]) => { if (releaseForm.elements[k]) releaseForm.elements[k].value = v ?? ''; });
    const selected = new Map(snapshot.tracks.map(item => [item.id, item]));
    releaseMembers.forEach(row => {
      const member = selected.get(Number(row.dataset.trackId));
      row.querySelector('[data-member-selected]').checked = Boolean(member);
      if (member) {
        row.querySelector('[data-member-disc]').value = member.disc;
        row.querySelector('[data-member-position]').value = member.position;
      }
    });
    updateReleaseMode();
    if (reveal) {
      activateTab('release-data');
      location.hash = 'release-data';
      releaseForm.scrollIntoView({ behavior: 'smooth' });
    }
  }
  document.querySelectorAll('[data-edit-release]').forEach(el => action(el, () => editRelease(el.dataset.editRelease, true)));
  document.querySelector('#existing-release').onchange = event => {
    if (event.target.value) location.assign(`/brani/${track}?release_id=${event.target.value}#release`);
  };
  document.querySelector('#reset-release').onclick = () => { releaseExtra = {}; releaseForm.reset(); releaseForm.elements.previously_released.dispatchEvent(new Event('change')); releaseForm.elements.release_id.value = ''; updateReleaseMode(); };
  // La release attiva governa form, checklist, pacchetti e codici.
  const activeReleaseId = Number(releaseForm.dataset.activeReleaseId);
  if (activeReleaseId) editRelease(activeReleaseId).catch(e => show(e.message, true));
  else updateReleaseMode();
  document.querySelectorAll('[data-preview]').forEach(el => action(el, async () => { await api(`/api/catalog/releases/${el.dataset.preview}/preview`, {}); location.reload(); }));
  document.querySelectorAll('[data-approve-package]').forEach(el => action(el, async () => { await api(`/api/catalog/packages/${el.dataset.approvePackage}/approve`, { digest: el.dataset.digest }); location.reload(); }));
  document.querySelectorAll('[data-discard-package]').forEach(el => action(el, async () => {
    if (!await window.sonarpushConfirm('Eliminare questo pacchetto approvato per errore? Possibile solo se non è mai stata registrata una consegna con questa versione.')) return;
    await api(`/api/catalog/packages/${el.dataset.discardPackage}`, undefined, 'DELETE'); location.reload();
  }));
  document.querySelectorAll('.receipt-form').forEach(form => {
    const date = form.elements.submitted_at;
    const alert = form.querySelector('[data-form-error]');
    date.addEventListener('input', () => {
      date.removeAttribute('aria-invalid');
      alert.hidden = true;
      alert.textContent = '';
    });
    function invalidDate(message) {
      date.setAttribute('aria-invalid', 'true');
      date.focus();
      return new Error(message);
    }
    action(form, async () => {
      const data = Object.fromEntries(new FormData(form));
      const submitted = new Date(data.submitted_at);
      if (!Number.isFinite(submitted.getTime())) throw invalidDate(date.dataset.dateError);
      if (submitted > Date.now()) throw invalidDate(date.dataset.futureError);
      data.submitted_at = submitted.toISOString();
      try {
        await api(`/api/catalog/packages/${form.dataset.package}/submit`, data);
      } catch (error) {
        if (error.field !== 'submitted_at') throw error;
        throw invalidDate(error.code === 'future_delivery' ? date.dataset.futureError : date.dataset.dateError);
      }
      location.reload();
    });
  });
  document.querySelectorAll('.state-form').forEach(form => action(form, async () => { const data = Object.fromEntries(new FormData(form)); data.actual_date ||= null; await api(`/api/catalog/releases/${form.dataset.release}/state`, data); location.reload(); }));
  // Poll status and reload automatically once a job finishes: the author
  // asked for this explicitly, "ci sono cose che vanno fatte in automatico"
  // (2026-09-09) — the page used to just say "reload to see the result".
  // Never reload while a form has unsaved input the poll itself didn't submit.
  if (info.jobs.some(j => ['queued','running','cancel_requested'].includes(j.state))) {
    let attempt = 0;
    async function poll() {
      if (document.hidden) {
        setTimeout(poll, 5000);
        return;
      }
      try {
        const data = await api(`/api/catalog/tracks/${track}`, undefined, 'GET');
        const active = data.jobs.filter(j => ['queued','running','cancel_requested'].includes(j.state));
        active.forEach(job => {
          const row = document.querySelector(`[data-generation-job="${job.id}"]`);
          const phase = row?.querySelector('[data-job-phase]');
          if (phase) phase.textContent = job.phase;
          if (['stems', 'stem_midi', 'stem_backing', 'youtube_video', 'canvas_adapt'].includes(job.kind) && row && job.progress !== null) {
            const bar = row.querySelector('[data-job-progress-bar]');
            const value = row.querySelector('[data-job-progress]');
            const meter = row.querySelector('[role="progressbar"]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
          }
          if (job.kind === 'mp3_export' && job.progress !== null) {
            const bar = document.querySelector('[data-mp3-progress-bar]');
            const value = document.querySelector('[data-mp3-progress]');
            const meter = document.querySelector('.mp3-progress');
            const mp3Phase = document.querySelector('[data-mp3-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
            if (mp3Phase) mp3Phase.textContent = job.phase;
          }
          if (job.kind === 'keyboard_export' && job.progress !== null) {
            const bar = document.querySelector('[data-keyboard-progress-bar]');
            const value = document.querySelector('[data-keyboard-progress]');
            const meter = document.querySelector('.keyboard-progress');
            const phase = document.querySelector('[data-keyboard-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
            if (phase) phase.textContent = job.phase;
          }
          if (job.kind === 'music_analysis' && job.progress !== null) {
            const bar = document.querySelector('[data-style-progress-bar]');
            const value = document.querySelector('[data-style-progress]');
            const meter = document.querySelector('.style-progress [role="progressbar"]');
            const stylePhase = document.querySelector('[data-style-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
            if (stylePhase) stylePhase.textContent = job.phase;
          }
          if (job.kind === 'loudness' && job.progress !== null) {
            const bar = document.querySelector('[data-loudness-progress-bar]');
            const value = document.querySelector('[data-loudness-progress]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
          }
          if (job.kind === 'copy' && job.progress !== null) {
            const bar = document.querySelector('[data-content-progress-bar]');
            const value = document.querySelector('[data-content-progress]');
            const contentPhase = document.querySelector('[data-content-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (contentPhase) contentPhase.textContent = job.phase;
          }
          if (job.kind === 'cover_adapt' && job.progress !== null) {
            const bar = document.querySelector('[data-cover-progress-bar]');
            const value = document.querySelector('[data-cover-progress]');
            const meter = document.querySelector('.cover-work-progress');
            const coverPhase = document.querySelector('[data-cover-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
            if (coverPhase) coverPhase.textContent = job.phase;
          }
          if (job.kind === 'promo_video' && job.progress !== null) {
            const bar = document.querySelector('[data-promo-progress-bar]');
            const value = document.querySelector('[data-promo-progress]');
            const meter = document.querySelector('[data-promo-result] [role="progressbar"]');
            const phase = document.querySelector('[data-promo-phase]');
            if (bar) bar.style.setProperty('--progress', `${job.progress}%`);
            if (value) value.textContent = `${job.progress}%`;
            if (meter) meter.setAttribute('aria-valuenow', String(job.progress));
            if (phase) phase.textContent = job.phase;
          }
        });
        if (!active.length) {
          location.reload();
          return;
        }
        const phases = active.filter(job => job.kind !== 'cover_adapt').map(job => job.phase);
        if (phases.length) show(phases.join(' · '));
      } catch (error) { show(error.message, true); }
      setTimeout(poll, Math.min(10000, 2000 + ++attempt * 1000));
    }
    // Primo controllo subito: dopo un reload da un'azione appena richiesta,
    // niente attesa silenziosa prima del primo aggiornamento di stato.
    poll();
  }

  // Profilo di banda e forma d'onda sono sempre aperti, ma decodificano audio
  // sul server: si chiedono quando il pannello entra nello schermo, non al
  // caricamento della pagina. Un pannello in un tab nascosto o nella
  // cronologia chiusa non costa niente finche' non lo si guarda. Il callback
  // riparte a ogni rientro, cosi' il grafico si ridisegna alla larghezza
  // giusta dopo un cambio di tab.
  const whenVisible = (element, callback) => {
    if (!('IntersectionObserver' in window)) { callback(); return; }
    new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) callback();
    }).observe(element);
  };

  async function loadGraph(url) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 60000);
    try {
      return await api(url, undefined, 'GET', controller.signal);
    } finally {
      clearTimeout(timer);
    }
  }

  /* Profilo di banda (SIP-0077): misura del contenuto, non del contenitore.
     Nessun verdetto: il grafico e i livelli si leggono confrontando file dello
     stesso brano. */
  document.querySelectorAll('[data-spectrum]').forEach(panel => {
    const canvas = panel.querySelector('[data-spectrum-canvas]');
    const bands = panel.querySelector('[data-spectrum-bands]');
    const status = panel.querySelector('[data-spectrum-status]');
    const referenceId = panel.dataset.spectrumReference;
    const isMaster = panel.dataset.spectrumRole === "master";
    let profile = null, reference = null, pending = false;
    const load = async id => {
      const result = await loadGraph(`/api/catalog/media/${id}/spectrum`);
      if (!result?.curve?.length || !Array.isArray(result.bands)) throw new Error();
      return result;
    };
    const label = hz => hz >= 1000 ? `${(hz / 1000).toFixed(hz % 1000 ? 1 : 0)}k` : String(Math.round(hz));
    const drawSpectrum = () => {
      if (!canvas || !profile) return;
      const points = profile.curve;
      if (!points.length) return;
      const other = reference && reference.curve.length ? reference.curve : null;
      const context = canvas.getContext('2d');
      const ratio = window.devicePixelRatio || 1;
      // Gli attributi width/height sono la risoluzione di disegno, non la
      // dimensione in pagina. Senza una dimensione CSS esplicita il browser usa
      // quella risoluzione come larghezza: su schermo HiDPI il canvas si
      // allargava a ogni disegno e usciva dal riquadro. La larghezza la decide
      // il contenitore, e il disegno la segue.
      canvas.style.width = '100%';
      canvas.style.height = '190px';
      const box = canvas.parentElement;
      const width = Math.max(260, Math.min(canvas.clientWidth || 0, box ? box.clientWidth : Infinity) || 900);
      const height = canvas.clientHeight || 190;
      if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio);
      if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, width, height);
      context.fillStyle = '#111521'; context.fillRect(0, 0, width, height);
      // Scala verticale ancorata al massimo misurato, non a zero: un brano
      // piano resterebbe schiacciato sul fondo e il punto di crollo, che e'
      // l'informazione utile, non si vedrebbe.
      // Gli assi tengono dentro entrambe le curve, altrimenti il confronto
      // leggerebbe come differenza di banda un semplice ritaglio del grafico:
      // due file possono avere Nyquist diversi e livelli diversi.
      const levels = points.concat(other || []).map(point => point[1]);
      const top = Math.ceil(Math.max(...levels) / 10) * 10;
      const bottom = top - 100;
      const first = Math.min(points[0][0], other ? other[0][0] : Infinity);
      const last = Math.max(points[points.length - 1][0], other ? other[other.length - 1][0] : 0);
      const span = Math.log(last / first) || 1;
      const x = hz => Math.log(hz / first) / span * (width - 46) + 40;
      const y = db => height - 22 - (Math.min(top, Math.max(bottom, db)) - bottom) / (top - bottom) * (height - 34);
      context.strokeStyle = 'rgba(148,163,184,.28)'; context.fillStyle = '#94a3b8';
      context.font = '10px system-ui, sans-serif'; context.lineWidth = 1;
      [1000, 4000, 8000, 12000, 16000, 20000].forEach(hz => {
        if (hz >= last) return;
        context.beginPath(); context.moveTo(x(hz), 6); context.lineTo(x(hz), height - 22); context.stroke();
        context.fillText(label(hz), x(hz) - 8, height - 8);
      });
      for (let db = top; db > bottom; db -= 20) {
        context.beginPath(); context.moveTo(40, y(db)); context.lineTo(width - 6, y(db)); context.stroke();
        context.fillText(`${db}`, 6, y(db) + 3);
      }
      const trace = (curve, color, dashed) => {
        context.strokeStyle = color; context.lineWidth = 2;
        context.setLineDash(dashed ? [5, 4] : []);
        context.beginPath();
        curve.forEach((point, index) => {
          const px = x(point[0]), py = y(point[1]);
          if (index) context.lineTo(px, py); else context.moveTo(px, py);
        });
        context.stroke(); context.setLineDash([]);
      };
      // Il riferimento sotto, tratteggiato: e' il termine di paragone, non il
      // soggetto del grafico.
      if (other) trace(other, '#94a3b8', true);
      trace(points, '#7c83ff', false);
      if (other) {
        context.fillStyle = '#7c83ff'; context.fillText(isMaster ? 'Master' : 'Originale', 48, 16);
        context.fillStyle = '#94a3b8'; context.fillText(isMaster ? 'Originale' : 'Master', 125, 16);
      }
    };
    const render = () => {
      if (!profile) return;
      const nyquist = profile.nyquist_hz;
      status.textContent = `${(profile.sample_rate / 1000).toFixed(1)} kHz · Nyquist ${label(nyquist)}Hz · finestra ${profile.window.seconds} s da ${profile.window.skip_seconds} s · dBFS`;
      bands.innerHTML = '';
      profile.bands.forEach((band, index) => {
        const item = document.createElement('div');
        const name = document.createElement('dt');
        const value = document.createElement('dd');
        name.textContent = `${label(band.from_hz)}–${label(band.to_hz)}Hz`;
        value.textContent = band.dbfs === null ? 'non applicabile' : `${band.dbfs.toFixed(1)} dBFS`;
        // La differenza rispetto al riferimento e' il numero che si guarda: il
        // livello da solo non dice se la lavorazione ha chiuso la banda.
        const peer = reference && reference.bands[index];
        if (peer && peer.dbfs !== null && band.dbfs !== null) {
          const delta = band.dbfs - peer.dbfs;
          const note = document.createElement('small');
          note.textContent = `${delta >= 0 ? '+' : '−'}${Math.abs(delta).toFixed(1)} dB`;
          note.className = delta <= -6 ? 'spectrum-loss' : 'spectrum-even';
          value.append(' ', note);
        }
        item.append(name, value); bands.append(item);
      });
      bands.hidden = false;
      drawSpectrum();
    };
    const refresh = async () => {
      if (pending) return;
      pending = true;
      try {
        if (!profile) profile = await load(panel.dataset.spectrum);
        render();
        if (referenceId) {
          try {
            reference = await load(referenceId);
            render();
          } catch {
            status.textContent += ' · riferimento non misurabile';
          }
        }
      } catch {
        profile = null;
        status.textContent = status.dataset.error;
      } finally { pending = false; }
    };
    whenVisible(panel, () => { if (profile) drawSpectrum(); else refresh(); });
    window.addEventListener('resize', () => { if (canvas?.clientWidth) drawSpectrum(); });
  });

  /* Forma d'onda del master (SIP-0079): la misura dice quanto, il disegno
     dove. Le soglie arrivano dal server, gia' nella scala dell'anteprima; qui
     si disegna e si elencano gli istanti, nient'altro. */
  document.querySelectorAll('[data-peak-panel]').forEach(panel => {
    const canvas = panel.querySelector('[data-peak-canvas]');
    const status = panel.querySelector('[data-peak-status]');
    const ceiling = Number(panel.dataset.ceiling);
    const threshold = Number(panel.dataset.threshold);
    let wave = null, pending = false;
    const clock = seconds => {
      const whole = Math.max(0, Math.floor(seconds));
      return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`;
    };
    // Colonne marcate a meno di un secondo l'una dall'altra sono un istante
    // solo: l'elenco e' al secondo, e due voci uguali di fila non dicono nulla.
    const moments = () => {
      const peaks = wave.data[0];
      const columns = peaks.length / 2;
      const found = [];
      let last = -Infinity;
      for (let index = 0; index < columns; index++) {
        const high = Math.max(Math.abs(peaks[2 * index]), Math.abs(peaks[2 * index + 1]));
        if (high < threshold) continue;
        const seconds = index / columns * wave.duration;
        if (seconds - last > 1) found.push(seconds);
        last = seconds;
      }
      return found;
    };
    const draw = () => {
      if (!canvas || !wave) return;
      const peaks = wave.data[0];
      const columns = peaks.length / 2;
      if (!columns) return;
      const context = canvas.getContext('2d');
      const ratio = window.devicePixelRatio || 1;
      // Stessa regola del profilo di banda: la larghezza la decide il
      // contenitore, gli attributi del canvas sono solo risoluzione.
      canvas.style.width = '100%';
      canvas.style.height = '160px';
      const box = canvas.parentElement;
      const width = Math.max(260, Math.min(canvas.clientWidth || 0, box ? box.clientWidth : Infinity) || 900);
      const height = canvas.clientHeight || 160;
      if (canvas.width !== Math.round(width * ratio)) canvas.width = Math.round(width * ratio);
      if (canvas.height !== Math.round(height * ratio)) canvas.height = Math.round(height * ratio);
      context.setTransform(ratio, 0, 0, ratio, 0, 0);
      context.clearRect(0, 0, width, height);
      context.fillStyle = '#111521'; context.fillRect(0, 0, width, height);
      const left = 6, right = width - 6, axis = 16;
      const middle = (height - axis) / 2;
      const half = middle - 6;
      const y = value => middle - Math.max(-1, Math.min(1, value)) * half;
      const x = column => left + column / columns * (right - left);
      // Righe di riferimento simmetriche: la forma d'onda ha due semionde e
      // un picco negativo conta quanto uno positivo.
      const line = (level, color, dashed) => {
        if (level > 1) return;
        context.strokeStyle = color; context.lineWidth = 1;
        context.setLineDash(dashed ? [5, 4] : []);
        [level, -level].forEach(value => {
          context.beginPath(); context.moveTo(left, y(value)); context.lineTo(right, y(value)); context.stroke();
        });
        context.setLineDash([]);
      };
      const step = Math.max(1, (right - left) / columns);
      for (let index = 0; index < columns; index++) {
        const low = peaks[2 * index], high = peaks[2 * index + 1];
        const marked = Math.max(Math.abs(low), Math.abs(high)) >= threshold;
        context.fillStyle = marked ? '#ef4444' : '#7c83ff';
        const top = y(high), bottom = y(low);
        context.fillRect(x(index), top, step, Math.max(1, bottom - top));
      }
      line(ceiling, '#f59e0b', false);
      line(threshold, '#94a3b8', true);
      context.fillStyle = '#94a3b8'; context.font = '10px system-ui, sans-serif';
      const ticks = Math.min(8, Math.max(2, Math.floor((right - left) / 110)));
      for (let tick = 0; tick <= ticks; tick++) {
        const seconds = tick / ticks * wave.duration;
        const px = left + tick / ticks * (right - left);
        context.fillText(clock(seconds), Math.min(px, right - 26), height - 4);
      }
    };
    const render = () => {
      const found = moments();
      if (!found.length) { status.textContent = panel.dataset.textNone; return; }
      // Pochi istanti si elencano per nome: e' il numero da cercare sulla linea
      // del tempo dell'editor. Molti istanti non sono una lista da correggere:
      // e' il livello di tutto il brano, e va detto come diagnosi. Misurato su
      // un master reale: 57 istanti fra 0:23 e 4:42 di 4:53.
      if (found.length <= 12) {
        status.textContent = panel.dataset.textSome.replace('{times}', found.map(clock).join(', '));
        return;
      }
      status.textContent = panel.dataset.textSpread
        .replace('{count}', found.length)
        .replace('{first}', clock(found[0]))
        .replace('{last}', clock(found[found.length - 1]));
    };
    whenVisible(panel, async () => {
      if (wave) { draw(); return; }
      if (pending) return;
      pending = true;
      try {
        wave = await loadGraph(`/api/catalog/media/${panel.dataset.peakPanel}/waveform`);
        if (!wave?.data?.[0]?.length || !(wave.duration > 0)) throw new Error();
        draw();
        render();
      } catch {
        wave = null;
        status.textContent = status.dataset.error;
      } finally { pending = false; }
    });
    window.addEventListener('resize', () => { if (canvas?.clientWidth) draw(); });
  });
})();
