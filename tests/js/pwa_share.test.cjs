'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const {webcrypto} = require('node:crypto');

const url = 'https://manager.example.invalid/pwa/share';
const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j+6kAAAAASUVORK5CYII=', 'base64');
const image = new File([png], 'photo.png', {type: 'image/png'});

function fixture() {
  let owner = 'signed-in-owner';
  const stored = new Map();
  const store = {
    async owner() { return owner; },
    async list() { return [...stored].map(([key, value]) => ({key, value})); },
    async remove(collection, key, expectedOwner) {
      assert.equal(collection, 'tavern-incoming-shares');
      assert.equal(expectedOwner, owner);
      stored.delete(key);
    },
    async put(collection, key, value, expectedOwner) {
      assert.equal(collection, 'tavern-incoming-shares');
      assert.equal(expectedOwner, owner);
      stored.set(key, value);
    },
  };
  const context = vm.createContext({XTYFPwaLocal: store, URL, Response, File, Blob, crypto: webcrypto});
  vm.runInContext(fs.readFileSync('static/pwa/share-worker.js', 'utf8'), context);
  return {stored, store, receive: context.XTYFPwaShareRequest.receive, setOwner: value => { owner = value; }};
}

function shareRequest(files = [image], headers = {}) {
  const body = new FormData();
  for (const file of files) body.append('images', file);
  return new Request(url, {method: 'POST', body, headers});
}

function redirectCode(response) {
  assert.equal(response.status, 303);
  const destination = new URL(response.headers.get('Location'));
  assert.equal(destination.origin, new URL(url).origin);
  assert.equal(destination.pathname, '/association/');
  return destination.searchParams.get('shared-picture');
}

test('an incoming image is saved locally and only its random ID is returned to the tavern', async () => {
  const f = fixture();
  const code = redirectCode(await f.receive(shareRequest([image], {'Sec-Fetch-Site': 'none'})));
  assert.match(code, /^[0-9a-f-]{36}$/);
  assert.equal(f.stored.size, 1);
  const saved = f.stored.get(code);
  assert.equal(saved.file.name, 'photo.png');
  assert.equal(saved.file.type, 'image/png');
  assert.deepEqual(Buffer.from(await saved.file.arrayBuffer()), png);
  assert.ok(saved.expiresAt > Date.now());
});

test('two concurrent shares preserve one pending image and an expired image is replaced', async () => {
  const f = fixture();
  const [first, second] = (await Promise.all([f.receive(shareRequest()), f.receive(shareRequest())])).map(redirectCode);
  assert.equal([first, second].filter(code => code === 'pending').length, 1);
  const pending = first === 'pending' ? second : first;
  assert.deepEqual([...f.stored.keys()], [pending]);
  f.stored.get(pending).expiresAt = 0;
  const current = redirectCode(await f.receive(shareRequest()));
  assert.match(current, /^[0-9a-f-]{36}$/);
  assert.notEqual(current, pending);
  assert.deepEqual([...f.stored.keys()], [current]);
});

test('cross-site submissions, expired sessions and an account switch never create a pending image', async () => {
  const f = fixture();
  assert.equal(redirectCode(await f.receive(shareRequest([image], {'Sec-Fetch-Site': 'cross-site'}))), 'unavailable');
  assert.equal(redirectCode(await f.receive(shareRequest([image], {Origin: 'https://elsewhere.invalid'}))), 'unavailable');
  f.setOwner(null);
  assert.equal(redirectCode(await f.receive(shareRequest())), 'session');
  let queries = 0;
  f.store.owner = async () => ++queries === 1 ? 'account-before-reading' : 'another-account';
  assert.equal(redirectCode(await f.receive(shareRequest())), 'session');
  assert.equal(f.stored.size, 0);
});

test('rejects multiple, mismatched and oversized files including a request with no length header', async () => {
  const f = fixture();
  const bad = new File([png], 'fake.jpg', {type: 'image/jpeg'});
  assert.equal(redirectCode(await f.receive(shareRequest([bad]))), 'format');
  assert.equal(redirectCode(await f.receive(shareRequest([image, image]))), 'format');
  for (const size of [5 * 1024 * 1024 + 1, 6 * 1024 * 1024]) {
    const request = shareRequest([new File([Buffer.alloc(size)], 'big.png', {type: 'image/png'})]);
    assert.equal(request.headers.get('Content-Length'), null);
    assert.equal(redirectCode(await f.receive(request)), 'size');
  }
  assert.equal(f.stored.size, 0);
});

test('an oversized native FormData request releases its reader and the next share can be exactly 5 MiB', async () => {
  const f = fixture();
  const limit = 5 * 1024 * 1024;
  const photo = size => new File([png, Buffer.alloc(size - png.length)], 'photo.png', {type: 'image/png'});
  const rejected = shareRequest([photo(limit + 64 * 1024)]);
  assert.equal(rejected.headers.get('Content-Length'), null);
  assert.equal(redirectCode(await f.receive(rejected)), 'size');
  assert.equal(rejected.body.locked, false);
  assert.equal(f.stored.size, 0);

  const accepted = shareRequest([photo(limit)]);
  const id = redirectCode(await f.receive(accepted));
  assert.equal(accepted.body.locked, false);
  assert.equal(f.stored.get(id).file.size, limit);
  assert.equal(f.stored.size, 1);
});

test('share navigations stop at the request limit, including when the length header is missing', async () => {
  const f = fixture();
  const limit = 5 * 1024 * 1024 + 64 * 1024;
  for (const knownLength of [true, false]) {
    const headers = new Headers({'Content-Type': 'multipart/form-data; boundary=share'});
    if (knownLength) headers.set('Content-Length', String(limit + 1));
    let reads = 0, cancellations = 0;
    const body = new ReadableStream({
      pull(controller) {
        reads++;
        if (reads > 2) throw new Error('read beyond the request limit');
        controller.enqueue(new Uint8Array(reads === 1 ? limit : 1));
      },
      cancel() { cancellations++; },
    }, {highWaterMark: 0});
    const result = await f.receive({url, headers, mode: 'navigate', body});
    assert.equal(redirectCode(result), 'size');
    assert.equal(reads, knownLength ? 0 : 2);
    assert.equal(cancellations, 1);
    assert.equal(body.locked, false);
  }
  assert.equal(f.stored.size, 0);
});

test('an interrupted image stream releases the reader and a rejected cancellation still reports size', async () => {
  const f = fixture();
  const headers = new Headers({'Content-Type': 'multipart/form-data; boundary=share'});
  const receive = body => f.receive({url, headers, mode: 'navigate', body});
  const interrupted = new ReadableStream({
    pull(controller) { controller.error(new Error('connection lost')); },
  });
  assert.equal(redirectCode(await receive(interrupted)), 'format');
  assert.equal(interrupted.locked, false);

  headers.set('Content-Length', String(6 * 1024 * 1024));
  let cancelled = false;
  const disconnecting = new ReadableStream({
    async cancel() { cancelled = true; throw new Error('already disconnected'); },
  });
  assert.equal(redirectCode(await receive(disconnecting)), 'size');
  assert.equal(cancelled, true);
  assert.equal(f.stored.size, 0);
});
