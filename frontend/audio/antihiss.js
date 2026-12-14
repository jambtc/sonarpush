import { processor } from '@audio/denoise-wiener'
import { stftStream } from '@audio/stft'

// Gentle stationary hiss reduction. A fixed floor avoids learning a sustained
// piano note as noise. No speech model, silence gate or source separation.
export const FRAME_SIZE = 1024
const MIN_GAIN = 10 ** (-6 / 20)
const NOISE_POWER = 10 ** (-50 / 10)

class Ring {
  constructor() { this.data = new Float32Array(FRAME_SIZE * 8); this.read = 0; this.length = 0 }
  push(values) {
    if (this.length + values.length > this.data.length) throw new Error('Audio queue overflow')
    for (let i = 0; i < values.length; i++) this.data[(this.read + this.length + i) % this.data.length] = values[i]
    this.length += values.length
  }
  pop() {
    const value = this.data[this.read]
    this.read = (this.read + 1) % this.data.length
    this.length--
    return value
  }
}

export class HissChannel {
  constructor(rate) {
    const options = {
      fs: rate, frameSize: FRAME_SIZE, hopSize: FRAME_SIZE / 4, rule: 'wiener',
      profile: new Float64Array(FRAME_SIZE / 2 + 1).fill(NOISE_POWER * FRAME_SIZE * 3 / 8),
    }
    const reduce = processor(options)
    const before = new Float64Array(FRAME_SIZE / 2 + 1)
    this.stream = stftStream((mag, phase) => {
      before.set(mag)
      const result = reduce(mag, phase)
      for (let k = 0; k < mag.length; k++) {
        result.mag[k] = Math.min(before[k], Math.max(before[k] * MIN_GAIN, result.mag[k]))
      }
      return result
    }, options)
    this.raw = new Ring()
    this.clean = new Ring()
    this.mix = 0
    this.step = 1 / (rate * 0.02)
  }

  process(input, output, enabled) {
    this.raw.push(input)
    this.clean.push(this.stream.write(input))
    for (let i = 0; i < output.length; i++) {
      if (!this.clean.length || !this.raw.length) { output[i] = 0; continue }
      this.mix += Math.max(-this.step, Math.min(this.step, Number(enabled) - this.mix))
      const dry = this.raw.pop()
      const wet = this.clean.pop()
      output[i] = dry + (wet - dry) * this.mix
    }
  }
}
