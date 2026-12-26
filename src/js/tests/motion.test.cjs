const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ reduced = false } = {}) {
    const document = createUiDocument();
    const canvas = document.createElement('div');
    const listeners = new Set(), played = [];
    const map = {
        shift: 0,
        project: ([lng, lat]) => ({ x: lng + map.shift, y: lat }),
        getCanvasContainer: () => canvas,
        on: (type, fn) => listeners.add(fn), off: (type, fn) => listeners.delete(fn)
    };
    const Element = Object.getPrototypeOf(document.createElement('div'));
    Element.animate = function (frames, options) {
        const animation = { el: this, options, finish() { this.onfinish?.(); } };
        played.push(animation);
        return animation;
    };
    const { Motion } = load([['core/utils.js', 'Utils'], ['ui/motion.js', 'Motion']], {
        document, window: { matchMedia: () => ({ matches: reduced }) }, MapManager: { getMap: () => map }, Motion: undefined
    });
    return { Motion, document, map, canvas, listeners, played, move: () => listeners.forEach(fn => fn()) };
}

test('a ring stays on its place while the map moves, and leaves nothing behind', () => {
    const { Motion, map, canvas, listeners, played, move } = setup();
    Motion.ping('40,-74');
    const [ring] = canvas.children;
    assert.deepEqual([ring.style.left, ring.style.top], ['-74px', '40px']);
    map.shift = 10;
    move();
    assert.equal(ring.style.left, '-64px');
    Motion.ping('41,-73');
    assert.equal(canvas.children.length, 1, 'one ring at a time');
    assert.notEqual(canvas.children[0], ring);
    played[0].finish();
    assert.equal(canvas.children.length, 1, 'the first one ending does not take the second away');
    played[1].finish();
    assert.equal(canvas.children.length, 0);
    assert.equal(listeners.size, 0);
    Motion.ping(null);
    assert.equal(canvas.children.length, 0);
});

test('rows arrive one after another, a screenful at most', () => {
    const { Motion, document, played } = setup();
    const container = document.createElement('div'), list = document.createElement('div');
    list.className = 'list-view-scroll';
    container.append(list);
    for (let i = 0; i < 30; i++) list.append(document.createElement('div'));
    Motion.revealRows(container);
    assert.equal(played.length, 14);
    assert.ok(played.every(({ options }, i) => i === 0 || options.delay > played[i - 1].options.delay));
    assert.doesNotThrow(() => Motion.revealRows(null));
});

test('nothing moves for a visitor who prefers reduced motion', () => {
    const { Motion, document, canvas, listeners, played } = setup({ reduced: true });
    Motion.ping('40,-74');
    Motion.unfold(document.createElement('div'));
    Motion.openPopup({ getElement: () => document.createElement('div') });
    Motion.openPopup(null);
    assert.deepEqual([played.length, canvas.children.length, listeners.size], [0, 0, 0]);
});
