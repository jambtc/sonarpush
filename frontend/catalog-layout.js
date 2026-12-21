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
