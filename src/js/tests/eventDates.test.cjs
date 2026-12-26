const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Noon in New York on Wednesday, Dec 23
const NOW = Date.parse('2026-12-23T17:00:00Z');

function load() {
    class FixedDate extends Date {
        constructor(...args) { super(...(args.length ? args : [NOW])); }
        static now() { return NOW; }
    }
    const context = vm.createContext({ Date: FixedDate, Intl });
    for (const file of ['constants', 'utils']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, `../core/${file}.js`), 'utf8'), context);
    }
    const Utils = vm.runInContext('Utils', context);
    const occ = (day, from = '', to = '', lastDay = day) => ({
        start: Utils.parseDateInZone(day, from), end: Utils.parseDateInZone(lastDay, to || from),
        originalStartTime: from, originalEndTime: to
    });
    // `matching` counts the leading occurrences the date filter matched
    const dates = (occurrences, matching) => JSON.parse(JSON.stringify(Utils.buildEventDateTime({
        occurrences, matching_occurrences: matching.map(i => occurrences[i])
    })));
    return { occ, dates, Utils };
}
const day = n => `2026-12-${String(n).padStart(2, '0')}`;
const daily = (occ, from, to, ...times) => Array.from({ length: to - from + 1 }, (_, i) => occ(day(from + i), ...times));

test('other dates drop the past, sort, and collapse into a range', () => {
    const { occ, dates } = load();
    const run = daily(occ, 14, 31);                       // Dec 14 … Dec 31, every day
    const shuffled = [run[9], ...run.slice(10).reverse(), ...run.slice(0, 9)];
    assert.deepEqual(dates(shuffled, [0]), {
        matchingText: 'Dec 23', otherText: 'Dec 24 – Dec 31', otherCount: 8, otherParts: 1
    });
});

test('days are 24 hours by the clock on the wall when the clocks change', () => {
    const { occ, Utils } = load();
    for (const [from, to] of [['2027-03-13', '2027-03-14'], ['2027-11-06', '2027-11-07'], ['2026-12-26', '2026-12-27']]) {
        assert.equal(Utils.isRun(occ(from, '6pm', '', to)), true, from);
        assert.equal(Utils.isRun(occ(from, '6pm', '5pm', to)), false, from);
        // "10pm – 4am" without the date it ends on
        assert.equal(+Utils.listedEnd(occ(from, '10pm', '4am')), +Utils.parseDateInZone(to, '4am'), from);
    }
    assert.equal(Utils.isRun({ start: new Date(NaN), end: new Date(NaN) }), false);
});

test('a day with other times, or a gap, starts a new range', () => {
    const { occ, dates } = load();
    const occurrences = [occ(day(23), '10am', '5pm'),
        ...daily(occ, 24, 26, '10am', '5pm'), occ(day(27), '10am', '3pm'), ...daily(occ, 29, 30, '10am', '5pm')];
    const { otherText, otherCount, otherParts } = dates(occurrences, [0]);
    assert.equal(otherText, 'Dec 24 – Dec 26: 10am–5pm; Dec 27: 10am–3pm; Dec 29 – Dec 30: 10am–5pm');
    assert.equal(otherCount, 6);
    assert.equal(otherParts, 3);
});

test('several showings on one day are one date, in time order', () => {
    const { occ, dates } = load();
    const occurrences = [occ(day(23), '8pm'), occ(day(24), '8pm'), occ(day(24), '2pm'), occ(day(25), '2pm'), occ(day(25), '8pm')];
    assert.deepEqual(dates(occurrences, [0]), {
        matchingText: 'Dec 23: 8pm', otherText: 'Dec 24 – Dec 25: 2pm, 8pm', otherCount: 2, otherParts: 1
    });
});

test('matching dates are collapsed too, and a long run keeps its own range', () => {
    const { occ, dates } = load();
    const occurrences = [occ(day(2), '', '', '2027-01-09'), ...daily(occ, 23, 26)];
    assert.deepEqual(dates(occurrences, [0, 1, 2, 3]), {
        matchingText: 'Dec 2 – Jan 9; Dec 23 – Dec 25', otherText: 'Dec 26', otherCount: 1, otherParts: 1
    });
});

test('nights that end before dawn belong to the evening they started', () => {
    const { occ, dates } = load();
    const night = n => occ(day(n), '5pm', '3am', day(n + 1));
    // The night of Dec 22 ended at 3am today: it is over
    const { matchingText, otherText, otherCount } = dates([night(22), night(23), night(24), night(25)], [1]);
    assert.equal(matchingText, 'Dec 23: 5pm–3am');
    assert.equal(otherText, 'Dec 24 – Dec 25: 5pm–3am');
    assert.equal(otherCount, 2);
});

test('a night has one date, however late it ends', () => {
    const { occ, dates } = load();
    const text = (...args) => dates([occ(...args)], [0]).matchingText;
    assert.equal(text(day(26), '10pm', '4am', day(27)), 'Dec 26, 10pm–4am');
    assert.equal(text(day(26), '11pm', '6am', day(27)), 'Dec 26, 11pm–6am');
    assert.equal(text(day(26), '6pm', '5pm', day(27)), 'Dec 26, 6pm – Dec 27, 5pm');
    assert.equal(text(day(26), '9pm', '4am', day(28)), 'Dec 26, 9pm – Dec 28, 4am');
    assert.equal(dates([25, 26].map(n => occ(day(n), '11pm', '6am', day(n + 1))), [0, 1]).matchingText, 'Dec 25 – Dec 26: 11pm–6am');
});

test('an event whose dates are all over still says when it was', () => {
    const { occ, dates } = load();
    assert.deepEqual(dates([occ(day(10)), occ(day(12))], []), {
        matchingText: '', otherText: 'Dec 10; Dec 12', otherCount: 2, otherParts: 2
    });
});
