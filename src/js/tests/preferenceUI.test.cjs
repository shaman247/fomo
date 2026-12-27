const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, fixedDate } = require('./helpers/uiHarness.cjs');

const KEY = 'fomo.interests.v1:test';

/** The dialog's own markup, which miniDom keeps as text: its tags as real elements, without the nesting. */
function parseInto(el, html) {
    el.replaceChildren();
    for (const [, tag, attributes] of html.matchAll(/<(\w+)([^>]*)>/g)) {
        const child = el.ownerDocument.createElement(tag);
        for (const [, name, , value = ''] of attributes.matchAll(/([\w-]+)(="([^"]*)")?/g)) child.setAttribute(name, value);
        if (tag === 'select') child.value = 'place';
        if (tag === 'input') child.value = '';
        el.append(child);
    }
}

// Saturday 2026-12-26, 8:30pm in New York
function setup(saved, { now = '2026-12-27T01:30:00Z', missing = null } = {}) {
    const document = createUiDocument();
    document.dispatchEvent = e => document.dispatch(e.type, e);
    const createElement = document.createElement;
    document.createElement = tag => {
        const el = createElement(tag);
        el.ownerDocument = document;
        el.scrollIntoView = () => {};
        if (tag !== 'dialog') return el;
        Object.defineProperty(el, 'innerHTML', { set: html => parseInto(el, html) });
        el.showModal = () => { el.open = true; };
        el.close = () => { el.open = false; el.dispatch('close'); };
        return el;
    };
    const menuItem = document.createElement('button');
    menuItem.setAttribute('data-open-interests', '');
    const popup = document.createElement('div');
    document.body.append(menuItem, popup);

    const store = new Map([[KEY, JSON.stringify(saved)]]);
    const opened = [], counted = [], toasts = [], timers = [];
    const env = { missing };
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/schedule.js', 'Schedule'], ['ui/eventTimes.js', 'EventTimes'],
        ['data/discoveryRanking.js', 'DiscoveryRanking'], ['ui/preferenceUI.js', 'PreferenceUI']], {
        document, Date: fixedDate(now), FormatColors: { categoryFor: () => 'Other' }, location: { host: 'test' }, window: { addEventListener() {} },
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) },
        CustomEvent: class { constructor(type) { this.type = type; } },
        setTimeout: fn => timers.push(fn), clearTimeout() {}, performance: { now: () => 0 },
        DataLoader: { missingParts: () => env.missing },
        IconManager: { createElement: () => document.createElement('span'), createTagElement: () => document.createElement('span') },
        ModalManager: { closeOnBackdropClick() {} },
        ToastNotifier: { showToast: text => toasts.push(text) },
        Analytics: { count: name => counted.push(name) },
        PopupContentBuilder: { focusTitle: card => { card.querySelector('.event-card-name').focus(); } },
        Sheet: { isDetailMode: () => false },
        MapManager: { getCurrentPopup: () => ({ getElement: () => popup }) },
        MarkerController: { flyToLocationAndOpenPopup(lat, lng, id) {
            assert.equal(dialog().open, false, 'the dialog is closed before the popup opens');
            opened.push([lat, lng, id]);
            const card = document.createElement('div'); card.dataset.eventId = id;
            const name = document.createElement('h2'); name.className = 'event-card-name';
            card.append(name); popup.replaceChildren(card);
        } }
    });
    const U = ctx.Utils;
    const occ = (day, from = '', to = '', lastDay = day) => ({
        start: U.parseDateInZone(day, from), end: U.parseDateInZone(lastDay, to || from), originalStartTime: from, originalEndTime: to
    });
    const app = { isInitialLoad: false, eventsById: {}, tagEmojiMap: { Jazz: '🎷' },
        locationsByLatLng: { '40,-74': { id: 7, name: 'Main Hall', address: '1 Main St' } } };
    const addEvent = (id, name, ...occurrences) => { app.eventsById[id] = { id, name, locationKey: '40,-74', occurrences }; };
    ctx.PreferenceUI.init(() => app);
    const dialog = () => document.querySelector('#interests-dialog');
    const list = () => document.querySelector('#interests-entries');
    const section = heading => list().querySelectorAll('section').find(el => el.children[0].textContent === heading);
    const rows = heading => (section(heading)?.querySelectorAll('.saved-row') || []).map(row => row.querySelector('.saved-text').children.map(el => el.textContent).join(' | '));
    const row = name => list().querySelectorAll('.saved-row').find(el => el.querySelector('.saved-name').textContent === name);
    return { app, env, document, dialog, list, section, rows, row, opened, counted, toasts, timers, occ, addEvent, popup, ctx,
        open: () => menuItem.click(), stored: () => JSON.parse(store.get(KEY)),
        star: name => row(name).querySelector('.favorite-toggle'),
        runTimers: () => timers.splice(0).forEach(fn => fn()) };
}
const event = (id, label, stance = 1) => ({ type: 'event', id: String(id), label, stance });
const GONE = 'Over or no longer listed';

test('saved events are listed by their next date that is not over, with the venue', () => {
    const { occ, addEvent, open, rows } = setup([event(1, 'Far'), event(2, 'Weekly'), event(3, 'Show'), event(4, 'Late'), event(5, 'Tonight')]);
    addEvent(1, 'Far', occ('2027-02-12', '8pm'));
    addEvent(2, 'Weekly', occ('2026-12-20', '7pm'), occ('2026-12-27', '7pm'), occ('2027-01-03', '7pm'), occ('2027-01-10', '7pm'));
    addEvent(3, 'Show', occ('2026-12-01', '', '', '2027-02-07'));
    addEvent(4, 'Late', occ('2026-12-27', '9pm'));
    addEvent(5, 'Tonight', occ('2026-12-26', '9pm', '11pm'));
    open();
    assert.deepEqual(rows('Events'), ['Tonight | In 30 min, 9pm to 11pm · Main Hall', 'Show | Through Feb 7 · Main Hall',
        'Weekly | Tomorrow, 7pm · Sundays · Main Hall', 'Late | Tomorrow, 9pm · Main Hall', 'Far | Fri, Feb 12, 8pm · Main Hall']);
});

test('events that are over or gone are kept apart, cannot be opened, and are cleared together', () => {
    const t = setup([event(1, 'Matinee — Main Hall'), event(2, 'Part 1 — The End — Old Hall'), event(3, 'Tonight')]);
    t.addEvent(1, 'Matinee', t.occ('2026-12-26', '2pm', '3pm'));
    t.addEvent(3, 'Tonight', t.occ('2026-12-26', '9pm'));
    t.open();
    assert.deepEqual(t.rows('Events'), ['Tonight | In 30 min, 9pm · Main Hall']);
    assert.deepEqual(t.rows(GONE), ['Matinee | Ended today, 2pm · Main Hall', 'Part 1 — The End | Old Hall']);
    assert.deepEqual(t.section(GONE).querySelectorAll('button').map(b => b.textContent), ['Clear']);

    const before = t.stored();
    t.section(GONE).querySelector('button').click();
    assert.deepEqual(t.stored(), [event(3, 'Tonight')]);
    const undo = t.section(GONE).querySelector('button');
    assert.equal(undo.textContent, 'Undo');
    assert.equal(t.document.activeElement, undo);
    undo.click();
    assert.deepEqual(new Set(t.stored().map(e => e.label)), new Set(before.map(e => e.label)));
    assert.equal(t.rows(GONE).length, 2);
});

test('nothing is called gone while events are loading, and the dates fill in as they arrive', () => {
    const t = setup([event(1, 'Far — Main Hall'), event(2, 'Gone — Old Hall'), { type: 'place', id: 'id:9', label: 'New Club — 2 Main St', stance: 1 }], { missing: 'events' });
    t.open();
    assert.deepEqual(t.rows('Events'), ['Far | Not loaded yet · Main Hall', 'Gone | Not loaded yet · Old Hall']);
    assert.deepEqual(t.rows('Places'), ['New Club | Not loaded yet · 2 Main St']);
    assert.equal(t.section(GONE), undefined);
    t.addEvent(1, 'Far', t.occ('2027-02-12', '8pm'));
    t.runTimers();
    assert.deepEqual(t.rows('Events'), ['Far | Fri, Feb 12, 8pm · Main Hall', 'Gone | Not loaded yet · Old Hall']);
    t.env.missing = 'details'; // only descriptions are still missing
    t.runTimers();
    assert.deepEqual(t.rows(GONE), ['Gone | Old Hall']);
    assert.deepEqual(t.rows('Places'), ['New Club | No upcoming events · 2 Main St']);
    assert.equal(t.timers.length, 0, 'nothing is left to wait for');
});

test('a row opens its event on the map and hands it the focus', () => {
    const t = setup([event(12, 'Far')]);
    t.addEvent(12, 'Far', t.occ('2027-02-12', '8pm'));
    t.open();
    const button = t.row('Far').querySelector('button.saved-main');
    assert.equal(button.getAttribute('aria-label'), 'Open Far, Fri, Feb 12, 8pm, Main Hall');
    button.click();
    assert.deepEqual(t.opened, [[40, -74, 12]]);
    assert.deepEqual(t.counted, ['favorite_open']);
    assert.equal(t.document.activeElement, t.popup.querySelector('.event-card-name'));
});

test('a saved place opens on the map; one without events cannot', () => {
    const t = setup([{ type: 'place', id: 'id:7', label: 'Main Hall — 1 Main St', stance: 1 }, { type: 'place', id: 'id:8', label: 'Closed — 2 Main St', stance: 1 }]);
    t.open();
    assert.deepEqual(t.rows('Places'), ['Closed | No upcoming events · 2 Main St', 'Main Hall | 1 Main St']);
    assert.equal(t.row('Closed').querySelector('button.saved-main'), null);
    assert.ok(t.star('Closed'));
    t.row('Main Hall').querySelector('button.saved-main').click();
    assert.deepEqual(t.opened, [[40, -74, null]]);
});

test('a star cleared by mistake can be set again until the dialog closes', () => {
    const t = setup([event(1, 'Tonight — Main Hall'), event(2, 'Far — Main Hall')]);
    t.addEvent(1, 'Tonight', t.occ('2026-12-26', '9pm'));
    t.addEvent(2, 'Far', t.occ('2027-02-12', '8pm'));
    t.open();
    const star = t.star('Tonight');
    assert.equal(star.getAttribute('aria-label'), 'Remove Tonight from Favorites');
    star.focus(); star.click();
    assert.deepEqual(t.stored().map(e => e.id), ['2']);
    assert.equal(t.star('Tonight'), star, 'the row and its focus stay where they are');
    assert.equal(t.document.activeElement, star);
    assert.equal(star.getAttribute('aria-pressed'), 'false');
    // Another change rebuilds the list; the row still has its place
    t.ctx.DiscoveryRanking.set('tag', 'Jazz', 'Jazz', 1);
    assert.deepEqual(t.rows('Events').map(text => text.split(' | ')[0]), ['Tonight', 'Far']);
    t.star('Tonight').click();
    assert.deepEqual(t.stored().find(e => e.id === '1'), event(1, 'Tonight — Main Hall'), 'saved as it was, venue included');

    t.star('Tonight').click();
    t.dialog().close();
    t.open();
    assert.deepEqual(t.rows('Events').map(text => text.split(' | ')[0]), ['Far']);
});

test('what is saved comes before Not interested, and an empty profile says how to save', () => {
    const t = setup([event(1, 'Dull', -1), { type: 'tag', id: 'jazz', label: 'Jazz', stance: 1 }]);
    t.addEvent(1, 'Dull', t.occ('2026-12-26', '9pm'));
    t.open();
    assert.deepEqual(t.list().querySelectorAll('h3').map(h => h.textContent), ['Events', 'Tags', 'Not interested']);
    assert.equal(t.rows('Events').length, 0);
    const chip = t.section('Not interested').querySelector('.interest-chip');
    chip.click();
    const move = t.document.querySelector('#interest-editor').querySelector('button');
    assert.equal(move.textContent, 'Move to Favorites');
    move.click();
    assert.deepEqual(t.rows('Events'), ['Dull | In 30 min, 9pm · Main Hall']);
    assert.equal(t.document.activeElement, t.row('Dull').querySelector('button.saved-main'));

    const empty = setup([]);
    empty.open();
    assert.match(empty.list().textContent, /^Nothing saved yet\. Press the star ☆ next to an event/);
    assert.equal(empty.section('Not interested').hidden, true);
});

test('a star that cannot be saved says so outside the dialog', () => {
    const t = setup(Array.from({ length: 200 }, (_, i) => ({ type: 'term', id: `t${i}`, label: `t${i}`, stance: 1 })));
    const star = t.ctx.PreferenceUI.createFavoriteButton('event', '5', 'New — Main Hall');
    star.click();
    assert.equal(star.getAttribute('aria-pressed'), 'false');
    assert.deepEqual(t.toasts, ['Your Favorites list is full. Remove an entry to add another.']);
});

test('Enter saves a renamed search, but not while it confirms a word being typed', () => {
    const { document, open, stored } = setup([{ type: 'term', id: 'jazz', label: 'jazz', stance: 1 }]);
    open();
    document.querySelector('#interests-entries').querySelector('[data-interest-id="jazz"]').click();
    const input = document.querySelector('#interest-editor').querySelector('input');
    input.value = '東京';
    for (const composing of [{ isComposing: true, keyCode: 229 }, { isComposing: false, keyCode: 229 }]) { // the second is Safari
        const event = input.dispatch('keydown', { key: 'Enter', ...composing });
        assert.equal(event.defaultPrevented, false);
        assert.equal(stored()[0].label, 'jazz');
    }
    input.dispatch('keydown', { key: 'Enter', isComposing: false, keyCode: 13 });
    assert.equal(stored()[0].label, '東京');
});
