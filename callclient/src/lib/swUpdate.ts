/**
 * After a deploy, the new service worker takes over open tabs at once (`skipWaiting` + `clients.claim`). An old tab
 * would then ask for files of its own build (the audio worklet, loaded only when a call starts) that are gone, so it
 * reloads when its controller changes. Never during a call: the reload waits until the call ends.
 */
export interface UpdateReloader {
  /** The page's service worker controller changed. */
  controllerChanged(): void
  /** A call started (true) or ended (false). */
  setInCall(inCall: boolean): void
}

/**
 * `hadController`: whether a service worker already controlled the page when it loaded. On a first visit the first
 * worker claims the page; nothing is stale then, so there is nothing to reload.
 */
export function updateReloader(hadController: boolean, reload: () => void): UpdateReloader {
  let pending = false
  let inCall = false
  let done = false

  function maybeReload(): void {
    if (!pending || inCall || done) return
    done = true
    reload()
  }

  let skipFirst = !hadController
  return {
    controllerChanged() {
      if (skipFirst) {
        skipFirst = false
        return
      }
      pending = true
      maybeReload()
    },
    setInCall(value) {
      inCall = value
      maybeReload()
    },
  }
}
