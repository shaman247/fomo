const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { copyDirSync, shippedSimilarityGenerations } = require('../../../build.js');

test('a production build ships the similarity generations in use, not the archive', () => {
    const root = fs.mkdtempSync(path.join(os.tmpdir(), 'build-output-'));
    try {
        const model = path.join(root, 'similarity'), state = path.join(root, 'publications.json');
        const write = (file, value) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, JSON.stringify(value)); };
        for (const generation of ['a', 'b', 'c', 'd']) write(path.join(model, generation, 'core.json'), {});
        const shipped = () => [...shippedSimilarityGenerations(model, state)].sort();
        assert.deepEqual(shipped(), []); // a fork without a model
        write(path.join(model, 'manifest.json'), { generation: 'd' });
        assert.deepEqual(shipped(), ['d']);
        // d is a candidate that is not published yet; c is served and b is its rollback.
        write(state, { publications: [{ generation: 'b', previous: 'a' }, { generation: 'c', previous: 'b' }] });
        assert.deepEqual(shipped(), ['b', 'c', 'd']);

        copyDirSync(root, path.join(root, '..', path.basename(root) + '-out'), file => file === path.join(model, 'a'));
        assert.deepEqual(fs.readdirSync(`${root}-out/similarity`).sort(), ['b', 'c', 'd', 'manifest.json']);
    } finally {
        fs.rmSync(root, { recursive: true, force: true });
        fs.rmSync(`${root}-out`, { recursive: true, force: true });
    }
});

test('the transit files of the city configs have what the map reads from them', () => {
    const folder = path.join(__dirname, '../../../config/transit'), COLOR = /^#[0-9a-f]{6}$/i;
    for (const file of fs.existsSync(folder) ? fs.readdirSync(folder).filter(name => name.endsWith('.json')) : []) {
        const { systems, lines, stations } = JSON.parse(fs.readFileSync(path.join(folder, file)));
        for (const [id, { name, kind, badge, color, routes = {} }] of Object.entries(systems)) {
            assert.ok(name && ['metro', 'rail', 'ferry'].includes(kind) && ['routes', 'dots', undefined].includes(badge), `${file}: ${id}`);
            assert.ok([color, ...Object.values(routes)].filter(Boolean).every(value => COLOR.test(value)), `${file}: colors of ${id}`);
        }
        for (const { properties: { c, o, s } } of lines.features) assert.ok(COLOR.test(c) && Number.isFinite(o) && systems[s], `${file}: a line of ${s}`);
        for (const [name, lng, lat, system, routes] of stations) {
            const { badge, color, routes: colors = {} } = systems[system];
            assert.ok(name && Math.abs(lng) <= 180 && Math.abs(lat) <= 90 && routes.length, `${file}: ${name}`);
            // Every badge needs a color
            assert.ok(badge || color ? routes.every(route => !badge || colors[route]) : colors[routes[0]], `${file}: badges of ${name}`);
            assert.ok(badge !== 'dots' || color, `${file}: ${system}`);
        }
    }
});
