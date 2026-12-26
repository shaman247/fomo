const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ mobile = true } = {}) {
    const document = createUiDocument();
    const make = (className, id) => Object.assign(document.createElement('div'), { className, id: id || '' });
    const sheet = make('sheet-collapsed', 'sheet');
    const grip = make('sheet-drag-area'), content = make('sheet-content');
    const browse = make('', 'tags-wrapper'), detail = make('sheet-detail');
    const toggle = make('', 'list-toggle');
    content.append(browse, detail);
    sheet.append(grip, content);
    document.body.append(toggle, sheet);
    for (const el of [sheet, detail]) el.offsetHeight = 16;
    const shown = [], pushes = [], fired = [];
    const ctx = load([['ui/sheet.js', 'Sheet']], {
        document,
        window: { innerHeight: 800, addEventListener() {} },
        Utils: { isMobileLayout: () => mobile, SafeStorage: { removeItem() {} } },
        HistoryManager: { push: () => pushes.push(1) },
        MapManager: { clearActiveState() {} }
    });
    ctx.Sheet.init({ onToggle: (visible, { opened } = {}) => shown.push(!visible ? 'closed' : opened ? 'opened' : 'uncovered') });
    ctx.Sheet.setMap({ fire: type => fired.push(type) });
    const openVenue = key => ctx.Sheet.openDetail(key, {}, document.createElement('div'));
    const showing = () => detail.style.display === 'block' ? 'venue' : 'browse';
    return { S: ctx.Sheet, document, sheet, grip, content, browse, detail, toggle, shown, pushes, fired, openVenue, showing };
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
