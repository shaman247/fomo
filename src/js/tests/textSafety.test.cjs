const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// Enough of a browser's entity decoding for decodeHtml's scratch <textarea>
const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"', rsquo: '\u2019' };
const decode = html => html.replace(/&(#\d+|\w+);/g, (all, name) =>
    name[0] === '#' ? String.fromCodePoint(+name.slice(1)) : ENTITIES[name] ?? all);
const context = vm.createContext({
    Intl, Date, document: { createElement: () => ({ set innerHTML(html) { this.value = decode(html); } }) }
});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../core/utils.js'), 'utf8'), context);
const Utils = vm.runInContext('Utils', context);

test('markup in crawled text stays text, encoded or not', () => {
    for (const payload of ['<img src=x onerror=alert(1)>', '&lt;img src=x onerror=alert(1)&gt;', '&#60;img src=x onerror=alert(1)']) {
        const html = Utils.formatAndSanitize(`Jazz ${payload} night`);
        assert.ok(!/<(?!\/?(strong|em)>)/.test(html), html);
        assert.match(html, /^Jazz &lt;img src=x onerror=alert\(1\)/);
    }
    assert.equal(Utils.formatAndSanitize(`a" onclick='x'`), 'a&quot; onclick=&#039;x&#039;');
});

test('bold, italics and entities still render', () => {
    assert.equal(Utils.formatAndSanitize('**Doors** at _7pm_, R&amp;B &amp; soul'), '<strong>Doors</strong> at <em>7pm</em>, R&amp;B &amp; soul');
    assert.equal(Utils.formatAndSanitize('__Free__ *entry* for user_name_here'), '<strong>Free</strong> <em>entry</em> for user_name_here');
    assert.equal(Utils.formatAndSanitize('**<b>**'), '<strong>&lt;b&gt;</strong>');
});

test('plain text drops the markers and decodes entities', () => {
    assert.equal(Utils.formatPlain('**Doors** at _7pm_, R&amp;B for user_name_here'), 'Doors at 7pm, R&B for user_name_here');
    assert.equal(Utils.formatPlain('Zine* Together'), 'Zine* Together');
    // Masked words, footnotes and bullets are not italics
    for (const text of ['Holy Sh*t and F*ck', 'From Dec 14*, open to all. (*No class 10/26)', '* Free * All ages', '***Please Note: no class']) {
        assert.equal(Utils.formatPlain(text), text);
        assert.equal(Utils.formatAndSanitize(text), text);
    }
    assert.equal(Utils.formatPlain(undefined), '');
});

test('straight and curly apostrophes find each other', () => {
    // Escapes, not characters: an editor once straightened both quotes in the pattern
    const straight = "Women's Open Mic";
    for (const curly of ['\u2019', '\u2018', '\u02BC']) {
        const typed = straight.replace("'", curly);
        assert.equal(Utils.normalizeForSearch(typed), Utils.normalizeForSearch(straight));
    }
    assert.equal(Utils.normalizeForSearch('Caf\u00e9 \u2019N\u2019 Tunes'), "cafe 'n' tunes");
});
