import { useEffect, useState } from "preact/hooks"

/** Re-renders when a model (anything with `state` and `subscribe`) changes. */
export function useModel<S>(model: { state: S; subscribe(listener: () => void): () => void }): S {
  const [, setTick] = useState(0)
  useEffect(() => model.subscribe(() => setTick((n) => n + 1)), [model])
  return model.state
}
