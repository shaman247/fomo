const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../../index.html'), 'utf8');
const script = html.match(/<!-- Startup check\.[\s\S]*?<script>([\s\S]*?)<\/script>/)[1];

// The page up to DOMContentLoaded: `during` plays the part of the app bundle.
async function start(during, { bundle = 'app.1ab79516.js' } = {}) {
    const listeners = {}, beacons = [];
    let reloads = 0;
    const message = { textContent: 'Loading...' }, classes = new Set();
    const context = vm.createContext({
        setTimeout, Intl,
        navigator: { sendBeacon: (url, body) => { beacons.push({ url, ...JSON.parse(body) }); return true; } },
        location: { pathname: '/', reload: () => { reloads++; } }, performance: { now: () => 1234.5 }, screen: { width: 390, height: 844 },
        matchMedia: () => ({ matches: false }), innerWidth: 390, innerHeight: 760, devicePixelRatio: 3,
        addEventListener: (type, fn) => { listeners[type] = fn; },
        document: {
            visibilityState: 'visible',
            addEventListener: (type, fn) => { listeners[type] = fn; },
            getElementById: () => ({ querySelector: () => message, classList: { add: name => classes.add(name) },
                addEventListener: (type, fn) => { listeners.retry = fn; } }),
            querySelector: () => ({ getAttribute: () => bundle })
        }
    });
    context.window = context;
    vm.runInContext(script, context);
    during({ context, error: event => listeners.error(event) });
    listeners.DOMContentLoaded();
    await new Promise(resolve => setTimeout(resolve, 5));
    listeners.retry();
    assert.equal(reloads, 1);
    return { beacons, message: message.textContent, failed: classes.has('failed') };
}
const missing = src => ({ target: { tagName: 'SCRIPT', src } });

test('a page whose app starts shows and reports nothing', async () => {
    const page = await start(({ context, error }) => {
        error({ message: 'an extension broke', filename: 'https://x.test/a.js' });
        context.fomoStarted = true;
    });
    assert.deepEqual(page, { beacons: [], message: 'Loading...', failed: false });
});

test('a bundle that does not arrive ends in a message, a button and one report the server accepts', async () => {
    const { beacons, message, failed } = await start(({ error }) => {
        error(missing('https://x.test/app.1ab79516.js?token=1'));
        error(missing('https://x.test/other.js'));
    });
    assert.equal(failed, true);
    assert.match(message, /didn't load completely/);
    assert.equal(beacons.length, 1);
    const [report] = beacons;
    assert.equal(report.url, 'api/client_errors.php');
    assert.equal(report.kind, 'error');
    assert.equal(report.message, 'App did not start: Script did not load');
    assert.equal(report.source, 'app.1ab79516.js');
    assert.equal(report.bundle, '1ab79516');
    // The same fields ErrorReporter sends (Beacon.context and report()).
    const reporter = fs.readFileSync(path.join(__dirname, '../core/errorReporter.js'), 'utf8');
    const beacon = fs.readFileSync(path.join(__dirname, '../core/beacon.js'), 'utf8');
    const keys = source => [...source.matchAll(/^\s{8,12}(\w+)(?::|,$)/gm)].map(m => m[1]);
    const expected = [...keys(reporter.match(/const payload = \{[\s\S]*?\n        \};/)[0]), ...keys(beacon.match(/const context = \(\) => \(\{[\s\S]*?\}\);/)[0])];
    assert.deepEqual(Object.keys(report).filter(key => key !== 'url').sort(), expected.sort());
});

test('a bundle that breaks is reported once: by ErrorReporter when that was already running', async () => {
    const thrown = { message: 'SyntaxError: Unexpected token', filename: 'https://x.test/app.1ab79516.js', lineno: 7, colno: 3 };
    const early = await start(({ error }) => error(thrown));
    assert.equal(early.failed, true);
    assert.equal(early.beacons[0].message, 'App did not start: SyntaxError: Unexpected token');
    assert.equal(early.beacons[0].source, 'app.1ab79516.js:7:3');
    const late = await start(({ context, error }) => {
        vm.runInContext('const ErrorReporter = {};', context);
        error(thrown);
    });
    assert.equal(late.failed, true);
    assert.deepEqual(late.beacons, []);
});

test('the fallback uses what the page already has', () => {
    assert.match(html, /<div id="loading-container">[\s\S]*?<button type="button" id="loading-retry"/);
    assert.doesNotMatch(html, /<[^>]+\son[a-z]+=/, 'the content security policy allows no inline handlers');
    assert.ok(html.indexOf('Startup check.') < html.indexOf('type="module"'), 'runs before any script that can fail');
});
