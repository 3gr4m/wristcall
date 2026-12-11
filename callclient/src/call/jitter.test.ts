import { describe, expect, test } from "vitest"
import { JitterBuffer } from "./jitter"

// A rate of 1000 Hz keeps the numbers readable: 400 ms = 400 samples, 300 ms = 300 samples.
const RATE = 1000

function samples(count: number, value = 1): Float32Array {
  return new Float32Array(count).fill(value)
}

function pull(buffer: JitterBuffer, count: number) {
  const out = new Float32Array(count)
  const event = buffer.pull(out)
  return { out, event }
}

describe("JitterBuffer", () => {
  test("holds the start of a turn until 400 ms are queued", () => {
    const buffer = new JitterBuffer(RATE)
    expect(buffer.enqueue(samples(200))).toBeNull()
    expect(buffer.holding).toBe(true)
    // Silence while holding; nothing is consumed.
    const held = pull(buffer, 128)
    expect(held.out.every((s) => s === 0)).toBe(true)
    expect(buffer.queued).toBe(200)
    expect(buffer.enqueue(samples(200))).toEqual({ kind: "started", waited: 400 })
    expect(buffer.holding).toBe(false)
    const playing = pull(buffer, 128)
    expect(playing.out.every((s) => s === 1)).toBe(true)
    expect(buffer.queued).toBe(272)
  })

  test("a turn shorter than the prebuffer plays when it ends", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(100))
    expect(buffer.turnEnded()).toEqual({ kind: "started", waited: 100 })
    const first = pull(buffer, 128)
    expect(Array.from(first.out.subarray(0, 100)).every((s) => s === 1)).toBe(true)
    expect(Array.from(first.out.subarray(100)).every((s) => s === 0)).toBe(true)
    // Dry after the turn ended: the natural end, not an underrun.
    expect(first.event).toEqual({ kind: "drained" })
  })

  test("running dry in the middle of a turn holds again until 300 ms are queued", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(400))
    expect(pull(buffer, 300).event).toBeNull()
    expect(pull(buffer, 128).event).toEqual({ kind: "underrun", count: 1 })
    expect(buffer.holding).toBe(true)
    expect(buffer.enqueue(samples(299))).toBeNull()
    expect(buffer.enqueue(samples(1))).toEqual({ kind: "started", waited: 300 })
    expect(pull(buffer, 300).event).toEqual({ kind: "underrun", count: 2 })
  })

  test("the next turn after a drained one is held for the full prebuffer again", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(400))
    buffer.turnEnded()
    expect(pull(buffer, 400).event).toEqual({ kind: "drained" })
    expect(buffer.enqueue(samples(300))).toBeNull()
    expect(buffer.holding).toBe(true)
    expect(buffer.enqueue(samples(100))).toEqual({ kind: "started", waited: 400 })
  })

  test("a new turn after an underrun starts with the prebuffer, and its underrun count from one", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(400))
    pull(buffer, 500) // underrun 1
    buffer.turnEnded() // nothing held: the turn is over
    expect(buffer.enqueue(samples(300))).toBeNull() // 300 is not enough for a new turn
    expect(buffer.enqueue(samples(100))).toEqual({ kind: "started", waited: 400 })
    expect(pull(buffer, 500).event).toEqual({ kind: "underrun", count: 1 })
  })

  test("the turn ending while playing lets the queue run out, then drains", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(500))
    pull(buffer, 128)
    expect(buffer.turnEnded()).toBeNull()
    expect(pull(buffer, 300).event).toBeNull()
    expect(pull(buffer, 128).event).toEqual({ kind: "drained" })
    expect(pull(buffer, 128).event).toBeNull()
  })

  test("a turn that ends without audio tells nothing", () => {
    const buffer = new JitterBuffer(RATE)
    expect(buffer.turnEnded()).toBeNull()
    expect(pull(buffer, 128).event).toBeNull()
  })

  test("chunks are read in order across pulls", () => {
    const buffer = new JitterBuffer(RATE, 0.003, 0.001)
    buffer.enqueue(Float32Array.from([1, 2]))
    buffer.enqueue(Float32Array.from([3, 4, 5]))
    expect(Array.from(pull(buffer, 4).out)).toEqual([1, 2, 3, 4])
    expect(Array.from(pull(buffer, 2).out)).toEqual([5, 0])
  })

  test("clear drops everything and holds", () => {
    const buffer = new JitterBuffer(RATE)
    buffer.enqueue(samples(500))
    buffer.clear()
    expect(buffer.queued).toBe(0)
    expect(buffer.holding).toBe(true)
    expect(buffer.enqueue(samples(399))).toBeNull()
  })

  test("an empty chunk changes nothing", () => {
    const buffer = new JitterBuffer(RATE)
    expect(buffer.enqueue(new Float32Array(0))).toBeNull()
    expect(buffer.turnEnded()).toBeNull()
  })
})
