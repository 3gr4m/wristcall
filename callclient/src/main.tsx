// SPDX-License-Identifier: AGPL-3.0-only
import { render } from "preact"
import { App } from "./App"
import { takePairCode } from "./lib/pairFragment"
import { updateReloader, type UpdateReloader } from "./lib/swUpdate"
import "./styles.css"

// First thing: a pairing code in the address is read and removed from the address bar and the history entry, before
// anything else runs. It is held only in this variable until it is exchanged, and never stored.
const pairCode = takePairCode(location, history)

let updates: UpdateReloader | null = null
if ("serviceWorker" in navigator && import.meta.env.PROD) {
  const reloader = updateReloader(navigator.serviceWorker.controller !== null, () => location.reload())
  navigator.serviceWorker.addEventListener("controllerchange", () => reloader.controllerChanged())
  updates = reloader
}

render(<App initialCode={pairCode} onCallActive={(active) => updates?.setInCall(active)} />, document.getElementById("app")!)

if ("serviceWorker" in navigator && import.meta.env.PROD) {
  addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {})
  })
}
