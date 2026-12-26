import { expect, test } from 'vitest'
import { initLogin } from './login.js'
import template from '../app/templates/login.html?raw'

test('login links inline errors to invalid fields and clears each after correction', () => {
  document.body.innerHTML = template
  initLogin()
  const form = document.querySelector('.login-card form')
  const { email, password } = form.elements
  expect(email.autofocus).toBe(false)
  expect(email.hasAttribute('aria-describedby')).toBe(false)
  form.requestSubmit()
  for (const field of [email, password]) {
    expect(field.getAttribute('aria-invalid')).toBe('true')
    expect(field.getAttribute('aria-describedby')).toBe(field.name + '-error')
    expect(document.getElementById(field.dataset.error).hidden).toBe(false)
  }
  email.value = 'invalid'
  email.dispatchEvent(new Event('input'))
  expect(document.getElementById('email-error').hidden).toBe(false)
  email.value = 'test@example.org'
  email.dispatchEvent(new Event('input'))
  expect(email.hasAttribute('aria-describedby')).toBe(false)
  expect(document.getElementById('email-error').hidden).toBe(true)
  expect(form.checkValidity()).toBe(false)
  password.value = 'example'
  password.dispatchEvent(new Event('input'))
  expect(password.hasAttribute('aria-invalid')).toBe(false)
  expect(form.checkValidity()).toBe(true)
})
