const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { webcrypto, createHash } = require('node:crypto');
const source = path.join(__dirname, '../query');
const copy = v => JSON.parse(JSON.stringify(v));
async function fixture({ corrupt = false, cached = {}, hierarchy = { tags: [] } } = {}) {
    const bodies = {
        'manifest.json': { days: ['2026-09-09'], remainderChunks: [] },
        'tag_hierarchy.json': hierarchy, 'organizers.json': {},
        'events.day0.json': [{ id: 1, name: 'Example', lat: 40, lng: -74, location: 'Hall', tags: [], occurrences: [['2026-09-09', '8pm', null, '']] }],
        'events.day0.desc.json': {}, 'locations.day0.json': [{ id: 1, name: 'Hall', lat: 40, lng: -74, tags: [] }]
    };
    const files = Object.fromEntries(Object.entries(bodies).map(([n, v]) => [n, createHash('sha256').update(JSON.stringify(v)).digest('hex')]));
    const inventory = { version: 1, cityId: 'fixture', revision: 'snapshot1', generatedAt: '2026-09-09T00:00:00Z', files };
    const elements = [], fetched = [];
    const element = id => { const el = { id, children: [], setAttribute() {}, after() {}, append(...items) { this.children.push(...items); }, replaceChildren() { this.children = []; } }; elements.push(el); return el; };
    element('filter-container'); element('logo-menu');
    let moves, renders = 0, failRender = false, pushes = 0;
    const state = { map: { getBounds: () => null, on: (_, fn) => { moves = fn; } }, eventsById: {}, locationsByLatLng: {}, searchTerm: 'old search' };
    const app = { state, elements: { omniSearchInput: { value: 'old search' } }, updateFilteredEventList() { renders++; if (failRender) { failRender = false; throw Error('render failed'); } } };
    const context = vm.createContext({ console, TextEncoder, TextDecoder, URL, btoa, atob, crypto: webcrypto,
        location: { href: 'https://example.test/' }, CustomEvent: class {},
        window: { __CITY__: { cityId: 'fixture', timezone: 'America/New_York' } },
        document: { getElementById: id => elements.find(e => e.id === id), createElement: () => element(), dispatchEvent() {}, documentElement: { classList: { toggle() {} } } },
        FilterPanelUI: { getTagStates: () => ({}) }, FormatSelector: { selection: () => null }, NeighborhoodSelector: { selection: () => null },
        URLParams: { formatDate: String }, DiscoveryRanking: { score: () => 0, revision: () => 1 },
        Interests: { selection: () => null }, TimeSelector: { selection: () => null }, FomoWebMCP: { register: async () => {} }, HistoryManager: { push: () => { pushes++; } }, ToastNotifier: { showToast() {} },
        DataCache: { schemaVersion: 4, get: async url => {
            const value = cached[url.replace('data/', '')];
            return value ? { url, bytes: new TextEncoder().encode(JSON.stringify(value === true ? bodies[url.replace('data/', '')] : value)) } : null;
        } },
        fetch: async url => {
            fetched.push(url);
            const name = url.replace('data/', '').replace('?schema=4', ''); const value = name === 'query-manifest.json' ? inventory : bodies[name];
            const text = JSON.stringify(corrupt && name === 'events.day0.json' ? [] : value);
            return { ok: true, json: async () => JSON.parse(text), arrayBuffer: async () => new TextEncoder().encode(text).buffer };
        }
    });
    for (const file of ['querySchema.js', 'queryCore.js', 'queryGateway.js']) vm.runInContext(fs.readFileSync(path.join(source, file), 'utf8'), context);
    const gateway = vm.runInContext('FomoQueries', context); gateway.init(app); await gateway.load();
    const query = { schemaVersion: 1, cityId: 'fixture', time: { kind: 'all_published' }, groups: [], exclude: [], unknownPolicy: 'separate', sort: { kind: 'earliest' }, view: 'keep' };
    const input = (q = query, id = webcrypto.randomUUID()) => { const c = gateway.getContext(); return { query: q, requestId: id, expectedStateRevision: c.stateRevision, expectedContextRevision: c.contextRevision, catalogRevision: c.catalogRevision, coveragePolicy: 'require_complete' }; };
    return { gateway, query, input, panel: () => elements.findLast(e => e.id === 'structured-search'), state, app, fetched, move: () => moves(), renderFailure: () => { failRender = true; }, stats: () => ({ renders, pushes }) };
}
test('apply is idempotent; conflicting IDs, stale views and cancelled requests do not commit', async () => {
    const { gateway: g, input, move, stats } = await fixture();
    const command = input(); const first = await g.receive({ method: 'apply_query', input: command });
    assert.equal(first.ok, true); assert.equal(first.result.total, 1);
    assert.deepEqual(copy(await g.receive({ method: 'apply_query', input: command })), copy(first));
    assert.equal(stats().pushes, 1);
    assert.equal((await g.receive({ method: 'apply_query', input: { ...command, coveragePolicy: 'allow_partial' } })).error.code, 'request_id_conflict');
    assert.equal((await g.receive({ method: 'apply_query', input: { ...command, requestId: 'stale' } })).error.code, 'stale_state');
    const moved = input(); move();
    assert.equal((await g.receive({ method: 'apply_query', input: moved })).error.code, 'stale_context');
    assert.equal((await g.receive({ method: 'apply_query', input: input() }, { aborted: true })).error.code, 'cancelled');
    assert.equal(stats().pushes, 1);
});
test('invalid, zero-result and incomplete-data queries never silently widen', async () => {
    const f = await fixture(); const { gateway: g, query, input } = f;
    assert.equal((await g.receive({ method: 'apply_query', input: input({ ...query, nearMe: true }) })).error.code, 'invalid_schema');
    assert.equal(g.active(), false);
    const empty = { ...query, groups: [{ anyOf: [{ kind: 'text', fields: ['name'], match: 'phrase', value: 'No such event' }] }] };
    const result = await g.receive({ method: 'apply_query', input: input(empty) });
    assert.equal(result.result.total, 0); assert.deepEqual(copy(g.query()), empty);
    const partial = await fixture({ corrupt: true });
    assert.equal((await partial.gateway.receive({ method: 'apply_query', input: partial.input() })).error.code, 'data_incomplete');
    assert.equal(partial.gateway.active(), false);
});
test('either wording finds a format, and its chip shows the clearer one', async () => {
    const hierarchy = { tags: [], format_groups: { Meetings: ['Service'], Activities: ['Drop-In Service', 'Open Practice'] },
        format_labels: { Service: 'Worship Service', 'Drop-In Service': 'Walk-In Help', 'Open Practice': 'Drop-In Activity' } };
    const find = async (g, text) => (await g.dispatch('lookup_catalog', { kinds: ['format'], text, match: 'exact' })).items.map(r => r.name);
    const chips = async f => {
        const { items: [format] } = await f.gateway.dispatch('lookup_catalog', { kinds: ['format'], text: 'Open Practice', match: 'exact' });
        const query = { ...f.query, groups: [{ anyOf: [{ kind: 'format', id: format.id }] }] };
        assert.equal((await f.gateway.receive({ method: 'apply_query', input: f.input(query) })).ok, true);
        return f.panel().children.filter(el => el.className === 'query-part').map(el => el.children[0].textContent);
    };
    const labelled = await fixture({ hierarchy });
    for (const [text, name] of [['Walk-In Help', 'Drop-In Service'], ['drop-in service', 'Drop-In Service'], ['Worship Service', 'Service'], ['Service', 'Service'], ['Drop-In Activity', 'Open Practice']]) {
        assert.deepEqual(copy(await find(labelled.gateway, text)), [name], text);
    }
    assert.deepEqual(await chips(labelled), ['Drop-In Activity']);
    const { format_labels, ...older } = hierarchy;
    const unlabelled = await fixture({ hierarchy: older });
    assert.deepEqual(copy(await find(unlabelled.gateway, 'Walk-In Help')), []);
    assert.deepEqual(await chips(unlabelled), ['Open Practice']);
});
test('a search from a link is shown in words, each part in the color of its filter', async () => {
    const f = await fixture();
    const shown = async change => {
        assert.equal((await f.gateway.receive({ method: 'apply_query', input: f.input({ ...f.query, ...change }) })).ok, true);
        return f.panel().children.filter(el => el.className === 'query-part').map(el => el.children[0].textContent);
    };
    const days = (startDate, endDateExclusive) => ({ time: { kind: 'windows', windows: [{ kind: 'date_range', startDate, endDateExclusive, timezone: 'America/New_York' }] } });
    assert.deepEqual(await shown(days('2026-09-12', '2026-09-13')), ['Sat, Sep 12']);
    assert.deepEqual(await shown(days('2026-09-12', '2026-09-15')), ['Sep 12–14']);
    assert.deepEqual(await shown(days('2026-09-29', '2026-10-03')), ['Sep 29 – Oct 2']);
    const hours = (start, endExclusive, relation) => ({ time: { kind: 'windows', windows: [{ kind: 'instant_range', start, endExclusive, relation, timezone: 'America/New_York' }] } });
    assert.deepEqual(await shown(hours('2026-09-09T20:00:00-04:00', '2026-09-10T05:30:00-04:00', 'starts')), ['Starting Sep 9, 8pm to 5:30am']);
    assert.deepEqual(await shown(hours('2026-09-09T20:00:00-04:00', '2026-09-11T05:00:00-04:00', 'overlaps')), ['Sep 9, 8pm to Sep 11, 5am']);
    const text = value => ({ kind: 'text', fields: ['name'], match: 'phrase', value });
    assert.deepEqual(await shown({ groups: [{ anyOf: [text('jazz'), text('blues')] }, { anyOf: [{ kind: 'circle', center: { latitude: 40, longitude: -74 }, radiusMeters: 1609.344 }] }], exclude: [text('brunch')] }),
        ['“jazz” or “blues”', 'Within 1 mile of a point', 'Without “brunch”']);
});
test('a rendering failure restores the previous search and revision without history', async () => {
    const { gateway: g, input, state, renderFailure, stats } = await fixture();
    const before = g.getContext().stateRevision; renderFailure();
    assert.equal((await g.receive({ method: 'apply_query', input: input() })).ok, false);
    assert.equal(g.active(), false); assert.equal(g.getContext().stateRevision, before);
    assert.equal(state.searchTerm, 'old search'); assert.equal(stats().pushes, 0);
});
test('manual changes while an apply is pending invalidate its commit', async () => {
    const { gateway: g, input } = await fixture();
    const pending = g.receive({ method: 'apply_query', input: input() });
    g.invalidate();
    assert.equal((await pending).error.code, 'stale_state'); assert.equal(g.active(), false);
});
test('files the map already stored are read from the device; changed ones use the map\'s download URL', async () => {
    const { gateway, fetched } = await fixture({ cached: { 'tag_hierarchy.json': true, 'events.day0.json': true, 'locations.day0.json': [{ id: 'old' }] } });
    assert.equal(gateway.getContext().coverage.complete, true);
    assert.deepEqual(fetched.sort(), ['data/events.day0.desc.json?schema=4', 'data/locations.day0.json?schema=4',
        'data/manifest.json?schema=4', 'data/organizers.json?schema=4', 'data/query-manifest.json', 'data/retired_tags.json']);
});
