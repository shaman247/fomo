const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

/** A 1000 x 800 window with a 40px bar, and a popup whose marker is at `y` on the screen. */
function setup(y, { height = 300 } = {}) {
    const BUFFER = { x: 200, y: 160 }; // the map is larger than the window by this much on each side
    const pans = [], on = {}, closers = [], sizes = {};
    const card = { offsetHeight: height, offsetWidth: 400 };
    const map = {
        at: { x: 500 + BUFFER.x, y: y + BUFFER.y }, moving: false,
        project: () => map.at, unproject: ([x, y]) => ({ lng: x, lat: y }), isMoving: () => map.moving,
        on: (type, listener) => { on[type] = listener; },
        off: (type, listener) => { if (on[type] === listener) delete on[type]; },
        panBy([x, y], { animate }, data) {
            pans.push({ y: Math.round(y), animate });
            on.movestart?.({ ...data });
            map.at = { x: map.at.x - x, y: map.at.y - y };
        }
    };
    const popup = { getElement: () => ({ querySelector: () => card }), once: (type, listener) => closers.push(listener) };
    const context = vm.createContext({
        window: { innerWidth: 1000, innerHeight: 800 },
        document: { getElementById: id => id === 'filter-panel' ? { offsetHeight: 40 } : null },
        Utils: { isMobileLayout: () => false },
        ResizeObserver: class {
            constructor(callback) { sizes.change = callback; }
            observe() { sizes.isOn = true; }
            disconnect() { sizes.isOn = false; }
        }
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../map/viewportManager.js'), 'utf8'), context);
    const manager = vm.runInContext('ViewportManager', context);
    manager.updateViewportCalculations(map, {});
    /** The browser reports the card's size, if anything still listens. */
    const grow = to => { card.offsetHeight = to; if (sizes.isOn) sizes.change(); };
    return { map, pans, sizes, grow, on,
        open: (duration = 300) => { manager.keepPopupInView(map, popup, {}, duration); grow(card.offsetHeight); },
        close: () => closers.forEach(listener => listener()),
        top: () => map.at.y - BUFFER.y - 26 - card.offsetHeight };
}
const TOP = 40 + 760 * .05 + 10; // below the bar, with some room

test('a popup that grows after it opened stays in view', () => {
    const { open, grow, pans, top } = setup(200);
    open();
    assert.equal(top(), TOP);
    assert.equal(pans[0].animate, true);
    grow(450); // its description has loaded
    assert.equal(top(), TOP);
    assert.deepEqual(pans[1], { y: -150, animate: false }, 'at once: what one reads stays in its place');
    grow(200);
    assert.equal(pans.length, 2, 'a smaller one is in view already');
});

test('one that is in view and has room to grow leaves the map alone', () => {
    const { open, grow, pans } = setup(700);
    open();
    grow(400);
    assert.deepEqual(pans, []);
});

test('growing while the map is on its way takes it on to the new place', () => {
    const { map, open, grow, pans, top } = setup(200);
    open();
    map.moving = true;
    grow(450);
    assert.equal(pans[1].animate, true);
    assert.equal(top(), TOP);
});

test('a card that is restored is in its place at once', () => {
    const { map, open, grow, pans } = setup(200);
    open(0);
    map.moving = true;
    grow(450);
    assert.deepEqual(pans.map(pan => pan.animate), [false, false]);
});

test('it ends when the visitor moves the map, or closes the popup', () => {
    for (const end of ['move', 'close']) {
        const { open, close, grow, on, sizes, pans } = setup(200);
        open();
        if (end === 'move') on.movestart({ originalEvent: {} }); else close();
        assert.equal(sizes.isOn, false, end);
        assert.equal(on.movestart, undefined, end);
        grow(450);
        assert.equal(pans.length, 1, end);
    }
});

test('a move that began before the popup was placed does not end it', () => {
    const { map, on, sizes, open, top } = setup(200);
    const project = map.project;
    map.project = () => { map.project = project; return map.at; };
    open();
    assert.equal(sizes.isOn, true);
    assert.equal(top(), TOP);
    assert.ok(on.movestart);
});
