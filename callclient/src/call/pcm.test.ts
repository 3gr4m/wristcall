import { describe, expect, test } from "vitest"
import { FRAME_BYTES, FrameEncoder, floatToPcm16, lowPass, pcm16ToFloat, Resampler, toInt16 } from "./pcm"

function sine(rate: number, hz: number, seconds: number): Float32Array {
  const out = new Float32Array(Math.round(rate * seconds))
  for (let i = 0; i < out.length; i++) out[i] = 0.5 * Math.sin((2 * Math.PI * hz * i) / rate)
  return out
}

function rms(samples: Float32Array): number {
  let sum = 0
  for (const s of samples) sum += s * s
  return Math.sqrt(sum / samples.length)
}

/** Feeds `input` in blocks of `size` and joins the output. */
function blocks(resampler: Resampler, input: Float32Array, size: number): Float32Array {
  const parts: number[] = []
  for (let i = 0; i < input.length; i += size) parts.push(...resampler.push(input.subarray(i, i + size)))
  return Float32Array.from(parts)
}

describe("pcm16", () => {
  test("toInt16 clips and rounds both ends", () => {
    expect(toInt16(0)).toBe(0)
    expect(toInt16(1)).toBe(32767)
    expect(toInt16(-1)).toBe(-32768)
    expect(toInt16(2)).toBe(32767)
    expect(toInt16(-3)).toBe(-32768)
    expect(toInt16(Number.NaN)).toBe(0)
  })

  test("little endian round trip; an odd trailing byte is ignored", () => {
    const bytes = floatToPcm16(Float32Array.from([0, 0.5, -0.5, 1, -1]))
    const view = new DataView(bytes)
    expect(bytes.byteLength).toBe(10)
    expect(view.getInt16(2, true)).toBe(16384) // 0.5 * 32767 rounded
    expect(new Uint8Array(bytes)[2]).toBe(0x00) // low byte first
    expect(new Uint8Array(bytes)[3]).toBe(0x40)
    const back = pcm16ToFloat(new Uint8Array([...new Uint8Array(bytes), 0x7f]))
    expect(back.length).toBe(5)
    expect(back[1]).toBeCloseTo(0.5, 3)
    expect(back[4]).toBe(-1)
  })

  test("pcm16ToFloat reads a view into a larger buffer at its offset", () => {
    const buffer = new Uint8Array([0xff, 0xff, 0x00, 0x40, 0xee])
    expect(Array.from(pcm16ToFloat(buffer.subarray(2, 4)))).toEqual([0.5])
  })
})

describe("FrameEncoder", () => {
  test("cuts 20 ms frames of 640 bytes and keeps the rest for the next push", () => {
    const encoder = new FrameEncoder()
    expect(encoder.push(new Float32Array(300))).toEqual([])
    const frames = encoder.push(new Float32Array(400).fill(0.25))
    expect(frames).toHaveLength(2)
    for (const frame of frames) expect(frame.byteLength).toBe(FRAME_BYTES)
    // The first frame holds the 300 zeros, then 20 samples of the second push.
    const first = new DataView(frames[0]!)
    expect(first.getInt16(299 * 2, true)).toBe(0)
    expect(first.getInt16(300 * 2, true)).toBe(toInt16(0.25))
    // 700 samples in: two frames out, 60 waiting.
    expect(encoder.push(new Float32Array(259))).toEqual([])
    expect(encoder.push(new Float32Array(1))).toHaveLength(1)
  })

  test("reset drops a partial frame", () => {
    const encoder = new FrameEncoder()
    encoder.push(new Float32Array(319))
    encoder.reset()
    expect(encoder.push(new Float32Array(319))).toEqual([])
    expect(encoder.push(new Float32Array(1))).toHaveLength(1)
  })

  test("each frame is its own buffer (it can be transferred)", () => {
    const frames = new FrameEncoder().push(new Float32Array(640))
    expect(frames[0]).not.toBe(frames[1])
  })
})

describe("Resampler", () => {
  test("48 kHz to 16 kHz: a third of the samples, the voice band kept, above 8 kHz filtered out", () => {
    const voice = new Resampler(48_000, 16_000).push(sine(48_000, 1_000, 1))
    expect(Math.abs(voice.length - 16_000)).toBeLessThanOrEqual(1)
    expect(rms(voice.subarray(100))).toBeCloseTo(0.5 / Math.SQRT2, 1)
    // 12 kHz would fold back to 4 kHz without the filter.
    const high = new Resampler(48_000, 16_000).push(sine(48_000, 12_000, 1))
    expect(rms(high.subarray(100))).toBeLessThan(0.02)
  })

  test("44.1 kHz to 16 kHz and 24 kHz to 48 kHz keep the rate ratio", () => {
    expect(Math.abs(new Resampler(44_100, 16_000).push(new Float32Array(44_100)).length - 16_000)).toBeLessThanOrEqual(1)
    expect(Math.abs(new Resampler(24_000, 48_000).push(new Float32Array(24_000)).length - 48_000)).toBeLessThanOrEqual(2)
  })

  test("blocks of any size give the same output as one block", () => {
    for (const [from, to] of [
      [48_000, 16_000],
      [44_100, 16_000],
      [24_000, 48_000],
      [24_000, 44_100],
    ] as const) {
      const input = sine(from, 440, 0.1)
      const whole = new Resampler(from, to).push(input)
      const split = blocks(new Resampler(from, to), input, 128)
      expect(split.length, `${from}->${to}`).toBe(whole.length)
      for (let i = 0; i < whole.length; i++) expect(split[i]).toBeCloseTo(whole[i]!, 5)
    }
  })

  test("upsampling interpolates between samples", () => {
    const out = new Resampler(24_000, 48_000).push(Float32Array.from([0, 1, 0, -1]))
    expect(Array.from(out)).toEqual([0, 0.5, 1, 0.5, 0, -0.5, -1])
  })

  test("an empty block gives nothing and changes nothing", () => {
    const resampler = new Resampler(24_000, 48_000)
    expect(resampler.push(new Float32Array(0)).length).toBe(0)
    expect(Array.from(resampler.push(Float32Array.from([1, 1])))).toEqual([1, 1, 1])
  })

  test("refuses a rate of zero", () => {
    expect(() => new Resampler(0, 16_000)).toThrow()
  })

  test("lowPass has unity gain", () => {
    expect(lowPass(0.15, 31).reduce((a, b) => a + b, 0)).toBeCloseTo(1, 6)
  })
})
