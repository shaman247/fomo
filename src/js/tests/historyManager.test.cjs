const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function setup({ mobile = false } = {}) {
    const calls = [], entries = [], frames = [];
    const app = { center: { lat: 40.7, lng: -74 }, zoom: 12, tags: {}, dates: [new Date(2026, 11, 23), new Date(2026, 11, 24)], search: '', location: null, times: null, interests: null, formats: null, neighborhoods: null };
    let onPopState = null;
    const map = {
        getCenter: () => app.center, getZoom: () => app.zoom,
        jumpTo: ({ center: [lng, lat], zoom }) => { app.center = { lat, lng }; app.zoom = zoom; }
    };
    const context = vm.createContext({
        Date, location: { href: '/' }, requestAnimationFrame: fn => frames.push(fn),
        window: {
            addEventListener: (type, fn) => { onPopState = fn; },
            history: { pushState: s => entries.push(s), replaceState: s => { entries[Math.max(entries.length - 1, 0)] = s; } }
        },
        FilterPanelUI: { setTagState: (tag, s) => { app.tags = { ...app.tags, [tag]: s }; }, updateAllTagVisuals: () => calls.push('tag visuals') },
        MapManager: { getCurrentPopup: () => app.location && !mobile ? { remove: () => { app.location = null; calls.push('close'); } } : null },
        MarkerController: { flyToLocationAndOpenPopup: (lat, lng) => { app.location = `${lat},${lng}`; calls.push(`open ${app.location}`); } },
        Sheet: { isDetailMode: () => false, isOpen: () => false, getCurrentSnap: () => 0, close: () => calls.push('sheet close'), snapTo: snap => calls.push(`sheet ${snap}`) }
    });
    for (const [file, name] of [['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/urlParams.js', 'URLParams'], ['core/historyManager.js', 'HistoryManager']]) {
        vm.runInContext(`${fs.readFileSync(path.join(__dirname, '..', file), 'utf8')}\nthis.${name} = ${name};`, context);
    }
    context.Utils.isMobileLayout = () => mobile;
    const history = context.HistoryManager;
    history.init(map, {
        getTagStates: () => app.tags, getSelectedDates: () => app.dates, setDates: dates => { app.dates = dates; app.onDates?.(); },
        getTimes: () => app.times, setTimes: value => { app.times = value; },
        getSelectedLocationKey: () => app.location, getSearchTerm: () => app.search,
        performSearch: term => { app.search = term; calls.push(`search ${term}`); app.onSearch?.(); },
        getInterests: () => app.interests, setInterests: value => { app.interests = value; },
        getFormats: () => app.formats, setFormats: value => { app.formats = value; },
        getNeighborhoods: () => app.neighborhoods, setNeighborhoods: value => { app.neighborhoods = value; },
        updateFilteredEventList: () => calls.push('render dates'), onFilterChange: () => calls.push('render tags')
    });
    const settle = () => frames.splice(0).forEach(fn => fn());
    return { history, app, calls, entries, settle,
        back: (entry = entries[0]) => { calls.length = 0; onPopState({ state: entry }); settle(); return [...calls]; } };
}

test('a step is one entry; repeating it adds none', () => {
    const h = setup();
    assert.equal(h.entries.length, 1, 'the page starts with one');
    h.history.push();
    assert.equal(h.entries.length, 1, 'nothing changed');
    h.app.tags = { Jazz: 'selected', Folk: 'unselected' };
    h.history.push();
    h.history.push();
    assert.equal(h.entries.length, 2);
    assert.deepEqual(JSON.parse(JSON.stringify(h.entries[1].tags)), { Jazz: 'selected' });
});

test('going back renders once, whatever changed (WEB-12)', () => {
    const steps = {
        tags: [h => { h.app.tags = { Jazz: 'selected' }; }, ['tag visuals', 'render tags']],
        times: [h => { h.app.times = ['evening']; }, ['render dates']],
        interests: [h => { h.app.interests = ['a']; }, ['render dates']],
        dates: [h => { h.app.dates = [new Date(2027, 0, 1), new Date(2027, 0, 2)]; }, ['render dates']],
        format: [h => { h.app.formats = ['Concert']; }, ['render dates']],
        area: [h => { h.app.neighborhoods = ['North']; }, ['render dates']],
        both: [h => { h.app.tags = { Jazz: 'selected' }; h.app.dates = [new Date(2027, 0, 1), new Date(2027, 0, 2)]; }, ['tag visuals', 'render dates']],
        neither: [h => { h.app.zoom = 15; }, []]
    };
    for (const [name, [change, expected]] of Object.entries(steps)) {
        const h = setup();
        change(h);
        h.history.push();
        assert.deepEqual(h.back(), expected, name);
        assert.equal(h.app.tags.Jazz ?? 'unselected', 'unselected');
        assert.equal(h.app.dates[0].getDate(), 23, name);
        assert.equal(h.app.zoom, 12);
    }
});

test('going back restores the times after the dates, which bring their own', () => {
    const h = setup();
    h.app.times = null; // Any Time, chosen on today
    h.app.dates = [new Date(2026, 11, 23), new Date(2026, 11, 23)];
    h.history.push();
    h.app.dates = [new Date(2027, 0, 1), new Date(2027, 0, 1)];
    h.history.push();
    h.app.onDates = () => { h.app.times = ['now']; };
    assert.deepEqual(h.back(h.entries[1]), ['render dates']);
    assert.equal(h.app.times, null);
    const { times, ...old } = h.entries[0]; // from before there was a time filter
    h.app.dates = [new Date(2027, 0, 1), new Date(2027, 0, 1)];
    h.back(old);
    assert.deepEqual(h.app.times, ['now'], 'what the dates start with');
});

test('going back opens, swaps or closes the place, and adds no entry of its own', () => {
    const h = setup();
    h.app.location = '40.71,-74.01';
    h.history.push();
    h.app.location = '40.72,-74.02';
    h.history.push();
    assert.deepEqual(h.back(h.entries[1]), ['close', 'open 40.71,-74.01']);
    assert.deepEqual(h.back(h.entries[0]), ['close']);
    assert.equal(h.entries.length, 3);
});

test('handlers that push while an entry is being restored add none', () => {
    const h = setup();
    h.app.search = 'jazz';
    h.history.push();
    h.app.onSearch = () => { h.app.zoom = 14; h.history.push(); };
    assert.deepEqual(h.back(), ['search ']);
    assert.equal(h.entries.length, 2);
    assert.equal(h.history.isRestoring(), false);
    h.app.zoom = 15;
    h.history.push();
    assert.equal(h.entries.length, 3, 'the next step is recorded again');
});

test('a phone goes back to the list at the height it had', () => {
    const h = setup({ mobile: true });
    assert.deepEqual(h.back({ ...h.entries[0], sheet: { mode: 'browse', snap: 0.5 } }), ['sheet 0.5']);
    assert.deepEqual(h.back({ ...h.entries[0], sheet: undefined, bottomSheet: { mode: 'browse', snap: 0.3 } }), ['sheet 0.3'], 'entries from before the rename');
    assert.deepEqual(h.back(), ['sheet close']);
});
