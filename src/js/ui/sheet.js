/**
 * Sheet Module
 *
 * The unified list / search-results sheet, shared by desktop and mobile. Both
 * host the same content — `#tags-wrapper` / `#results-container`, the render
 * target FilterPanelUI and ListView write into (event list when the search box
 * is empty, search sections when a term is active) — but dock differently:
 *
 *   Desktop (>768px): a panel that slides in from the LEFT edge. The number
 *   of events in the headline (#list-toggle) opens and closes it; clicking
 *   empty map space closes it too (MapManager's click handler calls
 *   dismissToMini()). The sheet always starts collapsed — its
 *   open state is not persisted across reloads. Marker popups stay as
 *   floating MapLibre popups.
 *
 *   Mobile (≤768px): a bottom sheet with a drag grip and snap points
 *   CLOSED ↔ PEEK (48vh) ↔ FULL (72vh). CLOSED is a mini strip, not fully
 *   hidden: a CSS min-height keeps the sheet's top edge (the grip) peeking
 *   at the bottom of the screen, so reopening is a tap or drag-up on the
 *   strip itself. The map is the point of the app, so the sheet is slow to cover
 *   it: a pull goes one stop at a time, to FULL only when the finger goes most of
 *   the way, and FULL leaves some of the map in view.
 *   The sheet also has a DETAIL mode: tapping a marker shows the location popup
 *   content inside the sheet (in `.sheet-detail`, swapped with the browse
 *   content). Beside the grip is then the way back to the list (.sheet-nav) and,
 *   for an event opened from it, to the events before and after it there; a
 *   horizontal swipe does the same. A venue's card is dragged by its head as by
 *   the grip. Typing a search puts the results in front of an open venue, and
 *   emptying the box brings the venue back (showResultsOverDetail). While it is
 *   typed on the screen the sheet is higher than FULL (raiseForTyping): the
 *   keyboard covers PEEK.
 *
 * This module owns only the open/snap/detail state — it does not render the
 * browse content. Whenever the browse content newly becomes visible (desktop
 * open, mobile snap up from closed, detail dismissed) it fires `onToggle(true)`
 * so FilterPanelUI re-renders; the list is skipped while hidden to avoid
 * rendering 200 cards off-screen on every map pan. When the sheet closes it
 * fires `onToggle(false)`.
 *
 * @module Sheet
 */
const Sheet = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    const STORAGE_KEY_OPEN = 'leftSheetOpen';   // legacy key — only cleared now, no longer written

    const SNAP_PEEK = 0.48;          // Content visible
    const SNAP_FULL = 0.72;          // Full content view, with some of the map above it
    const TYPING_HEIGHT = 0.85;      // Of which the keyboard covers half
    const RAISE_SHARE = 0.55;        // of the way from PEEK to FULL: a pull that ends below this goes back to PEEK
    const VELOCITY_THRESHOLD = 0.5;  // px/ms — a swipe up that opens the closed sheet
    const DISMISS_VELOCITY = 0.3;    // px/ms — threshold for swipe-to-close
    const MAX_VELOCITY_SAMPLES = 5;
    const DETAIL_SWIPE_THRESHOLD = 35; // px — minimum horizontal distance to dismiss detail
    const HEAD_DRAG_START = 8;       // px — vertical distance from which a card's head drags the sheet
    const CARD_HEAD = '.event-card-head, .venue-card-head';
    const PULL_START = 3;            // px — from here on it is clear where a finger on the list is going

    // ========================================
    // STATE
    // ========================================

    const state = {
        mapInstance: null,

        // DOM (static markup in index.html)
        sheet: null,        // #sheet
        dragArea: null,     // .sheet-drag-area (mobile grip)
        contentEl: null,    // .sheet-content (everything below the grip)
        navEl: null,        // .sheet-nav (mobile: back to the list, previous and next event)
        browseEl: null,     // #tags-wrapper
        listEl: null,       // #results-container, which scrolls in it
        detailEl: null,     // .sheet-detail
        toggleButton: null, // #list-toggle (desktop: the number of events in the headline)

        // Desktop open/collapsed state (persisted)
        desktopOpen: false,

        // Mobile snap state
        currentSnap: 0,
        isRaised: false,    // higher because of the keyboard, not because the reader put it there
        snapBeforeTyping: 0,

        // Detail mode (mobile)
        activeLocationKey: null,
        activeLngLat: null,
        resultsOverDetail: false, // search results shown in front of the open detail

        // Bumped each time the sheet opens from closed, so the list can tell a
        // fresh opening from a return to the place the reader left.
        openCount: 0,

        // Vertical drag gesture (grip)
        isDragging: false,
        dragStartY: 0,
        dragStartHeight: 0,
        dragMoved: false,
        velocitySamples: [],

        // Detail horizontal swipe gesture
        detailSwipeStartX: 0,
        detailSwipeStartY: 0,
        isHeadPressed: false, // the touch began on the card's head, which drags the sheet

        // Where a finger landed on a list that was at its top, until it is clear where it goes
        pullStart: null,

        getSteps: null,     // () => { previous, next }: opens the event before or after the open one in the list; null each where there is none
        getBrowseName: null, // () => what is behind a card: "List"
        onSnap: null,       // callback() — another height on a phone, so another part of the map is in view
        onToggle: null,     // callback(true, { opened }) — re-render content when browse becomes visible; callback(false) — closed
        initialized: false,
        wasDesktop: null,   // breakpoint tracking for resize transitions
    };

    // ========================================
    // HELPERS
    // ========================================

    function isDesktop() {
        return !Utils.isMobileLayout();
    }

    /** Whether the sheet surface is on screen at all (either platform). */
    function _isSheetShowing() {
        return isDesktop() ? state.desktopOpen : state.currentSnap > 0;
    }

    /** Whether the detail, not the browse content, is what the sheet displays. */
    function _isDetailShowing() {
        return state.activeLocationKey !== null && !state.resultsOverDetail;
    }

    /**
     * Take whatever a closed sheet hides out of the tab order: the whole panel
     * on desktop, the content under the grip strip on mobile.
     */
    function _syncInert() {
        const closed = !_isSheetShowing();
        state.sheet.inert = isDesktop() && closed;
        state.contentEl.inert = !isDesktop() && closed;
    }

    /**
     * Notify the content layer that the browse content newly became visible.
     * @param {boolean} opened - because the sheet opened, not because a venue closed
     */
    function _emitBrowseShown(opened) {
        if (typeof state.onToggle === 'function') state.onToggle(true, { opened });
    }

    /** The sheet closed: what counted the list goes back to counting the map. */
    function _emitClosed() {
        if (typeof state.onToggle === 'function') state.onToggle(false);
    }

    // ========================================
    // DESKTOP — open / collapse (click toggle)
    // ========================================

    function _applyOpenState() {
        state.sheet.classList.toggle('sheet-collapsed', !state.desktopOpen);
        state.toggleButton?.setAttribute('aria-expanded', String(state.desktopOpen));
        _syncInert();
    }

    /** What the list holds ("353 events"), on the desktop button and the closed mobile strip. */
    function setListLabel(text) {
        if (text === state.listLabel) return;
        state.listLabel = text;
        for (const [el, label] of [[state.toggleButton, state.toggleButton], [state.dragArea, state.dragArea?.querySelector('.sheet-handle-label')]]) {
            if (!label) continue;
            label.textContent = text;
            el.setAttribute('aria-label', `Event list: ${text}`);
        }
        _paintBrowseName();
    }

    /**
     * Measure the top filter band and set --top-bar-height, so the sheet
     * docks directly below it and never overlaps the logo / search / chips
     * (desktop).
     */
    function _measureTopOffset() {
        if (!isDesktop()) return;
        const panel = document.getElementById('filter-panel');
        if (!panel) return;
        const rect = panel.getBoundingClientRect();
        const height = Math.round(rect.bottom);
        document.documentElement.style.setProperty('--top-bar-height', height + 'px');
    }

    function _restore() {
        // The list view always starts collapsed — its open state is no longer
        // persisted. Clear any setting left over from when it was.
        state.desktopOpen = false;
        Utils.SafeStorage.removeItem(STORAGE_KEY_OPEN);
    }

    function _setDesktopOpen(v) {
        const next = !!v;
        const changed = next !== state.desktopOpen;
        state.desktopOpen = next;
        if (changed && next) state.openCount++;
        if (state.desktopOpen) _measureTopOffset();
        _applyOpenState();
        if (!changed) return;
        if (next) _emitBrowseShown(true); else _emitClosed();
    }

    // ========================================
    // MOBILE — snap / drag
    // ========================================

    function _showBrowse() {
        if (state.browseEl) state.browseEl.style.display = '';
        if (state.detailEl) state.detailEl.style.display = 'none';
        state.sheet?.classList.remove('is-detail');
    }

    function _showDetail() {
        if (state.browseEl) state.browseEl.style.display = 'none';
        if (state.detailEl) state.detailEl.style.display = 'block';
        state.sheet?.classList.add('is-detail');
    }

    /** At FULL it leaves the search box free, also in a window the keyboard has made low. */
    function _heightOf(snapRatio, isRaised) {
        const height = window.innerHeight * (isRaised ? TYPING_HEIGHT : snapRatio);
        if (snapRatio < SNAP_FULL) return height;
        const box = document.getElementById('omni-search-input')?.getBoundingClientRect();
        return box ? Math.min(height, window.innerHeight - box.bottom - 6) : height;
    }

    function _snapTo(snapRatio, { isRaised = false } = {}) {
        const prev = state.currentSnap;
        state.currentSnap = snapRatio;
        state.isRaised = isRaised;
        const h = _heightOf(snapRatio, isRaised);
        // Snap 0 leaves the CSS min-height floor in charge — the mini strip.
        state.sheet.style.height = `${h}px`;
        state.sheet.classList.toggle('open', snapRatio > 0);
        state.sheet.classList.toggle('full', snapRatio >= SNAP_FULL);
        if (state.dragArea) state.dragArea.setAttribute('aria-expanded', String(snapRatio > 0));
        _syncInert();
        if (prev <= 0 && snapRatio > 0) {
            state.openCount++;
            // Browse content newly visible → ask the content layer to render it.
            if (!_isDetailShowing()) _emitBrowseShown(true);
        }
        if (prev > 0 && snapRatio <= 0) _emitClosed();
        if (prev !== snapRatio) state.onSnap?.();
    }

    function _clearDetail() {
        const closedKey = state.activeLocationKey;
        const closedLngLat = state.activeLngLat;

        state.activeLocationKey = null;
        state.activeLngLat = null;
        state.resultsOverDetail = false;

        if (state.detailEl) state.detailEl.innerHTML = '';
        _showBrowse();

        // Browse content is stale/empty behind the detail layer — repopulate
        // if the sheet is still open (either platform).
        if (_isSheetShowing()) _emitBrowseShown(false);

        // Clear marker highlight
        if (typeof MapManager !== 'undefined') {
            MapManager.clearActiveState();
        }

        // Fire popupclose for state coordination
        if (state.mapInstance && closedKey) {
            state.mapInstance.fire('popupclose', {
                popup: null,
                locationKey: closedKey,
                lngLat: closedLngLat
            });
        }
    }

    /**
     * Closes the sheet, then clears detail if active. Close-first so
     * _clearDetail doesn't trigger a browse re-render that immediately
     * disappears off-screen.
     * animate=false snaps shut instantly (desktop resize, history restore).
     */
    function _clearAndClose(animate) {
        if (animate) {
            _snapTo(0);
        } else {
            state.sheet.classList.add('no-transition');
            _snapTo(0);
            state.sheet.offsetHeight; // force reflow so the transition skip applies
            state.sheet.classList.remove('no-transition');
        }
        if (state.activeLocationKey) _clearDetail();
    }

    // --- Vertical sheet drag (grip) ---

    function _onDragStart(e) {
        const touch = e.touches[0];
        state.isDragging = true;
        state.dragMoved = false;
        state.dragStartY = touch.clientY;
        state.dragStartHeight = _getCurrentHeight();
        state.velocitySamples = [{ time: Date.now(), y: touch.clientY }];
        state.sheet.classList.add('no-transition');
    }

    function _onDragMove(e) {
        if (!state.isDragging) return;

        const touch = e.touches[0];
        // Pulling down → prevent browser scroll, drag sheet
        if (touch.clientY > state.dragStartY) e.preventDefault();
        _dragTo(touch);
    }

    function _dragTo(touch) {
        const deltaY = touch.clientY - state.dragStartY;
        if (Math.abs(deltaY) > 2) state.dragMoved = true;

        const viewportHeight = window.innerHeight;
        let newHeight = state.dragStartHeight - deltaY;

        // Rubber-band above the next stop
        const maxH = Math.max(viewportHeight * (state.currentSnap > 0 ? SNAP_FULL : SNAP_PEEK), state.dragStartHeight);
        if (newHeight > maxH) {
            const overshoot = newHeight - maxH;
            newHeight = maxH + overshoot * 0.3;
        }

        newHeight = Math.max(0, newHeight);
        state.sheet.style.height = `${newHeight}px`;
        state.sheet.classList.toggle('open', newHeight > 0);

        // Record velocity sample
        state.velocitySamples.push({ time: Date.now(), y: touch.clientY });
        if (state.velocitySamples.length > MAX_VELOCITY_SAMPLES) {
            state.velocitySamples.shift();
        }
    }

    function _onDragEnd() {
        if (!state.isDragging) return;
        _cancelDrag();

        // A tap (no movement) is handled by the click handlers, not the drag.
        if (!state.dragMoved) {
            _snapTo(state.currentSnap);
            return;
        }

        const velocity = _calculateVelocity(); // positive = downward
        const currentHeight = _getCurrentHeight();
        const viewportHeight = window.innerHeight;
        const currentRatio = currentHeight / viewportHeight;

        // Fast downward swipe → close, or from the top to half height first
        if (velocity > DISMISS_VELOCITY) {
            const stopsHalfway = state.currentSnap >= SNAP_FULL && currentRatio > SNAP_PEEK;
            if (stopsHalfway) _snapTo(SNAP_PEEK);
            else _clearAndClose(true);
            HistoryManager.push();
            return;
        }

        // To FULL only by going there: a swipe up from PEEK is as often meant for the list's rows
        const isHigh = currentRatio >= SNAP_PEEK + (SNAP_FULL - SNAP_PEEK) * RAISE_SHARE;
        if (state.currentSnap > 0 && isHigh) _snapTo(SNAP_FULL);
        else if (currentRatio >= SNAP_PEEK / 2 || velocity < -VELOCITY_THRESHOLD) _snapTo(SNAP_PEEK);
        else _clearAndClose(true);
        HistoryManager.push();
    }

    // --- Pulling the list down by its rows ---

    function _onListTouchStart(e) {
        const canPull = !isDesktop() && !state.isDragging && e.touches.length === 1
            && state.currentSnap > 0 && state.listEl.scrollTop <= 0;
        const touch = e.touches[0];
        state.pullStart = canPull ? { x: touch.clientX, y: touch.clientY } : null;
        // A list drawn afresh takes the touched row away, and then its events pass by the list
        if (canPull) for (const type of ['touchend', 'touchcancel']) e.target.addEventListener(type, _onDragEnd, { once: true });
    }

    /** At its top the list has nothing more to scroll to: a finger going down takes the sheet along.
     *  Browsers do not give a touch back once they scroll with it, so this decides at once. */
    function _onListTouchMove(e) {
        if (state.pullStart) {
            const touch = e.touches[0];
            const dx = Math.abs(touch.clientX - state.pullStart.x), dy = touch.clientY - state.pullStart.y;
            if (Math.max(dx, Math.abs(dy)) < PULL_START) return;
            state.pullStart = null;
            if (dy > dx && e.cancelable && e.touches.length === 1) _onDragStart(e);
        }
        if (!state.isDragging) return;
        e.preventDefault();
        _dragTo(e.touches[0]);
    }

    function _onListTouchEnd() {
        state.pullStart = null;
        _onDragEnd();
    }

    // --- A card's way back, and on to the next one ---

    /** Also while a card is open: a search can be cleared above it. */
    function _paintBrowseName() {
        const name = state.navEl?.querySelector('.sheet-back span');
        if (name) name.textContent = state.getBrowseName?.() || 'List';
    }

    function _paintNav() {
        const steps = state.getSteps?.();
        for (const button of state.navEl?.querySelectorAll('.sheet-step') || []) {
            const isEnd = !steps?.[button.dataset.step];
            button.hidden = !steps;
            // Not `disabled`: the button would lose the focus at the end of the list
            button.setAttribute('aria-disabled', String(isEnd));
        }
        _paintBrowseName();
    }

    function _backToBrowse() {
        _clearDetail();
        HistoryManager.push();
    }

    /** Opens the event before or after this one in the list, at the height the sheet is at. */
    function _step(which) {
        const open = state.getSteps?.()?.[which];
        if (!open) return false;
        open();
        Motion.slideCard(state.detailEl.firstElementChild, which === 'next' ? 1 : -1);
        return true;
    }

    function _onNavClick(e) {
        const button = e.target.closest('button');
        if (!button) return;
        if (button.dataset.step) _step(button.dataset.step); else _backToBrowse();
    }

    // --- Detail horizontal swipe (to the next or previous event, or back to browse) ---

    function _onDetailSwipeStart(e) {
        if (!state.activeLocationKey) return;
        const touch = e.touches[0];
        state.detailSwipeStartX = touch.clientX;
        state.detailSwipeStartY = touch.clientY;
        state.isHeadPressed = e.touches.length === 1 && !!e.target.closest(CARD_HEAD);
    }

    /** Up or down on the card's head drags the sheet. The browser has no gesture of its own
     *  there (touch-action in popups.css), so nothing needs preventing. */
    function _onDetailMove(e) {
        if (!state.isHeadPressed) return;
        const touch = e.touches[0];
        if (!state.isDragging) {
            const dx = Math.abs(touch.clientX - state.detailSwipeStartX);
            const dy = Math.abs(touch.clientY - state.detailSwipeStartY);
            if (Math.max(dx, dy) < HEAD_DRAG_START) return;
            if (dx > dy) { state.isHeadPressed = false; return; } // a swipe
            _onDragStart(e);
        }
        _dragTo(touch);
    }

    function _onDetailSwipeEnd(e) {
        state.isHeadPressed = false;
        if (state.isDragging) { _onDragEnd(); return; }
        if (!state.activeLocationKey) return;
        const touch = e.changedTouches?.[0];
        if (!touch) return;

        const across = touch.clientX - state.detailSwipeStartX;
        const dx = Math.abs(across);
        const dy = Math.abs(touch.clientY - state.detailSwipeStartY);

        // Must be primarily horizontal and past threshold
        if (dx < DETAIL_SWIPE_THRESHOLD || dx <= dy * 1.5) return;
        const isNext = across < 0;
        if (_step(isNext ? 'next' : 'previous')) return;
        // Before the first event is the list. After the last there is nothing.
        if (!isNext || !state.getSteps?.()) _backToBrowse();
    }

    // --- Taps ---

    /** Grip tap: opens the closed (mini-strip) sheet to PEEK, otherwise steps
     *  it down FULL → PEEK → closed. (After a real drag the browser doesn't
     *  fire click — touchmove preventDefaults.) */
    function _onGripTap() {
        if (state.currentSnap <= 0) {
            _snapTo(SNAP_PEEK);
        } else if (state.currentSnap >= SNAP_FULL) {
            _snapTo(SNAP_PEEK);
        } else {
            _clearAndClose(true);
        }
        HistoryManager.push();
    }

    /** Keyboard equivalents: the grip acts as a button, and Escape inside the
     *  sheet steps back out of it (venue → list → closed). */
    function _onGripKeydown(e) {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        _onGripTap();
    }

    function _onSheetKeydown(e) {
        // A desktop popup in front of the list takes the key first (MapManager).
        if (e.key !== 'Escape' || e.defaultPrevented || !_isSheetShowing()) return;
        e.preventDefault();
        if (_isDetailShowing()) {
            _clearDetail();
            HistoryManager.push();
        } else {
            dismissToMini();
            (isDesktop() ? state.toggleButton : state.dragArea)?.focus();
        }
    }

    // --- Shared drag helpers ---

    function _cancelDrag() {
        state.isDragging = false;
        state.sheet.classList.remove('no-transition');
    }

    function _calculateVelocity() {
        const s = state.velocitySamples;
        if (s.length < 2) return 0;
        const dt = s[s.length - 1].time - s[0].time;
        if (dt === 0) return 0;
        return (s[s.length - 1].y - s[0].y) / dt; // px/ms, positive = down
    }

    function _getCurrentHeight() {
        const h = parseFloat(state.sheet.style.height);
        if (!isNaN(h) && h > 0) return h;
        // Closed: the CSS min-height keeps the mini grip strip rendered —
        // measure it so a drag starting from the strip tracks the finger
        // without an initial jump.
        return state.sheet.offsetHeight || window.innerHeight * state.currentSnap;
    }

    // ========================================
    // RESIZE
    // ========================================

    function _onResize() {
        const desktop = isDesktop();
        if (desktop !== state.wasDesktop) {
            state.wasDesktop = desktop;
            if (desktop) {
                // Crossed to desktop: drop all mobile state (inline height would
                // squash the left-docked panel), re-apply the persisted state.
                if (state.activeLocationKey) _clearDetail();
                state.currentSnap = 0;
                state.sheet.style.height = '';
                state.sheet.classList.remove('open', 'full');
                _applyOpenState();
                _measureTopOffset();
            } else {
                // Crossed to mobile: start closed (mini strip).
                state.sheet.classList.remove('sheet-collapsed');
                state.sheet.classList.add('no-transition');
                _snapTo(0);
                state.sheet.offsetHeight;
                state.sheet.classList.remove('no-transition');
            }
            return;
        }
        if (desktop) {
            _measureTopOffset();
        } else if (state.currentSnap > 0) {
            _snapTo(state.currentSnap, { isRaised: state.isRaised }); // recompute px height for the new viewport
        }
    }

    // ========================================
    // PUBLIC API
    // ========================================

    function open() {
        if (isDesktop()) {
            _setDesktopOpen(true);
        } else if (state.currentSnap < SNAP_PEEK) {
            _snapTo(SNAP_PEEK);
        }
    }

    function close() {
        if (isDesktop()) {
            // Collapse first so _clearDetail skips the off-screen browse render
            _setDesktopOpen(false);
            if (state.activeLocationKey) _clearDetail();
        } else {
            _clearAndClose(false);
        }
    }

    function dismissToMini() {
        if (isDesktop()) {
            _setDesktopOpen(false);
            if (state.activeLocationKey) _clearDetail();
        } else {
            _clearAndClose(true);
        }
    }

    /**
     * Exits detail mode back to the browse list, keeping the sheet open.
     * History restores use this; a no-op when no detail is active.
     */
    function closeDetail() {
        if (state.activeLocationKey) _clearDetail();
    }

    function isOpen() {
        return isDesktop() ? state.desktopOpen : state.currentSnap > 0;
    }

    /** Whether the browse content (#results-container) is actually on screen —
     *  the gate for rendering the list view. */
    function isBrowseVisible() {
        return _isSheetShowing() && !_isDetailShowing();
    }

    /** While a search is typed on the screen, the results need the room above the keyboard. */
    function raiseForTyping() {
        if (isDesktop() || state.isRaised) return;
        state.snapBeforeTyping = state.currentSnap;
        _snapTo(SNAP_FULL, { isRaised: true });
    }

    /** Back to where the map is in view, or to where the reader had the sheet. */
    function lowerAfterTyping() {
        if (state.isRaised) _snapTo(Math.max(state.snapBeforeTyping, SNAP_PEEK));
    }

    /** A finger on the results or the grip is done typing, as in the phone's own apps. */
    function _putKeyboardAway() {
        const field = document.activeElement;
        if (field?.matches('#omni-search-input')) field.blur();
    }

    function isDetailMode() {
        return state.activeLocationKey !== null;
    }

    /**
     * Shows the search results in front of an open venue (mobile), or brings
     * the venue back. The venue stays open meanwhile: its marker stays selected
     * and its content keeps refreshing. A no-op when no venue is open.
     */
    function showResultsOverDetail(on) {
        if (!state.activeLocationKey || state.resultsOverDetail === on) return;
        state.resultsOverDetail = on;
        if (on) _showBrowse(); else _showDetail();
    }

    function snapTo(snap) {
        if (isDesktop()) {
            _setDesktopOpen(snap > 0);
        } else {
            _snapTo(Math.min(snap, SNAP_FULL)); // history entries may be from when it went higher
        }
    }

    const _eventOf = element => element?.querySelector?.('[data-event-id]')?.dataset.eventId;

    /**
     * Shows a location's popup content inside the mobile sheet.
     */
    function openDetail(locationKey, lngLat, contentElement) {
        // Already showing this location, and the same event there
        if (state.activeLocationKey === locationKey && _isSheetShowing() && _isDetailShowing()
            && _eventOf(contentElement) === _eventOf(state.detailEl)) return;

        state.activeLocationKey = locationKey;
        state.activeLngLat = lngLat;
        state.resultsOverDetail = false;

        // Set detail content
        state.detailEl.innerHTML = '';
        state.detailEl.appendChild(contentElement);
        state.detailEl.scrollTop = 0;
        _showDetail();

        // Open the mobile sheet if closed, and show the marker of a search result.
        if (state.currentSnap < SNAP_PEEK || state.isRaised) {
            _snapTo(SNAP_PEEK);
        }

        // Fire popupopen for state coordination
        if (state.mapInstance) {
            state.mapInstance.fire('popupopen', {
                popup: null,
                locationKey,
                lngLat
            });
        }
        _paintNav(); // now the list knows whether the event is one of its own
    }

    function updateContent(contentElement) {
        if (!state.activeLocationKey) return;
        // A drag ends with the head it began on
        if (state.isHeadPressed && state.isDragging) { _cancelDrag(); _snapTo(state.currentSnap); }
        state.detailEl.innerHTML = '';
        state.detailEl.appendChild(contentElement);
        state.detailEl.scrollTop = 0;
    }

    function setMap(mapInstance) {
        state.mapInstance = mapInstance;
    }

    /**
     * @param {Object} config
     * @param {Function} [config.onToggle] - called with `true` whenever the
     *   browse content newly becomes visible (open / snap up / detail dismissed),
     *   and `{ opened }`: whether the sheet itself has just opened
     * @param {Function} [config.onSnap] - called when the sheet on a phone goes to another
     *   height, before it has arrived there
     * @param {Function} [config.getSteps] - () => `{ previous, next }`, which open the events
     *   around the open one in the list (each may be null), or null when it is not from there
     * @param {Function} [config.getBrowseName] - () => what the button back from a card says
     */
    function init(config = {}) {
        if (state.initialized) return;
        state.sheet = document.getElementById('sheet');
        if (!state.sheet) return;
        state.dragArea = state.sheet.querySelector('.sheet-drag-area');
        state.navEl = state.sheet.querySelector('.sheet-nav');
        state.contentEl = state.sheet.querySelector('.sheet-content');
        state.browseEl = document.getElementById('tags-wrapper');
        state.listEl = document.getElementById('results-container');
        state.detailEl = state.sheet.querySelector('.sheet-detail');
        state.toggleButton = document.getElementById('list-toggle');
        state.onToggle = config.onToggle || null;
        state.onSnap = config.onSnap || null;
        state.getSteps = config.getSteps || null;
        state.getBrowseName = config.getBrowseName || null;
        state.wasDesktop = isDesktop();

        // Desktop state (persisted)
        _restore();
        _measureTopOffset();
        _applyOpenState();

        state.toggleButton?.addEventListener('click', () => {
            if (state.desktopOpen) dismissToMini(); else _setDesktopOpen(true);
        });
        state.sheet.addEventListener('keydown', _onSheetKeydown);
        state.toggleButton?.addEventListener('keydown', _onSheetKeydown); // the focus stays on it when it opens the list

        // Mobile grip — drag + tap. Touch events follow the touchstart target,
        // so move/end fire even when the finger leaves the grip. The buttons beside
        // it drag the sheet, too.
        for (const el of [state.dragArea, state.navEl]) {
            el?.addEventListener('touchstart', _onDragStart, { passive: true });
            el?.addEventListener('touchmove', _onDragMove, { passive: false });
            el?.addEventListener('touchend', _onDragEnd, { passive: true });
            el?.addEventListener('touchcancel', _onDragEnd, { passive: true });
        }
        state.navEl?.addEventListener('click', _onNavClick);
        if (state.dragArea) {
            state.dragArea.addEventListener('click', _onGripTap);
            state.dragArea.addEventListener('keydown', _onGripKeydown);
            state.dragArea.tabIndex = 0;
            state.dragArea.setAttribute('aria-expanded', 'false');
        }

        // The list, pulled down by its rows. Not passive: it has to keep the browser from scrolling.
        if (state.browseEl && state.listEl) {
            state.browseEl.addEventListener('touchstart', _onListTouchStart, { passive: true });
            state.browseEl.addEventListener('touchmove', _onListTouchMove, { passive: false });
            state.browseEl.addEventListener('touchend', _onListTouchEnd, { passive: true });
            state.browseEl.addEventListener('touchcancel', _onListTouchEnd, { passive: true });
        }

        // Detail content — horizontal swipe to the next event or back
        if (state.detailEl) {
            state.detailEl.addEventListener('touchstart', _onDetailSwipeStart, { passive: true });
            state.detailEl.addEventListener('touchmove', _onDetailMove, { passive: true });
            state.detailEl.addEventListener('touchend', _onDetailSwipeEnd, { passive: true });
            state.detailEl.addEventListener('touchcancel', _onDetailSwipeEnd, { passive: true });
        }
        state.sheet.addEventListener('touchmove', _putKeyboardAway, { passive: true });

        window.addEventListener('resize', _onResize);

        state.initialized = true;
    }

    return {
        init,
        setMap,
        open,
        close,
        closeDetail,
        dismissToMini,
        isOpen,
        isBrowseVisible,
        isDetailMode,
        showResultsOverDetail,
        raiseForTyping,
        lowerAfterTyping,
        openDetail,
        updateContent,
        snapTo,
        setListLabel,
        getCurrentSnap: () => (isDesktop() ? 0 : state.currentSnap),
        getCurrentLocationKey: () => state.activeLocationKey,
        getOpenCount: () => state.openCount,
        measureTopOffset: _measureTopOffset,
        SNAP_PEEK,
    };
})();
