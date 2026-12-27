// One catalog and asset format contract for all frontend pictograms.
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const { buildPacks } = require('./packs.cjs');
const { gzipSync } = require('node:zlib');
const root = path.resolve(__dirname, '../..');
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex').slice(0, 12);
const iconUrl = (id, revision, ext) => `images/event-icons/${id}.${revision}${ext}`;
const bare = emoji => emoji.replace(/[\uFE0E\uFE0F]/g, '');
// The bundle carries each icon once, without what follows from its ID: the file
// name, and for most Noto icons the emoji.
const emojiOf = id => String.fromCodePoint(...id.slice(5).split('-').map(hex => parseInt(hex, 16)));
function compactCatalog({ icons, emoji }) {
    const idEmoji = new Map(Object.entries(emoji).map(([glyph, id]) => [id, glyph]));
    const rows = [], other = {};
    for (const [id, icon] of Object.entries(icons)) {
        if (icon.id !== id) { rows.push([id, icon.id]); continue; }
        const ext = path.extname(icon.url);
        rows.push([id, icon.revision, ...(icon.pack || ext !== '.svg' ? [icon.pack || 0, icon.gzipBytes || 0] : []), ...(ext !== '.svg' ? [ext] : [])]);
        const glyph = idEmoji.get(id);
        if (id.startsWith('noto-') ? glyph !== emojiOf(id) : glyph) other[id] = glyph || 0;
    }
    return { rows, other };
}
// Runs in the browser, from its source text: it can use nothing outside itself.
function readCatalog({ rows, other }, catalog) {
    const icons = {}, emoji = {}, substituted = [];
    for (const [id, revision, pack, gzipBytes, ext = '.svg'] of rows) {
        // Substituted icons name another icon here. Keep their place in the list.
        if (!/^[0-9a-f]{12}$/.test(revision)) { icons[id] = null; substituted.push([id, revision]); continue; }
        icons[id] = { id, url: `images/event-icons/${id}.${revision}${ext}`, revision };
        if (pack) { icons[id].pack = pack; icons[id].gzipBytes = gzipBytes; }
        const glyph = Object.prototype.hasOwnProperty.call(other, id) ? other[id]
            : id.startsWith('noto-') && String.fromCodePoint(...id.slice(5).split('-').map(hex => parseInt(hex, 16)));
        if (glyph) emoji[glyph] = id;
    }
    for (const [id, target] of substituted) icons[id] = icons[target];
    return Object.freeze({ ...catalog, icons, emoji });
}
// What icons are called, for who looks for one (src/js/ui/interestLook.js, which fetches it when it is needed): the
// label of each and those of the icons it stands in for, as "label|label". Before them, where Unicode has an odd name
// or none that one would look for:
const CALLED = { '❤️': 'Red heart', '⭐': 'Star', '🏠': 'House', '🏘️': 'Houses', '🍔': 'Burger', '🍩': 'Donut', '🎁': 'Gift', '🎃': 'Pumpkin', '🎲': 'Dice',
    '🎮': 'Game controller', '🎧': 'Headphones', '💪': 'Muscle', '👓': 'Glasses', '😂': 'Laughing', '🧘': 'Yoga', '🏋️': 'Weight lifter|Gym',
    '🍿': 'Popcorn|Movies', '📚': 'Books|Reading', '🌱': 'Seedling|Plants', '🐾': 'Paw prints|Pets', '💸': 'Money with wings|Cheap' };
const countries = new Intl.DisplayNames(['en'], { type: 'region' });
function wordsOf({ label, emoji = '' }) {
    const points = [...emoji].map(sign => sign.codePointAt(0));
    if (points.length === 2 && points.every(point => point >= 0x1F1E6 && point <= 0x1F1FF)) return `Flag of ${countries.of(String.fromCharCode(...points.map(point => point - 0x1F1E6 + 65)))}`;
    if (label !== label.toUpperCase()) return label; // one of ours
    // In Unicode, "black" and "white" are what is filled and what is an outline
    const words = label.replace(/ EMOJI MODIFIER FITZPATRICK TYPE-[\d-]+/g, '').replace(/ FEMALE SIGN$/, ' WOMAN').replace(/ MALE SIGN$/, ' MAN')
        .replace(/ (?:SIGN|SYMBOL)$/, '').replace(/^(?:(?:NEGATIVE|SQUARED|HEAVY|MEDIUM|BLACK|WHITE) )+(?!(?:HEART|FLOWER|CIRCLE|SQUARE|LARGE|SMALL)\b)/, '');
    return words[0] + words.slice(1).toLowerCase();
}
function namesOf(entries, icons) {
    const names = {};
    for (const entry of entries) {
        const known = names[icons[entry.id].id] ||= [], called = entry.emoji && Object.entries(CALLED).find(([emoji]) => bare(emoji) === bare(entry.emoji));
        for (const words of [...(called ? called[1].split('|') : []), wordsOf(entry)]) if (!known.includes(words)) known.push(words);
    }
    return Object.fromEntries(Object.entries(names).map(([id, known]) => [id, known.join('|')]));
}
function buildIcons({ check = false } = {}) {
    const custom = JSON.parse(fs.readFileSync(path.join(__dirname, 'catalog.json')));
    const noto = JSON.parse(fs.readFileSync(path.join(__dirname, 'noto.json')));
    // Custom icons drawn with a bundled Noto emoji instead of their own art (id -> emoji).
    // The catalog keeps the entry, so saved assignments and reviews are unaffected.
    const substitutions = JSON.parse(fs.readFileSync(path.join(__dirname, 'substitutions.json')));
    if (custom.schema_version !== 1 || noto.schema_version !== 1 || substitutions.schema_version !== 1) throw Error('Unsupported icon catalog');
    const substituted = new Map(Object.entries(substitutions.icons));
    const icons = {}, emoji = {};
    const outputs = new Map();
    const artwork = new Map();
    for (const entry of [...custom.icons, ...noto.icons]) {
        if (!/^[a-z0-9][a-z0-9-]*$/.test(entry.id) || Object.hasOwn(icons, entry.id)) throw Error('Invalid/duplicate icon ID');
        if (!/^(art|noto)\/[a-z0-9_-]+\.(svg|png)$/.test(entry.source)) throw Error('Invalid icon path');
        const bytes = fs.readFileSync(path.join(__dirname, entry.source));
        const ext = path.extname(entry.source);
        if (ext === '.svg') {
            const svg = bytes.toString();
            // Upstream art can use inline paint styles, gradients and local hrefs.
            // Neither provider may reference executable or external content.
            if (!/<svg\s/.test(svg) || !/viewBox="0 0 (?:128 128|1000 1000)"/.test(svg) ||
                /<(?:script|foreignObject|image|text|filter|style|animate|set)\b|\bon\w+\s*=|<!ENTITY/i.test(svg) ||
                /(?:href|src)\s*=\s*["'](?!#)|url\(\s*["']?(?!#)/i.test(svg)) {
                throw Error(`Unsafe or unsupported SVG: ${entry.id}`);
            }
        } else if (!bytes.subarray(0,8).equals(Buffer.from([137,80,78,71,13,10,26,10]))) {
            throw Error(`Invalid PNG: ${entry.id}`);
        }
        if (entry.sha256 && crypto.createHash('sha256').update(bytes).digest('hex') !== entry.sha256) throw Error(`Modified upstream art: ${entry.id}`);
        if (substituted.has(entry.id)) {
            // Resolved below, once every Noto entry is known. The source art was still
            // validated above, so deleting the substitution restores it.
            if (entry.provider !== 'custom') throw Error(`Only custom icons can be substituted: ${entry.id}`);
            icons[entry.id] = null;
            continue;
        }
        const revision = hash(bytes);
        const url = iconUrl(entry.id, revision, ext);
        outputs.set(path.join(root, 'src', url), bytes);
        icons[entry.id] = { id: entry.id, url, revision };
        if (ext === '.svg') artwork.set(entry.id, { revision, svg: bytes.toString('utf8') });
        if (entry.emoji) emoji[entry.emoji] = entry.id;
    }
    for (const [id, glyph] of substituted) {
        const target = typeof glyph === 'string' && emoji[bare(glyph)];
        if (!Object.hasOwn(icons, id) || icons[id] !== null || !target) throw Error(`Invalid icon substitution: ${id}`);
        // The same descriptor object: packs, caches and colors key on the Noto icon's own id.
        icons[id] = icons[target];
    }
    const fallbackId = emoji['📅'];
    if (!fallbackId) throw Error('Missing fallback artwork');
    const fallback = noto.icons.find(e => e.id === fallbackId);
    const fallbackUrl = 'data:image/svg+xml;base64,' + fs.readFileSync(path.join(__dirname, fallback.source)).toString('base64');
    const packConfig = JSON.parse(fs.readFileSync(path.join(__dirname, 'packs.json')));
    // packs.json keeps listing substituted icons, so restoring one needs no pack edit.
    const groups = Object.fromEntries(Object.entries(packConfig.groups || {}).map(([group, ids]) =>
        [group, Array.isArray(ids) ? ids.filter(id => !substituted.has(id)) : ids]));
    const { packs, membership, files } = buildPacks(artwork, { ...packConfig, groups });
    for (const [url, bytes] of files) outputs.set(path.join(root, 'src', url), bytes);
    for (const icon of new Set(Object.values(icons))) {
        if (!membership[icon.id]) continue;
        icon.pack = membership[icon.id];
        icon.gzipBytes = gzipSync(artwork.get(icon.id).svg).length;
    }
    const names = Buffer.from(JSON.stringify(namesOf([...noto.icons, ...custom.icons], icons))), namesUrl = `images/event-icons/names.${hash(names)}.json`;
    outputs.set(path.join(root, 'src', namesUrl), names);
    const revision = hash(JSON.stringify({ icons, emoji, packs }));
    outputs.set(path.join(root, 'src/js/core/eventIconCatalog.js'), Buffer.from(
        '// Generated by config/event-icons/build.cjs. All icons use the same renderer.\n' +
        `const IconCatalog = (${readCatalog})(${JSON.stringify(compactCatalog({ icons, emoji }))},\n` +
        `    ${JSON.stringify({ revision, packs, fallbackId, fallbackUrl, namesUrl })});\n`));
    for (const name of ['LICENSE', 'NOTICE', 'REGION-FLAGS-README.txt']) {
        outputs.set(path.join(root, 'src/images/event-icons', `NOTO-${name}.txt`), fs.readFileSync(path.join(__dirname, 'noto', name)));
    }
    for (const [file, bytes] of outputs) {
        if (check) {
            if (!fs.existsSync(file) || !fs.readFileSync(file).equals(bytes)) throw Error(`Stale icon output: ${file}`);
        } else {
            fs.mkdirSync(path.dirname(file), { recursive: true });
            if (!fs.existsSync(file) || !fs.readFileSync(file).equals(bytes)) fs.writeFileSync(file, bytes);
        }
    }
    // Keep old hashes for clients with an older cached bundle.
    return { icons: Object.keys(icons).length, substituted: substituted.size, revision,
        packs: Object.keys(packs).length, packedIcons: Object.keys(membership).length,
        startupBytes: files.get(packs.startup.url).length };
}
module.exports = { buildIcons, compactCatalog, readCatalog, namesOf };
if (require.main === module) console.log(buildIcons({ check: process.argv.includes('--check') }));
