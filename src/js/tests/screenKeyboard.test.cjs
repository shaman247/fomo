const { test } = require('node:test');
const assert = require('node:assert/strict');
const { load } = require('./helpers/uiHarness.cjs');

function setup() {
    const set = [], on = {}, scrolled = [];
    const view = { height: 714, offsetTop: 0, scale: 1, addEventListener: (type, fn) => { on[type] = fn; } };
    const window = { visualViewport: view, innerHeight: 714, scrollY: 0, scrollTo: (x, y) => { scrolled.push(y); window.scrollY = y; } };
    const document = { documentElement: { clientHeight: 714, style: { setProperty: (name, value) => set.push(value) } } };
    const { ScreenKeyboard } = load([['ui/screenKeyboard.js', 'ScreenKeyboard']], { window, document, requestAnimationFrame: fn => fn() });
    ScreenKeyboard.init();
    return { ScreenKeyboard, view, window, set, on, scrolled };
}

test('what the keyboard covers is told apart from browser bars and from a pinched page', () => {
    const { coveredHeight } = setup().ScreenKeyboard;
    assert.equal(coveredHeight(714, { height: 384, offsetTop: 0, scale: 1 }), 330);
    assert.equal(coveredHeight(714, { height: 384, offsetTop: 109, scale: 1 }), 221, 'less when the view has moved down');
    assert.equal(coveredHeight(714, { height: 640, offsetTop: 0, scale: 1 }), 0, 'a bar of the browser');
    assert.equal(coveredHeight(714, { height: 357, offsetTop: 0, scale: 2 }), 0, 'zoomed in');
});

test('the page makes room above the keyboard, and gives it back', () => {
    const { view, set, on } = setup();
    view.height = 384;
    on.resize();
    on.resize();
    view.height = 714;
    on.resize();
    assert.deepEqual(set, ['330px', '0px'], 'told once per change');
});

test('Safari scrolling the page for a field is undone, and does not spoil the measure', () => {
    const { view, window, set, on, scrolled } = setup();
    // What an iPhone reports: innerHeight gets smaller by what was scrolled
    Object.assign(view, { height: 384, offsetTop: 108 });
    Object.assign(window, { innerHeight: 605, scrollY: 109 });
    on.resize();
    assert.deepEqual([set, scrolled], [['222px'], [0]]);
});

test('a browser that cannot say is left alone', () => {
    const { ScreenKeyboard } = load([['ui/screenKeyboard.js', 'ScreenKeyboard']], { window: {}, document: {} });
    ScreenKeyboard.init();
});
