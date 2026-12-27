const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ reduced = false } = {}) {
    const document = createUiDocument(), played = [];
    Object.getPrototypeOf(document.createElement('div')).animate = function (frames, options) { played.push({ el: this, frames, options }); };
    const { Motion } = load([['ui/motion.js', 'Motion']], {
        document, window: { matchMedia: () => ({ matches: reduced }) }, Motion: undefined
    });
    const content = document.createElement('div'), root = document.createElement('div');
    content.className = 'maplibregl-popup-content';
    root.append(content);
    return { Motion, document, content, popup: { getElement: () => root }, played };
}

test('a popup and a card arrive in the same time, each from the side it belongs to', () => {
    const { Motion, document, popup, content, played } = setup(), card = document.createElement('div');
    Motion.openPopup(popup);
    Motion.slideCard(card, 1);
    Motion.slideCard(card, -1);
    assert.deepEqual(played.map(({ el }) => el), [content, card, card]);
    assert.deepEqual(played.map(({ frames }) => frames[0].transform), ['translateY(8px)', 'translateX(32px)', 'translateX(-32px)']);
    assert.equal(new Set(played.map(({ options }) => options.duration)).size, 1);
    assert.ok(played.every(({ frames }) => frames.at(-1).transform === 'none' && frames.at(-1).opacity === 1));
    assert.doesNotThrow(() => { Motion.openPopup(null); Motion.slideCard(undefined, 1); });
});

test('nothing moves for a visitor who prefers reduced motion', () => {
    const { Motion, document, popup, played } = setup({ reduced: true });
    Motion.openPopup(popup);
    Motion.slideCard(document.createElement('div'), 1);
    assert.equal(played.length, 0);
});
