const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createUiDocument, load, fixedDate } = require('./helpers/uiHarness.cjs');

function setup(now) {
    const document = createUiDocument();
    document.fonts = { ready: new Promise(() => {}) };
    const add = (tag, id, parent = document.body) => {
        const el = Object.assign(document.createElement(tag), { id });
        parent.append(el);
        return el;
    };
    const picker = { selected: null };
    const Clock = fixedDate(now);
    // Flatpickr keeps only the dates between minDate and maxDate
    const flatpickr = (input, options) => {
        const instance = {
            input, config: options, calendarContainer: document.createElement('div'),
            selectedDates: options.defaultDate.filter(date => date >= options.minDate && date <= options.maxDate),
            setDate(dates, trigger) { this.selectedDates = dates; if (trigger) options.onChange(dates, '', this); },
            close() {}, destroy() {}
        };
        Object.assign(picker, { instance, options });
        options.onReady(instance.selectedDates, '', instance);
        return instance;
    };
    add('button', 'time-selector-button').append(document.createElement('span'));
    add('div', 'time-selector-panel');
    const ctx = load([['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/urlParams.js', 'URLParams'], ['ui/formatSelector.js', 'FormatSelector'],
        ['ui/timeSelector.js', 'TimeSelector'], ['ui/uiManager.js', 'UIManager']],
        { document, Date: Clock, flatpickr, window: { addEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }) }, ModalManager: { openSettingsModal() {} } });
    const times = {
        get value() { const value = ctx.TimeSelector.selection(); return value && [...value]; },
        set value(values) { ctx.TimeSelector.setSelection(values); },
        get label() { return ctx.TimeSelector.label(); },
        get link() { const value = ctx.TimeSelector.linkValue(); return value && [...value]; }
    };
    const U = ctx.Utils;
    const day = date => ctx.URLParams.formatDate(date);
    const today = U.todayInZone();
    const first = U.nightTodayInZone(), last = new Clock(today);
    last.setDate(last.getDate() + 90);
    const open = urlParams => {
        const chosen = [];
        ctx.TimeSelector.init(urlParams.time, () => chosen.push('times'), ctx.UIManager.isShowingOnlyToday);
        ctx.UIManager.initDatePicker({ datePicker: document.createElement('input') }, { START_DATE: first, END_DATE: last },
            { urlParams }, { onDatePickerClose: dates => chosen.push([...dates.map(day)]), onTimesChange: () => chosen.push('times') });
        return { chosen, range: [...picker.instance.selectedDates.map(day)] };
    };
    const presets = () => picker.instance.calendarContainer.querySelectorAll('.flatpickr-preset-btn');
    const press = label => { presets().find(b => b.textContent === label).click(); return [...picker.instance.selectedDates.map(day)]; };
    const active = () => presets().filter(b => b.classList.contains('active')).map(b => b.textContent);
    const date = text => U.parseDateInZone(text, '');
    return { ctx, UI: ctx.UIManager, times, document, add, picker, open, press, active, presets, date };
}
const WEDNESDAY = '2026-12-23T17:00:00Z';

test('This Weekend is Saturday and Sunday, and on a Sunday just that day', () => {
    for (const [now, from, to] of [
        [WEDNESDAY, '2026-12-26', '2026-12-27'],
        ['2026-12-25T23:00:00Z', '2026-12-26', '2026-12-27'], // Friday evening
        ['2026-12-26T17:00:00Z', '2026-12-26', '2026-12-27'], // Saturday
        ['2026-12-27T17:00:00Z', '2026-12-27', '2026-12-27'], // Sunday
        ['2026-12-28T04:30:00Z', '2026-12-27', '2026-12-27'], // still Sunday in New York, Monday in London
    ]) {
        const { open, press } = setup(now);
        open({});
        assert.deepEqual(press('This Weekend'), [from, to], now);
    }
});

test('every preset that covers the dates is marked', () => {
    const { open, press, active, picker } = setup('2026-12-27T17:00:00Z');
    open({});
    press('Today');
    assert.deepEqual(active(), ['Today', 'This Weekend']);
    assert.equal(picker.instance.input.value, 'Today');
    press('Tomorrow');
    assert.deepEqual(active(), ['Tomorrow']);
});

test('the presets are the next stop after the date field, and lead on to the days', () => {
    const { open, picker, presets, document } = setup(WEDNESDAY);
    open({});
    const instance = picker.instance, calendar = instance.calendarContainer;
    const day = Object.assign(document.createElement('span'), { className: 'flatpickr-day selected', tabIndex: -1 });
    calendar.append(day);
    document.body.append(instance.input, calendar);
    const key = (el, key, extra = {}) => el.dispatch('keydown', { key, ...extra });
    instance.isOpen = true;
    instance.input.focus();
    key(instance.input, 'Tab');
    assert.equal(document.activeElement.textContent, 'Today');
    key(document.activeElement, 'ArrowRight');
    assert.equal(document.activeElement.textContent, 'Tonight');
    key(presets().at(-1), 'Tab');
    assert.equal(document.activeElement, day);
    key(presets()[0], 'Tab', { shiftKey: true });
    assert.equal(document.activeElement, instance.input);
    instance.isOpen = false;
    key(instance.input, 'Tab');
    assert.equal(document.activeElement, instance.input, 'a closed calendar leaves Tab alone');
});

test('Tonight is today with the evening hours, and leaving it drops them', () => {
    const { UI, open, press, active, picker, times, presets } = setup(WEDNESDAY);
    const { chosen } = open({});
    press('Tonight');
    assert.deepEqual([...times.value], ['evening', 'night']);
    assert.deepEqual(active(), ['Tonight']);
    assert.equal(picker.instance.input.value, 'Tonight');
    assert.equal(presets().find(b => b.textContent === 'Tonight').getAttribute('aria-pressed'), 'true');
    assert.equal(chosen.at(-1), 'times', 'the dates are the same: the map still hears of it');
    press('Tomorrow');
    assert.equal(times.value, null);
    assert.deepEqual(active(), ['Tomorrow']);

    times.value = ['afternoon']; // chosen by hand: kept from day to day
    UI.applyPreset('This Weekend');
    assert.deepEqual(times.value, ['afternoon']);
    UI.applyPreset('Today');
    assert.deepEqual(times.value, ['now'], 'Today sets its own');
    assert.deepEqual([...UI.activePresets()], ['Today']);
    assert.equal(UI.isShowingOnlyToday(), true);
    times.value = ['evening', 'night'];
    UI.syncTimes();
    assert.deepEqual([...UI.activePresets()], ['Tonight']);
});

test('Tonight is offered until the evening and again after midnight, and stays while it is selected', () => {
    const shown = t => t.presets().filter(b => !b.hidden).map(b => b.textContent);
    const all = ['Today', 'Tonight', 'Tomorrow', 'This Weekend', 'This Week'], without = all.filter(label => label !== 'Tonight');
    for (const [now, labels] of [
        [WEDNESDAY, all],
        ['2026-12-23T21:59:00Z', all], // 4:59pm in New York
        ['2026-12-23T22:00:00Z', without], // 5pm
        ['2026-12-24T04:30:00Z', without], // 11:30pm
        ['2026-12-24T05:00:00Z', all], // midnight: Today is the next date, Tonight the night that is on
        ['2026-12-24T09:59:00Z', all], // 4:59am, still last night
        ['2026-12-24T10:00:00Z', all] // 5am
    ]) {
        const t = setup(now);
        t.open({});
        assert.deepEqual(shown(t), labels, now);
    }

    const t = setup('2026-12-24T01:00:00Z');
    t.open({});
    t.UI.applyPreset('Tonight'); // typed in the search field
    assert.deepEqual([shown(t), t.active()], [all, ['Tonight']]);
    t.press('Today');
    assert.deepEqual([shown(t), t.active()], [without, ['Today']]);

    // The arrow keys pass over it
    const { instance } = t.picker;
    t.document.body.append(instance.input, instance.calendarContainer);
    instance.isOpen = true;
    t.presets()[0].focus();
    t.presets()[0].dispatch('keydown', { key: 'ArrowRight' });
    assert.equal(t.document.activeElement.textContent, 'Tomorrow');
});

test('a page left open since the afternoon stops offering Tonight', () => {
    const t = setup(WEDNESDAY);
    t.open({});
    const tonight = t.presets().find(b => b.textContent === 'Tonight');
    assert.equal(tonight.hidden, false);
    t.ctx.TimeSelector.isEvening = () => true;
    t.picker.options.onOpen(t.picker.instance.selectedDates, '', t.picker.instance);
    assert.equal(tonight.hidden, true);
});

test('after midnight, Tonight is the night that is on, until 5am', () => {
    const t = setup('2026-12-26T06:00:00Z'); // Saturday, 1am
    assert.deepEqual(t.open({}).range, ['2026-12-26', '2026-12-26'], 'it opens on the date');
    assert.deepEqual([t.active(), t.times.value], [['Today'], ['now']]);
    assert.deepEqual(t.press('Tonight'), ['2026-12-25', '2026-12-25']);
    assert.deepEqual([t.active(), t.times.value, t.picker.instance.input.value], [['Tonight'], ['evening', 'night'], 'Tonight']);
    assert.equal(t.UI.isShowingOnlyToday(), true, 'its evening is behind us');
    assert.deepEqual(t.press('Tomorrow'), ['2026-12-27', '2026-12-27']);
    assert.deepEqual([t.active(), t.times.value], [['Tomorrow'], null]);
    // The hours of the date are the evening to come
    t.press('Today');
    t.times.value = ['evening', 'night'];
    t.UI.syncTimes();
    assert.deepEqual(t.active(), ['Today']);

    // A view of Friday that was left open: what is left of it is tonight
    const link = { start: t.date('2026-12-25'), end: t.date('2026-12-25') };
    assert.deepEqual(t.open(link).range, ['2026-12-25', '2026-12-25']);
    assert.deepEqual([t.active(), t.times.value], [['Tonight'], ['now']]);
    const later = setup('2026-12-26T10:00:00Z'); // 5am
    assert.deepEqual(later.open(link).range, ['2026-12-26', '2026-12-26']);
    assert.deepEqual(later.press('Tonight'), ['2026-12-26', '2026-12-26']);
});

test('dates with today in them say that what is over is left out', () => {
    const { UI, open, press, times, active } = setup(WEDNESDAY);
    const { chosen } = open({});
    assert.deepEqual([times.value, times.label, times.link], [['now'], 'Now & Later', null], 'from the first view on');
    press('Tomorrow');
    assert.deepEqual([times.value, times.label, times.link], [null, 'Any Time', null], 'nothing is over yet');
    press('This Week');
    assert.deepEqual(times.value, ['now']);

    ctxAny(times);
    assert.deepEqual([times.label, times.link], ['Any Time', ['any']], 'a link has to say it');
    press('Today');
    assert.deepEqual([times.value, active()], [['now'], ['Today']], 'the preset sets it again');
    ctxAny(times);
    const before = chosen.length;
    press('Today');
    assert.deepEqual([times.value, chosen.length > before], [['now'], true], 'also when the dates stay the same');

    press('Tonight');
    press('This Week');
    assert.deepEqual(times.value, ['now'], 'Tonight takes its hours along');
    UI.showAllDates();
    assert.deepEqual(times.value, ['now']);

    function ctxAny(t) { t.value = null; }
});

test('the times of a link are kept when its dates are set', () => {
    for (const [time, start, value, link] of [
        [undefined, undefined, ['now'], null],
        [['any'], undefined, null, ['any']],
        [['now'], undefined, ['now'], null],
        [['evening'], undefined, ['evening'], ['evening']],
        [['nonsense'], undefined, ['now'], null],
        [['now'], '2026-12-26', null, null],
        [undefined, '2026-12-26', null, null],
    ]) {
        const { open, times, date } = setup(WEDNESDAY);
        open({ time, start: start && date(start) });
        assert.deepEqual([times.value, times.link], [value, link], `${time} from ${start}`);
    }
});

test('a link with dates outside the calendar still opens on dates that have events', () => {
    const { open, date } = setup(WEDNESDAY);
    const range = (start, end) => open({ start: start && date(start), end: end && date(end) }).range;
    assert.deepEqual(range('2026-12-26', '2027-12-31'), ['2026-12-26', '2027-03-23'], 'too long');
    assert.deepEqual(range('2026-12-01', '2026-12-26'), ['2026-12-23', '2026-12-26'], 'partly over');
    assert.deepEqual(range(null, '2027-12-31'), ['2026-12-23', '2027-03-23']);
    assert.deepEqual(range('2027-08-01', '2027-09-01'), ['2026-12-23', '2026-12-23'], 'all of it too far off');
    assert.deepEqual(range('2027-08-01'), ['2026-12-23', '2026-12-23']);
    assert.deepEqual(range('2026-11-01', '2026-11-05'), ['2026-12-23', '2026-12-23'], 'all of it over');
    assert.deepEqual(range('2027-01-05', '2027-01-08'), ['2027-01-05', '2027-01-08'], 'inside: as given');
    assert.deepEqual(range('2027-01-05'), ['2027-01-05', '2027-01-05']);
    assert.deepEqual(range(), ['2026-12-23', '2026-12-23']);
});

test('Back sets the dates without filtering, and names them', () => {
    const { UI, open, press, active, picker, times, date } = setup(WEDNESDAY);
    const { chosen } = open({});
    press('Tomorrow');
    const before = chosen.length;
    UI.setDates([date('2026-12-23'), date('2026-12-23')]);
    assert.deepEqual([active(), picker.instance.input.value, chosen.length], [['Today'], 'Today', before]);
    times.value = ['evening', 'night'];
    UI.syncTimes();
    assert.deepEqual([active(), picker.instance.input.value], [['Tonight'], 'Tonight']);
});

test('all dates can be chosen without the calendar', () => {
    const { UI, open, picker, ctx } = setup(WEDNESDAY);
    const { chosen } = open({});
    assert.equal(UI.isShowingAllDates(), false);
    const before = UI.getDateRange();
    UI.showAllDates();
    assert.equal(UI.isShowingAllDates(), true);
    assert.notEqual(UI.getDateRange(), before);
    assert.deepEqual(chosen.at(-1), ['2026-12-23', '2027-03-23'], 'and the map follows');
    assert.equal(picker.instance.selectedDates.length, 2);
});

test('the logo menu closes on Escape, on a choice and when focus leaves it', () => {
    const { UI, document, add } = setup(WEDNESDAY);
    const wrapper = add('div', 'logo-menu-wrapper');
    const logo = add('button', 'logo-container', wrapper), menu = add('div', 'logo-menu', wrapper);
    menu.className = 'logo-menu-hidden';
    const settings = add('button', 'settings-btn', menu), elsewhere = add('button', 'elsewhere');
    UI.initLogoMenu();
    const isOpen = () => !menu.classList.contains('logo-menu-hidden') && logo.getAttribute('aria-expanded') === 'true';

    logo.click();
    settings.focus();
    assert.equal(isOpen(), true);
    const escape = settings.dispatch('keydown', { key: 'Escape' });
    assert.equal(isOpen(), false);
    assert.equal(document.activeElement, logo);
    assert.equal(escape.defaultPrevented, true);
    assert.equal(logo.dispatch('keydown', { key: 'Escape' }).defaultPrevented, false, 'closed, the key is for others');

    logo.click();
    settings.focus();
    settings.click();
    assert.equal(isOpen(), false);
    assert.equal(document.activeElement, logo, 'a dialog opened from the menu returns focus here');

    logo.click();
    settings.dispatch('focusout', { relatedTarget: logo });
    assert.equal(isOpen(), true);
    settings.dispatch('focusout', { relatedTarget: elsewhere });
    assert.equal(isOpen(), false);
});

test('the calendar leaves out the weeks that are over, and on a phone those of the next month', () => {
    const { UI, document } = setup(WEDNESDAY);
    const left = (className, y, m, d, currentMonth, minDate, firstDayOfWeek = 0) => {
        const day = Object.assign(document.createElement('span'), { dateObj: new Date(y, m, d) });
        UI.markSpareWeek(day, { l10n: { firstDayOfWeek }, config: { minDate }, currentYear: 2026, currentMonth });
        return day.classList.contains(className);
    };
    const today = new Date(2026, 11, 26); // a Saturday
    const [over, spare] = ['is-past-week', 'is-spare-week'].map(className => left.bind(null, className));
    assert.deepEqual([19, 20, 25, 26, 27].map(d => over(2026, 11, d, 11, today)), [true, false, false, false, false]);
    assert.deepEqual([[2026, 11, 31], [2027, 0, 2], [2027, 0, 3], [2027, 0, 9]].map(d => spare(...d, 11, today)), [false, false, true, true]);
    assert.equal(over(2026, 11, 20, 11, today, 1), true, 'where weeks start on Monday, Sunday the 20th ends one');
});

test('after a click or a tap no focus ring is drawn, and who uses Tab gets it again', () => {
    const { UI, document } = setup(WEDNESDAY);
    UI.watchPointer();
    const isPointer = () => document.documentElement.classList.contains('uses-pointer');
    assert.equal(isPointer(), false);
    document.dispatch('pointerdown', {});
    assert.equal(isPointer(), true);
    document.dispatch('keydown', { key: 'a' });
    assert.equal(isPointer(), true, 'typing in the field that was clicked is not moving around');
    document.dispatch('keydown', { key: 'Tab' });
    assert.equal(isPointer(), false);
});
