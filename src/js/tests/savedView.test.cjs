// The saved events on the map and in the list: what is in it, and that everything comes back after it.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, fixedDate } = require('./helpers/uiHarness.cjs');

const KEY = 'fomo.interests.v1:test';

// Saturday 2026-12-26, 8:30pm in New York
function setup(saved, { missing = null, isPhone = false, canPersist = true } = {}) {
    const document = createUiDocument(), log = [], onMap = {}, onDocument = {};
    const root = document.createElement('html');
    document.documentElement = root;
    document.dispatchEvent = e => (onDocument[e.type] || []).forEach(fn => fn(e));
    document.addEventListener = (type, fn) => { (onDocument[type] ||= []).push(fn); };
    const make = (tag, id) => {
        const el = document.createElement(tag);
        el.id = id;
        if (id === 'saved-button') el.append(document.createElement('span'));
        document.body.append(el);
        return el;
    };
    const parts = Object.fromEntries([['button', 'list-toggle'], ['button', 'saved-button'], ['button', 'saved-close'], ['button', 'logo-container']]
        .map(([tag, id]) => [id, make(tag, id)]));
    document.getElementById = id => parts[id];
    const item = document.createElement('button');
    item.setAttribute('data-open-saved', '');
    document.body.append(item);

    const store = new Map([[KEY, JSON.stringify(saved)]]);
    const env = { missing, isListOpen: false, isDetail: false, popup: null, term: 'jazz', isInView: false, isRestoring: false, hasCalendar: false };
    const app = { isInitialLoad: false, eventsById: {}, allEvents: [], locationsByLatLng: { '40,-74': { id: 7, name: 'Main Hall', address: '1 Main St' } },
        map: { on: (type, fn) => { onMap[type] = fn; }, once: (type, fn) => { onMap[type] = fn; }, easeTo: to => log.push(`to ${to.zoom}`),
            getCenter: () => 'center', getZoom: () => 12, getBearing: () => 0, getPitch: () => 0 } };
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/schedule.js', 'Schedule'], ['ui/eventTimes.js', 'EventTimes'],
        ['data/discoveryRanking.js', 'DiscoveryRanking'], ['ui/preferenceUI.js', 'PreferenceUI'], ['ui/savedView.js', 'SavedView']], {
        document, Date: fixedDate('2026-12-27T01:30:00Z'), location: { host: 'test' }, FormatColors: { categoryFor: () => 'Other' },
        window: { addEventListener() {}, matchMedia: () => ({ matches: isPhone, addEventListener() {} }) },
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => { if (!canPersist) throw new Error('off'); store.set(key, value); } },
        CustomEvent: class { constructor(type, { detail } = {}) { Object.assign(this, { type, detail }); } },
        DataLoader: { missingParts: () => env.missing },
        Analytics: { count: name => log.push(`count ${name}`) },
        ToastNotifier: { showToast: text => log.push(`toast ${text}`) },
        HistoryManager: { push: () => log.push('push'), replace: () => log.push('replace'), isRestoring: () => env.isRestoring },
        MarkerController: { invalidateLabels() {} },
        MapManager: { getCurrentPopup: () => env.popup },
        Sheet: { isOpen: () => env.isListOpen, isDetailMode: () => env.isDetail, open: () => { env.isListOpen = true; }, close: () => { env.isListOpen = false; },
            dismissToMini: () => { env.isListOpen = false; }, closeDetail: () => { env.isDetail = false; } },
        SavedCalendar: { init: () => [document.createElement('details'), document.createElement('p')], isOn: () => env.hasCalendar }
    });
    const U = ctx.Utils, F = ctx.SavedView;
    const occ = (day, from = '', to = '', lastDay = day) => ({
        start: U.parseDateInZone(day, from), end: U.parseDateInZone(lastDay, to || from), originalStartTime: from, originalEndTime: to
    });
    const addEvent = (id, name, ...occurrences) => {
        const event = app.eventsById[id] = { id, name, locationKey: '40,-74', occurrences };
        app.allEvents.push(event);
    };
    F.init({ getState: () => app, getSearchTerm: () => env.term, setSearchTerm: term => { env.term = term; },
        render: () => { log.push('render'); F.collect(); }, showOnMap: events => log.push(`show ${events.length}`), isOnMap: () => env.isInView, announce: text => log.push(text) });
    const part = key => F.list().parts.find(p => p.key === key);
    return { F, U, app, env, log, occ, addEvent, part, root, onMap, button: parts['saved-button'], exit: parts['saved-close'], item, document,
        D: ctx.DiscoveryRanking, stored: () => JSON.parse(store.get(KEY)), over: () => part('gone')?.items[0].el.textContent };
}
const event = (id, label) => ({ type: 'event', id: String(id), label, stance: 1 });

test('it holds the saved events whenever they are, with the dates that are not over', () => {
    const t = setup([event(1, 'Far'), event(2, 'Weekly'), { ...event(3, 'Dull'), stance: -1 }, { type: 'place', id: 'id:7', label: 'Main Hall', stance: 1 }, { type: 'tag', id: 'jazz', label: 'Jazz', stance: 1 }]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.addEvent(2, 'Weekly', t.occ('2026-12-20', '7pm'), t.occ('2026-12-27', '7pm'), t.occ('2027-01-03', '7pm'));
    t.addEvent(3, 'Dull', t.occ('2026-12-27', '7pm'));
    assert.deepEqual([t.F.collect(), t.F.list(), t.F.countText()], [null, null, null], 'nothing while it is closed');
    t.button.click();
    const { events, parts } = t.F.list();
    assert.deepEqual([...events.map(e => `${e.id}: ${e.matching_occurrences.length}`)], ['1: 1', '2: 2']);
    assert.equal(t.app.eventsById[2].matching_occurrences, undefined, 'the event itself is left alone');
    assert.deepEqual([parts.length, t.F.countText()], [0, '2 events']);
});

test('what is over or gone is kept apart, and cleared together', () => {
    const t = setup([event(1, 'Matinee — Main Hall'), event(2, 'Part 1 — The End — Old Hall'), event(3, 'Tonight')]);
    t.addEvent(1, 'Matinee', t.occ('2026-12-26', '2pm', '3pm'));
    t.addEvent(3, 'Tonight', t.occ('2026-12-26', '9pm'));
    t.button.click();
    assert.deepEqual([t.part('gone').label, t.part('gone').count], ['Over or no longer listed', 2]);
    assert.equal(t.over(), 'MatineeEnded today, 2pm · Main HallPart 1 — The EndOld Hall');
    const before = t.stored();
    assert.equal(t.part('gone').action.label, 'Clear');
    t.part('gone').action.run();
    t.F.collect();
    assert.deepEqual(t.stored(), [event(3, 'Tonight')]);
    assert.deepEqual([t.over(), t.part('gone').action.label], ['Cleared 2 events.', 'Undo']);
    t.part('gone').action.run();
    t.F.collect();
    assert.deepEqual(new Set(t.stored().map(e => e.label)), new Set(before.map(e => e.label)));
    assert.equal(t.part('gone').count, 2);
});

test('nothing is called gone while events are loading', () => {
    const t = setup([event(1, 'Far — Main Hall'), event(2, 'Gone — Old Hall')], { missing: 'events' });
    t.button.click();
    assert.equal(t.part('waiting').items[0].el.textContent, '2 more events not loaded yet.');
    assert.deepEqual([t.part('gone'), t.F.isWaiting()], [undefined, true]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.env.missing = 'details'; // only descriptions are still missing
    t.F.collect();
    assert.equal(t.part('waiting'), undefined);
    assert.deepEqual([t.over(), t.F.list().events.length], ['GoneOld Hall', 1]);
});

test('a star cleared by mistake can be set again until they are closed', () => {
    const t = setup([event(1, 'Tonight'), event(2, 'Far')]);
    t.addEvent(1, 'Tonight', t.occ('2026-12-26', '9pm'));
    t.addEvent(2, 'Far', t.occ('2027-02-12', '8pm'));
    t.button.click();
    t.D.remove('event', '1');
    assert.deepEqual([...t.F.collect().map(e => e.id)].sort(), [1, 2]);
    assert.equal(t.button.querySelector('span').textContent, '1', 'the number is right at once');
    t.button.click(); t.button.click();
    assert.deepEqual([...t.F.collect().map(e => e.id)], [2]);
});

test('opening it puts the search away and shows all that is saved; closing it brings everything back', () => {
    const t = setup([event(1, 'Far')]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.item.click();
    assert.deepEqual([t.env.term, t.env.isListOpen, t.root.classList.contains('saved-active'), t.button.getAttribute('aria-pressed')], ['', true, true, 'true']);
    assert.deepEqual(t.log, ['count favorites_view', 'render', 'push', 'show 1', 'Saved: 1 event']);
    t.onMap.moveend();
    assert.equal(t.log.at(-1), 'replace', 'Back leads to where the map arrived');
    t.log.length = 0;
    t.exit.click();
    assert.deepEqual([t.env.term, t.env.isListOpen, t.root.classList.contains('saved-active')], ['jazz', false, false]);
    assert.deepEqual(t.log, ['render', 'push', 'to 12']);
});

test('whoever moved the map or opened a card meanwhile stays there', () => {
    for (const [type, e] of [['movestart', { originalEvent: {} }], ['popupopen', {}]]) {
        const t = setup([event(1, 'Far')]);
        t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
        t.button.click();
        t.onMap.movestart({}); // the app's own move
        t.onMap[type](e);
        t.button.click();
        assert.equal(t.log.some(line => line.startsWith('to ')), false, type);
    }
});

test('the map stays where it is when everything is in view, and an open card is closed', () => {
    const t = setup([event(1, 'Far')]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.env.isInView = true;
    t.env.popup = { remove: () => { t.log.push('card closed'); t.env.popup = null; } };
    t.button.click();
    assert.deepEqual(t.log, ['count favorites_view', 'card closed', 'render', 'replace', 'Saved: 1 event'], 'closing the card made the history entry');
});

test('with nothing saved it says how to save, beside the stars of the list', () => {
    const t = setup([{ type: 'tag', id: 'jazz', label: 'Jazz', stance: 1 }]);
    assert.equal(t.button.hidden, true, 'no button either');
    t.item.click();
    assert.deepEqual([t.F.isOpen(), t.env.isListOpen], [false, true]);
    assert.match(t.log[0], /^toast Nothing saved yet\. Press the star/);
    t.D.set('event', '1', 'Far', 1);
    assert.equal(t.button.hidden, false, 'the first star brings it');
    t.D.remove('event', '1');
    t.env.hasCalendar = true;
    t.item.click();
    assert.deepEqual([t.F.isOpen(), t.F.countText()], [true, 'Nothing upcoming'], 'a calendar is turned off there');
});

test('the browser can go back into it and out of it', () => {
    const t = setup([event(1, 'Far')]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    assert.deepEqual([t.F.restore(false), t.F.restore(true), t.F.isOpen(), t.env.isListOpen], [false, true, true, true]);
    assert.deepEqual([t.F.restore(false), t.F.isOpen(), t.env.isListOpen], [true, false, false]);
    assert.deepEqual(t.log, [], 'HistoryManager does the rest');
});

test('a search that an assistant sends takes over', () => {
    const t = setup([event(1, 'Far')]);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.button.click();
    t.document.dispatchEvent({ type: 'fomo:query-applied' });
    assert.deepEqual([t.F.isOpen(), t.log.at(-1)], [false, 'render']);
});

