import { describe, expect, it } from 'vitest'
import { FRAME_SIZE, HissChannel } from './antihiss.js'

function process(input, enabled) {
  const channel = new HissChannel(48000)
  const output = new Float32Array(input.length)
  for (let i = 0; i < input.length; i += 128) {
    channel.process(input.subarray(i, i + 128), output.subarray(i, i + 128), enabled)
  }
  return output
}
function rms(values) { return Math.sqrt(values.reduce((sum, value) => sum + value * value, 0) / values.length) }

describe('Streaming antifruscio musicale', () => {
  it('bypasses sample-for-sample with bounded latency while disabled', () => {
    const input = new Float32Array(48000).fill(0.25)
    const output = process(input, false)
    const delay = output.findIndex(value => value !== 0)
    expect(delay).toBeLessThanOrEqual(FRAME_SIZE)
    expect([...output.subarray(delay)]).toEqual([...input.subarray(0, input.length - delay)])
  })

  it('reduces faint broadband noise without cutting silence abruptly', () => {
    let seed = 42
    const input = Float32Array.from({ length: 48000 }, () => {
      seed = (1664525 * seed + 1013904223) >>> 0
      return (seed / 2 ** 32 - 0.5) * 0.001
    })
    const clean = process(input, true).subarray(FRAME_SIZE * 2)
    const ratio = rms(clean) / rms(input.subarray(FRAME_SIZE * 2))
    expect(ratio).toBeGreaterThan(0.4)
    expect(ratio).toBeLessThan(0.7)
    expect([...clean].every(Number.isFinite)).toBe(true)
  })

  it('preserves a strong sustained musical tone', () => {
    const input = Float32Array.from({ length: 48000 }, (_, i) => 0.1 * Math.sin(2 * Math.PI * 440 * i / 48000))
    const output = process(input, true)
    expect(rms(output.subarray(4800)) / rms(input.subarray(4800))).toBeGreaterThan(0.95)
  })
})
