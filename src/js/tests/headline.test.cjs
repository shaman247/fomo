const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load, fixedDate } = require('./helpers/uiHarness.cjs');

const HEADLINE = {
    whole: 'Metro', city: 'Metro City',
    place_words: { on: ['* Island'], in: ['Pine Island'], 'in the': ['North End', '* District'] },
    holidays: { '12-24': ['Midwinter Eve', 'Midwinter Night'], '01-01': 'New Year', '11-4th-thu': 'The Harvest', '05-last-mon': 'Spring Day' }
};
const NOW = '2026-12-26T19:00:00Z'; // Saturday, 2pm in New York

/** The headline for what is chosen. Dates are "2026-12-26". */
function setup(now = NOW) {
    let interests = '', number = 1, isPlaceSaid = false;
    const chosen = { dates: [], presets: [], times: null, isEvening: false, formats: null, formatLabel: '', areas: null, areaLabel: '', tags: {}, all: false };
    const { HeadlineText, Utils } = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['ui/headlineText.js', 'HeadlineText']], {
        Date: fixedDate(now), window: {}, document: {}, __CITY__: { headline: HEADLINE, conditionTags: ['Free', 'Age', 'Accessibility'] },
        UIManager: { getDates: () => chosen.dates.map(day => new Date(`${day}T00:00:00`)), isShowingAllDates: () => chosen.all, activePresets: () => chosen.presets },
        TimeSelector: { selection: () => chosen.times, isEvening: () => chosen.isEvening },
        FormatSelector: { selection: () => chosen.formats, label: () => chosen.formatLabel, displayName: name => name,
            groups: () => ({ Parties: ['Party', 'Dance'], Shows: ['Concert', 'Recital'] }) },
        NeighborhoodSelector: { selection: () => chosen.areas, label: () => chosen.areaLabel },
        Interests: { label: () => interests, isPlaceSaid: () => isPlaceSaid, selection: () => interests ? Array(number).fill('id') : null }, TagStateManager: { getTagStates: () => chosen.tags }
    });
    Utils.configureTagKinds({ '21+': ['Age'], Seniors: ['Age'], ASL: ['Accessibility'], Captions: ['Accessibility'] });
    const parts = ({ place = '', term = '', interest = '', of = 1, hasPlace = false, ...choice } = {}) => {
        isPlaceSaid = hasPlace;
        interests = interest;
        number = of;
        Object.assign(chosen, { dates: ['2026-12-26'], presets: ['Today'], times: ['now'], isEvening: false, formats: null, formatLabel: 'All Events',
            areas: null, areaLabel: 'Everywhere', tags: {}, all: false }, choice);
        return HeadlineText.compose({ place, term });
    };
    return { HeadlineText, Utils, parts, say: choice => parts(choice).map(part => part.text).join(' ') };
}

test('the place has the word that goes before it', () => {
    const { say } = setup();
    assert.deepEqual(['', 'Metro', 'Old Town', 'Long Island', 'Pine Island', 'Garden District', 'North End'].map(place => say({ place })),
        ['Today around Metro City', 'Today in Metro City', 'Today in Old Town', 'Today on Long Island', 'Today in Pine Island', 'Today in the Garden District', 'Today in the North End']);
    assert.equal(say({ place: 'Old Town', areas: ['North End'], areaLabel: 'North End' }), 'Today in the North End', 'the chosen area goes before the one in view');
    assert.equal(say({ areas: ['a', 'b'], areaLabel: '2 Areas' }), 'Today in 2 Areas');
});

test('the dates are said the way people say them', () => {
    const { parts } = setup();
    const when = (dates, choice) => parts({ dates, presets: [], times: null, ...choice })[0].text;
    assert.equal(when(['2026-12-26']), 'Today');
    assert.equal(when(['2026-12-26'], { times: ['evening'] }), 'This Evening');
    assert.equal(when(['2026-12-26'], { times: ['night'] }), 'Tonight');
    assert.equal(when(['2026-12-26'], { isEvening: true }), 'Tonight');
    assert.equal(when(['2026-12-26'], { presets: ['Tonight'], times: ['18-29'] }), 'Tonight');
    assert.equal(when(['2026-12-27'], { times: ['morning'] }), 'Tomorrow Morning');
    assert.equal(when(['2026-12-30']), 'Wednesday');
    assert.equal(when(['2027-01-02']), 'Saturday, Jan 2');
    assert.equal(when(['2026-12-26', '2026-12-27'], { presets: ['This Weekend'], times: ['evening'] }), 'This Weekend, Evenings');
    assert.equal(when(['2027-01-04', '2027-01-08']), 'Jan 4–8');
    assert.equal(when(['2026-12-28', '2027-01-03']), 'Dec 28 – Jan 3');
    assert.equal(when(['2026-12-26', '2027-03-26'], { all: true }), 'Coming Up');
    // After midnight, last night is still on
    const late = setup('2026-12-27T06:30:00Z').parts;
    assert.equal(late({ dates: ['2026-12-26'], presets: [], times: ['night'] })[0].text, 'Tonight');
});

test('a day with a name of its own goes by it', () => {
    const { parts, HeadlineText } = setup('2026-12-24T17:00:00Z');
    const when = (day, choice) => parts({ dates: [day], presets: [], times: null, ...choice })[0].text;
    assert.equal(when('2026-12-24'), 'Midwinter Eve');
    assert.equal(when('2026-12-24', { times: ['evening'] }), 'Midwinter Night');
    assert.equal(when('2027-01-01', { times: ['morning'] }), 'New Year Morning');
    const named = day => HeadlineText.holiday(new Date(`${day}T00:00:00`))[0];
    assert.deepEqual(['2027-11-25', '2027-11-18', '2027-05-31', '2027-05-24'].map(named), ['The Harvest', undefined, 'Spring Day', undefined], 'the 4th Thursday, the last Monday');
});

test('the interests that are on go before everything else', () => {
    const { say, parts } = setup();
    assert.deepEqual({ ...parts({ interest: 'dance nights' })[0] }, { text: 'Dance nights', kind: 'interest' });
    assert.deepEqual({ ...parts({ interest: 'My Interests', of: 3 })[0] }, { text: 'My Interests', isName: true }, 'several have no page to open');
    assert.equal(say({ interest: 'dance nights' }), 'Dance nights Today around Metro City');
    assert.equal(say({ interest: 'dance nights', dates: ['2026-12-30'], presets: [] }), 'Dance nights on Wednesday around Metro City');
    assert.equal(say({ interest: 'Dance in Eastside', hasPlace: true }), 'Dance in Eastside Today', 'its name has the place');
    assert.equal(say({ interest: 'Dance in Eastside', hasPlace: true, areas: ['Pine Island'], areaLabel: 'Pine Island' }), 'Dance in Eastside Today in Pine Island');
    assert.equal(say({ interest: 'Dance nights', formats: ['Concert'], formatLabel: 'Concert' }), 'Dance nights: Concerts Today around Metro City');
});

test('what is chosen comes first, and each word knows its filter', () => {
    const { say, parts } = setup();
    assert.deepEqual(Array.from(parts({ tags: { Free: 'selected', Comedy: 'required', 'venue:Library': 'selected', Kids: 'forbidden', Jazz: 'unselected' }, term: 'open mic ' }),
        ({ text, kind }) => [text, kind]), [['“open mic”', 'search'], ['Free Comedy', 'tag'], ['Today', 'date'], ['at Libraries', 'venue'], ['around', undefined],
        ['Metro City', 'neighborhood'], ['without Kids', 'tag']]);
    assert.equal(say({ tags: { Free: 'selected' } }), 'Free Events Today around Metro City');
    assert.equal(say({ tags: { Jazz: 'selected', Blues: 'selected', Folk: 'selected' } }), 'Jazz, Blues & More Today around Metro City');
    // Conditions narrow and stand beside it; topics are alternatives, joined with "&"
    const today = (...tags) => say({ tags: Object.fromEntries(tags.map(tag => [tag, 'selected'])) }).replace(' Today around Metro City', '');
    assert.deepEqual([today('Free', 'Food'), today('21+', 'Free', 'Comedy'), today('Family', 'Comedy'), today('Outdoor', 'Family'), today('Seniors', 'Crafts'), today('ASL', 'Free'), today('Captions', 'Film')],
        ['Free Food', '21+ Free Comedy', 'Family & Comedy', 'Outdoor & Family Events', 'Crafts for Seniors', 'Free Events in ASL', 'Film with Captions']);
    const format = { formats: ['Concert'], formatLabel: 'Concert' };
    assert.equal(parts(format)[0].kind, 'format');
    assert.equal(say({ ...format, dates: ['2026-12-30'], presets: [] }), 'Concerts on Wednesday around Metro City');
    assert.equal(say({ ...format, dates: ['2027-11-25'], presets: [] }), 'Concerts on the Harvest around Metro City');
    assert.equal(say({ formats: ['Party', 'Dance', 'Concert'], formatLabel: '3 Kinds' }), 'Parties & Concerts Today around Metro City', 'a whole group by its name');
    assert.equal(say({ formats: ['Party', 'Concert', 'Talk', 'Walk'], formatLabel: '4 Kinds' }), 'Some Events Today around Metro City');
});

test('names are made plural where they can be', () => {
    const { plural } = setup().HeadlineText;
    const words = { 'House of Worship': 'Houses of Worship', 'Public Library': 'Public Libraries', Church: 'Churches', 'Bar & Club': 'Bars & Clubs', Volunteer: 'Volunteering',
        Sports: 'Sports', Classes: 'Classes', Activities: 'Activities', Parties: 'Parties', Exhibits: 'Exhibits', Tour: 'Tours', Screening: 'Screenings', Building: 'Buildings', Fitness: 'Fitness', Gallery: 'Galleries', Class: 'Classes', 'Worship Service': 'Worship Service', DJ: 'DJs' };
    assert.deepEqual(Object.fromEntries(Object.keys(words).map(name => [name, plural(name)])), words);
});

// A town west of a river and one east of it, 100 px to a degree
function placeSetup() {
    const parents = { West: ['West', 'Metro'], 'West End': ['West End', 'West', 'Metro'], East: ['East', 'Metro'], Metro: ['Metro'] };
    const sizes = { Metro: 4, West: 2, 'West End': 1, East: 1 };
    const { MapPlace } = load([['core/utils.js', 'Utils'], ['map/mapPlace.js', 'MapPlace']], {
        document: {}, window: { innerWidth: 1000, innerHeight: 1000 },
        NeighborhoodSelector: { areasOf: tags => new Set((tags || []).flatMap(tag => parents[tag] || [])), areaSize: name => sizes[name] }
    });
    const locations = {};
    const venues = (tag, west, east) => {
        for (let lng = west; lng <= east; lng++) for (let lat = -5; lat <= 5; lat++) locations[`${lat},${lng}`] = { tags: [tag] };
    };
    const map = { project: ([lng, lat]) => ({ x: lng * 100, y: -lat * 100 }) };
    return { venues, locations, find: (lng, eventKeys = []) => MapPlace.find({ map, center: { lng, lat: 0 }, locations, eventKeys }) };
}

test('the place is the smallest area that covers most of the middle of the map', () => {
    const { venues, find } = placeSetup();
    venues('West End', -20, -11); venues('West', -10, -1); venues('Metro', 0, 0); venues('East', 1, 20);
    assert.equal(find(-15), 'West End');
    assert.equal(find(-9), 'West', 'a part of it is West End, all of it is West');
    assert.equal(find(12), 'East');
    assert.equal(find(0), 'Metro');
    assert.equal(find(500), 'Metro', 'over open water the last name stays');
});

test('the name also has to fit where the events are', () => {
    const { venues, find } = placeSetup();
    venues('West', -10, -1); venues('East', 1, 10);
    const on = (lng, count) => Array.from({ length: count }, (_, i) => `${i - 5},${lng}`);
    assert.equal(find(-2), 'West');
    assert.equal(find(-2, [...on(-3, 1), ...on(1, 10)]), 'East', 'the ground is mostly West, what is on is not');
    assert.equal(find(-2, [...on(-3, 5), ...on(1, 6)]), 'West');
});
