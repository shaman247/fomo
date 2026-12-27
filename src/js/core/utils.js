const Utils = (() => {
    function escapeHtml(unsafe) {
        if (typeof unsafe !== 'string') return '';
        return unsafe
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    // Scratch element for decodeHtml, created lazily and reused so hot loops
    // (Phase 2 transform, search-index build, popup renders) don't pay for a
    // fresh <textarea> + HTML parse per string.
    let _decodeTextarea = null;

    function decodeHtml(html) {
        if (typeof html !== 'string') return '';
        // Entity references always contain '&', so other strings decode to
        // themselves. (The parser would also normalize \r to \n, but exported
        // data never contains bare carriage returns.)
        if (!html.includes('&')) return html;
        if (!_decodeTextarea) _decodeTextarea = document.createElement("textarea");
        _decodeTextarea.innerHTML = html;
        return _decodeTextarea.value;
    }

    // Markdown-like bold and italics. Marks inside words (user_name, "Sh*t and F*ck"),
    // footnotes ("Dec 14*") and bullets ("* Free") are not markers. Bold comes first:
    // ** contains *.
    const BOLD_RES = [/(?<!\w)\*\*(?=\S)(.*?\S)\*\*(?!\w)/g, /(?<!\w)__(.*?)__(?!\w)/g];
    const ITALIC_RES = [/(?<![\w*])\*(?=[^\s*])(.*?[^\s*])\*(?![\w*])/g, /(?<!\w)_(.*?)_(?!\w)/g];

    /**
     * Crawled text as HTML that is safe to assign to innerHTML: entities are
     * decoded, everything is escaped, and only then are bold and italics added.
     * The order matters: escaping before decoding would let "&lt;img ...&gt;"
     * through as live markup.
     */
    function formatAndSanitize(text) {
        if (typeof text !== 'string') return '';
        let html = escapeHtml(decodeHtml(text));
        for (const re of BOLD_RES) html = html.replace(re, '<strong>$1</strong>');
        for (const re of ITALIC_RES) html = html.replace(re, '<em>$1</em>');
        return html;
    }

    /** A venue's address without its country, which most of them have in the data and some do not. */
    const formatAddress = address => (address || '').replace(/, (?:USA|United States)$/, '');

    /**
     * The same text without the bold and italics markers, as plain text for
     * textContent and labels. Not escaped: never assign it to innerHTML.
     */
    function formatPlain(text) {
        if (typeof text !== 'string') return '';
        let plain = decodeHtml(text);
        if (!/[*_]/.test(plain)) return plain;
        for (const re of [...BOLD_RES, ...ITALIC_RES]) plain = plain.replace(re, '$1');
        return plain;
    }

    function isValidUrl(string) {
        return string && (string.startsWith('http://') || string.startsWith('https://'));
    }

    // The app's timezone, injected by build.js (window.__CITY__.timezone). Used to
    // interpret event dates/times and "today" regardless of the user's local zone.
    const APP_TIMEZONE = (typeof window !== 'undefined' && window.__CITY__ && window.__CITY__.timezone) || 'America/New_York';

    // Event instants are always shown in APP_TIMEZONE: a 7pm show reads 7pm on a
    // visitor's laptop in London too, not as the device-local 11pm.
    const _dateFormatter = new Intl.DateTimeFormat('en-US', { timeZone: APP_TIMEZONE, month: 'short', day: 'numeric' });
    const _timeFormatter = new Intl.DateTimeFormat('en-US', { timeZone: APP_TIMEZONE, hour: 'numeric', minute: 'numeric', hour12: true });
    const _weekdayFormatter = new Intl.DateTimeFormat('en-US', { timeZone: APP_TIMEZONE, weekday: 'short' });
    const _longWeekdayFormatter = new Intl.DateTimeFormat('en-US', { timeZone: APP_TIMEZONE, weekday: 'long' });
    const _dayFormatter = new Intl.DateTimeFormat('en-US', { timeZone: APP_TIMEZONE, day: 'numeric' });
    /** "Dec 23" */
    const formatDateShort = date => _dateFormatter.format(date);
    /** "Wed 23" */
    const formatWeekday = date => `${_weekdayFormatter.format(date)} ${_dayFormatter.format(date)}`;
    /** "Wed, Dec 23", or with the whole weekday "Wednesday, Dec 23" */
    const formatDay = (date, isLong = false) => `${(isLong ? _longWeekdayFormatter : _weekdayFormatter).format(date)}, ${formatDateShort(date)}`;

    /**
     * Formats a time string in compact form (e.g., "7pm" instead of "7:00 PM")
     * @param {Date} date - Date object to format time from
     * @returns {string} Formatted time string
     */
    function formatTimeCompact(date) {
        return _timeFormatter.format(date)
            .replace(':00', '')
            .replace(' AM', 'am')
            .replace(' PM', 'pm')
            .replace(' ', '');
    }

    /**
     * The end an occurrence counts by (epoch ms). One session is one night out: a club
     * night from 11pm to 6am ends with the day it began on. Only one that goes on past
     * noon is on the next day too. A run of days has its last day the day before when it
     * closes by the early-morning cutoff. Days and hours are the city's, not the device's.
     */
    function effectiveEndMs({ start, end }) {
        const endDay = dayIndexInZone(end);
        const isOvernight = endDay !== dayIndexInZone(start);
        const lastMinute = 60 * (isRun({ start, end }) ? Constants.TIME.EARLY_MORNING_CUTOFF_HOUR : 12);
        if (isOvernight && minuteOfDayInZone(end) <= lastMinute) return dayStartMsInZone(endDay) - 1;
        return end.getTime();
    }

    /**
     * The first and last day (day indexes) an occurrence counts for. A night belongs to
     * the day it began on: what starts after midnight, before the early-morning cutoff,
     * counts for the day before, unless most of it comes after the cutoff (a 4am hike, a
     * fair listed from 12am). Kept on the occurrence, which does not change once parsed.
     */
    function daysOf(occurrence) {
        if (!occurrence.days) {
            const { start, end } = occurrence, cutoff = 60 * Constants.TIME.EARLY_MORNING_CUTOFF_HOUR;
            const day = dayIndexInZone(start), minute = minuteOfDayInZone(start);
            const ends = listedEnd(occurrence), isLate = minute < cutoff && !isRun(occurrence)
                && !(ends && (ends - start) / 60000 > 2 * (cutoff - minute));
            const first = isLate ? day - 1 : day;
            occurrence.days = { first, last: isLate ? first : Math.max(first, dayIndexInZone(new Date(effectiveEndMs({ start, end })))) };
        }
        return occurrence.days;
    }

    /** Whether a listed time was given: an occurrence without one starts and ends at noon. */
    const isTimeListed = text => Boolean(text && text.trim());

    /** Whether an occurrence is a run of days (an exhibition, a fair), not one session. */
    function isRun({ start, end }) {
        const length = end - start, day = Constants.TIME.ONE_DAY_MS;
        // Two days are an hour shorter when the clocks go forward between them
        return Math.abs(length - day) <= day / 24 ? wallMs(end) - wallMs(start) >= day : length >= day;
    }

    /**
     * When a session or run ends, or null when that is not listed. A session that
     * ends before it starts ("10pm – 4am") ends the next day; its date is missing.
     */
    function listedEnd({ start, end, originalStartTime, originalEndTime }) {
        if (!isTimeListed(originalEndTime) || end - start === 0) return null;
        return end > start || !isTimeListed(originalStartTime) ? end : new Date(instantMs(wallMs(end) + Constants.TIME.ONE_DAY_MS));
    }

    /**
     * Whether an occurrence can no longer be attended. One without a listed end
     * counts as over a few hours after it starts, one without any time when its
     * day is over.
     * @param {Object} occurrence - Parsed occurrence
     * @param {Date} [now]
     * @returns {boolean}
     */
    function isOccurrenceOver(occurrence, now = new Date()) {
        const { start, end, originalStartTime } = occurrence;
        const listed = listedEnd(occurrence);
        if (listed) return listed <= now;
        if (isTimeListed(originalStartTime) && !isRun(occurrence)) {
            return start.getTime() + Constants.TIME.ASSUMED_LENGTH_MS <= now.getTime();
        }
        return end < now && dayIndexInZone(end) < dayIndexInZone(now);
    }

    const isValidDate = date => date instanceof Date && !isNaN(date);
    const lastDayOf = occ => isValidDate(occ.end)
        ? dayIndexInZone(new Date(effectiveEndMs(occ))) : dayIndexInZone(occ.start);

    /**
     * Returns structured datetime data for an event, separating occurrences that
     * match the active date filter from those that don't. The popup uses this to
     * show matching dates prominently while keeping the rest accessible. Dates
     * already over are left out of the rest, unless there is nothing else to show.
     *
     * @param {Object} event - Event with `occurrences` and optional `matching_occurrences`
     * @returns {{matchingText: string, otherText: string, otherCount: number, otherParts: number}}
     *   otherCount is the number of other dates; otherParts how many ranges or
     *   dates otherText lists them as
     */
    function buildEventDateTime(event) {
        const all = event && Array.isArray(event.occurrences) ? event.occurrences : null;
        if (!all || all.length === 0) {
            return { matchingText: 'Date/Time N/A', otherText: '', otherCount: 0, otherParts: 0 };
        }

        if (all.length === 1) {
            return { matchingText: formatSingleOccurrence(all[0]), otherText: '', otherCount: 0, otherParts: 0 };
        }

        const matching = Array.isArray(event.matching_occurrences) ? event.matching_occurrences : all;
        const matchingStarts = new Set(matching.filter(o => isValidDate(o.start)).map(o => o.start.getTime()));
        const matchingOccs = [];
        const otherOccs = [];
        for (const occ of all) {
            if (!isValidDate(occ.start)) continue;
            (matchingStarts.has(occ.start.getTime()) ? matchingOccs : otherOccs).push(occ);
        }

        const now = new Date(), today = dayIndexInZone(now);
        const upcoming = otherOccs.filter(occ => lastDayOf(occ) >= today && !(isValidDate(occ.end) && isOccurrenceOver(occ, now)));
        const others = listDates(matchingOccs.length > 0 || upcoming.length > 0 ? upcoming : otherOccs);

        return {
            matchingText: listDates(matchingOccs).parts.join('; '),
            otherText: others.parts.join('; '),
            otherCount: others.dateCount,
            otherParts: others.parts.length
        };
    }

    function formatSingleOccurrence(occurrence) {
        const { start, end, originalStartTime, originalEndTime, precision } = occurrence;
        if (!(start instanceof Date) || isNaN(start) || !(end instanceof Date) || isNaN(end)) {
            return "Date/Time N/A";
        }

        const hasStartTime = originalStartTime && originalStartTime.trim() !== '';
        const hasEndTime = originalEndTime && originalEndTime.trim() !== '';

        const startDateStr = formatDateShort(start);
        const endDateStr = formatDateShort(end);
        // "10pm–4am" is one night: the date it ends on would read as a second day
        const isSameDay = dayIndexInZone(start) === (isRun(occurrence) ? dayIndexInZone(end) : lastDayOf(occurrence));

        // Endpoints the pipeline synthesized are not published dates: an
        // end-only run's start is the crawl date, an open run's end a rolling
        // horizon. Show only what the source printed.
        const startAsOf = precision && precision.start === 'as_of';
        const endOpen = precision && precision.end === 'open';
        if (!isSameDay && (startAsOf || endOpen)) {
            if (startAsOf && endOpen) return 'Ongoing';
            if (startAsOf) return `Through ${endDateStr}`;
            return start > new Date() ? `Opens ${startDateStr}` : `Ongoing since ${startDateStr}`;
        }

        const startTimeStr = hasStartTime ? formatTimeCompact(start) : '';
        const endTimeStr = hasEndTime ? formatTimeCompact(end) : '';

        if (isSameDay) {
            if (startTimeStr && endTimeStr && startTimeStr !== endTimeStr) {
                return `${startDateStr}, ${startTimeStr}–${endTimeStr}`;
            }
            if (startTimeStr) {
                return `${startDateStr}, ${startTimeStr}`;
            }
            return startDateStr;
        }

        let result = startDateStr;
        if (startTimeStr) {
            result += `, ${startTimeStr}`;
        }
        result += ` – ${endDateStr}`;
        if (endTimeStr) {
            result += `, ${endTimeStr}`;
        }
        return result;
    }

    /**
     * Occurrences as readable dates in date order. Consecutive days with the
     * same times become one range ("Dec 24 – Jan 3: 10am–5pm").
     * @returns {{parts: string[], dateCount: number}}
     */
    function listDates(occurrences) {
        const spans = [];
        const byDay = new Map();    // day index -> { date, times }

        const sorted = [...occurrences].sort((a, b) => a.start - b.start);
        for (const occurrence of sorted) {
            const { start, end, originalStartTime, originalEndTime } = occurrence;

            // Key by the APP_TIMEZONE calendar day so grouping matches the
            // rendered date (the UTC date is the next day for evening events).
            const day = dayIndexInZone(start);

            // Multi-day spans (e.g. exhibition runs) render as their own "start – end"
            // range so the end date isn't lost when grouping by start date.
            // Identical texts (e.g. several "Through Nov 8" spans) show once.
            if (lastDayOf(occurrence) !== day) {
                const text = formatSingleOccurrence(occurrence);
                if (!spans.some(s => s.text === text)) spans.push({ startMs: start.getTime(), text });
                continue;
            }

            if (!byDay.has(day)) byDay.set(day, { date: start, times: new Set() });

            const hasStartTime = originalStartTime && originalStartTime.trim() !== '';
            const hasEndTime = isValidDate(end) && originalEndTime && originalEndTime.trim() !== '';
            if (hasStartTime) {
                const startTime = formatTimeCompact(start);
                const endTime = hasEndTime ? formatTimeCompact(end) : startTime;
                byDay.get(day).times.add(startTime !== endTime ? `${startTime}–${endTime}` : startTime);
            }
        }

        const runs = [];
        for (const [day, { date, times }] of byDay) {
            const timesText = [...times].join(', ');
            const run = runs.at(-1);
            if (run && run.lastDay === day - 1 && run.timesText === timesText) {
                run.lastDay = day;
                run.lastDate = date;
            } else {
                runs.push({ startMs: date.getTime(), firstDate: date, lastDate: date, lastDay: day, timesText });
            }
        }
        for (const run of runs) {
            const first = formatDateShort(run.firstDate);
            const dates = run.lastDate === run.firstDate ? first : `${first} – ${formatDateShort(run.lastDate)}`;
            run.text = run.timesText ? `${dates}: ${run.timesText}` : dates;
        }

        return {
            parts: [...spans, ...runs].sort((a, b) => a.startMs - b.startMs).map(part => part.text),
            dateCount: spans.length + byDay.size
        };
    }

    function parseTime(timeStr) {
        if (!timeStr || !timeStr.trim()) return { hours: 12, minutes: 0, seconds: 0 };
        const lcTime = timeStr.toLowerCase();
        const modifier = lcTime.includes('pm') ? 'pm' : lcTime.includes('am') ? 'am' : null;

        let [hours, minutes] = lcTime.replace(/am|pm/g, '').trim().split(':').map(Number);
        minutes = minutes || 0;

        if (isNaN(hours) || isNaN(minutes)) return { hours: 12, minutes: 0, seconds: 0 };

        if (modifier === 'pm' && hours < 12) {
            hours += 12;
        }
        if (modifier === 'am' && hours === 12) {
            hours = 0;
        }
        return { hours, minutes, seconds: 0 };
    }

    // UTC offset (e.g. "-04:00") for APP_TIMEZONE at the given date. Driven by the
    // IANA database via Intl, so it's correct for any zone's DST rules — not just US.
    const _offsetFormatter = new Intl.DateTimeFormat('en-US', {
        timeZone: APP_TIMEZONE, timeZoneName: 'longOffset'
    });
    function getZoneOffset(date) {
        const parts = _offsetFormatter.formatToParts(date);
        const tzName = parts.find(p => p.type === 'timeZoneName');
        const m = tzName && tzName.value.match(/GMT([+-]\d{2}:\d{2})/);
        return m ? m[1] : '+00:00'; // "GMT" (no suffix) => UTC
    }

    // A wall-clock date and time in APP_TIMEZONE, as an instant. The offset is
    // looked up at the instant itself, so times either side of a DST change on
    // its day (12:30am vs 7pm on a fall-back Sunday) each get their own, on any
    // device. Runs ~2x per occurrence in the Phase 2 merge; offsetMsAt is a
    // cached lookup.
    function parseDateInZone(dateStr, timeStr) {
        if (!dateStr) return null;

        const timeParts = parseTime(timeStr);
        const wallUtc = Date.parse(`${dateStr}T${String(timeParts.hours).padStart(2, '0')}:${String(timeParts.minutes).padStart(2, '0')}:${String(timeParts.seconds).padStart(2, '0')}Z`);
        if (isNaN(wallUtc)) return null;
        return new Date(instantMs(wallUtc));
    }

    // APP_TIMEZONE's offset from UTC (ms) at an epoch-ms instant. Lets hot paths
    // do day math with plain arithmetic instead of Intl formatting. Cached per
    // UTC day; a day whose offset changes (a DST transition) is resolved per
    // quarter hour instead, so day boundaries stay exact.
    const MS_PER_DAY = 86400000;
    const QUARTER_HOUR = 900000;
    const _offsetMsByUtcDay = new Map(), _offsetMsByQuarter = new Map();
    function _probeOffsetMs(ms) {
        const m = getZoneOffset(new Date(ms)).match(/([+-])(\d{2}):(\d{2})/);
        return m ? (m[1] === '-' ? -1 : 1) * ((+m[2]) * 60 + +m[3]) * 60000 : 0;
    }
    function offsetMsAt(ms) {
        const utcDay = Math.floor(ms / MS_PER_DAY);
        let offsetMs = _offsetMsByUtcDay.get(utcDay);
        if (offsetMs === undefined) {
            const first = _probeOffsetMs(utcDay * MS_PER_DAY);
            offsetMs = first === _probeOffsetMs((utcDay + 1) * MS_PER_DAY - 1) ? first : null;
            _offsetMsByUtcDay.set(utcDay, offsetMs);
        }
        if (offsetMs !== null) return offsetMs;
        const quarter = Math.floor(ms / QUARTER_HOUR);
        offsetMs = _offsetMsByQuarter.get(quarter);
        if (offsetMs === undefined) {
            offsetMs = _probeOffsetMs(quarter * QUARTER_HOUR);
            _offsetMsByQuarter.set(quarter, offsetMs);
        }
        return offsetMs;
    }

    // An instant as wall-clock time in APP_TIMEZONE, in ms as if that were UTC, and
    // back. A day is 24 hours on this clock also when the city changes its clocks.
    function wallMs(date) {
        const ms = date.getTime();
        return ms + offsetMsAt(ms);
    }
    function instantMs(wall) {
        return wall - offsetMsAt(wall - offsetMsAt(wall));
    }

    // Calendar-day index (days since epoch) of an instant in APP_TIMEZONE.
    function dayIndexInZone(date) {
        const ms = date.getTime();
        if (isNaN(ms)) return NaN;
        return Math.floor((ms + offsetMsAt(ms)) / MS_PER_DAY);
    }

    // Hour of the day (0-23) of an instant in APP_TIMEZONE.
    function hourInZone(date) {
        const ms = date.getTime();
        return Math.floor((((ms + offsetMsAt(ms)) % MS_PER_DAY) + MS_PER_DAY) % MS_PER_DAY / 3600000);
    }

    // Minute of the day (0-1439) of an instant in APP_TIMEZONE.
    function minuteOfDayInZone(date) {
        const ms = date.getTime();
        return Math.floor((((ms + offsetMsAt(ms)) % MS_PER_DAY) + MS_PER_DAY) % MS_PER_DAY / 60000);
    }

    // The day whose night an instant is in: until the early-morning cutoff, the day before.
    function nightDayInZone(date) {
        return hourInZone(date) < Constants.TIME.EARLY_MORNING_CUTOFF_HOUR ? dayIndexInZone(date) - 1 : dayIndexInZone(date);
    }

    // Epoch ms of 00:00 in APP_TIMEZONE starting the given calendar-day index.
    function dayStartMsInZone(dayIndex) {
        return instantMs(dayIndex * MS_PER_DAY);
    }

    // Calendar days picked in the UI (date picker, presets, URL params) are
    // Dates at the device's local midnight; only their local Y-M-D is meant.
    // This is that day's index, for dayStartMsInZone.
    function calendarDayIndex(day) {
        return Math.round(Date.UTC(day.getFullYear(), day.getMonth(), day.getDate()) / MS_PER_DAY);
    }

    // Today's date in the app timezone as YYYY-MM-DD. Used to pick the matching
    // events.{day}.json chunk regardless of the user's local timezone.
    const _todayFormatter = new Intl.DateTimeFormat('en-CA', {
        timeZone: APP_TIMEZONE,
        year: 'numeric', month: '2-digit', day: '2-digit'
    });
    function getTodayInZone() {
        return _todayFormatter.format(new Date());
    }

    // Today in APP_TIMEZONE as a UI calendar day (a Date at device-local midnight).
    function todayInZone() {
        const [year, month, day] = getTodayInZone().split('-').map(Number);
        return new Date(year, month - 1, day);
    }

    // The day of the night that is on, as a UI calendar day: at 1am, yesterday. The rest
    // of the day it is today.
    function nightTodayInZone() {
        const day = todayInZone();
        if (hourInZone(new Date()) < Constants.TIME.EARLY_MORNING_CUTOFF_HOUR) day.setDate(day.getDate() - 1);
        return day;
    }

    // Current UI theme. Reads the DOM as source of truth ('data-theme' is set
    // by ThemeManager); defaults to 'dark' before any theme is applied.
    function getCurrentTheme() {
        return document.documentElement.getAttribute('data-theme') || 'dark';
    }

    // Canonical mobile-layout check. <= so exactly 768px counts as mobile,
    // matching the CSS media queries (max-width: 768px).
    function isMobileLayout() {
        const bp = (typeof Constants !== 'undefined' && Constants.UI && Constants.UI.MOBILE_BREAKPOINT) || 768;
        return window.innerWidth <= bp;
    }

    // MapLibre's SDF label font has no regional-indicator glyphs. DOM titles
    // retain their flags and render them through the shared artwork renderer.
    const COUNTRY_FLAG_RE = /[\u{1F1E6}-\u{1F1FF}]/gu;

    /** Remove flags from map labels and tidy the whitespace left behind. */
    function stripCountryFlagEmoji(str) {
        if (!str) return str;
        const stripped = str.replace(COUNTRY_FLAG_RE, '');
        if (stripped === str) return str;    // no flags present — leave untouched
        return stripped
            .replace(/\s+/g, ' ')            // collapse the gaps the flags left
            .replace(/\s+([,.!?;:])/g, '$1') // drop space orphaned before punctuation
            .trim();
    }

    /**
     * Normalizes text for accent-insensitive, case-insensitive search.
     * Decomposes accented characters and removes diacritical marks.
     * @param {string} text - Text to normalize
     * @returns {string} Normalized lowercase text without accents
     */
    function normalizeForSearch(text) {
        if (!text) return '';
        return text
            .normalize('NFD')                    // Decompose accents (é → e + combining accent)
            .replace(/[\u0300-\u036f]/g, '')     // Remove combining diacritical marks
            .replace(/[\u2018\u2019\u02BC]/g, "'") // Curly apostrophes to straight (as escapes, so an editor cannot straighten them)
            .toLowerCase();
    }

    // Lengths a title is cut to when no shorter version of it fits. A cut has to
    // save something: "22 characters + …" is no shorter than 23 and reads worse.
    const TITLE_LENGTHS = [56, 46, 38, 31, 26, 22], MIN_SAVINGS = 3;
    const SEARCH_TITLE_LENGTH = 40;
    const LAST_SMALL_WORDS = /(?:[\s,.:;&/|+–—-]+(?:the|an?|of|and|or|at|in|on|to|for|by|with|w\/|from|my|your|our|vs|x|is))+$/i;
    const LINEUP = /\s(?:\/\/?|•|·)\s/, AFTER_ACT = /,|\s(?:\/\/?|•|·)(?=\s|$)/g;

    /** A title cut to a length with "…": after a whole word, a whole act of a lineup, and not inside brackets. */
    function cutTitle(title, length) {
        let cut = title.slice(0, length);
        const space = cut.lastIndexOf(' ');
        if (title[length] !== ' ' && space >= length / 2) cut = cut.slice(0, space);
        const act = LINEUP.test(title) && [...title.slice(0, cut.length + 2).matchAll(AFTER_ACT)].at(-1)?.index;
        if (act >= length / 2) cut = cut.slice(0, act);
        const bracket = Math.max(cut.lastIndexOf('('), cut.lastIndexOf('['));
        if (bracket >= length / 2 && !/[)\]]/.test(cut.slice(bracket))) cut = cut.slice(0, bracket);
        const trim = text => text.replace(/[\s,:;&/|+–—-]+$/, '');
        return trim(trim(cut).replace(LAST_SMALL_WORDS, '')) + '…';
    }

    /**
     * An event's title and ever shorter versions of it, for the place to take the
     * first that fits. The exporter wrote `short_titles`, each readable by itself
     * (pipeline/short_titles.py); below those the shortest is cut with "…".
     * @param {Object} event - Event with name and optional short_titles
     * @returns {string[]} Longest first; empty for an event without a name
     */
    function titleVersions({ name, short_titles: shorter = [] }) {
        const whole = [name, ...shorter].filter(Boolean), shortest = whole.at(-1);
        const versions = whole.filter(title => title.length <= TITLE_LENGTHS[0] + MIN_SAVINGS);
        for (const length of TITLE_LENGTHS) {
            if (!shortest || shortest.length <= length + MIN_SAVINGS) continue;
            const cut = cutTitle(shortest, length);
            if (!versions.length || cut.length < versions.at(-1).length) versions.push(cut);
        }
        return versions;
    }

    /** The title of an event in a list of search results. */
    const getEventTitle = event => titleVersions(event).find(title => title.length <= SEARCH_TITLE_LENGTH) || '';

    /**
     * Gets the display name for a location
     * Uses short_name if available, otherwise uses the full name
     * Truncates long names to 40 characters
     * @param {Object} item - Item with name or short_name property
     * @returns {string} Display name
     */
    function getDisplayName(item) {
        if (!item) return '';

        // Use short_name if available, otherwise use the full name
        let nameToDisplay = item.short_name || item.name || '';

        // Truncate long names
        if (nameToDisplay.length > 40) {
            nameToDisplay = nameToDisplay.substring(0, 35) + '…';
        }

        return nameToDisplay;
    }

    /**
     * Calculates distance between two lat/lng points using Haversine formula
     * @param {Object} point1 - First point {lat, lng}
     * @param {Object} point2 - Second point {lat, lng}
     * @returns {number} Distance in meters
     */
    function calculateHaversineDistance(point1, point2) {
        const R = 6371000; // Earth's radius in meters
        const lat1 = point1.lat * Math.PI / 180;
        const lat2 = point2.lat * Math.PI / 180;
        const deltaLat = (point2.lat - point1.lat) * Math.PI / 180;
        const deltaLng = (point2.lng - point1.lng) * Math.PI / 180;

        const a = Math.sin(deltaLat / 2) * Math.sin(deltaLat / 2) +
            Math.cos(lat1) * Math.cos(lat2) *
            Math.sin(deltaLng / 2) * Math.sin(deltaLng / 2);
        const c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));

        return R * c;
    }

    /**
     * Parses a "lat,lng" location key into coordinates.
     * @param {string} key - Location key in "lat,lng" format
     * @returns {{lat: number, lng: number}|null} Coordinates, or null when the
     *   key is missing or malformed (either part not a finite number)
     */
    function parseLocationKey(key) {
        if (typeof key !== 'string') return null;
        const [lat, lng] = key.split(',').map(Number);
        return (Number.isFinite(lat) && Number.isFinite(lng)) ? { lat, lng } : null;
    }

    /**
     * Safe localStorage wrapper with error handling
     */
    const SafeStorage = {
        /**
         * Safely get an item from localStorage
         * @param {string} key - Storage key
         * @returns {string|null} Value or null if error/not found
         */
        getItem(key) {
            try {
                return localStorage.getItem(key);
            } catch (error) {
                console.warn(`Failed to read from localStorage (key: ${key}):`, error);
                return null;
            }
        },

        /**
         * Safely set an item in localStorage
         * @param {string} key - Storage key
         * @param {string} value - Value to store
         * @returns {boolean} True if successful, false otherwise
         */
        setItem(key, value) {
            try {
                localStorage.setItem(key, value);
                return true;
            } catch (error) {
                if (error.name === 'QuotaExceededError') {
                    console.error('localStorage quota exceeded. Cannot save preferences.');
                } else {
                    console.error(`Failed to write to localStorage (key: ${key}):`, error);
                }
                return false;
            }
        },

        /**
         * Safely remove an item from localStorage
         * @param {string} key - Storage key
         * @returns {boolean} True if successful, false otherwise
         */
        removeItem(key) {
            try {
                localStorage.removeItem(key);
                return true;
            } catch (error) {
                console.warn(`Failed to remove from localStorage (key: ${key}):`, error);
                return false;
            }
        }
    };

    // ========================================
    // ORGANIZER PSEUDO-TAGS
    // ========================================
    // Organizers participate in the tag filter system as namespaced pseudo-tags
    // (e.g. "organizer:123"). They ride the same tagStates / eventTagIndex /
    // color machinery as curated tags, but are kept out of the curated hierarchy
    // so they never appear in the browsable tag tree. The name lookup below lets
    // getTagDisplayName() render an organizer chip with the organizer's real name.

    const ORGANIZER_TAG_PREFIX = 'organizer:';
    let organizerNameMap = {};

    /** Populates the organizer-name lookup from the loaded organizers map. */
    function registerOrganizers(organizersById) {
        organizerNameMap = {};
        if (!organizersById) return;
        for (const [id, org] of Object.entries(organizersById)) {
            if (org && org.name) organizerNameMap[ORGANIZER_TAG_PREFIX + id] = org.name;
        }
    }

    /** Builds the pseudo-tag key for an organizer id, or null if id is absent. */
    function makeOrganizerTag(id) {
        return (id === null || id === undefined || id === '') ? null : ORGANIZER_TAG_PREFIX + id;
    }

    /** True if the tag string is an organizer pseudo-tag. */
    function isOrganizerTag(tag) {
        return typeof tag === 'string' && tag.startsWith(ORGANIZER_TAG_PREFIX);
    }

    /** True if the pseudo-tag resolves to a known (loaded) organizer. */
    function isKnownOrganizerTag(tag) {
        return Object.prototype.hasOwnProperty.call(organizerNameMap, tag);
    }

    /**
     * Returns the organizer pseudo-tags for an event (one per source website in
     * event.organizer_ids). A merged event can have several. Order is preserved
     * (primary first). Includes unknown/aggregator ids — callers that render
     * chips should filter with isKnownOrganizerTag.
     */
    function organizerTagsForEvent(event) {
        const ids = event && event.organizer_ids;
        if (!Array.isArray(ids) || ids.length === 0) return [];
        return ids.map(id => ORGANIZER_TAG_PREFIX + id);
    }

    function eventFilterTags(event, location) {
        return new Set([...(event.tags || []), ...(location?.tags || []), ...organizerTagsForEvent(event)]);
    }

    /**
     * The selector a filter tag belongs to: 'venue' (Venues) or 'tag' (Tags,
     * plus organizers and search-panel keywords). How selected tags combine is
     * said by tagGroup.
     * Mirrors the Venues selector's membership when it is loaded.
     */
    function tagFilterFacet(tag) {
        const isVenue = typeof VenueTags !== 'undefined' ? VenueTags.has(tag) : tag.startsWith('venue:');
        return isVenue ? 'venue' : 'tag';
    }

    // Conditions say how an event is (Free, 21+, Virtual), not what it is about. The city config names their
    // roots; what lies only below one of them is a condition as well: 21+ below Age, but not Online Learning,
    // which is below Education, too.
    const conditionRoots = globalThis.__CITY__?.conditionTags || [];
    let conditions = new Map(conditionRoots.map(root => [root, root])), tagsAbove = {};

    /** Called when the tags have loaded. @param {Object<string, string[]>} parentsOf */
    function configureTagKinds(parentsOf) {
        tagsAbove = parentsOf || {};
        conditions = new Map(conditionRoots.map(root => [root, root]));
        const rootOf = (tag, seen) => {
            if (conditions.has(tag)) return conditions.get(tag);
            const parents = tagsAbove[tag] || [];
            if (!parents.length || seen.has(tag)) return '';
            seen.add(tag);
            const roots = new Set(parents.map(parent => rootOf(parent, seen)));
            return roots.size === 1 ? [...roots][0] : '';
        };
        for (const tag of Object.keys(tagsAbove)) {
            const root = rootOf(tag, new Set());
            if (root) conditions.set(tag, root);
        }
    }

    /** The root of the conditions a tag belongs to: 'Age' for 21+; '' for a topic. */
    const conditionOf = tag => conditions.get(tag) || '';

    /** Whether a tag is part of another: Swing of Dance. */
    function isTagBelow(tag, other, seen = new Set()) {
        if (seen.has(tag)) return false;
        seen.add(tag);
        return (tagsAbove[tag] || []).some(parent => parent === other || isTagBelow(parent, other, seen));
    }

    /** What a tag is an alternative to: other topics, other venue types, or conditions of the same kind. */
    const tagGroup = tag => conditionOf(tag) || tagFilterFacet(tag);

    /**
     * Groups selected (non-required) tags, see tagGroup: Free and Food are free
     * food. A group with a required tag contributes none: its required tags
     * already gate it, matching the rule that required supersedes selected.
     * @returns {Array<Set>} one Set per group; an event must match one tag of each
     */
    function selectedFacetGroups(selectedTags, requiredTags) {
        const requiredFacets = new Set([...requiredTags].map(tagGroup));
        const groups = new Map();
        for (const tag of selectedTags) {
            if (requiredTags.has(tag)) continue;
            const facet = tagGroup(tag);
            if (requiredFacets.has(facet)) continue;
            if (!groups.has(facet)) groups.set(facet, new Set());
            groups.get(facet).add(tag);
        }
        return [...groups.values()];
    }

    /**
     * Three-tier tag matching rule shared by FilterManager and
     * PopupContentBuilder: forbidden excludes, required must all match, and
     * each facet's selected group needs at least one match (see
     * selectedFacetGroups). Tag lists are passed separately (event, location,
     * organizer) so hot callers can reuse existing arrays without concatenating.
     */
    function matchesTagSets(eventTags, locationTags, orgTags, selectedTagsSet, requiredTagsSet, forbiddenTagsSet,
        selectedGroups = selectedFacetGroups(selectedTagsSet, requiredTagsSet)) {
        const has = tag => eventTags.includes(tag) || locationTags.includes(tag) || orgTags.includes(tag);
        if (forbiddenTagsSet.size > 0) {
            if (eventTags.some(t => forbiddenTagsSet.has(t))
                || locationTags.some(t => forbiddenTagsSet.has(t))
                || orgTags.some(t => forbiddenTagsSet.has(t))) {
                return false;
            }
        }
        for (const tag of requiredTagsSet) {
            if (!has(tag)) return false;
        }
        for (const group of selectedGroups) {
            if (!eventTags.some(t => group.has(t))
                && !locationTags.some(t => group.has(t))
                && !orgTags.some(t => group.has(t))) {
                return false;
            }
        }
        return true;
    }

    /**
     * Returns the human-readable form of a tag name, stripping any
     * disambiguator suffix (everything after " / "). The internal tag
     * name (with disambiguator) remains the unique identifier — only
     * rendered text is shortened. e.g. "Avant Garde / Music" → "Avant Garde".
     * Organizer pseudo-tags resolve to the organizer's display name.
     * Venue browsing groups use the configured public label.
     */
    function getTagDisplayName(tag) {
        if (!tag) return tag;
        if (organizerNameMap[tag]) return organizerNameMap[tag];
        if (tag.startsWith('venue:')) tag = tag.slice(6);
        const venueLabel = globalThis.__CITY__?.venueSelector?.labels?.[tag];
        if (venueLabel) return venueLabel;
        const idx = tag.indexOf(' / ');
        return idx === -1 ? tag : tag.slice(0, idx);
    }

    /**
     * Appends standard chip content to an element: an aria-hidden
     * .chip-emoji span (when emoji is truthy) followed by the tag's
     * display name as a text node.
     */
    function appendChipContent(el, emoji, tag, { tagIcon = true, iconRecord = null } = {}) {
        const options = { className: 'chip-emoji event-icon', onAccent: color => { if (tagIcon) TagColorManager.acceptTagIconColor(tag, color); } };
        if (emoji || iconRecord?.icon_id) el.appendChild(tagIcon
            ? IconManager.createTagElement(tag, emoji, options)
            : IconManager.createElement(iconRecord || { emoji }, options));
        el.appendChild(document.createTextNode(getTagDisplayName(tag)));
    }

    // ========================================
    // TAG-STATE PARTITIONING
    // ========================================

    /**
     * Partitions a tagStates object ({tagName: 'selected'|'required'|'forbidden'|...})
     * into per-state arrays and Sets in a single pass.
     *
     * Convention (load-bearing — do not "fix"): the selectedTags ARRAY excludes
     * required tags (FilterManager gates on requiredTags separately), while
     * selectedTagsSet INCLUDES required tags (popup/label sorting counts
     * required-tag matches toward hasActiveTagFilters and selectedTagMatchCount).
     *
     * selectedGroups splits the selected tags by facet (see selectedFacetGroups).
     *
     * @param {Object} tagStates - Tag states object {tagName: state}
     * @returns {{selectedTags: Array, requiredTags: Array, forbiddenTags: Array,
     *            selectedTagsSet: Set, requiredTagsSet: Set, forbiddenTagsSet: Set,
     *            selectedGroups: Array<Set>}}
     */
    function partitionTagStates(tagStates) {
        const selectedTags = [];
        const requiredTags = [];
        const forbiddenTags = [];
        const selectedTagsSet = new Set();
        const requiredTagsSet = new Set();
        const forbiddenTagsSet = new Set();
        for (const tag in tagStates) {
            const s = tagStates[tag];
            if (s === 'selected') {
                selectedTags.push(tag);
                selectedTagsSet.add(tag);
            } else if (s === 'required') {
                requiredTags.push(tag);
                requiredTagsSet.add(tag);
                selectedTagsSet.add(tag);
            } else if (s === 'forbidden') {
                forbiddenTags.push(tag);
                forbiddenTagsSet.add(tag);
            }
        }
        const selectedGroups = selectedFacetGroups(selectedTagsSet, requiredTagsSet);
        return { selectedTags, requiredTags, forbiddenTags, selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups };
    }

    return {
        escapeHtml,
        decodeHtml,
        formatAndSanitize,
        formatPlain,
        formatAddress,
        getTagDisplayName,
        appendChipContent,
        partitionTagStates,
        registerOrganizers,
        makeOrganizerTag,
        isOrganizerTag,
        isKnownOrganizerTag,
        organizerTagsForEvent,
        matchesTagSets,
        eventFilterTags,
        tagFilterFacet,
        tagGroup,
        conditionOf,
        isTagBelow,
        configureTagKinds,
        isValidUrl,
        buildEventDateTime,
        formatDateShort,
        formatTimeCompact,
        formatWeekday,
        formatDay,
        effectiveEndMs,
        isTimeListed,
        isRun,
        listedEnd,
        isOccurrenceOver,
        parseDateInZone,
        dayIndexInZone,
        hourInZone,
        minuteOfDayInZone,
        dayStartMsInZone,
        calendarDayIndex,
        getTodayInZone,
        todayInZone,
        nightTodayInZone,
        nightDayInZone,
        daysOf,
        getCurrentTheme,
        isMobileLayout,
        stripCountryFlagEmoji,
        normalizeForSearch,
        getDisplayName,
        titleVersions,
        getEventTitle,
        calculateHaversineDistance,
        parseLocationKey,
        SafeStorage,
    };
})();
