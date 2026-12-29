const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { load } = require('./helpers/uiHarness.cjs');

const TAGS = [
    { name: 'Jazz' }, { name: 'Karaoke' }, { name: 'Kids', aliases: ['Children'] }, { name: 'Film', aliases: ['Movies', 'Movie'] },
    { name: 'Comedy' }, { name: 'Yoga' }, { name: 'Free' }, { name: 'Concert' }, { name: 'Party' }, { name: 'Art' },
    { name: 'Open Mic' }, { name: 'Stand-up' }, { name: 'Hip-Hop' },
    { name: 'venue:Jazz Club', display_name: 'Jazz Club' }, { name: 'venue:Bar', display_name: 'Bar' },
    { name: 'venue:Neighborhood', display_name: 'Neighborhood' }, { name: 'venue:Riverside', display_name: 'Riverside', parents: ['venue:Neighborhood'] },
    { name: 'venue:Millbrook', display_name: 'Millbrook', parents: ['venue:Riverside'] }, { name: 'venue:Oldtown', display_name: 'Oldtown', parents: ['venue:Neighborhood'] }
];
const PLACES = {
    '1,1': { name: 'Blue Lamp', tags: ['venue:Jazz Club', 'venue:Millbrook'] },
    '2,2': { name: 'The Met Museum', short_name: 'The Met', tags: ['venue:Oldtown'] },
    '3,3': { name: 'Corner Pub', aliases: ['Old Karaoke Den'], tags: ['venue:Bar', 'venue:Oldtown'] }
};
const EVENTS = [
    { id: 1, name: 'Ella Trio', tags: ['Jazz'], locationKey: '1,1' },
    { id: 2, name: 'Open Mic Laughs', tags: ['Comedy'], locationKey: '1,1' },
    { id: 3, name: 'Karaoke', tags: ['Karaoke', 'Party'], locationKey: '3,3' },
    { id: 4, name: 'Sing-Along Night', tags: ['Karaoke'], locationKey: '2,2' },
    { id: 5, name: 'Story Hour', tags: ['Kids', 'Free'], description: 'Metal robots and more', locationKey: '2,2' },
    { id: 6, name: 'The Tonight Show Live', tags: ['Comedy'], locationKey: '3,3' },
    { id: 7, name: 'Casablanca', tags: ['Film'], locationKey: '3,3' },
    { id: 8, name: 'Morning Yoga', tags: ['Yoga', 'Free'], locationKey: '2,2' },
    { id: 9, name: 'Vampire Weekend', tags: ['Concert'], locationKey: '3,3' },
    { id: 10, name: 'Hip-Hop Cypher', tags: ['Concert'], locationKey: '1,1' }
];

function app({ inView = EVENTS.map(event => event.id), active = ['Today'], events = EVENTS, places = {} } = {}) {
    const ctx = load([['core/utils.js', 'Utils'], ['data/dataManager.js', 'DataManager'], ['data/searchManager.js', 'SearchManager']], {
        performance, setTimeout,
        __CITY__: { neighborhoodSelector: { groups: { Metropolis: ['Riverside', 'Oldtown'] } } },
        Constants: { DISTANCE: { MAX_PROXIMITY_METERS: 50000 } },
        DiscoveryRanking: { score: () => 0, has: () => false, placeKey: () => '' },
        UIManager: { activePresets: () => active }
    });
    const maps = ctx.DataManager.buildTagHierarchyMaps({ tags: TAGS });
    const matching = events.filter(event => inView.includes(event.id));
    const keys = new Set(matching.map(event => event.locationKey));
    const state = {
        allEvents: events.map(event => ({ ...event })), locationsByLatLng: structuredClone({ ...PLACES, ...places }), organizersById: { 5: { name: 'Night Owls' } }, tagConfig: {},
        hierarchyTagsSet: maps.hierarchyTagsSet, tagSearchTerms: maps.tagSearchTerms, tagParentsOf: maps.parentsOf, neighborhoodTags: maps.neighborhoodTags,
        currentlyMatchingEvents: matching, currentlyVisibleMatchingEvents: matching, allEventsFilteredByDateAndLocation: matching, locationDistances: {},
        currentlyMatchingLocationKeys: keys, currentlyVisibleMatchingLocationKeys: keys, visibleTagFrequencies: {}, tagFrequencies: {}, allAvailableTags: []
    };
    state.eventsById = Object.fromEntries(state.allEvents.map(event => [event.id, event]));
    ctx.DataManager.processTagHierarchy(state, {});
    ctx.DataManager.buildSearchIndex(state);
    ctx.SearchManager.init({ appState: state });
    const search = term => ctx.SearchManager.groupAndSortResults(ctx.SearchManager.search(term, {}, []), term, () => null, () => 'unselected').groupedResults;
    return {
        ctx, state, search, active,
        events: term => Array.from(search(term).events, result => result.ref),
        places: term => Array.from(search(term).locations, result => result.ref),
        describe: term => ({ ...ctx.SearchManager.describe(term), presets: Array.from(ctx.SearchManager.describe(term).presets) })
    };
}
const sorted = list => [...list].sort((a, b) => a - b);

test('every word has to match, each in the name, tags, venue or area', () => {
    const a = app();
    assert.deepEqual(a.events('jazz millbrook'), [1]);
    assert.deepEqual(a.events('millbrook jazz'), [1], 'in any order');
    assert.deepEqual(a.events('free yoga'), [8]);
    assert.deepEqual(a.events('comedy blue lamp'), [2]);
    assert.deepEqual(sorted(a.events('blue lamp')), [1, 2, 10]);
    assert.deepEqual(a.events('yoga millbrook'), []);
    assert.deepEqual(a.places('jazz millbrook'), ['1,1']);
});

test('an area has what the areas inside it have, configured groups included', () => {
    const a = app();
    assert.deepEqual(sorted(a.events('riverside')), [1, 2, 10]);
    assert.deepEqual(a.events('metropolis yoga'), [8]);
    assert.deepEqual(a.places('riverside'), ['1,1']);
});

test('the type and aliases of a venue narrow a search but do not make its events match', () => {
    const a = app();
    assert.deepEqual(a.events('jazz'), [1], 'not the comedy night at a jazz club');
    assert.deepEqual(a.places('jazz'), ['1,1']);
    assert.deepEqual(sorted(a.events('karaoke')), [3, 4]);
    assert.deepEqual(a.places('karaoke'), ['3,3']);
    assert.deepEqual(a.events('comedy den'), [6]);
    assert.deepEqual(a.events('comedy bar'), [6]);
    assert.deepEqual(a.events('comedy club'), [2]);
});

test('words match from their start, so a prefix finds them and the middle of another word does not', () => {
    const a = app();
    assert.deepEqual(a.events('art'), [], '"art" is in "party"');
    for (const typed of ['ka', 'kar', 'karao', 'karaoke']) assert.deepEqual(sorted(a.events(typed)), [3, 4], typed);
    assert.deepEqual(a.events('jaz club'), [1]);
    assert.deepEqual(a.events('blanca'), [7], 'unless nothing starts with it');
    assert.deepEqual(a.events('hip hop'), [10]);
    assert.deepEqual(a.events('hip-hop'), [10]);
});

test('a misspelled word finds the closest real one, and says so', () => {
    const a = app();
    for (const typed of ['karoke', 'kareoke', 'karaoek']) {
        assert.deepEqual(sorted(a.events(typed)), [3, 4], typed);
        assert.equal(a.describe(typed).corrected, 'karaoke');
    }
    assert.equal(a.describe('karoke oldtown').corrected, 'karaoke oldtown');
    assert.equal(a.describe('karaoke').corrected, null);
    assert.equal(a.describe('karaok').corrected, null, 'the start of a word is not a typo');
    assert.equal(a.describe('metal').corrected, null, 'found in a description only');
    assert.equal(a.describe('jaz').corrected, null);
    assert.equal(a.describe('yog4').corrected, null);
    assert.equal(a.describe('fil').corrected, null, 'too short to guess');
    assert.equal(a.describe('qwrtz').corrected, null);
});

test('filler is dropped while other words remain', () => {
    const a = app();
    for (const term of ['things to do with kids', 'kids events', 'events for the kids', 'kids near me']) assert.deepEqual(a.events(term), [5], term);
    assert.equal(a.describe('kids near me').isOpen, false);
    assert.deepEqual(a.events('children'), [5], 'a curated alias of the tag');
    assert.deepEqual(a.events('movies in oldtown'), [7]);
});

test('only filler means what is in view, and leaves the map as it is', () => {
    const a = app({ inView: [1, 8] });
    for (const term of ['near me', 'things to do', 'events nearby', "what's on", 'whats happening', 'happening']) {
        assert.deepEqual(sorted(a.events(term)), [1, 8], term);
        assert.equal(a.ctx.SearchManager.matcher(term), null);
        assert.equal(a.describe(term).isOpen, true);
    }
});

test('"what\'s on" is filler, unless something is called that', () => {
    const a = app();
    assert.deepEqual(a.describe("what's on tonight").presets, ['Tonight']);
    assert.deepEqual(a.events("what's happening in millbrook"), a.events('millbrook'));
    const named = app({ inView: [1], events: [...EVENTS, { id: 20, name: 'The Happening', tags: ['Concert'], locationKey: '3,3' }] });
    assert.deepEqual(named.events('the happening'), [20, 1], 'on another date too');
    assert.equal(named.events('happening millbrook').includes(20), false);
});

test('a small word between others is left out, and the whole phrase goes first', () => {
    const more = ['Lunch & Learn', 'Learn to Cook Lunch', 'Yoga for Beginners', 'Beginners Yoga']
        .map((name, i) => ({ id: 20 + i, name, tags: ['Concert'], locationKey: '2,2' }));
    const a = app({ events: [...EVENTS, ...more] });
    assert.deepEqual(a.events('lunch and learn'), [20, 21]);
    assert.deepEqual(a.events('lunch & learn'), [20, 21]);
    assert.deepEqual(a.events('yoga for beginners'), [22, 23]);
    assert.deepEqual(sorted(a.events('yoga beginners')), [22, 23]);
});

test('"r and b" is one word, not every word with an r and a b', () => {
    const more = ['R&B Night', 'Classic R & B', 'Bring a Rose', 'D&D for All'].map((name, i) => ({ id: 20 + i, name, tags: ['Concert'], locationKey: '2,2' }));
    const a = app({ events: [...EVENTS, ...more] });
    for (const term of ['r&b', 'r and b', 'r & b', 'r n b', "r 'n' b"]) assert.deepEqual(sorted(a.events(term)), [20, 21], term);
    assert.deepEqual(a.events('d and d'), [23]);
    assert.equal(a.describe('r and b').corrected, null);
});

test('an apostrophe may be left out or added', () => {
    const more = ["Women's Circle", 'Womens March', "At Joe's Pub"].map((name, i) => ({ id: 20 + i, name, tags: ['Concert'], locationKey: '2,2' }));
    const a = app({ events: [...EVENTS, ...more] });
    for (const term of ['womens', "women's", 'women\u2019s']) assert.deepEqual(sorted(a.events(term)), [20, 21], term);
    assert.deepEqual(a.events('joes pub'), [22]);
    assert.deepEqual(a.events("joe's pub"), [22]);
    assert.equal(a.describe('joes pub').corrected, null);
});

test('two words may be written as one, and the name of a tag too', () => {
    const more = ['Standup Hour', 'Stand-Up Hour', 'Stand Up Hour', 'Up All Night'].map((name, i) => ({ id: 20 + i, name, tags: ['Concert'], locationKey: '2,2' }));
    const a = app({ events: [...EVENTS, ...more, { id: 30, name: 'First Tries', tags: ['Open Mic'], locationKey: '3,3' }] });
    for (const term of ['stand up', 'stand-up', 'standup']) assert.deepEqual(sorted(a.events(term)), [20, 21, 22], term);
    assert.deepEqual(sorted(a.events('openmic')), [2, 30]);
    assert.deepEqual(sorted(a.events('openmic oldtown')), [30]);
    assert.equal(a.describe('openmic').corrected, null, 'nothing was misspelled');
    assert.deepEqual(a.events('hiphop'), [10]);
});

test('a word that may be right is not replaced by another', () => {
    const more = ['Judy', 'Singers', 'Steakhouse', 'Sunderland', 'House', 'Tea', 'Swing'].flatMap((name, i) =>
        [1, 2].map(n => ({ id: 20 + i * 2 + n, name: `${name} ${n}`, tags: ['Concert'], locationKey: '2,2' })));
    const a = app({ events: [...EVENTS, ...more] });
    for (const term of ['judo', 'swingers', 'teahouse', 'suede', 'wudy']) {
        assert.equal(a.describe(term).corrected, null, term);
        assert.deepEqual(a.events(term), [], term);
    }
    assert.equal(a.describe('jzaz').corrected, 'jazz', 'a short word becomes the name of a tag');
    assert.equal(a.describe('snigers').corrected, 'singers');
});

test('a word that is also a property of every object is only a word', () => {
    const a = app();
    for (const term of ['constructor', 'tostring', 'valueof', '__proto__']) {
        assert.deepEqual(a.events(term), [], term);
        assert.deepEqual(a.describe(term), { corrected: null, presets: [], isDated: false, isOpen: false });
    }
});

test('a small word counts when it is part of a name', () => {
    const a = app();
    assert.deepEqual(a.places('the met'), ['2,2']);
    assert.equal(a.events('the met').includes(5), true, 'it is at the venue');
    const elsewhere = app({ events: [...EVENTS, { id: 11, name: 'Metal Night', tags: ['Concert'], locationKey: '3,3' }] });
    assert.equal(elsewhere.events('the met').includes(11), false);
    assert.equal(elsewhere.events('met').includes(11), true);
});

test('the whole name of a place finds that place, part of it also others', () => {
    const a = app({ places: { '4,4': { name: 'Museum of Modern Lamps', tags: [] }, '5,5': { name: 'Modern Car Museum', tags: [], aliases: ['Lamps Garage'] } } });
    assert.deepEqual(a.places('museum of modern lamps'), ['4,4']);
    assert.deepEqual(sorted(a.places('museum of modern')), ['4,4', '5,5']);
    assert.deepEqual(sorted(a.places('lamps modern museum')), ['4,4', '5,5']);
});

test('time words name a preset instead of being looked for', () => {
    const a = app();
    assert.deepEqual(a.events('jazz tonight'), [1]);
    assert.deepEqual(a.describe('jazz tonight').presets, ['Tonight']);
    assert.deepEqual(a.describe('jazz today').presets, [], 'the view is already today');
    assert.deepEqual(a.describe('jazz this weekend').presets, ['This Weekend']);
    assert.deepEqual(a.describe('jazz weekend').presets, ['This Weekend']);
    assert.deepEqual(a.describe('jazz this week').presets, ['This Week']);
    assert.deepEqual(a.describe('jazz next weekend').presets, [], 'no preset has it');
    assert.deepEqual(a.describe('tonight').presets, ['Tonight']);
});

test('a time or filler word does not empty the results while it is typed', () => {
    const a = app();
    for (const term of ['yoga t', 'yoga toni', 'yoga tomorr', 'yoga this wee', 'yoga nea', 'yoga eve']) {
        assert.deepEqual(a.events(term), [8], term);
        assert.equal(a.describe(term).corrected, null, term);
    }
    assert.deepEqual(a.events('yoga toni '), [], 'a space ends the word');
    assert.deepEqual(a.events('laughs yoga t'), []);
});

test('a time word that is part of a name still finds it', () => {
    const a = app({ inView: [1, 2, 6] });
    assert.equal(a.events('tonight show')[0], 6);
    assert.equal(a.events('vampire weekend')[0], 9);
    assert.equal(a.events('weekend')[0], 9, 'on any date');
    assert.deepEqual(sorted(a.events('weekend')), [1, 2, 6, 9]);
});

test('once the dates it names are in view, a search leaves other dates out', () => {
    const other = app({ inView: [3], active: ['Tomorrow'] });
    assert.deepEqual(sorted(other.events('karaoke tonight')), [3, 4]);
    const tonight = app({ inView: [3], active: ['Tonight'] });
    assert.deepEqual(tonight.events('karaoke tonight'), [3]);
    assert.equal(tonight.describe('karaoke tonight').isDated, true);
    assert.deepEqual(sorted(tonight.events('karaoke')), [3, 4]);
    assert.equal(app({ inView: [1], active: ['This Weekend'] }).events('vampire weekend')[0], 9, 'but not what has it in its name');
});

test('the name typed goes first, then what is on the map', () => {
    const at = '2,2', tags = ['Concert'];
    const events = [
        { id: 1, name: 'Robot Parade', tags, locationKey: at }, { id: 2, name: 'Robot', tags, locationKey: at },
        { id: 3, name: 'Robot', tags, locationKey: at }, { id: 4, name: 'Big Robot Night', tags, locationKey: at },
        { id: 5, name: 'Quiet Night', description: 'A robot plays', tags, locationKey: at }
    ];
    const order = app({ events, inView: [4, 5] }).events('robot');
    assert.deepEqual(order.slice(0, 2), [2, 4], 'one of the two called exactly that, then one on the map');
    assert.equal(order.length, 5);
});

test('the map shows the venues of the results, no more and no fewer', () => {
    const a = app();
    for (const term of ['jazz', 'karoke', 'jazz tonight', 'the met', 'comedy bar', 'kids near me', 'riverside', 'qwrtz', 'movies']) {
        const { event, location } = a.ctx.SearchManager.matcher(term);
        assert.deepEqual(a.state.allEvents.filter(event).map(e => e.id), sorted(a.events(term)), term);
        assert.deepEqual(Object.keys(PLACES).filter(location), a.places(term).sort(), term);
        assert.equal(event({ id: 1, name: 'a copy with its dates' }), a.events(term).includes(1), term);
    }
    assert.equal(a.ctx.SearchManager.matcher(''), null);
    assert.equal(a.ctx.SearchManager.matcher('  '), null);
});

test('the markers are those of the places and events in the results', () => {
    const a = app();
    Object.assign(a.ctx, { navigator: { userAgent: '' }, Constants: { ...a.ctx.Constants, TIME: { EARLY_MORNING_CUTOFF_HOUR: 5 } }, window: { __CITY__: { map: {} } }, document: { addEventListener: (_, start) => start(), getElementById: () => null } });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '..', 'script.js'), 'utf8').replace('    App.init();', '    globalThis.App = App;'), a.ctx);
    const onMap = Object.fromEntries(Object.keys(PLACES).map(key => [key, a.state.allEvents.filter(event => event.locationKey === key)]));
    const markers = term => {
        a.ctx.App.state.searchTerm = term;
        return a.ctx.App._applySearchTermFilter(onMap);
    };
    for (const term of ['jazz', 'karoke', 'blue lamp', 'karaoke den', 'the met', 'r and b', 'openmic', 'yoga for kids', 'riverside', 'tonight show', 'qwrtz']) {
        const expected = new Set([...a.places(term), ...a.events(term).map(id => a.state.eventsById[id].locationKey)]);
        assert.deepEqual(Object.keys(markers(term)), Object.keys(PLACES).filter(key => expected.has(key)), term);
    }
    assert.deepEqual(Object.keys(markers('blue lamp')), ['1,1'], 'by the name of the venue');
    assert.equal(markers('blue lamp')['1,1'], onMap['1,1'], 'with all its events');
    assert.deepEqual(Object.keys(markers('qwrtz')), []);
    for (const term of ['', '  ', 'near me', "what's on tonight"]) assert.equal(markers(term), onMap, `${term}: nothing to look for`);
});

test('data that is merged, described or refreshed later is searched too', async () => {
    const a = app();
    assert.deepEqual(a.events('theremin'), []);
    a.ctx.DataManager.applyDescriptions({ 8: 'With a theremin' }, a.state, true);
    assert.deepEqual(a.events('theremin'), [8]);

    a.state.allEvents.push({ id: 20, name: 'Zither Recital', tags: ['Concert'], locationKey: '9,9' });
    a.state.locationsByLatLng['9,9'] = { name: 'New Hall', tags: ['venue:Millbrook'] };
    await a.ctx.DataManager.buildSearchIndexAsync(a.state);
    assert.deepEqual(a.events('zither millbrook'), [20]);

    a.state.allEvents = [{ id: 30, name: 'Oboe Recital', tags: ['Concert'], locationKey: '9,9' }];
    await a.ctx.DataManager.buildSearchIndexAsync(a.state);
    assert.deepEqual(a.events('recital'), [30]);
    assert.equal(a.ctx.SearchManager.matcher('recital').event({ id: 20 }), false);
});

test('odd input is searched as text or finds nothing, without failing', () => {
    const a = app({ events: [...EVENTS, { id: 12, name: '京剧之夜 R&B', tags: ['Concert'], locationKey: '3,3' }] });
    assert.deepEqual(a.events('r&b'), [12]);
    assert.deepEqual(a.events('之夜'), [12]);
    assert.deepEqual(a.events('“ella” trio!'), [1]);
    for (const term of ['!!!', '(', '\\', '🎤', 'a '.repeat(200), 'x'.repeat(500)]) assert.ok(Array.isArray(Array.from(a.events(term))), term);
});

test('an event is found and ranked by its shorter titles too, and shown by the longest that fits', () => {
    const film = { id: 20, name: 'Harbor Library Movie Matinee: Practical Lessons (2026) (PG-13)', tags: ['Film'], locationKey: '2,2',
        short_titles: ['Harbor Library Movie Matinee: Practical Lessons', 'Practical Lessons'] };
    const band = { id: 21, name: 'NYE with the Sharon Crane Band', tags: ['Concert'], locationKey: '3,3' };
    const other = { id: 22, name: 'Practical Lessons in Knots', tags: ['Free'], locationKey: '3,3' };
    const a = app({ events: [...EVENTS, other, film, band], inView: [...EVENTS, other, film, band].map(event => event.id) });
    const shown = term => Array.from(a.search(term).events, result => result.displayName);
    assert.deepEqual(a.events('practical lessons'), [20, 22], 'the film itself, before a longer name');
    assert.equal(shown('practical lessons')[0], 'Practical Lessons');
    assert.deepEqual(shown('sharon crane'), ['NYE with the Sharon Crane Band']);
});
