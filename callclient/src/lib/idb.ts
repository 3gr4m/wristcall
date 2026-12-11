/** A tiny key-value store over IndexedDB. It holds the token, the local agents and the warnings already accepted. */

const DB_NAME = "wristcall-callclient"
const STORE = "kv"

function open(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB_NAME, 1)
    request.onupgradeneeded = () => request.result.createObjectStore(STORE)
    request.onsuccess = () => resolve(request.result)
    request.onerror = () => reject(request.error ?? new Error("IndexedDB is unavailable."))
  })
}

async function run<T>(mode: IDBTransactionMode, action: (store: IDBObjectStore) => IDBRequest<T>): Promise<T> {
  const db = await open()
  try {
    return await new Promise<T>((resolve, reject) => {
      const transaction = db.transaction(STORE, mode)
      const request = action(transaction.objectStore(STORE))
      transaction.oncomplete = () => resolve(request.result)
      transaction.onerror = () => reject(transaction.error ?? new Error("IndexedDB failed."))
      transaction.onabort = () => reject(transaction.error ?? new Error("IndexedDB failed."))
    })
  } finally {
    db.close()
  }
}

export async function kvGet<T>(key: string): Promise<T | undefined> {
  return (await run("readonly", (store) => store.get(key))) as T | undefined
}

export async function kvSet(key: string, value: unknown): Promise<void> {
  await run("readwrite", (store) => store.put(value, key))
}

export async function kvDelete(key: string): Promise<void> {
  await run("readwrite", (store) => store.delete(key))
}

export async function kvClear(): Promise<void> {
  await run("readwrite", (store) => store.clear())
}
