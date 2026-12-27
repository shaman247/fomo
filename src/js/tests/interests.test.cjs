// Interests: what fits them, which are on, what is kept, and their links.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./helpers/uiHarness.cjs');

const KEY = 'fomo.interestSets.v1:test', OLD_KEY = 'fomo.interests.v1:test';
const plain = value => JSON.parse(JSON.stringify(value));
const AREAS = { 'Old Town': ['Old Town'], Eastside: ['Eastside', 'Old Town'], Westside: ['Westside'] }; // each with those it is in

/** @param {Object} [saved] - What the browser holds, by key. A second call with the same store is a reload. */
function setup(saved = {}, { isFull = false, about = null } = {}) {
    const store = saved instanceof Map ? saved : new Map(Object.entries(saved).map(([key, value]) => [key, JSON.stringify(value)]));
    const told = [], heard = {};
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['data/discoveryRanking.js', 'DiscoveryRanking'], ['ui/headlineText.js', 'HeadlineText'], ['data/interests.js', 'Interests']], {
        __CITY__: { conditionTags: ['Free', 'Age', 'Virtual'] },
        ...(about && { SimilarityModel: { about, revision: () => 0, setPreferences() {}, score: () => 0 } }),
        document: { addEventListener() {}, dispatchEvent: event => told.push(event) }, location: { host: 'test' }, URLSearchParams,
        window: { addEventListener: (type, fn) => { (heard[type] ||= []).push(fn); }, location: { origin: 'https://events.example', pathname: '/' } },
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => { if (isFull) throw new Error('full'); store.set(key, value); } },
        CustomEvent: class { constructor(type, { detail } = {}) { Object.assign(this, { type, detail }); } },
        FormatSelector: { formatOf: type => type || 'Other', displayName: name => name },
        NeighborhoodSelector: { areasOf: tags => new Set(tags.flatMap(tag => AREAS[tag] || [])) }
    });
    const { Interests: I, DiscoveryRanking: R } = ctx;
    ctx.Utils.configureTagKinds({ Swing: ['Dance'], 'Bebop': ['Jazz'], '21+': ['Age'], Seniors: ['Age'], 'Online Course': ['Virtual', 'Education'] });
    I.migrateTags({});
    // Arrays made in the app's context compare as plain ones
    I.on = () => plain(I.selection());
    return { I, R, store, stored: () => JSON.parse(store.get(KEY) || 'null'), heard,
        said: () => plain(told.splice(0).filter(event => event.type === 'fomo:interests-changed').map(event => event.detail)) };
}
const add = (I, tags, more = {}) => I.add({ tags: tags.map(tag => Array.isArray(tag) ? tag : [tag, 'selected']), ...more });
const event = (id, tags, more = {}) => ({ id, name: `Event ${id}`, tags, ...more });
const fitting = (I, interest, events, place) => events.filter(e => I.fits(interest, e, place)).map(e => e.id);

test('an event needs one of the tags or words, and one of each other kind', () => {
    const { I } = setup();
    const events = [event(1, ['Swing']), event(2, ['Jazz'], { name: 'Square Dance Social' }), event(3, ['Jazz']), event(4, [], { description: 'We square danced' }), event(5, [], { description: 'Three square dances!' })];
    assert.deepEqual(fitting(I, add(I, ['Swing', 'word:Square  dance']), events), [1, 2, 5], 'words count whole, or with an s');
    const inPlace = add(I, ['Swing', 'Jazz'], { areas: ['Old Town'], formats: ['Concert'] });
    assert.equal(I.fits(inPlace, event(1, ['Swing', 'Eastside'], { event_type: 'Concert' })), true, 'an area holds the ones in it');
    assert.equal(I.fits(inPlace, event(1, ['Swing', 'Westside'], { event_type: 'Concert' })), false);
    assert.equal(I.fits(inPlace, event(1, ['Swing', 'Eastside'], { event_type: 'Class' })), false);
    assert.equal(I.fits(inPlace, event(1, ['Swing'], { event_type: 'Concert' }), { tags: ['Eastside'] }), true, 'the area of the place');
    const atVenue = add(I, ['Jazz', 'venue:Library']);
    assert.deepEqual([I.fits(atVenue, event(1, ['Jazz'])), I.fits(atVenue, event(1, ['Jazz']), { tags: ['venue:Library'] })], [false, true]);
});

test('what is required goes with one of the others, and what is never wanted leaves out', () => {
    const { I } = setup();
    const strict = add(I, ['Film', ['word:outdoor', 'required'], ['Horror', 'forbidden']]);
    assert.equal(I.fits(strict, event(1, ['Film'], { name: 'Outdoor film' })), true);
    assert.equal(I.fits(strict, event(1, ['Jazz'], { name: 'Outdoor jazz' })), false, 'one of these, always with that');
    assert.equal(I.fits(strict, event(1, ['Film'])), false);
    assert.equal(I.fits(add(I, ['Film', ['Free', 'required']]), event(1, ['Free'])), false, 'also when that is a tag');
    assert.equal(I.fits(strict, event(1, ['Film', 'Horror'], { name: 'Outdoor film' })), false);
    const never = add(I, [['word:bar crawl', 'forbidden']]);
    assert.deepEqual(fitting(I, never, [event(1, []), event(2, [], { name: 'Big Bar Crawl' })]), [1]);
});

test('words are looked for again in a description that loaded later', () => {
    const { I } = setup(), interest = add(I, ['word:swing']);
    I.setSelection([interest.id]);
    assert.equal(I.looksForWords(), true);
    assert.equal(I.fits(interest, event(1, [])), false);
    assert.equal(I.fits(interest, event(1, [], { description: 'Swing all night' })), true);
});

test('of the interests that are on, an event fits one; with none on, everything fits', () => {
    const { I, said } = setup(), a = add(I, ['Jazz']), b = add(I, ['Film']), events = [event(1, ['Jazz']), event(2, ['Film']), event(3, ['Food'])];
    said();
    const shown = () => I.filter(events, () => null).map(e => e.id);
    assert.deepEqual([shown(), I.isAll()], [[1, 2, 3], false]);
    I.setSelection([b.id]);
    assert.deepEqual([shown(), I.isAll()], [[2], false]);
    I.setSelection([b.id, a.id]);
    assert.deepEqual([shown(), I.on(), I.isAll()], [[1, 2], [a.id, b.id], true], 'in the order of the row');
    assert.deepEqual(said(), [{ isView: true, isChoice: true }, { isView: true, isChoice: true }]);
    I.setSelection(null, { isQuiet: true });
    assert.deepEqual([shown(), said()], [[1, 2, 3], []]);
    I.setSelection(['nobody', a.id]);
    assert.deepEqual(I.on(), [a.id]);
});

test('an interest that is on says when other events fit it, and is off once it is empty', () => {
    const { I, said } = setup(), a = add(I, ['Jazz']);
    I.setSelection([a.id]);
    said();
    I.update(a.id, { name: 'Evenings out' });
    I.update(a.id, { tags: [['Jazz', 'selected'], ['Blues', 'selected']] });
    I.update(a.id, { tags: [] });
    assert.deepEqual(said().map(({ isView }) => isView), [false, true, true]);
    assert.equal(I.on(), null);
    I.setSelection([a.id]);
    assert.equal(I.on(), null, 'nothing cannot be on');
});

test('they are kept, and the map opens with what was on last, unless its address asks for something', () => {
    const first = setup(), a = add(first.I, ['Jazz'], { name: 'Jazz nights' }), b = add(first.I, ['Film']);
    first.I.setSelection([a.id]);

    const { I, store } = setup(first.store);
    assert.deepEqual(plain(I.all()).map(({ name, tags }) => [name, tags]), [['Jazz nights', [['Jazz', 'selected']]], ['', [['Film', 'selected']]]]);
    I.start([], false);
    assert.equal(I.on(), null, 'a link to something else');
    I.start([], true);
    assert.deepEqual(I.on(), [a.id], 'and it changed nothing');
    I.setSelection(null, { isQuiet: true });
    I.start([], true);
    assert.equal(I.on(), null, 'everything can be what was on last, too');

    // All of them: also those made later
    I.setSelection([a.id, b.id]);
    const c = add(I, ['Food']);
    assert.deepEqual([I.on(), I.isAll()], [[a.id, b.id], false], 'not yet, it was only begun');
    I.setSelection([a.id, b.id, c.id]);
    const later = setup(store).I;
    later.start([], true);
    assert.deepEqual([later.on(), later.isAll()], [[a.id, b.id, c.id], true]);
    later.remove(b.id);
    assert.equal(later.isAll(), true);
});

test('what came with a link is not what the map opens with, until it is kept', () => {
    const { I, store } = setup(), a = add(I, ['Jazz']);
    I.setSelection([a.id]);
    I.start(['Zines~tags:Zines'], false);
    const [guest] = I.guests(), opens = () => { const { I: next } = setup(new Map(store)); next.start([], true); return next.on(); };
    I.setSelection([guest.id]);
    assert.deepEqual(opens(), [a.id]);
    const kept = I.keep(guest.id);
    assert.deepEqual([I.on(), opens()], [[kept.id], [kept.id]]);
});

test('deleting can be undone, with its place in the row and all', () => {
    const { I, store } = setup(), a = add(I, ['Jazz']), b = add(I, ['Film']), c = add(I, ['Food']);
    I.setSelection([b.id]);
    const undo = I.remove(b.id);
    assert.deepEqual([I.all().length, I.on()], [2, null]);
    undo();
    assert.deepEqual([plain(I.all()).map(({ id }) => id), I.on()], [[a.id, b.id, c.id], [b.id]]);
    const { I: next } = setup(store);
    next.start([], true);
    assert.deepEqual(next.on(), [b.id], 'and opens with it again');
});

test('one with nothing in it goes, and says the name it was given', () => {
    const { I, stored, store } = setup();
    I.add();
    I.add({ name: 'Later' });
    const { id } = add(I, ['Jazz']);
    assert.equal(setup(new Map(store)).I.all().length, 1, 'nor is it there the next time, had the page been closed over it');
    assert.deepEqual(plain(I.dropEmpty()), ['Later']);
    assert.deepEqual(stored().interests.map(interest => interest.id), [id]);
    assert.deepEqual(plain(I.dropEmpty()), []);
});

test('without a name it goes by what is in it', () => {
    const { I } = setup();
    const nameOf = (tags, more) => I.nameOf({ name: '', formats: [], areas: [], tags: tags.map(tag => [tag, 'selected']), ...more });
    assert.equal(nameOf(['Swing']), 'Swing');
    assert.equal(nameOf(['Swing', 'word:square dance']), 'Swing & “square dance”');
    assert.equal(nameOf(['Swing', 'Film / Video'], { areas: ['Eastside'] }), 'Swing & Film in Eastside');
    assert.equal(nameOf(['Swing', 'Film', 'Jazz']), 'Swing, Film & More');
    assert.deepEqual([nameOf(['Food', 'Free']), nameOf(['Free']), nameOf(['Seniors', 'Swing'], { formats: ['Class'] }), nameOf(['Film', 'venue:Library']), nameOf([], { areas: ['Eastside'] })],
        ['Free Food', 'Free', 'Swing Classes for Seniors', 'Film at Libraries', 'Eastside'], 'conditions stand beside what they narrow');
    assert.equal(nameOf([], { formats: ['Concert', 'Party'] }), 'Concerts & Parties', 'in the words of the headline');
    assert.equal(nameOf([]), 'New interest');
    const a = add(I, ['Jazz']), b = add(I, ['Film'], { name: 'Movies' }), c = add(I, ['Food']);
    const label = (...interests) => { I.setSelection(interests.map(({ id }) => id)); return I.label(); };
    assert.deepEqual([label(), label(a), label(a, b), label(a, b, c)], ['', 'Jazz', 'Jazz & Movies', 'My Interests']);
});

test('a link holds the whole interest, and whoever opens it has it as a guest until they keep it', () => {
    const { I } = setup();
    const own = I.add({ name: 'Zines, prints ~ 100% paper', tags: [['Zines', 'selected'], ['word:risograph', 'selected'], ['Arts, Crafts', 'required'], ['Virtual', 'forbidden']], formats: ['Class'], areas: ['Old Town'] });
    const url = new URL(I.linkTo(own));
    assert.equal(url.href.startsWith('https://events.example/?interest='), true);
    assert.deepEqual([...url.searchParams.keys()], ['interest'], 'no place, no date, nothing about the sender');

    const other = setup(), linked = url.searchParams.getAll('interest');
    other.I.start(linked, false);
    const [guest] = other.I.guests();
    assert.deepEqual({ ...plain(guest), id: 0 }, { ...plain(own), id: 0, tags: [['Zines', 'selected'], ['word:risograph', 'selected'], ['Arts, Crafts', 'required'], ['Virtual', 'forbidden']] });
    assert.deepEqual([other.I.on(), other.I.all().length, other.stored()], [[guest.id], 0, null], 'on, and not kept');
    const kept = other.I.keep(guest.id);
    assert.deepEqual([other.I.guests().length, other.I.on(), other.stored().interests.length], [0, [kept.id], 1]);
    other.I.setSelection(null);
    other.I.setSelection([guest.id], { isQuiet: true });
    assert.deepEqual(other.I.on(), [kept.id], 'the browser goes back to what is no guest now');

    other.I.start(linked, false);
    assert.deepEqual([other.I.guests().length, other.I.on()], [0, [kept.id]], 'one has it already');
});

test('its color and icon stay with it, also in a link, and are no reason to take two for different', () => {
    const { I, stored } = setup();
    const own = I.add({ name: 'Dance nights', tags: [['Salsa', 'selected']], color: 'pink', icon: 'dance-partner' });
    I.update(own.id, { tags: [['Swing', 'selected']] });
    assert.deepEqual([stored().interests[0].color, stored().interests[0].icon], ['pink', 'dance-partner']);
    const linked = [new URL(I.linkTo(I.get(own.id))).searchParams.get('interest')];
    assert.equal(linked[0], 'Dance nights~tags:Swing~color:pink~icon:dance-partner');
    I.update(own.id, { color: '' });
    I.start(linked, false);
    assert.deepEqual([I.guests().length, I.on()], [0, [own.id]], 'one has it already, in another color');

    const other = setup().I;
    other.start(linked, false);
    const kept = other.keep(other.guests()[0].id);
    assert.deepEqual([kept.color, kept.icon], ['pink', 'dance-partner']);
    other.start(['x~tags:Jazz~color:url(evil)~icon:../../a.svg'], false);
    assert.deepEqual([other.guests()[0].color, other.guests()[0].icon], ['', '']);

    I.follow({ id: 7, name: 'Jazz Hall' });
    I.update(I.PLACES, { color: 'teal', icon: 'noto-2764' });
    I.follow({ id: 8, name: 'Attic' });
    assert.deepEqual([I.get(I.PLACES).places.length, I.get(I.PLACES).color, I.get(I.PLACES).icon], [2, 'teal', 'noto-2764'], 'following a place leaves them alone');
});

test('a link with nonsense in it opens the map', () => {
    const { I } = setup();
    I.start(['', '~', 'Name only', 'x~tags:', '%E0%A4%A~tags:%E0,Jazz', `${'n'.repeat(500)}~areas:${'a,'.repeat(5000)}`], false);
    assert.deepEqual(plain(I.guests()).map(({ name, tags, areas }) => [name.length, tags, areas.length]), [[8, [['%E0', 'selected'], ['Jazz', 'selected']], 0]]);
    I.start(Array.from({ length: 30 }, (_, i) => `n~tags:${'t'.repeat(300)}${i},T${i}`), false);
    assert.equal(I.guests().length, 5);
    assert.equal(I.guests()[0].tags.every(([tag]) => tag.length <= 100), true);
});

test('tags and words that were liked before become an interest, once', () => {
    const liked = [{ type: 'tag', id: 'jazz', label: 'Jazz', stance: 1 }, { type: 'term', id: 'contra dance', label: 'Contra dance', stance: 1 }];
    const rest = [{ type: 'tag', id: 'golf', label: 'Golf', stance: -1 }, { type: 'event', id: '5', label: 'New', stance: 1 }];
    const { I, R, store } = setup({ [OLD_KEY]: [...liked, ...rest] });
    assert.deepEqual(plain(I.all()).map(({ name, tags }) => [name, tags]), [['What I like', [['Jazz', 'selected'], ['word:contra dance', 'selected']]]]);
    assert.deepEqual(JSON.parse(store.get(OLD_KEY)), rest);
    assert.deepEqual([I.on(), R.stance('tag', 'Jazz'), R.stance('term', 'contra dance')], [null, 1, 1], 'nothing is left out, and they still come first');
    I.remove(I.all()[0].id);
    assert.equal(R.stance('tag', 'Jazz'), 0);
    assert.equal(setup(store).I.all().length, 0);

    const noRoom = setup({ [OLD_KEY]: liked }, { isFull: true });
    assert.deepEqual([noRoom.I.canPersist(), noRoom.I.all().length, JSON.parse(noRoom.store.get(OLD_KEY)).length], [false, 1, 2], 'nothing is lost where nothing can be saved');
});

test('events with what is in an interest come first; what is of no interest stays last', () => {
    const { I, R } = setup();
    R.set('tag', 'golf', 'Golf', -1);
    const a = add(I, ['Jazz', 'Golf', ['Loud', 'forbidden']]);
    assert.deepEqual(['Jazz', 'Golf', 'Loud'].map(tag => R.stance('tag', tag)), [1, -1, 0]);
    assert.equal(R.entries().length, 1, 'they are not kept twice');
    I.remove(a.id);
    assert.equal(R.stance('tag', 'Jazz'), 0);
});

test('a tag that has a new name now is found under it', () => {
    const first = setup();
    add(first.I, ['Movies']);
    const { I, stored } = setup(first.store);
    I.migrateTags({ Movies: 'Film' });
    assert.deepEqual([plain(I.all()[0].tags), stored().interests[0].tags], [[['Film', 'selected']], [['Film', 'selected']]]);
    I.start(['Old link~tags:Movies'], false);
    assert.deepEqual(plain(I.guests()[0].tags), [['Film', 'selected']]);
});

test('another tab brings its changes', () => {
    const { I, store, heard, said } = setup(), a = add(I, ['Jazz']);
    I.setSelection([a.id]);
    said();
    store.set(KEY, JSON.stringify({ interests: [], start: [] }));
    heard.storage.forEach(fn => fn({ key: KEY }));
    assert.deepEqual([I.all().length, I.on(), said()], [0, null, [{ isView: true, isChoice: false }]]);
});

test('what another tab has on stays there', () => {
    const { I, stored, store, heard, said } = setup(), a = add(I, ['Jazz']), b = add(I, ['Film']);
    I.setSelection([a.id]);
    said();
    store.set(KEY, JSON.stringify({ ...stored(), start: [b.id] }));
    heard.storage.forEach(fn => fn({ key: KEY }));
    assert.deepEqual([I.on(), said()], [[a.id], []]);
});

test('a condition narrows the topics, and food that is not marked free only comes close', () => {
    const { I } = setup(), both = add(I, ['Free', 'Food']);
    const events = [event(1, ['Free', 'Food']), event(2, ['Food']), event(3, ['Free']), event(4, ['Jazz'])];
    const shown = () => I.filter(events, () => undefined).map(({ id }) => id);
    I.setSelection([both.id]);
    assert.deepEqual([plain(shown()), plain(I.close().events.map(({ id }) => id)), I.close().reason(1), I.close().reason(3)], [[1], [2], 'is not marked “Free”', 'are not marked “Free”']);
    I.showClose(true);
    assert.deepEqual([shown(), I.close().isShown], [[1, 2], true]);
    assert.equal(I.fitOf(events[0]).score > I.fitOf(events[1]).score * 2, true, 'and they come last');
    assert.deepEqual(events.slice(0, 2).map(e => I.isBest(e)), [true, false], 'below the ones that are free');
    I.setSelection(null);
    I.setSelection([both.id]);
    assert.deepEqual(shown(), [1], 'left out again the next time');
    // Conditions of one kind are alternatives, of two kinds they narrow each other
    const ages = add(I, ['21+', 'Seniors', 'Free', 'Dance']);
    assert.deepEqual(fitting(I, ages, [event(1, ['21+', 'Free', 'Dance']), event(2, ['Seniors', 'Free', 'Dance']), event(3, ['21+', 'Dance'])]), [1, 2]);
    assert.deepEqual(fitting(I, add(I, ['Online Course', 'Dance']), [event(1, ['Dance'])]), [1], 'what is also below a topic is one');
});

test('what is only free does not crowd out the interests that say what', () => {
    const { I } = setup(), free = add(I, ['Free']), food = add(I, ['Food']);
    const events = [event(1, ['Free', 'Food']), event(2, ['Food']), event(3, ['Free'])], shown = () => I.filter(events, () => undefined).map(({ id }) => id);
    I.setSelection([free.id]);
    assert.deepEqual([shown(), I.close().events.length], [[1, 3], 0], 'alone it is what one wants');
    I.setSelection([free.id, food.id]);
    assert.deepEqual([plain(shown()), plain(I.close().events.map(({ id }) => id)), I.close().reason(2)], [[1, 2], [3], 'fit only “Free”']);
    assert.deepEqual(events.map(e => I.isBest(e)), [true, false, false]);
    assert.deepEqual(events.map(e => I.whyOf(e)), ['Free · Food', 'Food', 'Free']);
    assert.equal(I.fitOf(events[0]).score > I.fitOf(events[1]).score, true);
});

test('events that have more of what is wanted, or are more about it, come first', () => {
    const { I, R } = setup({}, { about: ({ id }) => ({ 1: .3, 2: .5, 3: 0, 4: null })[id] ?? null });
    const topics = add(I, ['Jazz', 'Bebop', 'Food', ['Loud', 'forbidden']]), place = undefined;
    const score = (id, tags) => I.fitOf(event(id, tags), place).score;
    I.setSelection([topics.id]);
    assert.equal(score(2, ['Jazz']) > score(1, ['Jazz']) && score(1, ['Jazz']) > score(3, ['Jazz']), true);
    assert.equal(score(3, ['Jazz', 'Food']) > score(3, ['Jazz']), true);
    assert.equal(score(2, ['Jazz']) > score(3, ['Jazz', 'Food']), true, 'all about one goes before two in passing');
    assert.deepEqual([score(2, ['Chess']), score(2, ['Jazz', 'Loud'])], [0, 0]);
    assert.equal(R.details(event(2, ['Jazz'])).personal, score(2, ['Jazz']));
    assert.deepEqual([I.isBest(event(1, ['Jazz', 'Bebop'])), I.isBest(event(1, ['Jazz', 'Food']))], [false, true], 'one topic and what it is part of are one thing');
    assert.deepEqual([I.whyOf(event(1, ['Jazz', 'Bebop'])), I.whyOf(event(1, ['Jazz', 'Food']))], ['Bebop', 'Jazz · Food']);
    const found = I.foundIn(event(1, ['Jazz', 'Food', 'Chess']));
    assert.deepEqual([plain(found.tags), plain(found.words), found.of.get('Jazz').id, found.of.get('Food').id], [['Jazz', 'Food'], [], I.selection()[0], I.selection()[0]]);
    // While everything is shown one's interests still say what comes first
    I.setSelection(null);
    assert.equal(score(2, ['Jazz']) > 0, true);
    assert.deepEqual([I.whyOf(event(1, ['Jazz'])), I.isBest(event(1, ['Jazz', 'Food'])), plain(I.foundIn(event(1, ['Jazz'])).tags)], ['', false, []]);
    I.remove(topics.id);
    assert.equal(score(2, ['Jazz']), 0);
});

test('an interest with one thing in it need not say it on every row', () => {
    const { I } = setup();
    I.setSelection([add(I, ['Jazz', ['Loud', 'forbidden']]).id]);
    assert.equal(I.whyOf(event(1, ['Jazz'])), '');
});

test('conditions that were liked before get an interest of their own, so nothing is narrowed', () => {
    const { I, stored } = setup({ [OLD_KEY]: ['Free', 'Jazz', 'Film'].map(label => ({ type: 'tag', id: label.toLowerCase(), label, stance: 1 })) });
    const own = plain(I.all()).map(({ name, tags }) => [name, tags.map(([tag]) => tag)]);
    assert.deepEqual(own, [['What I like', ['Jazz', 'Film']], ['', ['Free']]]);
    assert.equal(stored().interests.length, 2);
});

const at = id => ({ id, tags: [] }), club = [70, 'Club'], hall = [80, 'Hall'];

test('a place stands beside the topics: what is there fits as well, and a topic there fits best', () => {
    const { I } = setup(), dance = add(I, ['Swing', ['Loud', 'forbidden']], { places: [club] });
    assert.equal(I.fits(dance, event(1, ['Swing']), at(80)), true);
    assert.equal(I.fits(dance, event(1, ['Jazz']), at(70)), true, 'whatever is on there');
    assert.equal(I.fits(dance, event(1, ['Jazz']), at(80)), false);
    assert.equal(I.fits(dance, event(1, ['Jazz', 'Loud']), at(70)), false, 'but never with that');
    I.setSelection([dance.id]);
    const both = [event(1, ['Swing']), at(70)], there = [event(2, ['Jazz']), at(70)], elsewhere = [event(3, ['Swing']), at(80)];
    assert.deepEqual([both, there, elsewhere].map(pair => I.isBest(...pair)), [true, false, false]);
    assert.deepEqual([both, there, elsewhere].map(pair => I.whyOf(...pair)), ['Swing · Club', '', 'Swing'], 'where it is stands in the row already');
    assert.equal(I.fitOf(...both).score > Math.max(I.fitOf(...there).score, I.fitOf(...elsewhere).score), true);
});

test('formats, conditions and what is required narrow a place too; areas and venue types say where else', () => {
    const { I } = setup(), fits = (interest, e, id) => I.fits(interest, e, at(id));
    const concerts = add(I, [], { formats: ['Concert'], places: [club] });
    assert.deepEqual([fits(concerts, event(1, [], { event_type: 'Concert' }), 70), fits(concerts, event(1, [], { event_type: 'Class' }), 70), fits(concerts, event(1, [], { event_type: 'Concert' }), 80)], [true, false, false]);
    const free = add(I, ['Free'], { places: [club] });
    assert.deepEqual([fits(free, event(1, ['Free']), 70), fits(free, event(1, []), 70), fits(free, event(1, ['Free']), 80)], [true, false, false]);
    I.setSelection([free.id]);
    assert.deepEqual([I.filter([event(1, []), event(2, ['Free'])], () => at(70)).map(e => e.id), I.close().events.map(e => e.id)].map(plain), [[2], [1]], 'and what is not marked free is offered');
    const loud = add(I, [['Loud', 'required']], { places: [club] });
    assert.deepEqual([fits(loud, event(1, ['Loud']), 70), fits(loud, event(1, []), 70)], [true, false]);
    const nearby = add(I, ['Comedy'], { areas: ['Old Town'], places: [club] });
    assert.deepEqual([fits(nearby, event(1, ['Comedy', 'Eastside']), 80), fits(nearby, event(1, ['Comedy']), 80), fits(nearby, event(1, ['Westside']), 70)], [true, false, true]);
});

test('the places one follows are the first of one\'s own, and gone with the last one', () => {
    const { I, R, stored, said } = setup(), jazz = add(I, ['Jazz']);
    I.setSelection([jazz.id]);
    said();
    I.follow({ id: 70, name: 'Club' });
    I.follow({ id: 80, name: 'Hall' });
    I.follow({ id: 80, name: 'Hall' });
    assert.deepEqual(plain([I.all().map(({ id }) => id), I.followed(), I.isFollowed(70), I.on()]), [[I.PLACES, jazz.id], [70, 80], true, [jazz.id]]);
    assert.deepEqual(said().map(({ isView }) => isView), [false, false], 'what is shown stays as it is');
    assert.equal(R.stance('place', 'id:70'), 0, 'only what is on says what comes first');
    I.setSelection([I.PLACES]);
    assert.deepEqual([I.label(), R.stance('place', 'id:70'), I.whyOf(event(1, []), at(70))], ['My Places', 1, ''], 'no row has to say it');
    I.unfollow(80);
    I.unfollow(70);
    assert.deepEqual([I.on(), I.followed().length, stored().interests.map(({ id }) => id)], [null, 0, [jazz.id]]);
});

test('under all of one\'s own a place counts once, however many interests have it', () => {
    const { I } = setup(), dance = add(I, ['Swing'], { places: [club] });
    I.follow({ id: 70, name: 'Club' });
    I.setSelection([I.PLACES, dance.id]);
    assert.deepEqual([I.isAll(), I.isBest(event(1, ['Jazz']), at(70)), I.isBest(event(2, ['Swing']), at(70))], [true, false, true]);
    assert.equal(I.whyOf(event(1, ['Jazz']), at(70)), 'My places · Swing & Club');
    const score = I.fitOf(event(1, ['Jazz']), at(70)).score;
    I.setSelection([I.PLACES]);
    assert.equal(I.fitOf(event(1, ['Jazz']), at(70)).score, score);
});

const starred = [{ type: 'place', id: 'id:70', label: 'Club — 1 Main St', stance: 1 }, { type: 'place', id: 'old hall|2 main st', label: 'Old Hall — 2 Main St', stance: 1 }];
const other = [{ type: 'place', id: 'id:90', label: 'Dull', stance: -1 }, { type: 'event', id: '5', label: 'New', stance: 1 }];

test('places that had a star are followed now; the saved events stay', () => {
    const { I, R, store, said } = setup({ [OLD_KEY]: [...starred, ...other] });
    assert.deepEqual([plain(I.get(I.PLACES).places), I.tookStars()], [[[70, 'Club']], true]);
    assert.deepEqual(JSON.parse(store.get(OLD_KEY)), [starred[1], ...other], 'the one without a number waits for it');
    said();
    const loaded = [{ id: 70, name: 'The Club' }, { id: 81, name: 'Old Hall', address: '2 Main St' }];
    R.migratePlaces(loaded); // which gives the old star its number
    I.migratePlaces(loaded);
    assert.deepEqual([plain(I.get(I.PLACES).places), said().length], [[[70, 'The Club'], [81, 'Old Hall']], 1], 'under its name now');
    assert.deepEqual(JSON.parse(store.get(OLD_KEY)), other);
    const again = setup(new Map(store)).I;
    assert.deepEqual([again.tookStars(), plain(again.followed())], [false, plain(I.followed())], 'once');
});

test('no star is lost where nothing can be saved', () => {
    const { I, store } = setup({ [OLD_KEY]: starred }, { isFull: true });
    assert.deepEqual([plain(I.followed()), JSON.parse(store.get(OLD_KEY)).length], [[70], 2]);
});

test('places are named after the topics, and with what narrows them', () => {
    const { I } = setup(), nameOf = (tags, more) => I.nameOf({ name: '', formats: [], areas: [], places: [club], tags: tags.map(tag => [tag, 'selected']), ...more });
    assert.deepEqual([nameOf([]), nameOf(['Salsa']), nameOf([], { formats: ['Concert'] }), nameOf(['Comedy'], { areas: ['Eastside'] }), nameOf([], { places: [club, hall, [90, 'Attic']] })],
        ['Club', 'Salsa & Club', 'Concerts at Club', 'Comedy in Eastside or at Club', 'Club, Hall & More']);
});

test('a link has the places, and "My places" are somebody else\'s where it is opened', () => {
    const { I } = setup();
    I.follow({ id: 70, name: 'Club, 100% ~ live' });
    I.follow({ id: 80, name: 'Hall' });
    const linked = new URL(I.linkTo(I.get(I.PLACES))).searchParams.getAll('interest'), reader = setup();
    reader.I.follow({ id: 90, name: 'Mine' });
    reader.I.start(linked, false);
    const [guest] = reader.I.guests();
    assert.deepEqual([plain(guest.places), reader.I.nameOf(guest), plain(reader.I.followed())], [[[70, 'Club, 100% ~ live'], [80, 'Hall']], 'Club, 100% ~ live & Hall', [90]]);
    reader.I.migratePlaces([{ id: 80, name: 'New Hall' }]);
    assert.equal(reader.I.guests()[0].places[1][1], 'New Hall', 'what a place is called is not up to the sender');
    I.start(linked, false);
    assert.deepEqual([I.guests().length, I.on()], [0, [I.PLACES]], 'one\'s own link');
    I.start(['x~places:abc,-4 No,0 Nil,12'], false);
    assert.equal(I.guests().length, 0);
});
