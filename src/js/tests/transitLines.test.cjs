const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

const DATA = {
    systems: {
        tube: { name: 'City Tube', short: 'Tube', kind: 'metro', badge: 'routes', routes: { A: '#0039a6', 7: '#f5e663', SX: '#808183' } },
        cross: { name: 'Crosstown', kind: 'metro', badge: 'dots', color: '#004d99', routes: { red: '#d93a30', blue: '#0082c6' } },
        north: { name: 'North Railroad', short: 'North', kind: 'rail', routes: { valley: '#009b3a' } },
        boat: { name: 'Ferry', kind: 'ferry', color: '#00839c', routes: { bay: '#ffd100' } }
    },
    lines: { type: 'FeatureCollection', features: [
        { type: 'Feature', properties: { c: '#0039a6', o: 0, s: 'tube' }, geometry: { type: 'LineString', coordinates: [[0, 0], [0, 1]] } }] },
    // 0.001 of a degree is 111 meters
    stations: [['Main St', 0, 0.001, 'tube', ['A']], ['High St', 0, 0.003, 'tube', ['A']], ['Park', 0, -0.0035, 'tube', ['A', '7']], ['Harbor', 0, 0.02, 'boat', ['bay']],
        ['Depot', 0, 0.0036, 'north', ['valley']], ['Depot 2', 0, 0.0037, 'north', ['valley']], ['Far Rail', 0.1, 0.012, 'north', ['valley']], ['Cross', 0.2, 0.001, 'cross', ['red', 'blue']]]
};

function setup({ url = 'transit.json', stored = null, answers = [DATA] } = {}) {
    const document = createUiDocument(), requests = [], store = new Map(stored ? [['transitLines', stored]] : []);
    const canvas = () => { const context = { measureText: text => ({ width: text.length * 8 }), scale() {}, beginPath() {}, roundRect() {}, fill() {}, fillText() {}, getImageData: (x, y, width, height) => ({ width, height }) };
        return context; };
    const create = document.createElement;
    document.createElement = tag => {
        const element = create(tag);
        if (tag === 'canvas') element.getContext = () => Object.assign(canvas(), { canvas: element });
        return element;
    };
    const theme = { name: 'dark' };
    const { TransitLines, Utils } = load([['core/utils.js', 'Utils'], ['core/colorUtils.js', 'ColorUtils'], ['map/transitLines.js', 'TransitLines']], {
        document, window: {}, __CITY__: { transit: url }, devicePixelRatio: 2, queueMicrotask: fn => fn(), console: { ...console, warn() {} },
        getComputedStyle: () => ({ getPropertyValue: () => ' #123456 ' }),
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value), removeItem: key => store.delete(key) },
        fetch: async (address, options) => {
            requests.push([address, options.priority]);
            const answer = answers.length > 1 ? answers.shift() : answers[0];
            return { ok: Boolean(answer), status: 503, json: async () => answer };
        }
    });
    Utils.getCurrentTheme = () => theme.name;
    const listeners = {}, layers = new Map(), sources = new Map(), images = new Set();
    const map = {
        style: {}, on: (type, fn) => { listeners[type] = fn; }, isStyleLoaded: () => true,
        getLayer: id => layers.get(id), addLayer: (layer, before) => layers.set(layer.id, { ...layer, before, now: {} }),
        getSource: id => sources.get(id), addSource: (id, source) => sources.set(id, source),
        hasImage: id => images.has(id), addImage: id => images.add(id),
        getLayoutProperty: (id, name) => layers.get(id).now[name], setLayoutProperty: (id, name, value) => { layers.get(id).now[name] = value; },
        setPaintProperty: (id, name, value) => { layers.get(id).now[name] = value; }
    };
    return { TransitLines, map, layers, sources, images, listeners, requests, store, theme, settle: () => new Promise(resolve => setImmediate(resolve)) };
}
const at = (lat, lng) => ({ lat, lng });

test('a city without the setting has no transit lines', () => {
    const { TransitLines, map, requests } = setup({ url: '' });
    TransitLines.init(map);
    assert.equal(TransitLines.createNearby(at(0, 0)), null);
    assert.deepEqual([TransitLines.isAvailable(), requests], [false, []]);
});

test('the lines are drawn below the labels, and again after a change of theme', async () => {
    const { TransitLines, map, layers, sources, images, listeners, requests, theme, settle } = setup();
    layers.set('roads-labels-major', { now: {} });
    TransitLines.init(map);
    await settle();
    assert.deepEqual(requests, [['transit.json', 'low']]);
    const own = () => [...layers.keys()].filter(id => id.startsWith('transit-'));
    assert.deepEqual(own(), ['transit-metro', 'transit-rail', 'transit-ferry', 'transit-stop-dot', 'transit-stop']);
    assert.ok(own().every(id => layers.get(id).before === 'roads-labels-major'));
    assert.deepEqual([...layers.get('transit-metro').filter[2][1]], ['tube', 'cross']);
    assert.equal(images.size, 5, 'one picture for each set of lines');
    const color = () => layers.get('transit-metro').now['line-color'][3];
    const dark = color();

    // setStyle drops the layers, their sources and the pictures
    theme.name = 'light';
    [layers, sources, images].forEach(all => all.clear());
    listeners['style.load']();
    assert.equal(own().length, 5);
    assert.notEqual(color(), dark, 'a dark blue is lighter on the dark map');
    assert.equal(requests.length, 1);
});

test('the setting hides the lines, and that is remembered', async () => {
    const { TransitLines, map, layers, store, settle } = setup();
    TransitLines.init(map);
    await settle();
    assert.deepEqual([TransitLines.isAvailable(), TransitLines.isShown()], [true, true]);
    TransitLines.setShown(false);
    assert.equal(TransitLines.isShown(), false);
    assert.ok([...layers.values()].every(layer => layer.now.visibility === 'none'));
    assert.equal(store.get('transitLines'), 'off');
    TransitLines.setShown(true);
    await settle();
    assert.ok([...layers.values()].every(layer => layer.now.visibility === 'visible'));
    assert.equal(store.has('transitLines'), false);

    const next = setup({ stored: 'off' });
    next.TransitLines.init(next.map);
    await next.settle();
    assert.deepEqual([next.requests.length, next.layers.size], [0, 0], 'hidden lines are not loaded');
    next.TransitLines.setShown(true);
    await next.settle();
    assert.deepEqual([next.requests.length, next.layers.size], [1, 5]);
});

test('the lines can be hidden before the map is there', async () => {
    const { TransitLines, map, layers, requests, settle } = setup();
    TransitLines.setShown(false);
    TransitLines.init(map);
    await settle();
    assert.deepEqual([TransitLines.isShown(), layers.size, requests.length], [false, 0, 0]);
});

test('the stops to walk to: the nearest, others with other lines, and railroads about as near', async () => {
    const { TransitLines } = setup();
    await TransitLines.load();
    const names = (lat, lng) => Array.from(TransitLines.nearest(at(lat, lng)), station => station.name);
    assert.deepEqual(names(0, 0), ['Main St', 'Park', 'Depot'], 'High St has the same line as Main St; one stop for each railroad');
    assert.deepEqual(names(0, 0.1), ['Far Rail'], 'a railroad alone may be farther');
    assert.deepEqual(names(0.0195, 0), ['Harbor']);
    assert.deepEqual(names(0.5, 0), []);
});

test('a card names the stops, their lines and the walk, once the file is here', async () => {
    const { TransitLines, settle, requests } = setup({ answers: [null, DATA] });
    assert.equal(TransitLines.createNearby({ lat: null, lng: undefined }), null);
    const failed = TransitLines.createNearby(at(0, 0));
    await settle();
    assert.equal(failed.children.length, 0, 'the card does without');
    const box = TransitLines.createNearby({ lat: '0', lng: '0' });
    assert.equal(box.children.length, 0);
    await settle();
    assert.equal(requests.length, 2, 'the next card asks again');
    assert.deepEqual(box.children.map(line => line.textContent), ['A Main St 2 min walk', 'A7 Park 6 min walk', 'North Railroad Depot 6 min walk']);
    const [blue, yellow] = box.children[1].querySelectorAll('.transit-badge');
    assert.deepEqual([blue.style.color, yellow.style.color, yellow.classList.contains('is-round')], ['#ffffff', '#141310', true]);
    const cross = TransitLines.createNearby(at(0, 0.2)).querySelectorAll('.transit-badge');
    assert.deepEqual(cross.map(badge => [badge.textContent, badge.classList.contains('is-dot')]), [['Crosstown', false], ['', true], ['', true]]);
});
