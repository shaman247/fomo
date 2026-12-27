const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const KEY = '40.7,-74';

function setup({ mobile = false } = {}) {
    const idle = [], builds = [], updates = [];
    const element = () => ({ children: [], appendChild(child) { this.children.push(child); } });
    const appState = { locationsByLatLng: {}, eventsByLatLngInDateRange: {}, eventsById: {}, allEvents: [], currentlyVisibleMatchingLocationKeys: new Set(), geotagsSet: new Set() };
    const tagStates = {};
    const popup = { getElement: () => 'popup root', content: null };
    const open = { key: null, forced: null };
    const context = vm.createContext({
        console,
        window: { requestIdleCallback: fn => idle.push(fn), cancelIdleCallback: id => { idle[id - 1] = null; } },
        document: { createElement: element, querySelector: () => 'sheet root' },
        DiscoveryRanking: { revision: () => 1 }, SavedView: { isOpen: () => open.isSavedView || false },
        Interests: { revision: () => open.interests || 0, selection: () => null },
        FormatSelector: { selection: () => null }, NeighborhoodSelector: { selection: () => null }, TimeSelector: { selection: () => null, hasHours: () => open.hours || false },
        PopupContentBuilder: {
            getDefaultSectionAndEvents: (events, { leadEventId }) => {
                builds.push('label');
                return { sectionEvents: [...events].sort((a, b) => (b.id === leadEventId) - (a.id === leadEventId)) };
            },
            createLocationPopupContent: (venue, events, filters, geotags, functions, forced, date, view, lead) => {
                builds.push('popup');
                return { venue: venue?.name, lead, events: events.map(e => e.id), descriptions: events.map(e => e.description), view, others: functions.others, turnTo: functions.onOpen };
            },
            readView: root => ({ from: root }),
            restoreFocus: (root, view) => updates.push(['focus', root, view.from])
        },
        Sheet: { isDetailMode: () => mobile, getCurrentLocationKey: () => open.key, updateContent: el => { popup.content = el.children[0]; } },
        MapManager: {
            updateMarkerData: (labels, venues, callbacks, matching, lead) => {
                open.lead = lead && { ...lead };
                updates.push(['labels', Object.fromEntries(Object.entries(labels).map(([k, v]) => [k, v.map(e => e.id)]))]);
            },
            registerPopupCallback: (key, callback) => { open.callback = callback; },
            openPopupAtCoordinates: key => { open.key = key; popup.content = open.callback(); },
            getCurrentPopup: () => mobile ? null : popup,
            getCurrentPopupLocationKey: () => open.key,
            getMarkerEventId: () => open.marker ?? null,
            setPopupContent: (_, el) => { popup.content = el.children[0]; }
        }
    });
    for (const [file, name] of [['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['map/markerController.js', 'MarkerController']]) {
        vm.runInContext(`${fs.readFileSync(path.join(__dirname, '..', file), 'utf8')}\nthis.${name} = ${name};`, context);
    }
    const controller = context.MarkerController;
    controller.init({
        appState,
        filterProvider: { getSelectedDates: () => [new Date(0), new Date(1)], getTagStates: () => tagStates },
        eventProvider: { getForceDisplayEventId: () => open.forced, setForceDisplayEventId: id => { open.forced = id; } }
    });
    const load = (venues) => {
        appState.locationsByLatLng = {};
        appState.eventsByLatLngInDateRange = {};
        for (const [key, venue, events] of venues) {
            appState.locationsByLatLng[key] = venue;
            appState.eventsByLatLngInDateRange[key] = events.map(e => ({ tags: [], locationKey: key, ...e }));
        }
        appState.currentlyVisibleMatchingLocationKeys = new Set(venues.map(([key]) => key));
    };
    const count = kind => builds.filter(b => b === kind).length;
    return { controller, appState, tagStates, open, popup, idle, updates, load, count,
        display: () => controller.displayEventsOnMap(appState.eventsByLatLngInDateRange),
        refresh: () => controller.updateOpenPopupContent(mobile ? null : popup),
        shown: () => JSON.parse(JSON.stringify([popup.content.venue, popup.content.events])),
        labels: () => updates.filter(u => u[0] === 'labels').at(-1)?.[1] };
}

test('labels are reused for the same filters, and forgotten when the data is replaced (WEB-8)', () => {
    const h = setup();
    const venue = { id: 1, name: 'Hall' };
    h.load([[KEY, venue, [{ id: 'a' }]]]);
    h.display(); h.display();
    assert.equal(h.count('label'), 1, 'same filters, same data: cached');

    h.load([[KEY, venue, [{ id: 'a' }, { id: 'b' }]]]);
    h.controller.invalidateLabels();
    h.display();
    assert.deepEqual(h.labels(), { [KEY]: ['a', 'b'] });
});

test('replacing the data also stops idle warming and viewport refreshes of the old display', () => {
    const h = setup();
    h.load([[KEY, { id: 1 }, [{ id: 'a' }]], ['41,-74', { id: 2 }, [{ id: 'b' }]]]);
    h.appState.currentlyVisibleMatchingLocationKeys = new Set([KEY]);
    h.display();
    const warm = h.idle.at(-1);
    assert.equal(h.count('label'), 1, 'the second place waits for idle time');
    h.controller.invalidateLabels();
    assert.equal(h.idle.at(-1), null);
    warm({ timeRemaining: () => 50 });
    const drawn = h.updates.length;
    h.appState.currentlyVisibleMatchingLocationKeys = new Set([KEY, '41,-74']);
    h.controller.refreshLabelsForViewport();
    assert.equal(h.count('label'), 1);
    assert.equal(h.updates.length, drawn);
});

test('an open popup is rebuilt only for filter changes that alter it', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall', tags: ['Museum'] }, [{ id: 'a', tags: ['Jazz'], organizer_id: 5 }]]]);
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.equal(h.count('popup'), 1);
    h.refresh();
    assert.equal(h.count('popup'), 1, 'it already shows this');

    const toggled = {};
    for (const tag of ['Cooking', 'Jazz', 'Museum', 'organizer:5']) {
        const before = h.count('popup');
        h.tagStates[tag] = 'selected';
        h.refresh();
        toggled[tag] = h.count('popup') - before;
        delete h.tagStates[tag];
        h.refresh();
    }
    assert.equal(toggled.Cooking, 0, 'no event here has it');
    assert.equal(toggled.Jazz, 1);
    assert.equal(toggled.Museum, 1, "a venue's own tag sorts and opens its events too");

    h.tagStates.Cooking = 'forbidden';
    const before = h.count('popup');
    h.refresh();
    assert.equal(h.count('popup'), before + 1);

    // The same event with other matching dates (the time filter changed)
    h.appState.eventsByLatLngInDateRange[KEY][0].matching_occurrences = [{ start: new Date(5) }];
    h.refresh();
    h.refresh();
    assert.equal(h.count('popup'), before + 2);

    h.controller.refreshOpenPopupContent();
    assert.equal(h.count('popup'), before + 3, 'a forced refresh always rebuilds');
});

for (const mobile of [false, true]) {
    test(`a rebuild hands over the visitor's view and focus (${mobile ? 'sheet' : 'popup'})`, () => {
        const h = setup({ mobile });
        h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'a' }]]]);
        h.controller.flyToLocationAndOpenPopup(40.7, -74);
        assert.equal(h.popup.content.view, null, 'a newly opened popup starts fresh');
        h.appState.eventsByLatLngInDateRange[KEY].push({ id: 'b', tags: [], locationKey: KEY });
        h.refresh();
        const root = mobile ? 'sheet root' : 'popup root';
        assert.equal(h.popup.content.view.from, root);
        assert.deepEqual(h.updates.at(-1), ['focus', root, root]);
    });
}

test('an event opened from search shows although the filters leave it out, as long as the popup is open', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'a' }]]]);
    h.appState.eventsById.z = { id: 'z', tags: [], locationKey: KEY };
    h.controller.flyToLocationAndOpenPopup(40.7, -74, 'z');
    assert.deepEqual(h.shown(), ['Hall', ['a', 'z']]);
    h.refresh();
    h.refresh(); // the first refresh unpins the event; later ones, after a merge or filter change, keep it
    assert.equal(h.open.forced, null);
    assert.deepEqual(h.shown(), ['Hall', ['a', 'z']]);
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.deepEqual(h.shown(), ['Hall', ['a']], 'opening the venue itself follows the filters');
});

test('a popup leads with the event its marker shows, or the one it was opened for, until it is closed', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'concert' }, { id: 'trivia' }]]]);
    h.open.marker = 'trivia';
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.equal(h.popup.content.lead, 'trivia');
    h.open.marker = 'concert';
    h.controller.refreshOpenPopupContent();
    assert.equal(h.popup.content.lead, 'trivia', 'a rebuild does not swap the event being read');
    h.controller.flyToLocationAndOpenPopup(40.7, -74, 'trivia');
    h.refresh();
    h.controller.refreshOpenPopupContent();
    assert.equal(h.popup.content.lead, 'trivia', 'from a search result or list row');
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.equal(h.popup.content.lead, 'concert');
});

test('a card turned to another event stays on it, also when it was opened for one', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'concert' }, { id: 'trivia' }]]]);
    h.controller.flyToLocationAndOpenPopup(40.7, -74, 'concert');
    h.popup.content.turnTo({ id: 'trivia' });
    assert.equal(h.open.forced, null, 'the first rebuild would turn it back');
    h.controller.refreshOpenPopupContent();
    assert.equal(h.popup.content.lead, 'trivia');
});

for (const mobile of [false, true]) {
    test(`markers drawn under an open popup are told what it leads with (${mobile ? 'sheet' : 'popup'})`, () => {
        const h = setup({ mobile });
        h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'concert' }, { id: 'trivia' }]]]);
        h.display();
        assert.equal(h.open.lead, null, 'nothing is open');
        h.open.marker = 'trivia';
        h.controller.flyToLocationAndOpenPopup(40.7, -74);
        h.display();
        assert.deepEqual(h.open.lead, { locationKey: KEY, eventId: 'trivia' });

        // The click moved the map, which brings other places into view
        h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'concert' }, { id: 'trivia' }]], ['41,-74', { id: 2 }, [{ id: 'b' }]]]);
        h.appState.currentlyVisibleMatchingLocationKeys = new Set([KEY]);
        h.display();
        h.open.lead = null;
        h.appState.currentlyVisibleMatchingLocationKeys = new Set([KEY, '41,-74']);
        h.controller.refreshLabelsForViewport();
        assert.deepEqual(h.open.lead, { locationKey: KEY, eventId: 'trivia' });

        h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'concert' }]]]);
        h.display();
        assert.deepEqual(h.open.lead, { locationKey: KEY, eventId: 'concert' }, 'the filters leave it out: the best one left');
    });
}

test('an open popup takes descriptions that loaded after the dates were filtered', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'a' }, { id: 'b', description: 'Own' }]]]);
    h.appState.eventsById = { a: { id: 'a', description: 'Late' }, b: { id: 'b', description: 'Other' } };
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.deepEqual(JSON.parse(JSON.stringify(h.popup.content.descriptions)), ['Late', 'Own']);
});

test('a venue that moved to another key is still found from its old one (WEB-14)', () => {
    const h = setup();
    const hall = { id: 1, name: 'Hall' }, annex = { id: 2, name: 'Annex' };
    h.load([[KEY, hall, [{ id: 'a' }]]]);
    h.controller.flyToLocationAndOpenPopup(40.7, -74);

    // More dates load: a second venue at the same coordinates gives both a new key
    h.load([['40.70001,-74', hall, [{ id: 'a' }, { id: 'b' }]], ['40.69999,-74', annex, [{ id: 'c' }]]]);
    h.controller.invalidateLabels();
    h.display();
    h.refresh();
    assert.deepEqual(h.shown(), ['Hall', ['a', 'b']]);
    // Going back in history opens it by the old key
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.deepEqual(h.shown(), ['Hall', ['a', 'b']]);
});

test('a popup knows what the dates and filters leave out at its venue, until it is closed', () => {
    const h = setup();
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'a' }]]]);
    h.appState.allEvents = [['a', KEY], ['b', KEY], ['c', '1,1']].map(([id, locationKey]) => ({ id, locationKey, occurrences: [{}] }));
    h.display();
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    const others = () => h.popup.content.others;
    assert.deepEqual([others().events.map(e => e.id), others().isShown, others().isFiltered], [['b'], false, false]);
    others().onShow();
    h.open.hours = true;
    h.refresh();
    assert.deepEqual([others().isShown, others().isFiltered], [true, true], 'a rebuild keeps them open');
    h.controller.flyToLocationAndOpenPopup(40.7, -74);
    assert.equal(others().isShown, false);
});

test('a saved place opens the card of the venue, whatever is saved there', () => {
    const h = setup();
    h.open.isSavedView = true;
    h.load([[KEY, { id: 1, name: 'Hall' }, [{ id: 'a' }]]]);
    h.appState.allEvents = ['a', 'b'].map(id => ({ id, locationKey: KEY, occurrences: [{}] }));
    h.display();
    h.controller.flyToLocationAndOpenPopup(40.7, -74, 'place:id:1');
    assert.deepEqual(h.shown(), ['Hall', []]);
    assert.deepEqual([h.popup.content.others.events.map(e => e.id), h.popup.content.others.isSavedView], [['a', 'b'], true]);
    h.controller.flyToLocationAndOpenPopup(40.7, -74, 'a');
    assert.deepEqual(h.shown(), ['Hall', ['a']]);
});
