const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load, fixedDate } = require('./helpers/uiHarness.cjs');

const NOW = '2026-12-26T19:00:00Z'; // Saturday, 2pm in New York
const { EventTimes, Utils, FormatColors } = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/formatColors.js', 'FormatColors'],
    ['core/schedule.js', 'Schedule'], ['ui/eventTimes.js', 'EventTimes']], { Date: fixedDate(NOW), window: {}, document: {} });
FormatColors.configure({ Performance: ['Concert', 'Theater Show'], Browsable: ['Exhibition'] });

const occ = (day, startTime = '', endTime = '', endDay = day) => ({
    start: Utils.parseDateInZone(day, startTime), end: Utils.parseDateInZone(endDay, endTime || startTime),
    originalStartTime: startTime, originalEndTime: endTime });
const event = (event_type, ...occurrences) => ({ event_type, occurrences });
const text = (...args) => EventTimes.words(event(...args)).text;
const again = (...args) => { const { sameDay, dates, more } = EventTimes.again(event(...args)); return [sameDay, dates, more]; };

test('the time of an event is said by how far away it is', () => {
    const cases = [
        [occ('2026-12-26', '1pm', '4pm'), 'Now until 4pm'],
        [occ('2026-12-26', '1pm'), 'Now since 1pm'],
        [occ('2026-12-26', '2:25pm', '4pm'), 'In 25 min, 2:25pm to 4pm'],
        [occ('2026-12-26', '3pm'), '3pm today'],
        [occ('2026-12-26', '8pm', '10pm'), '8pm to 10pm'],
        [occ('2026-12-27', '8pm'), 'Tomorrow, 8pm'],
        [occ('2026-12-30', '8pm', '10pm'), 'Wednesday, Dec 30, 8pm to 10pm'],
        [occ('2027-01-09', '8pm'), 'Sat, Jan 9, 8pm'],
        [occ('2026-12-27'), 'Tomorrow, time on the event’s site'],
        [occ('2026-12-26', '9am', '10am'), 'Ended today, 9am'],
        [occ('2026-12-19', '8pm'), 'Ended Sat, Dec 19, 8pm']
    ];
    for (const [occurrence, words] of cases) assert.equal(text('Concert', occurrence), words);
    assert.equal(EventTimes.words(event('Concert')).text, '');
    const isLive = occurrence => EventTimes.words(event('Concert', occurrence)).isLive;
    assert.deepEqual([occ('2026-12-26', '1pm', '4pm'), occ('2026-12-26', '2:25pm'), occ('2026-12-26', '3pm')].map(isLive), [true, true, false]);
});

test('what is on for days goes by its last day', () => {
    const run = (from, to, ...times) => text('Exhibition', occ(from, times[0], times[1], to));
    assert.equal(run('2026-12-01', '2027-01-30', '12pm', '6pm'), 'Through Jan 30, 12pm to 6pm');
    assert.equal(run('2026-12-01', '2027-01-30'), 'Through Jan 30');
    assert.equal(run('2027-01-05', '2027-01-30'), 'Opens Jan 5 to Jan 30');
    assert.equal(run('2026-12-01', '2026-12-20'), 'Ended Dec 20');
    const open = { ...occ('2026-12-01', '', '', '2027-12-01'), precision: { end: 'open' } };
    assert.equal(text('Exhibition', open), 'Ongoing', 'an end nobody has published is not named');
    // Of a show, only its season is known
    assert.equal(text('Theater Show', occ('2026-11-20', '', '', '2027-01-03')), 'See site for times, through Jan 3');
});

test('when it comes again is said once, and what is left out is counted', () => {
    const on = (...days) => days.map(day => occ(day, '8pm'));
    assert.deepEqual(again('Concert', ...on('2026-12-26')), ['', '', 0]);
    assert.deepEqual(again('Concert', occ('2026-12-26', '5pm'), occ('2026-12-26', '8pm'), occ('2026-12-26', '9:30pm')), ['Also at 8pm and 9:30pm today', '', 0]);
    assert.deepEqual(again('Concert', ...on('2026-12-26', '2027-01-04')), ['', 'Also Mon, Jan 4', 0]);
    assert.deepEqual(again('Concert', ...on('2026-12-26', '2027-01-04', '2027-01-14', '2027-02-03')), ['', 'Also Mon, Jan 4, Thu, Jan 14 and Wed, Feb 3', 0], 'not "and 1 more date"');
    assert.deepEqual(again('Concert', ...on('2026-12-26', '2027-01-04', '2027-01-14', '2027-02-03', '2027-02-19')), ['', 'Also Mon, Jan 4 and Thu, Jan 14', 2]);
    assert.deepEqual(again('Concert', ...on('2026-12-26', '2027-01-02', '2027-01-09', '2027-01-16')), ['', 'Saturdays', 3]);
});
