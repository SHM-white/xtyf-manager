/* Device-only drafts and explicit snapshots, bound to the active website account. */
(() => {
  'use strict';
  const page = typeof document !== 'undefined';
  const identity = page ? document.querySelector('meta[name="xtyf-pwa-owner"]') : null;
  const offlineView = page && Boolean(document.querySelector('meta[name="xtyf-pwa-offline"]'));
  const pageOwner = identity?.content || null;
  const databaseName = 'xtyf-pwa-local';
  const storeName = 'records';
  const stateKey = 'active-account';
  const changeEvent = 'xtyf:pwa-owner-changed';
  let databasePromise;
  let validation;
  const writes = new Set();

  function openDatabase() {
    if (!databasePromise) {
      databasePromise = new Promise((resolve, reject) => {
        const request = indexedDB.open(databaseName, 1);
        request.onupgradeneeded = () => request.result.createObjectStore(storeName);
        request.onsuccess = () => {
          const database = request.result;
          database.onversionchange = () => {
            database.close();
            databasePromise = null;
          };
          resolve(database);
        };
        request.onerror = () => reject(request.error);
        request.onblocked = () => reject(new Error('本机存储暂不可用'));
      }).catch(error => {
        databasePromise = null;
        throw error;
      });
    }
    return databasePromise;
  }

  function result(request) {
    return new Promise((resolve, reject) => {
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
  }

  async function transaction(mode, action) {
    const database = await openDatabase();
    const tx = database.transaction(storeName, mode);
    const complete = new Promise((resolve, reject) => {
      tx.oncomplete = resolve;
      tx.onabort = () => reject(tx.error || new Error('本机存储操作已中止'));
    });
    complete.catch(() => {});
    const store = tx.objectStore(storeName);
    try {
      const state = await result(store.get(stateKey)) || {owner: null, revision: 0};
      const value = await action(store, state);
      await complete;
      return value;
    } catch (error) {
      try { tx.abort(); } catch {}
      throw error;
    }
  }

  async function liveOwner() {
    try {
      const response = await fetch('/pwa/device-account', {
        credentials: 'same-origin', cache: 'no-store', redirect: 'error',
        signal: typeof AbortSignal.timeout === 'function' ? AbortSignal.timeout(4000) : undefined,
      });
      if (!response.ok) return undefined;
      const {owner} = await response.json();
      return owner === null || (typeof owner === 'string' && /^[a-f0-9]{64}$/.test(owner)) ? owner : undefined;
    } catch {
      return undefined;
    }
  }

  const notify = () => window.dispatchEvent(new Event(changeEvent));
  // Cross-tab notification carries no account identifiers or local records.
  const channel = page && (identity || offlineView) && typeof BroadcastChannel === 'function'
    ? new BroadcastChannel(databaseName) : null;
  if (channel) channel.onmessage = notify;
  if (page && (identity || offlineView) && !channel) {
    window.addEventListener('storage', event => { if (event.key === databaseName) notify(); });
  }

  function publishChange() {
    if (!page) return;
    if (channel) channel.postMessage('changed');
    else {
      try { localStorage.setItem(databaseName, crypto.randomUUID()); } catch {}
    }
    notify();
  }

  function setOwner(expected, owner, revoke = false) {
    return transaction('readwrite', async (store, state) => {
      if (state.revision !== expected || (state.owner === owner && !revoke)) return false;
      await result(store.clear());
      await result(store.put({owner, revision: state.revision + 1}, stateKey));
      return true;
    });
  }

  function validate() {
    if ((!identity && !offlineView) || !navigator.onLine) return Promise.resolve();
    if (!validation) {
      validation = (async () => {
        const state = await transaction('readonly', (_store, current) => current);
        const confirmed = await liveOwner();
        if (confirmed !== undefined && await setOwner(state.revision, confirmed)) publishChange();
      })().catch(() => {}).finally(() => { validation = null; });
    }
    return validation;
  }

  if (page && (identity || offlineView)) {
    // A newly signed-in document can establish the device account. A stale tab
    // keeps its rendered identity and cannot read data belonging to its replacement.
    validate();
    window.addEventListener('online', validate);
    window.addEventListener('pageshow', event => { if (event.persisted) validate(); });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) validate(); });
  }

  function permitted(state) {
    if (!page || offlineView) return state.owner;
    return state.owner === pageOwner ? pageOwner : null;
  }

  async function owner() {
    if (page && !identity && !offlineView) return null;
    if (validation) await validation;
    const active = await transaction('readonly', (_store, state) => permitted(state)).catch(() => null);
    if (!page && active !== await liveOwner()) return null;
    return active;
  }

  async function access(mode, action, absent, expectedOwner) {
    if (validation) await validation;
    return transaction(mode, (store, state) => {
      const active = permitted(state);
      return active && (!expectedOwner || expectedOwner === active) ? action(store) : absent();
    });
  }

  function rememberWrite(promise) {
    writes.add(promise);
    void promise.then(() => writes.delete(promise), () => writes.delete(promise));
    return promise;
  }

  function requireOwner() { throw new Error('本机草稿的登录账号已变化或不可用'); }

  globalThis.XTYFPwaLocal = {
    owner,
    get: (collection, key, expectedOwner) => access('readonly', async store => {
      return (await result(store.get([collection, String(key)])))?.value ?? null;
    }, () => null, expectedOwner),
    list: (collection, expectedOwner) => access('readonly', store => {
      return result(store.getAll(IDBKeyRange.bound([collection, ''], [collection, []])));
    }, () => [], expectedOwner),
    put: (collection, key, value, expectedOwner) => rememberWrite(access('readwrite', store => {
      key = String(key);
      return result(store.put({key, value}, [collection, key]));
    }, requireOwner, expectedOwner)),
    remove: (collection, key, expectedOwner) => rememberWrite(access('readwrite', store => {
      return result(store.delete([collection, String(key)]));
    }, requireOwner, expectedOwner)),
    removeIf: (collection, key, expectedRevision) => rememberWrite(access('readwrite', async store => {
      key = String(key);
      const entry = await result(store.get([collection, key]));
      if (!entry || entry.value?.revision !== expectedRevision) return false;
      await result(store.delete([collection, key]));
      return true;
    }, () => false)),
    async flush() {
      while (writes.size) await Promise.all(writes);
    },
    // The app calls this after logout is confirmed. An old tab cannot clear a
    // new account that has already replaced its own.
    async signOut() {
      if (!pageOwner) return;
      const state = await transaction('readonly', (_store, current) => current).catch(() => null);
      if (state && (state.owner === pageOwner || state.owner === null) &&
          await setOwner(state.revision, null, true)) publishChange();
    },
  };
})();
