import { mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import CommandPalette from './CommandPalette.vue'

describe('CommandPalette', () => {
  beforeEach(() => {
    HTMLDialogElement.prototype.showModal = vi.fn()
    HTMLDialogElement.prototype.close = vi.fn()
  })

  it('opens with Ctrl+K and filters actions', async () => {
    const wrapper = mount(CommandPalette, { attachTo: document.body })
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true }))
    expect(HTMLDialogElement.prototype.showModal).toHaveBeenCalled()
    await wrapper.find('input').setValue('arch')
    expect(wrapper.text()).toContain('Archivio')
    expect(wrapper.text()).not.toContain('Nuovo brano')
    wrapper.unmount()
  })

  it('does not offer the removed working-flow route', () => {
    const wrapper = mount(CommandPalette)
    expect(wrapper.text()).not.toContain('Lavorazione')
    expect(wrapper.html()).not.toContain('/lavorazione')
  })
})
