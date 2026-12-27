/**
 * When an event is, in the words of its card: what matters now ("In 25 min",
 * "Saturday, Jan 3, 8pm", "Through Jan 30"), and when it comes again.
 *
 * @module EventTimes
 */
const EventTimes = (() => {
    // Starting sooner than this, it counts down instead of naming the time
    const COUNTDOWN_MINUTES = 60;
    // So many of the next dates are named; more are counted
    const NAMED_DATES = 2;

    const time = date => Utils.formatTimeCompact(date);
    const dayOf = occurrence => Utils.dayIndexInZone(occurrence.start);
    const isTimed = occurrence => Utils.isTimeListed(occurrence.originalStartTime);
    const lowerFirst = text => text[0].toLowerCase() + text.slice(1);
    const listOf = texts => texts.length < 2 ? texts.join('') : `${texts.slice(0, -1).join(', ')} and ${texts.at(-1)}`;

    /**
     * What to say first, and the rest of it: "Now" "until 6pm", "8pm" "to 10pm".
     * @returns {{lead: string, rest: string, isLive: boolean, text: string}}
     *   isLive: it is on or about to start; text: both, as one phrase
     */
    function words(event, now = new Date()) {
        const say = (lead, rest = '', { comma = false, isLive = false } = {}) =>
            ({ lead, rest, isLive, text: [lead, rest].filter(Boolean).join(comma ? ', ' : ' ') });
        const run = Schedule.runOf(event, now), occurrence = run || Schedule.next(event, now);
        if (!occurrence) return say('');
        const daysAway = dayOf(occurrence) - Utils.dayIndexInZone(now), { start } = occurrence;
        const day = daysAway === 0 ? 'Today' : daysAway === 1 ? 'Tomorrow' : Utils.formatDay(start, daysAway > 0 && daysAway < 7);

        if (run) {
            const hours = Schedule.hours(event, now).replace('–', ' to '), lastDay = Utils.formatDateShort(new Date(Utils.effectiveEndMs(run)));
            if (Utils.isOccurrenceOver(run, now)) return say('Ended', lastDay);
            // The end of an open run is not a published date
            const isOpenEnded = run.precision?.end === 'open';
            if (daysAway > 0) return say(`Opens ${Utils.formatDateShort(start)}`, isOpenEnded ? hours : `to ${lastDay}`, { comma: isOpenEnded });
            return say(isOpenEnded ? 'Ongoing' : `Through ${lastDay}`, hours, { comma: true });
        }
        // A show's season without its times: it may be dark today
        if (Utils.isRun(occurrence)) {
            const season = Schedule.note(event, now);
            return say('See site', season ? `for times, ${lowerFirst(season)}` : 'for times');
        }
        if (Utils.isOccurrenceOver(occurrence, now)) {
            return say('Ended', [daysAway === 0 ? 'today' : day, isTimed(occurrence) ? time(start) : ''].filter(Boolean).join(', '));
        }
        if (!isTimed(occurrence)) return say(day, 'time on the event’s site', { comma: true });
        const end = Utils.listedEnd(occurrence), minutes = Math.ceil((start - now) / 60000);
        if (minutes <= 0) return say('Now', end ? `until ${time(end)}` : `since ${time(start)}`, { isLive: true });
        if (minutes < COUNTDOWN_MINUTES) return say(`In ${minutes} min`, time(start) + (end ? ` to ${time(end)}` : ''), { comma: true, isLive: true });
        if (daysAway !== 0) return say(`${day}, ${time(start)}`, end ? `to ${time(end)}` : '');
        return say(time(start), end ? `to ${time(end)}` : 'today');
    }

    /**
     * When it comes again.
     * @returns {{sameDay: string, dates: string, more: number}} sameDay: "Also at 9pm today";
     *   dates: how often it comes, or its next dates; more: how many dates that leaves unnamed
     */
    function again(event, now = new Date()) {
        const nothing = { sameDay: '', dates: '', more: 0 };
        const shown = Schedule.next(event, now), run = Schedule.runOf(event, now);
        if (!shown) return nothing;
        const shownDay = dayOf(shown), all = event.occurrences || [];
        const later = run ? [] : all.filter(occurrence => occurrence.start > shown.start && occurrence.start > now
            && isTimed(occurrence) && dayOf(occurrence) === shownDay);
        const sameDay = later.length ? `Also at ${listOf([...new Set(later.map(({ start }) => time(start)))])} ${shownDay === Utils.dayIndexInZone(now) ? 'today' : 'that day'}` : '';

        const seen = new Set([shownDay]);
        const others = all.filter(occurrence => !Utils.isRun(occurrence) && !Utils.isOccurrenceOver(occurrence, now)
            && !seen.has(dayOf(occurrence)) && seen.add(dayOf(occurrence)));
        const often = Schedule.howOften(event, now);
        if (!others.length) return { ...nothing, sameDay };
        if (run) {
            // Of a run without days off, the last day says it all
            const isEveryDay = often === 'Daily' || others.length === dayOf(others.at(-1)) - shownDay;
            return isEveryDay ? nothing : { ...nothing, dates: `Open ${often ? often.replace(/^Daily/, 'daily') : 'most days'}`, more: others.length };
        }
        if (often) {
            // A date out of line with the rest: "Also Wednesdays"
            const isException = !Schedule.howOften(event, now, Utils.daysOf(shown).first);
            return { sameDay, dates: isException ? `Also ${often.replace(/^(Daily|Every|Week|Last|Monthly)/, lowerFirst)}` : often, more: others.length };
        }
        // Not "and 1 more date" where the date itself fits
        const named = others.slice(0, others.length === NAMED_DATES + 1 ? NAMED_DATES + 1 : NAMED_DATES);
        return { sameDay, dates: `Also ${listOf(named.map(({ start }) => Utils.formatDay(start)))}`, more: others.length - named.length };
    }

    return { words, again };
})();
