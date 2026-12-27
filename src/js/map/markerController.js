/**
 * MarkerController Module
 *
 * Manages marker data lifecycle and popup content generation.
 * Coordinates with MapManager's WebGL symbol layers for rendering.
 *
 * @module MarkerController
 */
const MarkerController = (() => {
    // ========================================
    // STATE
    // ========================================

    const state = {
        appState: null,
        filterProvider: null,
        eventProvider: null,
        // Cached label events from the most recent two filter signatures.
        // Lets a select→deselect roundtrip reuse work, and lets viewport
        // refreshes hit the cache for already-computed locations.
        _labelCache: new Map(), // signature -> Map<locationKey, Event[]>
        _labelCacheOrder: [],   // signatures in MRU order (max 2)
        _lastDisplay: null,     // { locationsToDisplay } for moveend label refresh
        _popupContentSig: null, // what the open popup shows (see _popupSignature)
        _openedForEventId: null, // the event a link or search result opened the popup for
        _leadEventId: null, // the event the open popup lists first: that one, else the one its marker shows
        _showsOtherEvents: false, // whether the open popup lists what the dates and filters leave out
        _venueIdByKey: new Map() // locationKey -> id of the venue last shown under it
    };

    const LABEL_CACHE_MAX = 2;

    function _signatureFromCtx(sortCtx) {
        const tagStates = sortCtx.activeFilters.tagStates || {};
        const parts = [];
        for (const tag in tagStates) {
            const s = tagStates[tag];
            if (s && s !== 'unselected') parts.push(`${tag}:${s[0]}`);
        }
        parts.sort();
        // Both dates affect eventsByLatLngInDateRange, so both must be in the
        // signature — otherwise narrowing/widening the end date would return
        // stale label events from the prior range.
        const startMs = sortCtx.selectedStartDate ? sortCtx.selectedStartDate.getTime() : 0;
        const endMs = sortCtx.selectedEndDate ? sortCtx.selectedEndDate.getTime() : 0;
        const forceId = sortCtx.forceDisplayEventId || '';
        parts.push(`formats:${typeof FormatSelector !== 'undefined' ? JSON.stringify(FormatSelector.selection()) : 'all'}`);
        parts.push(`times:${typeof TimeSelector !== 'undefined' ? JSON.stringify(TimeSelector.selection()) : 'all'}`);
        parts.push(`neighborhoods:${typeof NeighborhoodSelector !== 'undefined' ? JSON.stringify(NeighborhoodSelector.selection()) : 'all'}`);
        parts.push(`saved:${SavedView.isOpen()}`);
        parts.push(`interests:${Interests.revision()}`);
        return `${startMs}-${endMs}|${forceId}|${DiscoveryRanking.revision()}|${parts.join(',')}`;
    }

    function _getOrCreateCacheBucket(signature) {
        let bucket = state._labelCache.get(signature);
        if (bucket) {
            // Move to MRU position
            const idx = state._labelCacheOrder.indexOf(signature);
            if (idx > -1) state._labelCacheOrder.splice(idx, 1);
            state._labelCacheOrder.push(signature);
            return bucket;
        }
        bucket = new Map();
        state._labelCache.set(signature, bucket);
        state._labelCacheOrder.push(signature);
        while (state._labelCacheOrder.length > LABEL_CACHE_MAX) {
            const evicted = state._labelCacheOrder.shift();
            state._labelCache.delete(evicted);
        }
        return bucket;
    }

    /**
     * Forgets everything derived from the loaded events: cached labels, the last
     * display, idle warming in progress and the "popup already shows this" check.
     * Call after the data is replaced and before the next render. The caches are
     * keyed by filters, not by data, so without this they keep the old events.
     */
    function invalidateLabels() {
        state._labelCache.clear();
        state._labelCacheOrder.length = 0;
        state._lastDisplay = null;
        state._popupContentSig = null;
        _cancelIdleWarm();
    }

    // ========================================
    // POPUP CONTENT
    // ========================================

    /**
     * The key a venue has now. Loading more dates can move a venue onto a new key,
     * when another venue turns out to share its exact coordinates (see the
     * coordinate offsets in DataManager). A marker, an open popup or a history
     * entry from before that still uses the old one.
     */
    function _currentKey(locationKey) {
        const byKey = state.appState.locationsByLatLng;
        const venueId = state._venueIdByKey.get(locationKey);
        if (venueId == null || byKey[locationKey]?.id === venueId) return locationKey;
        return Object.keys(byKey).find(key => byKey[key].id === venueId) || locationKey;
    }

    /**
     * Builds the shared render inputs for a location popup from current
     * filter/forced-event state, so the lazy popup callback and the
     * open-popup refresh stay in sync.
     * @param {string} popupKey - Location key the popup was opened with
     * @returns {Object} { locationInfo, eventsToDisplay, currentPopupFilters,
     *                     filterFunctions, forceDisplayEventId, selectedDates }
     */
    function _buildPopupRenderInputs(popupKey) {
        const locationKey = _currentKey(popupKey);
        const selectedDates = state.filterProvider.getSelectedDates();
        const currentPopupFilters = {
            sliderStartDate: selectedDates[0],
            sliderEndDate: selectedDates[1],
            tagStates: state.filterProvider.getTagStates()
        };

        // Handle forced display event (e.g., from search)
        // Events stay grouped by the old key until the next render regroups them
        const eventsByKey = state.appState.eventsByLatLngInDateRange;
        let eventsToDisplay = eventsByKey[locationKey] || eventsByKey[popupKey] || [];
        const forceDisplayEventId = state.eventProvider.getForceDisplayEventId();
        const openedForId = forceDisplayEventId || state._openedForEventId;
        // Opened from a saved place: the card is the venue's, whatever is saved there
        const isForVenue = String(openedForId).startsWith('place:');
        if (isForVenue) eventsToDisplay = [];
        else if (openedForId) {
            const isForcedEventPresent = eventsToDisplay.some(e => e.id === openedForId);
            if (!isForcedEventPresent) {
                const forcedEvent = state.appState.eventsById[openedForId];
                if (forcedEvent && forcedEvent.locationKey === locationKey) {
                    eventsToDisplay = [...eventsToDisplay, forcedEvent];
                }
            }
        }

        // The date filter's copies can be older than the descriptions, which load later
        eventsToDisplay = eventsToDisplay.map(event => {
            const description = !event.description && state.appState.eventsById[event.id]?.description;
            return description ? { ...event, description } : event;
        });

        const shown = new Set(eventsToDisplay.map(event => event.id));
        const filterFunctions = {
            getLocationInfo: (key) => state.appState.locationsByLatLng[key],
            getAreaName: (key) => NeighborhoodSelector.smallestArea(state.appState.locationsByLatLng[key]?.tags),
            // The visitor turned the card to another event: it stays, and the marker shows it too
            onOpen: (event) => {
                state._leadEventId = state._openedForEventId = event.id;
                // It goes before the event the popup was opened for
                state.eventProvider.setForceDisplayEventId(null);
                if (state._lastDisplay) displayEventsOnMap(state._lastDisplay.locationsToDisplay);
            },
            others: {
                events: state.appState.allEvents.filter(event => event.locationKey === locationKey && !shown.has(event.id) && event.occurrences?.length),
                isShown: state._showsOtherEvents,
                isSavedView: SavedView.isOpen(),
                isFiltered: Interests.selection() !== null || FormatSelector.selection() !== null || NeighborhoodSelector.selection() !== null || TimeSelector.hasHours(),
                onShow: () => { state._showsOtherEvents = true; }
            }
        };

        return {
            locationInfo: state.appState.locationsByLatLng[locationKey],
            eventsToDisplay,
            currentPopupFilters,
            filterFunctions,
            forceDisplayEventId,
            leadEventId: state._leadEventId,
            selectedDates
        };
    }

    /**
     * Everything that decides what a popup shows, so an unrelated filter change
     * can skip the rebuild (the costliest part of a tag toggle with a popup
     * open, ~3-10ms). The event list at a location is date-filtered, not
     * tag-filtered, so the only filter changes that alter the popup (event sort
     * order, tag-chip styling) are:
     *   - a change to any required/forbidden tag (can reorder anything), or
     *   - a change to a *selected* tag these events are filtered by: their own
     *     tags, their venue's, or an organizer.
     * Toggling any other selected tag — the common case while filtering the
     * whole map with a popup open — can't change anything here.
     */
    function _popupSignature(locationKey, inputs) {
        const { locationInfo, eventsToDisplay, currentPopupFilters, forceDisplayEventId, filterFunctions } = inputs;
        const tagStates = currentPopupFilters.tagStates || {};
        const localTags = new Set();
        for (const event of eventsToDisplay) {
            for (const tag of Utils.eventFilterTags(event, locationInfo)) localTags.add(tag);
        }
        const relevantTagParts = [];
        for (const tag in tagStates) {
            const st = tagStates[tag];
            if (st === 'required' || st === 'forbidden') relevantTagParts.push(tag + ':' + st);
            else if (st === 'selected' && localTags.has(tag)) relevantTagParts.push(tag + ':s');
        }
        relevantTagParts.sort();
        return [
            locationKey,
            currentPopupFilters.sliderStartDate, currentPopupFilters.sliderEndDate,
            forceDisplayEventId || '',
            // The dates it shows change with the time of day too
            eventsToDisplay.map(e => [e.id, ...(e.matching_occurrences || []).map(o => o.start.getTime())].join('@')).join(','),
            filterFunctions.others.events.length, filterFunctions.others.isFiltered, filterFunctions.others.isSavedView,
            // Not what is saved: its stars paint themselves, and the rows stay in place under the finger
            relevantTagParts.join('|')
        ].join('§');
    }

    /** Builds popup content and remembers what it shows. */
    function _renderPopupContent(inputs, signature, previousView = null) {
        const content = PopupContentBuilder.createLocationPopupContent(
            inputs.locationInfo,
            inputs.eventsToDisplay,
            inputs.currentPopupFilters,
            state.appState.geotagsSet,
            inputs.filterFunctions,
            inputs.forceDisplayEventId,
            inputs.selectedDates[0],
            previousView,
            inputs.leadEventId
        );
        // Forced-display renders inject a transient event, so don't record them
        // as the steady state.
        state._popupContentSig = inputs.forceDisplayEventId ? null : signature;
        return content;
    }

    /**
     * Creates a popup content callback for a location
     * @param {string} locationKey - Location key in "lat,lng" format
     * @returns {Function} Callback that generates the popup's element
     */
    function createPopupContentCallback(locationKey) {
        const venueId = state.appState.locationsByLatLng[locationKey]?.id;
        if (venueId != null) state._venueIdByKey.set(locationKey, venueId);
        return () => {
            // A popup opened for one event (a link, a search result) keeps it while
            // it is open, even if the event is over or outside the filters.
            state._openedForEventId = state.eventProvider.getForceDisplayEventId();
            state._leadEventId = state._openedForEventId ?? MapManager.getMarkerEventId(locationKey);
            state._showsOtherEvents = false;
            const inputs = _buildPopupRenderInputs(locationKey);
            return _renderPopupContent(inputs, _popupSignature(locationKey, inputs));
        };
    }

    // ========================================
    // MARKER DISPLAY
    // ========================================

    /**
     * What the open popup leads with, for its marker to show too: the event it was
     * opened for or turned to or, once the filters leave that out, the best one left.
     * @param {Object} sortCtx - From _buildSortCtx
     * @returns {{locationKey: string, eventId: *}|null} Null without an open popup
     */
    function _openPopupLead(sortCtx) {
        const popupKey = findOpenPopup()?.locationKey;
        if (!popupKey) return null;
        const locationKey = _currentKey(popupKey);
        const events = state.appState.eventsByLatLngInDateRange[locationKey] || [];
        const { sectionEvents } = PopupContentBuilder.getDefaultSectionAndEvents(events, { ...sortCtx, leadEventId: state._leadEventId });
        return sectionEvents.length ? { locationKey, eventId: sectionEvents[0].id } : null;
    }

    /**
     * Displays markers for locations with matching events
     * Builds popup callbacks and updates MapManager's GeoJSON data
     *
     * @param {Object} locationsToDisplay - Object mapping locationKey to array of events
     */
    function _buildSortCtx() {
        const selectedDates = state.filterProvider.getSelectedDates();
        const tagStates = state.filterProvider.getTagStates();
        // Derive tag-state Sets ONCE per render, not per location. Hands them
        // to sortEventsForLocation via ctx.tagSets so the inner loop skips the
        // O(|tagStates|) partition work per call.
        const { selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups } = Utils.partitionTagStates(tagStates);
        return {
            activeFilters: { tagStates, sliderStartDate: selectedDates[0] },
            filterFunctions: { getLocationInfo: (key) => state.appState.locationsByLatLng[key] },
            selectedStartDate: selectedDates[0],
            selectedEndDate: selectedDates[1],
            forceDisplayEventId: state.eventProvider.getForceDisplayEventId(),
            tagSets: { selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups }
        };
    }

    /**
     * Resolves the label events for one location: locations with no events in
     * range or outside the viewport fall back to the raw event order; otherwise
     * return cached or freshly-computed popup-ordered events (caching them).
     * Pass visibleSet=null to compute for all locations (no viewport skip).
     *
     * @returns {{events: Event[], source: 'empty'|'skipped'|'cached'|'computed'}}
     */
    function _resolveLabelEvents(locationKey, fallbackEvents, sortCtx, cacheBucket, visibleSet) {
        const eventsAtLocation = state.appState.eventsByLatLngInDateRange[locationKey] || [];
        if (eventsAtLocation.length === 0) {
            return { events: fallbackEvents, source: 'empty' };
        }
        if (visibleSet && !visibleSet.has(locationKey)) {
            return { events: fallbackEvents, source: 'skipped' };
        }
        const cached = cacheBucket.get(locationKey);
        if (cached) {
            return { events: cached, source: 'cached' };
        }
        const { sectionEvents } = PopupContentBuilder.getDefaultSectionAndEvents(eventsAtLocation, sortCtx);
        cacheBucket.set(locationKey, sectionEvents);
        return { events: sectionEvents, source: 'computed' };
    }

    function displayEventsOnMap(locationsToDisplay) {
        const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
        if (FP) FP.mark('fp:dom:start');

        state._lastDisplay = { locationsToDisplay };

        // Build popup content callbacks for all locations
        const callbacks = new Map();
        for (const locationKey in locationsToDisplay) {
            if (locationsToDisplay[locationKey].length === 0) continue;
            callbacks.set(locationKey, createPopupContentCallback(locationKey));
        }

        if (FP) {
            FP.mark('fp:dom:callbacks');
            FP.measure('fp:dom:buildCallbacks', 'fp:dom:start', 'fp:dom:callbacks');
        }

        const sortCtx = _buildSortCtx();

        // Only compute popup-ordered labels for in-viewport locations. Off-screen
        // markers fall back to the raw event order — when the user pans to them,
        // moveend triggers refreshLabelsForViewport() to upgrade them.
        const visibleSet = state.appState.currentlyVisibleMatchingLocationKeys;
        const useViewport = visibleSet && typeof visibleSet.has === 'function' && visibleSet.size > 0;

        const signature = _signatureFromCtx(sortCtx);
        const cacheBucket = _getOrCreateCacheBucket(signature);

        const labelEventsByKey = {};
        let _computed = 0, _cached = 0, _skipped = 0;
        for (const locationKey of callbacks.keys()) {
            const { events, source } = _resolveLabelEvents(
                locationKey, locationsToDisplay[locationKey], sortCtx, cacheBucket,
                useViewport ? visibleSet : null
            );
            labelEventsByKey[locationKey] = events;
            if (source === 'computed') _computed++;
            else if (source === 'cached') _cached++;
            else if (source === 'skipped') _skipped++;
        }

        if (FP && FP._active) {
            FP.mark('fp:dom:labelLoop');
            FP.measure('fp:dom:labelLoop', 'fp:dom:callbacks', 'fp:dom:labelLoop');
            console.log(`  [dom labelLoop] computed ${_computed} · cached ${_cached} · skipped(off-viewport) ${_skipped}`);
        }

        // Update the WebGL marker data — pass the popup-sorted events so the
        // secondary label and "+N" count agree with the popup.
        MapManager.updateMarkerData(
            labelEventsByKey,
            state.appState.locationsByLatLng,
            callbacks,
            locationsToDisplay,
            _openPopupLead(sortCtx)
        );

        if (FP) {
            FP.mark('fp:dom:end');
            FP.measure('fp:dom:updateMarkerData', 'fp:dom:labelLoop', 'fp:dom:end');
        }

        // Idle-warm the cache for off-viewport locations so subsequent pans
        // are instant. Runs in chunks during browser idle time so it never
        // blocks user interaction.
        _scheduleIdleWarm(sortCtx, locationsToDisplay, cacheBucket);
    }

    let _idleWarmHandle = null;
    let _idleWarmGeneration = 0;
    function _cancelIdleWarm() {
        _idleWarmGeneration++;
        if (_idleWarmHandle == null) return;
        (window.cancelIdleCallback || clearTimeout)(_idleWarmHandle);
        _idleWarmHandle = null;
    }
    function _scheduleIdleWarm(sortCtx, locationsToDisplay, cacheBucket) {
        _cancelIdleWarm();
        const generation = _idleWarmGeneration;
        const ric = window.requestIdleCallback || ((cb) => setTimeout(() => cb({ timeRemaining: () => 16, didTimeout: false }), 50));
        const keysToWarm = [];
        for (const locationKey in locationsToDisplay) {
            if (locationsToDisplay[locationKey].length === 0) continue;
            if (cacheBucket.has(locationKey)) continue;
            keysToWarm.push(locationKey);
        }
        if (keysToWarm.length === 0) return;

        let i = 0;
        const step = (deadline) => {
            // A newer render rescheduled the warm (and owns the current cache
            // bucket) — bail out so we don't waste work on a stale one.
            if (generation !== _idleWarmGeneration) { _idleWarmHandle = null; return; }

            while (i < keysToWarm.length && deadline.timeRemaining() > 1) {
                const key = keysToWarm[i++];
                if (cacheBucket.has(key)) continue;
                const eventsAtLocation = state.appState.eventsByLatLngInDateRange[key] || [];
                if (eventsAtLocation.length === 0) continue;
                const { sectionEvents } = PopupContentBuilder.getDefaultSectionAndEvents(eventsAtLocation, sortCtx);
                cacheBucket.set(key, sectionEvents);
            }
            if (i < keysToWarm.length) {
                _idleWarmHandle = ric(step);
            } else {
                _idleWarmHandle = null;
            }
        };
        _idleWarmHandle = ric(step);
    }

    /**
     * Refreshes marker labels for newly-visible locations after a viewport change.
     * Cheaper than displayEventsOnMap — reuses cached locations and only computes
     * for locations that just entered the viewport.
     */
    function refreshLabelsForViewport() {
        if (!state._lastDisplay) return;
        const { locationsToDisplay } = state._lastDisplay;
        const visibleSet = state.appState.currentlyVisibleMatchingLocationKeys;
        if (!visibleSet || typeof visibleSet.has !== 'function') return;

        const sortCtx = _buildSortCtx();
        const signature = _signatureFromCtx(sortCtx);
        const cacheBucket = _getOrCreateCacheBucket(signature);

        let dirty = false;
        const labelEventsByKey = {};
        for (const locationKey in locationsToDisplay) {
            const events = locationsToDisplay[locationKey];
            if (!events || events.length === 0) continue;
            const resolved = _resolveLabelEvents(locationKey, events, sortCtx, cacheBucket, visibleSet);
            labelEventsByKey[locationKey] = resolved.events;
            if (resolved.source === 'computed') dirty = true;
        }
        if (!dirty) return;

        // Build callbacks again so MapManager has the same shape it expects.
        const callbacks = new Map();
        for (const locationKey in labelEventsByKey) {
            if (labelEventsByKey[locationKey] && labelEventsByKey[locationKey].length > 0) {
                callbacks.set(locationKey, createPopupContentCallback(locationKey));
            }
        }
        MapManager.updateMarkerData(
            labelEventsByKey,
            state.appState.locationsByLatLng,
            callbacks,
            locationsToDisplay,
            _openPopupLead(sortCtx)
        );
    }

    /**
     * Force a rebuild of the currently open popup/bottom sheet, bypassing the
     * unchanged-content early-out in updateOpenPopupContent (whose signature
     * keys on event ids/tags/dates, not description text). Used when deferred
     * descriptions arrive for events whose popup is already open.
     */
    function refreshOpenPopupContent() {
        state._popupContentSig = null;
        return updateOpenPopupContent(MapManager.getCurrentPopup());
    }

    /**
     * Updates the content of an open popup with current filters, keeping the
     * event the visitor turned to, what they unfolded, their scroll position and
     * keyboard focus.
     *
     * @param {maplibregl.Popup} openPopup - The open popup to update
     * @returns {boolean} True if popup was updated, false otherwise
     */
    function updateOpenPopupContent(openPopup) {
        // Handle sheet detail case (mobile) — openPopup is null but sheet is open
        const isSheetDetail = !openPopup && typeof Sheet !== 'undefined' && Sheet.isDetailMode();
        if (!openPopup && !isSheetDetail) return false;

        const locationKey = isSheetDetail
            ? Sheet.getCurrentLocationKey()
            : MapManager.getCurrentPopupLocationKey();
        if (!locationKey) return false;

        const inputs = _buildPopupRenderInputs(locationKey);
        const signature = _popupSignature(locationKey, inputs);
        if (!inputs.forceDisplayEventId && state._popupContentSig === signature) {
            return true; // popup already shows the current content — nothing to do
        }

        const root = isSheetDetail ? document.querySelector('#sheet .sheet-detail') : openPopup.getElement();
        const view = PopupContentBuilder.readView(root);

        const wrapper = document.createElement('div');
        wrapper.className = 'maplibre-popup-content';
        wrapper.appendChild(_renderPopupContent(inputs, signature, view));
        if (isSheetDetail) {
            Sheet.updateContent(wrapper);
        } else {
            MapManager.setPopupContent(openPopup, wrapper);
        }
        PopupContentBuilder.restoreFocus(root, view);

        // Clear forced display after updating
        state.eventProvider.setForceDisplayEventId(null);
        return true;
    }

    /**
     * Finds the currently open popup or sheet detail if any
     * @returns {Object|null} Object with {popup, locationKey} or null
     */
    function findOpenPopup() {
        const popup = MapManager.getCurrentPopup();
        const locationKey = MapManager.getCurrentPopupLocationKey();
        if (popup) return { popup, locationKey };

        // Check sheet detail mode (mobile)
        if (typeof Sheet !== 'undefined' && Sheet.isDetailMode()) {
            return { popup: null, locationKey: Sheet.getCurrentLocationKey() };
        }
        return null;
    }

    // ========================================
    // PUBLIC API
    // ========================================

    function init(config) {
        state.appState = config.appState;
        state.filterProvider = config.filterProvider;
        state.eventProvider = config.eventProvider;
    }

    /**
     * Fly to a location on the map and open its popup
     * @param {number} lat - Latitude
     * @param {number} lng - Longitude
     * @param {string|null} [eventIdToForce=null] - Event ID to force display
     */
    function flyToLocationAndOpenPopup(lat, lng, eventIdToForce = null) {
        if (state.eventProvider && state.eventProvider.setForceDisplayEventId) {
            state.eventProvider.setForceDisplayEventId(eventIdToForce);
        }

        const locationKey = `${lat},${lng}`;

        // Register a popup callback for this location (in case it's filtered out)
        MapManager.registerPopupCallback(locationKey, createPopupContentCallback(locationKey));

        // Open the popup at the coordinates
        MapManager.openPopupAtCoordinates(locationKey, [lng, lat]);
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        init,
        displayEventsOnMap,
        refreshLabelsForViewport,
        invalidateLabels,
        updateOpenPopupContent,
        refreshOpenPopupContent,
        findOpenPopup,
        flyToLocationAndOpenPopup
    };
})();
