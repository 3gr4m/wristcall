// The jitter buffer of the agent's voice, the same rules as the watch's `PlaybackBuffer`: the start of each agent turn is
// held until 400 ms are queued (or the turn ends, however short it is); running dry in the middle of a turn holds again
// until 300 ms are queued. Running dry after the turn ended is the natural end of the answer, not an underrun. Pure
// code over sample counts: the playback worklet pulls from it once per render quantum.

export type JitterEvent =
  /** The held start (or the rest after an underrun) began to play, after `waited` samples were held. */
  | { kind: "started"; waited: number }
  /** Ran dry in the middle of a turn: holding until the rebuffer target. `count` is this turn's number. */
  | { kind: "underrun"; count: number }
  /** Everything of the ended turn was played. */
  | { kind: "drained" }

export const PREBUFFER_S = 0.4
export const REBUFFER_S = 0.3

export class JitterBuffer {
  readonly #prebuffer: number
  readonly #rebuffer: number
  #chunks: Float32Array[] = []
  /** Read position in the first chunk. */
  #offset = 0
  #queued = 0
  #holding = true
  #target: number
  #turnOver = false
  /** True while there is something of the current turn not yet played (so running dry means something). */
  #playing = false
  #underruns = 0

  constructor(rate: number, prebufferS = PREBUFFER_S, rebufferS = REBUFFER_S) {
    this.#prebuffer = Math.round(rate * prebufferS)
    this.#rebuffer = Math.round(rate * rebufferS)
    this.#target = this.#prebuffer
  }

  /** Samples waiting to be played. */
  get queued(): number {
    return this.#queued
  }

  /** True while output is held back (the start of a turn, or after an underrun). */
  get holding(): boolean {
    return this.#holding
  }

  /** Audio of the agent. A turn that was over starts a new one (held until the prebuffer target). */
  enqueue(samples: Float32Array): JitterEvent | null {
    if (samples.length === 0) return null
    if (this.#turnOver) {
      this.#turnOver = false
      this.#holding = true
      this.#target = this.#prebuffer
      this.#underruns = 0
    }
    this.#chunks.push(samples)
    this.#queued += samples.length
    this.#playing = true
    return this.#release()
  }

  /** The agent's turn ended: whatever is held plays now, however short. */
  turnEnded(): JitterEvent | null {
    this.#turnOver = true
    if (!this.#holding) return null
    this.#holding = false
    if (this.#queued > 0) return { kind: "started", waited: this.#queued }
    return this.#playing ? this.#drain() : null
  }

  /** Fills `out` with what plays next: silence while holding or dry. */
  pull(out: Float32Array): JitterEvent | null {
    if (this.#holding) {
      out.fill(0)
      return null
    }
    let written = 0
    while (written < out.length && this.#chunks.length > 0) {
      const chunk = this.#chunks[0]!
      const take = Math.min(out.length - written, chunk.length - this.#offset)
      out.set(chunk.subarray(this.#offset, this.#offset + take), written)
      written += take
      this.#offset += take
      this.#queued -= take
      if (this.#offset === chunk.length) {
        this.#chunks.shift()
        this.#offset = 0
      }
    }
    if (written < out.length) out.fill(0, written)
    if (this.#queued > 0 || !this.#playing) return null
    if (this.#turnOver) return this.#drain()
    this.#underruns += 1
    this.#holding = true
    this.#target = this.#rebuffer
    return { kind: "underrun", count: this.#underruns }
  }

  /** Drops everything queued (the call ended); the next audio starts a new turn. */
  clear(): void {
    this.#chunks = []
    this.#offset = 0
    this.#queued = 0
    this.#holding = true
    this.#target = this.#prebuffer
    this.#turnOver = false
    this.#playing = false
    this.#underruns = 0
  }

  #release(): JitterEvent | null {
    if (!this.#holding || this.#queued < this.#target) return null
    this.#holding = false
    return { kind: "started", waited: this.#queued }
  }

  #drain(): JitterEvent {
    this.#playing = false
    this.#holding = true
    this.#target = this.#prebuffer
    return { kind: "drained" }
  }
}
