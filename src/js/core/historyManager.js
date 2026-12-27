/**
 * HistoryManager — browser history (pushState/popstate) for back/forward navigation
 *
 * Pushes a full state snapshot on every discrete user action (marker click,
 * tag toggle, date change, sheet snap). Continuous changes (map pan, search
 * typing) don't push — their values are captured in the next discrete push.
 *
 * @module HistoryManager
 */
const HistoryManager = (() => {
    const state = {
        map: null,
        callbacks: null,
        isRestoringState: false,
        lastPushedState: null,
        initialized: false
    };

    // ========================================
    // CAPTURE
    // ========================================

    function _captureState() {
        const map = state.map;
        if (!map) return null;

        const center = map.getCenter();
        const cb = state.callbacks;

        // Tags: only store non-unselected
        const tags = Object.fromEntries(
            Object.entries(cb.getTagStates()).filter(([, s]) => s !== 'unselected')
        );

        // Dates: convert to local YYYY-MM-DD strings (toISOString would shift
        // to the next day in any timezone west of UTC for evening captures)
        const rawDates = cb.getSelectedDates();
        const dates = rawDates.map(d => d instanceof Date ? URLParams.formatDate(d) : '');

        // Sheet (mobile only — desktop open state persists via localStorage,
        // and back/forward shouldn't toggle a docked panel)
        let sheet = { mode: 'closed', snap: 0 };
        if (Sheet.isDetailMode()) {
            sheet = { mode: 'detail', snap: Sheet.getCurrentSnap() };
        } else if (Utils.isMobileLayout() && Sheet.isOpen()) {
            sheet = { mode: 'browse', snap: Sheet.getCurrentSnap() };
        }

        return {
            lat: center.lat,
            lng: center.lng,
            zoom: map.getZoom(),
            selectedLocationKey: cb.getSelectedLocationKey(),
            tags,
            structuredQuery: cb.getQuery?.() ?? null,
            saved: cb.getSaved?.() ?? false,
            interests: cb.getInterests?.() ?? null,
            formats: cb.getFormats?.() ?? null,
            neighborhoods: cb.getNeighborhoods?.() ?? null,
            times: cb.getTimes?.() ?? null,
            dates,
            searchTerm: cb.getSearchTerm(),
            sheet
        };
    }

    // ========================================
    // COMPARISON
    // ========================================

    function _statesAreEqual(a, b) {
        if (!a || !b) return false;

        if (JSON.stringify(a.structuredQuery ?? null) !== JSON.stringify(b.structuredQuery ?? null)) return false;

        if (Boolean(a.saved) !== Boolean(b.saved)) return false;

        // Map position (with tolerance)
        if (Math.abs(a.lat - b.lat) > 0.00001) return false;
        if (Math.abs(a.lng - b.lng) > 0.00001) return false;
        if (Math.abs(a.zoom - b.zoom) > 0.1) return false;

        // Marker
        if (a.selectedLocationKey !== b.selectedLocationKey) return false;

        // Tags
        const aKeys = Object.keys(a.tags);
        const bKeys = Object.keys(b.tags);
        if (aKeys.length !== bKeys.length) return false;
        for (const key of aKeys) {
            if (a.tags[key] !== b.tags[key]) return false;
        }

        if (JSON.stringify(a.interests ?? null) !== JSON.stringify(b.interests ?? null)) return false;
        if (JSON.stringify(a.formats ?? null) !== JSON.stringify(b.formats ?? null)) return false;
        if (JSON.stringify(a.neighborhoods ?? null) !== JSON.stringify(b.neighborhoods ?? null)) return false;
        if (JSON.stringify(a.times ?? null) !== JSON.stringify(b.times ?? null)) return false;

        // Dates
        if (a.dates.length !== b.dates.length) return false;
        for (let i = 0; i < a.dates.length; i++) {
            if (a.dates[i] !== b.dates[i]) return false;
        }

        // Search
        if (a.searchTerm !== b.searchTerm) return false;

        // Sheet (read the legacy `bottomSheet` key from pre-rename entries;
        // its extra `tab` field is ignored)
        const as = a.sheet || a.bottomSheet || {};
        const bs = b.sheet || b.bottomSheet || {};
        if (as.mode !== bs.mode) return false;
        if (as.snap !== bs.snap) return false;

        return true;
    }

    // ========================================
    // PUSH
    // ========================================

    function push() {
        if (state.isRestoringState || !state.initialized) return;

        const newState = _captureState();
        if (!newState) return;
        if (_statesAreEqual(state.lastPushedState, newState)) return;

        state.lastPushedState = newState;
        window.history.pushState(newState, '', state.callbacks.getQueryUrl?.() || location.href);
    }

    // ========================================
    // RESTORE
    // ========================================

    function _closeCurrentPopup() {
        const popup = MapManager.getCurrentPopup();
        if (popup) {
            popup.remove();
        } else if (Sheet.isDetailMode()) {
            Sheet.close();
        }
    }

    function _restoreState(historyState) {
        if (!historyState || !state.map) return;

        state.isRestoringState = true;
        const cb = state.callbacks;
        cb.restoreQuery?.(historyState.structuredQuery ?? null);

        // 1. Map position
        state.map.jumpTo({
            center: [historyState.lng, historyState.lat],
            zoom: historyState.zoom
        });

        // 2. Tags — diff and apply changes (silent; UI rebuild deferred)
        const currentTags = cb.getTagStates();
        const savedTags = Object.fromEntries(Object.entries(historyState.tags || {}).map(([tag, value]) => [cb.canonicalTag?.(tag) || tag, value]));
        let tagsChanged = false;

        for (const [tag, tagState] of Object.entries(currentTags)) {
            if (tagState !== 'unselected' && !savedTags[tag]) {
                FilterPanelUI.setTagState(tag, 'unselected');
                tagsChanged = true;
            }
        }
        for (const [tag, tagState] of Object.entries(savedTags)) {
            if (currentTags[tag] !== tagState) {
                FilterPanelUI.setTagState(tag, tagState);
                tagsChanged = true;
            }
        }

        // 3. Dates — set picker, then rebuild the date-filtered event list.
        //    setDates does not render, so we call updateFilteredEventList explicitly.
        let datesChanged = JSON.stringify(cb.getFormats?.() ?? null) !== JSON.stringify(historyState.formats ?? null);
        if (datesChanged) cb.setFormats?.(historyState.formats ?? null);
        if (cb.setSaved?.(Boolean(historyState.saved))) datesChanged = true;
        if (JSON.stringify(cb.getInterests?.() ?? null) !== JSON.stringify(historyState.interests ?? null)) {
            cb.setInterests?.(historyState.interests ?? null);
            datesChanged = true;
        }
        if (JSON.stringify(cb.getNeighborhoods?.() ?? null) !== JSON.stringify(historyState.neighborhoods ?? null)) {
            cb.setNeighborhoods?.(historyState.neighborhoods ?? null);
            datesChanged = true;
        }
        const savedDates = historyState.dates || [];
        if (savedDates.length >= 2) {
            const saved = savedDates.slice(0, 2);
            const current = cb.getSelectedDates().map(date => URLParams.formatDate(date));
            if (saved.some((date, i) => date !== current[i])) {
                const parsed = saved.map(s => URLParams.parseDate(s).date);
                if (parsed.every(Boolean)) {
                    cb.setDates(parsed);
                    datesChanged = true;
                }
            }
        }

        // After the dates, which bring times of their own. Entries from before the
        // time filter have none.
        const { times } = historyState;
        if (times !== undefined && JSON.stringify(cb.getTimes?.() ?? null) !== JSON.stringify(times)) {
            cb.setTimes?.(times);
            datesChanged = true;
        }

        // 4. Rebuild UI if tags or dates changed. updateFilteredEventList ends in
        //    the same render as onFilterChange, so only one of them runs.
        if (tagsChanged) FilterPanelUI.updateAllTagVisuals();
        if (datesChanged) cb.updateFilteredEventList();
        else if (tagsChanged) cb.onFilterChange();

        // 5. Search
        const savedSearch = historyState.searchTerm || '';
        if (cb.getSearchTerm() !== savedSearch) {
            cb.performSearch(savedSearch);
        }

        // 6. Marker — open or close
        const currentKey = cb.getSelectedLocationKey();
        if (historyState.selectedLocationKey) {
            if (currentKey !== historyState.selectedLocationKey) {
                if (currentKey) _closeCurrentPopup();
                const ll = Utils.parseLocationKey(historyState.selectedLocationKey);
                if (ll) MarkerController.flyToLocationAndOpenPopup(ll.lat, ll.lng, null);
            }
        } else if (currentKey) {
            _closeCurrentPopup();
        }

        // 7. Sheet (mobile; legacy entries stored it under `bottomSheet`)
        const isMobile = Utils.isMobileLayout();
        if (isMobile) {
            const s = historyState.sheet || historyState.bottomSheet || { mode: 'closed', snap: 0 };

            if (!historyState.selectedLocationKey) {
                if (s.mode === 'browse' && s.snap > 0) {
                    if (Sheet.isDetailMode()) Sheet.close();
                    Sheet.snapTo(s.snap);
                } else {
                    Sheet.close();
                }
            }
        }

        // 8. Update tracking and clear flag after all sync handlers have fired
        state.lastPushedState = historyState;
        requestAnimationFrame(() => {
            state.isRestoringState = false;
        });
    }

    // ========================================
    // INIT
    // ========================================

    function init(map, callbacks) {
        if (state.initialized) return;

        state.map = map;
        state.callbacks = callbacks;
        state.initialized = true;

        // Listen for back/forward
        window.addEventListener('popstate', (e) => {
            _restoreState(e.state);
        });

        // Set initial history entry
        const initialState = _captureState();
        if (initialState) {
            state.lastPushedState = initialState;
            window.history.replaceState(initialState, '');
        }
    }

    // ========================================
    // PUBLIC API
    // ========================================

    function replace() {
        if (!state.initialized) return;
        const current = _captureState();
        if (current) {
            state.lastPushedState = current;
            window.history.replaceState(current, '', state.callbacks.getQueryUrl?.() || location.href);
        }
    }

    function isRestoring() {
        return state.isRestoringState;
    }

    return {
        init,
        push,
        replace,
        isRestoring
    };
})();
