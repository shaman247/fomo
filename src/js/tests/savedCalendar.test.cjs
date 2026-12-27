// The calendar of saved events sends only what changed, and keeps its key in this browser.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const code = fs.readFileSync(path.join(__dirname, '../ui/savedCalendar.js'), 'utf8');

class Node {
    constructor(tag) { Object.assign(this, { tag, dataset: {}, children: [], listeners: {}, hidden: false, open: false }); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    setAttribute() {}
    contains() { return false; }
    focus() {}
    addEventListener(name, listener) { this.listeners[name] = listener; }
    find(key) { return this.dataset.key === key ? this : this.children.filter(c => c instanceof Node).map(c => c.find(key)).find(Boolean); }
}

function setup({ answers = [], entries = [], places = [748, 12], canPersist = true, userAgent = 'Safari' } = {}) {
    const store = {}, sent = [], events = {};
    const state = { entries, places };
    const document = { createElement: tag => new Node(tag), activeElement: null, addEventListener: (name, f) => { events[name] = f; } };
    const localStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; } };
    const fetch = async (url, options) => {
        sent.push(JSON.parse(options.body));
        const answer = answers.shift() ?? {};
        if (answer instanceof Error) throw answer;
        return { ok: !answer.status, status: answer.status || 200, json: async () => ({ token: 't', key: 'k', dates: 2, total: 2, atPlaces: 1, ...answer }) };
    };
    const DiscoveryRanking = { entries: () => state.entries, canPersist: () => canPersist }, Interests = { followed: () => state.places };
    const module = new Function('document', 'localStorage', 'fetch', 'DiscoveryRanking', 'Interests', 'navigator', 'location', 'setTimeout', 'clearTimeout', `${code};return SavedCalendar`)(
        document, localStorage, fetch, DiscoveryRanking, Interests, { userAgent }, { host: 'fomo.nyc', protocol: 'https:' }, f => { f(); return 1; }, () => {});
    const [panel, status] = module.init();
    const open = () => { panel.open = true; panel.listeners.toggle(); };
    const settle = () => new Promise(resolve => setImmediate(() => setImmediate(resolve)));
    return { store, sent, state, panel, status, open, settle, module, changed: (what = 'preferences') => events[`fomo:${what}-changed`](), kept: () => JSON.parse(store.fomoCalendar) };
}

const KEPT = [{ type: 'event', id: '12', stance: 1 }, { type: 'event', id: '9', stance: -1 }, { type: 'place', id: 'id:3', stance: -1 }, { type: 'tag', id: 'jazz', stance: 1 }];

test('nothing is sent before the calendar is turned on', async () => {
    const t = setup({ entries: KEPT });
    t.changed(); t.open(); await t.settle();
    assert.deepEqual(t.sent, []);
});

test('turning it on sends ids of saved events and followed places, and nothing else', async () => {
    const t = setup({ entries: KEPT });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    assert.deepEqual(t.sent, [{ action: 'save', events: [12], places: [12, 748], withPlaces: false, alert: null }]);
    assert.equal(t.kept().token, 't');
    assert.equal(t.panel.find('open').href, 'webcal://fomo.nyc/calendar/t.ics');
});

test('a later change is sent once, with the key', async () => {
    const t = setup({ entries: KEPT });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = KEPT.slice(2);
    t.changed(); t.changed(); await t.settle();
    assert.equal(t.sent.length, 2);
    assert.deepEqual([t.sent[1].token, t.sent[1].key, t.sent[1].events], ['t', 'k', []]);
    t.state.places = [748];
    t.changed('interests'); await t.settle();
    assert.deepEqual([t.sent.length, t.sent[2].places], [3, [748]], 'also when a place is not followed any more');
});

test('what could not be sent is sent with the next change', async () => {
    const t = setup({ entries: KEPT, answers: [{}, new TypeError('offline')] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = [];
    t.changed(); await t.settle();
    assert.match(t.status.textContent, /Could not reach the server/);
    t.changed(); await t.settle();
    assert.equal(t.sent.length, 3);
});

test('a calendar the server no longer has is forgotten here', async () => {
    const t = setup({ entries: KEPT, answers: [{}, { status: 404 }] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = [];
    t.changed(); await t.settle();
    assert.equal(t.store.fomoCalendar, undefined);
    assert.ok(t.panel.find('on'));
});

test('turning it off deletes it, and keeps it when the server did not answer', async () => {
    const t = setup({ entries: KEPT, answers: [{}, new TypeError('offline'), {}] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.panel.find('off').onclick(); await t.settle();
    assert.match(t.status.textContent, /still on/);
    assert.equal(t.kept().key, 'k');
    t.panel.find('off').onclick(); await t.settle();
    assert.deepEqual(t.sent.at(-1), { action: 'delete', token: 't', key: 'k' });
    assert.equal(t.store.fomoCalendar, undefined);
});

test('the apps offer the link, not webcal: addresses they cannot open', async () => {
    const t = setup({ entries: KEPT, userAgent: 'Safari FomoApp/1.0' });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    assert.equal(t.panel.find('open'), undefined);
    assert.ok(t.panel.find('copy'));
});

test('without browser storage there is no panel: the key could not be kept', () => {
    assert.equal(setup({ canPersist: false }).panel, undefined);
});

test('it is offered once an event is saved, and can be turned off when none is left', async () => {
    const t = setup();
    assert.deepEqual([t.panel.hidden, t.module.isOn()], [true, false], 'following a place is not enough');
    t.state.entries = KEPT;
    t.changed();
    assert.equal(t.panel.hidden, false);
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = [];
    t.changed(); await t.settle();
    assert.deepEqual([t.panel.hidden, t.module.isOn()], [false, true]);
});
