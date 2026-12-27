// What the icons are called, for who picks one for an interest (config/event-icons/build.cjs, namesOf).
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { namesOf } = require('../../../config/event-icons/build.cjs');
const noto = require('../../../config/event-icons/noto.json').icons;

const icon = (id, label, emoji) => [{ id, label, emoji }, { [id]: { id } }];
const nameOf = (label, emoji = '\u{1F9FF}') => namesOf([icon('a', label, emoji)[0]], { a: { id: 'a' } }).a;

test('names are words, not how Unicode writes them', () => {
    assert.deepEqual(['CRESCENT MOON', 'SQUARED FREE', 'BLACK SCISSORS', 'BLACK HEART', 'WARNING SIGN', 'RUNNER EMOJI MODIFIER FITZPATRICK TYPE-4 FEMALE SIGN', 'Partner dance'].map(label => nameOf(label)),
        ['Crescent moon', 'Free', 'Scissors', 'Black heart', 'Warning', 'Runner woman', 'Partner dance']);
    assert.equal(nameOf('REGIONAL INDICATOR SYMBOL LETTER P REGIONAL INDICATOR SYMBOL LETTER R', '🇵🇷'), 'Flag of Puerto Rico');
    assert.equal(nameOf('HEAVY BLACK HEART', '❤'), 'Red heart|Black heart');
});

test('an icon is found by what it stands in for', () => {
    const names = namesOf([{ id: 'noto-a', label: 'TULIP', emoji: '🌷' }, { id: 'garden-bulbs', label: 'Bulb planting' }], { 'noto-a': { id: 'noto-a' }, 'garden-bulbs': { id: 'noto-a' } });
    assert.deepEqual(names, { 'noto-a': 'Tulip|Bulb planting' });
});

test('every emoji has a name', () => {
    const names = namesOf(noto, Object.fromEntries(noto.map(entry => [entry.id, entry])));
    assert.deepEqual(noto.filter(({ id }) => !/^[\p{L}\p{N}]/u.test(names[id] || '')).map(({ id }) => id), []);
});
