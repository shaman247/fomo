// The page of an interest, and the row below the headline that shows them.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, closedSaved } = require('./helpers/uiHarness.cjs');

const plain = value => JSON.parse(JSON.stringify(value));

/** The dialog's own markup, which miniDom keeps as text: its tags as real elements, without the nesting. */
function parseInto(el, html, create) {
    el.replaceChildren();
    for (const [, tag, attributes] of html.matchAll(/<(\w+)([^>]*)>/g)) {
        const child = create(tag);
        for (const [, name, , value = ''] of attributes.matchAll(/([\w-]+)(="([^"]*)")?/g)) child.setAttribute(name, value);
        el.append(child);
    }
}

function setup() {
    const document = createUiDocument(), createElement = document.createElement;
    document.dispatchEvent = e => document.dispatch(e.type, e);
    document.createElement = tag => {
        const el = createElement(tag);
        Object.assign(el, { scrollIntoView() {}, select() {}, insertAdjacentHTML() {} });
        if (tag !== 'dialog') return el;
        Object.defineProperty(el, 'innerHTML', { set: html => parseInto(el, html, document.createElement) });
        el.close = () => { el.open = false; el.dispatch('close'); };
        return el;
    };
    const [row, , save] = ['own-row', 'saved-button', 'save-filters-btn'].map(id => {
        const el = Object.assign(document.createElement('div'), { id });
        document.body.append(el);
        return el;
    });
    const store = new Map(), toasts = [], timers = [], shared = [];
    const app = { tagEmojiMap: { Jazz: '🎷' }, allAvailableTags: ['Jazz', 'Free Jazz', 'Jazz Dance', 'venue:Jazz Club', 'Music', 'Art', 'Virtual'],
        tagParentsOf: { Jazz: ['Music'] }, tagChildrenOf: { Music: Array(9).fill('x'), Art: Array(8).fill('x'), Virtual: ['x'], Jazz: Array(9).fill('x') }, tagFrequencies: { Art: 5, Music: 9 }, eventsById: {}, locationsByLatLng: {}, organizersById: {},
        rawLocations: [{ id: 7, name: 'Jazz Hall', address: '1 Main St, Brooklyn, NY 11215' }, { id: 8, name: 'Jazz Quarter', emoji: '📍' }, { name: 'Jazz Attic' }], allEvents: [{ id: 3, name: 'Jazz Brunch', location: 'Main Hall', tags: ['Jazz'] }, { id: 4, name: 'Chess', tags: [] }] };
    const icons = Object.fromEntries(['noto-pin', 'noto-mark', 'noto-sax', 'noto-pizza', 'noto-date', 'craft-lace'].map(id => [id, { id }]));
    const resolveIcon = ({ icon_id, emoji }) => icons[icon_id] || icons[{ '📍': 'noto-pin', '🔖': 'noto-mark', '🎷': 'noto-sax', '🍕': 'noto-pizza' }[emoji]] || icons['noto-date'];
    const env = { isTouch: false }, starred = { isOpen: false, hasAny: false, left: [] };
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['data/discoveryRanking.js', 'DiscoveryRanking'], ['data/interests.js', 'Interests'],
        ['ui/headlineText.js', 'HeadlineText'], ['ui/formatSelector.js', 'FormatSelector'], ['ui/interestLook.js', 'InterestLook'], ['ui/ownRow.js', 'OwnRow'], ['ui/interestsDialog.js', 'InterestsDialog']], {
        document, location: { host: 'test' }, URLSearchParams,
        window: { addEventListener() {}, matchMedia: () => ({ matches: env.isTouch }), innerWidth: 1280, innerHeight: 800, location: { origin: 'https://events.example', pathname: '/' } },
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) },
        CustomEvent: class { constructor(type, { detail } = {}) { Object.assign(this, { type, detail }); } },
        setTimeout: fn => timers.push(fn), clearTimeout: id => { if (id) timers[id - 1] = null; }, performance: { now: () => 0 },
        IconCatalog: { icons, emoji: { '📍': 'noto-pin', '🔖': 'noto-mark', '🎷': 'noto-sax', '🍕': 'noto-pizza' }, fallbackId: 'noto-date', namesUrl: 'names.json' },
        IconManager: { resolve: resolveIcon, createElement: (record, { className = '' } = {}) => Object.assign(document.createElement('span'), { className, icon: resolveIcon(record).id }), createTagElement: () => document.createElement('span') },
        fetch: async url => ({ ok: env.hasNames !== false, status: 404, json: async () => ({ 'noto-pizza': 'Slice of pizza', 'noto-sax': 'Saxophone', 'craft-lace': 'Lace|Doily', gone: 'Pizza oven', 'noto-pin': 'Pushpin' }) }),
        NeighborhoodSelector: { all: () => ['Jazzville', 'Eastside'], areasOf: () => new Set() },
        ModalManager: { closeOnBackdropClick() {}, show: el => { el.open = true; } }, FilterList: { close() {}, menuOf: () => null }, PopoverSupport: { hide() {} },
        ToastNotifier: { showToast: (text, kind, ms, action) => toasts.push([text, action]) }, ShareLink: { share: data => { shared.push(data); data.say('Link copied'); } },
        SavedView: { ...closedSaved(), isOpen: () => starred.isOpen, hasAny: () => starred.hasAny, leave: options => { starred.left.push(options); starred.isOpen = false; } }
    });
    const { Interests: I, DiscoveryRanking: R, InterestsDialog: D } = ctx;
    ctx.FormatSelector.configure({ Performance: ['Jazz Concert', 'Recital'] });
    let filters = null, isQuery = false;
    ctx.InterestLook.init(() => app);
    ctx.OwnRow.init({ getFilters: () => filters, takeFilters: () => { filters = null; }, isQuery: () => isQuery });
    D.init(() => app, () => 'Astoria');
    const dialog = document.querySelector('#interests-dialog');
    const all = (selector, root = dialog) => root.querySelectorAll(selector), texts = (selector, root) => all(selector, root).map(el => el.textContent);
    const press = (text, root = dialog) => all('button', root).find(button => button.textContent === text).click();
    const settle = async () => { for (let i = 0; i < 3; i++) await new Promise(resolve => setImmediate(resolve)); };
    const type = async text => {
        const field = dialog.querySelector('#interest-finder');
        field.value = text;
        field.dispatch('input');
        timers.splice(0).forEach(fn => fn?.());
        await settle();
        return all('.interest-result').map(row => row.children.map(cell => cell.textContent));
    };
    const enter = async init => { const event = dialog.querySelector('#interest-finder').dispatch('keydown', { key: 'Enter', ...init }); await settle(); return event; };
    const runTimers = () => timers.splice(0).forEach(fn => fn?.());
    return { ctx, env, app, I, R, D, runTimers, document, dialog, row, save, starred, all, texts, press, type, enter, settle, toasts, shared, setFilters: value => { filters = value; ctx.OwnRow.paint(); }, setQuery: value => { isQuery = value; ctx.OwnRow.paint(); },
        // The row, with the ones that are on in brackets
        inRow: () => row.children.map(el => { const text = el.id ? '★' : el.querySelector('.own-label').textContent; return el.getAttribute('aria-pressed') === 'true' ? `[${text}]` : text; }),
        pressRow: text => row.children.find(el => el.querySelector('.own-label')?.textContent === text).click(),
        name: text => { const f = dialog.querySelector('#interest-name'); f.value = text; f.dispatch('input'); } };
}

test('a new interest starts with broad topics to press, and is called after them until it has a name', async () => {
    const t = setup(), topics = () => t.all('button').filter(button => button.hasAttribute('aria-pressed'));
    t.D.open('new');
    assert.equal(t.document.activeElement, t.dialog.querySelector('#interests-title'), 'no keyboard comes up');
    assert.deepEqual(topics().map(button => button.getAttribute('aria-pressed')), ['false', 'false'], 'Music and Art; the others are too narrow');
    assert.deepEqual([t.dialog.querySelector('.interest-show').disabled, t.dialog.querySelector('.interest-share').hidden], [true, true]);
    topics()[0].click();
    topics()[1].click();
    topics()[1].click();
    assert.deepEqual([plain(t.I.all()[0].tags), topics().map(button => button.getAttribute('aria-pressed')), t.texts('.interest-chip')], [[['Music', 'selected']], ['true', 'false'], []], 'lit where it is');
    const field = t.dialog.querySelector('#interest-name');
    assert.deepEqual([field.value, field.parentElement.dataset.text, t.dialog.getAttribute('aria-label'), t.I.all()[0].name], ['Music', 'Music', 'Music', ''], 'the title says it');
    assert.equal(t.dialog.querySelector('.interest-show').disabled, false);

    assert.deepEqual(await t.type('jazz'), [['Jazz', 'Tag'], ['Free Jazz', 'Tag'], ['Jazz Dance', 'Tag'], ['“jazz”', 'Any event with these words'],
        ['Jazz Hall', '1 Main St, Brooklyn, NY 11215'], ['Jazz Concert', 'Format'], ['Jazzville', 'Area'], ['Jazz Club', 'Kind of venue']]);
    t.all('.interest-result')[0].click();
    await t.type('jazz');
    t.press('JazzvilleArea');
    t.name('Late sets');
    await t.settle();
    assert.deepEqual(plain(t.I.all().map(({ name, tags, areas }) => [name, tags, areas])), [['Late sets', [['Music', 'selected'], ['Jazz', 'selected']], ['Jazzville']]]);
    assert.deepEqual([t.texts('.interest-group h3'), t.texts('.interest-chip')], [['Pick what you like', 'Tags', 'Area', 'You may also like'], ['Jazz', 'Jazzville']]);
    assert.equal((await t.type('jazz')).some(([label]) => label === 'Jazz'), false, 'what it has is not found again');
});

test('Enter takes the tag of that name, or the words, but not while a word is being typed', async () => {
    const t = setup();
    t.D.open('new');
    await t.type('jazz');
    for (const composing of [{ isComposing: true, keyCode: 229 }, { isComposing: false, keyCode: 229 }]) { // the second is Safari
        assert.equal((await t.enter(composing)).defaultPrevented, false);
        assert.equal(t.I.all()[0].tags.length, 0, 'nothing yet');
    }
    await t.enter();
    await t.type('jazz d');
    await t.enter();
    assert.deepEqual(plain(t.I.all()[0].tags), [['Jazz', 'selected'], ['word:jazz d', 'selected']]);
    assert.equal(t.dialog.querySelector('#interest-finder').value, '');
});

test('a chip takes its part out, and the focus goes to the next one', () => {
    const t = setup(), { id } = t.I.add({ tags: [['Jazz', 'selected'], ['word:swing', 'selected'], ['Free Jazz', 'forbidden']], formats: ['Recital'] });
    t.D.open(id);
    assert.deepEqual(t.texts('.interest-group h3'), ['Tags', 'Format', 'Never with', 'You may also like']);
    assert.equal(t.all('.interest-chip')[0].getAttribute('aria-label'), 'Remove Jazz');
    t.all('.interest-chip')[0].click();
    assert.equal(t.document.activeElement.textContent, '“swing”');
    t.document.activeElement.click();
    assert.equal(t.document.activeElement, t.dialog.querySelector('#interest-finder'));
    assert.deepEqual(plain([t.I.get(id).tags, t.I.get(id).formats]), [[['Free Jazz', 'forbidden']], ['Recital']]);
});

test('on a phone, taking out the last chip does not bring up the keyboard', () => {
    const t = setup(), { id } = t.I.add({ tags: [['Jazz', 'selected']] });
    t.env.isTouch = true;
    t.D.open(id);
    t.all('.interest-chip')[0].click();
    assert.equal(t.document.activeElement, t.dialog.querySelector('#interests-title'));
});

test('suggestions come after everything else, and one that is taken leaves them at once', async () => {
    const t = setup(), { id } = t.I.add({ tags: [['Jazz', 'selected']] }), asked = [];
    let answer;
    t.ctx.SimilarityModel = { setPreferences() {}, load: async () => true, suggest: (kind, topics, most, like) => { asked.push([...like]); return new Promise(resolve => { answer = names => resolve(names.map(label => ({ label }))); }); } };
    t.D.open(id);
    await t.settle();
    assert.equal(t.all('.interest-group').at(-1).hidden, true);
    answer(['Free Jazz', 'Music']);
    await t.settle();
    const suggested = () => t.all('.interest-group').at(-1).querySelectorAll('button').map(button => button.getAttribute('aria-label'));
    assert.deepEqual([suggested(), t.all('.interest-group').at(-1).hidden], [['Add Free Jazz', 'Add Music'], false]);
    const first = t.all('.interest-group').at(-1).querySelectorAll('button')[0];
    first.focus();
    first.click();
    assert.deepEqual([suggested(), t.document.activeElement.getAttribute('aria-label')], [['Add Music'], 'Add Music'], 'the next one has the focus');
    await t.settle();
    answer(['Art']);
    await t.settle();
    assert.deepEqual([suggested(), t.document.activeElement.getAttribute('aria-label'), asked.at(-1)], [['Add Art'], 'Add Art', ['jazz', 'free jazz']]);
});

test('it says how many coming events fit', async () => {
    const t = setup(), { id } = t.I.add({ tags: [['Jazz', 'selected']] }), said = () => t.dialog.querySelector('.interest-foot').querySelector('.interest-note').textContent;
    t.D.open(id);
    await t.settle();
    assert.equal(said(), '1 coming event fits');
    t.I.update(id, { areas: ['Eastside'] });
    await t.settle();
    assert.equal(said(), 'No coming event fits all of this yet.');
});

test('sharing says how it went inside the dialog; deleting closes it and can be undone', () => {
    const t = setup(), { id } = t.I.add({ name: 'Late sets', tags: [['Jazz', 'selected']] }), status = t.dialog.querySelector('#interests-status');
    t.D.open(id);
    t.press('Share');
    assert.deepEqual([t.shared[0].title, t.shared[0].url, status.textContent], ['Late sets', t.I.linkTo(t.I.get(id)), 'Link copied']);
    t.press('Delete');
    assert.deepEqual([t.I.all().length, t.dialog.open, t.toasts[0][0], t.row.hidden], [0, false, 'Deleted “Late sets”', true]);
    t.toasts[0][1].run();
    assert.deepEqual([t.inRow(), t.row.hidden], [['[Everything]', '★', 'Late sets', '+'], false]);
});

test('one with nothing in it is gone when its page closes, and so is a new one that was left as it began', () => {
    const t = setup(), { id } = t.I.add({ name: 'Late sets', tags: [['Jazz', 'selected']] });
    t.D.open('new');
    t.dialog.close();
    assert.deepEqual([t.I.all().length, t.toasts.length], [1, 0]);
    t.setFilters({ tags: [['Art', 'selected']], formats: [], areas: [] });
    t.pressRow('+');
    assert.deepEqual([t.texts('.interest-chip'), t.all('button').some(button => button.hasAttribute('aria-pressed'))], [['Art'], false], 'begins with the filters');
    t.dialog.close();
    assert.equal(t.I.all().length, 1);
    t.pressRow('+');
    t.name('Seen');
    t.dialog.close();
    assert.deepEqual(plain(t.I.all()).map(({ name }) => name), ['Late sets', 'Seen'], 'it was given a name');
    t.D.open(id);
    t.all('.interest-chip')[0].click();
    t.dialog.close();
    assert.deepEqual([plain(t.I.all()).map(({ name }) => name), t.toasts[0][0]], [['Seen'], '“Late sets” is gone: nothing was in it']);
});

test('My places are listed with what is on there next, and searching adds one', async () => {
    const t = setup(), coming = [], opened = [];
    Object.assign(t.ctx, {
        Schedule: { isMultiDay: () => false, next: event => ({ start: new Date(event.at) }) }, EventTimes: { words: event => ({ lead: event.when, text: event.when, isLive: event.isLive }) },
        DataLoader: { missingParts: () => null }, MarkerController: { flyToLocationAndOpenPopup: (...where) => opened.push(where) }
    });
    t.ctx.SavedView.upcoming = event => event.isOver ? null : event;
    Object.assign(t.app.locationsByLatLng, { '40,-74': { id: 7, name: 'Jazz Hall' } });
    t.app.allEvents = [{ id: 1, locationKey: '40,-74', at: 9, when: 'Saturday, Jan 3, 8pm' }, { id: 2, locationKey: '40,-74', at: 5, when: '7pm' }, { id: 3, locationKey: '40,-74', isOver: true }, { id: 4, locationKey: '41,-74', at: 1 }];
    t.I.follow({ id: 7, name: 'Jazz Hall' });
    t.I.follow({ id: 9, name: 'Attic' });
    t.D.open(t.I.PLACES);
    const rows = () => t.all('.place-row').map(row => row.querySelector('.place-row-text').children.map(el => el.textContent));
    assert.deepEqual(rows(), [['Attic', 'No upcoming events'], ['Jazz Hall', '2 events · Next: Today, 7pm · Astoria']]);
    assert.deepEqual([t.dialog.querySelector('#interests-title').textContent, t.dialog.querySelector('#interest-name'), t.all('button').some(button => button.textContent === 'Delete')], ['My places', null, false]);
    assert.deepEqual(await t.type('jazz'), [], 'only places, without the one that is there and the ones that are areas or have no number');
    t.app.rawLocations.push({ id: 10, name: 'Jazz Cellar' });
    await t.type('jazz');
    t.all('.interest-result')[0].click();
    assert.deepEqual(rows().map(([name]) => name), ['Jazz Cellar', 'Attic', 'Jazz Hall'], 'what was just added is in view, below the field');
    t.all('.place-row-remove')[0].click();
    assert.deepEqual([rows().length, t.document.activeElement.title], [2, 'Stop following Attic'], 'the focus goes to the next one');
    t.all('.place-row').at(-1).querySelector('.place-row-open').click();
    assert.deepEqual([t.dialog.open, opened], [false, [[40, -74, null]]]);
    assert.deepEqual(t.inRow(), ['[Everything]', '★', 'My places', '+']);
});

test('filters are saved on top of places only where one interest can say it', () => {
    const t = setup(), club = t.I.add({ name: 'Club', places: [[7, 'Jazz Hall']] }), content = more => ({ tags: [], formats: [], areas: [], ...more });
    t.I.setSelection([club.id]);
    const canSave = () => t.ctx.OwnRow.canSave();
    t.setFilters(content({ formats: ['Recital'] }));
    assert.equal(canSave(), true, 'the recitals there');
    t.setFilters(content({ tags: [['Jazz', 'selected']] }));
    assert.equal(canSave(), false, 'jazz there would become jazz, or anything there');
    t.setFilters(content({ areas: ['Eastside'] }));
    assert.equal(canSave(), false);
});

test('what is of no interest is found among tags, words, places and events', async () => {
    const t = setup();
    t.D.open('disliked');
    assert.deepEqual((await t.type('jazz')).map(([, hint]) => hint), ['Tag', 'Tag', 'Tag', 'Kind of venue', 'Any event with these words', '1 Main St, Brooklyn, NY 11215', 'Place', 'Place', 'Main Hall']);
    t.all('.interest-result').at(-1).click();
    await t.type('jazz');
    await t.enter();
    assert.deepEqual(plain(t.R.entries()).map(({ type, id, stance }) => [type, id, stance]), [['event', '3', -1], ['tag', 'jazz', -1]]);
    assert.deepEqual(t.texts('.interest-chip'), ['Jazz Brunch', 'Jazz']);
    t.all('.interest-chip')[0].click();
    assert.deepEqual(t.R.entries().length, 1);
});


test('the row is there once something is saved, and one press shows just that', () => {
    const t = setup();
    t.ctx.OwnRow.paint();
    assert.equal(t.row.hidden, true);
    t.starred.hasAny = true;
    t.ctx.OwnRow.paint();
    assert.deepEqual([t.row.hidden, t.inRow()], [false, ['[Everything]', '★', '+']]);
    const a = t.I.add({ name: 'A', tags: [['Jazz', 'selected']] });
    assert.deepEqual(t.inRow(), ['[Everything]', '★', 'A', '+'], 'one alone is all there is');
    const b = t.I.add({ name: 'B', tags: [['Art', 'selected']] });
    t.pressRow('A');
    assert.deepEqual([t.inRow(), plain(t.I.selection())], [['Everything', '★', 'All mine', '[A]', 'B', '+'], [a.id]]);
    t.pressRow('B');
    assert.deepEqual(plain(t.I.selection()), [b.id], 'instead of the other');
    t.pressRow('All mine');
    assert.deepEqual(t.inRow(), ['Everything', '★', '[All mine]', 'A', 'B', '+']);
    t.pressRow('A');
    assert.deepEqual([plain(t.I.selection()), t.dialog.open], [[a.id], undefined], 'only this one now');
    t.pressRow('A');
    assert.deepEqual([t.dialog.open, t.dialog.querySelector('#interest-name').value], [true, 'A'], 'its page, the second time');
});

test('a button of the row takes the place of the filters, the search and the saved events', () => {
    const t = setup(), a = t.I.add({ name: 'A', tags: [['Jazz', 'selected']] });
    t.setFilters({ tags: [], formats: ['Recital'], areas: [] });
    assert.deepEqual(t.inRow(), ['Everything', '★', 'A', '+'], 'a filter is not everything');
    t.pressRow('A');
    assert.deepEqual(t.inRow(), ['Everything', '★', '[A]', '+']);
    t.starred.isOpen = true;
    t.ctx.OwnRow.paint();
    assert.deepEqual(t.inRow(), ['Everything', '★', 'A', '+'], 'what they lie over is not what is seen');
    t.pressRow('A');
    assert.deepEqual([t.dialog.open, t.inRow(), plain(t.starred.left.at(-1))], [undefined, ['Everything', '★', '[A]', '+'], { isBack: true }]);
    t.setQuery(true);
    assert.deepEqual(t.inRow(), ['Everything', '★', 'A', '+']);
    assert.equal(a.name, 'A');
});

test('Save keeps the filters that are on, under a name that says what they are', () => {
    const t = setup();
    assert.equal(t.ctx.OwnRow.canSave(), false, 'nothing is on');
    t.setFilters({ tags: [['Jazz', 'selected']], formats: ['Recital'], areas: [] });
    assert.equal(t.ctx.OwnRow.canSave(), true);
    t.save.click();
    const { id } = t.I.all()[0];
    assert.deepEqual([t.dialog.open, plain(t.I.selection()), plain(t.I.get(id).formats), t.toasts[0][0]], [undefined, [id], ['Recital'], 'Saved as “Jazz Recitals”']);
    assert.deepEqual(t.inRow(), ['Everything', '★', '[Jazz Recitals]', '+'], 'the filters are off, it is on');
    t.toasts[0][1].run();
    assert.equal(t.document.activeElement, t.dialog.querySelector('#interest-name'));
    t.dialog.close();
    // With one on, only what narrows it in another way can go into the same interest
    t.setFilters({ tags: [], formats: ['Jazz Concert'], areas: [] });
    assert.equal(t.ctx.OwnRow.canSave(), false);
    t.setFilters({ tags: [], formats: [], areas: ['Eastside'] });
    t.save.click();
    assert.deepEqual(t.inRow(), ['Everything', '★', 'All mine', 'Jazz Recitals', '[Jazz Recitals in Eastside]', '+']);
    t.pressRow('All mine');
    t.setFilters({ tags: [], formats: [], areas: ['Jazzville'] });
    assert.equal(t.ctx.OwnRow.canSave(), false, 'one of several, and there: that is no single interest');
});

test('what was shared is in the row, can be looked at, and can be kept', () => {
    const t = setup();
    t.I.start(['Zines~tags:Jazz'], false);
    t.ctx.OwnRow.paint();
    assert.deepEqual(t.inRow(), ['Everything', '★', '[Zines]', 'Keep', '+']);
    t.pressRow('Zines');
    assert.deepEqual([t.texts('.interest-chip'), t.all('input').length, t.all('button').some(button => button.textContent === 'Delete')], [['Jazz'], 0, false]);
    t.dialog.close();
    t.pressRow('Keep');
    assert.deepEqual([t.inRow(), t.I.all().length], [['Everything', '★', '[Zines]', '+'], 1]);
});

test('the title is the field for the name', () => {
    const t = setup(), field = () => t.dialog.querySelector('#interest-name'), { id } = t.I.add({ tags: [['Jazz', 'selected']] });
    t.D.open(id);
    assert.ok(t.dialog.querySelector('#interests-title').contains(field()), 'and there is no other one');
    assert.deepEqual([t.all('textarea').length, field().value, field().placeholder], [1, 'Jazz', 'Jazz']);
    field().focus();
    t.name('  Late\nsets  ');
    assert.deepEqual([t.I.get(id).name, field().parentElement.dataset.text, t.dialog.getAttribute('aria-label')], ['Late sets', ' Late sets ', 'Late sets']);
    t.name('');
    assert.deepEqual([t.I.get(id).name, field().value, field().placeholder], ['', '', 'Jazz'], 'an empty one says what it will be called, and does not fill itself');
    const event = field().dispatch('keydown', { key: 'Enter' });
    field().dispatch('blur');
    assert.deepEqual([event.defaultPrevented, t.document.activeElement === field(), field().value], [true, false, 'Jazz'], 'Enter is done');
    t.name('Jazz');
    t.I.update(id, { tags: [['Art', 'selected']] });
    assert.deepEqual([t.I.get(id).name, field().value], ['', 'Art'], 'the name it has by itself is not kept as one');
});

test('an interest has a color and an icon of its own, and until then the usual color and the icon of what is in it', async () => {
    const t = setup(), { id } = t.I.add({ name: 'Nights', tags: [['word:brass', 'selected'], ['Jazz', 'selected']], places: [[7, 'Jazz Hall']] });
    const tile = () => t.dialog.querySelector('.interest-tile'), icon = el => el.children[0].icon, look = () => t.dialog.querySelector('#interest-look');
    const swatch = name => t.all('.interest-swatch').find(el => el.title === name), choices = () => t.all('.interest-icon');
    const pressed = list => list.filter(el => el.getAttribute('aria-pressed') === 'true').map(el => el.title);
    const find = async text => { const field = t.dialog.querySelector('#interest-icon-finder'); field.value = text; field.dispatch('input'); t.runTimers(); await t.settle(); return choices().map(el => el.title); };
    t.D.open(id);
    assert.deepEqual([icon(tile()), tile().style['--own'], look().hidden, tile().getAttribute('aria-expanded')], ['noto-sax', 'var(--paper-other)', true, 'false']);
    tile().click();
    await t.settle();
    assert.deepEqual([look().hidden, t.all('.interest-swatch').length, pressed(t.all('.interest-swatch')), pressed(choices())], [false, 12, ['Sand'], ['Saxophone']], 'what it has is lit');

    swatch('Pink').click();
    assert.deepEqual([t.I.get(id).color, tile().style['--own'], pressed(t.all('.interest-swatch'))], ['pink', 'var(--paper-social)', ['Pink']]);
    assert.deepEqual([await find('pizz'), await find('doily'), await find('🍕'), await find('xyz')], [['Slice of pizza'], ['Lace'], ['Slice of pizza'], []], 'by any of its names, or the emoji; not what is not there');
    assert.equal(look().querySelector('.interest-note').hidden, false);
    await find('pizza');
    choices()[0].click();
    assert.deepEqual([t.I.get(id).icon, icon(tile()), pressed(choices())], ['noto-pizza', 'noto-pizza', ['Slice of pizza']]);

    // The row has both
    const inRow = t.row.children.find(el => el.querySelector('.own-label')?.textContent === 'Nights');
    assert.deepEqual([icon(inRow), inRow.style['--own']], ['noto-pizza', 'var(--paper-social)']);
    t.I.setSelection([id]);
    assert.equal(t.document.documentElement.style['--own'], 'var(--paper-social)', 'for what the list and the cards say it matched');

    // Escape folds it before it closes the page
    let isStopped = false;
    t.dialog.dispatch('cancel', { preventDefault() { isStopped = true; } });
    assert.deepEqual([look().hidden, isStopped, t.dialog.open], [true, true, true]);
    tile().click();
    await find('');
    choices().find(el => el.title === 'Saxophone').click();
    swatch('Sand').click();
    assert.deepEqual([t.I.get(id).icon, t.I.get(id).color], ['', ''], 'back to what it has by itself, which follows what is in it');
    t.I.update(id, { tags: [] });
    assert.equal(icon(tile()), 'noto-pin', 'the place, as it is an area pin or has none');
});

test('places have their icons in an interest, also when those load later', () => {
    const t = setup(), { id } = t.I.add({ name: 'A', places: [[7, 'Jazz Hall'], [99, 'Attic']] }), icons = () => t.all('.interest-chip').map(chip => [chip.textContent, chip.children[0].icon]);
    t.D.open(id);
    assert.deepEqual(icons(), [['Jazz Hall', 'noto-pin'], ['Attic', 'noto-pin']]);
    t.app.rawLocations.push({ id: 99, name: 'Attic', emoji: '🎷' });
    t.document.dispatch('fomo:interests-changed', { detail: {} });
    assert.deepEqual(icons()[1], ['Attic', 'noto-sax']);
});

test('without the names of the icons, those of the tags find them', async () => {
    const t = setup(), { id } = t.I.add({ name: 'A', tags: [['Jazz', 'selected']] });
    t.env.hasNames = false;
    t.D.open(id);
    t.dialog.querySelector('.interest-tile').click();
    await t.settle();
    assert.deepEqual([plain(t.ctx.InterestLook.find('jaz')), plain(t.ctx.InterestLook.find('pizza'))], [['noto-sax'], []]);
});

test('a guest shows its color and icon, and My places can have both', () => {
    const t = setup();
    t.I.start(['Zines~tags:Jazz~color:lime~icon:craft-lace'], false);
    t.D.open(t.I.guests()[0].id);
    const tile = () => t.dialog.querySelector('.interest-tile');
    assert.deepEqual([tile().tagName.toLowerCase(), tile().children[0].icon, tile().style['--own'], t.dialog.querySelector('#interest-look')], ['span', 'craft-lace', 'var(--paper-lime)', null]);
    t.dialog.close();
    t.I.follow({ id: 7, name: 'Jazz Hall' });
    t.ctx.DataLoader = { missingParts: () => null };
    t.D.open(t.I.PLACES);
    assert.deepEqual([t.all('.interest-tile').length, tile().children[0].icon], [1, 'noto-pin']);
    tile().click();
    t.all('.interest-swatch').find(el => el.title === 'Teal').click();
    assert.equal(t.document.documentElement.style['--my-places'], 'var(--paper-teal)', 'for the Follow button');
});
