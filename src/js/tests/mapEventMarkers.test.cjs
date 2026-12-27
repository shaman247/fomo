const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const { createDocument } = require('./helpers/miniDom.cjs');
const { titleVersions } = vm.runInNewContext(`${fs.readFileSync(path.join(__dirname, '../core/utils.js'), 'utf8')}; Utils`);
function harness({ reducedMotion = true } = {}) {
    const images = new Map(), layouts = new Map(), requests = [];
    const layers = new Map(), filters = new Map(), filterCalls = [], featureStates = new Map();
    const dataUpdates = [], styleErrors = [], mapEvents = [];
    const handlers = new Map(), timers = new Map();
    let nextTimer = 0;
    const animationFrames = new Map(), counts = [];
    let now = 0, nextFrame = 0;
    let data, theme = 'light', projectX = 500, renderedMarkers = [], popup = null;
    let promotable = () => true, scale = 1, zooming = false, moving = false;
    const document = createDocument();
    const canvas = document.createElement('canvas');
    canvas.tabIndex = 0;
    document.body.append(canvas);
    const rect = { left: 0, top: 0, right: 1000, bottom: 700 };
    const source = { setData: value => { data = value; dataUpdates.push(value); } };
    // As in MapLibre: layers are drawn with the blending their frame asks for
    const drawn = [];
    class Painter { renderLayer(...args) { drawn.push(`${args[2].id} ${args[4].colorModeForRenderPass().blendFunction}`); } }
    const map = {
        // on(event, layer, fn) is kept apart as "event layer"
        on: (...args) => {
            const fn = args.pop(), name = args.join(' ');
            handlers.set(name, [...(handlers.get(name) || []), fn]);
        }, isStyleLoaded: () => true, getSource: () => source, addSource() {},
        off: (name, fn) => handlers.set(name, (handlers.get(name) || []).filter(other => other !== fn)),
        // Like MapLibre, a query naming a layer the style lacks reports an error and returns nothing.
        queryRenderedFeatures: (...args) => {
            const missing = (args.at(-1)?.layers || []).filter(id => !layers.has(id));
            if (missing.length) { styleErrors.push(`The layer '${missing[0]}' does not exist in the map's style`); return []; }
            return typeof renderedMarkers === 'function' ? renderedMarkers() : renderedMarkers;
        },
        addLayer: layer => layers.set(layer.id, layer), getLayer: id => layers.get(id),
        setPaintProperty() {}, getCanvas: () => Object.assign(canvas, { getBoundingClientRect: () => rect }),
        getBounds: () => ({ contains: () => true }),
        // Longitude -74 is at projectX, latitude 40.7 mid-height
        project: ([lng, lat]) => ({ x: projectX + (lng + 74) * scale, y: 350 - (lat - 40.7) * scale }),
        unproject: ([x, y]) => ({ lng: (x - projectX) / scale - 74, lat: 40.7 - (y - 350) / scale }),
        isZooming: () => zooming, isMoving: () => moving || zooming,
        hasImage: id => images.has(id), listImages: () => [...images.keys()],
        addImage: (id, pixels) => images.set(id, pixels), updateImage: (id, pixels) => images.set(id, pixels),
        removeImage: id => images.delete(id),
        setFeatureState: ({ id }, value) => featureStates.set(id, { ...featureStates.get(id), ...value }),
        setFilter: (id, value) => { filters.set(id, value); filterCalls.push(id); },
        setLayoutProperty: (id, key, value) => layouts.set(`${id} ${key}`, value),
        fire: name => mapEvents.push(name),
        painter: new Painter(),
        style: {}
    };
    // Like MapLibre 5.x, every style call dereferences map.style, which context
    // loss sets to null; a call made then throws as it did on iOS (BL79).
    for (const name of ['getLayer', 'getSource', 'addSource', 'addLayer', 'setPaintProperty', 'setLayoutProperty',
        'setFilter', 'setFeatureState', 'queryRenderedFeatures', 'hasImage', 'listImages', 'addImage', 'updateImage', 'removeImage']) {
        const call = map[name];
        map[name] = (...args) => {
            if (!map.style) throw new TypeError(`null is not an object (evaluating 'this.style.${name}')`);
            return call(...args);
        };
    }
    const starred = { isOpen: false, saved: new Set() };
    const context = vm.createContext({
        window: { devicePixelRatio: 1, matchMedia: () => ({ matches: reducedMotion }) }, innerWidth: 1000, innerHeight: 700,
        HTMLElement: class {},
        // Like MapLibre's popup: new content brings a new, unnamed close button,
        // and takes focus unless focusAfterOpen is off.
        maplibregl: { Popup: class {
            constructor(options) { this.options = { focusAfterOpen: true, ...options }; popup = this; }
            on(name, fn) { this.closed = fn; }
            setLngLat() { return this; }
            addTo() { return this; }
            getElement() { return this.element; }
            setDOMContent(content) {
                if (!this.element) document.body.append(this.element = document.createElement('div'));
                const close = document.createElement('button');
                close.className = 'maplibregl-popup-close-button';
                close.addEventListener('click', () => this.remove());
                this.element.replaceChildren(content, close);
                if (this.options.focusAfterOpen) this.element.querySelector('button').focus();
                return this;
            }
            remove() { this.element.remove(); this.element = null; this.closed(); }
        } },
        performance: { now: () => now },
        setTimeout: (fn, ms) => { timers.set(++nextTimer, fn); return nextTimer; },
        clearTimeout: id => timers.delete(id),
        requestAnimationFrame: fn => { animationFrames.set(++nextFrame, fn); return nextFrame; },
        cancelAnimationFrame: id => animationFrames.delete(id),
        CSS: { escape: value => value },
        SavedView: { isOpen: () => starred.isOpen }, PreferenceUI: { isSaved: event => starred.saved.has(event.id), STAR_PATH: 'M0 0' },
        WebGLRenderingContext: { ZERO: 0, ONE_MINUS_SRC_ALPHA: 771 },
        Analytics: { count: name => counts.push(name) },
        document: Object.assign(document, { getElementById: id => id === 'map-container' ? { getBoundingClientRect: () => rect } : null }),
        Utils: { isMobileLayout: () => false,
            getCurrentTheme: () => theme,
            stripCountryFlagEmoji: value => value, titleVersions,
            parseLocationKey: key => { const [lat, lng] = key.split(',').map(Number); return { lat, lng }; }
        },
        ColorUtils: { oklchHueFromHex: () => 30, oklchToHex: () => '#123456' },
        IconManager: {
            mapSpriteSize: () => 28,
            resolve: event => ({ id: event?.icon_id || event?.emoji || 'fallback', revision: '1' }),
            getColor: () => '#123456',
            prepare: (descriptor, theme, mapSprite) => new Promise(done => requests.push({ descriptor, theme, mapSprite, done }))
        },
        DiscoveryRanking: { score: event => event.score || 0,
            topPlaces: (candidates, limit, pinned = []) => new Set(
                [...new Set([...pinned, ...candidates.map(c => c.key).filter(key => promotable(key))])].slice(0, limit)) }
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../core/formatColors.js'), 'utf8'), context);
    vm.runInContext("FormatColors.configure({Performance:['Concert'], Participatory:['Workshop']}); this.FormatColors = FormatColors", context);
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../map/mapManager.js'), 'utf8'), context);
    const manager = vm.runInContext('MapManager', context); manager.init(map);
    const key = '40.7,-74', locations = { [key]: { name: 'Venue', emoji: '🏛️' } };
    return { manager, document, canvas, mapEvents, popup: () => popup, images, requests, layouts, layers, filters, filterCalls, featureStates, dataUpdates, styleErrors, key, locations, data: () => data,
        setTheme: value => { theme = value; },
        setProjectX: value => { projectX = value; },
        // Which places may have an icon; the others are dots unless pinned
        setPromotable: fn => { promotable = fn; },
        setCamera: value => { ({ zooming = false, moving = false, scale = 1000 } = value); },
        counts, starred, context, map, drawn, Painter,
        setRenderedMarkers: value => { renderedMarkers = value; },
        setStyle: present => { map.style = present ? {} : null; },
        fire: (name, event) => (handlers.get(name) || []).forEach(fn => fn(event)),
        runTimers: () => { const pending = [...timers.values()]; timers.clear(); pending.forEach(fn => fn()); },
        animationFrames,
        advance: ms => {
            now += ms;
            const callbacks = [...animationFrames.values()];
            animationFrames.clear();
            callbacks.forEach(fn => fn(now));
        },
        render: events => manager.updateMarkerData({ [key]: events }, locations, new Map()) };
}
test('icon and primary label follow the same ranked event and filter changes', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }, { id: 2, name: 'Jazz night', icon_id: 'jazz', score: 10 }]);
    const [icon, label] = h.data().features.map(f => f.properties);
    assert.equal(icon.iconImageId, 'icon-jazz-1');
    assert.equal(label.eventLabel, 'Jazz night', 'the name alone, not how many more there are');
    assert.equal(label.locationName, undefined);
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    assert.equal(h.data().features[0].properties.iconImageId, 'icon-paint-1');
    assert.equal(h.data().features[1].properties.eventLabel, 'Painting');
});
test('the marker says which event it shows, for the popup to lead with', () => {
    const h = harness();
    const all = [{ id: 1, name: 'Concert', score: 10 }, { id: 2, name: 'Trivia' }];
    h.render(all);
    assert.equal(h.manager.getMarkerEventId(h.key), 1);
    // The search text narrows what the markers show, not what the popup lists
    h.manager.updateMarkerData({ [h.key]: all }, h.locations, new Map(), { [h.key]: [all[1]] });
    assert.equal(h.manager.getMarkerEventId(h.key), 2);
    assert.equal(h.data().features[1].properties.eventLabel, 'Trivia');
    assert.equal(h.manager.getMarkerEventId('0,1'), null);
});
test("under an open popup the marker keeps the popup's event when scores change", () => {
    const h = harness();
    const events = [{ id: 1, name: 'Lifeboat Mic' }, { id: 2, name: 'Fly, You Fools!' }];
    const draw = (lead, matching = events) => {
        h.manager.updateMarkerData({ [h.key]: events }, h.locations, new Map(), { [h.key]: matching }, lead);
        return [h.manager.getMarkerEventId(h.key), h.data().features[1].properties.eventLabel];
    };
    assert.deepEqual(draw(null), [1, 'Lifeboat Mic']);
    events[1].score = 5; // a like was scored after the markers were drawn; then the click moved the map
    assert.deepEqual(draw({ locationKey: h.key, eventId: 1 }), [1, 'Lifeboat Mic']);
    assert.deepEqual(draw({ locationKey: '0,1', eventId: 1 }), [2, 'Fly, You Fools!'], 'other places are ranked anew');
    assert.deepEqual(draw({ locationKey: h.key, eventId: 1 }, [events[1]]), [2, 'Fly, You Fools!'], 'the search text leaves it out');
    assert.deepEqual(draw(null), [2, 'Fly, You Fools!'], 'closed');
});
test('hover keeps every promoted icon and label in collision placement without refiltering', () => {
    const h = harness(), second = '40.8,-74';
    h.manager.updateMarkerData({ [h.key]: [{ name: 'Painting' }], [second]: [{ name: 'Music' }] },
        { ...h.locations, [second]: { name: 'Another venue' } }, new Map());
    const initialFilter = JSON.stringify(h.filters.get('marker-symbols'));
    h.filterCalls.length = 0;
    for (const key of [second, h.key]) {
        h.manager.highlightLocationByKey(key);
        assert.equal(JSON.stringify(h.filters.get('marker-symbols')), initialFilter);
        assert.ok(!h.filterCalls.includes('marker-symbols'));
        const ids = h.data().features.flatMap((f, id) => f.properties.locationKey === key ? [id] : []);
        assert.equal(ids.length, 2);
        ids.forEach(id => assert.equal(h.featureStates.get(id).hover, true));
    }
    h.manager.clearHoverHighlight();
    assert.ok(!h.filterCalls.includes('marker-symbols'));
    for (const value of h.featureStates.values()) assert.equal(value.hover, false);
    const normal = h.layers.get('marker-symbols');
    assert.equal(normal.layout['icon-ignore-placement'], false);
    const names = h.layers.get('marker-pill');
    assert.ok(!names.layout['text-ignore-placement'] && !names.layout['text-allow-overlap']);
    for (const opacity of [normal.paint['icon-opacity'], names.paint['icon-opacity'], names.paint['text-opacity'],
        h.layers.get('marker-tile').paint['icon-opacity']]) assert.ok(JSON.stringify(opacity).includes('feature-state'));
    assert.equal(h.layers.get('marker-symbols-hover').layout['icon-ignore-placement'], true);
    assert.equal(h.layers.get('marker-pill-on').layout['text-ignore-placement'], true);
});
test('icon and name lie on a tile and a pill, and once more in the color of its event for what is highlighted', () => {
    const h = harness(); h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    assert.deepEqual([...h.layers.keys()], ['marker-dots', 'marker-tile', 'marker-pill', 'marker-symbols',
        'marker-tile-on', 'marker-pill-on', 'marker-symbols-hover', 'marker-hit-targets']);
    const shape = id => { const { width, height, data } = h.images.get(id); return { width, height, corner: data[3], middle: [...data.slice((21 * 42 + 21) * 4, (21 * 42 + 21) * 4 + 4)] }; };
    for (const id of ['marker-tile', 'marker-pill']) assert.deepEqual(shape(id), { width: 42, height: 42, corner: 0, middle: [255, 255, 255, 255] });
    const { FormatColors } = h.context, plain = value => JSON.parse(JSON.stringify(value));
    for (const category of Object.keys(FormatColors.PAPERS)) for (const id of ['marker-tile', 'marker-pill']) {
        const rgb = [1, 3, 5].map(i => parseInt(FormatColors.paper(category).slice(i, i + 2), 16));
        assert.deepEqual(shape(`${id}-${category}`).middle, [...rgb, 255], `${id} of ${category}`);
    }
    // Icon and name know whose color it is
    const [icon, name] = h.data().features.map(feature => feature.properties.formatCategory);
    assert.ok(icon in FormatColors.PAPERS);
    assert.equal(name, icon);
    assert.deepEqual(plain(h.layers.get('marker-tile-on').layout['icon-image']), ['concat', 'marker-tile-', ['get', 'formatCategory']]);
    // An icon feature has no name and so no pill
    assert.deepEqual(plain(h.layers.get('marker-pill-on').layout['icon-image']).slice(2), ['', ['concat', 'marker-pill-', ['get', 'formatCategory']]]);
    h.context.DotDensityLayer = { create: () => ({ id: 'marker-dot-density' }) };
    h.setTheme('dark'); h.manager.applyThemeToLayers();
    assert.deepEqual(shape('marker-tile').middle, [0x3b, 0x3c, 0x42, 255], 'redrawn for the other theme');
});
test('highlighting draws the same artwork again, and a list row brings its own', () => {
    const h = harness(); h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    assert.equal(h.requests.length, 1);
    assert.equal(h.images.get('icon-paint-1').width, 28, 'the placeholder slot has the size of the sprite');
    h.manager.highlightLocationByKey(h.key);
    assert.equal(h.requests.length, 1);
    h.manager.highlightLocationByKey(h.key, { labelEvent: { name: 'Jazz night', icon_id: 'jazz' } });
    assert.ok(JSON.stringify(h.layouts.get('marker-symbols-hover icon-image')).includes('icon-jazz-1'));
    assert.equal(h.requests.at(-1).descriptor.id, 'jazz');
});
test('replacing marker data clears hover on the old sparse label IDs', () => {
    const h = harness(); h.render([{ name: 'Painting' }]);
    h.manager.highlightLocationByKey(h.key);
    h.render([{ name: '' }]);
    assert.equal(h.featureStates.get(0).hover, false);
    assert.equal(h.featureStates.get(1).hover, false);
});
test('list hover switches artwork and name together and clears both overrides', () => {
    const h = harness(); h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    const jazz = { name: 'Jazz night', icon_id: 'jazz', event_type: 'Concert' }, colors = ['marker-tile-on icon-image', 'marker-pill-on icon-image'];
    const category = JSON.stringify(h.context.FormatColors.categoryFor(jazz));
    h.manager.highlightLocationByKey(h.key, { labelEvent: jazz });
    assert.ok(JSON.stringify(h.layouts.get('marker-symbols-hover icon-image')).includes('icon-jazz-1'));
    assert.ok(JSON.stringify(h.layouts.get('marker-pill-on text-field')).includes('Jazz night'));
    for (const id of colors) assert.ok(JSON.stringify(h.layouts.get(id)).includes(category), id);
    h.manager.clearHoverHighlight();
    for (const id of colors) assert.ok(!JSON.stringify(h.layouts.get(id)).includes(category), id);
    assert.ok(!JSON.stringify(h.layouts.get('marker-symbols-hover icon-image')).includes('icon-jazz-1'));
    assert.ok(!JSON.stringify(h.layouts.get('marker-pill-on text-field')).includes('Jazz night'));
});
test('map and hover labels compose accents before layout and truncation', () => {
    const h = harness();
    const event = { id: 1, name: 'Simo\u0301n Willson Quartet', icon_id: 'jazz' };
    h.render([event]);
    assert.equal(h.data().features[1].properties.eventLabel, 'Simón Willson Quartet');
    h.manager.highlightLocationByKey(h.key, { labelEvent: event });
    const hoverText = JSON.stringify(h.layouts.get('marker-pill-on text-field'));
    assert.ok(hoverText.includes('Simón Willson Quartet'));
    assert.ok(!hoverText.includes('\u0301'));
    assert.equal(event.name, 'Simo\u0301n Willson Quartet');

    // This name fits without an ellipsis once its accents are composed.
    h.render([{ ...event, name: 'Cafe\u0301 Cafe\u0301 Cafe\u0301 Cafe\u0301 Cafe\u0301' }]);
    assert.deepEqual(Array.from(h.data().features.slice(1), f => f.properties.eventLabel), ['Café Café Café Café Café']);
});
test('a marker tries the full name, then its shorter titles, and cuts only the last of them', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Harbor Film Club: The Long Way Home (1962)', icon_id: 'film',
        short_titles: ['Harbor Film Club: The Long Way Home', 'The Long Way Home'] }]);
    assert.deepEqual(Array.from(h.data().features.slice(1), f => [f.properties.labelTier, f.properties.eventLabel]), [
        [0, 'Harbor Film Club: The Long Way Home (1962)'], [1, 'Harbor Film Club: The Long Way Home'], [2, 'The Long Way Home']]);
});
test('theme reload discards late sprites from the previous theme', async () => {
    const h = harness(); h.render([{ id: 1, name: 'Go', icon_id: 'game-go' }]);
    const imageId = h.data().features[0].properties.iconImageId;
    const old = h.requests[0];
    h.setTheme('dark'); h.manager.reloadIconImages();
    old.done({ pixels: 'old', accent: '#aaa' }); await Promise.resolve();
    assert.notEqual(h.images.get(imageId), 'old');
    h.requests.at(-1).done({ pixels: 'new', accent: '#bbb' }); await Promise.resolve();
    assert.equal(h.images.get(imageId), 'new');
    assert.equal(h.data().features[0].properties.color, '#bbb');
});
test('offscreen/unpromoted event icons are not eagerly decoded', () => {
    const h = harness(), events = {}, locations = {};
    for (let i = 0; i < 100; i++) {
        const key = `${40 + i / 1000},-74`;
        events[key] = [{ id: i, name: `Event ${i}`, icon_id: `icon${i}` }];
        locations[key] = { name: `Venue ${i}` };
    }
    h.manager.updateMarkerData(events, locations, new Map());
    assert.equal(h.requests.length, 20);
    assert.equal([...h.images.keys()].filter(id => id.startsWith('icon-')).length, 20);
});

test('late artwork updates pixels and accent without replacing data or re-placing labels', async () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    const updates = h.dataUpdates.length, filters = h.filterCalls.length;
    h.requests[0].done({ pixels: 'paint pixels', accent: '#123456' });
    await Promise.resolve();
    assert.equal(h.images.get('icon-paint-1'), 'paint pixels');
    assert.equal(h.featureStates.get(0).accent, '#123456');
    assert.equal(h.dataUpdates.length, updates);
    assert.equal(h.filterCalls.length, filters);

    h.render([{ id: 2, name: 'Music', icon_id: 'music' }]);
    assert.equal(h.featureStates.get(0).accent, null, 'a reused feature ID cannot inherit the previous icon color');
});

test('an old search icon cannot recolor a replacement result', async () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    h.render([{ id: 2, name: 'Music', icon_id: 'music' }]);
    const updates = h.dataUpdates.length;
    h.requests[0].done({ pixels: 'paint pixels', accent: '#123456' });
    await Promise.resolve();
    assert.notEqual(h.featureStates.get(0)?.accent, '#123456');
    assert.equal(h.dataUpdates.length, updates);
});

test('applying marker theme paint does not replace the data source', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    const updates = h.dataUpdates.length;
    h.manager.applyThemeToLayers();
    assert.equal(h.dataUpdates.length, updates);
});

test('late artwork fades its pixels over 150ms without touching marker placement', async () => {
    const h = harness({ reducedMotion: false });
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    const pixels = { width: 28, height: 28, data: new Uint8Array(28 * 28 * 4) };
    pixels.data.set([100, 150, 200, 255]);
    const updates = h.dataUpdates.length, filters = h.filterCalls.length;
    h.requests[0].done({ pixels, accent: '#123456' });
    await Promise.resolve();
    assert.equal(h.images.get('icon-paint-1').data[3], 0);
    h.advance(75);
    assert.deepEqual(Array.from(h.images.get('icon-paint-1').data.slice(0, 4)), [100, 150, 200, 128]);
    assert.equal(pixels.data[3], 255, 'cached pixels must retain their original alpha');
    h.advance(75);
    assert.equal(h.images.get('icon-paint-1'), pixels);
    assert.equal(h.animationFrames.size, 0);
    assert.equal(h.dataUpdates.length, updates);
    assert.equal(h.filterCalls.length, filters);
});

for (const reducedMotion of [false, true]) {
    test(`a marker is not an empty tile while its artwork loads (${reducedMotion ? 'reduced motion' : 'with motion'})`, async () => {
        const h = harness({ reducedMotion });
        h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
        const opacity = () => h.featureStates.get(0)?.iconOpacity;
        assert.equal(opacity(), 0);
        h.manager.refreshPromotedMarkers();
        assert.equal(opacity(), 0, 'nor after the map moved');
        h.requests[0].done({ pixels: { width: 28, height: 28, data: new Uint8Array(28 * 28 * 4).fill(255) }, accent: '#123456' });
        await Promise.resolve();
        if (!reducedMotion) h.advance(150);
        assert.equal(opacity(), 1);
        h.manager.refreshPromotedMarkers();
        assert.equal(opacity(), 1);
        h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
        assert.notEqual(opacity(), 0, 'known artwork is there at once');
    });
}

test('theme reload cancels an in-flight artwork fade', async () => {
    const h = harness({ reducedMotion: false });
    h.render([{ name: 'Painting', icon_id: 'paint' }]);
    const pixels = { width: 28, height: 28, data: new Uint8Array(28 * 28 * 4).fill(255) };
    h.requests[0].done({ pixels, accent: '#123456' });
    await Promise.resolve();
    h.advance(75);
    h.setTheme('dark');
    h.manager.reloadIconImages();
    h.advance(150);
    assert.equal(h.images.get('icon-paint-1').data[3], 0);
    assert.equal(h.animationFrames.size, 0);
});

test('a newly promoted marker fades even when another marker already uses its cached sprite', async () => {
    const h = harness({ reducedMotion: false });
    const event = { name: 'Painting', icon_id: 'paint' };
    h.render([event]);
    const pixels = { width: 28, height: 28, data: new Uint8Array(28 * 28 * 4).fill(255) };
    h.requests[0].done({ pixels, accent: '#123456' });
    await Promise.resolve();
    h.advance(150);
    const second = '40.8,-74';
    h.manager.updateMarkerData({ [h.key]: [event], [second]: [event] },
        { ...h.locations, [second]: { name: 'Second venue' } }, new Map());
    assert.notEqual(h.featureStates.get(0)?.iconOpacity, 0, 'existing marker stays visible');
    assert.equal(h.featureStates.get(1).iconOpacity, 0);
    h.advance(75);
    assert.equal(h.featureStates.get(1).iconOpacity, 0.5);
    assert.equal(h.images.get('icon-paint-1'), pixels, 'the shared sprite must stay fully opaque');
    h.advance(75);
    assert.equal(h.featureStates.get(1).iconOpacity, 1);
    assert.equal(h.requests.length, 1);
});

test('the ranked event decides the color of the dot, and artwork is shared between formats', () => {
    const h = harness();
    const lesson = { id: 1, name: 'Music lesson', icon_id: 'music', event_type: 'Workshop', tags: ['Concert'] };
    h.render([lesson, { id: 2, name: 'Concert', icon_id: 'music', event_type: 'Concert', score: 10 }]);
    assert.equal(h.data().features[0].properties.formatCategory, 'Performance');
    h.render([lesson]);
    assert.equal(h.data().features[0].properties.formatCategory, 'Participatory');
    assert.equal(h.data().features[0].properties.iconImageId, 'icon-music-1');
    assert.equal(h.requests.length, 1);
    const dotPaint = JSON.stringify(h.layers.get('marker-dots').paint['circle-color']);
    assert.ok(dotPaint.includes('formatCategory'));
});
test('long names emit full-to-short label tiers that the hover layer narrows to the longest', () => {
    const h = harness(), name = 'Brooklyn Botanic Garden Chili Pepper Fiesta';
    h.render([{ id: 1, name }]);
    const labels = h.data().features.filter(f => f.properties.labelType === 'expanded').map(f => f.properties);
    assert.deepEqual([...labels.map(l => l.eventLabel)],
        [name, 'Brooklyn Botanic Garden Chili Pepper…', 'Brooklyn Botanic Garden Chili…',
            'Brooklyn Botanic Garden…', 'Brooklyn Botanic…']);
    assert.deepEqual([...labels.map(l => l.labelTier)], [0, 1, 2, 3, 4]);
    // Each location tries its tiers longest first, before any further-south location.
    for (let i = 1; i < labels.length; i++) assert.ok(labels[i].sortKey > labels[i - 1].sortKey);
    assert.ok(labels.at(-1).sortKey < -5000 - 40.69);
    h.manager.highlightLocationByKey(h.key);
    assert.ok(JSON.stringify(h.filters.get('marker-pill-on')).includes('labelTier'));
    h.data().features.forEach((f, id) => assert.equal(h.featureStates.get(id).hover, true));
});
test('short names keep one label and very long names are capped', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Twenty-five characters ok' }]);
    assert.deepEqual([...h.data().features.slice(1).map(f => f.properties.eventLabel)], ['Twenty-five characters ok']);
    h.render([{ id: 1, name: 'Salsa, Bachata & Kizomba Social Night' }]);
    assert.equal(h.data().features.at(-1).properties.eventLabel, 'Salsa, Bachata…', 'cuts drop trailing punctuation');
    h.render([{ id: 1, name: 'x'.repeat(80) }]);
    const labels = h.data().features.slice(1).map(f => f.properties.eventLabel);
    assert.equal(labels[0], 'x'.repeat(56) + '…');
    assert.equal(labels.at(-1), 'x'.repeat(22) + '…');
});
test('labels near the right edge skip tiers that would run off screen', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Brooklyn Botanic Garden Chili Pepper Fiesta' }]);
    assert.ok(!JSON.stringify(h.filters.get('marker-pill')).includes('labelTier'), 'centered labels may use every tier');
    // 300px of room, less what the pill takes at its ends, fits 33 of the stub's 8px characters.
    h.setProjectX(700); h.manager.refreshPromotedMarkers();
    const filter = JSON.stringify(h.filters.get('marker-pill'));
    assert.ok(filter.includes(`["match",["get","locationKey"],"${h.key}",2,0]`), filter);
    h.setProjectX(500); h.manager.refreshPromotedMarkers();
    assert.ok(!JSON.stringify(h.filters.get('marker-pill')).includes('labelTier'));
});
test('promotion refreshes once the camera settles, without waiting for moveend', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Brooklyn Botanic Garden Chili Pepper Fiesta' }]);
    h.setProjectX(700);
    h.fire('move'); h.fire('move');
    assert.ok(!JSON.stringify(h.filters.get('marker-pill')).includes('labelTier'), 'nothing while the camera moves');
    h.runTimers();
    assert.ok(JSON.stringify(h.filters.get('marker-pill')).includes('labelTier'), 'the settled camera refreshes promotion');
    h.filterCalls.length = 0;
    h.fire('move'); h.fire('moveend'); h.runTimers();
    assert.ok(!h.filterCalls.includes('marker-symbols'), 'moveend cancels the pending settle and refilters nothing new');
});
test('a tile that throws while applying feature state is contained and healed with one clean reload', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    class Tile { setFeatureState() { throw new Error('feature index out of bounds'); } }
    const tile = new Tile();
    h.fire('sourcedata', { sourceId: 'basemap', tile: {} });
    assert.throws(() => tile.setFeatureState({}), /out of bounds/, 'only a markers tile installs the guard');
    h.fire('sourcedata', { sourceId: 'markers', tile });
    const reloads = h.dataUpdates.length;
    assert.doesNotThrow(() => { tile.setFeatureState({}); tile.setFeatureState({}); });
    h.runTimers();
    assert.equal(h.dataUpdates.length, reloads + 1, 'two failures in one frame heal with a single setData');
    assert.equal(h.dataUpdates.at(-1), h.data(), 'the heal reloads the current marker data');
    h.fire('sourcedata', { sourceId: 'markers', tile: new Tile() });
    assert.doesNotThrow(() => new Tile().setFeatureState({}), 'the shared prototype is guarded once');
});
test('time to markers fires once, on the first frame that draws marker symbols', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    let calls = 0;
    h.manager.onFirstMarkersRendered(() => { calls++; });
    h.runTimers();
    assert.equal(calls, 0, 'data handed to MapLibre is not yet markers on screen');
    h.fire('render'); h.fire('render');
    h.setRenderedMarkers([{ id: 0 }]);
    h.runTimers();
    assert.equal(calls, 1, 'the trailing check after the last frame sees the drawn markers');
    h.fire('render'); h.runTimers();
    assert.equal(calls, 1, 'reported once');
});
test('time to markers survives a check made while newer data replaces the drawn markers', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    let calls = 0;
    h.manager.onFirstMarkersRendered(() => { calls++; });
    h.setRenderedMarkers(() => { throw new Error('feature index out of bounds'); });
    assert.doesNotThrow(() => h.runTimers());
    assert.equal(calls, 0);
    h.setRenderedMarkers([{ id: 0 }]);
    h.runTimers();
    assert.equal(calls, 1, 'it checks again by itself');
});
test('a lost style makes resize, settle, idle, frame and decode callbacks no-ops until it returns', async () => {
    const h = harness({ reducedMotion: false });
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }, { id: 2, name: 'Jazz night', icon_id: 'jazz', score: 10 }]);
    const pixels = () => ({ width: 28, height: 28, data: new Uint8Array(28 * 28 * 4).fill(255) });
    h.requests[0].done({ pixels: pixels(), accent: '#123456' });
    await Promise.resolve();
    h.advance(75); // the artwork fade is mid-flight when the context goes
    h.manager.highlightLocationByKey(h.key, { labelEvent: { name: 'Painting', icon_id: 'paint' } });
    const lateDecode = h.requests[1];
    h.setStyle(false);
    assert.doesNotThrow(() => {
        h.fire('resize'); h.fire('idle'); h.fire('move'); h.fire('moveend'); h.runTimers();
        h.advance(75);
        h.manager.refreshPromotedMarkers(); h.manager.applyThemeToLayers(); h.manager.reloadIconImages();
        h.manager.highlightLocationByKey(h.key, { labelEvent: { name: 'Jazz night', icon_id: 'jazz' } });
        h.manager.clearHoverHighlight(); h.manager.clearActiveState();
        h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
        h.manager.onFirstMarkersRendered(() => {}); h.fire('render'); h.runTimers();
    });
    lateDecode.done({ pixels: pixels(), accent: '#123456' });
    await Promise.resolve(); await Promise.resolve();
    assert.equal(h.animationFrames.size, 0, 'no frame loop runs without a style');
    // Context restored: the next resize promotes and decodes the artwork again.
    h.setStyle(true);
    const requests = h.requests.length;
    h.fire('resize');
    assert.ok(h.requests.length > requests, 'resize promotes again and decodes the interrupted artwork');
});
test('a click before the marker layers return from a theme swap queries only what exists (BL89)', () => {
    const h = harness();
    h.render([{ id: 1, name: 'Jazz night', icon_id: 'jazz' }]);
    h.manager.setupMarkerInteractions();
    const click = { point: { x: 500, y: 350 }, lngLat: { lng: -74, lat: 40.7 } };
    assert.ok(h.layers.has('marker-hit-targets'), 'rendering adds the marker layers');
    // setStyle() drops every custom layer until _ensureLayers() runs on the next idle.
    h.layers.clear();
    assert.doesNotThrow(() => h.fire('click', click));
    assert.deepEqual(h.styleErrors, []);
    // A partially restored style queries the layers it has.
    h.layers.set('marker-symbols', { id: 'marker-symbols' });
    h.fire('click', click);
    assert.deepEqual(h.styleErrors, []);
    // A lost style (context loss) is a no-op too.
    h.setStyle(false);
    assert.doesNotThrow(() => h.fire('click', click));
});
test('a WebGL context restore re-applies the hover, active and accent states the snapshot drops (BL79)', async () => {
    const h = harness(), second = '40.8,-74';
    h.manager.updateMarkerData({ [h.key]: [{ name: 'Painting', icon_id: 'paint' }], [second]: [{ name: 'Music', icon_id: 'music' }] },
        { ...h.locations, [second]: { name: 'Another venue' } }, new Map());
    const activeId = h.data().features.findIndex(f => f.properties.locationKey === h.key && f.properties.labelType === 'icon');
    const hoverId = h.data().features.findIndex(f => f.properties.locationKey === second && f.properties.labelType === 'icon');
    h.requests[0].done({ pixels: 'paint pixels', accent: '#abcdef' });
    await Promise.resolve();
    h.manager.registerPopupCallback(h.key, () => h.document.createElement('div'));
    h.manager.openPopupAtCoordinates(h.key, [-74, 40.7]);
    h.manager.highlightLocationByKey(second);
    const before = new Map(h.featureStates);
    assert.equal(before.get(activeId).active, true);
    assert.equal(before.get(hoverId).hover, true);
    // MapLibre 6.x restores the lost context by rebuilding the style from a
    // snapshot: same source, layers and filters, but empty feature state.
    h.featureStates.clear();
    h.setStyle(true);
    h.fire('style.load');
    assert.equal(h.featureStates.get(activeId)?.active, true, 'the open popup stays highlighted');
    assert.equal(h.featureStates.get(hoverId)?.hover, true, 'the hovered marker stays hidden in the main layer');
    assert.equal(h.featureStates.get(activeId)?.accent, '#abcdef', 'decoded accents return');
    for (const id of h.data().features.flatMap((f, i) => f.properties.locationKey === h.key ? [i] : [])) {
        assert.equal(h.featureStates.get(id)?.active, true, 'label tiers mirror the icon');
    }
    // Later idles on the same style do not re-apply anything.
    h.featureStates.clear();
    h.fire('idle');
    assert.equal(h.featureStates.size, 0);
});
test('a context restore also catches up on data, hover and popup changes made while the style was gone (BL79)', () => {
    const h = harness(), second = '40.8,-74';
    const both = () => h.manager.updateMarkerData({ [h.key]: [{ name: 'Painting' }], [second]: [{ name: 'Music' }] },
        { ...h.locations, [second]: { name: 'Another venue' } }, new Map());
    both();
    h.manager.highlightLocationByKey(second);
    assert.ok(JSON.stringify(h.filters.get('marker-symbols-hover')).includes(second));
    // The snapshot is taken here; these changes cannot reach the lost style.
    h.setStyle(false);
    h.manager.clearHoverHighlight();
    h.render([{ name: 'Jazz night' }]);
    const latest = h.dataUpdates.length;
    h.featureStates.clear();
    h.setStyle(true);
    h.fire('idle');
    assert.equal(h.dataUpdates.length, latest + 1, 'the restored source gets the current marker data');
    assert.equal(h.data().features.length, 2);
    assert.ok(!JSON.stringify(h.filters.get('marker-symbols-hover')).includes(second), 'the cleared hover leaves the hover layer');
    assert.ok(JSON.stringify(h.filters.get('marker-symbols')).includes(h.key), 'promotion is re-filtered for the current data');
    assert.equal(h.featureStates.get(0)?.hover, undefined);
});

// Opens a popup for a place the way a list row or marker does
function openPopup(h, key = h.key) {
    h.manager.registerPopupCallback(key, () => {
        const content = h.document.createElement('div');
        content.append(h.document.createElement('button'));
        return content;
    });
    h.manager.openPopupAtCoordinates(key, [-74, 40.7]);
    return h.popup();
}
function add(h, tag, parent = h.document.body, attributes = {}) {
    const el = h.document.createElement(tag);
    for (const [name, value] of Object.entries(attributes)) el.setAttribute(name, value);
    parent.append(el);
    return el;
}
const escape = h => h.document.dispatch('keydown', { key: 'Escape', preventDefault() {} });

test('Escape closes the popup and returns focus to what opened it', () => {
    const h = harness();
    h.manager.setupMarkerInteractions();
    const row = add(h, 'button');
    row.focus();
    const popup = openPopup(h);
    assert.ok(popup.element.contains(h.document.activeElement), 'opening moves focus into the popup');
    assert.equal(popup.options.focusAfterOpen, false, 'not by MapLibre, which scrolls the map for it');
    assert.equal(popup.element.querySelector('.maplibregl-popup-close-button').getAttribute('aria-label'), 'Close popup');
    escape(h);
    assert.equal(h.manager.getCurrentPopup(), null);
    assert.equal(h.document.activeElement, row);
    assert.deepEqual(h.mapEvents.filter(name => name.startsWith('popup')), ['popupopen', 'popupclose']);
    assert.doesNotThrow(() => escape(h), 'with no popup, Escape does nothing');
});

test('Escape leaves the popup open while something above it, or a text field, takes the key', () => {
    const h = harness();
    h.manager.setupMarkerInteractions();
    openPopup(h);
    const layers = [add(h, 'dialog', undefined, { open: '' }),
        add(h, 'div', undefined, { class: 'flatpickr-calendar open' }),
        add(h, 'button', undefined, { id: 'logo-container', 'aria-expanded': 'true' }),
        add(h, 'button', undefined, { popovertarget: 'tag-selector-panel', 'aria-expanded': 'true' })];
    for (const layer of layers) {
        escape(h);
        assert.ok(h.manager.getCurrentPopup(), layer.getAttribute('class') || layer.tagName);
        layer.remove();
    }
    const input = add(h, 'input');
    input.focus();
    escape(h);
    assert.ok(h.manager.getCurrentPopup());
    input.remove();
    escape(h);
    assert.equal(h.manager.getCurrentPopup(), null);
});

test('a group left open inside a closed filter panel does not keep Escape from the popup', () => {
    const h = harness();
    h.manager.setupMarkerInteractions();
    const controls = add(h, 'div', add(h, 'div', undefined, { id: 'filter-container' }), { class: 'selector-controls' });
    add(h, 'button', controls, { popovertarget: 'tag-selector-panel', 'aria-expanded': 'false' });
    add(h, 'button', add(h, 'div', controls), { 'aria-expanded': 'true' });
    openPopup(h);
    let used = false;
    h.document.dispatch('keydown', { key: 'Escape', preventDefault() { used = true; } });
    assert.equal(h.manager.getCurrentPopup(), null);
    assert.ok(used, 'or the list behind the popup closes on the same press');
});

test('focus returns to the rebuilt list row, or to the map when nothing is left to return to', () => {
    const h = harness();
    h.manager.setupMarkerInteractions();
    const list = add(h, 'div', undefined, { id: 'results-container' });
    const row = add(h, 'button', list, { 'data-event-id': '7' });
    row.focus();
    openPopup(h);
    row.remove();
    const rebuilt = add(h, 'button', list, { 'data-event-id': '7' });
    escape(h);
    assert.equal(h.document.activeElement, rebuilt);

    openPopup(h);
    rebuilt.remove();
    escape(h);
    assert.equal(h.document.activeElement, h.canvas);
});

test('focus that has already moved on stays where it is when the popup closes', () => {
    const h = harness();
    h.manager.setupMarkerInteractions();
    const elsewhere = add(h, 'button');
    const popup = openPopup(h);
    elsewhere.focus();
    popup.remove();
    assert.equal(h.document.activeElement, elsewhere);
});

test('new content for an open popup does not take focus', () => {
    const h = harness();
    const input = add(h, 'input');
    const popup = openPopup(h);
    input.focus();
    h.manager.setPopupContent(popup, h.document.createElement('div'));
    assert.equal(h.document.activeElement, input);
    assert.equal(popup.element.querySelector('.maplibregl-popup-close-button').getAttribute('aria-label'), 'Close popup');
});

test('moving to another place is one step: no close event for the popup it replaces (WEB-12)', () => {
    const h = harness(), second = '40.8,-74';
    h.manager.setupMarkerInteractions();
    h.manager.updateMarkerData({ [h.key]: [{ name: 'Painting' }], [second]: [{ name: 'Music' }] },
        { ...h.locations, [second]: { name: 'Another venue' } }, new Map());
    const row = add(h, 'button');
    row.focus();
    const first = openPopup(h);
    openPopup(h, second);
    assert.equal(first.element, null);
    assert.deepEqual(h.mapEvents.filter(name => name.startsWith('popup')), ['popupopen', 'popupopen']);
    const active = [...h.data().features].flatMap((f, id) => h.featureStates.get(id)?.active && f.properties.labelType === 'icon' ? [f.properties.locationKey] : []);
    assert.deepEqual(active, [second], 'only the new place is highlighted');
    escape(h);
    assert.equal(h.document.activeElement, row, 'the first opener is still where focus returns');

    // A place with nothing to show closes the popup like any other close
    openPopup(h);
    h.mapEvents.length = 0;
    h.manager.openPopupAtCoordinates('1,1', [1, 1]);
    assert.deepEqual(h.mapEvents, ['popupclose']);
    assert.equal(h.manager.getCurrentPopup(), null);
});

test("labels give way to the open place's label, and a hover never re-sorts them (UX-14)", () => {
    const h = harness(), second = '40.8,-74';
    h.manager.setupMarkerInteractions();
    h.manager.updateMarkerData({ [h.key]: [{ name: 'Painting' }], [second]: [{ name: 'Music' }] },
        { ...h.locations, [second]: { name: 'Another venue' } }, new Map());
    const order = () => JSON.stringify(h.layouts.get('marker-pill symbol-sort-key'));
    const byPlace = order();
    openPopup(h);
    const withOpen = order();
    assert.notEqual(withOpen, byPlace);
    assert.ok(withOpen.includes(h.key));
    h.manager.highlightLocationByKey(second);
    assert.equal(order(), withOpen);
    h.manager.clearHoverHighlight();
    escape(h);
    assert.equal(order(), byPlace);
});

// Two dots 30px apart, 40.7,-74 at (500, 350), and an icon 100px east
function dotHarness() {
    const h = harness(), near = '40.7,-73.97', icon = '40.7,-73.9';
    h.near = near;
    h.icon = icon;
    h.setPromotable(key => key === icon);
    h.setCamera({});
    h.manager.setupMarkerInteractions();
    h.renderDots = (keys = [h.key, near, icon]) => {
        const callbacks = new Map(keys.map(key => [key, () => h.document.createElement('div')]));
        h.manager.updateMarkerData(Object.fromEntries(keys.map(key => [key, [{ name: `Event at ${key}`, icon_id: `art${key}` }]])),
            Object.fromEntries(keys.map(key => [key, { name: 'Venue' }])), callbacks);
    };
    h.renderDots();
    const at = (x, y) => ({ point: { x, y }, lngLat: { lng: -74 + (x - 500) / 1000, lat: 40.7 - (y - 350) / 1000 } });
    h.press = pointerType => h.document.dispatch('pointerdown', { pointerType });
    h.click = (x, y = 350) => { h.press('mouse'); h.fire('click', at(x, y)); };
    // Its click only: opening waits for a possible second tap
    h.tapNow = (x, y = 350) => { h.press('touch'); h.fire('click', at(x, y)); };
    h.tap = (x, y) => { h.tapNow(x, y); h.runTimers(); };
    h.moveTo = (x, y = 350) => {
        h.canvas.dispatch('pointermove', { pointerType: 'mouse' });
        h.fire('mousemove', at(x, y));
        h.advance(16);
    };
    h.open = () => h.manager.getCurrentPopupLocationKey();
    h.promotedDots = () => JSON.stringify(h.filters.get('marker-dots'));
    return h;
}

test('a click near a dot opens the nearest place, pinned as an icon until it closes', () => {
    const h = dotHarness();
    h.click(508);
    assert.equal(h.open(), h.key);
    assert.deepEqual(h.counts, ['dot_tap']);
    assert.deepEqual(h.mapEvents.filter(name => name.startsWith('popup')), ['popupopen']);
    assert.ok(h.promotedDots().includes(h.key), 'the open place is an icon, no longer a dot');
    assert.ok(JSON.stringify(h.filters.get('marker-symbols-hover')).includes(h.key));
    h.click(523);
    assert.equal(h.open(), h.near, 'the mouse can go straight to another dot');
    escape(h);
    assert.ok(!h.promotedDots().includes(h.near), 'a dot again once closed');
});

test('a click out of reach of a dot is a click on the empty map', () => {
    const h = dotHarness();
    h.click(510);
    assert.equal(h.open(), null);
    let dismissed = 0;
    h.context.Sheet = { isOpen: () => true, isDetailMode: () => false, dismissToMini: () => { dismissed++; } };
    h.click(510);
    assert.equal(dismissed, 1);
    h.click(505);
    assert.equal(dismissed, 1, 'a click on a dot leaves the list open');
    assert.equal(h.open(), h.key);
    assert.deepEqual(h.counts, ['dot_tap']);
});

test('an icon or label under the click wins over a closer dot', () => {
    const h = dotHarness();
    h.setRenderedMarkers([{ properties: { locationKey: h.icon }, geometry: { coordinates: [-73.9, 40.7] } }]);
    h.click(500);
    assert.equal(h.open(), h.icon);
    assert.deepEqual(h.counts, []);
});

test('a dot opens from the places on the map now, whatever is still drawn', () => {
    const h = dotHarness();
    h.renderDots([h.near, h.icon]);
    h.click(500);
    assert.equal(h.open(), null, 'filtered out');
    // Filtered out between the tap and its opening
    h.renderDots();
    h.tapNow(500);
    h.renderDots([h.near, h.icon]);
    h.runTimers();
    assert.equal(h.open(), null);
    assert.deepEqual(h.counts, []);
    // No marker layers during a theme swap: neither icons nor dots are there to hit
    h.renderDots();
    h.layers.clear();
    h.click(500);
    assert.equal(h.open(), null);
});

test('a finger reaches further than a mouse, and only closes while something is open', () => {
    const h = dotHarness();
    h.tap(480);
    assert.equal(h.open(), h.key);
    h.tap(530);
    assert.equal(h.open(), h.key, "the popup's own handler closes it; the dot under the tap stays shut");
    h.popup().remove();
    let dismissed = 0;
    const sheet = { open: true, isOpen: () => sheet.open, isDetailMode: () => false, dismissToMini: () => { dismissed++; } };
    h.context.Sheet = sheet;
    h.context.Utils.isMobileLayout = () => true;
    h.tap(500);
    assert.equal(dismissed, 1, "the phone's list closes");
    assert.equal(h.open(), null);
    h.context.Utils.isMobileLayout = () => false;
    h.tap(500);
    assert.equal(h.open(), h.key, 'the list docked beside a wide map is not in the way');
    h.popup().remove();
    sheet.open = false;
    const panel = add(h, 'button', undefined, { popovertarget: 'tag-selector-panel', 'aria-expanded': 'true' });
    h.press('touch');
    panel.setAttribute('aria-expanded', 'false'); // light dismiss, before the click arrives
    h.fire('click', { point: { x: 500, y: 350 }, lngLat: { lng: -74, lat: 40.7 } });
    h.runTimers();
    assert.equal(h.open(), null, 'the tap that closed a filter panel does no more');
    const search = add(h, 'input');
    search.focus();
    h.tap(500);
    assert.equal(h.open(), null, 'nor the one that puts the keyboard away');
    search.remove();
    h.canvas.focus();
    h.press('touch');
    h.fire('contextmenu');
    h.fire('click', { point: { x: 500, y: 350 }, lngLat: { lng: -74, lat: 40.7 } });
    h.runTimers();
    assert.equal(h.open(), null, 'a long press is not a tap');
    h.tap(500);
    assert.equal(h.open(), h.key);
});

test('dots drawn by the dark density layer open like the light ones', () => {
    const h = dotHarness();
    let drawn;
    h.context.DotDensityLayer = { create: getData => { drawn = getData; return { id: 'marker-dot-density' }; } };
    h.setTheme('dark');
    h.manager.applyThemeToLayers();
    const { places, promoted } = drawn();
    const dots = places.filter(place => !promoted.has(place.key));
    assert.deepEqual([...dots.map(place => place.key)], [h.key, h.near]);
    for (const { key, coordinates: [lng] } of dots) {
        h.click(500 + (lng + 74) * 1000);
        assert.equal(h.open(), key);
        escape(h);
    }
});

test('a tap shows its dot at once and opens it unless a second tap zooms the map', () => {
    const h = dotHarness();
    h.tapNow(500);
    assert.equal(h.open(), null);
    assert.ok(JSON.stringify(h.filters.get('marker-symbols-hover')).includes(h.key));
    h.runTimers();
    assert.equal(h.open(), h.key);
    h.popup().remove();

    h.tapNow(500);
    h.press('touch');
    assert.ok(!JSON.stringify(h.filters.get('marker-symbols-hover')).includes(h.key));
    h.setCamera({ zooming: true });
    h.fire('click', { point: { x: 500, y: 350 }, lngLat: { lng: -74, lat: 40.7 } });
    h.runTimers();
    assert.equal(h.open(), null);
    assert.deepEqual(h.counts, ['dot_tap']);
});

test('the mouse gets the pointer cursor on a dot at once, and its icon and name after resting there', () => {
    const h = dotHarness();
    const promoted = JSON.stringify(h.filters.get('marker-symbols'));
    const highlighted = () => JSON.stringify(h.filters.get('marker-symbols-hover'));
    h.filterCalls.length = 0;
    h.moveTo(504);
    assert.equal(h.canvas.style.cursor, 'pointer');
    assert.deepEqual(h.filterCalls, [], 'passing over a dot leaves the layers alone');
    h.runTimers();
    assert.ok(highlighted().includes(h.key));
    assert.equal(JSON.stringify(h.filters.get('marker-symbols')), promoted, 'no icon gives up its place');
    assert.ok(!h.filterCalls.includes('marker-dots'));
    assert.equal(h.requests.at(-1).descriptor.id, `art${h.key}`, 'its highlighted artwork is loaded');
    // The highlight's own icon covers the next dot, which stays reachable
    h.setRenderedMarkers([{ properties: { locationKey: h.key }, geometry: { coordinates: [-74, 40.7] } }]);
    h.moveTo(523);
    h.moveTo(524); // the first dot's icon stays drawn for a few frames
    assert.equal(h.canvas.style.cursor, 'pointer');
    h.runTimers();
    assert.ok(highlighted().includes(h.near));
    assert.ok(!highlighted().includes(h.key));
    h.setRenderedMarkers([]);
    h.moveTo(515);
    assert.equal(h.canvas.style.cursor, '');
    assert.ok(!highlighted().includes(h.near));
    assert.equal(h.featureStates.get(1).hover, false);
});

test('dots do not react to the mouse on an icon, while the map moves, or to the mouse events of a tap', () => {
    const h = dotHarness();
    const hover = (x = 500) => { h.moveTo(x); h.runTimers(); return h.canvas.style.cursor; };
    assert.equal(hover(), 'pointer');
    h.fire('movestart');
    assert.equal(h.canvas.style.cursor, '');
    h.setCamera({ moving: true });
    assert.equal(hover(), '');
    h.setCamera({});
    const label = { properties: { locationKey: h.icon }, geometry: { coordinates: [-73.9, 40.7] } };
    // From a dot onto an icon or anywhere on its name: at once, and the dot under it stays a dot
    assert.equal(hover(), 'pointer');
    h.setRenderedMarkers([label]);
    h.moveTo(500);
    assert.equal(h.canvas.style.cursor, 'pointer');
    assert.equal(h.featureStates.get(2).hover, true);
    h.runTimers();
    assert.equal(h.featureStates.get(0).hover, false);
    h.setCamera({ moving: true });
    h.moveTo(501);
    assert.equal(h.featureStates.get(2).hover, true, 'also while the map moves');
    h.setRenderedMarkers([]);
    h.moveTo(502);
    assert.equal(h.canvas.style.cursor, '');
    assert.equal(h.featureStates.get(2).hover, false);
    h.setCamera({});
    h.setRenderedMarkers([label]);
    h.moveTo(500);
    h.fire('mouseout');
    assert.equal(h.canvas.style.cursor, '');
    assert.equal(h.featureStates.get(2).hover, false);
    h.setRenderedMarkers([]);
    h.press('touch');
    h.fire('mousemove', { point: { x: 500, y: 350 } });
    h.advance(16);
    assert.equal(h.canvas.style.cursor, '');
    assert.equal(hover(), 'pointer');
    h.fire('mouseout');
    assert.equal(h.canvas.style.cursor, '');
});

test('the water layer takes the land away, and other layers are drawn as usual', () => {
    const h = harness();
    class Mode { constructor(blendFunction) { this.blendFunction = blendFunction; } }
    const frame = { colorModeForRenderPass: () => new Mode([1, 771]) };
    const draw = (painter, id) => painter.renderLayer(painter, {}, { id }, [], frame);
    draw(h.map.painter, 'landuse-park');
    draw(h.map.painter, 'water');
    draw(h.map.painter, 'roads-major');
    // A restored WebGL context comes with a new painter
    h.manager.init(Object.assign(h.map, { painter: new h.Painter() }));
    draw(h.map.painter, 'water');
    draw(h.map.painter, 'roads-major');
    assert.deepEqual(h.drawn, ['landuse-park 1,771', 'water 0,771', 'roads-major 1,771', 'water 0,771', 'roads-major 1,771']);
});

test('the map styles and MapLibre have what that needs', () => {
    const src = path.join(__dirname, '../..');
    for (const theme of ['dark', 'light']) {
        const { layers } = JSON.parse(fs.readFileSync(path.join(src, `data/map-style-${theme}.json`), 'utf8'));
        const ids = layers.map(layer => layer.id), at = ids.indexOf('water');
        assert.ok(ids.every((id, i) => !/^(earth|landuse)/.test(id) || i < at), 'above the parks, for their lakes');
        assert.ok(ids.every((id, i) => !/^(roads|buildings|place)/.test(id) || i > at), 'below bridges and piers');
        // Opaque fills are drawn in a pass without blending; rivers are in the data as center lines too
        assert.ok(layers[at].paint['fill-opacity'] < 1 && layers[at].paint['fill-opacity'] > 0.99);
        assert.match(JSON.stringify(layers[at].filter), /geometry-type.*Polygon/);
    }
    // After an update of MapLibre, look whether rivers and lakes still have the color of open water
    const library = fs.readFileSync(path.join(src, 'vendor/maplibre-gl.mjs'), 'utf8');
    assert.match(library, /this\.renderLayer\(this,\w+,\w+,\w+,\w+\)/);
    assert.match(library, /colorModeForRenderPass\(\)\{/);
});

test('what is saved has a picture of its own, with the star', () => {
    const h = harness();
    h.starred.saved.add(1);
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    assert.equal(h.data().features[0].properties.iconImageId, 'icon-paint-1-saved');
    h.starred.saved.clear();
    h.render([{ id: 1, name: 'Painting', icon_id: 'paint' }]);
    assert.equal(h.data().features[0].properties.iconImageId, 'icon-paint-1');
});
