const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function urlParams(search = '') {
    const ctx = vm.createContext({
        console: { warn() {} }, URLSearchParams,
        window: { location: { origin: 'https://example.test', pathname: '/', search } }
    });
    vm.runInContext(`${fs.readFileSync(path.join(__dirname, '../core/urlParams.js'), 'utf8')}\nthis.mod = URLParams;`, ctx);
    return ctx.mod;
}
const plain = value => JSON.parse(JSON.stringify(value));
const view = { lat: 40.7, lng: -73.9, zoom: 12 };
const roundTrip = tags => {
    const url = new URL(urlParams().generateShareUrl({ ...view, ...tags }));
    return { url, params: plain(urlParams(url.search).parse()) };
};

test('a shared view keeps tags with punctuation', () => {
    const tags = ['21+', 'Comedy / Film', "Women's History", 'St. Patrick', 'Arts & Crafts', 'organizer:369'];
    assert.deepEqual(roundTrip({ tags }).params.tags, tags);
});

test('times of the day travel as parts or hours', () => {
    for (const time of [['evening', 'night'], ['18-22'], ['5-12', '18-22'], ['any']]) {
        assert.deepEqual(roundTrip({ time }).params.time, time);
    }
    assert.equal(roundTrip({ time: null }).url.searchParams.has('time'), false);
});

test('required and excluded tags travel in their own lists', () => {
    const { url, params } = roundTrip({ tags: ['Jazz'], requiredTags: ['Outdoor'], excludedTags: ['18+', 'Free'] });
    assert.equal(url.searchParams.get('tags'), 'Jazz');
    assert.equal(url.searchParams.get('required'), 'Outdoor');
    assert.equal(url.searchParams.get('excluded'), '18+,Free');
    assert.deepEqual(params, { ...view, tags: ['Jazz'], requiredTags: ['Outdoor'], excludedTags: ['18+', 'Free'] });
});

test('a shared view has the interests that are on, each whole', () => {
    const interests = ['Dance nights~tags:Swing,word:square dance~areas:Old Town', 'Zines%2C prints & 100%25~tags:A+B'];
    const { url, params } = roundTrip({ interests });
    assert.deepEqual(params.interests, interests);
    assert.equal(url.searchParams.getAll('interest').length, 2);
    assert.equal('interests' in roundTrip({}).params, false);
});

test('empty tag lists add nothing to the link', () => {
    const { url, params } = roundTrip({ tags: [], requiredTags: [], excludedTags: undefined });
    assert.deepEqual([...url.searchParams.keys()], ['lat', 'lng', 'zoom']);
    assert.deepEqual(params, view);
});

test('a comma or percent sign inside a name survives the comma-separated list', () => {
    const tags = ['venue:Bethel, NY', '100% Vinyl', 'Jazz'];
    assert.deepEqual(roundTrip({ tags }).params.tags, tags);
});

test('links made before required and excluded existed still open', () => {
    assert.deepEqual(plain(urlParams('?tags=Jazz,Arts+%26+Crafts, Free ,,').parse()), { tags: ['Jazz', 'Arts & Crafts', 'Free'] });
    // A bare percent sign was never escaped in a hand-written link
    assert.deepEqual(plain(urlParams('?tags=100%25+Vinyl').parse()).tags, ['100% Vinyl']);
});

test('a long list keeps the names that fit instead of dropping every tag', () => {
    const tags = Array.from({ length: 150 }, (_, i) => `A fairly long tag name ${i}`);
    assert.deepEqual(roundTrip({ tags }).params.tags, tags);

    const tooMany = Array.from({ length: 400 }, (_, i) => `A fairly long tag name ${i}`);
    const kept = roundTrip({ tags: tooMany }).params.tags;
    assert.ok(kept.length > 100 && kept.length <= 200, `${kept.length} names`);
    assert.deepEqual(kept, tooMany.slice(0, kept.length));
});

const known = {
    availableTags: ['Jazz', 'Outdoor', '21+', 'Comedy / Film'],
    redirects: { 'Jazz Music': 'Jazz' },
    isOrganizer: tag => tag === 'organizer:369'
};

test('resolveTags maps existing names to filter states and reports the rest', () => {
    const { states, missing } = plain(urlParams().resolveTags({
        tags: ['21+', 'Jazz Music', '<img src=x onerror=alert(1)>', 'organizer:369'],
        requiredTags: ['comedy / film', 'Poetry'],
        excludedTags: ['Outdoor', 'organizer:999']
    }, known));
    assert.deepEqual(states, {
        '21+': 'selected', Jazz: 'selected', 'organizer:369': 'selected',
        'Comedy / Film': 'required', Outdoor: 'forbidden'
    });
    assert.deepEqual(missing, {
        tags: ['<img src=x onerror=alert(1)>'], requiredTags: ['Poetry'], excludedTags: ['organizer:999']
    });
});

test('names missing from the first data are found when more has loaded', () => {
    const mod = urlParams();
    const { missing } = mod.resolveTags({ requiredTags: ['Poetry'] }, known);
    const later = mod.resolveTags(missing, { ...known, availableTags: [...known.availableTags, 'Poetry'] });
    assert.deepEqual(plain(later), { states: { Poetry: 'required' }, missing: { tags: [], requiredTags: [], excludedTags: [] } });
});

test('a tag named in several lists takes the strictest state', () => {
    const { states } = urlParams().resolveTags({ tags: ['Jazz', 'Outdoor'], requiredTags: ['Jazz', 'Outdoor'], excludedTags: ['Outdoor'] }, known);
    assert.deepEqual(plain(states), { Jazz: 'required', Outdoor: 'forbidden' });
});

test('a link whose only tag is search-only now becomes a search', () => {
    const search = link => urlParams().retiredTagSearch(link, name => name === 'Podcast');
    assert.equal(search({ tags: ['Podcast'] }), 'Podcast');
    assert.equal(search({ requiredTags: ['Podcast'] }), 'Podcast');
    assert.equal(search({ tags: ['Podcast', 'Jazz'] }), '', 'the other tag still filters');
    assert.equal(search({ excludedTags: ['Podcast'] }), '');
    assert.equal(search({ tags: ['<img src=x>'] }), '');
});
