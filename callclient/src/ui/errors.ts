import { ApiError, NetworkError } from "../api/client"

/** A line for the person for a failed request. */
export function requestErrorText(error: unknown): string {
  if (error instanceof NetworkError) return "Can't reach the server. Check the connection and try again."
  if (error instanceof ApiError) {
    switch (error.code) {
      case "unauthorized":
        return "The server no longer accepts this browser."
      case "forbidden":
        return "The server does not allow this (it needs an admin token, and agents from the server's configuration are read-only)."
      case "not_found":
        return "That agent was not found."
      case "rate_limited":
        return error.retryAfter !== null ? `Too many attempts. Try again in ${error.retryAfter} seconds.` : "Too many attempts. Try again in a moment."
      case "invalid":
        return error.message !== "" ? `The server refused it: ${error.message}` : "The server refused it as invalid."
    }
    if (error.status === 413) return "That agent is too large for the server."
    return `The server answered ${error.status}${error.message !== "" ? `: ${error.message}` : ""}.`
  }
  return error instanceof Error ? error.message : "Something went wrong."
}

export function isUnauthorized(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}
