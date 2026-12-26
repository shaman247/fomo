/**
 * Time filter: "Now & Later", parts of the day as an OR filter, or a from/until
 * range. It narrows the selected dates, so FilterManager applies it per occurrence.
 *
 * "Now & Later" leaves out what is over. It is what dates with today in them start
 * with, so that the button says why the morning's events are missing; "Any Time"
 * brings them back. Parts and hours leave out what is over too.
 *
 * Hours run from 5 (5am) to 29 (5am the next day): what starts after midnight
 * belongs to the night before, as it does for dates (Utils.daysOf). So Friday's Late
 * Night has the film at 12:30am on Saturday, and Saturday's has not. A club night that
 * ends at 6am is part of its own night only, not of the next morning.
 */
const TimeSelector = (() => {
    const DAY_START = Constants.TIME.EARLY_MORNING_CUTOFF_HOUR, DAY_END = DAY_START + 24;
    const PARTS = {
        morning: { text: 'Morning', from: DAY_START, to: 12 },
        afternoon: { text: 'Afternoon', from: 12, to: 17 },
        evening: { text: 'Evening', from: 17, to: 21 },
        night: { text: 'Late Night', from: 21, to: DAY_END }
    };
    const NAMES = Object.keys(PARTS);
    // An event that began earlier matches when at least this much of it is left in the window.
    const MIN_OVERLAP_MINUTES = 60;

    const NOW = 'now', ANY = 'any'; // beside the parts and hours, in selection() and links

    let windows = null; // [{ from, to }] in order, never touching; null = no hours chosen
    let isNow = false;  // "Now & Later"; only without windows, on dates with today in them
    let hasToday = false; // whether the dates do; null = not known yet, and a link has set the times
    let onChange;
    let isToday = () => false;

    function hourName(hour) {
        const h = hour % 24;
        return `${h % 12 || 12}${h < 12 ? 'am' : 'pm'}`;
    }

    /** Windows in order, with the ones that touch joined; null when they cover the whole day. */
    function join(list) {
        const joined = [];
        for (const { from, to } of [...list].sort((a, b) => a.from - b.from)) {
            const last = joined.at(-1);
            if (last && from <= last.to) last.to = Math.max(last.to, to);
            else joined.push({ from, to });
        }
        return !joined.length || (joined[0].from === DAY_START && joined[0].to === DAY_END) ? null : joined;
    }

    const covers = ({ from, to }) => Boolean(windows?.some(w => w.from <= from && w.to >= to));
    const touches = ({ from, to }) => Boolean(windows?.some(w => w.from < to && w.to > from));
    /** The names of the parts selected, or null when the selection is not made of whole parts. */
    function wholeParts() {
        const names = NAMES.filter(name => covers(PARTS[name]));
        const union = join(names.map(name => PARTS[name]));
        return names.length && JSON.stringify(union) === JSON.stringify(windows) ? names : null;
    }

    /** null for any time, else ['now'], part names or 'from-to' hours, as links and history keep them. */
    function selection() {
        if (windows === null) return isNow ? [NOW] : null;
        return wholeParts() ?? windows.map(({ from, to }) => `${from}-${to}`);
    }

    function parse(value) {
        if (Object.hasOwn(PARTS, value)) return PARTS[value];
        const [, from, to] = (/^(\d{1,2})-(\d{1,2})$/.exec(value) || []).map(Number);
        return from >= DAY_START && to <= DAY_END && from < to ? { from, to } : null;
    }

    /** The times for a link: null when its dates bring them along anyway. */
    function linkValue() {
        if (windows === null && isNow === Boolean(hasToday)) return null;
        return selection() ?? [ANY];
    }

    function setSelection(values) {
        windows = join((values || []).map(parse).filter(Boolean));
        isNow = windows === null && Boolean(values?.includes(NOW));
        panel.refresh();
    }

    /** What the dates start with. */
    function reset() {
        setSelection(hasToday ? [NOW] : null);
    }

    /**
     * The dates changed. Hours stay as chosen; without any, dates that now have
     * today in them get "Now & Later", and others lose it.
     */
    function followDates(includeToday) {
        const isKnown = hasToday !== null;
        if (!includeToday) isNow = false;
        else if (isKnown && !hasToday && windows === null) isNow = true;
        hasToday = includeToday;
        panel.refresh();
    }

    /** @param {Array|null} next - Windows; null puts back what the dates start with */
    function commit(next) {
        if (next) { windows = next; isNow = false; panel.refresh(); }
        else reset();
        onChange?.();
    }

    function choose(values) {
        setSelection(values);
        onChange?.();
    }

    /**
     * An occurrence on the clock of the day it counts for, in minutes: 12:30am is 24:30
     * of the evening before. A run of days is taken to keep its hours every day.
     */
    function clockOf(occurrence) {
        const { start } = occurrence, end = Utils.listedEnd(occurrence), isRun = Utils.isRun(occurrence);
        const { first, last } = Utils.daysOf(occurrence), minute = Utils.minuteOfDayInZone(start);
        const from = minute + (Utils.dayIndexInZone(start) - first) * 24 * 60;
        const length = !end ? 0 : isRun ? Math.max(0, Utils.minuteOfDayInZone(end) - minute) : (end - start) / 60000;
        return { from, length, isRun, first, last };
    }

    /**
     * Whether an occurrence is on at the selected times: it starts in them, or
     * enough of it is left. A start that is not listed may be at any hour, so it matches until
     * the times are over; opening hours that are not listed do not (most are by day).
     * @param {Object} occurrence - Parsed occurrence
     * @param {{first: number, last: number, now: ?number}} [days] - The days whose hours count (day
     *   indexes). now: on the last of them, the minute it is (1am is 25 * 60): a run that has
     *   closed for the day is left out
     * @param {boolean} [isOpen] - Whether it has opening hours, not a start (Schedule.isOpen)
     */
    function matches(occurrence, days = { first: -Infinity, last: Infinity }, isOpen = Utils.isRun(occurrence)) {
        if (windows === null) return true;
        const { from, length, isRun, first, last } = clockOf(occurrence);
        if (!Utils.isTimeListed(occurrence.originalStartTime)) {
            return !isOpen && !((isRun || first === days.last) && days.now >= windows.at(-1).to * 60);
        }
        if (isRun && length && days.now >= from + length) return false;
        // A session that goes on past noon has hours on the next day as well
        const offsets = isRun ? [-1, 0, 1] : last > first ? [0, 1] : [0];
        return offsets.some(offset => (isRun || (first + offset >= days.first && first + offset <= days.last))
            && windows.some(w => {
                const opens = (w.from + offset * 24) * 60, closes = (w.to + offset * 24) * 60;
                return (from >= opens && from < closes)
                    || Math.min(from + length, closes) - Math.max(from, opens) >= MIN_OVERLAP_MINUTES;
            }));
    }

    /**
     * Where a matching occurrence goes under the selected times. People who choose hours think
     * of when to be there, so the start decides and the end does not.
     * @returns {number} 0: starts in them, 1: started before and is still on, 2: no time listed
     */
    function placeOf(occurrence) {
        if (windows === null) return 0;
        if (!Utils.isTimeListed(occurrence.originalStartTime)) return 2;
        const { from } = clockOf(occurrence);
        return windows.some(w => from >= w.from * 60 && from < w.to * 60) ? 0 : 1;
    }

    /** What to call the ones that started before: "Starts before 5pm". */
    const earlierText = () => windows?.length === 1 ? `Starts before ${hourName(windows[0].from)}` : 'Starts earlier';

    function rangeName({ from, to }) {
        if (to === DAY_END) return `After ${hourName(from)}`;
        return from === DAY_START ? `Before ${hourName(to)}` : `${hourName(from)}–${hourName(to)}`;
    }

    function label() {
        if (windows === null) return isNow ? 'Now & Later' : 'Any Time';
        const names = wholeParts();
        if (names?.length === 1) return PARTS[names[0]].text;
        return windows.length === 1 ? rangeName(windows[0]) : `${(names || windows).length} Times`;
    }

    function toggle(name, checked) {
        const part = PARTS[name];
        if (checked) { commit(join([...(windows || []), part])); return; }
        // Cut the part out of the windows it is in
        commit(join((windows || []).flatMap(({ from, to }) => [
            { from, to: Math.min(to, part.from) }, { from: Math.max(from, part.to), to }
        ]).filter(w => w.from < w.to)));
    }

    /** A part that is already behind us today is left out, unless it is selected. */
    function isPast({ to }) {
        const hour = Utils.hourInZone(new Date());
        return isToday() && (hour < DAY_START ? hour + 24 : hour) >= to;
    }

    /** Whether it is evening now, until midnight. */
    const isEvening = () => Utils.hourInZone(new Date()) >= PARTS.evening.from;

    function hourSelect(name, hours, any, value, onPick) {
        const wrapper = document.createElement('label');
        const select = document.createElement('select');
        select.dataset.focusKey = name;
        for (const hour of hours) {
            const option = document.createElement('option');
            option.value = hour;
            option.textContent = hour === any ? 'Any' : hourName(hour);
            select.append(option);
        }
        select.value = value;
        select.addEventListener('change', () => onPick(Number(select.value)));
        wrapper.append(document.createTextNode(name), select);
        return wrapper;
    }

    function rangeRow() {
        const row = document.createElement('div');
        row.className = 'time-selector-range';
        row.setAttribute('role', 'group');
        row.setAttribute('aria-label', 'Hours');
        const from = windows?.[0].from ?? DAY_START, to = windows?.at(-1).to ?? DAY_END;
        const hours = Array.from({ length: 24 }, (_, i) => DAY_START + i);
        row.append(
            hourSelect('From', hours, DAY_START, from,
                hour => commit(join([{ from: hour, to: to > hour ? to : DAY_END }]))),
            hourSelect('Until', hours.map(hour => hour + 1), DAY_END, to,
                hour => commit(join([{ from: from < hour ? from : DAY_START, to: hour }]))));
        return row;
    }

    function draw() {
        const rows = [panel.checkbox({ key: '', text: 'Any Time',
            state: () => ({ checked: !isFiltering(), indeterminate: isFiltering() }),
            onChange: () => choose(null) })];
        if (hasToday) {
            rows.push(panel.checkbox({ key: NOW, text: 'Now & Later', hint: 'not over yet',
                state: () => ({ checked: isNow, indeterminate: false }),
                onChange: () => choose(isNow ? null : [NOW]) }));
        }
        for (const name of NAMES) {
            const part = PARTS[name];
            if (isPast(part) && !touches(part)) continue;
            rows.push(panel.checkbox({ key: name, text: part.text, hint: rangeName(part).toLowerCase(),
                state: () => ({ checked: covers(part), indeterminate: touches(part) && !covers(part) }),
                onChange: () => toggle(name, !covers(part)) }));
        }
        rows.push(rangeRow());
        if (isNow) rows.push(panel.message('Events that are over are hidden.'));
        else if (windows) rows.push(panel.message(`${hasToday ? 'Events that are over and multi-day' : 'Multi-day'} events without listed hours are hidden.`));
        return rows;
    }

    const panel = createSelectorPanel({ id: 'time', noun: 'Time of day', label, isOn: () => windows !== null, draw, width: 280 });

    const isFiltering = () => windows !== null || isNow;

    /**
     * @param {string[]} [values] - From a link: see selection(), or 'any'
     * @param {Function} callback - after a choice in the panel
     * @param {function(): boolean} showsOnlyToday - whether today is the only date selected;
     *   after midnight, the day of the night that is on
     */
    function init(values, callback, showsOnlyToday) {
        onChange = callback;
        isToday = showsOnlyToday;
        hasToday = values?.some(value => value === ANY || value === NOW || parse(value)) ? null : false;
        setSelection(values);
        panel.attach();
    }

    return {
        init, selection, setSelection, linkValue, reset, followDates, matches, placeOf, earlierText, label,
        isEvening,
        showAny: () => choose(null),
        /** Whether hours were chosen, beyond what the dates start with. */
        hasHours: () => windows !== null,
        /** Whether they go on after midnight, into the day after the last date. */
        runsPastMidnight: () => windows !== null && windows.at(-1).to > 24,
        /** Whether events that are over are shown. */
        showsOver: () => !isFiltering()
    };
})();
