const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ mobile = false, listed = 0, touch = false } = {}) {
    const document = createUiDocument();
    const container = document.createElement('div');
    const input = Object.assign(document.createElement('input'), { id: 'omni-search-input', value: '' });
    const clearButton = Object.assign(document.createElement('button'), { id: 'clear-search-btn' });
    document.body.append(input, clearButton, container);
    const log = [], timers = [];
    const app = { allDates: false, missing: null, listed, formats: null, areas: null, times: null, queryActive: false, snap: 0 };
    const sheet = {
        SNAP_PEEK: 0.5, open: () => { log.push('open'); app.snap = 0.5; }, isOpen: () => true, isBrowseVisible: () => true, getOpenCount: () => 1,
        getCurrentSnap: () => app.snap, showResultsOverDetail: on => log.push(on ? 'results' : 'venue'),
        raiseForTyping: () => log.push('raise'), lowerAfterTyping: () => log.push('lower')
    };
    const selector = { init() {}, refresh() {} };
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['tags/tagStateManager.js', 'TagStateManager'], ['tags/sectionRenderer.js', 'SectionRenderer'],
        ['tags/searchController.js', 'SearchController'], ['tags/filterPanelUI.js', 'FilterPanelUI']], {
        document, localStorage: { getItem: () => null }, window: { innerWidth: mobile ? 375 : 1280, matchMedia: () => ({ matches: touch }) },
        CSS: { escape: String },
        setTimeout: fn => timers.push(fn), clearTimeout() {}, requestAnimationFrame: fn => timers.push(fn),
        Sheet: sheet, TagSelector: selector, VenueSelector: selector, GestureHandler: { init() {} },
        FormatSelector: { selection: () => app.formats, setSelection: v => { app.formats = v; } },
        NeighborhoodSelector: { selection: () => app.areas, setSelection: v => { app.areas = v; } },
        TimeSelector: { selection: () => app.times, reset: () => { app.times = null; }, hasHours: () => Boolean(app.times) && app.times[0] !== 'now',
            showsOver: () => !app.times, showAny: () => { app.times = null; log.push('any time'); } },
        UIManager: { getDateRange: () => 'today', isShowingAllDates: () => app.allDates, showAllDates: () => { app.allDates = true; log.push('all dates'); },
            applyPreset: label => log.push(`preset ${label}`) },
        FomoQueries: { query: () => null, active: () => app.queryActive },
        ListView: { count: events => events.length, render: key => { log.push('list'); app.listKey = key; return app.listed; }, teardown() {},
            isFoundHeld: () => app.isHeld, createRows: items => items.map(({ event, isOnMap }) => {
                const row = document.createElement('div'), card = document.createElement('div');
                card.className = 'list-row'; card.tabIndex = 0; card.textContent = event.name; row.append(card);
                row.classList.toggle('is-off-map', !isOnMap);
                return row;
            }) },
        IconManager: { createElement: () => document.createElement('span'), cacheKey: () => '' },
        Analytics: { count: name => log.push(`count ${name}`) },
        SearchManager: { describe: () => ({ corrected: null, presets: [], isDated: false, isOpen: false, ...app.understood }), groupAndSortResults: results => {
            const groupedResults = {};
            for (const result of results) (groupedResults[`${result.type}s`] ||= []).push(result);
            return { groupedResults, hiddenResults: {} };
        } }
    });
    ctx.Utils.isMobileLayout = () => mobile;
    const P = ctx.FilterPanelUI;
    P.init({ allAvailableTags: ['Jazz', 'Rock'], resultsContainerDOM: container, onFilterChangeCallback: () => log.push('filtered'),
        performSearch() {}, getSearchTerm: () => '', initialGlobalFrequencies: {} });
    P.setAppProviders({ getMissingParts: () => app.missing, getEvent: id => app.eventsById?.[id] ?? { id, name: `Event ${id}`, locationKey: 'k' }, getLocation: key => app.places?.[key] });
    P.initOmniSearch({});
    const message = () => container.querySelector('.results-message p')?.textContent ?? null;
    const buttons = () => container.querySelectorAll('.results-message button').map(b => b.textContent);
    const press = label => container.querySelectorAll('.results-message button').find(b => b.textContent === label).click();
    const type = value => { input.value = value; input.dispatch('input'); };
    return { ctx, P, app, log, container, input, document, message, buttons, press, type, timers, clearButton };
}
const found = (type, ref, extra = {}) => ({ type, ref, displayName: extra.name || String(ref), isVisible: false, ...extra });

test('back from an event the results are where the reader left them; another search starts at the top', () => {
    const { P, container } = setup({ mobile: true });
    const results = [found('event', 1), found('event', 2)];
    P.render(results, 'jazz');
    container.clientHeight = 300;
    container.scrollTop = 200;
    container.dispatch('scroll');
    container.clientHeight = 0; // behind the card
    container.scrollTop = 0;
    container.dispatch('scroll');
    P.render(results, 'jazz');
    P.render(results, 'jazz');
    assert.equal(container.scrollTop, 200);
    P.render(results, 'jazz trio');
    assert.equal(container.scrollTop, 0);
});

test('the X of an empty search box closes it, for on a phone it is a button until then', () => {
    const { input, clearButton, document, type } = setup({ mobile: true });
    input.focus();
    type('jazz');
    clearButton.click();
    assert.deepEqual([input.value, document.activeElement === input], ['', true], 'the keyboard stays for another try');
    clearButton.click();
    assert.equal(document.activeElement === input, false);
});

test('typing on a phone brings the results in front of an open venue; emptying the box brings it back', () => {
    const { app, log, type, input } = setup({ mobile: true });
    app.snap = 0.5; // a venue is showing at the same height
    type('jazz');
    assert.deepEqual(log, ['results']);
    type('');
    assert.deepEqual(log, ['results', 'venue']);
    log.length = 0;
    input.click();
    assert.deepEqual(log, [], 'an empty box has no results to show');
    input.value = 'jazz';
    input.click();
    assert.deepEqual(log, ['results'], 'back from a venue opened out of the results');
});

test('typed on the screen, the results are raised clear of the keyboard; its search key puts it away', () => {
    const { log, type, input, document } = setup({ mobile: true, touch: true });
    input.focus();
    type('jazz');
    assert.deepEqual(log, ['results', 'raise']);
    input.dispatch('keydown', { key: 'Enter' });
    assert.deepEqual(log, ['results', 'raise', 'lower']);
    assert.notEqual(document.activeElement, input);
    assert.equal(input.value, 'jazz', 'the search stays');

    const desktop = setup();
    desktop.input.focus();
    desktop.input.dispatch('keydown', { key: 'Enter' });
    assert.deepEqual([desktop.log, desktop.document.activeElement === desktop.input], [[], true]);
});

test('the button in the search box empties it, and leaves the keyboard as it was', () => {
    const { log, type, input, clearButton, document } = setup({ mobile: true, touch: true });
    input.focus();
    type('jazz');
    assert.equal(clearButton.dispatch('pointerdown').defaultPrevented, true, 'the focus is not taken from the box');
    clearButton.click();
    assert.deepEqual([input.value, document.activeElement === input, log.includes('lower')], ['', true, false]);
    type('jazz');
    input.blur();
    clearButton.click();
    assert.deepEqual([input.value, document.activeElement === input, log.at(-1)], ['', false, 'lower']);
});

test('typing opens a closed phone sheet, and leaves the desktop one to the search', () => {
    const phone = setup({ mobile: true });
    phone.type('jazz');
    assert.deepEqual(phone.log, ['results', 'open']);
    const desktop = setup();
    desktop.type('jazz');
    assert.deepEqual(desktop.log, []);
});

test('a search without results says so and offers to clear it', () => {
    const { P, app, input, message, buttons, press, container, document } = setup();
    input.value = 'zzz';
    P.render([], 'zzz');
    assert.equal(message(), 'No results for “zzz”. Check the spelling or try another word.');
    P.render([], 'zzz yyy');
    assert.equal(message(), 'No results for “zzz yyy”. Try fewer words.');
    app.missing = 'events';
    P.render([], 'zzz');
    assert.equal(message(), 'No results for “zzz” in the events loaded so far.');
    assert.deepEqual(buttons(), ['Clear search'], 'other dates or filters would not help: they were searched');
    app.missing = null;
    app.understood = { isDated: true };
    P.render([], 'zzz today');
    assert.deepEqual(buttons(), ['Show all dates', 'Clear search'], 'only the dates it names were');
    press('Clear search');
    assert.equal(input.value, '');
    assert.equal(document.activeElement, container, 'focus stays in the panel when the button goes');
});

test('results that are all outside the dates and filters explain the empty map', () => {
    const { P, app, log, message, buttons, press } = setup();
    const results = [found('event', 1), found('location', 'k'), found('tag', 'Jazz', { isVisible: true })];
    P.render(results, 'jazz');
    assert.equal(message(), null, 'nothing is filtered yet while the page starts');
    P.updateView([{ id: 9, locationKey: 'other', tags: [] }]);
    P.render(results, 'jazz');
    assert.equal(message(), 'Nothing on the map matches “jazz” on these dates.');
    assert.deepEqual(buttons(), ['Show all dates']);
    press('Show all dates');
    assert.deepEqual(log.slice(-2), ['count search_suggestion', 'all dates']);
    P.render(results, 'jazz');
    assert.deepEqual(buttons(), [], 'nothing left to widen');

    P.updateView([{ id: 1, locationKey: 'other', tags: [] }]);
    P.render(results, 'jazz');
    assert.equal(message(), null, 'the event is on the map');
    P.updateView([{ id: 9, locationKey: 'k', tags: [] }]);
    P.render(results, 'jazz');
    assert.equal(message(), null, 'the venue is on the map');
});

test('a search says how it was understood', () => {
    const { P, app, log, message, buttons, press } = setup();
    const results = [found('event', 1)];
    P.updateView([{ id: 1, locationKey: 'k', tags: [] }]);
    const said = (understood, term) => { app.understood = understood; P.render(results, term); return [message(), buttons()]; };

    assert.deepEqual(said({ corrected: 'karaoke' }, 'karoke'), ['Showing results for “karaoke”.', []]);
    assert.deepEqual(said({ presets: ['This Weekend'] }, 'jazz weekend'), ['Showing results on all dates.', ['Show this weekend']]);
    press('Show this weekend');
    assert.deepEqual(log.slice(-2), ['count search_suggestion', 'preset This Weekend']);
    assert.deepEqual(said({ corrected: 'karaoke tonight', presets: ['Tonight'] }, 'karoke tonight'),
        ['Showing results for “karaoke tonight” on all dates.', ['Show tonight']]);
    assert.deepEqual(said({ presets: ['Tonight'], isOpen: true }, 'tonight'), ['Showing events on these dates.', ['Show tonight']]);
    assert.deepEqual(said({ isOpen: true }, 'near me'), [null, []]);

    P.updateView([]);
    assert.deepEqual(said({ corrected: 'karaoke' }, 'karoke'),
        ['Showing results for “karaoke”, but none are on the map on these dates.', ['Show all dates']]);
    assert.deepEqual(said({ presets: ['Tonight'] }, 'jazz tonight'),
        ['Nothing on the map matches “jazz tonight” on these dates.', ['Show tonight', 'Show all dates']]);
});

test('results are announced once typing stops, and a search that finds nothing is counted once', () => {
    const { P, app, log, document, type, timers, container } = setup();
    const announced = () => document.body.children.find(el => el.className === 'visually-hidden');
    assert.equal(announced().getAttribute('role'), 'status', 'there before it has anything to say');
    const settle = () => timers.at(-1)();
    P.updateView([{ id: 1, locationKey: 'k', tags: [] }]);

    type('karoke');
    app.understood = { corrected: 'karaoke' };
    P.render([found('event', 1), found('event', 2), found('location', 'k')], 'karoke');
    assert.equal(container.querySelector('.results-message p').getAttribute('role'), null, 'redrawn with every letter');
    assert.equal(announced().textContent, '');
    settle();
    assert.equal(announced().textContent, 'Showing results for “karaoke”. Found 2 events, 1 place.');
    assert.equal(log.includes('count search_empty'), false);

    app.understood = {};
    type('zzz');
    P.render([], 'zzz');
    settle();
    assert.equal(announced().textContent, 'No results for “zzz”. Check the spelling or try another word.');
    assert.equal(log.filter(entry => entry === 'count search_empty').length, 1);

    app.missing = 'events';
    type('zzzz');
    P.render([], 'zzzz');
    settle();
    assert.equal(log.filter(entry => entry === 'count search_empty').length, 1, 'the rest may still have it');

    type('');
    P.render([], '');
    settle();
    assert.equal(announced().textContent, '');
});

test('a long section says how many more there are, and shows them', () => {
    const { P, container, document } = setup();
    const results = Array.from({ length: 70 }, (_, i) => found('event', i + 1));
    const rows = () => container.querySelectorAll('.list-row'), more = () => container.querySelector('.list-part-more');
    P.render(results, 'jazz');
    assert.deepEqual([rows().length, more().textContent, more().getAttribute('aria-label')], [6, 'Show 50 more', 'Show 50 more events']);
    more().click();
    assert.deepEqual([rows().length, more().textContent], [56, 'Show 14 more']);
    assert.equal(document.activeElement, rows()[6], 'the first new one');
    P.render(results, 'jazz'); // the map moved
    assert.equal(rows().length, 56);
    more().click();
    assert.deepEqual([rows().length, more()], [70, null]);
    P.render(results, 'jazzy');
    assert.equal(rows().length, 6, 'another search starts over');
    P.render(results.slice(0, 8), 'jazzy');
    assert.deepEqual([rows().length, more()], [8, null], 'no button for just two');
    const places = Array.from({ length: 11 }, (_, i) => found('location', `p${i}`));
    P.render(places, 'club');
    assert.deepEqual([container.querySelectorAll('.tag-button').length, more().textContent], [8, 'Show 3 more']);
});

test('events come last, as rows, with a line between those on the map and the others', () => {
    const { P, container } = setup();
    P.render([found('event', 1, { isVisible: true }), found('event', 2), found('event', 3), found('organizer', 'o'), found('location', 'a'), found('tag', 'Jazz')], 'jazz');
    assert.deepEqual(container.querySelectorAll('.search-results-section').map(section => section.dataset.sectionKey), ['tags', 'locations', 'events', 'organizers']);
    const list = container.querySelector('[data-section-key="events"]').querySelector('[role="list"]');
    assert.deepEqual(list.children.map(el => el.textContent), ['Event 1', 'Not on the map now', 'Event 2', 'Event 3']);
    P.render([found('event', 2), found('event', 3)], 'jazz');
    assert.equal(container.querySelector('.search-results-note'), null, 'the message above the results says it');
});

test('tags that would read the same are told apart as in the Tags filter', () => {
    const { P, container } = setup();
    P.render(['Comedy', 'Comedy / Film', 'Market', 'venue:Market', 'Pool / Swimming', 'venue:Pool / Swimming', 'venue:Bar']
        .map(ref => ({ type: 'tag', ref, isVisible: ref !== 'Market' })), 'co');
    const chips = container.querySelectorAll('button');
    const names = ['Comedy', 'Comedy (Film)', 'Market', 'Market (Venue)', 'Pool (Swimming)', 'Pool (Swimming, Venue)', 'Bar'];
    assert.deepEqual(chips.map(chip => chip.getAttribute('aria-label')), names);
    assert.deepEqual(chips.filter(chip => chip.title).map(chip => chip.getAttribute('aria-label')), ['Market'], 'dimmed ones say why');
    P.updateAllTagVisuals();
    assert.deepEqual(container.querySelectorAll('button').map(chip => chip.getAttribute('aria-label')), names, 'after a theme change too');
});

test('clearing the filters clears tags, formats, areas and times, whatever their state', () => {
    const { P, app, log, message, buttons, press } = setup();
    app.allDates = true;
    P.setTagState('Jazz', 'required');
    P.setTagState('Rock', 'forbidden');
    app.formats = ['Concert'];
    app.areas = ['Harlem'];
    app.times = ['evening'];
    P.updateView([]);
    P.render([], '');
    assert.equal(message(), 'No events match these dates and filters.');
    assert.deepEqual(buttons(), ['Clear filters']);
    log.length = 0;
    press('Clear filters');
    assert.deepEqual({ ...P.getTagStates() }, { Jazz: 'unselected', Rock: 'unselected' });
    assert.deepEqual([app.formats, app.areas, app.times], [null, null, null]);
    assert.equal(P.hasActiveFilters(), false);
    assert.deepEqual(log.filter(entry => entry === 'filtered'), ['filtered']);
});

test('an empty list tells no events, no events here, and not loaded apart', () => {
    const { P, app, container, message, buttons, press, log } = setup();
    P.render([], '');
    assert.equal(message(), null, 'nothing to say before the first events');
    P.updateView([]);
    P.render([], '');
    assert.equal(message(), 'No events match these dates.');
    assert.deepEqual(buttons(), ['Show all dates']);
    app.times = ['now']; // today, when everything is over
    P.render([], '');
    assert.equal(P.hasActiveFilters(), false, 'nothing to clear');
    assert.equal(message(), 'No events are left on these dates.');
    assert.deepEqual(buttons(), ['Show events that are over', 'Show all dates']);
    press('Show events that are over');
    assert.equal(log.at(-1), 'any time');
    app.missing = 'dates';
    P.render([], '');
    assert.equal(message(), 'The events for these dates have not loaded yet.');
    app.queryActive = true;
    P.render([], '');
    assert.equal(message(), 'No events match this search.');
    app.queryActive = false;
    P.updateView([{ id: 1, locationKey: 'k', tags: [] }]);
    P.render([], '');
    assert.match(message(), /^No events in this part of the map/);
    assert.deepEqual(buttons(), ['Show 1 event elsewhere']);
    app.listed = 1;
    container.replaceChildren();
    P.render([], '');
    assert.equal(message(), null);
});

test('the list keeps its order until the filters change', () => {
    const { P, app } = setup({ listed: 1 });
    P.render([], '');
    const before = app.listKey;
    P.render([], '');
    assert.equal(app.listKey, before);
    P.setTagState('Jazz', 'selected');
    P.render([], '');
    assert.notEqual(app.listKey, before);
});

test('the results stay as they are after one was opened, until the search or the filters change', () => {
    const { P, app, container } = setup();
    const shown = () => container.querySelectorAll('.list-row').map(el => el.textContent);
    P.render([found('event', 1), found('event', 2)], 'jazz');
    app.isHeld = true;
    P.render([found('event', 2), found('event', 1)], 'jazz'); // the map went to the event
    assert.deepEqual(shown(), ['Event 1', 'Event 2']);
    P.render([found('event', 2)], 'jazz trio');
    assert.deepEqual(shown(), ['Event 2']);
    P.setTagState('Jazz', 'selected');
    P.render([found('event', 3)], 'jazz trio');
    assert.deepEqual(shown(), ['Event 3']);
});

test('places of the same name are told apart by their address', () => {
    const { P, app, container } = setup();
    app.places = { a: { address: '1 Main St, New York, NY' }, b: { address: '2 High St, New York, NY' }, c: { address: '3 Low St, New York, NY' } };
    P.render([found('location', 'a', { name: 'Gallery' }), found('location', 'b', { name: 'Gallery' }), found('location', 'c', { name: 'Hall' })], 'gallery');
    assert.deepEqual(container.querySelectorAll('button').map(b => b.getAttribute('aria-label')),
        ['location: Gallery, 1 Main St', 'location: Gallery, 2 High St', 'location: Hall']);
    assert.equal(container.querySelectorAll('.chip-detail').length, 2);
});

test('sections are named groups with headings', () => {
    const { P, document, container } = setup();
    P.render([found('event', 1)], 'jazz');
    const section = container.querySelector('.search-results-section');
    assert.equal(section.getAttribute('role'), 'group');
    const heading = document.getElementById(section.getAttribute('aria-labelledby'));
    assert.equal(heading.tagName, 'H3');
    assert.equal(heading.textContent, 'Events 1');
});

test('names from crawled pages are shown as text, never as markup', () => {
    const { P, app, container } = setup();
    const markup = '<img src=x onerror=alert(1)>';
    app.places = { a: { address: `${markup}, New York, NY` }, b: { address: '2 High St, New York, NY' } };
    P.render([found('location', 'a', { name: markup }), found('location', 'b', { name: markup })], 'img');
    const chips = ['a', 'b'].map(ref => container.querySelectorAll('button').find(b => String(b.dataset.resultRef) === ref));
    assert.deepEqual(chips.map(chip => chip.textContent), [markup + markup, `${markup}2 High St`], 'the name, then the detail');
    for (const chip of chips) {
        assert.equal(chip.querySelector('img'), null);
        for (const el of [chip, ...chip.querySelectorAll('span')]) assert.equal(el.innerHTML, undefined, 'innerHTML was never set');
    }
});

test('a tag chip is announced by its name and its state', () => {
    const { ctx, P } = setup();
    ctx.Utils.registerOrganizers({ 12: { name: 'Night Owls' } });
    const label = (tag, state) => {
        P.setTagState(tag, state);
        const chip = P.createInteractiveTagButton(tag);
        return [chip.getAttribute('aria-label'), chip.getAttribute('aria-pressed')];
    };
    assert.deepEqual(label('organizer:12', 'unselected'), ['Night Owls', 'false']);
    assert.deepEqual(label('organizer:12', 'selected'), ['Night Owls', 'true']);
    assert.deepEqual(label('Jazz', 'required'), ['Jazz, required', 'true']);
    assert.deepEqual(label('Jazz', 'forbidden'), ['Jazz, excluded', 'true']);
});
