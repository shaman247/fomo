// The Favorites calendar sends only what changed, and keeps its key in this browser.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const code = fs.readFileSync(path.join(__dirname, '../ui/favoritesCalendar.js'), 'utf8');

class Node {
    constructor(tag) { Object.assign(this, { tag, dataset: {}, children: [], listeners: {}, hidden: false, open: false }); }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    after(...nodes) { this.siblings = nodes; }
    setAttribute() {}
    contains() { return false; }
    focus() {}
    addEventListener(name, listener) { this.listeners[name] = listener; }
    querySelector() { return this.entries ??= new Node('div'); }
    find(key) { return this.dataset.key === key ? this : this.children.filter(c => c instanceof Node).map(c => c.find(key)).find(Boolean); }
}

function setup({ answers = [], entries = [], canPersist = true, userAgent = 'Safari' } = {}) {
    const store = {}, sent = [], events = {}, dialog = new Node('dialog');
    const state = { entries };
    const document = { getElementById: () => dialog, createElement: tag => new Node(tag), activeElement: null, addEventListener: (name, f) => { events[name] = f; } };
    const localStorage = { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }, removeItem: k => { delete store[k]; } };
    const fetch = async (url, options) => {
        sent.push(JSON.parse(options.body));
        const answer = answers.shift() ?? {};
        if (answer instanceof Error) throw answer;
        return { ok: !answer.status, status: answer.status || 200, json: async () => ({ token: 't', key: 'k', dates: 2, total: 2, atPlaces: 1, ...answer }) };
    };
    const DiscoveryRanking = { entries: () => state.entries, canPersist: () => canPersist };
    const module = new Function('document', 'localStorage', 'fetch', 'DiscoveryRanking', 'navigator', 'location', 'setTimeout', 'clearTimeout', `${code};return FavoritesCalendar`)(
        document, localStorage, fetch, DiscoveryRanking, { userAgent }, { host: 'fomo.nyc', protocol: 'https:' }, f => { f(); return 1; }, () => {});
    module.init();
    const [panel, status] = dialog.entries?.siblings || [];
    const open = () => { panel.open = true; panel.listeners.toggle(); };
    const settle = () => new Promise(resolve => setImmediate(() => setImmediate(resolve)));
    return { store, sent, state, panel, status, open, settle, changed: () => events['fomo:preferences-changed'](), kept: () => JSON.parse(store.fomoCalendar) };
}

const FAVORITES = [{ type: 'event', id: '12', stance: 1 }, { type: 'event', id: '9', stance: -1 }, { type: 'place', id: 'id:748', stance: 1 },
    { type: 'place', id: '40.1,-73.9', stance: 1 }, { type: 'tag', id: 'jazz', stance: 1 }];

test('nothing is sent before the calendar is turned on', async () => {
    const t = setup({ entries: FAVORITES });
    t.changed(); t.open(); await t.settle();
    assert.deepEqual(t.sent, []);
});

test('turning it on sends ids of saved events and places, and nothing else', async () => {
    const t = setup({ entries: FAVORITES });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    assert.deepEqual(t.sent, [{ action: 'save', events: [12], places: [748], withPlaces: false, alert: null }]);
    assert.equal(t.kept().token, 't');
    assert.equal(t.panel.find('open').href, 'webcal://fomo.nyc/calendar/t.ics');
});

test('a later change is sent once, with the key', async () => {
    const t = setup({ entries: FAVORITES });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = FAVORITES.slice(2);
    t.changed(); t.changed(); await t.settle();
    assert.equal(t.sent.length, 2);
    assert.deepEqual([t.sent[1].token, t.sent[1].key, t.sent[1].events], ['t', 'k', []]);
});

test('what could not be sent is sent with the next change', async () => {
    const t = setup({ entries: FAVORITES, answers: [{}, new TypeError('offline')] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = [];
    t.changed(); await t.settle();
    assert.match(t.status.textContent, /Could not reach the server/);
    t.changed(); await t.settle();
    assert.equal(t.sent.length, 3);
});

test('a calendar the server no longer has is forgotten here', async () => {
    const t = setup({ entries: FAVORITES, answers: [{}, { status: 404 }] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.state.entries = [];
    t.changed(); await t.settle();
    assert.equal(t.store.fomoCalendar, undefined);
    assert.ok(t.panel.find('on'));
});

test('turning it off deletes it, and keeps it when the server did not answer', async () => {
    const t = setup({ entries: FAVORITES, answers: [{}, new TypeError('offline'), {}] });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    t.panel.find('off').onclick(); await t.settle();
    assert.match(t.status.textContent, /still on/);
    assert.equal(t.kept().key, 'k');
    t.panel.find('off').onclick(); await t.settle();
    assert.deepEqual(t.sent.at(-1), { action: 'delete', token: 't', key: 'k' });
    assert.equal(t.store.fomoCalendar, undefined);
});

test('the apps offer the link, not webcal: addresses they cannot open', async () => {
    const t = setup({ entries: FAVORITES, userAgent: 'Safari FomoApp/1.0' });
    t.open(); t.panel.find('on').onclick(); await t.settle();
    assert.equal(t.panel.find('open'), undefined);
    assert.ok(t.panel.find('copy'));
});

test('without browser storage there is no panel: the key could not be kept', () => {
    assert.equal(setup({ canPersist: false }).panel, undefined);
});
