/**
 * When an event is on, as a visitor would put it, however its site listed it: one market
 * comes as a run ("Oct 28 – Jan 3"), the next as sixty single days.
 *
 * - On for days: come on any of them, so the last day counts. A run, or something to drop
 *   in on (an exhibition, a market) on most days in a row.
 * - At a time: everything else, so the hour counts and, when it comes again, how often. A
 *   show stays one when only its season is listed: it has a curtain time, we don't know it.
 *
 * @module Schedule
 */
const Schedule = (() => {
    // A museum that is closed on Mondays is on for days; a market on four fixed days a week is not
    const MOST_DAYS = .6;
    // Of the weeks between the first and last date: a class that skips the holidays is still weekly
    const MOST_WEEKS = .75;
    const DAYS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
    const LONG_DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
    const NTH = ['1st', '2nd', '3rd', '4th', '5th'];

    const weekdayOf = day => (day + 4) % 7; // day index 0 was a Thursday
    // By what people do there, not by the groups of the filter: a reading has a start to be there for, too
    const isOf = (event, categories, types) => categories.includes(FormatColors.categoryFor(event)) || types.includes(event.event_type);
    const isShow = event => isOf(event, ['Shows', 'Sports'], ['Reading', 'Storytime']);
    const isDropIn = event => isOf(event, ['Exhibits', 'Markets'], ['Self-Paced Challenge']);
    const onScreen = event => (event.matching_occurrences?.length ? event.matching_occurrences : event.occurrences) || [];

    /** The days (day indexes) of an event's single dates, in order, each once. */
    function daysOf(event) {
        const days = new Set();
        for (const occurrence of event.occurrences || []) {
            if (!Utils.isRun(occurrence)) days.add(Utils.daysOf(occurrence).first);
        }
        return [...days].sort((a, b) => a - b);
    }

    /** Whether single dates add up to a run: something to drop in on, on most days from the first to the last. */
    function isOpenDaily(event) {
        if (!isDropIn(event) || !(event.occurrences?.length > 1)) return false;
        const days = daysOf(event);
        return days.length > 1 && (days.length - 1) / (days.at(-1) - days[0]) >= MOST_DAYS;
    }

    /** Whether an occurrence has opening hours, not a start to be there for. */
    const isOpen = (event, occurrence) => Utils.isRun(occurrence) ? !isShow(event) : isOpenDaily(event);

    /** Whether the event is on for days, on the dates on screen. An exhibition's opening night is not. */
    function isMultiDay(event) {
        const shown = onScreen(event);
        if (!shown.length) return false;
        if (!shown.every(Utils.isRun)) return isOpenDaily(event);
        return !isShow(event) || shown.some(({ originalStartTime }) => Utils.isTimeListed(originalStartTime));
    }

    /**
     * The occurrence a visitor can still make: the first one on the dates on screen that is
     * not over. A dated session is more use than the run it belongs to, so a span of days
     * only counts when there is nothing else. When all are over, the first of them.
     */
    function next(event, now = new Date()) {
        const all = onScreen(event), left = all.filter(occurrence => !Utils.isOccurrenceOver(occurrence, now));
        const pool = left.length ? left : all;
        return pool.find(occurrence => !Utils.isRun(occurrence)) || pool[0] || null;
    }

    /** What is on for days as one run, from its first to its last day; null for everything else. */
    function runOf(event, now = new Date()) {
        if (!isMultiDay(event)) return null;
        if (!isOpenDaily(event)) {
            const shown = onScreen(event);
            return shown.find(occurrence => !Utils.isOccurrenceOver(occurrence, now)) || shown[0];
        }
        const all = event.occurrences;
        const last = all.reduce((a, b) => Utils.effectiveEndMs(b) > Utils.effectiveEndMs(a) ? b : a);
        const start = all.reduce((a, b) => b.start < a.start ? b : a).start;
        return { start, end: new Date(Utils.effectiveEndMs(last)), originalStartTime: '', originalEndTime: '', precision: last.precision };
    }

    /**
     * The last day (day index) of what is on for days, or of a show's season without listed times.
     * Infinity when no end is published, null for what is at a time.
     */
    function lastDay(event, now = new Date()) {
        const shown = onScreen(event);
        const run = runOf(event, now) || (shown.length && shown.every(Utils.isRun) ? shown.reduce((a, b) => b.end > a.end ? b : a) : null);
        if (!run) return null;
        return run.precision?.end === 'open' ? Infinity : Utils.dayIndexInZone(new Date(Utils.effectiveEndMs(run)));
    }

    /** "5pm–10pm": the hours of what is on for days, on the next of the days on screen; '' when not listed. */
    function hours(event, now = new Date()) {
        const tonight = Utils.nightDayInZone(now), left = onScreen(event).filter(occurrence => !Utils.isOccurrenceOver(occurrence, now));
        const nextDay = Math.min(...left.map(occurrence => Math.max(tonight, Utils.daysOf(occurrence).first)));
        const next = left.find(occurrence => Utils.isTimeListed(occurrence.originalStartTime) && Utils.daysOf(occurrence).first <= nextDay);
        if (!next) return '';
        // The end of a show's run is that of its last night, not of each
        const end = isShow(event) && Utils.isRun(next) ? null : Utils.listedEnd(next);
        return Utils.formatTimeCompact(next.start) + (end ? `–${Utils.formatTimeCompact(end)}` : '');
    }

    /** "Fri", "Fri and Sat", "Wed–Sun", "Mon, Wed, Fri"; whole weeks and halves by their names. */
    function nameWeekdays(weekdays) {
        const has = new Set(weekdays), count = has.size;
        if (count === 7) return 'Daily';
        if (count === 1) return `${LONG_DAYS[weekdays[0]]}s`;
        if (count === 2 && has.has(0) && has.has(6)) return 'Weekends';
        if (count === 5 && !has.has(0) && !has.has(6)) return 'Weekdays';
        if (count === 6) return `Daily except ${DAYS[[0, 1, 2, 3, 4, 5, 6].find(day => !has.has(day))]}`;
        // In the order of the week from Monday, or from the day after a gap: Fri–Mon is one stretch
        const opens = [1, 2, 3, 4, 5, 6, 0].filter(day => has.has(day) && !has.has((day + 6) % 7));
        if (count > 2 && opens.length === 1) return `${DAYS[opens[0]]}–${DAYS[(opens[0] + count - 1) % 7]}`;
        if (count === 5) return '5 days a week';
        const names = [1, 2, 3, 4, 5, 6, 0].filter(day => has.has(day)).map(day => DAYS[day]);
        return names.length === 2 ? names.join(' and ') : names.join(', ');
    }

    /**
     * How often an event comes from today on: "Daily", "Saturdays", "Wed–Sun", "Every other
     * Friday", "2nd Tuesdays". '' for fewer than three dates, or dates without a pattern.
     * @param {?number} [shownDay] - '' too when this day (day index) is an exception to it
     */
    function howOften(event, now = new Date(), shownDay = null) {
        const tonight = Utils.nightDayInZone(now), days = daysOf(event).filter(day => day >= tonight);
        const count = days.length, first = days[0], length = days.at(-1) - first + 1;
        if (count < 3) return '';
        const dates = Array(7).fill(0), weeks = Array(7).fill(0);
        for (const day of days) dates[weekdayOf(day)]++;
        for (let day = first; day < first + length; day++) weeks[weekdayOf(day)]++;
        if (count >= 5 && count / length > 6 / 7 && weeks.every((n, day) => !n || dates[day])) return 'Daily';
        const weekly = DAYS.map((_, day) => day).filter(day => dates[day] > 1 && dates[day] / weeks[day] >= MOST_WEEKS);
        // One date out of line, like an extra show before New Year, does not break it
        if (weekly.reduce((sum, day) => sum + dates[day], 0) >= count * .9) {
            return shownDay !== null && !weekly.includes(weekdayOf(shownDay)) ? '' : nameWeekdays(weekly);
        }
        if (dates.filter(Boolean).length > 1) return '';

        const gaps = days.slice(1).map((day, i) => day - days[i]), name = LONG_DAYS[weekdayOf(first)];
        if (gaps.every(gap => gap === 14)) return `Every other ${name}`;
        if (!gaps.every(gap => gap === 28 || gap === 35)) return '';
        const nth = new Set(days.map(day => Math.ceil(new Date(day * 86400000).getUTCDate() / 7)));
        const isLast = days.every(day => new Date((day + 7) * 86400000).getUTCMonth() !== new Date(day * 86400000).getUTCMonth());
        // A 4th Friday that is always the last one could be either
        if (nth.size === 1 && !isLast) return `${NTH[[...nth][0] - 1]} ${name}s`;
        return isLast && nth.size > 1 ? `Last ${name}s` : 'Monthly';
    }

    /**
     * What is worth knowing beside the time an event leads with: the hours of what is on for
     * days, the last day of a show without listed times, or how often it comes.
     */
    function note(event, now = new Date()) {
        if (isMultiDay(event)) return hours(event, now);
        const shown = onScreen(event);
        if (!shown.length) return '';
        const next = shown.find(occurrence => !Utils.isRun(occurrence) && !Utils.isOccurrenceOver(occurrence, now));
        if (next || !shown.every(Utils.isRun)) return howOften(event, now, next ? Utils.daysOf(next).first : null);
        const last = shown.reduce((a, b) => b.end > a.end ? b : a);
        return last.precision?.end === 'open' ? '' : `Through ${Utils.formatDateShort(new Date(Utils.effectiveEndMs(last)))}`;
    }

    return { isOpenDaily, isOpen, isMultiDay, next, runOf, lastDay, hours, howOften, note };
})();
