const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, fixedDate } = require('./helpers/uiHarness.cjs');

const SATURDAY_EVENING = '2026-12-27T01:30:00Z'; // Saturday, December 26, 8:30pm in New York

function setup({ now = SATURDAY_EVENING, today = true } = {}) {
    const document = createUiDocument();
    const add = (tag, id, parent = document.body) => {
        const el = Object.assign(document.createElement(tag), { id });
        parent.append(el);
        return el;
    };
    const button = add('button', 'time-selector-button'), panel = add('div', 'time-selector-panel');
    button.append(document.createElement('span'));
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/schedule.js', 'Schedule'], ['data/discoveryRanking.js', 'DiscoveryRanking'],
        ['data/filterManager.js', 'FilterManager'], ['ui/formatSelector.js', 'FormatSelector'], ['ui/timeSelector.js', 'TimeSelector']],
        { document, Date: fixedDate(now), FormatColors: { categoryFor: event => event.event_type || 'Other' }, localStorage: { getItem: () => null, setItem() {} }, location: { host: 'x' },
            window: { addEventListener() {}, innerWidth: 1000, innerHeight: 700 }, getComputedStyle: () => ({}) });
    const changes = [];
    ctx.TimeSelector.init(null, () => changes.push(ctx.TimeSelector.selection()), () => today);
    ctx.TimeSelector.followDates(today);
    /** An occurrence as DataManager.parseOccurrences makes it. */
    const occ = (day, startTime = '', endDay = day, endTime = '') => ({
        start: ctx.Utils.parseDateInZone(day, startTime), end: ctx.Utils.parseDateInZone(endDay, endTime || startTime),
        originalStartTime: startTime, originalEndTime: endTime });
    const rows = () => panel.querySelectorAll('label');
    const row = name => rows().find(label => label.textContent.startsWith(name));
    const tick = name => { const input = row(name).querySelector('input'); input.checked = !input.checked; input.dispatch('change'); };
    const pick = (name, hour) => { const select = row(name).querySelector('select'); select.value = hour; select.dispatch('change'); };
    const filter = (from, to, ...occurrences) => {
        const day = text => new ctx.Date(...text.split('-').map((n, i) => n - (i === 1)));
        const events = occurrences.map((o, id) => ({ id, occurrences: [].concat(o) }));
        ctx.FilterManager.init({ appState: { allEvents: events }, config: {} });
        return ctx.FilterManager.filterEventsByDateRange(day(from), day(to),
            ctx.TimeSelector.hasHours() ? ctx.TimeSelector : null, ctx.TimeSelector.showsOver());
    };
    return { ctx, Time: ctx.TimeSelector, button, panel, changes, occ, rows, row, tick, pick, filter, open: () => panel.dispatch('beforetoggle', { newState: 'open' }) };
}
const list = value => value && [...value];

test('an event matches the part of the day it starts in, or is on in for an hour', () => {
    const { Time, occ } = setup();
    const day = '2026-12-26';
    const cases = [
        ['evening', occ(day, '8pm'), true],
        ['evening', occ(day, '9pm'), false],
        ['night', occ(day, '9pm'), true],
        ['evening', occ(day, '2pm', day, '6pm'), true],
        ['evening', occ(day, '2pm', day, '5:30pm'), false],
        ['evening', occ(day, '4pm'), false],            // no listed end: only the start is known
        ['night', occ(day, '8pm', '2026-12-27', '2am'), true],
        ['night', occ(day, '1am'), true],               // after midnight is still late night
        ['morning', occ(day, '1am'), false],
        ['morning', occ(day, '10am', '2027-01-15', '6pm'), true],   // a run keeps its hours each day
        ['evening', occ(day, '10am', '2027-01-15', '5:30pm'), false],
        ['afternoon', occ(day), true],                  // no listed time: it may be then
        ['afternoon', occ('2026-12-01', '', '2027-01-15'), false],  // a run without hours
    ];
    for (const [part, occurrence, expected] of cases) {
        Time.setSelection([part]);
        assert.equal(Time.matches(occurrence), expected, `${part}: ${occurrence.originalStartTime}–${occurrence.originalEndTime}`);
    }
    Time.setSelection(null);
    for (const [, occurrence] of cases) assert.equal(Time.matches(occurrence), true);
});

test('what starts after midnight belongs to the evening before', () => {
    const friday = '2026-12-25', saturday = '2026-12-26', sunday = '2026-12-27';
    const { Time, occ, filter } = setup({ now: '2026-12-25T20:00:00Z' }); // Friday, 3pm
    const film = occ(saturday, '12:30am'), brunch = occ(saturday, '11am'), party = occ(saturday, '10pm', sunday, '3am');
    const run = occ(saturday, '12am', '2027-01-10', '6am'), after = occ(sunday, '1am', sunday, '8am');
    const ids = (from, to = from) => [...filter(from, to, film, brunch, party, run, after)].map(event => event.id);
    Time.setSelection(['evening', 'night']);
    assert.deepEqual(ids(friday), [0]);
    assert.deepEqual(ids(saturday), [2, 3, 4]);
    assert.deepEqual(ids(friday, saturday), [0, 2, 3, 4]);
    assert.equal(filter(friday, friday, [occ('2026-12-24', '8pm'), film])[0].matching_occurrences[0], film);
    Time.setSelection(['evening']);
    assert.deepEqual(ids(friday), []);
    Time.setSelection(['morning']);
    assert.deepEqual(ids(sunday), [3]);         // what began at 1am is over with the night
    Time.setSelection(null);
    assert.deepEqual(ids(friday), [0]);         // the same nights without hours
    assert.deepEqual(ids(saturday), [1, 2, 3, 4]);
    assert.deepEqual(ids(sunday), [3]);
    assert.equal(Time.runsPastMidnight(), false);
    Time.setSelection(['17-24']);
    assert.equal(Time.runsPastMidnight(), false);
    Time.setSelection(['night']);
    assert.equal(Time.runsPastMidnight(), true);
});

test('after midnight, Tonight is the night still on, and the evening to come is the next one', () => {
    const { Time, occ, filter } = setup({ now: '2026-12-27T06:00:00Z' }); // 1am on Sunday
    const saturday = '2026-12-26', sunday = '2026-12-27', monday = '2026-12-28';
    const ids = (from, to = from) => [...filter(from, to, occ(sunday, '1:30am'), occ(saturday, '10pm', sunday, '4am'),
        occ(saturday, '11pm', sunday, '6am'), occ(sunday, '11am'), occ(sunday, '8pm'), occ(monday, '1am'), occ(saturday, '6pm'))].map(event => event.id);
    Time.setSelection(['evening', 'night']);
    assert.deepEqual(ids(saturday), [0, 1, 2]);
    assert.deepEqual(ids(sunday), [4, 5]);
    Time.setSelection(['now']);
    assert.deepEqual(ids(saturday), [0, 1, 2], 'the same without hours');
    assert.deepEqual(ids(sunday), [0, 1, 2, 3, 4, 5], 'today goes on from now');
    assert.deepEqual(ids(monday), []);
});

test('a night that goes on past 5am is one night', () => {
    const friday = '2026-12-25', saturday = '2026-12-26', sunday = '2026-12-27';
    const { ctx, Time, occ, filter } = setup({ now: '2026-12-25T17:00:00Z' }); // Friday noon
    const days = {
        club: [occ(friday, '11pm', saturday, '6am'), friday, friday],
        untilFive: [occ(friday, '10pm', saturday, '5am'), friday, friday],
        sleepover: [occ(friday, '6pm', saturday, '10am'), friday, friday],
        afterHours: [occ(saturday, '2am', saturday, '7am'), friday, friday],
        hike: [occ(saturday, '4am', saturday, '10am'), saturday, saturday],
        allDay: [occ(saturday, '12am', saturday, '11:59pm'), saturday, saturday],
        hackathon: [occ(friday, '6pm', saturday, '5pm'), friday, saturday],
        run: [occ(friday, '10am', sunday, '6pm'), friday, sunday],
        runOfNights: [occ(friday, '9pm', sunday, '4am'), friday, saturday],
    };
    const index = day => Date.parse(day) / 86400000;
    for (const [name, [occurrence, first, last]] of Object.entries(days)) {
        assert.deepEqual({ ...ctx.Utils.daysOf(occurrence) }, { first: index(first), last: index(last) }, name);
    }
    const names = Object.keys(days), on = day => [...filter(day, day, ...names.map(name => days[name][0]))].map(event => names[event.id]);
    assert.deepEqual(on(saturday), ['hike', 'allDay', 'hackathon', 'run', 'runOfNights']);
    Time.setSelection(['morning']);
    assert.deepEqual(on(saturday), ['hike', 'allDay', 'hackathon', 'run'], 'not a breakfast event');
    Time.setSelection(['night']);
    assert.deepEqual(on(friday), ['club', 'untilFive', 'sleepover', 'afterHours', 'hackathon', 'runOfNights']);
});

test('late in the evening, an exhibition that has closed for the day is not on tonight', () => {
    const saturday = '2026-12-26', sunday = '2026-12-27';
    for (const [now, day, expected] of [
        ['2026-12-27T00:00:00Z', saturday, [0, 1, 2]],  // 7pm
        ['2026-12-27T02:00:00Z', saturday, [1, 2]],     // 9pm
        ['2026-12-27T06:00:00Z', saturday, [2]],        // 1am: Saturday's night
        ['2026-12-27T06:00:00Z', sunday, [0, 1, 2]],    // and the evening to come
    ]) {
        const { Time, occ, filter } = setup({ now });
        Time.setSelection(['evening', 'night']);
        const runs = [occ('2026-12-01', '10am', '2027-01-15', '8pm'), occ('2026-12-01', '5pm', '2027-01-15', '11pm'), occ('2026-12-01', '9pm', '2027-01-15', '4am')];
        assert.deepEqual([...filter(day, day, ...runs)].map(event => event.id), expected, now);
    }
});

test('a club night that is still on at 5:30am is in Now & Later only', () => {
    const { Time, occ, filter } = setup({ now: '2026-12-26T10:30:00Z' }); // Saturday, 5:30am
    const saturday = '2026-12-26', club = occ('2026-12-25', '11pm', saturday, '6am');
    for (const [times, count] of [[['now'], 1], [['evening', 'night'], 0], [['morning'], 0], [null, 1]]) {
        Time.setSelection(times);
        assert.equal(filter(saturday, saturday, club).length, count, String(times));
    }
});

test('under chosen hours, what starts in them goes first, then what began before, then what has no time', () => {
    const saturday = '2026-12-26', sunday = '2026-12-27';
    const { ctx, Time, occ, filter } = setup({ now: '2026-12-26T17:00:00Z' }); // Saturday noon
    const places = (...occurrences) => [...filter(saturday, saturday, ...occurrences)].map(event => event.hoursPlace);
    const show = occ(saturday, '8pm', saturday, '10pm'), market = occ(saturday, '8am', saturday, '8pm'), club = occ(saturday, '11pm', sunday, '6am');
    const film = occ(saturday), exhibition = occ('2026-12-01', '10am', '2027-01-15', '7pm');
    Time.setSelection(['evening', 'night']);
    assert.deepEqual(places(show, market, club, film, exhibition), [0, 1, 0, 2, 1]);
    assert.equal(Time.earlierText(), 'Starts before 5pm');
    // The showing that starts in the hours is the one to name
    const both = filter(saturday, saturday, [film, occ(saturday, '3pm', saturday, '7pm'), show])[0];
    assert.equal(both.matching_occurrences[0], show);
    assert.equal(both.matching_occurrences.length, 3);
    assert.equal(both.hoursPlace, 0);
    // An end outside the hours makes no difference
    Time.setSelection(['evening']);
    assert.deepEqual(places(show, occ(saturday, '6pm', saturday, '8pm'), occ(saturday, '8pm'), occ(saturday, '4pm', saturday, '8pm')), [0, 0, 0, 1]);
    // Without hours there is nothing to start before
    Time.setSelection(['now']);
    assert.deepEqual(places(show, market, exhibition, film), [0, 0, 0, 0]);

    // However popular: only the reader's own likes count for more
    Time.setSelection(['evening', 'night']);
    const [inside, before, unknown] = filter(saturday, saturday, show, market, film);
    const score = (event, tags = [], urls = []) => ctx.DiscoveryRanking.score({ ...event, tags, urls }, {});
    const popular = [['Festival', 'Concert', 'Exhibition', 'Free'], ['https://a.org', 'https://b.org', 'https://c.org']];
    assert.ok(score(inside) > score(before, ...popular));
    assert.ok(score(before) > score(unknown, ...popular));
});

test('a session without a listed time stays while the hours chosen are not over', () => {
    const friday = '2026-12-25', saturday = '2026-12-26';
    for (const [now, times, day, expected] of [
        ['2026-12-26T16:00:00Z', ['morning'], saturday, 1],             // 11am
        ['2026-12-26T18:00:00Z', ['morning'], saturday, 0],             // 1pm: the morning is over
        ['2026-12-26T18:00:00Z', ['evening', 'night'], saturday, 1],
        ['2026-12-26T06:00:00Z', ['evening', 'night'], friday, 0],      // 1am: its day is over
        ['2026-12-26T18:00:00Z', ['morning'], '2026-12-27', 1],         // tomorrow
    ]) {
        const { Time, occ, filter } = setup({ now });
        Time.setSelection(times);
        assert.equal(filter(day, day, occ(day)).length, expected, `${now} ${times}`);
    }
});

test('under chosen hours, unlisted hours keep out what is on for days, but not a show', () => {
    const { Time, ctx, occ } = setup({ now: '2026-12-26T17:00:00Z' }); // Saturday noon
    const day = new ctx.Date(2026, 11, 26), days = Array.from({ length: 5 }, (_, i) => `2026-12-${26 + i}`);
    const events = {
        dates: { event_type: 'Browsable', occurrences: days.map(date => occ(date)) },
        run: { event_type: 'Browsable', occurrences: [occ('2026-12-01', '', '2027-01-15')] },
        lanterns: { event_type: 'Browsable', occurrences: days.map(date => occ(date, '5pm', date, '10pm')) },
        season: { event_type: 'Performance', occurrences: [occ('2026-12-01', '', '2027-01-15')] },
        film: { event_type: 'Performance', occurrences: days.map(date => occ(date)) },
    };
    ctx.FilterManager.init({ appState: { allEvents: Object.entries(events).map(([id, event]) => ({ id, ...event })) }, config: {} });
    const found = () => ctx.FilterManager.filterEventsByDateRange(day, day, Time.hasHours() ? Time : null).map(event => `${event.id} ${event.hoursPlace}`);
    Time.setSelection(['evening', 'night']);
    assert.deepEqual([...found()], ['lanterns 0', 'season 2', 'film 2']);
    Time.setSelection(['now']);
    assert.deepEqual([...found()], ['dates 0', 'run 0', 'lanterns 0', 'season 0', 'film 0']);
});

test('labels and link values follow the selection', () => {
    const { Time, button } = setup();
    for (const [values, label, kept] of [
        [null, 'Any Time', null],
        [['now'], 'Now & Later', ['now']],
        [['evening'], 'Evening', ['evening']],
        [['night', 'evening'], 'After 5pm', ['evening', 'night']],
        [['morning', 'afternoon'], 'Before 5pm', ['morning', 'afternoon']],
        [['morning', 'evening'], '2 Times', ['morning', 'evening']],
        [['18-22'], '6pm–10pm', ['18-22']],
        [['12-17'], 'Afternoon', ['afternoon']],
        [['20-29'], 'After 8pm', ['20-29']],
        [['morning', 'afternoon', 'evening', 'night'], 'Any Time', null],
        [['nonsense', '30-40', '9-8'], 'Any Time', null],
    ]) {
        Time.setSelection(values);
        assert.equal(Time.label(), label);
        assert.deepEqual(list(Time.selection()), kept);
        assert.equal(button.getAttribute('aria-label'), `Time of day: ${label}`);
    }
});

test('hours beside a separate part of the day are two times', () => {
    const { Time, open, tick, pick, changes, button } = setup({ today: false });
    open();
    pick('From', 18);
    pick('Until', 22);
    tick('Morning');
    assert.deepEqual(list(changes.at(-1)), ['5-12', '18-22']);
    assert.match(button.textContent, /^2 Times/);
    Time.setSelection(['6-8', '10-11']);
    assert.match(button.textContent, /^2 Times/);
});

test('parts and hours are two ways to set the same thing', () => {
    const { Time, tick, pick, open, row, panel, changes } = setup({ now: '2026-12-26T13:00:00Z' });
    open();
    const checked = name => row(name).querySelector('input').checked;
    assert.deepEqual([checked('Any Time'), checked('Now & Later')], [false, true], 'today starts with what is not over');
    assert.equal(panel.querySelector('.selector-empty-message').textContent, 'Events that are over are hidden.');
    tick('Evening');
    assert.equal(checked('Now & Later'), false);
    assert.deepEqual([row('From').querySelector('select').value, row('Until').querySelector('select').value].map(Number), [17, 21]);
    assert.match(panel.querySelector('.selector-empty-message').textContent, /^Events that are over and multi-day events without listed hours are hidden/);
    pick('Until', 29);
    assert.deepEqual(list(Time.selection()), ['evening', 'night']);
    pick('From', 19);
    assert.equal(Time.label(), 'After 7pm');
    assert.equal(row('Evening').querySelector('input').indeterminate, true);
    pick('Until', 18); // before the start: the start gives way
    assert.equal(Time.label(), 'Before 6pm');
    tick('Morning');
    assert.deepEqual(list(Time.selection()), ['12-18']);
    tick('Any Time');
    assert.equal(Time.selection(), null);
    assert.equal(panel.querySelector('.selector-empty-message'), null, 'nothing is hidden');
    tick('Now & Later');
    assert.deepEqual(list(Time.selection()), ['now']);
    tick('Now & Later');
    assert.equal(Time.selection(), null);
    tick('Evening');
    tick('Evening');
    assert.deepEqual(list(Time.selection()), ['now'], 'without a part it is as it began');
    assert.equal(changes.length, 10);
});

test('parts of today that are over are left out, unless selected', () => {
    const { rows, open, Time } = setup();
    open();
    const names = () => rows().map(label => label.textContent.match(/^(Any Time|Now & Later|Morning|Afternoon|Evening|Late Night)/)?.[1]).filter(Boolean);
    assert.deepEqual(names(), ['Any Time', 'Now & Later', 'Evening', 'Late Night']);
    Time.setSelection(['morning']);
    assert.deepEqual(names(), ['Any Time', 'Now & Later', 'Morning', 'Evening', 'Late Night']);
    const other = setup({ today: false });
    other.open();
    assert.equal(other.rows().length, 7, 'no Now & Later on other days');
});

test('today leaves out what is over, unless any time is chosen; other days do not', () => {
    const { Time, occ, filter } = setup();
    const ids = events => [...events].map(event => event.id);
    const today = '2026-12-26';
    const occurrences = [
        occ(today, '2pm', today, '4pm'),                // over
        occ(today, '7pm', today, '10pm'),               // on now
        occ(today, '5pm'),                              // no end: over 3 hours after it starts
        occ(today, '6pm'),
        occ(today),                                     // no time: all day
        occ('2026-12-01', '', '2027-01-15'),            // a run
        occ(today, '10pm', today, '12am'),              // an end that reads as before the start
    ];
    assert.deepEqual(ids(filter(today, today, ...occurrences)), [1, 3, 4, 5, 6]);
    Time.setSelection(['afternoon', 'evening']);
    assert.deepEqual(ids(filter(today, today, ...occurrences)), [1, 3, 4], 'hours leave it out too, and the run without hours');
    Time.setSelection(null);
    const all = filter(today, today, ...occurrences, occ('2026-12-25', '2pm', '2026-12-25', '4pm'));
    assert.deepEqual(ids(all), [0, 1, 2, 3, 4, 5, 6], 'all of today, but not the day before');
    assert.equal(all[0].timing, 0, 'and what is over does not go first');
    Time.setSelection(['now']);
    const both = filter(today, '2026-12-27', [occurrences[0], occ('2026-12-27', '2pm')]);
    assert.equal(both[0].matching_occurrences.length, 1, 'only the date still to come');
    assert.deepEqual(ids(filter('2026-12-27', '2026-12-27', occ('2026-12-27', '1pm'))), [0]);
});

test('after midnight, a party from last night that is still on counts as today', () => {
    const { occ, filter } = setup({ now: '2026-12-27T06:00:00Z' }); // 1am on Sunday
    const party = occ('2026-12-26', '10pm', '2026-12-27', '4am');
    assert.equal(filter('2026-12-27', '2026-12-27', party).length, 1);
    assert.equal(filter('2026-12-28', '2026-12-28', party).length, 0);
    // The date of the next day is often missing
    assert.equal(filter('2026-12-27', '2026-12-27', occ('2026-12-26', '10pm', '2026-12-26', '4am')).length, 1);
    assert.equal(filter('2026-12-27', '2026-12-27', occ('2026-12-26', '6pm', '2026-12-26', '12am')).length, 0);
});

test('a late start without a listed end is not over at midnight', () => {
    const { occ, filter } = setup({ now: '2026-12-27T05:30:00Z' }); // 12:30am on Sunday
    const events = filter('2026-12-27', '2026-12-27', occ('2026-12-26', '11pm'), occ('2026-12-26', '9pm'), occ('2026-12-26'));
    assert.deepEqual([...events].map(event => event.id), [0]);
});

test('after midnight, what is still on ranks above the coming day', () => {
    const { occ, filter } = setup({ now: '2026-12-27T05:30:00Z' }); // 12:30am on Sunday
    const day = '2026-12-27', eve = '2026-12-26';
    const events = filter(day, day, occ(eve, '10pm', day, '4am'), occ(day, '1am'), occ(day, '11am'), occ(day, '8pm'), occ(eve, '10pm', day, '1am'));
    assert.deepEqual([...events].map(event => event.timing), [2, 3, 1, 1, 1]);
});

test('a session that ends after midnight without a date is on until then', () => {
    const { ctx, occ } = setup();
    const party = occ('2026-12-26', '5pm', '2026-12-26', '3am');
    assert.equal(ctx.Utils.isOccurrenceOver(party, new Date('2026-12-27T04:00:00Z')), false); // 11pm
    assert.equal(ctx.Utils.isOccurrenceOver(party, new Date('2026-12-27T08:30:00Z')), true);
    ctx.TimeSelector.setSelection(['night']);
    assert.equal(ctx.TimeSelector.matches(party), true);
});

test('sessions that start soon outrank later ones, and both outrank runs', () => {
    const { ctx, occ, filter } = setup();
    const today = '2026-12-26';
    const events = filter(today, today, occ(today, '10pm'), occ(today, '6pm'), occ('2026-12-01', '', '2027-01-15'),
        [occ('2026-12-01', '', '2027-01-15'), occ(today, '8pm', today, '10pm')], occ(today));
    assert.deepEqual([...events].map(event => event.timing), [3, 1, 0, 2, 1]);
    const score = event => ctx.DiscoveryRanking.score(event, {});
    assert.ok(score({ ...events[0], tags: [] }) > score({ ...events[2], tags: ['Exhibition'] }));
    assert.equal(filter('2026-12-27', '2026-12-27', occ('2026-12-27', '8pm'))[0].timing, 2);
});
