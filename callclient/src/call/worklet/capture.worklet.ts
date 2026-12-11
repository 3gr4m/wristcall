// The microphone side of a call, on the audio thread: mixes the input down to mono, resamples it to 16 kHz and posts
// 20 ms PCM16 frames (640 bytes) to the page, which sends them on the socket. The logic is in `../pcm` (tested).
import { FrameEncoder, Resampler, SEND_RATE } from "../pcm"
import type { AudioWorkletScope } from "./scope"

declare const sampleRate: number
declare const registerProcessor: AudioWorkletScope["registerProcessor"]
declare const AudioWorkletProcessor: AudioWorkletScope["AudioWorkletProcessor"]

class CaptureProcessor extends AudioWorkletProcessor {
  readonly #resampler = new Resampler(sampleRate, SEND_RATE)
  readonly #encoder = new FrameEncoder()
  #muted = false

  constructor() {
    super()
    this.port.onmessage = (event: MessageEvent) => {
      const data = event.data as { muted?: unknown } | null
      if (typeof data?.muted !== "boolean") return
      this.#muted = data.muted
      // The next turn starts with a fresh frame.
      if (data.muted) this.#encoder.reset()
    }
  }

  process(inputs: Float32Array[][]): boolean {
    const channels = inputs[0]
    if (channels === undefined || channels.length === 0 || this.#muted) return true
    const length = channels[0]!.length
    const mono = new Float32Array(length)
    for (const channel of channels) for (let i = 0; i < length; i++) mono[i]! += channel[i]! / channels.length
    for (const frame of this.#encoder.push(this.#resampler.push(mono))) this.port.postMessage(frame, [frame])
    return true
  }
}

registerProcessor("wristcall-capture", CaptureProcessor)
