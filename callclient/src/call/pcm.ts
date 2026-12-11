// Audio sample helpers of a call (protocol v2, audio): up, PCM16 little endian mono at 16 kHz in 20 ms
// frames (640 bytes); down, PCM16 little endian mono at the `audio_out` rate. Pure code: the worklets and the tests use
// it, nothing here touches the Web Audio API.

/** The rate of the audio the call sends up. */
export const SEND_RATE = 16_000
/** 20 ms at 16 kHz: 320 samples, 640 bytes. */
export const FRAME_SAMPLES = 320
export const FRAME_BYTES = FRAME_SAMPLES * 2

/** One float sample (-1…1, clipped) as a signed 16 bit integer. */
export function toInt16(sample: number): number {
  const clipped = Math.max(-1, Math.min(1, Number.isFinite(sample) ? sample : 0))
  return clipped < 0 ? Math.round(clipped * 0x8000) : Math.round(clipped * 0x7fff)
}

/** PCM16 little endian bytes as float samples. A trailing odd byte is ignored. */
export function pcm16ToFloat(bytes: ArrayBuffer | Uint8Array): Float32Array {
  const view = bytes instanceof Uint8Array ? new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength) : new DataView(bytes)
  const count = Math.floor(view.byteLength / 2)
  const out = new Float32Array(count)
  for (let i = 0; i < count; i++) out[i] = view.getInt16(i * 2, true) / 0x8000
  return out
}

/** Float samples as PCM16 little endian bytes. */
export function floatToPcm16(samples: Float32Array): ArrayBuffer {
  const buffer = new ArrayBuffer(samples.length * 2)
  const view = new DataView(buffer)
  for (let i = 0; i < samples.length; i++) view.setInt16(i * 2, toInt16(samples[i]!), true)
  return buffer
}

/**
 * A streaming resampler: linear interpolation between input samples, after a low-pass filter when it goes down (48 kHz
 * to 16 kHz, say), so the voice does not alias. Keeps its position and the last samples between calls, so blocks of any
 * size (the worklet's 128 samples) give the same output as one long block.
 */
export class Resampler {
  readonly #step: number
  readonly #taps: Float32Array | null
  /** The last `taps.length - 1` input samples, for the filter of the next block. */
  #history: Float32Array
  /** The previous filtered sample (index -1 of the next block), for the interpolation. */
  #previous = 0
  /** Where the next output sample falls, in input samples from the start of the next block (may be negative: before it). */
  #position = 0

  constructor(
    readonly fromRate: number,
    readonly toRate: number,
  ) {
    if (!(fromRate > 0) || !(toRate > 0)) throw new Error("Invalid sample rate.")
    this.#step = fromRate / toRate
    this.#taps = fromRate > toRate ? lowPass(0.45 * (toRate / fromRate), 31) : null
    this.#history = new Float32Array(this.#taps === null ? 0 : this.#taps.length - 1)
  }

  /** The output samples this block gives (some input stays for the next block). */
  push(input: Float32Array): Float32Array {
    const filtered = this.#filter(input)
    const out: number[] = []
    let position = this.#position
    for (;;) {
      const index = Math.floor(position)
      const fraction = position - index
      // The sample after `index` is needed unless the output falls right on `index`.
      if (index >= filtered.length || (index === filtered.length - 1 && fraction > 0)) break
      const left = index < 0 ? this.#previous : filtered[index]!
      const right = fraction === 0 ? left : filtered[index + 1]!
      out.push(left + (right - left) * fraction)
      position += this.#step
    }
    if (filtered.length > 0) this.#previous = filtered[filtered.length - 1]!
    this.#position = position - filtered.length
    return Float32Array.from(out)
  }

  #filter(input: Float32Array): Float32Array {
    const taps = this.#taps
    if (taps === null) return input
    const keep = this.#history.length
    const joined = new Float32Array(keep + input.length)
    joined.set(this.#history)
    joined.set(input, keep)
    const out = new Float32Array(input.length)
    for (let i = 0; i < input.length; i++) {
      let sum = 0
      for (let t = 0; t < taps.length; t++) sum += taps[t]! * joined[i + t]!
      out[i] = sum
    }
    this.#history = joined.slice(joined.length - keep)
    return out
  }
}

/** A windowed sinc low-pass of `count` taps (odd), `cutoff` as a fraction of the sample rate (below 0.5), gain 1. */
export function lowPass(cutoff: number, count: number): Float32Array {
  const taps = new Float32Array(count)
  const middle = (count - 1) / 2
  let sum = 0
  for (let i = 0; i < count; i++) {
    const x = i - middle
    const sinc = x === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * x) / (Math.PI * x)
    const window = 0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (count - 1)) // Hamming
    taps[i] = sinc * window
    sum += taps[i]!
  }
  for (let i = 0; i < count; i++) taps[i]! /= sum
  return taps
}

/** Cuts 16 kHz samples into 20 ms PCM16 frames of 640 bytes; what is short of a frame waits for the next samples. */
export class FrameEncoder {
  readonly #pending = new Int16Array(FRAME_SAMPLES)
  #filled = 0

  /** The whole frames these samples complete, each its own buffer (so it can be transferred). */
  push(samples: Float32Array): ArrayBuffer[] {
    const frames: ArrayBuffer[] = []
    for (let i = 0; i < samples.length; i++) {
      this.#pending[this.#filled++] = toInt16(samples[i]!)
      if (this.#filled === FRAME_SAMPLES) {
        frames.push(littleEndian(this.#pending))
        this.#filled = 0
      }
    }
    return frames
  }

  /** Drops a partial frame (after a mute, the next frame starts fresh). */
  reset(): void {
    this.#filled = 0
  }
}

function littleEndian(samples: Int16Array): ArrayBuffer {
  const buffer = new ArrayBuffer(samples.length * 2)
  const view = new DataView(buffer)
  for (let i = 0; i < samples.length; i++) view.setInt16(i * 2, samples[i]!, true)
  return buffer
}
