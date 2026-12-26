const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup(responses) {
    const calls = [], hashed = [];
    const context = vm.createContext({
        AbortController, setTimeout, clearTimeout, TextDecoder,
        console: { error() {}, warn() {} },
        DataCache: {
            schemaVersion: 4,
            encodeText: text => new TextEncoder().encode(text),
            async hashBytes(bytes) { const text = new TextDecoder().decode(bytes); hashed.push(text); return `h:${text}`; }
        },
        async fetch(url, options) {
            calls.push({ url, options });
            assert.ok(responses.length, 'unexpected extra request');
            const next = responses.shift();
            if (next.networkError) throw new TypeError(next.networkError);
            // hang: never answers until the timeout aborts it; delay: answers after `delay` ms unless aborted first.
            if (next.hang || next.delay) {
                await new Promise((resolve, reject) => {
                    const abort = () => reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' }));
                    if (options.signal.aborted) return abort();
                    options.signal.addEventListener('abort', abort);
                    if (next.delay) setTimeout(resolve, next.delay);
                });
            }
            const text = next.bodyError ? async () => { throw new TypeError(next.bodyError); } : async () => next.body;
            // stream: [{ delay, chunk }] bodies arrive piece by piece; a chunk without text stalls until aborted.
            const body = next.stream && {
                getReader() {
                    const pieces = next.stream.slice();
                    return {
                        read: () => new Promise((resolve, reject) => {
                            const abort = () => reject(Object.assign(new Error('The operation was aborted.'), { name: 'AbortError' }));
                            if (options.signal.aborted) return abort();
                            options.signal.addEventListener('abort', abort);
                            if (!pieces.length) return resolve({ done: true });
                            const piece = pieces.shift();
                            if (piece.chunk === undefined) return;
                            setTimeout(() => resolve({ done: false, value: new TextEncoder().encode(piece.chunk) }), piece.delay);
                        })
                    };
                }
            };
            return { ok: !next.status, status: next.status || 200, text, body };
        }
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../data/dataManager.js'), 'utf8'), context);
    return { manager: vm.runInContext('DataManager', context), calls, hashed };
}

test('valid JSON loads once without forcing a cache reload', async () => {
    const { manager, calls } = setup([{ body: '[{"id":1}]' }]);
    assert.equal((await manager.fetchData('data/events.day0.json'))[0].id, 1);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].options.cache, undefined);
});

test('a partial JSON response recovers with one network reload', async () => {
    const { manager, calls } = setup([{ body: '[{"id":' }, { body: '[{"id":1}]' }]);
    assert.equal((await manager.fetchData('data/events.day0.json'))[0].id, 1);
    assert.equal(calls.length, 2);
    assert.equal(calls[1].url, calls[0].url);
    assert.equal(calls[1].options.cache, 'reload');
});

test('hashed loads return the recovered body and its hash and preserve schema and options', async () => {
    const body = '{"123":"Description"}';
    const { manager, calls } = setup([{ body: '<html>Unavailable</html>' }, { body }]);
    const result = await manager.fetchDataHashed('data/events.remainder0.desc.json?v=1', 1000,
        { cache: 'no-cache', credentials: 'same-origin' });
    assert.equal(result.data['123'], 'Description');
    assert.equal(result.hash, `h:${body}`);
    assert.equal(new TextDecoder().decode(result.bytes), body);
    assert.equal(result.unchanged, false);
    assert.equal(calls[0].url, 'data/events.remainder0.desc.json?v=1&schema=4');
    assert.equal(calls[1].url, calls[0].url);
    assert.equal(calls[0].options.cache, 'no-cache');
    assert.equal(calls[1].options.cache, 'reload');
    assert.equal(calls[1].options.credentials, 'same-origin');
});

test('persistent malformed JSON reports the file and stops after two requests', async () => {
    const { manager, calls } = setup([{ body: '' }, { body: 'broken' }]);
    await assert.rejects(manager.fetchDataHashed('data/events.remainder2.json'),
        /Invalid JSON in data\/events.remainder2.json\?schema=4 after retrying/);
    assert.equal(calls.length, 2);
});

test('a body matching the cached hash is not parsed; any other body is', async () => {
    const body = '[{"id":1}]';
    const { manager } = setup([{ body }, { body: '[{"id":2}]' }]);
    const same = await manager.fetchDataHashed('data/events.day0.json', 1000, {}, `h:${body}`);
    assert.equal(same.unchanged, true);
    assert.equal(same.data, undefined);
    assert.equal(new TextDecoder().decode(same.bytes), body);
    const other = await manager.fetchDataHashed('data/events.day0.json', 1000, {}, `h:${body}`);
    assert.equal(other.unchanged, false);
    assert.equal(other.data[0].id, 2);
});

test('a broken body never matches the cached hash and still reloads once', async () => {
    const body = '[{"id":1}]';
    const { manager, calls } = setup([{ body: '[{"id":' }, { body }]);
    const result = await manager.fetchDataHashed('data/events.day0.json', 1000, {}, `h:${body}`);
    assert.equal(calls.length, 2);
    assert.equal(calls[1].options.cache, 'reload');
    assert.equal(result.unchanged, true);
});

test('HTTP failures keep their specific error without a JSON retry', async () => {
    const { manager, calls } = setup([{ status: 404 }]);
    await assert.rejects(manager.fetchData('data/missing.json'), /404/);
    assert.equal(calls.length, 1);
});

test('a dropped connection is retried before the load gives up', async () => {
    const { manager, calls } = setup([{ networkError: 'Load failed' }, { body: '[{"id":2}]' }]);
    assert.equal((await manager.fetchData('data/events.day0.json'))[0].id, 2);
    assert.equal(calls.length, 2);
});

test('a connection that keeps failing reports a friendly error after two retries', async () => {
    const failures = [1, 2, 3].map(() => ({ networkError: 'Load failed' }));
    const { manager, calls } = setup(failures);
    await assert.rejects(manager.fetchData('data/events.day0.json'), /Unable to connect to the server/);
    assert.equal(calls.length, 3);
});

test('a response body cut off mid-download is retried', async () => {
    const { manager, calls } = setup([{ bodyError: 'Load failed' }, { body: '[{"id":3}]' }]);
    assert.equal((await manager.fetchData('data/events.day1.json'))[0].id, 3);
    assert.equal(calls.length, 2);
});

test('a timeout is retried with a longer timeout', async () => {
    // 90 ms is past the first 60 ms timeout but inside the doubled 120 ms one.
    const { manager, calls } = setup([{ hang: true }, { delay: 90, body: '[{"id":4}]' }]);
    assert.equal((await manager.fetchData('data/events.day1.json', 60))[0].id, 4);
    assert.equal(calls.length, 2);
});

test('timeouts give up after two retries, reporting the last timeout', async () => {
    const { manager, calls } = setup([{ hang: true }, { hang: true }, { hang: true }]);
    await assert.rejects(manager.fetchData('data/events.day1.json', 20), /timed out after 0\.08 seconds/);
    assert.equal(calls.length, 3);
});

test('a slow body that keeps progressing is not aborted by the timeout', async () => {
    // Four 30 ms pieces take 120 ms in all, past the 50 ms timeout, but no gap reaches it.
    const stream = ['[{"id"', ':5', '}', ']'].map(chunk => ({ delay: 30, chunk }));
    const { manager, calls } = setup([{ stream }]);
    assert.equal((await manager.fetchData('data/events.day2.json', 50))[0].id, 5);
    assert.equal(calls.length, 1);
});

test('a body that stalls mid-download times out and is retried', async () => {
    const { manager, calls } = setup([
        { stream: [{ delay: 5, chunk: '[{"id"' }, {}] },
        { body: '[{"id":6}]' }
    ]);
    assert.equal((await manager.fetchData('data/events.day2.json', 40))[0].id, 6);
    assert.equal(calls.length, 2);
});

test('an overloaded server is asked again, at most twice; other errors are its answer', async () => {
    const busy = setup([{ status: 503 }, { body: '[{"id":7}]' }]);
    assert.equal((await busy.manager.fetchData('data/events.day1.json'))[0].id, 7);
    assert.equal(busy.calls.length, 2);
    const down = setup([{ status: 503 }, { status: 429 }, { status: 500 }]);
    await assert.rejects(down.manager.fetchData('data/events.day1.json'), error => error.status === 500 && /Server error \(500\)/.test(error.message));
    assert.equal(down.calls.length, 3);
    const refused = setup([{ status: 403 }]);
    await assert.rejects(refused.manager.fetchData('data/events.day1.json'), /403/);
    assert.equal(refused.calls.length, 1);
});
