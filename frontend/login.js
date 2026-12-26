export function initLogin() {
  for (const field of document.querySelectorAll('.login-card input[required]')) {
    const error = document.getElementById(field.dataset.error)
    if (!error) continue
    field.addEventListener('invalid', () => {
      error.hidden = false
      field.setAttribute('aria-invalid', 'true')
      field.setAttribute('aria-describedby', error.id)
    })
    field.addEventListener('input', () => {
      if (!field.validity.valid) return
      error.hidden = true
      field.removeAttribute('aria-invalid')
      field.removeAttribute('aria-describedby')
    })
  }
}
