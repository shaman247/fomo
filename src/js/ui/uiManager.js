/**
 * UIManager Module
 *
 * Manages UI components and event listeners for the application.
 * Coordinates the date picker and logo menu interactions.
 *
 * Note: Modal and toast functionality has been extracted to ModalManager and ToastNotifier modules.
 *
 * @module UIManager
 */
const UIManager = (() => {
    // ========================================
    // DATE PICKER
    // ========================================

    let picker = null; // the Flatpickr instance, once initialized
    let pickerElements = {};
    let onTimesChange = () => {}; // a preset changed the time filter

    /**
     * Destroys the Flatpickr instance to prevent memory leaks
     * @param {Object} state - Application state containing datePickerInstance
     */
    function destroyDatePicker(state) {
        if (state.datePickerInstance) {
            try {
                state.datePickerInstance.destroy();
            } catch (error) {
                console.warn('Failed to destroy Flatpickr instance:', error);
            }
            state.datePickerInstance = null;
        }
    }

    // ========================================
    // DATE PRESETS
    // ========================================

    function getDatePresets() {
        // The city's today, not the device's (a visitor abroad may already be
        // on tomorrow).
        const today = Utils.todayInZone();

        const tomorrow = new Date(today);
        tomorrow.setDate(tomorrow.getDate() + 1);

        const dayOfWeek = today.getDay();
        // Saturday and Sunday: ranges are whole days, so starting on Friday would
        // bring in all of Friday's daytime events. On a Sunday, what is left of it.
        const saturday = new Date(today);
        if (dayOfWeek !== 0) saturday.setDate(saturday.getDate() + 6 - dayOfWeek);
        const sunday = new Date(today);
        sunday.setDate(sunday.getDate() + (7 - dayOfWeek) % 7);

        let daysUntilSunday = (7 - dayOfWeek) % 7;
        // On Saturday/Sunday, show the upcoming week instead
        if (daysUntilSunday <= 1) daysUntilSunday += 7;
        const nextSunday = new Date(today);
        nextSunday.setDate(nextSunday.getDate() + daysUntilSunday);

        // Today and Tonight set the time filter as well; the other presets leave hours
        // alone. Tonight is only what the dates are called with exactly its times. At 1am
        // it is the night that is on, which began yesterday; Today is the date.
        const night = Utils.nightTodayInZone();
        const presets = [
            { label: 'Today', range: [new Date(today), new Date(today)], times: ['now'] },
            { label: 'Tonight', range: [new Date(night), new Date(night)], times: ['evening', 'night'], isTimed: true },
            { label: 'Tomorrow', range: [new Date(tomorrow), new Date(tomorrow)] },
            { label: 'This Weekend', range: [saturday, sunday] },
            { label: 'This Week', range: [new Date(today), new Date(nextSunday)] },
        ];

        return presets;
    }

    const sameTimes = (a, b) => JSON.stringify(a ?? null) === JSON.stringify(b ?? null);

    /** Labels of the presets that cover exactly these dates (Today and This Weekend, on a Sunday). */
    function getPresetLabels(selectedDates) {
        if (selectedDates.length !== 2) return [];
        const start = new Date(selectedDates[0]);
        start.setHours(0, 0, 0, 0);
        const end = new Date(selectedDates[1]);
        end.setHours(0, 0, 0, 0);

        const matching = getDatePresets().filter(({ range }) =>
            start.getTime() === range[0].getTime() && end.getTime() === range[1].getTime());
        // After midnight, what is left of the day before is just the night
        const isLeftOfNight = start < Utils.todayInZone() && sameTimes(['now'], TimeSelector.selection());
        const timed = matching.filter(({ times, isTimed }) => isTimed && (isLeftOfNight || sameTimes(times, TimeSelector.selection())));
        return (timed.length ? timed : matching.filter(({ isTimed }) => !isTimed)).map(preset => preset.label);
    }

    /** Whether these dates have now in them: today, or after midnight the day of the night that is on. */
    function includeToday(dates) {
        return dates.length > 0 && dates[0] <= Utils.todayInZone() && dates.at(-1) >= Utils.nightTodayInZone();
    }

    /** Selects a preset as if picked by hand. Leaving Tonight drops the times it had set. */
    function applyPreset(label, instance = picker) {
        const preset = getDatePresets().find(p => p.label === label);
        if (!preset || !instance) return;
        const leaving = getDatePresets().find(p => p.isTimed && getPresetLabels(instance.selectedDates).includes(p.label));
        const times = preset.times || (!leaving ? TimeSelector.selection() : includeToday(preset.range) ? ['now'] : null);
        const timesChanged = !sameTimes(times, TimeSelector.selection());
        if (timesChanged) TimeSelector.setSelection(times);
        instance.setDate(preset.range, true);
        // The calendar closes with the button in it: focus goes back to the date
        if (instance.calendarContainer.contains(document.activeElement)) instance.input.focus({ preventScroll: true });
        instance.close();
        if (timesChanged) onTimesChange();
    }

    const activePresets = () => picker ? getPresetLabels(picker.selectedDates) : [];

    /** After midnight that is still the day before, whose night is on. */
    function isShowingOnlyToday() {
        const today = Utils.nightTodayInZone().getTime();
        return Boolean(picker?.selectedDates.length) && picker.selectedDates.every(date => date.getTime() === today);
    }

    /** Selects these dates without filtering, for Back and Forward. */
    function setDates(dates) {
        if (!picker) return;
        picker.setDate(dates, false);
        updateDatePickerDisplay(picker, pickerElements);
    }

    /** The time filter changed: the dates may now read "Tonight", or no longer. */
    function syncTimes() {
        if (picker) setDates(picker.selectedDates); // starts from the dates' own text
    }

    function updateDatePickerDisplay(instance, elements) {
        const labels = getPresetLabels(instance.selectedDates);
        TimeSelector.followDates(includeToday(instance.selectedDates));
        if (labels.length > 0) {
            instance.input.value = labels[0];
        }
        resizeDatePickerInput(instance, elements);
        updatePresetButtons(instance);
    }

    /**
     * Marks the presets that cover the dates. In the evening Tonight goes: Today already
     * means now and later, which is the same. After midnight it is back, for the night that
     * is on; Today is the next date by then. It stays while it is selected.
     */
    function updatePresetButtons(instance) {
        const labels = getPresetLabels(instance.selectedDates);
        instance.calendarContainer?.querySelectorAll('.flatpickr-preset-btn').forEach(btn => {
            const active = labels.includes(btn.textContent);
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', String(active));
            btn.hidden = btn.textContent === 'Tonight' && !active && TimeSelector.isEvening();
        });
    }

    function injectDatePresets(instance, elements) {
        const presets = getDatePresets();
        const container = document.createElement('div');
        container.className = 'flatpickr-presets';

        const minDate = instance.config.minDate;
        const maxDate = instance.config.maxDate;

        presets.forEach(preset => {
            if ((minDate && preset.range[0] < minDate) || (maxDate && preset.range[1] > maxDate)) return;

            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'flatpickr-preset-btn';
            btn.textContent = preset.label;
            btn.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                applyPreset(preset.label, instance);
            });
            container.appendChild(btn);
        });

        const calendar = instance.calendarContainer;
        calendar.insertBefore(container, calendar.firstChild);

        // Keyboard order: date field, presets, days. The calendar is at the end of
        // the page and handles its keys itself, so each step is made here.
        const shownButtons = () => [...container.children].filter(btn => !btn.hidden);
        const moveTo = (e, el) => {
            if (!el) return;
            e.preventDefault();
            e.stopPropagation();
            el.focus();
        };
        instance.input.addEventListener('keydown', (e) => {
            if (!instance.isOpen || !(e.key === 'ArrowDown' || (e.key === 'Tab' && !e.shiftKey))) return;
            moveTo(e, container.querySelector('.active') || shownButtons()[0]);
        }, true);
        container.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') return; // closes the calendar
            const buttons = shownButtons(), index = buttons.indexOf(e.target);
            const firstDay = () => calendar.querySelector('.flatpickr-day.selected, .flatpickr-day.today:not(.flatpickr-disabled)')
                || calendar.querySelector('.flatpickr-day:not(.flatpickr-disabled)');
            if (e.key === 'ArrowDown' || (e.key === 'Tab' && !e.shiftKey && index === buttons.length - 1)) moveTo(e, firstDay());
            else if (e.key === 'ArrowUp' || (e.key === 'Tab' && e.shiftKey && index === 0)) moveTo(e, instance.input);
            else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') {
                moveTo(e, buttons[(index + (e.key === 'ArrowRight' ? 1 : buttons.length - 1)) % buttons.length]);
            } else e.stopPropagation(); // Enter would otherwise pick a day
        });
    }

    // ========================================
    // THE CALENDAR'S PLACE
    // ========================================

    /**
     * What the calendar is placed by: the date field, or the headline when one of its
     * words opened it. Flatpickr asks for just this much of an element.
     */
    const calendarAnchor = input => ({
        get offsetWidth() { return input.offsetWidth; },
        offsetHeight: 0,
        getBoundingClientRect() {
            const word = typeof Headline === 'undefined' ? null : Headline.menuPlace('date');
            const { left, bottom } = word || input.getBoundingClientRect();
            // With the 2px of its own it hangs as far below as the other menus
            return { left, right: left + input.offsetWidth, top: bottom + 4, bottom: bottom + 4 };
        }
    });

    /** The first look at a calendar that is part of the phone's list of filters, or the last one. */
    function showDockedCalendar(isShown) {
        if (isShown) {
            picker.jumpToDate(picker.selectedDates[0]);
            updatePresetButtons(picker);
        } else if (picker.selectedDates.length === 1) picker.close(); // one day picked: a range of one
    }

    /**
     * Marks the weeks that the calendar leaves out (menus.css): one that is over has no day to
     * pick, and in the phone's list of filters one of the next month comes with that month.
     */
    function markSpareWeek(day, instance) {
        const date = day.dateObj, place = (date.getDay() - instance.l10n.firstDayOfWeek + 7) % 7;
        const dayOfWeek = n => new Date(date.getFullYear(), date.getMonth(), date.getDate() - place + n);
        const isOver = dayOfWeek(6) < instance.config.minDate;
        const isNextMonths = dayOfWeek(0) > new Date(instance.currentYear, instance.currentMonth + 1, 0);
        day.classList.toggle('is-past-week', isOver);
        day.classList.toggle('is-spare-week', isNextMonths);
    }

    function onCalendarToggle(callback) {
        picker.config.onOpen.push(callback);
        picker.config.onClose.push(callback);
    }

    // ========================================
    // DATE PICKER INIT
    // ========================================

    /**
     * The date range to open with: a link's dates, or today. The picker drops
     * dates outside its own range, which would leave nothing selected and the map
     * empty, so a link's dates are brought inside it. A range that misses it
     * entirely, before or after, falls back to today.
     */
    function initialDateRange(urlParams, config) {
        const today = Utils.todayInZone();
        const first = config.START_DATE, last = config.END_DATE;
        const clamp = date => date < first ? first : date > last ? last : date;

        const start = urlParams.start instanceof Date ? urlParams.start : null;
        const end = urlParams.end instanceof Date ? urlParams.end : null;
        const isStale = (end && end < first) || (start && start > last);
        if (isStale || (!start && !end)) return [clamp(today), clamp(today)];

        const from = clamp(start || today);
        // A link without an end date means one day (matches the "Today" preset)
        return [from, end ? clamp(end) : new Date(from)];
    }

    const arrowIcon = path => `<svg viewBox="0 0 24 24"><path d="${path}"/></svg>`;

    /**
     * Initializes the date picker with Flatpickr
     * @param {Object} elements - DOM element references
     * @param {Object} config - Application configuration
     * @param {Object} state - Application state
     * @param {Object} callbacks - onDatePickerClose(dates), and onTimesChange() for
     *   a preset that changed the time filter
     */
    function initDatePicker(elements, config, state, callbacks) {
        // Destroy existing instance to prevent memory leaks
        destroyDatePicker(state);
        pickerElements = elements;
        if (callbacks.onTimesChange) onTimesChange = callbacks.onTimesChange;

        state.datePickerInstance = flatpickr(elements.datePicker, {
            mode: "range",
            dateFormat: "M j",
            defaultDate: initialDateRange(state.urlParams || {}, config),
            minDate: config.START_DATE,
            maxDate: config.END_DATE,
            monthSelectorType: "static",
            prevArrow: arrowIcon('M15 5l-7 7 7 7'), // as in a card, to the event before and after it
            nextArrow: arrowIcon('M9 5l7 7-7 7'),
            positionElement: calendarAnchor(elements.datePicker),
            onReady: (selectedDates, dateStr, instance) => {
                injectDatePresets(instance, elements);
                updateDatePickerDisplay(instance, elements);
            },
            onDayCreate: (selectedDates, dateStr, instance, day) => markSpareWeek(day, instance),
            // The page may have been open since the afternoon
            onOpen: (selectedDates, dateStr, instance) => updatePresetButtons(instance),
            onChange: (selectedDates, dateStr, instance) => {
                if (selectedDates.length >= 1) {
                    updateDatePickerDisplay(instance, elements);
                    // Filter immediately on each click rather than waiting for
                    // the picker to close. A lone start date acts as a
                    // single-day range (start, start). We intentionally do NOT
                    // setDate here so flatpickr stays in "selecting end" mode
                    // and the next click extends the range.
                    const dates = selectedDates.length === 1
                        ? [selectedDates[0], selectedDates[0]]
                        : selectedDates;
                    callbacks.onDatePickerClose(dates);
                }
            },
            onClose: (selectedDates, dateStr, instance) => {
                let dates = selectedDates;
                // If only a start date was picked, treat it as a single-day
                // range (start, start) so the picker doubles as a single-date
                // picker. Flatpickr otherwise discards a lone date on close.
                if (dates.length === 1) {
                    dates = [dates[0], dates[0]];
                    instance.setDate(dates, false);
                }
                if (dates.length === 2) {
                    callbacks.onDatePickerClose(dates);
                }
                updateDatePickerDisplay(instance, elements);
            }
        });

        picker = state.datePickerInstance;
        const initialSelectedDates = state.datePickerInstance.selectedDates;
        if (initialSelectedDates.length === 2) {
            callbacks.onDatePickerClose(initialSelectedDates);
        }

        // Re-measure after fonts load (initial sizing may use fallback font metrics), and
        // where the field comes back into view with other sizes
        document.fonts.ready.then(() => {
            if (state.datePickerInstance) {
                resizeDatePickerInput(state.datePickerInstance, elements);
            }
        });
        window.matchMedia('(max-width: 768px)').addEventListener('change', () => resizeDatePickerInput(picker, elements));
    }

    /** The selected dates as a string, for comparing one view with another. */
    function getDateRange() {
        return (picker?.selectedDates || []).map(date => URLParams.formatDate(date)).join('/');
    }

    /** The first and the last day chosen, as day indexes. */
    const getDays = () => (picker?.selectedDates || []).map(Utils.calendarDayIndex);

    function isShowingAllDates() {
        if (!picker) return true;
        const [start, end] = picker.selectedDates;
        return !!start && !!end && start <= picker.config.minDate && end >= picker.config.maxDate;
    }

    /** Selects everything the picker offers, as if picked by hand. */
    function showAllDates() {
        picker?.setDate([picker.config.minDate, picker.config.maxDate], true);
    }

    /**
     * Resizes the date picker input to fit its content
     * @param {Object} instance - Flatpickr instance
     * @param {Object} elements - DOM element references
     */
    function resizeDatePickerInput(instance, elements) {
        const input = instance.input;
        const sizer = elements.datePickerSizer;
        if (!sizer || !input) return;
        sizer.textContent = input.value || input.placeholder;
        input.style.width = `${sizer.offsetWidth + 2}px`;
    }

    // ========================================
    // EVENT LISTENERS
    // ========================================

    /**
     * Notes whether the visitor points or moves around with Tab. Browsers draw a focus ring
     * on a field that was clicked, and Safari on a button that focus comes back to after a tap.
     */
    function watchPointer() {
        const note = uses => document.documentElement.classList.toggle('uses-pointer', uses);
        document.addEventListener('pointerdown', () => note(true), true);
        document.addEventListener('keydown', e => { if (e.key === 'Tab') note(false); }, true);
    }

    /**
     * Initializes the logo menu with dropdown functionality
     * @param {Object} callbacks - Callback functions
     */
    function initLogoMenu(callbacks = {}) {
        const logoContainer = document.getElementById('logo-container');
        const logoMenu = document.getElementById('logo-menu');
        const settingsBtn = document.getElementById('settings-btn');
        const shareViewBtn = document.getElementById('share-view-btn');

        if (!logoContainer || !logoMenu) return;

        const setOpen = open => {
            logoMenu.classList.toggle('logo-menu-hidden', !open);
            logoContainer.setAttribute('aria-expanded', String(open));
        };
        const isOpen = () => !logoMenu.classList.contains('logo-menu-hidden');

        // Toggle menu on logo button click
        logoContainer.addEventListener('click', (e) => {
            e.stopPropagation();
            setOpen(!isOpen());
        });

        // Close menu when clicking outside
        document.addEventListener('click', (e) => {
            if (!logoMenu.contains(e.target) && !logoContainer.contains(e.target)) setOpen(false);
        });

        // Escape closes the menu and returns to its button; tabbing out closes it.
        const wrapper = logoMenu.parentElement;
        wrapper.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape' || !isOpen()) return;
            e.preventDefault();
            setOpen(false);
            logoContainer.focus();
        });
        wrapper.addEventListener('focusout', (e) => {
            if (e.relatedTarget && !wrapper.contains(e.relatedTarget)) setOpen(false);
        });

        // Choosing an item closes the menu before the item acts (hence capture).
        // Focus goes to the logo first, so a dialog the item opens has somewhere
        // visible to return it to.
        logoMenu.addEventListener('click', (e) => {
            if (!e.target.closest('a, button')) return;
            logoContainer.focus({ preventScroll: true });
            setOpen(false);
        }, true);

        shareViewBtn?.addEventListener('click', () => callbacks.onShareView?.());
        settingsBtn?.addEventListener('click', () => ModalManager.openSettingsModal());
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        // Date picker
        initDatePicker,
        getDateRange,
        getDates: () => picker?.selectedDates || [],
        getDays,
        isShowingAllDates,
        showAllDates,
        applyPreset,
        activePresets,
        isShowingOnlyToday,
        setDates,
        syncTimes,

        // Its calendar
        getCalendar: () => picker?.calendarContainer,
        openCalendar: () => picker?.open(),
        closeCalendar: () => picker?.close(),
        isCalendarOpen: () => Boolean(picker?.isOpen),
        onCalendarToggle,
        showDockedCalendar,
        markSpareWeek,

        // Event listeners
        watchPointer,
        initLogoMenu
    };
})();
