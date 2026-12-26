const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ORIGIN = 'https://x.test';
const template = fs.readFileSync(path.join(__dirname, '../../sw.js'), 'utf8');

// Cache Storage keeps insertion order and matches the whole URL unless ignoreSearch.
function fakeCaches() {
    const stores = new Map();
    const url = request => new URL(typeof request === 'string' ? request : request.url, `${ORIGIN}/`).href;
    const open = async name => {
        if (!stores.has(name)) stores.set(name, new Map());
        const store = stores.get(name);
        return {
            keys: async () => [...store.keys()].map(key => ({ url: key })),
            put: async (request, response) => { store.set(url(request), response); },
            delete: async request => store.delete(url(request)),
            match: async (request, { ignoreSearch = false } = {}) => {
                const wanted = url(request);
                if (!ignoreSearch) return store.get(wanted);
                return [...store].find(([key]) => key.split('?')[0] === wanted.split('?')[0])?.[1];
            }
        };
    };
    return { stores, open, keys: async () => [...stores.keys()], delete: async name => stores.delete(name) };
}

function worker(caches, { version = 'new', online = true } = {}) {
    const handlers = {}, fetched = [];
    const context = vm.createContext({
        URL, Request: class { constructor(url) { this.url = url; } }, Response: { error: () => ({ ok: false }) }, console, caches,
        self: { location: new URL(`${ORIGIN}/sw.js`), addEventListener: (type, fn) => { handlers[type] = fn; },
            skipWaiting: async () => {}, clients: { claim: async () => {} } },
        fetch: async request => {
            fetched.push(request.url);
            if (!online) throw new TypeError('Failed to fetch');
            return { ok: true, from: 'network', clone() { return this; }, headers: { get: () => null } };
        }
    });
    vm.runInContext(template.replace('__SW_VERSION__', version).replace('__SW_DISABLED__', 'false')
        .replace('__PRECACHE_IMMUTABLE__', '[]').replace('__PRECACHE_REVALIDATE__', '[]'), context);
    const run = (type, extra = {}) => new Promise((resolve, reject) => {
        const waits = [];
        handlers[type]({ ...extra, waitUntil: p => waits.push(p), respondWith: p => waits.push(p) });
        Promise.all(waits).then(results => resolve(results[0]), reject);
    });
    return { fetched, activate: () => run('activate'), get: file => run('fetch', { request: { method: 'GET', mode: 'cors', url: `${ORIGIN}/${file}` } }) };
}

test('a new version of a precached file comes from the network, and the old one only offline', async () => {
    const caches = fakeCaches();
    await (await caches.open('precache-new')).put('vendor/map.mjs?v=1', { from: 'precache 1' });
    const online = worker(caches);
    assert.equal((await online.get('vendor/map.mjs?v=1')).from, 'precache 1');
    assert.deepEqual(online.fetched, []);
    assert.equal((await online.get('vendor/map.mjs?v=2')).from, 'network');
    const offline = worker(caches, { online: false });
    assert.equal((await offline.get('vendor/map.mjs?v=3')).from, 'precache 1');
    await assert.rejects(offline.get('images/unknown.svg'), /Failed to fetch/);
});

test('activation drops old app bundles and caps the files loaded on demand', async () => {
    const caches = fakeCaches();
    const runtime = await caches.open('runtime-static-v1');
    await caches.open('precache-old');
    for (const bundle of ['app.11111111.js', 'app.11111111.css', 'app.22222222.js']) await runtime.put(bundle, {});
    for (let i = 0; i < 605; i++) await runtime.put(`images/event-icons/icon${i}.svg`, {});
    await worker(caches).activate();
    const left = [...caches.stores.get('runtime-static-v1').keys()];
    assert.equal(left.some(url => /app\./.test(url)), false);
    assert.equal(left.length, 600);
    assert.equal(left[0], `${ORIGIN}/images/event-icons/icon5.svg`);
    assert.equal(caches.stores.has('precache-old'), false);
});

test('a new map style version replaces the cached one, and the precached one serves offline', async () => {
    const caches = fakeCaches();
    await (await caches.open('precache-new')).put('data/map-style-dark.json', { from: 'precache' });
    const styles = await caches.open('runtime-styles-v2');
    await styles.put('data/map-style-dark.json?v=1', { from: 'cached 1' });
    const online = worker(caches);
    assert.equal((await online.get('data/map-style-dark.json?v=1')).from, 'cached 1');
    assert.equal((await online.get('data/map-style-dark.json?v=2')).from, 'network');
    const offline = worker(caches, { online: false });
    assert.equal((await offline.get('data/map-style-dark.json?v=2')).from, 'network');
    assert.equal((await offline.get('data/map-style-dark.json?v=3')).from, 'precache');
    assert.equal((await offline.get('data/map-style-light.json?v=3')).ok, false);
});
