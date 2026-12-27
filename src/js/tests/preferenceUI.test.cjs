// The star of an event, and the button that follows a place.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, closedSaved } = require('./helpers/uiHarness.cjs');

const KEY = 'fomo.interests.v1:test';

function setup(saved = []) {
    const document = createUiDocument();
    document.dispatchEvent = e => document.dispatch(e.type, e);
    const store = new Map([[KEY, JSON.stringify(saved)]]), toasts = [], shown = [];
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['data/discoveryRanking.js', 'DiscoveryRanking'], ['ui/headlineText.js', 'HeadlineText'], ['data/interests.js', 'Interests'], ['ui/preferenceUI.js', 'PreferenceUI']], {
        document, location: { host: 'test' }, window: { addEventListener() {} }, OwnRow: { show: ids => shown.push(...ids) },
        localStorage: { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) },
        CustomEvent: class { constructor(type, { detail } = {}) { Object.assign(this, { type, detail }); } },
        ToastNotifier: { showToast: (text, kind, ms, action) => toasts.push([text, action]) },
        SavedView: { ...closedSaved(), open: () => { shown.push('saved'); },
            hasAny: () => ctx.DiscoveryRanking.entries().some(e => e.stance === 1 && e.type === 'event') }
    });
    ctx.PreferenceUI.init();
    return { ctx, document, toasts, shown, stored: () => JSON.parse(store.get(KEY)) };
}
const EVENT = { id: 5, name: 'New', location: 'Main Hall' };

test('a star saves its event and clears it again; both stars of an event say the same', () => {
    const t = setup(), P = t.ctx.PreferenceUI, star = P.createStar(EVENT), other = P.createStar(EVENT);
    t.document.body.append(star, other);
    assert.deepEqual([star.getAttribute('aria-pressed'), star.getAttribute('aria-label')], ['false', 'Save New']);
    assert.equal(P.isSaved(EVENT), false);
    star.click();
    assert.deepEqual(t.stored(), [{ type: 'event', id: '5', label: 'New — Main Hall', stance: 1 }]);
    assert.deepEqual([other.getAttribute('aria-pressed'), other.getAttribute('aria-label')], ['true', 'Remove New from your saved events']);
    assert.equal(P.isSaved(EVENT), true);
    other.click();
    assert.deepEqual([t.stored(), star.getAttribute('aria-pressed')], [[], 'false']);
});

test('the first star says where the event went; later the number on the button does', () => {
    const t = setup([{ type: 'tag', id: 'jazz', label: 'Jazz', stance: 1 }]);
    t.ctx.PreferenceUI.createStar(EVENT).click();
    const [[text, action]] = t.toasts;
    assert.deepEqual([text, action.label], ['Event saved', 'Show saved events']);
    action.run();
    assert.deepEqual(t.shown, ['saved']);
    t.ctx.PreferenceUI.createStar({ id: 6, name: 'Other' }).click();
    assert.equal(t.toasts.length, 1);
});

test('a star that cannot be saved says so', () => {
    const t = setup(Array.from({ length: 200 }, (_, i) => ({ type: 'term', id: `t${i}`, label: `t${i}`, stance: -1 })));
    const star = t.ctx.PreferenceUI.createStar(EVENT);
    star.click();
    assert.equal(star.getAttribute('aria-pressed'), 'false');
    assert.deepEqual(t.toasts, [['You have saved as much as fits. Remove something to add more.', undefined]]);
});

const HALL = { id: 7, name: 'The Old Jazz Hall &amp; Bar', short_name: 'Jazz Hall &amp; Bar', address: '1 Main St' };

test('Follow takes a place among one\'s own and lets it go again', () => {
    const t = setup([{ type: 'place', id: 'id:7', label: 'Jazz Hall', stance: -1 }]), { PreferenceUI: P, Interests: I, DiscoveryRanking: R } = t.ctx, button = P.createFollowButton(HALL);
    const look = () => [button.textContent, button.getAttribute('aria-pressed'), button.getAttribute('aria-label')];
    t.document.body.append(button);
    assert.deepEqual(look(), ['Follow', 'false', 'Follow Jazz Hall & Bar']);
    button.click();
    assert.deepEqual(look(), ['Following', 'true', 'Stop following Jazz Hall & Bar']);
    assert.deepEqual([I.isFollowed(7), R.stance('place', 'id:7')], [true, 1], 'it was of no interest before');
    const [[text, action]] = t.toasts;
    assert.deepEqual([text, action.label], ['Following Jazz Hall & Bar', 'Show my places']);
    action.run();
    assert.deepEqual(t.shown, [I.PLACES]);
    P.createFollowButton({ id: 8, name: 'Club' }).click();
    assert.equal(t.toasts.length, 1, 'only the first says where it went');
    button.click();
    assert.deepEqual([look()[0], [...I.followed()], t.stored()], ['Follow', [8], []]);
});

test('a place without a number cannot be followed: nobody would find it again', () => {
    assert.equal(setup().ctx.PreferenceUI.createFollowButton({ name: 'Somewhere' }), '');
});

test('when no more places fit, Follow says so', () => {
    const t = setup(), { PreferenceUI: P, Interests: I } = t.ctx;
    for (let id = 1; id <= 200; id++) I.follow({ id, name: `Place ${id}` });
    const button = P.createFollowButton({ id: 201, name: 'One more' });
    button.click();
    assert.deepEqual([button.textContent, t.toasts.map(([text]) => text)], ['Follow', ['You have saved as much as fits. Remove something to add more.']]);
});
