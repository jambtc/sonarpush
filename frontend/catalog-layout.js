export function initCatalogLayout(root, storage = window.localStorage) {
  if (!root) return
  const list = root.querySelector('.track-grid')
  const controls = [...root.querySelectorAll('[data-catalog-layout]')]
  if (!list || !controls.length) return

  function apply(layout) {
    const value = layout === 'list' ? 'list' : 'grid'
    list.dataset.layout = value
    controls.forEach((button) => button.setAttribute(
      'aria-pressed', String(button.dataset.catalogLayout === value),
    ))
    try { storage.setItem('sonarpush:catalog-layout', value) } catch (_) { /* optional */ }
  }

  let initial = 'grid'
  try { initial = storage.getItem('sonarpush:catalog-layout') || initial } catch (_) { /* optional */ }
  apply(initial)
  controls.forEach((button) => button.addEventListener('click', () => apply(button.dataset.catalogLayout)))
}

export function initUploadSurfaces(root = document) {
  root.querySelectorAll('input[type="file"]').forEach((input) => {
    const form = input.closest('form')
    if (!form) return
    form.classList.add('upload-surface')
    ;['dragenter', 'dragover'].forEach((name) => form.addEventListener(name, (event) => {
      event.preventDefault()
      form.classList.add('is-dragging')
    }))
    ;['dragleave', 'drop'].forEach((name) => form.addEventListener(name, (event) => {
      event.preventDefault()
      form.classList.remove('is-dragging')
      if (name === 'drop' && event.dataTransfer?.files.length) {
        input.files = event.dataTransfer.files
        input.dispatchEvent(new Event('change', { bubbles: true }))
      }
    }))
  })
}
