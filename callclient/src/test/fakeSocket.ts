import type { CallSocket, OpenSocket } from "../call/session"

/** A WebSocket stand-in: records what was sent, and the test drives open, messages and close. */
export class FakeSocket implements CallSocket {
  protocol = ""
  binaryType: BinaryType = "blob"
  onopen: ((event: Event) => void) | null = null
  onmessage: ((event: MessageEvent) => void) | null = null
  onclose: ((event: CloseEvent) => void) | null = null
  onerror: ((event: Event) => void) | null = null
  readonly sent: (string | ArrayBuffer)[] = []
  closedWith: number | null = null

  constructor(
    readonly url: string,
    readonly protocols: string[],
  ) {}

  send(data: string | ArrayBuffer): void {
    if (this.closedWith !== null) throw new Error("closed")
    this.sent.push(data)
  }

  close(code = 1000): void {
    this.closedWith = code
  }

  /** The JSON messages sent, in order. */
  get messages(): Record<string, unknown>[] {
    return this.sent.filter((d): d is string => typeof d === "string").map((d) => JSON.parse(d) as Record<string, unknown>)
  }

  get frames(): ArrayBuffer[] {
    return this.sent.filter((d): d is ArrayBuffer => d instanceof ArrayBuffer)
  }

  open(protocol = "wristcall.v2"): void {
    this.protocol = protocol
    this.onopen?.(new Event("open"))
  }

  receive(data: string | ArrayBuffer | Record<string, unknown>): void {
    const payload = typeof data === "string" || data instanceof ArrayBuffer ? data : JSON.stringify(data)
    this.onmessage?.({ data: payload } as MessageEvent)
  }

  ready(over: Record<string, unknown> = {}): void {
    this.receive({
      type: "session.ready",
      session_id: "s1",
      turn_end: "auto",
      audio_out: { codec: "pcm16", sample_rate: 24000, channels: 1 },
      agent: { slug: "a", display_name: "A", icon: "waveform", color: "blue", call_type: "conversation", turn_end: "auto" },
      ...over,
    })
  }

  serverClose(code: number): void {
    this.onclose?.({ code } as CloseEvent)
  }

  fail(): void {
    this.onerror?.(new Event("error"))
    this.onclose?.({ code: 1006 } as CloseEvent)
  }
}

/** An `OpenSocket` that keeps every socket it made. */
export function fakeSockets(): { open: OpenSocket; sockets: FakeSocket[]; last(): FakeSocket } {
  const sockets: FakeSocket[] = []
  return {
    sockets,
    open: (url, protocols) => {
      const socket = new FakeSocket(url, protocols)
      sockets.push(socket)
      return socket
    },
    last: () => {
      const socket = sockets.at(-1)
      if (socket === undefined) throw new Error("no socket opened")
      return socket
    },
  }
}
