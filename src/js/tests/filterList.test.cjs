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
    const clear = add('button', 'clear-filters-btn', bar), save = add('button', 'save-filters-btn', bar);
    clear.hidden = save.hidden = true;
    for (const id of ['filter-container', 'headline']) add('div', id).getBoundingClientRect = () => ({ bottom: id === 'headline' ? 60 : 50 });
    const list = add('div', 'filter-list'), calendar = add('div', 'calendar'), shown = [];
    const media = { matches: isPhone, addEventListener: (type, fn) => { media.change = fn; } };
    const toggle = newState => {
        if ((list.dataset.open === 'true') === (newState === 'open')) return;
        list.dataset.open = newState === 'open';
        list.dispatch('beforetoggle', { newState });
    };
    const timers = [], sizes = { of: [] };
    const { FilterList } = load([['ui/filterList.js', 'FilterList']], {
        setTimeout: fn => timers.push(fn), clearTimeout: id => { if (id) timers[id - 1] = null; },
        ResizeObserver: class { constructor(fn) { sizes.change = fn; } observe(el) { sizes.of.push(el); } },
        document, window: { matchMedia: () => media }, Event: class { constructor(type) { this.type = type; } },
        PopoverSupport: { isOpen: element => element.dataset.open === 'true', show: () => toggle('open'), hide: () => toggle('closed') },
        UIManager: { getCalendar: () => calendar, showDockedCalendar: isOpen => shown.push(isOpen) }
    });
    const marks = [];
    FilterList.init({ onToggle: () => marks.push(FilterList.unfolded()) });
    const rows = () => list.querySelectorAll('.filter-list-row'), row = kind => list.querySelector(`[data-kind="${kind}"]`);
    return { FilterList, document, list, rows, row, button, count, clear, save, calendar, controls, media, events, marks, shown, toggle, timers, sizes, field: FilterList.fieldOf };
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
    assert.equal(row('format').children[0].textContent, 'FormatAll format');
    assert.deepEqual([count.textContent, button.getAttribute('aria-label'), done()], ['', 'Filters', 'Show 353 events']);
    assert.equal(list.querySelector('.filter-list-clear').hidden, true);

    field('format').classList.add('is-on');
    field('format').children[0].textContent = 'Concerts';
    clear.hidden = false;
    FilterList.paint('No events');
    assert.equal(row('format').children[0].textContent, 'FormatConcerts');
    assert.equal(row('format').children[0].classList.contains('is-on'), true);
    assert.deepEqual([count.textContent, button.getAttribute('aria-label'), done()], ['1', 'Filters, 1 on', 'Show the map']);
    assert.deepEqual(['clear', 'save'].map(name => list.querySelector(`.filter-list-${name}`).hidden), [false, true], 'not all can be saved');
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

test('Save closes the list, and saves', () => {
    const { list, save, toggle } = setup();
    let saved = 0;
    save.addEventListener('click', () => saved++);
    toggle('open');
    assert.equal(list.style['--filter-list-top'], '65px', 'it begins below the headline');
    list.querySelector('.filter-list-save').click();
    assert.deepEqual([saved, list.dataset.open], [1, 'false']);
});

test('the filter that is typed in gets the whole list, until the tap that leaves it has landed', () => {
    const { FilterList, document, list, toggle, timers } = setup();
    toggle('open');
    FilterList.open('neighborhood');
    const search = Object.assign(document.createElement('input'), { className: 'neighborhood-search' });
    FilterList.menuOf('neighborhood').append(search);
    const isTyping = () => list.classList.contains('is-typing'), runTimers = () => timers.splice(0).forEach(fn => fn?.());

    list.dispatch('focusin', { target: search });
    assert.equal(isTyping(), true);
    list.dispatch('focusout', { target: search });
    assert.equal(isTyping(), true, 'nothing moves under the finger');
    list.dispatch('focusin', { target: search });
    runTimers();
    assert.equal(isTyping(), true, 'it was only a moment');
    list.dispatch('focusout', { target: search });
    runTimers();
    assert.equal(isTyping(), false);

    list.dispatch('focusin', { target: search });
    FilterList.open('tag');
    assert.equal(isTyping(), false, 'another filter starts with the whole list in view');
});

test('a list longer than the screen ends in the middle of a row, whatever the month', () => {
    const { FilterList, list, row, toggle, sizes } = setup();
    const spare = () => list.style['--filter-list-spare'] || '';
    /** The date filter this high at 100px, the others 42px high below it, and the foot at `end`. */
    const lay = (height, end) => {
        let top = 100;
        for (const kind of FilterList.KINDS) {
            const box = { top, height: kind === 'date' ? height : 42 };
            row(kind).getBoundingClientRect = () => box;
            top += box.height + 4;
        }
        list.querySelector('.filter-list-foot').getBoundingClientRect = () => ({ top: end });
        Object.assign(list, { scrollTop: 0, scrollHeight: top, clientHeight: end });
        sizes.change();
        return spare();
    };
    toggle('open');
    FilterList.open('date');
    assert.ok(FilterList.KINDS.every((kind, i) => sizes.of[i] === row(kind).children[1]), 'each filter tells when its size changes');
    assert.equal(lay(300, 700), '', 'all in view');
    assert.equal(lay(400, 570), '', 'the second row below it is cut already');
    assert.equal(lay(400, 550), '22px', 'between two rows');
    assert.equal(lay(400, 546), '18px');
    assert.equal(lay(400, 540), '12px', 'nearly all of a row is seen');
    assert.equal(lay(400, 502), '20px', 'the calendar itself ends there: through its last week');
    assert.equal(lay(400, 570), '', 'and back');
    lay(400, 546);
    FilterList.open('time');
    sizes.change();
    assert.equal(spare(), '', 'the other menus shrink to fit');
});

test('a menu longer than its room ends in the middle of a row, too', () => {
    const { FilterList, document, list, sizes } = setup();
    const menu = FilterList.menuOf('format'), spare = () => list.style['--filter-list-spare'] || '';
    /** Rows 38px high from 100px down, each `folded` one without a height, in a menu that ends at `end`. */
    const lay = (count, end, { folded = [], scrollTop = 0 } = {}) => {
        let top = 100 - scrollTop;
        menu.replaceChildren(...Array.from({ length: count }, (_, i) => {
            const row = document.createElement('label'), box = folded.includes(i) ? { top: 0, height: 0 } : { top, height: 38 };
            row.getBoundingClientRect = () => box;
            top += box.height;
            return row;
        }));
        menu.getBoundingClientRect = () => ({ bottom: end });
        Object.assign(menu, { scrollTop, scrollHeight: top + scrollTop - 100, clientHeight: end - 100 });
        sizes.change();
        return spare();
    };
    Object.assign(list, { scrollHeight: 600, clientHeight: 600 });
    lay(13, 405);
    assert.equal(spare(), '', 'nothing is unfolded');
    FilterList.open('format');
    assert.equal(spare(), '19px', 'at once, not only when its size changes');
    assert.equal(lay(8, 405), '', 'all in view');
    assert.equal(lay(13, 553), '15px', 'only the last row is missing');
    assert.equal(lay(13, 385), '', 'cut already');
    assert.equal(lay(13, 405, { scrollTop: 100 }), '19px', 'by where it starts, not by where it is now');
    assert.equal(lay(14, 405, { folded: [13] }), '19px', 'a folded group has no rows there');
    list.scrollHeight = 700;
    assert.equal(lay(13, 405), '', 'the list scrolls: the menu has its least height');
    list.scrollHeight = 600;
    list.classList.add('is-typing');
    assert.equal(lay(13, 405), '', 'it does not jump while one types');
    list.classList.remove('is-typing');
    lay(13, 405);
    FilterList.close();
    assert.equal(spare(), '');
});
