const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { closedSaved, noInterests } = require('./helpers/uiHarness.cjs');

const read = file => fs.readFileSync(path.join(__dirname, '..', file), 'utf8');

function harness({ days = ['2026-09-11', '2026-09-12'], remainderChunks = ['remainder0', 'remainder1'], chunkDates,
    selected = ['2026-09-11'], today = '2026-09-11' } = {}) {
    const renders = [], toasts = [], errors = [], statuses = [], merged = [], labels = [], headlines = [];
    const inView = { count: 1200 }, ranked = { count: 0 };
    let panelRefreshes = 0;
    const context = vm.createContext({
        navigator: { userAgent: '' }, window: { __CITY__: { map: {}, timezone: 'America/New_York' } }, Constants: { TIME: { EARLY_MORNING_CUTOFF_HOUR: 5 } }, setTimeout,
        console: { ...console, error: (...args) => errors.push(args.join(' ')), warn() {} },
        document: { addEventListener: (_, fn) => fn(), getElementById: () => null },
        URLParams: { formatDate: date => date.toISOString().slice(0, 10) },
        FomoQueries: { invalidate() {} },
        DataCache: { hasKeys: async () => new Set() },
        DiscoveryRanking: { migratePlaces() {}, migrateTagAliases() {} }, SavedView: closedSaved(), Interests: noInterests(),
        IconManager: { setTagIcons() {} }, TagColorManager: { init() {} }, SimilarityModel: { registerPlaces() {} },
        FilterPanelUI: { refreshAvailableTags() { panelRefreshes++; }, setTagState() {} },
        Sheet: { isBrowseVisible: () => false, setListLabel: text => labels.push(text) }, Headline: { update: text => headlines.push(text) },
        ListView: { count: events => events ? events.length : inView.count, total: () => inView.listed, rankAgain: () => { ranked.count++; } },
        MarkerController: { refreshOpenPopupContent() {}, invalidateLabels() {} },
        ToastNotifier: { showToast: text => toasts.push(text) },
        DataManager: {
            buildTagHierarchyMaps: () => ({ hierarchyTagsSet: new Set(), neighborhoodTags: [], tagEmojiMap: {}, tagIconMap: {} }),
            processInitialData() {}, calculateTagFrequencies() {}, processTagHierarchy() {}, buildTagIndex() {}, async yieldToMain() {},
            applyDescriptions: map => Object.keys(map).length > 0,
            async processFullDataAsync(events) { merged.push(events.length); },
            async calculateTagStatsAsync() {}, async buildSearchIndexAsync() {}
        }
    });
    for (const file of ['core/utils.js', 'data/dataLoader.js']) vm.runInContext(read(file), context);
    vm.runInContext(read('script.js').replace('    App.init();', '    globalThis.App = App;'), context);
    const app = context.App, loader = vm.runInContext('DataLoader', context);
    const manifest = { days, remainderChunks, chunkDates };
    Object.assign(app.state, {
        manifest, todayStr: today, urlParams: {}, loadedChunks: new Set(['day0']), allAvailableTags: [],
        datePickerInstance: { selectedDates: selected.map(day => new Date(`${day}T12:00:00Z`)) }
    });
    loader.init({ state: app.state, config: app.config, callbacks: {
        onMerged: result => app._showMergedData(result), onReplaced() {},
        onStatus: (status, percent) => { statuses.push(status); assert.ok(percent >= 0 && percent <= 100); }
    } });
    context.Utils = vm.runInContext('Utils', context);
    context.Utils.getTodayInZone = () => today;
    context.Utils.nightTodayInZone = () => new Date(`${today}T12:00:00Z`);
    // Every file exists unless a test says otherwise.
    const requests = [], files = { 'data/manifest.json': manifest }, failing = new Set();
    loader._loadDataFile = async url => {
        requests.push(url.replace('data/', ''));
        await new Promise(resolve => setTimeout(resolve, 0));
        if (failing.has(url.replace('data/', ''))) throw new Error('Server error (503)');
        return files[url] ?? (/desc|organizers|tag/.test(url) ? {} : []);
    };
    app.filterAndDisplayEvents = () => {
        renders.push([...app.state.loadedChunks]);
        app._datesIncomplete = !loader.selectedDatesReady();
        loader.viewPending = false;
    };
    return { app, loader, context, requests, files, failing, renders, labels, headlines, inView, ranked, toasts, errors, statuses, merged, panelRefreshes: () => panelRefreshes };
}
const list = values => Array.from(values);

test('a date needs its day file; other dates need the tail, narrowed by the manifest dates', () => {
    const { app, loader } = harness();
    const chunks = (...dates) => list(loader._chunksForDates(...dates));
    assert.deepEqual(chunks('2026-09-11'), ['day0']);
    assert.deepEqual(chunks('2026-09-11', '2026-09-12'), ['day0', 'day1']);
    assert.deepEqual(chunks('2026-09-12', '2026-09-15'), ['day1', 'remainder0', 'remainder1']);
    assert.deepEqual(chunks('2026-09-20'), ['remainder0', 'remainder1']);
    app.state.manifest = { days: [] };
    assert.deepEqual(chunks('2026-09-11'), ['remainder']);

    // Chunks outside the dates are skipped and the shortest range comes first.
    app.state.manifest = { days: ['2026-09-11', '2026-09-12'], remainderChunks: ['remainder00', 'remainder10', 'remainder20', 'remainder21'],
        chunkDates: { remainder00: ['2026-01-01', '2026-12-31'], remainder10: ['2026-09-13', '2026-09-26'],
            remainder20: ['2026-09-27', '2026-10-10'], remainder21: ['2026-09-20', '2026-10-30'] } };
    assert.deepEqual(chunks('2026-09-21'), ['remainder10', 'remainder21', 'remainder00']);
    assert.deepEqual(chunks('2026-09-30'), ['remainder20', 'remainder21', 'remainder00']);
    // Part of the range has day files: only the days after them need the tail.
    assert.deepEqual(chunks('2026-09-12', '2026-09-14'), ['day1', 'remainder10', 'remainder00']);
    app.state.manifest.chunkDates.remainder10 = ['2026-09-12', '2026-09-12'];
    assert.deepEqual(chunks('2026-09-12', '2026-09-14'), ['day1', 'remainder00']);
});

test('without manifest dates, a loaded chunk that starts after the requested dates ends the search', () => {
    const { loader } = harness({ remainderChunks: ['remainder0', 'remainder1', 'remainder2', 'remainder3'] });
    const chunks = (...dates) => list(loader._chunksForDates(...dates));
    // The first event of a chunk has the earliest start; its dates may be listed in any order.
    loader._noteTailStart('remainder2', [{ occurrences: [['2026-10-09'], ['2026-10-01']] }]);
    assert.deepEqual(chunks('2026-09-30'), ['remainder0', 'remainder1']);
    assert.deepEqual(chunks('2026-10-01'), ['remainder0', 'remainder1', 'remainder2', 'remainder3']);
    // Starts out of order: the export does not sort its tail, so nothing is skipped.
    loader._noteTailStart('remainder1', [{ occurrences: [['2026-11-01']] }]);
    assert.equal(chunks('2026-09-30').length, 4);
});

test('background date batches become available without replacing the current map or list', async () => {
    const { app, loader, renders, statuses, panelRefreshes } = harness();
    await app._loadRest();
    assert.deepEqual(renders, []);
    assert.equal(panelRefreshes(), 0);
    assert.equal(loader.viewPending, true);
    assert.equal(app.state.loadedChunks.size, 4);
    assert.equal(new Set(statuses).size, 2);
    assert.equal(statuses.at(-1), 'done');
});

test('a requested date range shows what arrived and stops rendering once it is complete', async () => {
    const tail = Array.from({ length: 12 }, (_, i) => `remainder${i}`);
    const { app, loader, renders, statuses } = harness({ selected: ['2026-09-12', '2026-09-20'],
        days: ['2026-09-11', '2026-09-12', '2026-09-13'], remainderChunks: tail });
    app._datesIncomplete = true;
    assert.equal(loader.selectedDatesReady(), false);
    await app._loadRest();
    assert.ok(renders.length > 1 && renders.length <= 5, `${renders.length} renders for 14 chunks`);
    const complete = chunks => ['day1', 'day2', ...tail].every(c => chunks.includes(c));
    assert.deepEqual(renders.map(complete), renders.map((_, i) => i === renders.length - 1));
    assert.equal(app._datesIncomplete, false);
    assert.equal(statuses[0], 'dates');
    assert.equal(statuses.at(-1), 'done');
});

test('late hours also need the day after the last date, for what starts after midnight', () => {
    const { app, loader, context } = harness({ selected: ['2026-09-12'], days: ['2026-09-11', '2026-09-12', '2026-09-13'] });
    app.state.loadedChunks = new Set(['day1']);
    let isLate = false;
    context.TimeSelector = { runsPastMidnight: () => isLate };
    assert.equal(loader.selectedDatesReady(), true);
    isLate = true;
    assert.equal(loader.selectedDatesReady(), false);
    app.state.loadedChunks.add('day2');
    assert.equal(loader.selectedDatesReady(), true);
});

test('an export that is days old starts with a few chunks and fetches today before anything else', async () => {
    const tail = Array.from({ length: 10 }, (_, i) => `remainder${i}`);
    const { app, loader, requests, files } = harness({ today: '2026-09-20', selected: ['2026-09-20'], remainderChunks: tail });
    tail.forEach((chunk, i) => { files[`data/events.${chunk}.json`] = [{ id: i, occurrences: [[`2026-09-${15 + i}`]] }]; });
    app.state.loadedChunks = null;
    await loader.loadInitial();
    assert.deepEqual(list(app.state.loadedChunks), ['remainder0', 'remainder1']);
    assert.equal(requests.filter(url => url.startsWith('events.')).length, 2);
    assert.equal(loader.selectedDatesReady(), false);

    app._datesIncomplete = true;
    requests.length = 0;
    await app._loadRest();
    assert.equal(requests.some(url => url.includes('.day')), false, 'day files that are over are not downloaded');
    // remainder6 starts on 09-21, so remainder0-5 cover today: descriptions and
    // later dates wait (the other three workers had already asked for theirs).
    const events = requests.map((url, i) => [url, i]).filter(([url]) => /^events\.remainder[2-6]\.json/.test(url)).map(([, i]) => i);
    const other = requests.findIndex(url => /desc|remainder9/.test(url));
    assert.ok(Math.max(...events) < other, requests.join(' '));
    assert.equal(loader.missingParts(), null);
});

test('an export that is days old starts complete from the on-device snapshot', async () => {
    const { app, loader } = harness({ today: '2026-09-20', selected: ['2026-09-20'], remainderChunks: ['remainder0', 'remainder1', 'remainder2', 'remainder3'] });
    app.state.dataFromCache = true;
    await loader.loadInitial();
    assert.equal(loader.selectedDatesReady(), true);
});

test('one failed file costs only itself, and the next load asks for just that file', async () => {
    const { app, loader, requests, failing, errors, statuses } = harness();
    loader._organizersLoaded = true;
    loader._loadedDescriptions.add('day0');
    failing.add('events.remainder1.desc.json');
    await app._loadRest();
    assert.deepEqual(list(app.state.loadedChunks), ['day0', 'day1', 'remainder0', 'remainder1']);
    assert.equal(loader.missingParts(), 'details');
    assert.equal(statuses.at(-1), 'missing');
    assert.equal(errors.length, 1);
    assert.match(errors[0], /Could not load 1 of 6 data files: Error: Server error \(503\)/);

    failing.clear();
    requests.length = 0;
    await app._loadRest();
    assert.deepEqual(requests, ['events.remainder1.desc.json']);
    assert.equal(loader.missingParts(), null);
    assert.equal(statuses.at(-1), 'done');
});

test('a chosen date whose events failed says so, and completes on the next try', async () => {
    const { app, loader, failing, renders } = harness();
    failing.add('events.remainder1.json');
    await app._loadRest();
    assert.equal(loader.missingParts(), 'events');
    app.state.datePickerInstance.selectedDates = [new Date('2026-09-20T12:00:00Z')];
    assert.equal(loader.missingParts(), 'dates');
    app.filterAndDisplayEvents(); // what is there, not the previous dates
    assert.equal(app._datesIncomplete, true);

    failing.clear();
    renders.length = 0;
    await app._loadRest();
    assert.deepEqual(renders, [['day0', 'day1', 'remainder0', 'remainder1']]);
    assert.equal(loader.missingParts(), null);
});

test('a dead connection ends the load after a failure per worker', async () => {
    const { app, loader, requests, errors } = harness({ remainderChunks: Array.from({ length: 20 }, (_, i) => `remainder${i}`) });
    loader._loadDataFile = async url => { requests.push(url); throw new Error('Unable to connect'); };
    await app._loadRest();
    assert.ok(requests.length <= 12, `${requests.length} requests for 45 files`);
    assert.equal(errors.length, 1);
    assert.equal(loader.missingParts(), 'events');
});

test('the first render needs no organizers and only one of its chunks', async () => {
    const setup = () => harness({ today: '2026-09-20', selected: ['2026-09-20'] });
    const { app, loader, failing } = setup();
    failing.add('organizers.json').add('events.remainder0.json');
    await loader.loadInitial();
    assert.deepEqual(list(app.state.loadedChunks), ['remainder1']);
    failing.clear();
    await app._loadRest();
    assert.equal(loader.missingParts(), null);

    const broken = setup();
    broken.failing.add('events.remainder0.json').add('events.remainder1.json');
    await assert.rejects(broken.loader.loadInitial(), /503/);
});

test('dates outside every chunk still open the map', async () => {
    const chunkDates = { remainder0: ['2026-09-13', '2026-09-26'], remainder1: ['2026-09-20', '2026-10-30'] };
    // A link past the calendar's last day opens on today, as the date picker does.
    const link = harness({ chunkDates });
    link.app.state.urlParams = { start: new Date('2099-01-01T12:00:00Z'), end: new Date('2099-01-05T12:00:00Z') };
    await link.loader.loadInitial();
    assert.deepEqual(list(link.app.state.loadedChunks), ['day0']);
    // An export so old that nothing in it reaches today: the app runs, without events.
    const old = harness({ chunkDates, today: '2026-12-01', selected: ['2026-12-01'] });
    await old.loader.loadInitial();
    assert.deepEqual(list(old.app.state.loadedChunks), ['remainder0', 'remainder1']);
});

test('a shared event is called gone only when every date loaded', async () => {
    const { app, failing, toasts } = harness();
    app.state.urlParams = { event: '99' };
    failing.add('events.remainder1.json');
    await app._loadRest();
    assert.deepEqual(toasts, ["That event hasn't loaded yet. Please try again."]);
    failing.clear();
    await app._loadRest();
    assert.equal(toasts.at(-1), 'That event is no longer listed');
    assert.equal(app.state.urlParams.event, undefined);
});

test('tags of a shared link apply once, when the dates that have them arrive', () => {
    const { app, context, renders } = harness();
    const set = [];
    context.FilterPanelUI.setTagState = (tag, state) => set.push(`${tag}:${state}`);
    context.URLParams.resolveTags = (link, { availableTags }) => ({
        states: Object.fromEntries(link.tags.filter(t => availableTags.includes(t)).map(t => [t, 'selected'])),
        missing: { tags: link.tags.filter(t => !availableTags.includes(t)) }
    });
    app._linkTags = { tags: ['Jazz', 'Opera'] };
    app.state.allAvailableTags = ['Jazz'];
    assert.equal(app._applyLinkTags(), true);
    app._showMergedData({ described: false });
    assert.deepEqual(renders, []);
    app.state.allAvailableTags = ['Jazz', 'Opera'];
    app._showMergedData({ described: false });
    app._showMergedData({ described: false });
    assert.deepEqual(set, ['Jazz:selected', 'Opera:selected']);
    assert.equal(renders.length, 1);
});

test('the menu says when the events were updated, and stands out once that is days ago', () => {
    const { app, context } = harness();
    const classes = new Set();
    const element = { hidden: true, classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) } };
    context.document.getElementById = id => (id === 'data-updated' ? element : null);
    app._showDataDate();
    assert.equal(element.hidden, true, 'exports without a date show nothing');
    // 11 p.m. in the city is the next day in UTC.
    app.state.manifest.exportedAt = new Date(Date.now() - 86400000).toISOString().slice(0, 10) + 'T03:00:00+00:00';
    app._showDataDate();
    assert.equal(element.hidden, false);
    assert.match(element.textContent, /Updated [A-Z][a-z]{2} \d{1,2}$/);
    assert.equal(classes.has('stale'), false);
    app.state.manifest.exportedAt = '2026-10-02T03:00:00+00:00';
    app._showDataDate();
    assert.match(element.textContent, /Updated Oct 1, \d+\sdays\sago$/);
    assert.equal(classes.has('stale'), true);
});

test('the loading pill says what is missing and offers another try', () => {
    const { app, loader, context } = harness();
    const parts = Object.fromEntries(['.phase2-label', '.phase2-progress', '.phase2-spinner', '.phase2-retry']
        .map(name => [name, { textContent: '', hidden: false }]));
    const classes = new Set();
    context.document.getElementById = () => ({ querySelector: name => parts[name],
        classList: { toggle: (name, on) => (on ? classes.add(name) : classes.delete(name)) } });
    app._showLoadStatus('dates', 40);
    assert.deepEqual([parts['.phase2-label'].textContent, parts['.phase2-progress'].textContent, parts['.phase2-retry'].hidden],
        ['Loading more events for these dates', '40%', true]);
    for (const [part, text] of [['dates', /these dates didn't load/], ['events', /other dates didn't load/], ['details', /details didn't load/]]) {
        loader.missingParts = () => part;
        app._showLoadStatus('missing', 100);
        assert.match(parts['.phase2-label'].textContent, text);
        assert.deepEqual([parts['.phase2-progress'].textContent, parts['.phase2-spinner'].hidden, parts['.phase2-retry'].hidden], ['', true, false]);
        assert.deepEqual([...classes], ['visible']);
    }
    app._showLoadStatus('done', 100);
    assert.deepEqual([...classes], ['done']);
});

test('a tab that wakes up after midnight reloads the view it showed', () => {
    const { app, loader, context } = harness();
    const visits = [];
    loader.lastRefreshCheck = Date.now();
    const dates = [new Date('2026-09-12T12:00:00Z'), new Date('2026-09-13T12:00:00Z')];
    Object.assign(context.document, { visibilityState: 'visible' });
    context.window.location = { replace: url => visits.push(url), reload: () => visits.push('reload') };
    Object.assign(context, { ViewportManager: { calculateVisibleCenter: () => ({ lat: 40.7, lng: -73.9 }) },
        FormatSelector: { selection: () => null }, NeighborhoodSelector: { selection: () => null }, TimeSelector: { linkValue: () => ['evening'] } });
    context.FilterPanelUI.getTagStates = () => ({ Jazz: 'selected', Free: 'required', Kids: 'forbidden' });
    context.FomoQueries.shareUrl = () => null;
    context.URLParams.generateShareUrl = params => params;
    Object.assign(app.state, { isInitialLoad: false, map: { getZoom: () => 12 }, datePickerInstance: { selectedDates: dates } });
    app._onVisibilityRecheck();
    assert.deepEqual(visits, []);
    context.Utils.getTodayInZone = () => '2026-09-12';
    app._onVisibilityRecheck();
    const [{ tags, requiredTags, excludedTags, start, end, time }] = visits;
    assert.deepEqual([list(tags), list(requiredTags), list(excludedTags), start, end, list(time)], [['Jazz'], ['Free'], ['Kids'], ...dates, ['evening']]);
});

test('open search results are drawn again when descriptions arrive; list rows do not show them', () => {
    const { app, context, renders } = harness();
    app.state.searchTerm = 'jazz';
    app._showMergedData({ described: true });
    assert.equal(renders.length, 0);
    context.Sheet.isBrowseVisible = () => true;
    app.state.searchTerm = '';
    app._showMergedData({ described: true });
    assert.equal(renders.length, 0);
    app.state.searchTerm = 'jazz';
    app._showMergedData({ described: false });
    assert.equal(renders.length, 0);
    app._showMergedData({ described: true });
    assert.equal(renders.length, 1);
});

test('the next search consumes pending data using the latest input', () => {
    const { app, loader, renders, labels, headlines } = harness();
    loader.viewPending = true;
    app.performSearch('jazz');
    assert.equal(app.state.searchTerm, 'jazz');
    assert.equal(renders.length, 1);
    assert.equal(labels.at(-1), 'Search results');
    loader.viewPending = true;
    app.performSearch('');
    assert.equal(labels.at(-1), '1,200 events');
    assert.deepEqual(headlines, ['1,200 events', '1,200 events'], 'the headline follows');
});

test('the list button counts the map, or says the events are elsewhere', () => {
    const { app, inView, context } = harness();
    const text = (visible, matching) => {
        inView.count = visible;
        app.state.currentlyMatchingEvents = Array(matching);
        return app._countText();
    };
    assert.deepEqual([text(1, 5), text(1200, 1200), text(0, 62), text(0, 0)],
        ['1 event', '1,200 events', '62 events elsewhere', 'No events']);
    // An open list covers part of the map and counts only what it lists
    context.Sheet.isBrowseVisible = () => true;
    inView.listed = 900;
    assert.equal(text(1200, 1200), '900 events');
    inView.listed = 0;
    assert.equal(text(2, 2), '2 events elsewhere', 'all of them are under the list');
    inView.listed = null;
    assert.equal(text(2, 2), '2 events', 'search results are there instead');
});

test('the dates, the time of day and the Clear button work together', () => {
    const { app, context } = harness();
    const passed = [], clear = { hidden: true }, save = { hidden: true };
    let active = true, hasHours = true;
    context.document.getElementById = id => ({ 'clear-filters-btn': clear, 'save-filters-btn': save })[id] || null;
    context.requestAnimationFrame = () => {};
    Object.assign(context, {
        OwnRow: { canSave: () => true }, PopupContentBuilder: { syncFormatChips() {} },
        FilterManager: { filterEventsByDateRange: (...args) => { passed.push(args); return []; } },
        TimeSelector: { matches: () => true, hasHours: () => hasHours, runsPastMidnight: () => false, showsOver: () => true }, FormatSelector: { matches: () => true }, NeighborhoodSelector: { matches: () => true }
    });
    context.DataManager.groupEventsByLatLngInDateRange = () => {};
    context.FomoQueries.currentViewEvents = () => null;
    context.FilterPanelUI.hasBarFilters = () => active;
    app.updateFilteredEventList();
    assert.equal(passed[0][2], context.TimeSelector);
    assert.equal(passed[0][3], true, 'any time: with what is over');
    hasHours = false;
    app.updateFilteredEventList();
    assert.equal(passed[1][2], null, 'no hours chosen: whole days');
    app._requestFilterUpdate(true);
    assert.deepEqual([clear.hidden, save.hidden], [false, false]);
    context.OwnRow.canSave = () => false;
    app._requestFilterUpdate(true);
    assert.deepEqual([clear.hidden, save.hidden], [false, true], 'not all can be saved');
    active = false;
    app._requestFilterUpdate(true);
    assert.equal(clear.hidden, true);
});

test('a tab that was away for a while leaves out what ended meanwhile', () => {
    const { app, loader, context, ranked } = harness();
    let filtered = 0;
    loader.lastRefreshCheck = Date.now();
    context.document.visibilityState = 'visible';
    app.updateFilteredEventList = () => { filtered++; };
    app.state.isInitialLoad = false;
    app._datesFilteredAt = Date.now() - 5 * 60 * 1000;
    app._onVisibilityRecheck();
    assert.equal(filtered, 0);
    app._datesFilteredAt = Date.now() - 20 * 60 * 1000;
    app._onVisibilityRecheck();
    assert.equal(filtered, 1);
    assert.equal(ranked.count, 1);
    app.state.datePickerInstance.selectedDates = [new Date(Date.now() + 864e5)];
    app._onVisibilityRecheck();
    assert.equal(filtered, 1, 'nothing has ended on a later day');
});

test('the yielding first render runs the same steps in the same order, scoring matches before markers', async () => {
    const run = async (yielding) => {
        const log = [];
        let yields = 0;
        const events = [{ id: 1, locationKey: 'a' }, { id: 2, locationKey: 'b' }];
        const counter = name => ({ updateCounts: () => log.push(`${name}.counts`), matches: () => true });
        const context = vm.createContext({
            navigator: { userAgent: '' }, window: {}, Constants: { TIME: { EARLY_MORNING_CUTOFF_HOUR: 5 } }, console, setTimeout, performance,
            document: { addEventListener: (_, fn) => fn(), getElementById: () => null },
            URLParams: { formatDate: date => date.toISOString().slice(0, 10) },
            TagSelector: counter('tag'), VenueSelector: counter('venue'),
            FormatSelector: counter('format'), NeighborhoodSelector: counter('area'),
            FomoQueries: { currentViewEvents: () => null }, SavedView: closedSaved(), Interests: noInterests(),
            FilterManager: {
                filterEventsByTags: (_, list) => { log.push('filter'); return list; },
                groupEventsByLocation: list => { log.push('group'); return Object.fromEntries(list.map(e => [e.locationKey, [e]])); }
            },
            FilterPanelUI: { getTagStates: () => ({}), updateView: () => log.push('panel') },
            MarkerController: { findOpenPopup: () => null, displayEventsOnMap: () => log.push('markers') },
            DiscoveryRanking: { details: (e, place) => log.push(`score${e.id}:${place.id}`) },
            DataLoader: { selectedDatesReady: () => true, viewPending: false },
            DataManager: { yieldToMain: async () => { yields++; } }
        });
        vm.runInContext(read('core/utils.js'), context);
        vm.runInContext(read('script.js').replace('    App.init();', '    globalThis.App = App;'), context);
        const app = context.App;
        Object.assign(app.state, {
            allEventsFilteredByDate: events,
            locationsByLatLng: { a: { id: 'A' }, b: { id: 'B' } },
            datePickerInstance: { selectedDates: [new Date('2026-10-12T12:00:00Z')] }
        });
        app.updateVisibleItems = () => log.push('visible');
        app._applySearchTermFilter = locations => locations;
        if (yielding) await app._filterAndDisplayEventsYielding();
        else app.filterAndDisplayEvents();
        return { log, yields, matching: app.state.currentlyMatchingEvents };
    };
    const sync = await run(false), split = await run(true);
    const steps = ['filter', 'filter', 'tag.counts', 'venue.counts', 'format.counts', 'area.counts',
        'group', 'visible', 'markers', 'panel'];
    assert.deepEqual(sync.log, steps);
    assert.deepEqual(split.log, [...steps.slice(0, 8), 'score1:A', 'score2:B', ...steps.slice(8)]);
    assert.equal(sync.yields, 0);
    assert.equal(split.yields, 3);
    assert.equal(split.matching.length, 2);
});
