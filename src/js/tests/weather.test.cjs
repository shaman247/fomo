const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

const START = Date.parse('2026-12-25T18:00:00Z');

function setup({ weather = true, answers = [] } = {}) {
    const document = createUiDocument(), listeners = {}, ticks = [], requests = [];
    document.body.append(Object.assign(document.createElement('span'), { id: 'weather', hidden: true }));
    document.hidden = false;
    document.addEventListener = (type, fn) => { listeners[type] = fn; };
    const clock = { now: START };
    const { Weather } = load([['ui/weather.js', 'Weather']], {
        document, __CITY__: { weather }, window: {}, setInterval: fn => ticks.push(fn),
        Date: class extends Date { static now() { return clock.now; } },
        fetch: async url => {
            requests.push(url);
            const answer = answers.length > 1 ? answers.shift() : answers[0];
            if (answer instanceof Error) throw answer;
            return { status: answer === null ? 204 : 200, json: async () => answer };
        }
    });
    const settle = () => new Promise(resolve => setImmediate(resolve));
    return { Weather, document, clock, listeners, ticks, requests, settle, element: () => document.getElementById('weather') };
}
const at = (minutes = 0) => START / 1000 + minutes * 60;
const CLOUDY = { temperature: 38.2, unit: 'F', code: 3, day: true, at: at() };

test('every weather code has a kind, an icon and a name', () => {
    const { Weather } = setup();
    const kinds = { clear: [0], partly: [1, 2], cloudy: [3], fog: [45, 48], rain: [51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82], snow: [71, 73, 75, 77, 85, 86], storm: [95, 96, 99] };
    for (const [kind, codes] of Object.entries(kinds)) for (const code of codes) assert.equal(Weather.kindOf(code), kind, `code ${code}`);
    for (const kind of Object.keys(kinds)) assert.ok(Weather.KINDS[kind].name && Weather.KINDS[kind].icon);
});

test('the weather appears once it is known', async () => {
    const { Weather, element, requests } = setup({ answers: [CLOUDY] });
    const started = Weather.init();
    assert.equal(element().hidden, true);
    await started;
    assert.equal(element().hidden, false);
    assert.equal(element().textContent, 'Weather now: ☁️38°Cloudy');
    assert.deepEqual(requests, ['api/weather.php']);
});

test('a clear night has a moon, and zero has no minus sign', async () => {
    const { Weather } = setup({ answers: [{ ...CLOUDY, code: 0, day: false, temperature: -0.3 }] });
    await Weather.init();
    const { icon, degrees } = Weather.current();
    assert.deepEqual([icon, degrees], ['🌙', '0°']);
});

test('a city without the setting asks for nothing', () => {
    const { Weather, element, requests } = setup({ weather: false });
    Weather.init();
    assert.equal(element().hidden, true);
    assert.deepEqual(requests, []);
});

test('it asks again after a quarter of an hour, and not while the page is hidden', async () => {
    const { Weather, document, clock, ticks, listeners, requests, element, settle } = setup({ answers: [CLOUDY, { ...CLOUDY, temperature: 51, at: at(16) }] });
    await Weather.init();
    ticks[0]();
    assert.equal(requests.length, 1);
    clock.now += 16 * 60000;
    document.hidden = true;
    ticks[0]();
    assert.equal(requests.length, 1);
    document.hidden = false;
    listeners.visibilitychange();
    await settle();
    assert.equal(requests.length, 2);
    assert.match(element().textContent, /51°/);
});

test('without an answer the last one stays for two hours, then goes', async () => {
    const { Weather, clock, element } = setup({ answers: [CLOUDY, new Error('offline'), null, { oops: true }] });
    await Weather.init();
    for (let i = 0; i < 3; i++) {
        clock.now += 30 * 60000;
        await Weather.refresh();
        assert.equal(element().hidden, false);
    }
    clock.now += 31 * 60000;
    await Weather.refresh();
    assert.equal(element().hidden, true);
    assert.equal(Weather.current(), null);
});
