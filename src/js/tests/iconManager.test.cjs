const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
// Generated assets are not tracked; support running tests on a fresh checkout.
require('../../../config/event-icons/build.cjs').buildIcons();
// A review decision can swap any custom icon for its emoji (substitutions.json), so the
// tests pick live examples instead of naming one.
const iconConfig = name => JSON.parse(fs.readFileSync(path.join(__dirname, '../../../config/event-icons', name)));
const substitutions = iconConfig('substitutions.json').icons;
const [CUSTOM, CUSTOM_2] = iconConfig('catalog.json').icons.map(i => i.id).filter(id => !Object.hasOwn(substitutions, id));
const SUBSTITUTED = Object.keys(substitutions)[0];
function setup(extra = {}) {
    const context = vm.createContext({ window: { devicePixelRatio: 1 }, ...extra });
    for (const file of ['core/colorUtils.js', 'core/formatColors.js', 'core/eventIconCatalog.js', 'ui/iconManager.js']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, '..', file), 'utf8'), context);
    }
    return vm.runInContext('({ manager: IconManager, catalog: IconCatalog })', context);
}
test('Noto and custom assignments resolve to the same artwork contract', () => {
    const { manager } = setup();
    assert.match(manager.resolve({ icon_id: CUSTOM, emoji: '🌳' }).url, new RegExp(`${CUSTOM}\\.[a-f0-9]+\\.svg$`));
    assert.match(manager.resolve({ emoji: '🌳' }).url, /noto-1f333\.[a-f0-9]+\.svg$/);
    assert.equal(manager.resolve({ name: 'Go Club', emoji: '🌳' }).id, 'noto-1f333');
    assert.deepEqual(Object.keys(manager.resolve({ icon_id: CUSTOM })), Object.keys(manager.resolve({ emoji: '🌳' })));
});
test('a substituted custom icon is drawn with its Noto emoji', { skip: !SUBSTITUTED }, () => {
    const { manager } = setup();
    const drawn = manager.resolve({ icon_id: SUBSTITUTED, emoji: '🌳' });
    assert.match(drawn.id, /^noto-/);
    // Same descriptor as the plain emoji, so packs, caches and accent colors are shared.
    assert.deepEqual(drawn, manager.resolve({ emoji: substitutions[SUBSTITUTED] }));
});
test('unknown or malicious IDs and unknown emoji always use bundled artwork', () => {
    const { manager, catalog } = setup();
    assert.equal(manager.resolve(null).id, catalog.fallbackId);
    for (const icon_id of ['unknown','__proto__','constructor','https://elsewhere/a.svg','../a.svg']) {
        assert.equal(manager.resolve({ icon_id, emoji: '🎉' }).id, 'noto-1f389');
    }
    for (const emoji of [undefined, '', 'constructor', '__proto__', 'not-an-emoji']) {
        assert.equal(manager.resolve({ emoji }).id, catalog.fallbackId);
    }
});
test('presentation selectors and flags resolve identically on every platform', () => {
    const { manager } = setup();
    assert.equal(manager.resolve({ emoji: '🖨️' }).id, manager.resolve({ emoji: '🖨' }).id);
    assert.equal(manager.resolve({ emoji: '🇺🇸' }).id, 'noto-1f1fa-1f1f8');
    assert.equal(manager.resolve({ emoji: '👩🏽‍💻' }).id, 'noto-1f469-1f3fd-200d-1f4bb');
});
test('tag associations are exact and saved assignment edits invalidate caches', () => {
    const { manager } = setup();
    const ids = { MTG: CUSTOM };
    manager.setTagIcons(ids, { Games: '🎲' });
    assert.match(manager.tagCacheKey('MTG'), new RegExp(CUSTOM));
    assert.match(manager.tagCacheKey('Games'), /noto-1f3b2/);
    assert.match(manager.tagCacheKey('mtg'), /noto-1f4c5/);
    const old = manager.tagCacheKey('MTG'); ids.MTG = CUSTOM_2;
    assert.notEqual(manager.tagCacheKey('MTG'), old);
});
test('failed assets use embedded fallback; concurrent requests share one decode', async () => {
    const requests = [];
    const { manager, catalog } = setup({
        Image: class { set src(value) { this._src = value; requests.push(this); } get src() { return this._src; } },
        Utils: { getCurrentTheme: () => 'dark' },
        TagColorManager: { extractColorFromPixels: () => '#123456' },
        document: { createElement: () => ({ getContext: () => ({ drawImage() {}, putImageData() {}, getImageData: () => ({ data: new Uint8Array(4) }) }) }) }
    });
    const descriptor = manager.resolve({ icon_id: CUSTOM });
    const first = manager.prepare(descriptor), second = manager.prepare(descriptor);
    assert.equal(first, second); assert.equal(requests.length, 1);
    requests[0].onerror();
    await Promise.resolve(); await Promise.resolve();
    assert.equal(requests[1].src, catalog.fallbackUrl);
    requests[1].onload();
    const result = await first;
    assert.equal(result.url, catalog.fallbackUrl);
    assert.equal(result.accent, '#123456');
});

test('the map gets the artwork alone, cached apart from the artwork for the page', async () => {
    const ops = [], requests = [];
    const ctx = { drawImage: (...args) => ops.push(['drawImage', ...args.slice(1)]),
        getImageData: (...args) => { ops.push(['getImageData', args[2]]); return { data: new Uint8Array(4), args }; } };
    const { manager } = setup({
        Image: class { set src(value) { this._src = value; requests.push(this); } get src() { return this._src; } },
        Utils: { getCurrentTheme: () => 'dark' },
        TagColorManager: { extractColorFromPixels: () => '#d02020' },
        document: { createElement: () => ({ getContext: () => ctx }) }
    });
    const descriptor = manager.resolve({ icon_id: CUSTOM });
    const promise = manager.prepare(descriptor, 'dark', true);
    assert.equal(manager.prepare(descriptor, 'dark', true), promise);
    requests[0].onload();
    const result = await promise;
    assert.equal(result.accent, '#d02020');
    assert.equal(manager.getColor({ icon_id: CUSTOM }, 'dark'), '#d02020');
    assert.deepEqual(ops, [['drawImage', 1, 1, 26, 26], ['getImageData', 28]]);
    assert.equal(result.pixels.args[2], manager.mapSpriteSize(), 'the sprite matches the slot MapManager allocates');
    ops.length = 0;
    const page = manager.prepare(descriptor, 'dark');
    assert.notEqual(page, promise);
    await page;
    assert.deepEqual(ops, [['drawImage', 4, 4, 56, 56], ['getImageData', 64]]);
});
test('fractional device pixel ratios get a whole-pixel sprite matching the slot', async () => {
    const requests = [], canvases = [];
    const ctx = {
        drawImage() {},
        getImageData: (x, y, w, h) => ({ width: Math.trunc(w), height: Math.trunc(h), data: new Uint8Array(4) })
    };
    const { manager } = setup({
        window: { devicePixelRatio: 1.1 },
        Image: class { set src(value) { this._src = value; requests.push(this); } get src() { return this._src; } },
        Utils: { getCurrentTheme: () => 'dark' },
        TagColorManager: { extractColorFromPixels: () => '#d02020' },
        document: { createElement: () => { const canvas = { getContext: () => ctx }; canvases.push(canvas); return canvas; } }
    });
    const promise = manager.prepare(manager.resolve({ icon_id: CUSTOM }), 'dark', true);
    requests[0].onload();
    const { pixels } = await promise;
    const slot = manager.mapSpriteSize(1.1);
    assert.ok(Number.isInteger(slot), '28 × 1.1 must not allocate a fractional slot');
    assert.equal(canvases[0].width, slot);
    assert.equal(pixels.width, slot, 'MapLibre updateImage rejects any size change');
});
test('a picture that fills its slot is sized by what is drawn, not by its empty edge', async () => {
    // Drawn: a tree, 28 of the 56px wide and 42 high, in the middle but for 7px
    const box = { left: 18, right: 46, top: 4, bottom: 46 }, size = 64;
    const data = new Uint8Array(size * size * 4);
    for (let y = box.top; y < box.bottom; y++) for (let x = box.left; x < box.right; x++) data[(y * size + x) * 4 + 3] = 255;
    data[3] = 9; // a trace of a shadow in the corner
    const pictures = [];
    const element = tag => {
        const el = { style: {}, dataset: {}, classList: { add() {} }, setAttribute() {}, replaceChildren() {},
            getContext: () => ({ drawImage() {}, getImageData: () => ({ data, width: size, height: size }) }) };
        if (tag === 'img') pictures.push(el);
        return el;
    };
    const { manager } = setup({
        Image: class { set src(value) { this._src = value; queueMicrotask(() => this.onload()); } get src() { return this._src; } },
        Utils: { getCurrentTheme: () => 'dark' },
        TagColorManager: { extractColorFromPixels: () => '#d02020' },
        document: { createElement: element }
    });
    manager.createElement({ icon_id: CUSTOM }, { fill: true });
    manager.createElement({ icon_id: CUSTOM });
    await new Promise(resolve => setImmediate(resolve));
    const [filled, plain] = pictures;
    assert.equal(plain.style.padding, '6.25%');
    assert.equal(plain.style.transform, undefined);
    assert.equal(filled.style.padding, undefined);
    const [x, y, scale] = filled.style.transform.match(/-?[\d.]+/g).map(Number);
    const at = (px, shift) => shift + scale * (px - 4) / 56 * 100; // where it is in the slot, in %
    const near = (value, expected) => assert.ok(Math.abs(value - expected) < .1, `${value} is not ${expected}`);
    near(at(box.top, y), 0);
    near(at(box.bottom, y), 100);
    near(at(box.right, x), 100);
});
