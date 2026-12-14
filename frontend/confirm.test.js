import { readFileSync } from 'node:fs'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const source = readFileSync('app/static/confirm.js', 'utf8')
let dialog, input, button
beforeEach(() => {
  document.body.innerHTML = '<dialog id="confirm-dialog"><p id="confirm-dialog-message"></p><label id="confirm-dialog-field" hidden><span id="confirm-dialog-label"></span><input id="confirm-dialog-input"></label><button value="confirm">Conferma</button></dialog>'
  dialog = document.querySelector('dialog')
  input = document.querySelector('input')
  button = document.querySelector('button')
  dialog.showModal = vi.fn()
  new Function(source)()
})
function close(value) {
  dialog.returnValue = value
  dialog.dispatchEvent(new Event('close'))
}
function type(value) {
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

describe('typed archive deletion confirmation', () => {
  it('requires exact ELIMINA before enabling confirmation', async () => {
    const pending = window.sonarpushConfirm('Eliminazione definitiva', { requiredText: 'ELIMINA' })
    expect(button.disabled).toBe(true)
    expect(button.classList.contains('disabled')).toBe(true)
    for (const value of ['elimina', 'ELIMINA ', '']) {
      type(value)
      expect(button.disabled).toBe(true)
    }
    type('ELIMINA')
    expect(button.disabled).toBe(false)
    close('confirm')
    expect(await pending).toBe(true)
    expect(input.value).toBe('')
  })
  it('does not accept a forced close without matching text', async () => {
    const pending = window.sonarpushConfirm('Elimina', { requiredText: 'ELIMINA' })
    close('confirm')
    expect(await pending).toBe(false)
  })
  it('cancel and later ordinary confirmation keep previous behavior', async () => {
    const pending = window.sonarpushConfirm('Elimina', { requiredText: 'ELIMINA' })
    type('ELIMINA')
    close('cancel')
    expect(await pending).toBe(false)
    const ordinary = window.sonarpushConfirm('Continua')
    expect(document.querySelector('label').hidden).toBe(true)
    expect(button.disabled).toBe(false)
    close('confirm')
    expect(await ordinary).toBe(true)
  })
  it('fallback also requires typed confirmation', async () => {
    dialog.showModal = undefined
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue('no')
    expect(await window.sonarpushConfirm('Elimina', { requiredText: 'ELIMINA' })).toBe(false)
    prompt.mockReturnValue('ELIMINA')
    expect(await window.sonarpushConfirm('Elimina', { requiredText: 'ELIMINA' })).toBe(true)
    prompt.mockRestore()
  })
})
