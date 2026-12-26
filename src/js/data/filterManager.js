/**
 * FilterManager Module
 *
 * Handles all event filtering logic including:
 * - Date range and time-of-day filtering
 * - Tag-based filtering (selected/required/forbidden tags)
 * - Viewport-based filtering (visible events on map)
 * - Tag frequency calculations
 *
 * @module FilterManager
 */
const FilterManager = (() => {
    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     */
    const state = {
        // App state reference (injected during init)
        appState: null,
        config: null
    };

    // ========================================
    // DATE RANGE FILTERING
    // ========================================

    /** The first and last day (day indexes) of a date filter; a missing date is the app's own. */
    function daysOfFilter(startDate, endDate) {
        const isDate = date => date instanceof Date && !isNaN(date);
        return {
            firstDay: Utils.calendarDayIndex(isDate(startDate) ? startDate : state.config.START_DATE),
            lastDay: Utils.calendarDayIndex(isDate(endDate) ? endDate : state.config.END_DATE)
        };
    }

    /**
     * Filters events by date range and time of day, and attaches the occurrences
     * that match. A night belongs to the day it began on (Utils.daysOf), so each
     * session is on one day only: a 12:30am show is on the evening before it.
     * @param {Date} startDate - Start of date range
     * @param {Date} endDate - End of date range
     * @param {{matches: Function, placeOf: Function}} [hours] - The hours chosen (TimeSelector)
     * @param {boolean} [withOver] - Also match occurrences on these dates that are over
     * @returns {Array} Filtered events with matching_occurrences, timing (see DiscoveryRanking.timing)
     *   and hoursPlace: under chosen hours, where it goes (TimeSelector.placeOf), else 0
     */
    function filterEventsByDateRange(startDate, endDate, hours = null, withOver = false) {
        const { firstDay, lastDay } = daysOfFilter(startDate, endDate);
        const now = new Date(), nowMs = now.getTime();
        const today = Utils.dayIndexInZone(now), tonight = Utils.nightDayInZone(now);
        const hasStarted = firstDay <= today;
        // Today goes on from now, so it begins with what is left of last night. Hours are
        // those of the dates alone: "Tonight" is never two nights.
        const goesOnFromNow = !hours && hasStarted && lastDay >= today;
        const days = { first: firstDay, last: lastDay,
            now: lastDay === tonight ? Utils.minuteOfDayInZone(now) + (today - tonight) * 24 * 60 : undefined };
        const filteredEvents = [];

        for (const event of state.appState.allEvents) {
            if (!event.occurrences || event.occurrences.length === 0) {
                continue;
            }

            const matchingOccurrences = event.occurrences.filter(occurrence => {
                const { first, last } = Utils.daysOf(occurrence);
                const isOnDates = first <= lastDay && last >= firstDay;
                const isLeftOfNight = goesOnFromNow && (occurrence.start.getTime() <= nowMs || first === tonight);
                if (!isOnDates && !isLeftOfNight) return false;
                if (hasStarted && !(withOver && isOnDates) && Utils.isOccurrenceOver(occurrence, now)) return false;
                return !hours || hours.matches(occurrence, days, Schedule.isOpen(event, occurrence));
            });

            if (matchingOccurrences.length > 0) {
                // Of a day's showings, the one that starts in the hours is the one to name
                if (hours) matchingOccurrences.sort((a, b) => hours.placeOf(a) - hours.placeOf(b));
                filteredEvents.push({
                    ...event,
                    matching_occurrences: matchingOccurrences,
                    // What is on for days can be seen on another one
                    timing: typeof DiscoveryRanking === 'undefined' || Schedule.isOpenDaily(event) ? 0 : DiscoveryRanking.timing(matchingOccurrences, now),
                    hoursPlace: hours ? hours.placeOf(matchingOccurrences[0]) : 0
                });
            }
        }

        return filteredEvents;
    }

    // ========================================
    // TAG FILTERING
    // ========================================

    /**
     * Filters events by tag states using tag index for performance
     * @param {Object} tagStates - Tag states object {tagName: state}
     * @param {Array} baseEvents - Events to filter (already filtered by date/location)
     * @returns {Array} Events matching tag filters
     */
    function filterEventsByTags(tagStates, baseEvents) {
        const { requiredTags, forbiddenTags, selectedGroups } = Utils.partitionTagStates(tagStates);
        const index = state.appState.eventTagIndex;

        // Required tags each narrow the match; each facet's selected tags
        // (Tags, Venues) narrow it by their union, so facets AND together.
        let matchingEventIds = null;
        const narrow = ids => {
            matchingEventIds = matchingEventIds === null
                ? ids
                : new Set([...matchingEventIds].filter(id => ids.has(id)));
        };
        for (const tag of requiredTags) narrow(new Set(index[tag] || []));
        for (const group of selectedGroups) {
            const ids = new Set();
            for (const tag of group) for (const id of index[tag] || []) ids.add(id);
            narrow(ids);
        }

        let filteredEvents = baseEvents;
        if (matchingEventIds !== null) {
            // Tag-index ids must resolve to the date-filtered copies in baseEvents
            // (they carry matching_occurrences); state.appState.eventsById holds
            // the un-annotated originals, which would rank and display recurring
            // events by occurrences outside the active date range downstream.
            const baseById = new Map();
            for (const event of baseEvents) baseById.set(event.id, event);
            filteredEvents = Array.from(matchingEventIds)
                .map(id => baseById.get(id))
                .filter(Boolean);
        }

        // Use the same event + venue + organizer membership as inclusion.
        if (forbiddenTags.length > 0) {
            const forbiddenIds = new Set();
            for (const tag of forbiddenTags) {
                for (const id of state.appState.eventTagIndex[tag] || []) forbiddenIds.add(id);
            }
            filteredEvents = filteredEvents.filter(event => !forbiddenIds.has(event.id));
        }

        return filteredEvents;
    }

    // ========================================
    // VIEWPORT FILTERING
    // ========================================

    /**
     * Filters events to only those visible in the current map viewport
     * Also calculates tag frequencies for visible events with proximity weighting
     *
     * @param {Array} events - Events to filter
     * @param {Object} bounds - Bounds object with contains() method
     * @param {Object} visibleCenter - Visible center coordinates {lat, lng}
     * @param {Object} [locationDistances=null] - Pre-calculated distances from ViewportManager
     * @returns {Object} Object with visibleEvents, visibleLocationKeys, and visibleTagFrequencies
     */
    function filterEventsByViewport(events, bounds, visibleCenter, locationDistances = null) {
        const visibleEvents = [];
        const visibleLocationKeys = new Set();
        const visibleTagFrequencies = {};

        // Events cluster on far fewer distinct locations than there are
        // events, so the bounds check and proximity weight are computed once
        // per locationKey rather than once per event. The cache is per-call:
        // nothing survives across viewport or filter changes.
        const locationCache = new Map();

        events.forEach(event => {
            if (event.locationKey) {
                let loc = locationCache.get(event.locationKey);
                if (loc === undefined) {
                    const ll = Utils.parseLocationKey(event.locationKey);
                    const inBounds = !!ll && bounds.contains([ll.lat, ll.lng]);
                    let proximityWeight = 0;
                    if (inBounds) {
                        // Use pre-calculated distance if available, otherwise calculate on the fly
                        let distance;
                        if (locationDistances?.[event.locationKey] !== undefined) {
                            distance = locationDistances[event.locationKey];
                        } else if (visibleCenter) {
                            distance = Utils.calculateHaversineDistance(visibleCenter, ll);
                        } else {
                            distance = 0;
                        }
                        // Max bonus of 1 for being at the center, decreasing to 0 at max proximity distance
                        proximityWeight = Math.max(0, 1 - distance / Constants.DISTANCE.MAX_PROXIMITY_METERS);
                    }
                    loc = { inBounds, proximityWeight };
                    locationCache.set(event.locationKey, loc);
                }

                if (loc.inBounds) {
                    visibleEvents.push(event);
                    visibleLocationKeys.add(event.locationKey);

                    // Each effective tag counts once, even if event and venue share it.
                    const tags = Utils.eventFilterTags(event, state.appState.locationsByLatLng[event.locationKey]);
                    for (const tag of tags) {
                        visibleTagFrequencies[tag] = (visibleTagFrequencies[tag] || 0) + 1 + loc.proximityWeight;
                    }
                }
            }
        });

        return {
            visibleEvents,
            visibleLocationKeys,
            visibleTagFrequencies
        };
    }

    // ========================================
    // LOCATION FILTERING
    // ========================================

    /**
     * Groups events by location key
     * @param {Array} events - Events to group
     * @returns {Object} Object mapping locationKey to array of events
     */
    function groupEventsByLocation(events) {
        const eventsByLocation = {};

        events.forEach(event => {
            if (event.locationKey) {
                if (!eventsByLocation[event.locationKey]) {
                    eventsByLocation[event.locationKey] = [];
                }
                eventsByLocation[event.locationKey].push(event);
            }
        });

        return eventsByLocation;
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Initializes the FilterManager module
     * @param {Object} config - Configuration object
     * @param {Object} config.appState - Reference to app state
     * @param {Object} config.config - App configuration
     */
    function init(config) {
        state.appState = config.appState;
        state.config = config.config;
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        init,
        filterEventsByDateRange,
        filterEventsByTags,
        filterEventsByViewport,
        groupEventsByLocation
    };
})();
