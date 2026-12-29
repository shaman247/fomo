const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
function setup() {
    const context = vm.createContext({ Utils: { getCurrentTheme: () => 'light' } });
    for (const file of ['core/colorUtils.js', 'core/formatColors.js']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, '..', file), 'utf8'), context);
    }
    return vm.runInContext('({ palette: FormatColors, color: ColorUtils })', context);
}
test('only the canonical format controls hue, including shared topic names and missing formats', () => {
    const { palette } = setup();
    palette.configure({ Shows: ['Concert'], Sports: ['Sports'], Classes: ['Fitness'], Tours: ['Tour'] });
    assert.equal(palette.categoryFor({ event_type: 'Fitness', tags: ['Sports', 'Concert'] }), 'Classes');
    assert.equal(palette.categoryFor({ event_type: 'Tour' }), 'Tours');
    for (const event of [null, {}, { tags: ['Concert'] }, { event_type: 'Other' }, { event_type: '__proto__' }]) {
        assert.equal(palette.categoryFor(event), 'Other');
    }
    palette.configure({ Shows: ['New format'] });
    assert.equal(palette.categoryFor({ event_type: 'New format' }), 'Shows');
    assert.equal(palette.categoryFor({ event_type: 'Concert' }), 'Other');
});
test('a stored snapshot with the former groups has colors, too', () => {
    const { palette } = setup();
    palette.configure({ Performance: ['Concert', 'Sports'], Browsable: ['Market'], Outing: ['Tour'], constructor: ['Odd'] });
    assert.deepEqual(['Concert', 'Sports', 'Market', 'Tour', 'Odd'].map(event_type => palette.categoryFor({ event_type })), ['Shows', 'Shows', 'Exhibits', 'Tours', 'Other']);
});
test('no two groups look alike, on a card or as dots on the light map', () => {
    const { palette, color } = setup();
    const lab = hex => { const n = parseInt(hex.slice(1), 16), { L, C, h } = color.rgbToOklch(n >> 16, n >> 8 & 255, n & 255);
        return [L, C * Math.cos(h * Math.PI / 180), C * Math.sin(h * Math.PI / 180)]; };
    const groups = Object.keys(palette.PAPERS);
    assert.equal(groups.length, 12);
    for (const draw of [palette.paper, category => palette.dotColor(category, 'light')]) {
        for (const [i, a] of groups.entries()) for (const b of groups.slice(i + 1)) {
            const [p, q] = [lab(draw(a)), lab(draw(b))], distance = 100 * Math.hypot(...p.map((v, k) => v - q[k]));
            assert.ok(distance > 8.5, `${a} and ${b}: ${distance.toFixed(1)}`);
        }
    }
});
test('a group keeps its hue on the map, darker on a light one, and unknown groups use the neutral paper', () => {
    const { palette, color } = setup();
    for (const [category, [lightness, , hue]] of Object.entries(palette.PAPERS)) {
        assert.equal(palette.dotColor(category, 'dark'), palette.paper(category));
        const lch = hex => { const n = parseInt(hex.slice(1), 16); return color.rgbToOklch(n >> 16, n >> 8 & 255, n & 255); };
        assert.ok(lch(palette.dotColor(category, 'light')).L < lightness - .15, category);
        for (const hex of [palette.paper(category), palette.dotColor(category, 'light')]) {
            assert.ok(Math.abs((lch(hex).h - hue + 540) % 360 - 180) < 4, `${category}: ${hex}`);
        }
    }
    for (const category of ['New group', '__proto__', undefined]) assert.equal(palette.paper(category), palette.paper('Other'));
    assert.deepEqual([...palette.direction('Other')], [0, 0], 'neutral dots add no hue to the dark map');
});
test('every paper is light enough for dark ink, and the stylesheet has the same ones', () => {
    const { palette } = setup();
    const css = fs.readFileSync(path.join(__dirname, '../../css/variables.css'), 'utf8');
    const luminance = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255)
        .map(v => v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
    const ink = luminance(/--ink: (#[0-9a-f]{6});/.exec(css)[1]);
    for (const category of Object.keys(palette.PAPERS)) {
        const hex = palette.paper(category);
        assert.ok((luminance(hex) + .05) / (ink + .05) >= 7, `${category} ${hex}`);
        const valueOf = name => new RegExp(`--paper-${name}: (?:var\\(--paper-([a-z]+)\\)|(#[0-9a-f]{6}));`).exec(css) || [];
        const [, named, own] = valueOf(category.toLowerCase());
        assert.equal(named ? valueOf(named)[2] : own, hex, category);
    }
});
