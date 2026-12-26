/**
 * CalendarLinks — an event as a calendar entry: a Google Calendar link, and an
 * iCalendar file for Apple Calendar, Outlook and the rest.
 *
 * An entry with a listed start time is made of instants, whatever zone the device
 * is in. Everything else is an all-day entry: a date without a time, and a run of
 * days (an exhibition, a fair).
 *
 * @module CalendarLinks
 */
const CalendarLinks = (() => {
    // Length of an entry whose end is not listed. The entry's text says so.
    const DEFAULT_HOURS = 2;
    const HOUR_MS = 3600000;
    const MAX_LINE_BYTES = 75;

    /**
     * The date an entry is made for: the next one, of the dates the filters
     * selected if any is left, else of all. One that has begun and is not over is
     * the choice only without a later one. A session comes before a run of days: a
     * show's dates are often listed beside the span they fall in.
     * @returns {Object|null} Parsed occurrence
     */
    function nextOccurrence(event, now = new Date()) {
        const isLeft = occ => occ.start instanceof Date && occ.end instanceof Date && !Utils.isOccurrenceOver(occ, now);
        const hasBegun = occ => Utils.isTimeListed(occ.originalStartTime) && occ.start <= now;
        for (const occurrences of [event.matching_occurrences, event.occurrences]) {
            const left = (occurrences || []).filter(isLeft);
            const sessions = left.filter(occ => !Utils.isRun(occ));
            if (left.length) return sessions.find(occ => !hasBegun(occ)) || sessions[0] || left[0];
        }
        return null;
    }

    /** First and last day (day indexes) of an all-day entry. */
    function daysOf(occurrence, now) {
        const { start, end, precision } = occurrence;
        // A run that is on starts today: its past days are no use in a calendar.
        // One without a known end is a single day.
        const first = Math.max(Utils.dayIndexInZone(start), Utils.dayIndexInZone(now));
        const last = precision?.end === 'open' ? first
            : Math.max(first, Utils.dayIndexInZone(new Date(Utils.effectiveEndMs({ start, end }))));
        return { first, last };
    }

    /**
     * What goes in the calendar for an event's next date.
     * @param {Object} event
     * @param {Object} details
     * @param {string} [details.place] - Venue and address on one line
     * @param {string} [details.site] - The event's own page
     * @param {string} [details.url] - Link back to the event here
     * @param {Date} [now]
     * @returns {Object|null} The entry, or null when every date is over
     */
    function entry(event, { place = '', site = '', url = '' } = {}, now = new Date()) {
        const occurrence = nextOccurrence(event, now);
        if (!occurrence) return null;

        const { start } = occurrence;
        const isTimed = Utils.isTimeListed(occurrence.originalStartTime) && !Utils.isRun(occurrence);
        const result = { id: event.id, title: Utils.formatPlain(event.name || ''), place, url };
        const listed = dateText([occurrence]);
        let note = '';
        if (isTimed) {
            let end = Utils.listedEnd(occurrence);
            if (!end) note = `No end time is listed: this entry is set to ${DEFAULT_HOURS} hours.`;
            end ||= new Date(start.getTime() + DEFAULT_HOURS * HOUR_MS);
            result.day = dayStamp(Utils.dayIndexInZone(start));
            result.from = utcStamp(start);
            result.to = utcStamp(end);
            result.zoned = zonedTimes(start, end);
            result.when = listed;
        } else {
            const { first, last } = daysOf(occurrence, now);
            result.allDay = true;
            result.day = result.from = dayStamp(first);
            result.to = dayStamp(last + 1); // the day after, in both formats
            const noon = day => new Date(Utils.dayStartMsInZone(day) + 12 * HOUR_MS);
            const days = dateText([{ start: noon(first), end: noon(last) }]);
            result.when = `${days}, all day`;
            // What the entry's days leave out: opening times, "Through Nov 8"
            if (days !== listed) note = `Listed as: ${listed}`;
        }
        result.details = [Utils.formatPlain(event.description || ''), note,
            site && `Event page: ${site}`, url && `On the map: ${url}`].filter(Boolean).join('\n\n');
        return result;
    }

    const dateText = occurrences => Utils.buildEventDateTime({ occurrences }).matchingText;
    const utcStamp = date => date.toISOString().replace(/[-:]|\.\d+/g, '');
    const dayStamp = day => new Date(day * Constants.TIME.ONE_DAY_MS).toISOString().slice(0, 10).replaceAll('-', '');

    /**
     * The same times on the city's clock, or null when the entry spans a clock
     * change. A calendar shows "7pm" for these, and "7pm (12am GMT)" for UTC times.
     */
    function zonedTimes(start, end) {
        const zone = window.__CITY__?.timezone;
        const wallMs = date => Utils.dayIndexInZone(date) * Constants.TIME.ONE_DAY_MS + Utils.minuteOfDayInZone(date) * 60000;
        const offsetMinutes = date => Math.round((wallMs(date) - date) / 60000);
        const offset = offsetMinutes(start);
        if (!zone || offsetMinutes(end) !== offset) return null;
        const digits = number => String(Math.floor(number)).padStart(2, '0');
        const stamp = date => utcStamp(new Date(wallMs(date))).slice(0, -1);
        return { zone, from: stamp(start), to: stamp(end),
            offset: `${offset < 0 ? '-' : '+'}${digits(Math.abs(offset) / 60)}${digits(Math.abs(offset) % 60)}` };
    }

    function googleUrl({ title, from, to, place, details }) {
        const params = new URLSearchParams({ action: 'TEMPLATE', text: title, dates: `${from}/${to}`, details, location: place });
        return `https://calendar.google.com/calendar/render?${params}`;
    }

    // ---- iCalendar (RFC 5545) ----

    /** Text value: the four characters with a meaning are escaped, control characters dropped. */
    function icsText(text) {
        return text.replace(/\r\n?/g, '\n')
            .replace(/[\u0000-\u0008\u000B-\u001F\u007F]/g, '')
            .replace(/[\\;,]/g, '\\$&')
            .replace(/\n/g, '\\n');
    }

    /** Folds a content line at 75 bytes of UTF-8, never inside a character. */
    function foldLine(line) {
        let folded = '', bytes = 0;
        for (const char of line) {
            const code = char.codePointAt(0);
            const size = code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4;
            if (bytes + size > MAX_LINE_BYTES) {
                folded += '\r\n ';
                bytes = 1; // the space counts
            }
            folded += char;
            bytes += size;
        }
        return folded;
    }

    function ics(entry, now = new Date()) {
        const { id, title, from, to, zoned, allDay, place, details, url } = entry;
        const site = window.location.hostname;
        const dateType = allDay ? ';VALUE=DATE' : zoned ? `;TZID=${zoned.zone}` : '';
        const lines = [
            'BEGIN:VCALENDAR',
            'VERSION:2.0',
            `PRODID:-//${site}//Events//EN`,
            'CALSCALE:GREGORIAN',
            'METHOD:PUBLISH',
            // The zone has to be defined; its offset on this date is all the entry needs
            ...(zoned ? ['BEGIN:VTIMEZONE', `TZID:${zoned.zone}`, 'BEGIN:STANDARD', 'DTSTART:19700101T000000',
                `TZOFFSETFROM:${zoned.offset}`, `TZOFFSETTO:${zoned.offset}`, 'END:STANDARD', 'END:VTIMEZONE'] : []),
            'BEGIN:VEVENT',
            // The same date added twice stays one entry
            `UID:${id}-${from}@${site}`,
            `DTSTAMP:${utcStamp(now)}`,
            `DTSTART${dateType}:${zoned?.from || from}`,
            `DTEND${dateType}:${zoned?.to || to}`,
            `SUMMARY:${icsText(title)}`,
            place && `LOCATION:${icsText(place)}`,
            details && `DESCRIPTION:${icsText(details)}`,
            url && `URL:${url}`,
            // An all-day entry should not make the whole day read as busy
            allDay && 'TRANSP:TRANSPARENT',
            'END:VEVENT',
            'END:VCALENDAR'
        ];
        return lines.filter(Boolean).map(line => `${foldLine(line)}\r\n`).join('');
    }

    /** "blue-note-quartet-20261226.ics" */
    function fileName({ title, day }) {
        const slug = Utils.normalizeForSearch(title).replace(/[^\p{L}\p{N}]+/gu, '-').slice(0, 50).replace(/^-|-$/g, '');
        return `${slug || 'event'}-${day}.ics`;
    }

    /** The native apps' web views have nothing that takes a downloaded file. */
    const canSaveFiles = () => !navigator.userAgent.includes('FomoApp');

    return { nextOccurrence, entry, googleUrl, ics, fileName, canSaveFiles };
})();
