// The few names of the AudioWorklet global scope the worklets use (TypeScript's DOM library does not have them).

export interface AudioWorkletProcessorLike {
  readonly port: MessagePort
  process(inputs: Float32Array[][], outputs: Float32Array[][], parameters: Record<string, Float32Array>): boolean
}

export interface AudioWorkletScope {
  AudioWorkletProcessor: { new (): { readonly port: MessagePort } }
  registerProcessor(name: string, processor: new () => AudioWorkletProcessorLike): void
}
