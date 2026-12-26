const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createDocument } = require('./helpers/miniDom.cjs');

/** The four filter panels on one page. `rows()` counts what a panel has built. */
function setup({ formatLabels, style = {} } = {}) {
    const document = createDocument();
    const context = vm.createContext({
        console, document, __CITY__: { filterRoots: { tag: ['Music', 'Art'], venue: ['Venue'] } },
        window: { addEventListener() {}, innerWidth: 1000, innerHeight: 700 },
        getComputedStyle: () => style
    });
    for (const file of ['core/utils.js', 'tags/tagStateManager.js', 'ui/formatSelector.js', 'ui/neighborhoodSelector.js', 'ui/tagSelector.js']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, '..', file), 'utf8'), context);
    }
    const get = name => vm.runInContext(name, context);
    const states = {};
    get('TagStateManager').updateAllTagVisuals = () => {};
    get('TagStateManager').init({ tagStates: states });
    const panels = {};
    for (const id of ['format', 'neighborhood', 'tag', 'venue']) {
        const button = document.createElement('button'), panel = document.createElement('div');
        button.id = `${id}-selector-button`;
        button.append(document.createElement('span'));
        panel.id = `${id}-selector-panel`;
        document.body.append(button, panel);
        panels[id] = { button, panel, rows: () => panel.querySelectorAll('label').length,
            row: name => panel.querySelectorAll('label').find(label => label.textContent.startsWith(name))?.querySelector('input'),
            toggle: newState => panel.dispatch('beforetoggle', { newState }) };
    }
    const tree = { Music: ['Jazz', 'Rock'], Art: ['Painting'], Venue: ['Bar'] };
    const names = ['Music', 'Jazz', 'Rock', 'Art', 'Painting', 'Venue', 'Bar'];
    const changes = [];
    const onChange = id => () => changes.push(id);
    const Format = get('FormatSelector'), Area = get('NeighborhoodSelector'), Tag = get('TagSelector'), Venue = get('VenueSelector');
    Format.init({ Performance: ['Concert', 'Theater'], Social: ['Party'] }, null, onChange('format'), formatLabels);
    Area.init({ North: ['Hill', 'Valley'] }, ['North', 'Hill', 'Valley'], null, onChange('area'));
    Tag.init({ childrenOf: tree, names, onChange: onChange('tag') });
    Venue.init({ childrenOf: tree, names, onChange: onChange('venue') });
    const events = [{ id: 1, event_type: 'Concert', tags: ['Music', 'Jazz', 'North', 'Hill', 'Venue', 'Bar'] },
        { id: 2, event_type: 'Party', tags: ['Music', 'Rock', 'North', 'Valley', 'Venue'] }];
    const count = list => [Format, Area, Tag, Venue].forEach(s => s.updateCounts(list));
    return { document, panels, states, changes, events, count, Format, Area, Tag, Venue };
}
const change = (input, checked = !input.checked) => { input.checked = checked; input.dispatch('change'); };

test('a closed panel builds no rows, however often the counts change', () => {
    const h = setup();
    h.count(h.events); h.count([h.events[0]]); h.count(h.events);
    for (const [id, { rows, toggle }] of Object.entries(h.panels)) {
        assert.equal(rows(), 0, id);
        toggle('open');
        assert.ok(rows() > 0, id);
        toggle('closed');
        const built = rows();
        h.count([h.events[0]]);
        assert.equal(rows(), built, `${id} keeps its old rows until it opens again`);
        h.count(h.events);
    }
});

test('a panel that opens shows the counts and the selection of that moment', () => {
    const h = setup();
    const { row, toggle } = h.panels.tag;
    h.count(h.events);
    toggle('open');
    assert.ok(row('Music'));
    assert.equal(row('Art'), undefined);
    toggle('closed');
    h.count([{ id: 3, tags: ['Art'] }]);
    h.states.Art = 'selected';
    h.Tag.refresh();
    toggle('open');
    assert.equal(row('Music'), undefined);
    assert.equal(row('Art').checked, true);

    h.panels.neighborhood.toggle('open');
    h.panels.neighborhood.toggle('closed');
    h.count(h.events);
    h.Area.setSelection(['Hill']);
    h.panels.neighborhood.toggle('open');
    assert.equal(h.panels.neighborhood.row('North').indeterminate, true);
});

test('the button follows the selection while the panel is closed', () => {
    const h = setup();
    const label = id => [h.panels[id].button.querySelector('span').textContent, h.panels[id].button.getAttribute('aria-label')];
    assert.deepEqual(label('format'), ['All Events', 'Event formats: All Events']);
    h.Format.toggleSole('Concert');
    h.Area.setSelection(['Hill']);
    h.states.Jazz = 'forbidden';
    h.Tag.refresh();
    assert.deepEqual(label('format'), ['Concert', 'Event formats: Concert']);
    assert.deepEqual(label('neighborhood'), ['Hill', 'Neighborhoods: Hill']);
    assert.deepEqual(label('tag'), ['Exclude Jazz', 'Tags: Exclude Jazz']);
    assert.deepEqual(label('venue'), ['All Venues', 'Venues: All Venues']);
    h.panels.tag.toggle('open');
    assert.equal(h.panels.tag.button.getAttribute('aria-expanded'), 'true');
});

test('format rows, the button and the panel width use the label people read', () => {
    const style = { paddingLeft: '0px', paddingRight: '0px', columnGap: '0px', width: '0px', borderLeftWidth: '0px', borderRightWidth: '0px' };
    const width = h => { h.count(h.events); h.panels.format.toggle('open'); return parseFloat(h.panels.format.panel.style.width); };
    const plain = setup({ style }), plainWidth = width(plain);
    const h = setup({ style, formatLabels: { Concert: 'Live music on a stage' } });
    assert.equal(width(h) - plainWidth, ('Live music on a stage'.length - 'Performance'.length) * 8, 'the longest text sets the width');
    const { format } = h.panels;
    change(format.row('Performance'), true);
    format.panel.querySelectorAll('button').find(b => b.getAttribute('aria-label') === 'Expand Performance').click();
    assert.equal(format.row('Concert'), undefined);
    change(format.row('Live music on a stage'), false);
    assert.deepEqual([...h.Format.selection()], ['Theater']);
    h.Format.toggleSole('Concert');
    assert.equal(format.button.querySelector('span').textContent, 'Live music on a stage');
    assert.equal(format.button.getAttribute('aria-label'), 'Event formats: Live music on a stage');
});

test('checkboxes change the filters and each other', () => {
    const h = setup();
    h.count(h.events);
    for (const { toggle } of Object.values(h.panels)) toggle('open');
    const { format, neighborhood, tag } = h.panels;

    assert.equal(format.row('Performance').checked, false, 'only All Events is ticked at first');
    change(format.row('Performance'), true);
    assert.deepEqual([...h.Format.selection()], ['Concert', 'Theater']);
    assert.equal(format.row('All Events').indeterminate, true);
    change(format.row('All Events'), true);
    assert.equal(h.Format.selection(), null);
    assert.equal(format.row('Performance').checked, false);
    change(format.row('All Events'), false);
    assert.equal(format.row('All Events').checked, true, 'all events cannot be unticked, only narrowed');

    change(neighborhood.row('North'), true);
    assert.equal(h.Area.selection(), null, 'every area is everywhere');
    assert.equal(neighborhood.row('Everywhere').checked, true);

    change(tag.row('Music'), true);
    assert.equal(h.states.Music, 'selected');
    assert.equal(tag.panel.querySelectorAll('.tag-selector-active label').length, 1);
    tag.row('Music').dispatch('contextmenu');
    assert.equal(h.states.Music, 'required');
    assert.match(tag.panel.querySelector('.tag-selector-active').textContent, /Required/);
    change(tag.row('All Tags'), true);
    assert.equal(h.states.Music, 'unselected');
    assert.deepEqual([...new Set(h.changes)], ['format', 'area', 'tag']);
});

test('groups build their children when first opened, and stay open through a redraw', () => {
    const h = setup();
    h.count(h.events);
    for (const id of ['format', 'neighborhood', 'tag']) {
        const { panel, row, toggle } = h.panels[id];
        const child = { format: 'Concert', neighborhood: 'Hill', tag: 'Jazz' }[id];
        toggle('open');
        assert.equal(row(child), undefined, id);
        const fold = () => panel.querySelector('.format-selector-disclosure');
        assert.equal(fold().getAttribute('aria-expanded'), 'false');
        fold().click();
        assert.ok(row(child));
        const list = panel.querySelector('.format-selector-children');
        assert.equal(fold().getAttribute('aria-controls'), list.id);
        assert.equal(list.hidden, false);
        fold().focus();
        h.count([h.events[0]]);
        assert.ok(row(child), 'still open with new counts');
        assert.equal(h.document.activeElement, fold(), 'and focus stays on the same control');
        h.count(h.events);
        fold().click();
        assert.equal(panel.querySelector('.format-selector-children').hidden, true);
    }
});

test('searching keeps the search box itself, and opens the groups that match', () => {
    const h = setup();
    h.count(h.events);
    const { panel, row, toggle } = h.panels.tag;
    toggle('open');
    const search = panel.querySelector('input');
    assert.equal(search.type, 'search');
    search.focus();
    search.value = 'jaz';
    search.dispatch('input');
    assert.ok(row('Jazz'));
    assert.equal(row('Rock'), undefined);
    h.count([h.events[0]]);
    assert.equal(panel.querySelector('input'), search);
    assert.equal(h.document.activeElement, search);
    const checked = row('Jazz');
    checked.focus();
    change(checked, true);
    assert.equal(h.document.activeElement.checked, true, 'focus stays on the row that was ticked');
    search.value = 'nothing';
    search.dispatch('input');
    assert.equal(panel.querySelector('.selector-empty-message').textContent, 'No matching tags');
});
