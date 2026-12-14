import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import TrackActions from './TrackActions.vue'

describe('TrackActions', () => {
  afterEach(() => {
    document.body.innerHTML = ''
    vi.restoreAllMocks()
  })

  it('creates a track and sends CSRF header', async () => {
    HTMLDialogElement.prototype.showModal = vi.fn()
    const trigger = document.createElement('button')
    trigger.dataset.newTrack = ''
    document.body.append(trigger)
    const fetchMock = vi.spyOn(window, 'fetch').mockResolvedValue({
      ok: true,
      json: async () => ({ id: 42 }),
    })
    const navigate = vi.fn()
    window.addEventListener('sonarpush:navigate', navigate, { once: true })

    const wrapper = mount(TrackActions, { props: { csrf: 'token' }, attachTo: document.body })
    trigger.click()
    await wrapper.get('input').setValue('Nuovo suono')
    await wrapper.get('form').trigger('submit')

    expect(fetchMock).toHaveBeenCalledWith('/api/tracks', expect.objectContaining({
      headers: expect.objectContaining({ 'X-CSRF-Token': 'token' }),
      body: JSON.stringify({ title: 'Nuovo suono' }),
    }))
    expect(navigate).toHaveBeenCalled()
    expect(navigate.mock.calls[0][0].detail).toBe('/brani/42')
  })

  it('shows irreversible deletion from a concluded track action', async () => {
    HTMLDialogElement.prototype.showModal = vi.fn()
    const trigger = document.createElement('button')
    trigger.dataset.deleteTrack = '9'
    trigger.dataset.trackTitle = 'Good Morning'
    trigger.dataset.updatedAt = '2026-09-23T10:00:00Z'
    document.body.append(trigger)

    const wrapper = mount(TrackActions, { props: { csrf: 'token' }, attachTo: document.body })
    trigger.click()
    await wrapper.vm.$nextTick()

    expect(wrapper.text()).toContain('Elimina brano')
    expect(wrapper.text()).toContain('Elimina definitivamente')
    expect(wrapper.text()).toContain('documenti, audio, immagini, video')
  })
})
