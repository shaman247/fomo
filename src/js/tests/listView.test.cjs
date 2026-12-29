const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ now = '2026-12-23T17:00:00Z' } = {}) { // noon in New York
    const document = createUiDocument();
    const container = document.createElement('div');
    document.body.append(container);
    const pending = [], opened = [], mapListeners = {};
    const map = {
        center: { lat: 40, lng: -74 },
        getContainer: () => ({ clientWidth: 1000, clientHeight: 800 }),
        project: ([lng, lat]) => ({ x: 500 + (lng - map.center.lng) * 1000, y: 400 - (lat - map.center.lat) * 1000 }),
        on: (type, fn) => { mapListeners[type] = fn; }
    };
    let clock = 0, at = now;
    // A clock the test can move
    const clockDate = class extends Date {
        constructor(...args) { super(...(args.length ? args : [Date.parse(at)])); }
        static now() { return Date.parse(at); }
    };
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'],
        ['core/schedule.js', 'Schedule'], ['ui/listView.js', 'ListView']], {
        document, Date: clockDate, window: { innerWidth: 400, matchMedia: () => ({ matches: true }) },
        performance: { now: () => clock++ },
        requestAnimationFrame: fn => pending.push(fn), setTimeout: fn => pending.push(fn),
        IconManager: { createElement: () => document.createElement('span'), cacheKey: event => event.emoji || '' },
        FormatColors: { categoryFor: event => event.event_type || 'Other', paperOf: event => `${event.event_type || 'Other'} paper` },
        TimeSelector: { placeOf: occurrence => occurrence.place || 0, earlierText: () => 'Starts before 6pm' },
        DiscoveryRanking: { score: event => event.score || 0, placeKey: () => '' },
        MapManager: { getMap: () => map, highlightLocationByKey() {}, clearHoverHighlight() {} },
        MarkerController: { flyToLocationAndOpenPopup: (lat, lng, id) => opened.push(id) }
    });
    const U = ctx.Utils;
    const day = iso => U.calendarDayIndex(new Date(`${iso}T00:00`));
    const app = { events: [], shown: [], days: [day('2026-12-23'), day('2026-12-31')], places: { '40,-74': { name: 'Main Hall' } } };
    ctx.ListView.init({
        getMatchingEvents: () => app.events,
        getLocationInfo: key => app.places[key],
        getLocationDistances: () => null,
        getVisibleCenter: () => ({ ...map.center }),
        getContainer: () => container,
        getAreaName: key => app.places[key]?.area,
        getAllMatchingEvents: () => app.all || app.events,
        getNote: () => app.note || null,
        getClose: () => app.close || null,
        isBest: event => Boolean(event.isBest),
        getWhy: event => (event.why || []).map(([text, paper = '']) => ({ text, paper })),
        getDays: () => app.days,
        getSaved: () => app.saved || null,
        showOnMap: events => app.shown.push(events.length)
    });
    const occ = (day, from = '', to = '', lastDay = day) => ({
        start: U.parseDateInZone(day, from), end: U.parseDateInZone(lastDay, to || from), originalStartTime: from, originalEndTime: to
    });
    const event = (id, extra = {}) => ({ id, name: `Event ${id}`, description: '', tags: [], locationKey: '40,-74', occurrences: [occ('2026-12-23', '7pm')], ...extra });
    const render = key => {
        const count = ctx.ListView.render(key);
        while (pending.length) pending.shift()();
        return count;
    };
    const cards = () => container.querySelectorAll('.list-row');
    const ids = () => cards().map(card => Number(card.dataset.eventId));
    const setNow = iso => { at = iso; };
    // The list as text: "# heading count", a row's name, "+ button"
    const outline = () => container.querySelector('.list-view-scroll').children.map(el => el.firstElementChild)
        .map(el => el.className.includes('list-row') ? el.querySelector('.list-row-name').textContent : `${el.className === 'list-part' ? '#' : '+'} ${el.textContent}`);
    const tabs = () => container.querySelectorAll('.list-view-tab').map(tab => tab.textContent);
    return { day, outline, tabs, L: ctx.ListView, U, app, setNow, map, mapListeners, container, document, opened, occ, event, render, cards, ids };
}
// Places east of the center, nearest first
const at = i => `40,${-74 + i / 100}`;

test('a row says when and where, on screen and to a screen reader', () => {
    const { app, event, occ, render, cards } = setup();
    app.events = [event(1, { event_type: 'Parties' })];
    assert.equal(render('a'), 1);
    const card = cards()[0];
    assert.equal(card.querySelector('.list-row-time').textContent, '7pm');
    assert.equal(card.querySelector('.list-row-name').textContent, 'Event 1');
    assert.equal(card.querySelector('.list-row-where').textContent, 'Main Hall');
    assert.equal(card.style['--paper'], 'Parties paper', 'the color of its format');
    assert.equal(card.getAttribute('aria-label'), 'Open Event 1, Dec 23, 7pm, Main Hall');
    assert.equal(card.parentNode.getAttribute('role'), 'listitem');
    // The neighborhood, unless the venue's name says it already
    app.places['40,-74'] = { name: 'Main Hall', area: 'Astoria' };
    render('a');
    assert.deepEqual(cards()[0].querySelector('.list-row-where').children.map(el => el.textContent), ['Main Hall', 'Astoria']);
    // How often it comes, before the venue
    app.events = [event(1, { occurrences: ['2026-12-23', '2026-12-30', '2027-01-06', '2027-01-13'].map(day => occ(day, '7pm')) })];
    render('b');
    assert.equal(cards()[0].querySelector('.list-row-note').textContent, 'Wednesdays');
    assert.equal(cards()[0].getAttribute('aria-label'), 'Open Event 1, Dec 23, 7pm, Wednesdays, Main Hall');
    app.events = [event(1)];
    app.places['40,-74'] = { name: 'Astoria Hall', area: 'Astoria' };
    render('a');
    assert.equal(cards()[0].querySelector('.list-row-where').textContent, 'Astoria Hall');
});

test('the time column says what matters now', () => {
    const { app, occ, event, render, cards } = setup(); // Wednesday, noon
    const column = (...occurrences) => {
        app.events = [event(1, { occurrences })];
        render(JSON.stringify(occurrences));
        const [card] = cards();
        if (!card) return null;
        return [card.dataset.timing, ...card.querySelector('.list-row-time').children.map(el => el.textContent)];
    };
    assert.deepEqual(column(occ('2026-12-23', '10am', '6pm')), ['on', '6pm', 'until'], 'the heading says Now');
    assert.deepEqual(column(occ('2026-12-23', '11am')), ['on', '11am', 'since'], 'no end listed: assumed to be on for a while');
    assert.deepEqual(column(occ('2026-12-23', '12:25pm')), ['soon', '25min', '12:25pm']);
    assert.deepEqual(column(occ('2026-12-23', '1pm')), ['later', '1pm']);
    assert.deepEqual(column(occ('2026-12-23', '7:30pm', '10pm')), ['later', '7:30pm', 'to 10']);
    assert.deepEqual(column(occ('2026-12-26', '7pm', '10pm')), ['later', '7pm', 'to 10'], 'its day is in the heading');
    assert.deepEqual(column(occ('2026-12-23', '12:20pm', '12:50pm')), ['soon', '20min', '12:20pm']);
    assert.deepEqual(column(occ('2026-12-23', '10pm', '11pm')), ['later', '10pm', 'to 11'], 'pm once is enough');
    assert.deepEqual(column(occ('2026-12-23', '8am', '9am')), ['over', '8am', 'ended']);
    assert.deepEqual(column(occ('2026-12-23')), ['untimed', 'See site', 'for time']);
    assert.deepEqual(column(), ['untimed', '']);
    // Runs of several days
    assert.deepEqual(column(occ('2026-12-01', '', '', '2027-01-15')), ['run', 'Jan 15', 'through']);
    assert.deepEqual(column(occ('2026-12-28', '', '', '2027-01-15')), ['run', 'Dec 28', 'opens']);
    assert.deepEqual(column({ ...occ('2026-12-01', '', '', '2027-01-15'), precision: { end: 'open' } }), ['run', 'Ongoing']);
});

test('countdowns move on without a new render', () => {
    const { L, app, setNow, occ, event, render, cards } = setup();
    app.events = [event(1, { occurrences: [occ('2026-12-23', '12:30pm', '2pm')] }), event(2)];
    render('a');
    const [first, second] = cards(), time = first.querySelector('.list-row-time'), other = second.querySelector('.list-row-time').children[0];
    assert.equal(time.textContent, '30min12:30pm');
    setNow('2026-12-23T17:20:00Z');
    L.refreshTimes();
    assert.equal(time.textContent, '10min12:30pm');
    setNow('2026-12-23T17:31:00Z');
    L.refreshTimes();
    assert.deepEqual([first.dataset.timing, time.textContent], ['now', 'Nowto 2pm']);
    setNow('2026-12-23T19:01:00Z');
    render('a');
    assert.equal(cards().includes(first), true, 'the row is the same one, among those that are over');
    assert.deepEqual([first.dataset.timing, time.textContent], ['over', '12:30pmended']);
    assert.equal(second.querySelector('.list-row-time').children[0], other, 'what says the same is left alone');
});

test('the time shown is the next one still to come, and a dated session before the run around it', () => {
    const { L, occ, event } = setup();
    const time = (...occurrences) => L.describe(event(1, { occurrences })).time;
    assert.equal(time(occ('2026-12-23', '9am', '10am'), occ('2026-12-23', '8pm', '9pm')), 'Dec 23, 8pm–9pm');
    assert.equal(time(occ('2026-12-01', '', '', '2027-01-15'), occ('2026-12-26', '2pm')), 'Dec 26, 2pm');
    assert.equal(time(occ('2026-12-01', '', '', '2027-01-15')), 'Dec 1 – Jan 15');
    assert.equal(time(occ('2026-12-23')), 'Dec 23', 'an all-day event lasts until the day ends');
    assert.equal(time(occ('2026-12-23', '9am', '10am')), 'Dec 23, 9am–10am', 'over, but the only one there is');
    // In the active date range, the occurrences outside it do not count
    const e = event(1, { occurrences: [occ('2026-12-24', '7pm'), occ('2026-12-30', '7pm')] });
    assert.equal(L.describe({ ...e, matching_occurrences: [e.occurrences[1]] }).time, 'Dec 30, 7pm');
    assert.deepEqual({ ...L.describe(event(1, { occurrences: [], locationKey: null })) }, { time: '', venue: '' });
});

test('moving the map adds and removes rows without reordering the rest', () => {
    const { app, map, event, render, ids, cards } = setup();
    const all = [1, 2, 3, 4, 5].map(i => event(i, { locationKey: at(i) }));
    app.events = all.slice(0, 4);
    render('a');
    assert.deepEqual(ids(), [1, 2, 3, 4]);
    const second = cards()[1];
    map.center = { lat: 40, lng: -73.96 }; // now nearest to 4
    app.events = [all[4], all[3], all[2], all[1]];
    render('a');
    assert.deepEqual(ids(), [2, 3, 4, 5]);
    assert.equal(cards()[0], second, 'rows that stay are not rebuilt');
    // Moved so far that the point the order was measured from is gone
    map.center = { lat: 40, lng: -73 };
    render('a');
    assert.deepEqual(ids(), [5, 4, 3, 2]);
});

test('ties do not depend on the order the events arrive in', () => {
    const { app, event, render, ids } = setup();
    const events = [3, 1, 2].map(i => event(i));
    app.events = events;
    render('a');
    const first = ids();
    app.events = [...events].reverse();
    render('a');
    assert.deepEqual(ids(), first);
});

test('opening a row holds the list until the reader moves the map', () => {
    const { app, map, mapListeners, event, render, ids, cards, opened } = setup();
    const all = [1, 2, 3, 4].map(i => event(i, { locationKey: at(i) }));
    app.events = all.slice(0, 3);
    render('a');
    cards()[2].click();
    assert.deepEqual(opened, [3]);
    // The camera flies there: other events are on the map now
    map.center = { lat: 40, lng: -72 };
    mapListeners.movestart({});
    app.events = [all[3]];
    assert.equal(render('a'), 3);
    assert.deepEqual(ids(), [1, 2, 3]);
    mapListeners.movestart({ originalEvent: {} });
    render('a');
    assert.deepEqual(ids(), [4]);
});

test('from the card of a row it goes on to the rows around it, and back to the row it was about', () => {
    const { L, app, mapListeners, container, event, render, cards, opened } = setup();
    app.events = [1, 2, 3].map(i => event(i, { locationKey: at(i) }));
    render('a');
    assert.equal(L.steps(), null, 'no card is open');
    const marked = () => cards().filter(card => card.classList.contains('is-opened')).map(card => Number(card.dataset.eventId));
    cards()[0].click();
    assert.equal(L.steps().previous, null);
    assert.equal(L.isStepping(), false);
    L.steps().next();
    L.steps().next();
    assert.deepEqual([opened, L.steps().next, marked()], [[1, 2, 3], null, [3]]);
    render('a');
    assert.deepEqual(marked(), [3], 'also when it is drawn again');

    // Below the end of the list, which is 100 high; the tabs take none of it
    container.scrollTop = 10;
    container.getBoundingClientRect = () => ({ top: 0, bottom: 100 });
    cards()[2].getBoundingClientRect = () => ({ top: 90, bottom: 154 });
    L.showOpened();
    assert.equal(container.scrollTop, 64);

    mapListeners.popupopen({});
    assert.deepEqual([L.steps(), marked()], [null, []], 'the card of a marker is none of the list');
});

test('events that a search found are the same rows, and step to one another', () => {
    const { L, app, container, event, render, cards, opened, mapListeners } = setup();
    app.events = [1, 2, 3].map(i => event(i, { locationKey: at(i) }));
    render('a');
    L.teardown();
    const found = [3, 1, 2].map(i => ({ event: app.events[i - 1], isOnMap: i === 3 }));
    const draw = () => container.replaceChildren(...L.createRows(found));
    draw();
    assert.deepEqual(cards().map(card => Number(card.dataset.eventId)), [3, 1, 2], 'in the order of the results');
    assert.deepEqual(container.children.map(el => el.classList.contains('is-off-map')), [false, true, true]);
    const marked = () => cards().filter(card => card.classList.contains('is-opened')).map(card => Number(card.dataset.eventId));
    cards()[0].click();
    L.steps().next();
    assert.deepEqual([opened, marked()], [[3, 1], [1]]);
    assert.equal(L.isFoundHeld(), true);
    mapListeners.movestart({ originalEvent: {} });
    assert.equal(L.isFoundHeld(), false, 'the reader moved the map');
    draw();
    assert.deepEqual(marked(), [1], 'also when it is drawn again');
    mapListeners.popupopen({});
    assert.equal(L.steps(), null);
    cards()[2].click();
    render('a'); // the search is over: the list is ranked for where the map is now, not held
    app.events = [app.events[0]];
    render('a');
    assert.deepEqual(cards().map(card => Number(card.dataset.eventId)), [1]);
});

test('a held list still shows newer details of its events', () => {
    const { app, event, render, cards } = setup();
    app.events = [event(1), event(2)];
    render('a');
    cards()[0].click();
    app.events = [event(1, { name: 'Moved indoors' })];
    render('a');
    assert.equal(cards().length, 2);
    assert.match(cards()[0].textContent, /Moved indoors/);
});

test('new filters, dates or a new opening rank afresh, from the top', () => {
    const { app, map, container, event, render, ids, cards } = setup();
    app.events = [1, 2].map(i => event(i, { locationKey: at(i) }));
    render('a');
    cards()[1].click();
    map.center = { lat: 40, lng: -73.97 };
    container.scrollTop = 50;
    render('b');
    assert.deepEqual(ids(), [2, 1]);
    assert.equal(container.scrollTop, 0);
});

test('time passing ranks afresh, but not under a reader who opened a row', () => {
    const { L, app, event, render, ids, cards } = setup();
    app.events = [event(1, { score: 2 }), event(2, { score: 1 })];
    render('a');
    app.events = [event(1, { score: 1 }), event(2, { score: 2 })];
    render('a');
    assert.deepEqual(ids(), [1, 2]);
    L.rankAgain();
    render('a');
    assert.deepEqual(ids(), [2, 1]);
    cards()[0].click();
    app.events = [event(1, { score: 3 }), event(2, { score: 2 })];
    L.rankAgain();
    render('a');
    assert.deepEqual(ids(), [2, 1]);
});

test('nothing to list leaves the container empty and says so to the caller', () => {
    const { app, container, event, render, cards } = setup();
    app.events = [event(1)];
    render('a');
    app.events = [];
    assert.equal(render('a'), 0);
    assert.equal(container.childElementCount, 0);
    app.events = [event(1)];
    assert.equal(render('a'), 1);
    assert.equal(cards().length, 1);
});

test('one day is told in its parts, and in them the best few in order of time', () => {
    const { app, day, event, occ, render, outline, tabs, cards } = setup(); // noon
    app.days = [day('2026-12-23'), day('2026-12-23')];
    const on = (id, from, to, extra) => event(id, { occurrences: [occ('2026-12-23', from, to)], ...extra });
    app.events = [on(1, '9pm'), on(2, '7pm', '8pm'), on(3, '2pm'), on(4, '12:30pm'), on(5, '11am'), on(6, '6pm'), on(7),
        event(8, { occurrences: [occ('2026-12-24', '12:30am')] }), on(9, '8am', '9am'), on(10, '5pm', '', { occurrences: [{ ...occ('2026-12-23', '5pm'), place: 1 }] }),
        event(11, { occurrences: [occ('2026-12-01', '', '', '2027-01-15')] })];
    assert.equal(render('a'), 11);
    assert.deepEqual(outline(), ['# Now 1', 'Event 5', '# Soon 1', 'Event 4', '# Afternoon 1', 'Event 3', '# Evening 2', 'Event 6', 'Event 2',
        '# Late 2', 'Event 1', 'Event 8', '# Over 1', 'Event 9', '# Multi-day 1', 'Event 11', '# Starts before 6pm 1', 'Event 10',
        '# No time listed 1', 'Event 7']);
    assert.deepEqual(tabs(), ['Now', 'Soon', 'Afternoon', 'Evening', 'Late', 'Over', 'Multi-day', 'Earlier', 'No time']);
    assert.equal(cards().at(-1).querySelector('.list-row-time').textContent, 'See sitefor time');
});

test('a part shows its best six, and a button adds the rest', () => {
    const { app, container, document, event, occ, render, outline, tabs, cards } = setup();
    // The later, the better
    const evening = Array.from({ length: 9 }, (_, i) => event(i + 1, { score: i, occurrences: [occ('2026-12-23', `${i + 1}pm`)] }));
    app.events = [...evening, event(20, { occurrences: [occ('2026-12-24', '7pm')] })];
    assert.equal(render('a'), 10, 'it counts what is behind the button too');
    assert.deepEqual(outline(), ['# Today, Dec 23 9', ...[4, 5, 6, 7, 8, 9].map(i => `Event ${i}`), '+ Show 3 more', '# Tomorrow, Dec 24 1', 'Event 20']);
    assert.deepEqual(tabs(), ['Today', 'Tomorrow']);
    const button = container.querySelector('.list-part-more');
    button.focus();
    button.click();
    assert.equal(cards().length, 10);
    assert.equal(container.querySelector('.list-part-more'), null);
    assert.equal(document.activeElement, cards()[0], 'the keyboard goes on from the part');
    app.events = app.events.slice(1);
    render('b');
    assert.equal(cards().length, 9, 'no button for just one or two');
});

test('a cinema with many screenings has one row while other venues have something, and all of them once opened', () => {
    const { app, container, event, occ, render, outline, ids } = setup();
    // The screenings are the best and the soonest
    const screenings = Array.from({ length: 8 }, (_, i) => event(i + 1, { score: 9 - i, occurrences: [occ('2026-12-24', `${i + 1}pm`)] }));
    const others = [11, 12, 13, 14, 15].map(i => event(i, { locationKey: at(i), occurrences: [occ('2026-12-24', '9pm')] }));
    const later = event(20, { occurrences: [occ('2026-12-26', '7pm')] }); // a list of one part shows everything
    app.events = [...screenings, ...others, later];
    render('a');
    assert.deepEqual(ids(), [1, 11, 12, 13, 14, 15, 20]);
    assert.equal(outline().includes('+ Show 7 more'), true);
    container.querySelector('.list-part-more').click();
    assert.deepEqual(ids(), [1, 2, 3, 4, 5, 6, 7, 8, 11, 12, 13, 14, 15, 20], 'by the clock');
    app.events = [...screenings, ...others.slice(0, 2), later];
    render('b');
    assert.deepEqual(ids(), [1, 2, 3, 4, 11, 12, 20], 'no row stays empty for want of venues');
    // What is on now is in the order of the ranking
    app.events = [...[...screenings, ...others].map(e => ({ ...e, occurrences: [occ('2026-12-23', '11am', '2pm')] })), later];
    render('c');
    assert.deepEqual(ids(), [1, 11, 12, 13, 14, 15, 20]);
});

test('under chosen hours, what starts in them stays ahead of other venues that opened before', () => {
    const { app, event, occ, render, ids } = setup();
    const run = (id, extra) => event(id, { occurrences: [occ('2026-12-01', '10am', '9pm', '2027-01-15')], ...extra });
    app.events = [run(1), run(2), ...[11, 12, 13, 14, 15, 16, 17].map(i => run(i, { locationKey: at(i), hoursPlace: 1, score: -10 })), event(20)];
    render('a');
    assert.deepEqual(ids(), [20, 1, 2, 11, 12, 13, 14]);
});

test('of what is on for days, the ones that end sooner come first', () => {
    const { app, event, occ, render, ids } = setup();
    const run = (id, first, last, extra) => event(id, { locationKey: at(id), occurrences: [occ(first, '', '', last)], ...extra });
    const open = run(1, '2026-12-01', '2026-12-24');
    open.occurrences[0].precision = { end: 'open' };
    // The nearest end last, and the one that ends first has been on for longest
    app.events = [open, run(2, '2026-12-20', '2027-03-01'), run(3, '2026-12-20', '2027-01-15'), run(4, '2025-01-01', '2026-12-26'), run(5, '2026-12-28', '2027-01-02')];
    render('a');
    assert.deepEqual(ids(), [4, 5, 3, 2, 1], 'one without a published end last');
    // More than fit: a better one stays, and of equals the ones that end sooner
    app.events = [...app.events, run(6, '2026-12-01', '2027-06-01', { score: 1 }), run(7, '2026-12-01', '2027-01-20'), run(8, '2026-12-01', '2027-01-21'), run(9, '2026-12-01', '2027-01-22')];
    app.events.push(event(20)); // another part, so that this one shows six
    render('b');
    assert.deepEqual(ids(), [20, 4, 5, 3, 7, 8, 6]);
    // On the same last day, the nearest
    app.events = [run(12, '2026-12-01', '2027-01-15'), run(11, '2026-12-22', '2027-01-15'), run(10, '2026-12-10', '2027-01-15')];
    render('c');
    assert.deepEqual(ids(), [10, 11, 12]);
});

test('days have headings with their date, and what is on for days comes after them', () => {
    const { L, app, container, event, occ, render, outline, tabs, ids } = setup();
    const run = id => event(id, { occurrences: [occ('2026-12-01', '', '', '2027-01-15')], score: 5 });
    app.events = [run(1), event(2), run(3), event(4, { name: 'Event 2' }), event(5, { occurrences: [occ('2026-12-26', '7pm')] }), event(6, { occurrences: [occ('2026-12-30', '7pm')] })];
    assert.equal(L.count(), 5, 'one row per title');
    render('a');
    assert.deepEqual(outline(), ['# Today, Dec 23 1', 'Event 2', '# Saturday, Dec 26 1', 'Event 5', '# Wednesday, Dec 30 1', 'Event 6', '# Multi-day 2', 'Event 1', 'Event 3']);
    assert.deepEqual(tabs(), ['Today', 'Sat 26', 'Dec 30', 'Multi-day'], 'a week away, a weekday would be unclear');
    const first = container.querySelector('.list-part');
    app.events = [event(2), run(3)];
    render('a');
    assert.equal(container.querySelector('.list-part'), first, 'headings stay');
    app.events = [event(2)];
    render('b');
    assert.deepEqual([tabs(), outline()], [[], ['# Today, Dec 23 1', 'Event 2']], 'one part needs no tabs');
    app.events = [{ ...event(2), queryRank: 0 }, { ...run(3), queryRank: 1 }];
    render('c');
    assert.deepEqual([tabs(), ids()], [[], [2, 3]], 'query results stay in one list, without headings');
});

test('after midnight, the rest of the night comes before the day chosen', () => {
    const { app, day, event, occ, render, outline } = setup({ now: '2026-12-24T05:30:00Z' }); // 12:30am on Thursday
    app.days = [day('2026-12-24'), day('2026-12-24')];
    app.events = [event(1, { occurrences: [occ('2026-12-24', '7pm')] }), event(2, { occurrences: [occ('2026-12-24', '2am')] }), event(3, { occurrences: [occ('2026-12-23', '11pm', '4am', '2026-12-24')] })];
    render('a');
    assert.deepEqual(outline(), ['# Now 1', 'Event 3', '# Tonight 1', 'Event 2', '# Evening 1', 'Event 1']);
});

test('a tab goes to its part and stays marked where the list cannot scroll that far', () => {
    const { app, container, event, occ, render } = setup();
    app.events = [event(1), event(2, { occurrences: [occ('2026-12-24', '7pm')] }), event(3, { occurrences: [occ('2026-12-26', '7pm')] })];
    render('a');
    const buttons = container.querySelectorAll('.list-view-tab'), heads = container.querySelectorAll('.list-part').map(head => head.parentNode);
    Object.assign(container, { clientHeight: 500, scrollHeight: 900 });
    buttons[0].parentNode.offsetHeight = 30;
    heads.forEach((head, i) => { head.getBoundingClientRect = () => ({ top: 40 + i * 300 - container.scrollTop, bottom: 0 }); });
    const marked = () => buttons.filter(button => button.getAttribute('aria-current')).map(button => button.textContent);
    buttons[1].click();
    assert.equal(container.scrollTop, 310, 'right below the tabs');
    assert.deepEqual(marked(), ['Tomorrow']);
    container.scrollTop = 0;
    container.dispatch('scroll');
    render('a');
    assert.deepEqual(marked(), ['Today'], 'scrolling moves it along');
    buttons[1].click();
    container.scrollTop = 400; // the end
    render('a');
    assert.deepEqual(marked(), ['Sat 26']);
});

test('a market listed day by day is with the runs, and a show without times is not', () => {
    const { app, event, occ, render, cards, outline } = setup();
    const days = ['2026-12-23', '2026-12-24', '2026-12-25', '2026-12-26'];
    const market = event(1, { event_type: 'Exhibits', occurrences: days.map(day => occ(day, '10am', '6pm')) });
    const show = event(2, { event_type: 'Shows', occurrences: [occ('2026-12-01', '', '', '2027-01-15')] });
    app.events = [{ ...market, matching_occurrences: [market.occurrences[0]] }, show];
    render('a');
    const row = card => card.querySelector('.list-row-time').children.map(el => el.textContent).concat(card.querySelector('.list-row-note').textContent);
    assert.deepEqual(outline(), ['# Multi-day 1', 'Event 1', '# No time listed 1', 'Event 2']);
    assert.deepEqual(row(cards()[0]), ['Dec 26', 'through', '10am–6pm']);
    assert.deepEqual(row(cards()[1]), ['See site', 'for times', 'Through Jan 15']);
});

test('a list of one part shows at most 200 rows at once', () => {
    const { app, container, event, render, cards } = setup();
    app.events = Array.from({ length: 230 }, (_, i) => event(i + 1));
    assert.equal(render('a'), 230);
    assert.equal(cards().length, 200);
    const button = container.querySelector('.list-part-more');
    assert.equal(button.textContent, 'Show 30 more');
    button.click();
    render('a');
    assert.equal(cards().length, 230);
});

test('a title at several venues is one row, with the others a click away', () => {
    const { app, occ, container, event, render, cards, ids, document } = setup();
    app.places = { [at(0)]: { name: 'Main Hall' }, [at(1)]: { name: 'Film Forum' }, [at(2)]: { name: 'Metrograph' }, [at(3)]: { name: 'Paris' } };
    app.events = [event(1, { name: 'Heat', locationKey: at(1) }), event(2, { name: 'heat ', locationKey: at(2) }),
        event(3, { name: 'Heat', locationKey: at(3) }), event(4, { locationKey: at(0) })];
    render('a');
    const button = () => container.querySelector('.list-row-others');
    assert.deepEqual(ids(), [4, 1]);
    assert.deepEqual([button().textContent, button().getAttribute('aria-label'), button().getAttribute('aria-expanded')],
        ['Also at 2 other venues', 'Also at 2 other venues: Heat', 'false']);
    button().focus();
    button().click();
    render('a');
    assert.deepEqual(ids(), [4, 1, 2, 3], 'right under it');
    assert.deepEqual([button().textContent, button().getAttribute('aria-expanded')], ['Hide 2 other venues', 'true']);
    assert.equal(document.activeElement, button(), 'the same button');
    assert.equal(container.querySelectorAll('.list-row-others').length, 1);
    render('b');
    assert.deepEqual(ids(), [4, 1], 'other filters start over');
    // Twice at one venue: they are not other venues
    app.events = [event(1, { name: 'Heat' }), event(2, { name: 'Heat', occurrences: [occ('2026-12-23', '9pm')] })];
    render('c');
    assert.equal(button().textContent, 'Show 1 other listing');
    app.events = [app.events[0]];
    render('c');
    assert.equal(button(), null);
});

test('the list says what it leaves out: by a note, and what is off the map', () => {
    const { app, container, event, render } = setup();
    let pressed = 0;
    app.events = [event(1), event(2)];
    app.all = [...app.events, event(3, { locationKey: '50,-74' }), event(4, { name: 'Event 1', locationKey: '50,-74' })];
    app.note = { text: 'Some are hidden.', label: 'Show them', action: () => pressed++ };
    render('a');
    const note = () => container.querySelector('.list-view-note'), footer = () => container.querySelector('.list-view-footer');
    assert.equal(container.children.indexOf(note()) < container.children.indexOf(container.querySelector('.list-view-scroll')), true);
    assert.equal(note().textContent, 'Some are hidden. Show them');
    note().querySelector('button').click();
    assert.equal(pressed, 1);
    assert.equal(footer().textContent, '1 more in other parts of the map. Show', 'a title counts once');
    footer().querySelector('button').click();
    assert.deepEqual(app.shown, [4]);
    app.close = { text: '2 more come close.', label: 'Show', action: () => pressed++ };
    render('a');
    assert.deepEqual(footer().children.map(el => el.textContent), ['1 more in other parts of the map. Show', '2 more come close. Show']);
    footer().querySelectorAll('button')[1].click();
    assert.equal(pressed, 2);
    app.note = app.close = null;
    app.all = null;
    render('a');
    assert.deepEqual([note(), footer()], [null, null]);
});

test('an open list that is empty says so, apart from one that is not there', () => {
    const { L, app, event, render } = setup();
    assert.equal(L.total(), null);
    assert.equal(render('a'), 0);
    assert.equal(L.total(), 0);
    app.events = [event(1)];
    render('b');
    assert.equal(L.total(), 1);
    app.events = [];
    render('c');
    assert.equal(L.total(), 0);
    L.teardown(); // a search takes its place
    assert.equal(L.total(), null);
});

test('every row has its star beside it, not in it', () => {
    const { app, event, render, container } = setup();
    app.events = [event(1), event(2)];
    render('a');
    assert.deepEqual(container.querySelectorAll('.list-row-item').map(el => el.children.map(child => child.className)),
        [['list-row', 'save-toggle'], ['list-row', 'save-toggle']]);
    assert.deepEqual(container.querySelectorAll('.save-toggle').map(star => star.dataset.keepId), ['1', '2']);
});

test('the saved events are the list by day, with everything in it, wherever it is', () => {
    const { app, occ, event, render, outline, tabs } = setup(); // Wednesday, noon
    const on = (id, ...when) => { const own = event(id, { occurrences: [occ(...when)], locationKey: `${id},-74` }); return { ...own, matching_occurrences: own.occurrences }; };
    app.events = [event(9)];
    app.saved = { parts: [], footer: null, events: [on(1, '2027-02-12', '8pm'), on(2, '2026-12-27', '7pm'), on(3, '2026-12-01', '', '', '2027-02-07'), on(4, '2026-12-23', '9pm'),
        on(5, '2026-12-24', '3pm'), on(6, '2026-12-23', '11am', '2pm'), on(7, '2026-12-23', '6pm'), on(8, '2026-12-26', '7pm')] };
    assert.equal(render('saved'), 14, 'rows and headings');
    assert.deepEqual(outline(), ['# Now 1', 'Event 6', '# Today, Dec 23 2', 'Event 7', 'Event 4', '# Tomorrow, Dec 24 1', 'Event 5',
        '# Next 7 days 2', 'Event 8', 'Event 2', '# Later 1', 'Event 1', '# Multi-day 1', 'Event 3']);
    assert.deepEqual(tabs(), ['Now', 'Today', 'Tomorrow', 'Next 7 days', 'Later', 'Multi-day']);
    app.saved = null;
    render('a');
    assert.deepEqual(outline(), ['# Today, Dec 23 1', 'Event 9'], 'and the other list is as it was');
});

test('the saved events can have elements of their own', () => {
    const { app, document, container, render, event } = setup();
    const own = document.createElement('div'), text = document.createElement('p'), footer = document.createElement('div');
    own.append(text);
    text.textContent = 'Gone';
    let cleared = 0;
    app.saved = { events: [], footer, parts: [
        { key: 'gone', label: 'Over', count: 1, action: { label: 'Clear', run: () => { cleared++; } }, items: [{ id: 'gone', el: own }] }] };
    render('saved');
    assert.ok(container.contains(own));
    container.querySelector('.list-part-action').click();
    assert.equal(cleared, 1);
    assert.deepEqual([container.contains(footer), footer.contains(own)], [true, false], 'below the rows');
    app.saved = null;
    app.events = [event(1)];
    render('a');
    assert.deepEqual([container.contains(own), container.contains(footer)], [false, false]);
});

test('what fits an interest best is at the top, unless that is most of it, and a row says what it has', () => {
    const { app, day, event, occ, render, outline, tabs, cards } = setup(); // noon
    app.days = [day('2026-12-23'), day('2026-12-23')];
    const on = (id, from, extra) => event(id, { occurrences: [occ('2026-12-23', from)], ...extra });
    app.events = [on(1, '7pm', { isBest: true, why: [['Free'], ['Food', 'pink']] }), on(2, '2pm', { why: [['Food']] }), on(3, '3pm', { isBest: true }), on(4, '8pm')];
    render('a');
    assert.deepEqual(outline(), ['# Best matches 2', 'Event 3', 'Event 1', '# Afternoon 1', 'Event 2', '# Evening 1', 'Event 4']);
    assert.equal(tabs()[0], 'Best');
    assert.deepEqual(cards().map(card => card.querySelector('.list-row-why')?.textContent), [undefined, 'Free · Food', 'Food', undefined]);
    assert.equal(cards()[1].getAttribute('aria-label').endsWith('Main Hall, Free · Food'), true);
    assert.deepEqual(cards()[1].querySelectorAll('.list-row-reason').map(part => part.style['--own']), [undefined, 'pink'], 'each in the color of its interest');
    const row = cards()[1];
    app.events[0].why = [['Free'], ['Food', 'teal']];
    render('colors');
    assert.notEqual(cards()[1], row, 'and drawn anew when that changes');
    app.events[1].isBest = true;
    render('b');
    assert.deepEqual(outline(), ['# Afternoon 2', 'Event 2', 'Event 3', '# Evening 2', 'Event 1', 'Event 4']);
});
