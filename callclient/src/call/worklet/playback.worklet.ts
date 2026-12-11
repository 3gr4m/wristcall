// The agent's voice, on the audio thread: the page posts samples already at the context's rate, the jitter buffer
// (`../jitter`, tested) holds the start of each turn and plays it one render quantum at a time.
import { JitterBuffer, type JitterEvent } from "../jitter"
import type { AudioWorkletScope } from "./scope"

declare const sampleRate: number
declare const registerProcessor: AudioWorkletScope["registerProcessor"]
declare const AudioWorkletProcessor: AudioWorkletScope["AudioWorkletProcessor"]

class PlaybackProcessor extends AudioWorkletProcessor {
  readonly #buffer = new JitterBuffer(sampleRate)

  constructor() {
    super()
    this.port.onmessage = (event: MessageEvent) => {
      const data: unknown = event.data
      if (data instanceof Float32Array) this.#tell(this.#buffer.enqueue(data))
      else if (data === "turnEnded") this.#tell(this.#buffer.turnEnded())
      else if (data === "clear") this.#buffer.clear()
    }
  }

  process(_inputs: Float32Array[][], outputs: Float32Array[][]): boolean {
    const channels = outputs[0]
    if (channels === undefined || channels.length === 0) return true
    this.#tell(this.#buffer.pull(channels[0]!))
    for (let c = 1; c < channels.length; c++) channels[c]!.set(channels[0]!)
    return true
  }

  #tell(event: JitterEvent | null): void {
    if (event !== null) this.port.postMessage(event)
  }
}

registerProcessor("wristcall-playback", PlaybackProcessor)
