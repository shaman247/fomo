// A device far from the city: nothing here may depend on its zone
process.env.TZ = 'Asia/Tokyo';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createDocument } = require('./helpers/miniDom.cjs');

const NOW = new Date('2026-12-26T17:00:00Z'); // noon in New York

function setup({ now = NOW, userAgent = '' } = {}) {
    class FixedDate extends Date {
        constructor(...args) { super(...(args.length ? args : [now])); }
        static now() { return +now; }
    }
    const context = vm.createContext({
        console, URL, URLSearchParams, Intl, Date: FixedDate, document: createDocument(),
        navigator: { userAgent }, window: { location: { hostname: 'events.test' }, __CITY__: { timezone: 'America/New_York' } }
    });
    for (const [file, name] of [['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['ui/calendarLinks.js', 'CalendarLinks']]) {
        vm.runInContext(`${fs.readFileSync(path.join(__dirname, '..', file), 'utf8')}\nthis.${name} = ${name};`, context);
    }
    const { CalendarLinks, Utils } = context;
    // As DataManager parses the exported [start day, start time, end day, end time, precision]
    const occ = (day, time = '', endDay = '', endTime = '', precision) => ({
        start: Utils.parseDateInZone(day, time), end: Utils.parseDateInZone(endDay || day, endTime || time),
        originalStartTime: time, originalEndTime: endTime, ...(precision && { precision })
    });
    const entry = (occurrences, extra = {}, details) => CalendarLinks.entry({ id: 7, name: 'Show', occurrences, ...extra }, details);
    const span = occurrence => { const e = entry([occurrence]); return [e.from, e.to, e.when]; };
    // What a calendar reads: unfolded lines by property name
    const read = (e, part = 'VEVENT') => Object.fromEntries(CalendarLinks.ics(e).replace(/\r\n /g, '')
        .split(`BEGIN:${part}\r\n`)[1]?.split(`END:${part}`)[0].split('\r\n').filter(Boolean)
        .map(line => [line.slice(0, line.search(/[:;]/)), line.slice(line.search(/[:;]/) + 1)]) || []);
    return { CalendarLinks, occ, entry, span, read };
}

test('a listed time is written as a UTC instant, on both sides of a clock change', () => {
    const { occ, span } = setup();
    assert.deepEqual(span(occ('2026-12-26', '8pm', '', '10pm')), ['20261227T010000Z', '20261227T030000Z', 'Dec 26, 8pm–10pm']);
    assert.deepEqual(span(occ('2027-07-01', '8pm', '', '10pm')).slice(0, 2), ['20270702T000000Z', '20270702T020000Z']);
    // Past midnight, with and without the next day's date
    const late = ['20261227T030000Z', '20261227T070000Z'];
    assert.deepEqual(span(occ('2026-12-26', '10pm', '2026-12-27', '2am')).slice(0, 2), late);
    assert.deepEqual(span(occ('2026-12-26', '10pm', '', '2am')).slice(0, 2), late);
});

test('without a listed end the entry is two hours long and says so', () => {
    const { occ, entry, span } = setup();
    assert.deepEqual(span(occ('2026-12-26', '8pm')), ['20261227T010000Z', '20261227T030000Z', 'Dec 26, 8pm']);
    assert.match(entry([occ('2026-12-26', '8pm')]).details, /No end time is listed: this entry is set to 2 hours\./);
    assert.doesNotMatch(entry([occ('2026-12-26', '8pm', '', '9pm')]).details, /No end time/);
});

test('a date without a time, and a run of days, are all-day entries that end the day after', () => {
    const { occ, entry, span } = setup();
    assert.deepEqual(span(occ('2026-12-26')), ['20261226', '20261227', 'Dec 26, all day']);
    assert.deepEqual(span(occ('2026-12-31')), ['20261231', '20270101', 'Dec 31, all day']);
    assert.deepEqual(span(occ('2026-12-28', '', '2027-01-08')), ['20261228', '20270109', 'Dec 28 – Jan 8, all day']);
    // A run that is on: the days that are left
    assert.deepEqual(span(occ('2026-12-03', '', '2027-01-08')), ['20261226', '20270109', 'Dec 26 – Jan 8, all day']);
    assert.match(entry([occ('2026-12-03', '', '2027-01-08')]).details, /Listed as: Dec 3 – Jan 8/);
    // Across the clock change in March
    assert.deepEqual(span(occ('2027-03-13', '', '2027-03-15')).slice(0, 2), ['20270313', '20270316']);
    const fair = entry([occ('2026-12-27', '10am', '2026-12-29', '5pm')]);
    assert.deepEqual([fair.from, fair.to], ['20261227', '20261230']);
    assert.match(fair.details, /Listed as: Dec 27, 10am – Dec 29, 5pm/);
});

test('endpoints the pipeline made up do not become dates in a calendar', () => {
    const { occ, entry, span } = setup();
    const through = occ('2026-10-11', '', '2026-12-31', '', { start: 'as_of' });
    assert.deepEqual(span(through), ['20261226', '20270101', 'Dec 26 – Dec 31, all day']);
    assert.match(entry([through]).details, /Listed as: Through Dec 31/);
    const ongoing = occ('2026-04-24', '', '2027-02-06', '', { end: 'open' });
    assert.deepEqual(span(ongoing), ['20261226', '20261227', 'Dec 26, all day']);
    assert.match(entry([ongoing]).details, /Listed as: Ongoing since Apr 24/);
    assert.deepEqual(span(occ('2027-01-05', '', '2027-04-05', '', { end: 'open' })), ['20270105', '20270106', 'Jan 5, all day']);
});

test('the entry is for the next date: filtered dates first, begun and finished ones last', () => {
    const { occ, entry } = setup({ now: new Date('2026-12-27T01:30:00Z') }); // Dec 26, 8:30pm
    const day = (events, matching) => entry(events, matching && { matching_occurrences: matching })?.when;
    const [matinee, early, late, next, sunday] = [occ('2026-12-26', '2pm'), occ('2026-12-26', '7pm'),
        occ('2026-12-26', '10pm'), occ('2026-12-27', '7pm'), occ('2027-01-03', '7pm')];
    const run = occ('2026-12-10', '', '2027-01-03');
    assert.equal(day([matinee, early, late]), 'Dec 26, 10pm');
    assert.equal(day([matinee, early, next], [early]), 'Dec 26, 7pm', 'still on, and the only one selected');
    assert.equal(day([matinee, next, sunday], [sunday]), 'Jan 3, 7pm');
    assert.equal(day([matinee, next, sunday], [matinee]), 'Dec 27, 7pm', 'nothing left of the selected dates');
    assert.equal(day([run, next]), 'Dec 27, 7pm', 'the show, not the span it is in');
    assert.equal(day([matinee]), undefined);
    assert.equal(entry([]), null);
});

test('the Google link carries the entry', () => {
    const { CalendarLinks, occ, entry } = setup();
    const url = new URL(CalendarLinks.googleUrl(entry([occ('2026-12-26', '8pm', '', '10pm')],
        { name: 'Rock &amp; **Roll** + more', description: 'Loud.\nVery loud.' },
        { place: 'Hall, 1 Main St', site: 'https://hall.test/a?b=1&c=2', url: 'https://events.test/?event=7' })));
    assert.equal(url.origin + url.pathname, 'https://calendar.google.com/calendar/render');
    assert.deepEqual(Object.fromEntries(url.searchParams), {
        action: 'TEMPLATE', text: 'Rock & Roll + more', dates: '20261227T010000Z/20261227T030000Z', location: 'Hall, 1 Main St',
        details: 'Loud.\nVery loud.\n\nEvent page: https://hall.test/a?b=1&c=2\n\nOn the map: https://events.test/?event=7'
    });
});

test('the file is valid iCalendar: escaped, CRLF, folded at 75 bytes between characters', () => {
    const { CalendarLinks, occ, entry, read } = setup();
    const long = `Fête; “jazz”, soul \\ funk\r\n${'🎷é'.repeat(60)}`;
    const e = entry([occ('2026-12-26', '8pm', '', '10pm')], { name: 'A, B; C\\D', description: long },
        { place: 'Hall, 1 Main St', url: 'https://events.test/?lat=1&event=7' });
    const file = CalendarLinks.ics(e);
    assert.ok(file.endsWith('END:VCALENDAR\r\n'));
    assert.equal(file.replaceAll('\r\n', '').search(/[\r\n]/), -1);
    for (const line of file.split('\r\n')) assert.ok(Buffer.byteLength(line) <= 75, line);
    assert.ok(!file.includes('\uFFFD') && file.isWellFormed());

    const fields = read(e);
    assert.equal(fields.SUMMARY, 'A\\, B\\; C\\\\D');
    assert.equal(fields.LOCATION, 'Hall\\, 1 Main St');
    assert.equal(fields.DESCRIPTION, `Fête\\; “jazz”\\, soul \\\\ funk\\n${'🎷é'.repeat(60)}\\n\\nOn the map: https://events.test/?lat=1&event=7`);
    assert.equal(fields.DTSTAMP, '20261226T170000Z');
    assert.equal(fields.URL, 'https://events.test/?lat=1&event=7');
    assert.equal(fields.UID, '7-20261227T010000Z@events.test');
    assert.equal(fields.TRANSP, undefined);
});

test("a timed entry is on the city's clock, with the offset of its date", () => {
    const { CalendarLinks, occ, entry, read } = setup();
    const times = occurrence => {
        const e = entry([occurrence]), { DTSTART, DTEND } = read(e), zone = read(e, 'VTIMEZONE');
        return [DTSTART, DTEND, zone.TZOFFSETTO, zone.TZID];
    };
    const zone = 'TZID=America/New_York:', name = 'America/New_York';
    assert.deepEqual(times(occ('2026-12-26', '8:30pm', '', '1am')), [`${zone}20261226T203000`, `${zone}20261227T010000`, '-0500', name]);
    assert.deepEqual(times(occ('2027-07-01', '8pm', '', '10pm')), [`${zone}20270701T200000`, `${zone}20270701T220000`, '-0400', name]);
    // The night the clocks change, no single offset fits
    const spring = entry([occ('2027-03-13', '10pm', '2027-03-14', '4am')]);
    assert.deepEqual([read(spring).DTSTART, read(spring).DTEND], ['20270314T030000Z', '20270314T080000Z']);
    assert.doesNotMatch(CalendarLinks.ics(spring), /VTIMEZONE/);
});

test('an all-day entry has dates and does not mark the day as busy', () => {
    const { occ, entry, read } = setup();
    const fields = read(entry([occ('2026-12-26')]));
    assert.deepEqual([fields.DTSTART, fields.DTEND, fields.TRANSP], ['VALUE=DATE:20261226', 'VALUE=DATE:20261227', 'TRANSPARENT']);
});

test('the file is named after the event and its day in the city', () => {
    const { CalendarLinks, occ, entry } = setup();
    const name = title => CalendarLinks.fileName(entry([occ('2026-12-26', '8pm')], { name: title }));
    assert.equal(name('Café “Noir”: A/B night!'), 'cafe-noir-a-b-night-20261226.ics');
    assert.equal(name('???'), 'event-20261226.ics');
});

test('the native apps get no file: their web views cannot save one', () => {
    assert.equal(setup({ userAgent: 'Mozilla/5.0 (iPhone) Safari/604.1' }).CalendarLinks.canSaveFiles(), true);
    assert.equal(setup({ userAgent: 'Mozilla/5.0 (iPhone) Safari/604.1 FomoApp/1.0' }).CalendarLinks.canSaveFiles(), false);
});
