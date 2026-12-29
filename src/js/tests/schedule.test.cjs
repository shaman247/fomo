const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load, fixedDate } = require('./helpers/uiHarness.cjs');

const NOW = '2026-12-26T19:00:00Z'; // Saturday, 2pm in New York
const { Schedule, Utils, FormatColors } = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'],
    ['core/formatColors.js', 'FormatColors'], ['core/schedule.js', 'Schedule']], { Date: fixedDate(NOW), window: {}, document: {} });
FormatColors.configure({ Shows: ['Concert', 'Theater Show', 'Screening'], Sports: ['Sports'], Exhibits: ['Exhibition'],
    Markets: ['Market'], Classes: ['Class'], Activities: ['Self-Paced Challenge', 'Storytime', 'Game'], Talks: ['Reading', 'Talk'] });

const occ = (day, startTime = '', endTime = '', endDay = day) => ({
    start: Utils.parseDateInZone(day, startTime), end: Utils.parseDateInZone(endDay, endTime || startTime),
    originalStartTime: startTime, originalEndTime: endTime });
const plus = (day, n) => new Date(Date.parse(day) + n * 86400000).toISOString().slice(0, 10);
/** Dates from a first day, by how many days each comes after it. */
const event = (event_type, first, offsets, ...times) => ({ event_type, occurrences: offsets.map(n => occ(plus(first, n), ...times)) });
const range = (count, step = 1) => Array.from({ length: count }, (_, i) => i * step);
const run = (event_type, from, to, start = '', end = '') => ({ event_type, occurrences: [occ(from, start, end, to)] });
const saturday = '2026-12-26';

test('a market listed as sixty single days is the same as one listed as a run', () => {
    const asDates = event('Market', '2026-12-25', range(66)), asRun = run('Market', '2026-12-25', '2027-02-28');
    for (const market of [asDates, asRun]) {
        assert.equal(Schedule.isMultiDay(market), true);
        const { start, end } = Schedule.runOf(market);
        assert.deepEqual([start, end].map(Utils.formatDateShort), ['Dec 25', 'Feb 28']);
        assert.ok(Schedule.isOpen(market, market.occurrences[0]));
        assert.equal(Schedule.note(market), '');
    }
    // Also on one of its days alone, which is what the date filter leaves
    assert.equal(Schedule.isMultiDay({ ...asDates, matching_occurrences: [asDates.occurrences[1]] }), true);
});

test('on for days is something to drop in on, on most days in a row', () => {
    const multi = (...args) => Schedule.isMultiDay(event(...args));
    assert.equal(multi('Exhibition', saturday, [0, 1], '10am', '4pm'), true, 'a weekend');
    assert.equal(multi('Exhibition', saturday, range(40).filter(n => (n + 6) % 7 > 1), '12pm', '6pm'), true, 'closed two days a week');
    assert.equal(multi('Self-Paced Challenge', saturday, range(9)), true);
    assert.equal(multi('Market', saturday, range(40).filter(n => [0, 2, 4, 6].includes(n % 7)), '8am', '6pm'), false, 'a market on four fixed days');
    assert.equal(multi('Market', saturday, range(8, 7), '8am', '3pm'), false);
    assert.equal(multi('Exhibition', saturday, [0], '6pm', '8pm'), false);
    assert.equal(multi('Screening', saturday, range(9)), false, 'a film has showings, listed or not');
    assert.equal(multi('Class', saturday, range(9), '6pm'), false);
});

test('the date rules go by what people do there, not by the group a format is filtered in', () => {
    const isOn = type => Schedule.isMultiDay(run(type, '2026-11-20', '2027-01-03'));
    assert.deepEqual(['Concert', 'Sports', 'Reading', 'Storytime'].map(isOn), [false, false, false, false], 'a start to be there for');
    assert.deepEqual(['Exhibition', 'Talk', 'Game'].map(isOn), [true, true, true]);
    const isOpen = type => Schedule.isMultiDay(event(type, '2026-12-25', range(30)));
    assert.deepEqual(['Exhibition', 'Market', 'Self-Paced Challenge', 'Game', 'Class'].map(isOpen), [true, true, true, false, false]);
});

test('a show whose season is all that is listed has a start we do not know', () => {
    const season = run('Theater Show', '2026-11-20', '2027-01-03');
    assert.equal(Schedule.isMultiDay(season), false);
    assert.equal(Schedule.runOf(season), null);
    assert.equal(Schedule.isOpen(season, season.occurrences[0]), false);
    assert.equal(Schedule.note(season), 'Through Jan 3');
    const residency = run('Concert', '2026-12-21', '2026-12-30', '8:45pm', '7pm');
    assert.equal(Schedule.isMultiDay(residency), true);
    assert.equal(Schedule.note(residency), '8:45pm', 'the end is that of the last night');
});

test('the hours of a run are those of the next day on screen', () => {
    const lanterns = event('Exhibition', saturday, range(9), '5pm', '10pm');
    assert.equal(Schedule.note(lanterns), '5pm–10pm');
    // One day with a time says nothing about today
    const village = event('Market', saturday, range(30));
    village.occurrences[1] = occ('2026-12-27', '2:30pm', '5:30pm');
    assert.equal(Schedule.note(village), '');
    // An opening night within a run is an evening like any other
    const show = run('Exhibition', '2026-12-01', '2027-01-15');
    const opening = occ(saturday, '6pm', '8pm');
    show.occurrences.push(opening);
    assert.equal(Schedule.isMultiDay({ ...show, matching_occurrences: [show.occurrences[0], opening] }), false);
    assert.equal(Schedule.isMultiDay({ ...show, matching_occurrences: [show.occurrences[0]] }), true);
});

test('the last day of what is on for days, and of a season without times', () => {
    const last = e => { const day = Schedule.lastDay(e); return day === null ? null : new Date(day * 86400000).toISOString().slice(0, 10); };
    assert.equal(last(run('Exhibition', '2026-12-01', '2027-01-15')), '2027-01-15');
    assert.equal(last(event('Market', saturday, range(9), '10am', '6pm')), '2027-01-03', 'listed as single days');
    assert.equal(last(run('Musical', '2026-12-01', '2027-02-04')), '2027-02-04');
    assert.equal(last(event('Musical', saturday, range(9), '8pm')), null, 'each evening is at a time');
    assert.equal(last(event('Class', saturday, [0, 7, 14], '6pm')), null);
    const open = run('Exhibition', '2026-12-01', '2027-01-15');
    open.occurrences[0].precision = { end: 'open' };
    assert.equal(Schedule.lastDay(open), Infinity, 'no end published');
});

test('how often an event comes, in words', () => {
    const often = (first, offsets) => Schedule.howOften(event('Class', first, offsets, '6pm'));
    const weekly = (...weekdays) => range(6, 7).flatMap(week => weekdays.map(day => week + day)); // 0: Saturday
    assert.equal(often(saturday, range(20)), 'Daily');
    assert.equal(often(saturday, range(6, 7)), 'Saturdays');
    assert.equal(often(saturday, [0, 7, 21, 28, 35]), 'Saturdays', 'a week off');
    assert.equal(often(saturday, weekly(0, 1)), 'Weekends');
    assert.equal(often(saturday, weekly(2, 3, 4, 5, 6)), 'Weekdays');
    assert.equal(often(saturday, weekly(0, 1, 3, 4, 5, 6)), 'Daily except Mon');
    assert.equal(often(saturday, weekly(0, 1, 4, 5, 6)), 'Wed–Sun');
    assert.equal(often(saturday, weekly(0, 1, 2, 6)), 'Fri–Mon');
    assert.equal(often(saturday, weekly(0, 6)), 'Fri and Sat');
    assert.equal(often(saturday, weekly(0, 2, 4, 6)), 'Mon, Wed, Fri, Sat');
    assert.equal(often(saturday, weekly(0, 2, 3, 5, 6)), '5 days a week');
    assert.equal(often(saturday, range(5, 14)), 'Every other Saturday');
    assert.equal(often('2027-01-05', [0, 28, 56]), '1st Tuesdays');
    assert.equal(often('2026-12-30', [0, 28, 56]), 'Last Wednesdays');
    assert.equal(often(saturday, [0, 28, 63]), '4th Saturdays');
    assert.equal(often('2027-01-28', [0, 28, 56]), 'Monthly', 'each is the 4th and the last');
    for (const none of [[0], [0, 7], [0, 1, 2], [0, 4, 8, 13, 21, 28], [0, 7, 14, 17, 30]]) assert.equal(often(saturday, none), '', String(none));
    assert.equal(often('2026-12-05', [0, 7, 14, 21]), '', 'what is over does not count');
});

test('a date out of line with the rest is not called by their name', () => {
    const market = event('Market', '2026-12-30', range(11, 7), '8am', '2pm'); // Wednesdays
    const sunday = occ('2026-12-27', '8am', '2pm');
    market.occurrences.unshift(sunday);
    assert.equal(Schedule.howOften(market), 'Wednesdays');
    assert.equal(Schedule.note({ ...market, matching_occurrences: [sunday] }), '');
    assert.equal(Schedule.note({ ...market, matching_occurrences: [market.occurrences[1]] }), 'Wednesdays');
});
