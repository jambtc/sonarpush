import { HissChannel } from './antihiss.js'

class AntihissProcessor extends AudioWorkletProcessor {
  constructor() {
    super()
    this.channels = []
    this.enabled = false
    this.port.onmessage = ({ data }) => {
      if (data.reset) this.channels = []
      this.enabled = data.enabled === true
    }
  }

  process(inputs, outputs) {
    const input = inputs[0]
    const output = outputs[0]
    if (!input?.length || !output?.length) return true
    for (let channel = 0; channel < output.length; channel++) {
      this.channels[channel] ||= new HissChannel(sampleRate)
      this.channels[channel].process(input[channel] || input[0], output[channel], this.enabled)
    }
    return true
  }
}

registerProcessor('sonarpush-antihiss', AntihissProcessor)
