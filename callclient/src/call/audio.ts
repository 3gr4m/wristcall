import { pcm16ToFloat, Resampler } from "./pcm"
import type { JitterEvent } from "./jitter"
import captureUrl from "./worklet/capture.worklet.ts?worker&url"
import playbackUrl from "./worklet/playback.worklet.ts?worker&url"

/** A microphone or a speaker the browser lists (labels come only after the microphone was allowed). */
export interface SoundDevice {
  id: string
  label: string
}

/** The microphone could not be opened: `denied` by the user or the site's settings, else `unavailable`. */
export class MicrophoneError extends Error {
  constructor(readonly kind: "denied" | "unavailable") {
    super(kind === "denied" ? "Microphone blocked." : "Microphone unavailable.")
    this.name = "MicrophoneError"
  }
}

/** The audio of one call, as the call model sees it (the browser's, or a stand-in in a test). */
export interface CallAudio {
  /** False when this browser cannot choose where the sound goes (no `AudioContext.setSinkId`). */
  readonly outputSelectable: boolean
  /** Opens the microphone (`input`: a device id, null for the default) and starts the frames. */
  start(input: string | null, onFrame: (frame: ArrayBuffer) => void): Promise<void>
  /** The rate of the agent's voice (`session.ready`'s `audio_out`). */
  setVoiceRate(rate: number): void
  /** PCM16 of the agent. */
  play(bytes: ArrayBuffer): void
  /** The agent's turn ended: what is held plays now. */
  turnEnded(): void
  setMuted(muted: boolean): void
  setInput(id: string | null): Promise<void>
  setOutput(id: string | null): Promise<void>
  devices(): Promise<{ inputs: SoundDevice[]; outputs: SoundDevice[] }>
  /** Stops everything (microphone, playback, wake lock). */
  stop(): void
}

/** Made in the tap that starts the call: the audio context must be created and resumed there (autoplay policy). */
export type AudioFactory = () => CallAudio

type SinkContext = AudioContext & { setSinkId?: (id: string) => Promise<void> }

/** True when this browser can make calls: Web Audio worklets, the microphone (a secure context) and WebSockets. */
export function browserCanCall(): boolean {
  return (
    typeof AudioContext !== "undefined" &&
    typeof AudioWorkletNode !== "undefined" &&
    typeof WebSocket !== "undefined" &&
    typeof navigator !== "undefined" &&
    typeof navigator.mediaDevices?.getUserMedia === "function"
  )
}

function constraints(input: string | null): MediaStreamConstraints {
  const audio: MediaTrackConstraints = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
  if (input !== null) audio.deviceId = { exact: input }
  return { audio, video: false }
}

async function openMicrophone(input: string | null): Promise<MediaStream> {
  try {
    return await navigator.mediaDevices.getUserMedia(constraints(input))
  } catch (error) {
    const name = error instanceof Error ? error.name : ""
    if (name === "NotAllowedError" || name === "SecurityError") throw new MicrophoneError("denied")
    // A remembered microphone that is gone: the default one.
    if (input !== null && (name === "OverconstrainedError" || name === "NotFoundError")) return openMicrophone(null)
    throw new MicrophoneError("unavailable")
  }
}

/**
 * A call's audio in the browser: one `AudioContext` at its own rate, the microphone through the capture worklet (16 kHz
 * PCM16 frames), the agent's voice resampled here and played by the playback worklet (its jitter buffer). The screen
 * stays on (Screen Wake Lock) while the call runs, where the browser has it.
 */
export class BrowserCallAudio implements CallAudio {
  readonly #context: SinkContext
  #stream: MediaStream | null = null
  #source: MediaStreamAudioSourceNode | null = null
  #capture: AudioWorkletNode | null = null
  #playback: AudioWorkletNode | null = null
  #silent: GainNode | null = null
  #resampler: Resampler
  #wakeLock: WakeLockSentinel | null = null
  #stopped = false
  readonly #onVisible = () => {
    if (document.visibilityState === "visible") void this.#keepAwake()
  }

  constructor() {
    this.#context = new AudioContext({ latencyHint: "interactive" })
    // In the tap's own task: the browser lets a page start sound only from a user gesture.
    void this.#context.resume().catch(() => {})
    // Safari 16.4 and later: the session of a call (the microphone and the voice together).
    const session = (navigator as Navigator & { audioSession?: { type: string } }).audioSession
    if (session !== undefined) session.type = "play-and-record"
    this.#resampler = new Resampler(24_000, this.#context.sampleRate)
  }

  get outputSelectable(): boolean {
    return typeof this.#context.setSinkId === "function"
  }

  async start(input: string | null, onFrame: (frame: ArrayBuffer) => void): Promise<void> {
    const context = this.#context
    await Promise.all([context.audioWorklet.addModule(captureUrl), context.audioWorklet.addModule(playbackUrl)])
    const stream = await openMicrophone(input)
    if (this.#stopped) {
      for (const track of stream.getTracks()) track.stop()
      return
    }
    this.#stream = stream
    // The capture worklet is pulled through a silent gain, so it runs without sending the microphone to the speaker.
    this.#silent = new GainNode(context, { gain: 0 })
    this.#silent.connect(context.destination)
    this.#capture = new AudioWorkletNode(context, "wristcall-capture", { numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1] })
    this.#capture.port.onmessage = (event: MessageEvent) => {
      if (event.data instanceof ArrayBuffer) onFrame(event.data)
    }
    this.#capture.connect(this.#silent)
    this.#source = context.createMediaStreamSource(stream)
    this.#source.connect(this.#capture)
    this.#playback = new AudioWorkletNode(context, "wristcall-playback", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] })
    this.#playback.port.onmessage = (event: MessageEvent<JitterEvent>) => {
      if (event.data?.kind === "underrun") console.debug(`call: playback ran dry (${event.data.count})`)
    }
    this.#playback.connect(context.destination)
    if (context.state !== "running") await context.resume().catch(() => {})
    void this.#keepAwake()
    document.addEventListener("visibilitychange", this.#onVisible)
  }

  setVoiceRate(rate: number): void {
    if (rate !== this.#resampler.fromRate) this.#resampler = new Resampler(rate, this.#context.sampleRate)
  }

  play(bytes: ArrayBuffer): void {
    const samples = this.#resampler.push(pcm16ToFloat(bytes))
    if (samples.length > 0) this.#playback?.port.postMessage(samples, [samples.buffer])
  }

  turnEnded(): void {
    this.#playback?.port.postMessage("turnEnded")
  }

  setMuted(muted: boolean): void {
    this.#capture?.port.postMessage({ muted })
    for (const track of this.#stream?.getAudioTracks() ?? []) track.enabled = !muted
  }

  async setInput(id: string | null): Promise<void> {
    if (this.#capture === null || this.#stopped) return
    const stream = await openMicrophone(id)
    if (this.#stopped || this.#capture === null) {
      for (const track of stream.getTracks()) track.stop()
      return
    }
    this.#source?.disconnect()
    for (const track of this.#stream?.getTracks() ?? []) track.stop()
    this.#stream = stream
    this.#source = this.#context.createMediaStreamSource(stream)
    this.#source.connect(this.#capture)
  }

  async setOutput(id: string | null): Promise<void> {
    if (typeof this.#context.setSinkId !== "function") return
    await this.#context.setSinkId(id ?? "")
  }

  async devices(): Promise<{ inputs: SoundDevice[]; outputs: SoundDevice[] }> {
    const all = await navigator.mediaDevices.enumerateDevices().catch(() => [] as MediaDeviceInfo[])
    // "default" and "communications" (Chrome) stand for a device listed again by its own id.
    const listed = (kind: MediaDeviceKind) =>
      all
        .filter((device) => device.kind === kind && device.deviceId !== "" && device.deviceId !== "default" && device.deviceId !== "communications")
        .map((device, index) => ({ id: device.deviceId, label: device.label || `${kind === "audioinput" ? "Microphone" : "Speaker"} ${index + 1}` }))
    return { inputs: listed("audioinput"), outputs: this.outputSelectable ? listed("audiooutput") : [] }
  }

  stop(): void {
    if (this.#stopped) return
    this.#stopped = true
    document.removeEventListener("visibilitychange", this.#onVisible)
    for (const track of this.#stream?.getTracks() ?? []) track.stop()
    this.#playback?.port.postMessage("clear")
    this.#source?.disconnect()
    this.#capture?.disconnect()
    this.#playback?.disconnect()
    void this.#context.close().catch(() => {})
    void this.#wakeLock?.release().catch(() => {})
    this.#wakeLock = null
  }

  async #keepAwake(): Promise<void> {
    if (this.#stopped || !("wakeLock" in navigator) || (this.#wakeLock !== null && !this.#wakeLock.released)) return
    try {
      this.#wakeLock = await navigator.wakeLock.request("screen")
      if (this.#stopped) void this.#wakeLock.release().catch(() => {})
    } catch {
      // Refused (battery saver, a hidden page): the call goes on.
    }
  }
}

export const browserAudio: AudioFactory = () => new BrowserCallAudio()
