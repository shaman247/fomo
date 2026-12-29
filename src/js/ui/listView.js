/**
 * ListView Module
 *
 * Renders a scrollable list of filter-matching events into the sheet's
 * results container when there is no active search term (desktop and mobile).
 * It takes the place of the (otherwise empty) search-results panel.
 *
 * The list is in order of time and in parts: what is on now, what starts soon, then
 * the parts of the day (one date) or the days (several), then what is on for days,
 * and last what has no listed time. Each part has a heading with its number of events
 * and shows its best few, with a button for more. A row of tabs names the parts, says
 * where the reader is and takes them there.
 *
 * Only events within the current map window are shown (the caller supplies
 * `currentlyVisibleMatchingEvents`, re-filtered on every pan), minus — on
 * desktop — events whose markers sit under the open left-docked sheet itself
 * (in the viewport but not visible). They are ranked by score; among equals, one-off
 * events come before long-running/recurring ones and what ends sooner before what is on
 * for longer; remaining ties favor events on earlier days of the active date range (start
 * bucketed to the local calendar day), then distance to the map center, then exact start time.
 * In each part every venue's first event comes before any venue's second, whatever their
 * scores (`mixVenues`), so a cinema with a dozen screenings has one row until there is room.
 * The ranking says which events a part shows, the clock in which order: by their start, and
 * what is on for days by its last day.
 * Duplicate titles collapse to their highest-ranked instance.
 *
 * The order holds still while the list is open. Scores and distances are fixed
 * when the list is first ranked for a context (this opening of the sheet, these
 * filters and dates), so a pan only adds and removes rows. Opening a row freezes
 * the list as it stands, because the camera then moves without the reader asking:
 * they come back to the same rows. It thaws when they move the map themselves.
 * The row whose card was opened last is marked, and its card can go on to the rows
 * around it (`steps`), so nobody has to come back here between two events.
 *
 * Rows read like a timetable: when and the icon on a block in the color of the
 * event's family of formats, the title, then venue and neighborhood. The time column
 * counts down to what starts within the hour and says what is on now; `refreshTimes`
 * keeps it right while the list is open. Hovering a row highlights the location's
 * marker and clicking it opens that location's popup (desktop: floating
 * popup; mobile: detail mode inside the sheet).
 *
 * The events that a search finds are the same rows (`createRows`), in the order of the
 * results: SectionRenderer puts them on the page, and here they open, are marked and
 * step to one another like the rows of the list.
 *
 * The saved events (SavedView) are the same list: all of them, wherever and whenever they
 * are, in parts by day, then what SavedView adds in elements of
 * its own. Every row has the star that saves its event.
 *
 * While an interest is on, a row says what the event has of it, and events that have more
 * than one of its things are together at the top, if they are the smaller part.
 *
 * What the list leaves out, it says: a title at several venues is one row with
 * the others under a button, a note names runs without listed hours, and the
 * footer counts what is in other parts of the map and what only comes close to
 * the interest.
 *
 * @module ListView
 */
const ListView = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    // The list re-renders on every map pan (moveend), so a list of thousands of events
    // would jank panning. A part shows its best few; its button adds PART_MORE. One
    // that is the whole list shows RENDER_CAP at once.
    const PART_ROWS = 6, PART_MORE = 50, RENDER_CAP = 200;

    // Cards built before the first paint, then the time spent per later batch.
    const FIRST_BUILD = 12;
    const BATCH_MS = 8;

    const MS_PER_DAY = Constants.TIME.ONE_DAY_MS;

    // Starting sooner than this, a row counts down instead of naming the time
    const COUNTDOWN_MINUTES = 60;

    // Spread value assigned to exporter-classified 'Ongoing' events so they
    // always sort with the long-running tail, even when their listed
    // occurrences cover few days.
    const ONGOING_SPREAD = 1000;

    // ========================================
    // STATE
    // ========================================

    const state = {
        getMatchingEvents: () => [],
        getLocationInfo: () => null,
        getLocationDistances: () => ({}),
        getVisibleCenter: () => null,
        getContainer: () => null,
        renderVersion: 0,

        getAreaName: () => '',
        getAllMatchingEvents: () => [],
        getNote: () => null,
        getClose: () => null,
        isBest: () => false,
        getWhy: () => [],
        getDays: () => [],
        getSaved: () => null,
        showOnMap: () => {},

        // Built rows, `String(event id) -> { event, day, look, el, time }`, reused across renders
        rows: new Map(),
        found: new Map(),       // the same for the rows of search results, in their order
        list: null,             // the list the rows show, { items, parts, others, total }
        wrapper: null,          // the element the rows are in
        isEmpty: false,         // drawn, and nothing to list
        footer: null,           // what is below the rows
        tabs: null,             // the parts by name above it, if there are several
        pressed: null,          // { key, top }: the tab pressed last, until the reader scrolls on
        spied: null,            // the container whose scrolling moves the tabs along
        spyFrame: 0,
        marks: new Map(),       // the headings and buttons between the rows, by id
        limits: new Map(),      // part -> rows it shows, once its button was pressed
        openTitles: new Set(),  // titles whose other venues are listed too
        allCount: null,         // { events, count }: rows of everything that matches, on and off the map

        // What the current order was ranked for (see render)
        contextKey: null,
        rankCenter: null,       // map center the distances are measured from
        rankDistances: null,
        scores: new Map(),      // event id -> discovery score
        frozen: false,          // hold the list as it is since a row was opened
        isFoundHeld: false,     // the same for search results
        openedId: null,         // the row opened last, until another card is opened from elsewhere
        isOpening: false,       // a row is being opened just now
        isStepping: false,      // from the card of another row
        map: null,              // the map `thaw` listens to
    };

    // ========================================
    // HELPERS
    // ========================================

    function getMap() {
        return (typeof MapManager !== 'undefined' && MapManager.getMap) ? MapManager.getMap() : null;
    }

    /**
     * Resolves the distance (meters) from the map center to an event's location.
     * Prefers the precomputed App.state.locationDistances map; falls back to a
     * haversine calculation from the visible center when the key is missing.
     * Returns Infinity when no distance can be resolved (sorts such events last).
     */
    function distanceForEvent(event, distances, visibleCenter) {
        const key = event.locationKey;
        if (key && distances && Object.prototype.hasOwnProperty.call(distances, key)) {
            return distances[key];
        }
        if (visibleCenter && key) {
            const ll = Utils.parseLocationKey(key);
            if (ll) {
                return Utils.calculateHaversineDistance(visibleCenter, ll);
            }
        }
        return Infinity;
    }

    /**
     * Total number of days an event is active across all its occurrences —
     * 1 for a true one-off, growing with recurrence (weekly series) and run
     * length (multi-week exhibitions). Lower spreads rank higher in the list.
     */
    function spreadDaysForEvent(event) {
        const occurrences = Array.isArray(event.occurrences) ? event.occurrences : [];
        let days = 0;
        for (const occ of occurrences) {
            days += 1 + Math.max(0, Math.round((occ.end - occ.start) / MS_PER_DAY));
        }
        if (event.section && event.section !== 'Events') {
            return Math.max(days, ONGOING_SPREAD);
        }
        return Math.max(days, 1);
    }

    /**
     * Epoch ms of the event's soonest occurrence within the active date filter
     * (falling back to its first occurrence overall). The sort compares its
     * calendar-day bucket first so distance can break same-day ties.
     */
    function nextStartForEvent(event) {
        const matching = event.matching_occurrences;
        const occurrences = (Array.isArray(matching) && matching.length > 0)
            ? matching
            : event.occurrences;
        const start = occurrences && occurrences[0] && occurrences[0].start;
        return (start instanceof Date && !isNaN(start)) ? start.getTime() : Number.MAX_SAFE_INTEGER;
    }

    /**
     * Map-container-relative x px below which the map is covered by the open
     * left-docked sheet. 0 when the sheet is closed/absent (nothing covered).
     * Desktop-only: the mobile bottom sheet overlays the map rather than
     * docking beside it, so nothing is filtered out there (filtering by the
     * covered bottom half would reshuffle the list on every snap change).
     */
    function coveredLeftPx(map) {
        if (Utils.isMobileLayout()) return 0;
        if (typeof Sheet === 'undefined' || !Sheet.isOpen()) return 0;
        const sheet = document.getElementById('sheet');
        if (!sheet) return 0;
        // offsetWidth, not getBoundingClientRect: the sheet slides in via a CSS
        // transform, and the open-time render runs while that transition is
        // still going. Layout geometry gives the settled footprint (the open
        // sheet is fixed at the window's left edge).
        const mapRect = map.getContainer().getBoundingClientRect();
        return Math.max(0, sheet.offsetWidth - mapRect.left);
    }

    /**
     * Drops events whose markers sit under the open left sheet — they pass the
     * caller's viewport filter but aren't actually visible to the user.
     * Projections are cached per location since events share locations.
     */
    function filterToUncoveredMap(events) {
        const map = getMap();
        if (!map) return events;
        const cutoff = coveredLeftPx(map);
        if (cutoff <= 0) return events;

        const projectedX = new Map();
        return events.filter(event => {
            const key = event.locationKey;
            if (!key) return true;
            let x = projectedX.get(key);
            if (x === undefined) {
                const ll = Utils.parseLocationKey(key);
                x = ll ? map.project([ll.lng, ll.lat]).x : Infinity;
                projectedX.set(key, x);
            }
            return x >= cutoff;
        });
    }

    // ========================================
    // ROW TEXT
    // ========================================

    /**
     * When and where an event is, as plain text: its next time in the active
     * date range, and its venue. Either can be empty.
     */
    function describe(event, now = new Date()) {
        const occurrence = Schedule.runOf(event, now) || Schedule.next(event, now);
        const venue = state.getLocationInfo(event.locationKey);
        return {
            time: occurrence ? Utils.buildEventDateTime({ occurrences: [occurrence] }).matchingText : '',
            venue: Utils.formatPlain(Utils.getDisplayName(venue) || event.location || ''),
        };
    }

    /** What a row says besides the title: `describe`, the venue's neighborhood, and hours or how often. */
    function rowText(event, now) {
        const text = describe(event, now);
        const area = state.getAreaName(event.locationKey) || '';
        return { ...text, area: text.venue.includes(area) ? '' : area, note: Schedule.note(event, now), reasons: state.getWhy(event) };
    }

    /** Why a row is there, as text. Each reason has the color of its interest where there are several (paper). */
    const whyOf = ({ reasons = [] }) => reasons.map(({ text }) => text).join(' · ');

    /** A time as its number and its unit ("7:30", "pm"), which is set smaller. */
    function clockParts(date) {
        const minutes = Utils.minuteOfDayInZone(date), hour = Math.floor(minutes / 60), past = minutes % 60;
        return [`${hour % 12 || 12}${past ? `:${String(past).padStart(2, '0')}` : ''}`, hour < 12 ? 'am' : 'pm'];
    }

    /**
     * The time column of a row.
     * @param {number|null} [knownDay] the day (index) that the heading or the dates
     *   chosen name already, so the row need not
     * @param {boolean} [isUnderNow] the heading says "Now", so the row says until or since when
     * @returns {{state: string, main: string, unit: string, note: string}} state is
     *   now, on (now, under that heading), soon, later, over, run (on for days) or untimed (no time listed)
     */
    function timeColumn(event, now = new Date(), knownDay = null, isUnderNow = false) {
        const column = (state, main, note = '', unit = '') => ({ state, main, unit, note });
        const run = Schedule.runOf(event, now), occurrence = run || Schedule.next(event, now);
        if (!occurrence) return column('untimed', '');
        const { start, precision } = occurrence;
        const isOver = Utils.isOccurrenceOver(occurrence, now);
        const daysAway = Utils.dayIndexInZone(start) - Utils.dayIndexInZone(now);

        // A show's season without its times: it may be dark today
        if (!run && Utils.isRun(occurrence)) return column('untimed', 'See site', 'for times');
        if (run) {
            const lastDay = Utils.formatDateShort(new Date(Utils.effectiveEndMs(occurrence)));
            if (isOver) return column('over', lastDay, 'ended');
            if (daysAway > 0) return column('run', Utils.formatDateShort(start), 'opens');
            // The end of an open run is not a published date
            return precision?.end === 'open' ? column('run', 'Ongoing') : column('run', lastDay, 'through');
        }

        // A weekday names one day only within the week
        const isKnown = Utils.dayIndexInZone(start) === knownDay;
        const day = daysAway === 0 || isKnown ? '' : daysAway > 0 && daysAway < 7 ? Utils.formatWeekday(start) : Utils.formatDateShort(start);
        if (!Utils.isTimeListed(occurrence.originalStartTime)) {
            if (isOver) return column('over', day || 'Today', 'ended');
            return isKnown ? column('untimed', 'See site', 'for time') : column('untimed', day || 'Today', 'see site');
        }
        const [clock, unit] = clockParts(start);
        if (isOver) return column('over', clock, 'ended', unit);
        const end = Utils.listedEnd(occurrence), last = end && clockParts(end);
        const until = last ? `to ${last[0]}${last[1] === unit && start > now ? '' : last[1]}` : ''; // 12:20pm to 12:50
        const minutes = Math.ceil((start - now) / 60000);
        if (minutes <= 0 && isUnderNow) return last ? column('on', last[0], 'until', last[1]) : column('on', clock, 'since', unit);
        if (minutes <= 0) return column('now', 'Now', until);
        if (minutes < COUNTDOWN_MINUTES) return column('soon', String(minutes), clock + unit, 'min');
        return column('later', clock, day || until, unit);
    }

    // ========================================
    // RANKING
    // ========================================

    const titleOf = event => (event.name || '').trim().toLowerCase();

    /** How many rows these events make: one per title, see rank. */
    function countRows(events) {
        const titles = new Set();
        let untitled = 0;
        for (const event of events) {
            const title = event.queryRank === undefined && titleOf(event);
            if (title) titles.add(title); else untitled++;
        }
        return titles.size + untitled;
    }

    // ========================================
    // PARTS
    // ========================================

    const PART_OF_DAY = {
        morning: { key: 'morning', order: 1, label: 'Morning' },
        afternoon: { key: 'afternoon', order: 2, label: 'Afternoon' },
        evening: { key: 'evening', order: 3, label: 'Evening' },
        night: { key: 'night', order: 4, label: 'Late' }
    };

    /**
     * The part of the list an event belongs to. On one day that is a part of the day, over several
     * days the day. What is on for days comes after them, because it can wait, then what began before
     * the hours chosen, and last what has no listed time. A night belongs to the day it began on.
     * `byRank`: its rows stay in the order of the ranking, as their times say nothing.
     * @param {number[]} days first and last day chosen (indexes)
     */
    function partOf(event, now, [firstDay, lastDay]) {
        const isOneDay = firstDay === lastDay;
        const untimed = { key: 'untimed', order: 3e6, label: 'No time listed', tab: 'No time', byRank: isOneDay };
        if (Schedule.isMultiDay(event)) return { key: 'runs', order: 1e6, label: 'Multi-day' };
        const occurrence = Schedule.next(event, now);
        if (!occurrence || Utils.isRun(occurrence)) return untimed; // a run here is a show with only its season listed
        if (Utils.isOccurrenceOver(occurrence, now)) return { key: 'over', order: 95e4, label: 'Over' };
        const timed = Utils.isTimeListed(occurrence.originalStartTime), place = TimeSelector.placeOf(occurrence);
        if (place === 2) return untimed;
        if (place === 1) return { key: 'earlier', order: 2e6, label: TimeSelector.earlierText(), tab: 'Earlier' };
        if (timed && occurrence.start <= now) return { key: 'now', order: -10, label: 'Now', byRank: true };

        const today = Utils.dayIndexInZone(now), day = Utils.daysOf(occurrence).first;
        // After midnight, the rest of the night comes before the dates chosen
        const tonight = Utils.nightDayInZone(now), isRestOfNight = day === tonight && tonight < today && firstDay > tonight;
        if (!isOneDay && !isRestOfNight) return dayPart(day, day - today);
        if (!timed) return untimed;
        if (occurrence.start - now < COUNTDOWN_MINUTES * 60000) return { key: 'soon', order: 0, label: 'Soon' };
        if (isRestOfNight) return { key: 'tonight', order: .5, label: 'Tonight' };
        const hour = Utils.hourInZone(occurrence.start);
        if (Utils.dayIndexInZone(occurrence.start) > day || hour >= 21) return PART_OF_DAY.night;
        return hour < 12 ? PART_OF_DAY.morning : hour < 17 ? PART_OF_DAY.afternoon : PART_OF_DAY.evening;
    }

    /** One of several days: "Tomorrow, Dec 27", in the tabs "Tomorrow", "Wed 30" or "Jan 6". */
    function dayPart(day, away) {
        const noon = new Date(Utils.dayStartMsInZone(day) + MS_PER_DAY / 2), date = Utils.formatDateShort(noon);
        const name = away === 0 ? 'Today' : away === 1 ? 'Tomorrow' : '';
        return { key: `day${day}`, order: away, day, label: name ? `${name}, ${date}` : Utils.formatDay(noon, true),
            tab: name || (away < 7 ? Utils.formatWeekday(noon) : date) };
    }

    /** Events that have more of what is wanted than most: no part of their own when that is the most of them. */
    function bestOf(events) {
        const best = events.filter(state.isBest);
        return new Set(best.length * 2 <= events.length ? best : []);
    }

    /** For each of these events, how many of its venue's come before it. */
    function venueTurns(events) {
        const counts = new Map(), turns = new Map();
        for (const event of events) {
            const venue = event.locationKey || `event:${event.id}`, turn = counts.get(venue) || 0;
            counts.set(venue, turn + 1);
            turns.set(event, turn);
        }
        return turns;
    }

    /**
     * Ranked events with every venue's first before any venue's second. Under chosen hours,
     * what starts in them still goes ahead of the rest (see DiscoveryRanking).
     */
    function mixVenues(events) {
        const turns = venueTurns(events);
        return [...events].sort((a, b) => ((a.hoursPlace || 0) - (b.hoursPlace || 0)) || (turns.get(a) - turns.get(b)));
    }

    /**
     * The rows and what stands between them, as `items`: `{ id, event, day, isUnderNow }`, or a
     * heading or a button for more, `{ id, mark: 'head' | 'more', part }`.
     */
    function chooseList(events) {
        const now = new Date(), days = state.getDays(), [firstDay, lastDay = firstDay] = days;
        // Results of a structured query stay in one ranked list
        const isRanked = events.some(event => event.queryRank !== undefined);
        const runs = isRanked ? [] : events.filter(event => Schedule.isMultiDay(event)), isRun = new Set(runs);
        // Apart, so that a show and an exhibition of the same title both have a row
        const [dated, lasting] = [events.filter(event => !isRun.has(event)), runs].map(rank);
        const others = new Map([...dated.others, ...lasting.others]);

        const byKey = new Map(), ranked = [...dated.ranked, ...lasting.ranked], best = isRanked ? new Set() : bestOf(ranked);
        for (const event of ranked) {
            const part = isRanked ? { key: 'all', order: 0, byRank: true } : best.has(event) ? { key: 'best', order: -20, label: 'Best matches', tab: 'Best' }
                : partOf(event, now, [firstDay, lastDay]);
            if (!byKey.has(part.key)) byKey.set(part.key, { ...part, events: [] });
            byKey.get(part.key).events.push(event);
        }
        const parts = [...byKey.values()].sort((a, b) => a.order - b.order), items = [];
        // By the start, then what is on for days by its last day
        const inOrder = events => events.map(event => {
            const ends = Schedule.lastDay(event, now), next = Schedule.next(event, now);
            if (ends !== null) return { event, ends, start: 0 };
            return { event, ends: -1, start: next ? next.start.getTime() + (Utils.isTimeListed(next.originalStartTime) ? 0 : MS_PER_DAY) : Infinity };
        }).sort((a, b) => (a.ends - b.ends) || (a.start - b.start) || 0).map(({ event }) => event); // Infinity less itself is NaN
        for (const part of parts) {
            if (!isRanked) part.events = mixVenues(part.events);
            const limit = state.limits.get(part.key) || (parts.length === 1 ? RENDER_CAP : PART_ROWS);
            // No button for just one or two
            const shown = part.events.length <= limit + 2 ? part.events : part.events.slice(0, limit);
            if (part.label) items.push({ id: `head:${part.key}`, mark: 'head', part });
            const day = part.day ?? (firstDay === lastDay ? firstDay : null); // the best of several days name theirs
            const isUnderNow = part.key === 'now';
            for (const event of part.byRank ? shown : inOrder(shown)) {
                items.push({ id: String(event.id), event, day, isUnderNow });
                if (!state.openTitles.has(titleOf(event))) continue;
                for (const other of others.get(String(event.id)) || []) items.push({ id: String(other.id), event: other, day, isUnderNow });
            }
            Object.assign(part, { limit, hidden: part.events.length - shown.length });
            if (part.hidden > 0) items.push({ id: `more:${part.key}`, mark: 'more', part });
        }
        return { items, parts, others, total: dated.ranked.length + lasting.ranked.length };
    }

    /** The part of the saved events an event belongs to: its next day, and last what is on for days. */
    function savedPartOf(event, now) {
        const next = Schedule.next(event, now);
        if (!next || Schedule.isMultiDay(event) || Utils.isRun(next)) return { key: 'runs', order: 5, label: 'Multi-day' };
        if (Utils.isTimeListed(next.originalStartTime) && next.start <= now) return { key: 'now', order: 0, label: 'Now' };
        const day = Utils.daysOf(next).first, away = day - Utils.dayIndexInZone(now);
        // Under a heading that names the day, the rows need not
        if (away < 2) return { ...dayPart(day, Math.max(away, 0)), key: `day${Math.max(away, 0)}`, order: 1 + Math.max(away, 0) };
        return away < 8 ? { key: 'week', order: 3, label: 'Next 7 days' } : { key: 'later', order: 4, label: 'Later' };
    }

    /** The saved events as `items`, see chooseList. Everything has a row: what is saved is seldom much, and all of it is wanted. */
    function chooseSaved({ events, parts: more, footer }) {
        const now = new Date(), byKey = new Map();
        // What is on for days by its last day
        const timeOf = event => {
            const next = Schedule.runOf(event, now) || Schedule.next(event, now), isRun = Schedule.isMultiDay(event) || Utils.isRun(next);
            return (isRun ? next.end : next.start).getTime() + (isRun || Utils.isTimeListed(next.originalStartTime) ? 0 : MS_PER_DAY);
        };
        for (const event of [...events].sort((a, b) => timeOf(a) - timeOf(b) || a.id - b.id)) {
            const part = savedPartOf(event, now);
            if (!byKey.has(part.key)) byKey.set(part.key, { ...part, items: [] });
            byKey.get(part.key).items.push({ id: String(event.id), event, day: part.day ?? null, isUnderNow: part.key === 'now' });
        }
        const parts = [...byKey.values()].sort((a, b) => a.order - b.order).map(part => ({ ...part, count: part.items.length }));
        parts.push(...more);
        const items = parts.flatMap(part => [...(part.label ? [{ id: `head:${part.key}`, mark: 'head', part }] : []), ...part.items]);
        return { items, parts, footer, others: new Map(), total: items.length };
    }

    /** Whether the point the order is measured from is still on screen. */
    function isRankCenterInView(map) {
        const { lng, lat } = state.rankCenter;
        const point = map.project([lng, lat]);
        const { clientWidth, clientHeight } = map.getContainer();
        return point.x >= 0 && point.y >= 0 && point.x <= clientWidth && point.y <= clientHeight;
    }

    function startOrder(contextKey) {
        state.contextKey = contextKey;
        state.rankCenter = null;
        state.scores.clear();
        state.openTitles.clear();
        state.limits.clear();
        state.frozen = false;
    }

    /**
     * The events in the order of their ranking, one for each title.
     * @returns {{ ranked: Event[], others: Map<string, Event[]> }}
     *   others: event id -> the events of the same title behind its row
     */
    function rank(events) {
        const map = getMap(), now = new Date(), tonight = Utils.nightDayInZone(now);
        if (!state.rankCenter || (map && !isRankCenterInView(map))) {
            state.rankCenter = state.getVisibleCenter();
            state.rankDistances = state.getLocationDistances() || {};
        }
        const scoreOf = event => {
            let score = state.scores.get(event.id);
            if (score === undefined) {
                score = DiscoveryRanking.score(event, state.getLocationInfo(event.locationKey));
                state.scores.set(event.id, score);
            }
            return score;
        };

        // Events arrive in an order that shifts with the map; ties must not.
        const byId = (a, b) => a.event.id < b.event.id ? -1 : a.event.id > b.event.id ? 1 : 0;

        const entries = events.map(event => {
            const next = nextStartForEvent(event), lastDay = Schedule.lastDay(event, now), isRun = lastDay !== null;
            return {
                event,
                discoveryScore: scoreOf(event),
                dist: distanceForEvent(event, state.rankDistances, state.rankCenter),
                // What is on for days goes by how soon it ends, the rest by how often it comes
                isRun,
                lastDay: isRun ? lastDay : 0,
                spread: isRun ? 0 : spreadDaysForEvent(event),
                next,
                // The day `next` counts for: the sort compares days, not exact
                // times, so distance can break ties among same-day events. What
                // began before today is there today like the rest.
                nextDay: next === Number.MAX_SAFE_INTEGER
                    ? next
                    : Math.max(tonight, Utils.nightDayInZone(new Date(next))),
            };
        });

        // One-off events outrank long-running/recurring ones, what ends sooner
        // what is on for longer, then events on earlier days of the date range
        // later ones; within the same day, nearest to the map center goes first,
        // with exact start time breaking same-distance ties.
        const byScore = (a, b) => ((a.event.queryRank ?? 0) - (b.event.queryRank ?? 0)) || (b.discoveryScore - a.discoveryScore);
        entries.sort((a, b) =>
            byScore(a, b) ||
            (a.isRun - b.isRun) ||
            (a.lastDay - b.lastDay) ||
            (a.spread - b.spread) ||
            (a.nextDay - b.nextDay) ||
            (a.dist < b.dist ? -1 : a.dist > b.dist ? 1 : 0) ||
            (a.next - b.next) ||
            byId(a, b));
        // Venues take turns among equals over the whole list too, so that the
        // parts of it do not all begin with the same few
        const turns = venueTurns(entries.map(({ event }) => event));
        const sorted = entries.sort((a, b) => byScore(a, b) || (turns.get(a.event) - turns.get(b.event)));

        // Collapse duplicate titles — different venues often list the same
        // touring show or film. The highest-ranked one gets the row, and a button
        // lists the others under it. (Rows are keyed by event id, so an id can
        // only appear once either way.)
        const byTitle = new Map(), seenIds = new Set(), others = new Map();
        const deduped = sorted.filter(({ event }) => {
            if (seenIds.has(event.id)) return false;
            seenIds.add(event.id);
            const title = event.queryRank === undefined && titleOf(event);
            if (!title) return true;
            const first = byTitle.get(title);
            if (!first) { byTitle.set(title, event); return true; }
            const id = String(first.id);
            if (others.has(id)) others.get(id).push(event); else others.set(id, [event]);
            return false;
        });

        return { ranked: deduped.map(({ event }) => event), others };
    }

    /** The rows as they stand, with any newer event data. */
    function heldList(matching) {
        const current = new Map(matching.map(event => [event.id, event]));
        return { ...state.list, items: state.list.items.map(item => item.event ? { ...item, event: current.get(item.event.id) || item.event } : item) };
    }

    // ========================================
    // ROWS
    // ========================================

    /** The rows on the page: those of a search, or the list's. */
    const isSearch = () => Boolean(state.found.values().next().value?.el.isConnected);
    const rowOf = id => (isSearch() ? state.found : state.rows).get(id);

    function openRow(id) {
        const event = rowOf(id)?.event || state.list.items.find(item => item.id === id)?.event;
        const ll = Utils.parseLocationKey(event.locationKey);
        if (!ll) return;
        if (isSearch()) state.isFoundHeld = true; else state.frozen = true;
        markOpened(id);
        state.isOpening = true;
        try {
            // The id of a place opens the venue's own card
            MarkerController.flyToLocationAndOpenPopup(ll.lat, ll.lng, event.id);
        } finally {
            state.isOpening = false;
        }
    }

    function markOpened(id) {
        const mark = (key, on) => rowOf(key)?.el.firstElementChild.classList.toggle('is-opened', on);
        if (state.openedId !== null) mark(state.openedId, false);
        state.openedId = id;
        if (id !== null) mark(id, true);
    }

    /**
     * The way from the open card to the ones before and after it in the list.
     * @returns {{previous: ?Function, next: ?Function}|null} null when it was not opened from here
     */
    function steps() {
        if (state.openedId === null || !(state.list || isSearch())) return null;
        const items = isSearch() ? [...state.found].map(([id, { event }]) => ({ id, event })) : state.list.items;
        const ids = items.filter(({ event }) => event?.locationKey).map(({ id }) => id);
        const at = ids.indexOf(state.openedId);
        if (at < 0) return null;
        const to = id => id === undefined ? null : () => {
            state.isStepping = true;
            try { openRow(id); } finally { state.isStepping = false; }
        };
        return { previous: to(ids[at - 1]), next: to(ids[at + 1]) };
    }

    /** Back from a card: the row it was about is in view, also after steps to others. */
    function showOpened() {
        const container = state.getContainer(), card = rowOf(state.openedId)?.el.firstElementChild;
        if (!container || !card) return;
        const box = container.getBoundingClientRect(), row = card.getBoundingClientRect();
        const top = box.top + (state.tabs?.isConnected ? state.tabs.offsetHeight : 0);
        if (row.top < top) container.scrollTop -= top - row.top;
        else if (row.bottom > box.bottom) container.scrollTop += row.bottom - box.bottom;
    }

    function thaw(e) {
        // Only for a move the reader made: MapLibre passes their DOM event along.
        if (e.originalEvent) state.frozen = state.isFoundHeld = false;
    }

    function watchMap() {
        const map = getMap();
        if (!map || map === state.map) return;
        state.map = map;
        for (const type of ['movestart', 'dragstart', 'zoomstart']) map.on(type, thaw);
        // A card from a marker or a link: none of the rows'
        map.on('popupopen', () => { if (!state.isOpening) markOpened(null); });
    }

    function span(className, text) {
        const el = document.createElement('span');
        el.className = className;
        el.textContent = text;
        return el;
    }

    /** Writes a row's time column, if it says something new. */
    function paintTime(row, now) {
        const { state: timing, main, unit, note } = timeColumn(row.event, now, row.day, row.isUnderNow);
        const signature = [timing, main, unit, note].join('|');
        if (row.time === signature) return;
        row.time = signature;
        const card = row.el.firstElementChild;
        card.dataset.timing = timing;
        const large = span(`list-row-time-main${main.includes(':') ? ' is-long' : ''}`, main);
        if (unit) large.append(span('list-row-time-unit', unit));
        card.firstElementChild.replaceChildren(...(note ? [large, span('list-row-time-note', note)] : [large]));
    }

    /** The button under a row for the other events of its title, if there are any. */
    function paintOthers(row) {
        const { event, el } = row;
        const others = state.list.others.get(String(event.id));
        let button = el.querySelector('.list-row-others');
        if (!others) { button?.remove(); return; }
        if (!button) {
            button = document.createElement('button');
            button.type = 'button';
            button.className = 'list-row-others';
            button.addEventListener('click', () => {
                const title = titleOf(event);
                if (!state.openTitles.delete(title)) state.openTitles.add(title);
                state.frozen = false;
                render(state.contextKey);
            });
            el.append(button);
        }
        const count = others.length, isOpen = state.openTitles.has(titleOf(event));
        const areVenues = new Set([event, ...others].map(({ locationKey }) => locationKey)).size === count + 1;
        const what = `${count} other ${areVenues ? 'venue' : 'listing'}${count === 1 ? '' : 's'}`;
        const label = isOpen ? `Hide ${what}` : areVenues ? `Also at ${what}` : `Show ${what}`;
        if (button.textContent !== label) button.textContent = label;
        button.setAttribute('aria-label', `${label}: ${event.name}`);
        button.setAttribute('aria-expanded', String(isOpen));
    }

    /**
     * Rows for the events that a search found, which open and step to one another.
     * @param {Array<{event: Event, isOnMap: boolean}>} items
     * @returns {HTMLElement[]}
     */
    function createRows(items) {
        watchMap();
        state.isFoundHeld = false;
        const now = new Date();
        state.found = new Map(items.map(({ event, isOnMap }) => {
            const el = buildRow(event, rowText(event, now), isOnMap), row = { event, day: null, el, time: null };
            el.classList.toggle('is-off-map', !isOnMap);
            el.firstElementChild.classList.toggle('is-opened', String(event.id) === state.openedId);
            paintTime(row, now);
            return [String(event.id), row];
        }));
        return [...state.found.values()].map(({ el }) => el);
    }

    function buildRow(event, text, isOnMap = true) {
        const card = document.createElement('div');
        card.className = 'list-row';
        card.tabIndex = 0;
        card.setAttribute('role', 'button');
        card.setAttribute('aria-label', [`Open ${event.name}`, text.time, text.note, text.venue, whyOf(text)].filter(Boolean).join(', '));
        card.style.setProperty('--paper', FormatColors.paperOf(event));

        const time = document.createElement('div');
        time.className = 'list-row-time';
        const where = document.createElement('div');
        where.className = 'list-row-where';
        const first = document.createElement('div');
        first.className = 'list-row-first';
        if (text.note) first.append(span('list-row-note', text.note));
        if (text.venue) first.append(span('list-row-venue', text.venue));
        if (first.childNodes.length) where.append(first);
        if (text.area) where.append(span('list-row-area', text.area));
        card.append(time, IconManager.createElement(event, { className: 'list-row-icon' }),
            span('list-row-name', event.name || ''), where);
        if (text.reasons?.length) {
            const why = span('list-row-why', '');
            text.reasons.forEach(({ text: reason, paper }, i) => {
                const part = span('list-row-reason', reason);
                if (paper) part.style.setProperty('--own', paper);
                why.append(...(i ? [' · '] : []), part);
            });
            card.append(why);
        }

        const id = String(event.id);
        card.addEventListener('keydown', e => {
            if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); card.click(); }
        });
        if (event.locationKey && isOnMap) {
            card.addEventListener('mouseenter', () => {
                MapManager.highlightLocationByKey(event.locationKey, { labelEvent: rowOf(id).event });
            });
            card.addEventListener('mouseleave', () => {
                MapManager.clearHoverHighlight();
            });
        }
        if (event.locationKey) card.addEventListener('click', () => openRow(id));

        card.dataset.eventId = id;
        const el = document.createElement('div');
        el.setAttribute('role', 'listitem');
        el.className = 'list-row-item';
        el.append(card, PreferenceUI.createStar(event));
        return el;
    }

    /** Everything a built row shows besides the event's own fields. */
    function rowLook(event, text) {
        return [document.documentElement.getAttribute('data-theme') || '',
            typeof IconManager !== 'undefined' ? IconManager.cacheKey(event) : '',
            text.time, text.venue, text.area, text.note, whyOf(text), ...(text.reasons || []).map(({ paper }) => paper)].join('|');
    }

    function canReuse(row, event, look) {
        return row.look === look && row.event.locationKey === event.locationKey
            && row.event.name === event.name;
    }

    /** Moves the countdowns on. The app calls this while the page is in view. */
    function refreshTimes() {
        const now = new Date();
        for (const row of (isSearch() ? state.found : state.rows).values()) paintTime(row, now);
    }

    // ========================================
    // HEADINGS AND TABS
    // ========================================

    /** A heading, or the button that ends a part. */
    function buildMark(id, mark) {
        const el = document.createElement('div'), inner = document.createElement(mark === 'head' ? 'h2' : 'button');
        el.setAttribute('role', 'listitem');
        inner.className = mark === 'head' ? 'list-part' : 'list-part-more';
        inner.dataset.eventId = id;
        if (mark === 'more') {
            const key = id.slice('more:'.length);
            inner.type = 'button';
            inner.addEventListener('click', () => {
                state.limits.set(key, state.list.parts.find(part => part.key === key).limit + PART_MORE);
                state.frozen = false;
                render(state.contextKey);
                // The part is shown whole now: go on from its first row
                if (!inner.isConnected) state.marks.get(`head:${key}`)?.nextElementSibling?.firstElementChild.focus({ preventScroll: true });
            });
        }
        el.append(inner);
        return el;
    }

    function paintMark({ mark, part }, el) {
        const inner = el.firstElementChild, { action } = part;
        const count = part.count ?? part.events.length, shown = count ? count.toLocaleString('en-US') : '';
        const signature = [part.label, count, part.hidden, action?.label].join('|');
        if (inner.dataset.shows === signature) return;
        inner.dataset.shows = signature;
        if (mark === 'more') { inner.textContent = `Show ${Math.min(part.hidden, PART_MORE)} more`; return; }
        const hadFocus = inner.contains(document.activeElement);
        inner.replaceChildren(part.label, ' ', span('list-part-count', shown));
        if (!action) return;
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'list-part-action';
        button.textContent = action.label;
        button.addEventListener('click', action.run);
        inner.append(' ', button);
        if (hadFocus) button.focus({ preventScroll: true });
    }

    /** The parts of the list by name, above it. They stay in view, say where you are and take you there. */
    function updateTabs(container, { parts }) {
        const named = parts.filter(part => part.label);
        if (named.length < 2) {
            state.tabs?.remove();
            state.tabs = null;
            return;
        }
        if (state.tabs?.parentElement !== container) {
            state.tabs = document.createElement('div');
            state.tabs.className = 'list-view-tabs';
            state.tabs.setAttribute('role', 'group');
            state.tabs.setAttribute('aria-label', 'Parts of the list');
            // A mouse wheel only turns up and down: over tabs that do not all fit, it moves them
            state.tabs.addEventListener('wheel', e => {
                const { scrollWidth, clientWidth } = e.currentTarget;
                if (e.deltaX || scrollWidth <= clientWidth) return;
                e.preventDefault();
                e.currentTarget.scrollLeft += e.deltaY;
            }, { passive: false });
            container.insertBefore(state.tabs, state.wrapper);
        }
        const signature = named.map(part => part.key + part.label).join('|');
        if (state.tabs.dataset.shows !== signature) {
            state.tabs.dataset.shows = signature;
            state.tabs.replaceChildren(...named.map(part => {
                const button = document.createElement('button');
                button.type = 'button';
                button.className = 'list-view-tab';
                button.dataset.part = part.key;
                button.textContent = part.tab || part.label;
                button.addEventListener('click', () => goToPart(container, part.key));
                return button;
            }));
        }
        if (container !== state.spied) {
            state.spied = container;
            container.addEventListener('scroll', () => {
                state.spyFrame ||= requestAnimationFrame(() => { state.spyFrame = 0; markPart(container); });
            }, { passive: true });
        }
        markPart(container);
    }

    function goToPart(container, key) {
        const head = state.marks.get(`head:${key}`);
        if (!head) return;
        // At once: the way there is long, and nobody wants to watch it. A flash on the heading says where you are
        container.scrollTop += head.getBoundingClientRect().top - container.getBoundingClientRect().top - state.tabs.offsetHeight;
        state.pressed = { key, top: container.scrollTop };
        markPart(container);
        const title = head.firstElementChild;
        title.classList.remove('is-arrived');
        void title.offsetWidth; // starts the animation again
        title.classList.add('is-arrived');
    }

    /** Marks the part at the top of the list among the tabs. */
    function markPart(container) {
        if (!state.tabs?.isConnected) return;
        // The end of the list cannot come up to the top, so there the tab pressed stays the one marked
        if (state.pressed && Math.abs(state.pressed.top - container.scrollTop) > 2) state.pressed = null;
        const { scrollTop, clientHeight, scrollHeight } = container, buttons = [...state.tabs.children];
        const edge = container.getBoundingClientRect().top + state.tabs.offsetHeight + 12;
        const isAtEnd = scrollTop > 4 && scrollTop + clientHeight >= scrollHeight - 2;
        let current = buttons[0];
        for (const button of buttons) {
            const head = state.marks.get(`head:${button.dataset.part}`);
            if (head?.isConnected && (isAtEnd || head.getBoundingClientRect().top <= edge)) current = button;
        }
        if (state.pressed) current = buttons.find(button => button.dataset.part === state.pressed.key) || current;
        for (const button of buttons) {
            const isCurrent = button === current;
            if (button.hasAttribute('aria-current') === isCurrent) continue;
            button.classList.toggle('active', isCurrent);
            if (isCurrent) button.setAttribute('aria-current', 'true'); else button.removeAttribute('aria-current');
            if (isCurrent) state.tabs.scrollTo({ left: button.offsetLeft - 40 });
        }
    }

    // ========================================
    // WHAT IS LEFT OUT
    // ========================================

    /** A line of text, with a button if something can be done about it. */
    function line(text, label, action) {
        const el = document.createElement('p');
        el.append(text);
        if (label) {
            const button = document.createElement('button');
            button.type = 'button';
            button.textContent = label;
            button.addEventListener('click', action);
            el.append(' ', button);
        }
        return el;
    }

    /** What a filter leaves out that its button does not say, above the rows. */
    function updateNote(container) {
        const note = state.getNote();
        const old = container.querySelector('.list-view-note');
        if (old?.dataset.text === note?.text) return;
        old?.remove();
        if (!note) return;
        const el = document.createElement('div');
        el.className = 'list-view-note';
        el.dataset.text = note.text;
        el.append(line(note.text, note.label, note.action));
        container.insertBefore(el, state.wrapper);
    }

    /** What only comes close to the interest that is on, or null. */
    function closeLine() {
        const close = state.getClose();
        return close && line(close.text, close.label, () => { state.frozen = false; close.action(); });
    }

    /** What is in other parts of the map, and what comes close, below the rows. SavedView brings its own, which stays where it is. */
    function updateFooter(container, { total, footer: own }) {
        if (state.footer !== own) { state.footer?.remove(); state.footer = null; }
        if (own) {
            state.footer = own;
            if (own.parentElement !== container) container.append(own);
            return;
        }
        const all = state.getAllMatchingEvents() || [];
        if (state.allCount?.events !== all) state.allCount = { events: all, count: countRows(all) };
        const elsewhere = state.allCount.count - total;
        const lines = [elsewhere > 0 && line(`${elsewhere.toLocaleString('en-US')} more in other parts of the map.`, 'Show',
            () => { state.frozen = false; state.showOnMap(all); }), closeLine()].filter(Boolean);
        if (!lines.length) return;
        const footer = document.createElement('div');
        footer.className = 'list-view-footer';
        footer.append(...lines);
        state.footer = footer;
        container.append(footer);
    }

    // ========================================
    // PUBLIC API
    // ========================================

    function init(config) {
        if (config.getMatchingEvents) state.getMatchingEvents = config.getMatchingEvents;
        if (config.getLocationInfo) state.getLocationInfo = config.getLocationInfo;
        if (config.getLocationDistances) state.getLocationDistances = config.getLocationDistances;
        if (config.getVisibleCenter) state.getVisibleCenter = config.getVisibleCenter;
        if (config.getContainer) state.getContainer = config.getContainer;
        if (config.getAreaName) state.getAreaName = config.getAreaName;
        if (config.getAllMatchingEvents) state.getAllMatchingEvents = config.getAllMatchingEvents;
        for (const name of ['getNote', 'getClose', 'isBest', 'getWhy']) if (config[name]) state[name] = config[name];
        if (config.getDays) state.getDays = config.getDays;
        if (config.getSaved) state.getSaved = config.getSaved;
        if (config.showOnMap) state.showOnMap = config.showOnMap;
        state.rows.clear();
        startOrder(null);
        // A changed taste is a request to rank differently. A star is not: its row stays under the finger.
        document.addEventListener('fomo:preferences-changed', ({ detail }) => {
            if (detail?.type !== 'event') state.scores.clear();
        });
        document.addEventListener('fomo:interests-changed', () => state.scores.clear());
    }

    /**
     * Builds and renders the event list into the results container.
     * @param {string} [contextKey] - Identifies what the list is showing (this
     *   opening of the sheet, the filters and the dates). A new value ranks
     *   afresh and starts at the top; the same value keeps the order.
     * @returns {number} Events in the list, shown or behind a button; 0 means nothing was rendered
     */
    function render(contextKey = '') {
        const container = state.getContainer();
        if (!container) return 0;

        watchMap();
        const fresh = contextKey !== state.contextKey;
        if (fresh) startOrder(contextKey);

        const saved = state.getSaved(), matching = state.getMatchingEvents() || [];
        const list = saved ? chooseSaved(saved)
            : state.frozen ? heldList(matching) : chooseList(filterToUncoveredMap(matching));
        state.list = list;
        if (list.items.length === 0) {
            teardown();
            state.isEmpty = true;
            return 0;
        }

        let wrapper = state.wrapper;
        if (wrapper?.parentElement !== container) {
            wrapper = state.wrapper = document.createElement('div');
            wrapper.className = 'list-view-scroll';
            wrapper.setAttribute('role', 'list');
            container.replaceChildren(wrapper);
            container.scrollTop = 0;
            state.rows.clear();
            state.marks.clear();
        } else if (fresh) container.scrollTop = 0;
        state.isEmpty = false;
        const version = ++state.renderVersion;
        wrapper.setAttribute('aria-label', saved ? 'Saved events' : 'Events');
        updateTabs(container, list);
        updateNote(container);

        const ids = list.items.map(item => item.id);
        const elementOf = id => state.rows.get(id)?.el || state.marks.get(id);
        const wanted = new Set(ids);
        const anchor = findAnchor(container, wrapper, wanted);
        const focused = wrapper.contains(document.activeElement)
            ? document.activeElement.closest('[data-event-id]')?.dataset.eventId : null;

        for (const [id, row] of state.rows) {
            if (wanted.has(id)) continue;
            row.el.remove();
            state.rows.delete(id);
        }
        for (const [id, el] of state.marks) {
            if (wanted.has(id)) continue;
            el.remove();
            state.marks.delete(id);
        }

        // Walk the wanted order beside the rows already there: a row that is
        // unchanged and in place is left alone, so nothing flickers or loses focus.
        const now = new Date();
        let index = 0, built = 0;
        let cursor = wrapper.firstElementChild;
        function place(el) {
            if (el === cursor) cursor = cursor.nextElementSibling;
            else wrapper.insertBefore(el, cursor);
        }
        function placeNext() {
            const item = list.items[index], id = ids[index++];
            if (item.mark) {
                let el = state.marks.get(id);
                if (!el) state.marks.set(id, el = buildMark(id, item.mark));
                paintMark(item, el);
                place(el);
                return;
            }
            if (item.el) {
                const old = state.marks.get(id);
                if (old && old !== item.el) {
                    if (cursor === old) cursor = old.nextElementSibling;
                    old.remove();
                }
                state.marks.set(id, item.el);
                place(item.el);
                return;
            }
            const { event } = item;
            const text = rowText(event, now);
            const look = rowLook(event, text);
            const old = state.rows.get(id);
            let el = old?.el;
            if (!old || !canReuse(old, event, look)) {
                el = buildRow(event, text);
                built++;
                if (old) {
                    if (cursor === old.el) cursor = old.el.nextElementSibling;
                    old.el.remove();
                }
            }
            const row = { event, day: item.day, isUnderNow: item.isUnderNow, look, el, time: el === old?.el ? old.time : null };
            state.rows.set(id, row);
            el.firstElementChild.classList.toggle('is-opened', id === state.openedId);
            paintTime(row, now);
            paintOthers(row);
            place(el);
        }

        function finish() {
            wrapper.removeAttribute('aria-busy');
            markPart(container);
            updateFooter(container, list);
        }

        function placeBatch() {
            if (version !== state.renderVersion || wrapper.parentElement !== container) return;
            const started = performance.now();
            while (index < list.items.length && performance.now() - started < BATCH_MS) placeNext();
            if (index < list.items.length) requestAnimationFrame(() => setTimeout(placeBatch, 0));
            else finish();
        }

        // Paint a screenful first; never build all the cards in the input task.
        // Rows above the reader's place come first too, so it can be kept.
        const anchorIndex = anchor ? ids.indexOf(anchor.id) : -1;
        while (index < list.items.length && (built < FIRST_BUILD || index <= anchorIndex)) placeNext();
        wrapper.setAttribute('aria-busy', 'true');
        if (anchor) {
            container.scrollTop += elementOf(anchor.id).getBoundingClientRect().top - anchor.top;
        }
        if (focused && !wrapper.contains(document.activeElement)) {
            elementOf(focused)?.firstElementChild.focus({ preventScroll: true });
        }
        if (index < list.items.length) requestAnimationFrame(() => setTimeout(placeBatch, 0));
        else finish();
        return list.total;
    }

    /** The first row on screen that stays in the list, and where it sits. */
    function findAnchor(container, wrapper, wanted) {
        if (container.scrollTop <= 0) return null;
        const top = container.getBoundingClientRect().top;
        for (const el of wrapper.children) {
            const id = el.firstElementChild.dataset.eventId;
            const rect = el.getBoundingClientRect();
            if (rect.bottom > top && wanted.has(id)) return { id, top: rect.top };
        }
        return null;
    }

    /**
     * Clears the list (used when a search term takes over the results container).
     */
    function teardown() {
        state.renderVersion++;
        state.isEmpty = false;
        state.rows.clear();
        state.marks.clear();
        const container = state.getContainer();
        if (container) {
            container.innerHTML = '';
            container.scrollTop = 0;
        }
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        init,
        render,
        teardown,
        createRows,
        /** Whether search results stay as they are, because one of their events was opened. */
        isFoundHeld: () => state.isFoundHeld && isSearch(),
        describe,
        refreshTimes,
        /** Later on, other events start soon: ranks afresh, unless a row was opened. */
        rankAgain: () => { if (!state.frozen) startOrder(null); },
        steps,
        showOpened,
        /** Whether the card now opening is one step on from another, not a new one. */
        isStepping: () => state.isStepping,

        /** How many events the list holds, or null while there is none (closed, or search results). */
        total: () => state.wrapper?.isConnected ? state.list.total : state.isEmpty ? 0 : null,
        /** Rows these events make (by default the ones on the map), for the button that opens the list. */
        count: (events = state.getMatchingEvents() || []) => countRows(events),
    };
})();
