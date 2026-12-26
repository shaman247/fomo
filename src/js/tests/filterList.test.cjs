const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ isPhone = true } = {}) {
    const document = createUiDocument(), proto = Object.getPrototypeOf(document.createElement('div'));
    Object.defineProperty(proto, 'previousElementSibling', { configurable: true, get() { const all = this.parentNode.children; return all[all.indexOf(this) - 1] || null; } });
    proto.toggleAttribute = function (name, on) { if (on) this.setAttribute(name, ''); else this.removeAttribute(name); };
    proto.scrollIntoView = () => {};
    const events = [];
    proto.dispatchEvent = function (event) { events.push([this.id, event.newState]); };
    const add = (tag, id, parent = document.body) => { const element = Object.assign(document.createElement(tag), { id }); parent.append(element); return element; };
    const bar = add('div', 'filter-panel');
    const button = add('button', 'filters-button', bar), count = document.createElement('span');
    count.className = 'filters-button-count';
    button.append(count);
    const date = add('input', 'date-picker', bar), controls = add('div', 'controls', bar);
    date.value = 'Today';
    for (const kind of ['time', 'format', 'neighborhood', 'tag', 'venue']) {
        const field = add('button', `${kind}-selector-button`, controls), text = document.createElement('span');
        text.textContent = `All ${kind}`;
        field.append(text);
        add('div', `${kind}-selector-panel`, controls).setAttribute('popover', '');
    }
    const clear = add('button', 'clear-filters-btn', bar);
    clear.hidden = true;
    const list = add('div', 'filter-list'), calendar = add('div', 'calendar'), shown = [];
    const media = { matches: isPhone, addEventListener: (type, fn) => { media.change = fn; } };
    const toggle = newState => {
        if ((list.dataset.open === 'true') === (newState === 'open')) return;
        list.dataset.open = newState === 'open';
        list.dispatch('beforetoggle', { newState });
    };
    const { FilterList } = load([['ui/filterList.js', 'FilterList']], {
        document, window: { matchMedia: () => media }, Event: class { constructor(type) { this.type = type; } },
        PopoverSupport: { isOpen: element => element.dataset.open === 'true', show: () => toggle('open'), hide: () => toggle('closed') },
        UIManager: { getCalendar: () => calendar, showDockedCalendar: isOpen => shown.push(isOpen) }
    });
    const marks = [];
    FilterList.init({ onToggle: () => marks.push(FilterList.unfolded()) });
    const rows = () => list.querySelectorAll('.filter-list-row'), row = kind => list.querySelector(`[data-kind="${kind}"]`);
    return { FilterList, document, list, rows, row, button, count, clear, calendar, controls, media, events, marks, shown, toggle, field: FilterList.fieldOf };
}

test('on a phone the menus move into the rows of the list, and back on a wide screen', () => {
    const { FilterList, row, controls, calendar, media, document } = setup();
    const menu = FilterList.menuOf('format');
    assert.equal(FilterList.isDocked(), true);
    assert.equal(menu.closest('[data-kind="format"]'), row('format'));
    assert.deepEqual([menu.hasAttribute('popover'), menu.getAttribute('role')], [false, 'group']);
    assert.equal(calendar.closest('[data-kind="date"]'), row('date'));

    media.matches = false;
    media.change();
    assert.equal(FilterList.isDocked(), false);
    assert.deepEqual(controls.children.map(el => el.id).slice(2, 4), ['format-selector-button', 'format-selector-panel'], 'beside its button again');
    assert.deepEqual([menu.hasAttribute('popover'), menu.getAttribute('role')], [true, 'dialog']);
    assert.equal(calendar.parentNode, document.body);
    const wide = setup({ isPhone: false });
    assert.equal(wide.FilterList.menuOf('format').parentNode, wide.controls);
});

test('one filter is unfolded at a time, and its menu is told', () => {
    const { FilterList, row, events, marks, shown, button, toggle } = setup();
    toggle('open');
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    const press = kind => row(kind).children[0].click(), isOpen = kind => [row(kind).children[0].getAttribute('aria-expanded'), row(kind).children[1].hidden];
    press('time');
    assert.deepEqual([FilterList.unfolded(), isOpen('time')], ['time', ['true', false]]);
    press('tag');
    assert.deepEqual([isOpen('time'), isOpen('tag')], [['false', true], ['true', false]]);
    assert.deepEqual(events, [['time-selector-panel', 'open'], ['time-selector-panel', 'closed'], ['tag-selector-panel', 'open']]);
    press('date');
    press('date');
    assert.deepEqual([FilterList.unfolded(), shown], ['', [true, false]]);
    FilterList.open('venue');
    toggle('closed');
    assert.equal(FilterList.unfolded(), '', 'the list opens folded the next time');
    assert.deepEqual(marks, ['time', 'tag', 'date', '', 'venue', '']);
});

test('each row says what its filter is set to, and the button how many are on', () => {
    const { FilterList, list, row, field, count, button, clear } = setup();
    const done = () => list.querySelector('.filter-list-done').textContent;
    FilterList.paint('353 events');
    assert.equal(row('date').children[0].textContent, 'DateToday');
    assert.equal(row('format').children[0].textContent, 'KindAll format');
    assert.deepEqual([count.textContent, button.getAttribute('aria-label'), done()], ['', 'Filters', 'Show 353 events']);
    assert.equal(list.querySelector('.filter-list-clear').hidden, true);

    field('format').classList.add('is-on');
    field('format').children[0].textContent = 'Concerts';
    clear.hidden = false;
    FilterList.paint('No events');
    assert.equal(row('format').children[0].textContent, 'KindConcerts');
    assert.equal(row('format').children[0].classList.contains('is-on'), true);
    assert.deepEqual([count.textContent, button.getAttribute('aria-label'), done()], ['1', 'Filters, 1 on', 'Show the map']);
    assert.equal(list.querySelector('.filter-list-clear').hidden, false);
});

test('Clear clears, and hands its focus to the button that stays', () => {
    const { document, list, clear, toggle } = setup();
    let cleared = 0;
    clear.addEventListener('click', () => cleared++);
    toggle('open');
    list.querySelector('.filter-list-clear').click();
    assert.equal(cleared, 1);
    assert.equal(document.activeElement, list.querySelector('.filter-list-done'));
    document.activeElement.click();
    assert.equal(list.dataset.open, 'false');
});
