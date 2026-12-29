const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createUiDocument, load } = require('./helpers/uiHarness.cjs');

function setup({ visited = 'true', hasTransit = true } = {}) {
    const document = createUiDocument();
    const timers = [], stored = {};
    const dialog = id => {
        const el = Object.assign(document.createElement('dialog'), { id, open: false, shown: 0 });
        el.showModal = () => { if (el.open) throw new Error('InvalidStateError'); el.open = true; el.shown++; };
        el.close = () => { el.open = false; };
        el.getBoundingClientRect = () => ({ left: 100, top: 100, right: 300, bottom: 200 });
        document.body.append(el);
        return el;
    };
    const settings = dialog('settings-modal'), welcome = dialog('welcome-modal');
    for (const id of ['settings-close-btn', 'theme-options']) settings.append(Object.assign(document.createElement('div'), { id }));
    const group = Object.assign(document.createElement('div'), { className: 'setting-group' }), options = Object.assign(document.createElement('div'), { id: 'transit-options' });
    const radios = ['on', 'off'].map(value => Object.assign(document.createElement('input'), { name: 'transit', value }));
    options.append(...radios);
    group.append(options);
    settings.append(group);
    document.querySelectorAll = selector => selector.includes('transit') ? radios : [];
    const transit = { isOn: true };
    const ctx = load([['ui/modalManager.js', 'ModalManager']], {
        TransitLines: { isAvailable: () => hasTransit, isShown: () => transit.isOn, setShown: on => { transit.isOn = on; } },
        document, setTimeout: fn => timers.push(fn),
        Utils: { getCurrentTheme: () => 'dark', SafeStorage: { getItem: () => visited, setItem: (key, value) => { stored[key] = value; } } }
    });
    ctx.ModalManager.initSettingsModal({});
    ctx.ModalManager.initWelcomeModal();
    return { M: ctx.ModalManager, document, settings, welcome, timers, stored, transit, options, chosen: () => radios.find(({ checked }) => checked).value };
}

test('every dialog in the page is a native one', () => {
    const html = fs.readFileSync(path.join(__dirname, '..', '..', 'index.html'), 'utf8');
    for (const id of ['settings-modal', 'feedback-modal', 'welcome-modal']) {
        assert.match(html, new RegExp(`<dialog id="${id}"[^>]* aria-label`));
    }
    assert.doesNotMatch(html, /aria-modal/); // showModal() does that
});

test('settings closes on a click outside it, not on one inside it', () => {
    const { M, settings } = setup();
    M.openSettingsModal();
    M.openSettingsModal(); // already open: must not throw
    assert.equal(settings.shown, 1);
    settings.dispatch('click', { clientX: 150, clientY: 150 }); // its own padding
    settings.children[1].dispatch('click', { clientX: 10, clientY: 10 }); // a key press on a control has no position
    assert.equal(settings.open, true);
    settings.dispatch('click', { clientX: 150, clientY: 250 });
    assert.equal(settings.open, false);
    M.openSettingsModal();
    settings.children[0].click();
    assert.equal(settings.open, false);
});

test('the transit lines are set here, where there are any', () => {
    const { M, transit, options, chosen } = setup();
    assert.equal(chosen(), 'on');
    transit.isOn = false;
    M.openSettingsModal();
    assert.equal(chosen(), 'off');
    options.dispatch('change', { target: { value: 'on' } });
    assert.equal(transit.isOn, true);
    assert.equal(setup({ hasTransit: false }).settings.querySelector('.setting-group'), null);
});

test('welcome opens on the first visit only and closes on any click', () => {
    const { M, welcome, timers, stored } = setup({ visited: null });
    M.showWelcomeModalIfFirstVisit();
    timers.forEach(fn => fn());
    assert.equal(welcome.open, true);
    assert.deepEqual(stored, { hasVisitedBefore: 'true' });
    welcome.dispatch('click', { clientX: 150, clientY: 150 });
    assert.equal(welcome.open, false);

    const again = setup();
    again.M.showWelcomeModalIfFirstVisit();
    assert.equal(again.timers.length, 0);
});

test('the button of the welcome closes it; the focus starts on the text, and Tab goes on to the button', () => {
    const { M, welcome, document, timers } = setup({ visited: null });
    const button = Object.assign(document.createElement('button'), { id: 'welcome-close-btn' });
    welcome.append(button);
    M.showWelcomeModalIfFirstVisit();
    timers.forEach(fn => fn());
    button.click();
    assert.equal(welcome.open, false);
    const html = fs.readFileSync(path.join(__dirname, '..', '..', 'index.html'), 'utf8');
    assert.match(html, /class="modal-body" tabindex="-1" autofocus>\s*\{\{WELCOME_MODAL\}\}\s*<\/div>\s*<button id="welcome-close-btn" class="modal-close-btn" aria-label="Close welcome">/);
});
