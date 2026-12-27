const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

const FULL = 0.72;

function setup({ mobile = true, searchBottom = 0 } = {}) {
    const document = createUiDocument();
    const make = (className, id) => Object.assign(document.createElement('div'), { className, id: id || '' });
    const sheet = make('sheet-collapsed', 'sheet');
    const nav = make('sheet-nav'), back = document.createElement('button'), label = document.createElement('span');
    back.className = 'sheet-back';
    back.append(label);
    const [previous, next] = ['previous', 'next'].map(step => {
        const button = document.createElement('button');
        button.className = 'sheet-step';
        button.dataset.step = step;
        return button;
    });
    nav.append(back, previous, next);
    const grip = make('sheet-drag-area'), content = make('sheet-content');
    const browse = make('', 'tags-wrapper'), detail = make('sheet-detail');
    const toggle = make('', 'list-toggle');
    const results = make('', 'results-container');
    results.scrollTop = 0;
    browse.append(results);
    content.append(browse, detail);
    sheet.append(grip, nav, content);
    document.body.append(toggle, sheet);
    for (const el of [sheet, detail]) el.offsetHeight = 16;
    const shown = [], pushes = [], fired = [], snaps = [], clock = { now: 0 }, list = { steps: null, name: 'List' };
    if (searchBottom) document.body.append(Object.assign(make('', 'omni-search-input'), { getBoundingClientRect: () => ({ bottom: searchBottom }) }));
    const ctx = load([['ui/sheet.js', 'Sheet']], {
        document, Date: class extends Date { static now() { return clock.now; } },
        window: { innerHeight: 800, addEventListener() {} },
        Utils: { isMobileLayout: () => mobile, SafeStorage: { removeItem() {} } },
        HistoryManager: { push: () => pushes.push(1) },
        MapManager: { clearActiveState() {} }, Motion: { slideCard() {} }
    });
    ctx.Sheet.init({ onToggle: (visible, { opened } = {}) => shown.push(!visible ? 'closed' : opened ? 'opened' : 'uncovered'), onSnap: () => snaps.push(ctx.Sheet.getCurrentSnap()), getSteps: () => list.steps, getBrowseName: () => list.name });
    ctx.Sheet.setMap({ fire: type => fired.push(type) });
    const openVenue = key => ctx.Sheet.openDetail(key, {}, document.createElement('div'));
    const showing = () => detail.style.display === 'block' ? 'venue' : 'browse';
    return { S: ctx.Sheet, document, sheet, grip, content, browse, results, detail, toggle, shown, pushes, fired, snaps, clock, openVenue, showing, nav: { back, label, previous, next }, list };
}

test('search results come in front of an open venue, and the venue comes back after', () => {
    const { S, openVenue, showing, fired } = setup();
    openVenue('a');
    assert.equal(showing(), 'venue');
    assert.equal(S.isBrowseVisible(), false);
    S.showResultsOverDetail(true);
    assert.equal(showing(), 'browse');
    assert.equal(S.isBrowseVisible(), true);
    assert.equal(S.isDetailMode(), true, 'the venue stays open behind the results');
    S.showResultsOverDetail(false);
    assert.equal(showing(), 'venue');
    assert.deepEqual(fired, ['popupopen'], 'nothing was closed or reopened');
});

test('picking a result opens it over the results, also when it is the venue behind them', () => {
    const { S, openVenue, showing } = setup();
    openVenue('a');
    S.showResultsOverDetail(true);
    openVenue('a');
    assert.equal(showing(), 'venue');
    S.showResultsOverDetail(true);
    openVenue('b');
    assert.equal(showing(), 'venue');
    assert.equal(S.getCurrentLocationKey(), 'b');
    S.closeDetail();
    assert.equal(showing(), 'browse');
    S.showResultsOverDetail(true); // no venue: nothing to cover
    openVenue('c');
    assert.equal(showing(), 'venue');
});

test('the sheet opening is told apart from a venue closing in front of the list', () => {
    const { S, openVenue, shown } = setup();
    S.open();
    assert.deepEqual(shown, ['opened']);
    openVenue('a');
    S.closeDetail();
    assert.deepEqual(shown, ['opened', 'uncovered']);
    S.dismissToMini();
    S.dismissToMini();
    assert.deepEqual(shown, ['opened', 'uncovered', 'closed'], 'closing is told once');
    const desktop = setup({ mobile: false });
    desktop.S.open();
    desktop.S.close();
    desktop.S.close();
    assert.deepEqual(desktop.shown, ['opened', 'closed']);
});

test('a closed sheet leaves nothing in the tab order, except the grip on phones', () => {
    const phone = setup();
    assert.equal(phone.content.inert, true);
    assert.equal(phone.sheet.inert, false);
    phone.S.open();
    assert.equal(phone.content.inert, false);
    phone.S.dismissToMini();
    assert.equal(phone.content.inert, true);

    const desktop = setup({ mobile: false });
    assert.equal(desktop.sheet.inert, true);
    desktop.S.open();
    assert.equal(desktop.sheet.inert, false);
    desktop.S.close();
    assert.equal(desktop.sheet.inert, true);
});

test('the grip works from the keyboard, and Escape steps back out', () => {
    const { S, document, grip, detail, openVenue, showing, pushes } = setup();
    assert.equal(grip.tabIndex, 0);
    assert.equal(grip.dispatch('keydown', { key: 'Enter' }).defaultPrevented, true);
    assert.equal(S.isOpen(), true);
    assert.equal(grip.getAttribute('aria-expanded'), 'true');
    openVenue('a');
    detail.dispatch('keydown', { key: 'Escape' });
    assert.equal(showing(), 'browse');
    assert.equal(S.isOpen(), true);
    detail.dispatch('keydown', { key: 'Escape' });
    assert.equal(S.isOpen(), false);
    assert.equal(document.activeElement, grip);
    assert.equal(pushes.length, 2);
});

test('the number of events opens and closes the desktop list, and says what it holds', () => {
    const { S, toggle } = setup({ mobile: false });
    assert.equal(toggle.getAttribute('aria-expanded'), 'false');
    toggle.click();
    assert.equal(S.isOpen(), true);
    assert.equal(toggle.getAttribute('aria-expanded'), 'true');
    S.setListLabel('353 events');
    assert.equal(toggle.textContent, '353 events');
    assert.equal(toggle.getAttribute('aria-label'), 'Event list: 353 events');
    toggle.click();
    assert.equal(S.isOpen(), false);
    assert.equal(toggle.getAttribute('aria-expanded'), 'false');
});

test('Escape closes the desktop list and returns to its button', () => {
    const { S, document, toggle, browse } = setup({ mobile: false });
    toggle.click();
    browse.dispatch('keydown', { key: 'Escape', defaultPrevented: true });
    assert.equal(S.isOpen(), true, 'a key something else has used is left alone');
    browse.dispatch('keydown', { key: 'Escape' });
    assert.equal(S.isOpen(), false);
    assert.equal(document.activeElement, toggle);
    toggle.click();
    toggle.dispatch('keydown', { key: 'Escape' });
    assert.equal(S.isOpen(), false, 'also from the button, where the focus still is');
});

test('only opening from closed counts as a new opening', () => {
    const { S, openVenue } = setup();
    const start = S.getOpenCount();
    S.open();
    openVenue('a');
    S.closeDetail();
    S.showResultsOverDetail(true);
    S.open();
    assert.equal(S.getOpenCount(), start + 1);
    S.close();
    S.open();
    assert.equal(S.getOpenCount(), start + 2);
});

test('typing raises the sheet clear of the keyboard, and it comes down again only for that', () => {
    const { S, sheet, openVenue, snaps } = setup({ searchBottom: 50 });
    S.raiseForTyping();
    assert.equal(S.getCurrentSnap(), FULL);
    assert.equal(sheet.style.height, '680px', 'higher than a reader can pull it');
    S.lowerAfterTyping();
    assert.equal(S.getCurrentSnap(), S.SNAP_PEEK, 'the map is back in view above the results');
    assert.deepEqual(snaps, [FULL, S.SNAP_PEEK], 'each time another part of the map is in view');

    S.snapTo(FULL);
    S.raiseForTyping();
    assert.equal(sheet.style.height, '680px');
    S.lowerAfterTyping();
    assert.deepEqual([S.getCurrentSnap(), sheet.style.height], [FULL, '576px'], 'who had it there keeps it there');

    S.snapTo(S.SNAP_PEEK);
    S.raiseForTyping();
    openVenue('a');
    assert.equal(S.getCurrentSnap(), S.SNAP_PEEK, 'a picked result shows where it is');

    const desktop = setup({ mobile: false });
    desktop.S.raiseForTyping();
    assert.equal(desktop.S.isOpen(), false);
});

test('at its highest the sheet leaves the search box free in a low window', () => {
    const { S, sheet } = setup({ searchBottom: 200 });
    S.raiseForTyping();
    assert.equal(sheet.style.height, '594px');
});

test('a card is dragged by its head: up, and down one stop at a time', () => {
    const { S, document, sheet, detail, clock, showing } = setup();
    Object.defineProperty(sheet, 'offsetHeight', { configurable: true, get: () => parseFloat(sheet.style.height) || 16 });
    const card = document.createElement('div'), head = document.createElement('div'), text = document.createElement('p');
    head.className = 'event-card-head';
    card.append(head, text);
    S.openDetail('a', {}, card);
    const drag = (target, from, to, ms = 200) => {
        const at = (x, y) => ({ touches: [{ clientX: x, clientY: y }], changedTouches: [{ clientX: x, clientY: y }] });
        target.dispatch('touchstart', at(...from));
        for (let i = 1; i <= 4; i++) {
            clock.now += ms / 4;
            target.dispatch('touchmove', at(from[0] + (to[0] - from[0]) * i / 4, from[1] + (to[1] - from[1]) * i / 4));
        }
        target.dispatch('touchend', at(...to));
    };
    drag(text, [100, 600], [100, 200]);
    assert.equal(S.getCurrentSnap(), S.SNAP_PEEK, 'the text of the card scrolls, it drags nothing');
    drag(head, [100, 450], [100, 200]);
    assert.equal(S.getCurrentSnap(), FULL);
    drag(head, [100, 250], [100, 420]);
    assert.deepEqual([S.getCurrentSnap(), showing()], [S.SNAP_PEEK, 'venue'], 'a quick swipe down from the top stops halfway');
    drag(head, [100, 450], [100, 650]);
    assert.equal(S.isDetailMode(), false, 'the next one closes it');

    S.openDetail('b', {}, card);
    drag(head, [40, 450], [300, 460]);
    assert.equal(S.isDetailMode(), false, 'sideways is still the swipe that dismisses it');
});

test('the sheet does not cover the map by accident: one stop at a time, and to the top only by going there', () => {
    const { S, sheet, grip, clock } = setup();
    Object.defineProperty(sheet, 'offsetHeight', { configurable: true, get: () => parseFloat(sheet.style.height) || 38 });
    let highest;
    const pull = (from, to, ms) => {
        highest = 0;
        grip.dispatch('touchstart', { touches: [{ clientX: 200, clientY: from }] });
        for (let i = 1; i <= 4; i++) {
            clock.now += ms / 4;
            grip.dispatch('touchmove', { touches: [{ clientX: 200, clientY: from + (to - from) * i / 4 }] });
            highest = Math.max(highest, parseFloat(sheet.style.height));
        }
        grip.dispatch('touchend', { touches: [] });
        return S.getCurrentSnap();
    };
    assert.equal(pull(780, 60, 100), S.SNAP_PEEK, 'a long swipe up from closed');
    assert.ok(highest < 800 * FULL, 'and it does not go up there meanwhile');
    assert.equal(pull(410, 330, 60), S.SNAP_PEEK, 'a quick short one');
    assert.equal(pull(410, 290, 60), FULL, 'most of the way');
    assert.equal(sheet.style.height, '576px', 'some of the map stays in view');
    assert.equal(pull(230, 260, 2000), FULL, 'a little down springs back');
    assert.equal(pull(230, 400, 2000), S.SNAP_PEEK);
    assert.equal(pull(410, 700, 2000), 0);
    assert.equal(pull(780, 740, 40), S.SNAP_PEEK, 'a short swipe opens it');
    S.snapTo(0.85);
    assert.equal(S.getCurrentSnap(), FULL, 'also from a history entry of before');
});

test('a card says the way back, and leads to the events around it in the list', () => {
    const { S, document, openVenue, showing, detail, nav, list, pushes } = setup();
    const opened = [], card = id => {
        const wrapper = document.createElement('div'), event = document.createElement('div');
        event.dataset.eventId = id;
        wrapper.append(event);
        return wrapper;
    };
    openVenue('a');
    assert.deepEqual([nav.label.textContent, nav.previous.hidden, nav.next.hidden], ['List', true, true], 'from a marker');
    nav.back.click();
    assert.deepEqual([showing(), S.isOpen(), pushes.length], ['browse', true, 1]);
    list.name = 'Results';
    openVenue('a');
    assert.equal(nav.label.textContent, 'Results');
    list.name = 'List';
    S.setListLabel('12 events');
    assert.equal(nav.label.textContent, 'List', 'the search was cleared above the card');

    list.steps = { previous: null, next: () => { opened.push('next'); S.openDetail('b', {}, card('2')); } };
    S.openDetail('b', {}, card('1'));
    assert.deepEqual([nav.previous.hidden, nav.previous.getAttribute('aria-disabled'), nav.next.getAttribute('aria-disabled')], [false, 'true', 'false']);
    nav.previous.click();
    assert.equal(detail.querySelector('[data-event-id]').dataset.eventId, '1', 'nothing is before the first');
    nav.next.click();
    assert.deepEqual([opened.length, detail.querySelector('[data-event-id]').dataset.eventId], [1, '2'], 'also at the same venue');

    const swipe = (from, to) => {
        detail.dispatch('touchstart', { touches: [{ clientX: from, clientY: 500 }] });
        detail.dispatch('touchend', { touches: [], changedTouches: [{ clientX: to, clientY: 505 }] });
    };
    swipe(300, 100);
    assert.deepEqual([opened.length, showing()], [2, 'venue'], 'to the left: the next one');
    list.steps = { previous: null, next: null };
    swipe(300, 100);
    assert.equal(showing(), 'venue', 'nothing comes after the last');
    swipe(100, 300);
    assert.equal(showing(), 'browse', 'before the first is the list');
});

test('at its top the list is pulled down by its rows; else it scrolls', () => {
    const { S, document, sheet, results, clock, pushes } = setup();
    const row = document.createElement('button');
    results.append(row);
    let prevented;
    const at = (x, y) => ({ cancelable: true, touches: [{ clientX: x, clientY: y }], changedTouches: [{ clientX: x, clientY: y }] });
    const drag = (from, to, ms = 200) => {
        prevented = 0;
        row.dispatch('touchstart', at(...from));
        for (let i = 1; i <= 4; i++) {
            clock.now += ms / 4;
            const move = row.dispatch('touchmove', at(from[0] + (to[0] - from[0]) * i / 4, from[1] + (to[1] - from[1]) * i / 4));
            if (move.defaultPrevented) prevented++;
        }
        row.dispatch('touchend', at(...to));
        return S.getCurrentSnap();
    };
    S.snapTo(FULL);
    assert.equal(drag([100, 300], [100, 470]), S.SNAP_PEEK, 'one stop at a time');
    assert.equal(prevented, 4, 'the browser does not scroll with it');
    assert.equal(pushes.length, 1);
    assert.equal(drag([100, 500], [100, 700]), 0);

    S.snapTo(FULL);
    assert.equal(drag([100, 300], [100, 330], 2000), FULL, 'a short pull springs back');
    assert.equal(sheet.style.height, '576px');
    assert.deepEqual([drag([100, 600], [100, 300]), prevented], [FULL, 0], 'up scrolls the list');
    assert.deepEqual([drag([300, 300], [100, 330]), prevented], [FULL, 0], 'sideways scrolls the tabs');
    assert.deepEqual([drag([100, 300], [100, 302]), prevented], [FULL, 0], 'a tap that shakes a little');
    results.scrollTop = 40;
    assert.deepEqual([drag([100, 300], [100, 500]), prevented], [FULL, 0], 'further down it scrolls back up');
});

test('a list that is drawn afresh under the finger lets go when the finger does', () => {
    const { S, document, sheet, results } = setup();
    const row = document.createElement('button');
    results.append(row);
    S.snapTo(FULL);
    const at = y => ({ cancelable: true, touches: [{ clientX: 100, clientY: y }] });
    row.dispatch('touchstart', at(200));
    row.dispatch('touchmove', at(210));
    row.dispatch('touchmove', at(240));
    assert.equal(sheet.classList.contains('no-transition'), true);
    row.remove();
    row.dispatch('touchend', { touches: [] });
    assert.deepEqual([sheet.classList.contains('no-transition'), S.getCurrentSnap()], [false, FULL]);
});

test('on a desktop the rows pull nothing', () => {
    const { results, sheet } = setup({ mobile: false });
    results.dispatch('touchstart', { cancelable: true, touches: [{ clientX: 100, clientY: 200 }] });
    const move = results.dispatch('touchmove', { cancelable: true, touches: [{ clientX: 100, clientY: 300 }] });
    assert.deepEqual([move.defaultPrevented, sheet.classList.contains('no-transition')], [false, false]);
});
