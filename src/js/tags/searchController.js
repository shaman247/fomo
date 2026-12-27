/**
 * SearchController Module
 *
 * Handles the search input UI functionality including:
 * - Debounced search input handling
 * - Special search term detection (debug, noto)
 * - Mobile sheet auto-open on typing, in front of any open venue and clear of the keyboard
 * - Telling screen readers what a search came to, once typing stops
 * - Search input event management
 *
 * Note: This is distinct from SearchManager which handles the search algorithm/scoring.
 * SearchController = UI/input handling, SearchManager = data querying/scoring logic.
 *
 * @module SearchController
 */
const SearchController = (() => {
    /** Without typing for this long, a search is what the reader meant. */
    const SETTLED_MS = 1500;

    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     */
    const state = {
        searchTimer: null,
        searchVersion: 0,
        settledTimer: null,
        screenKeyboard: null,   // media query: whether the keyboard is one on the screen
        // DOM elements
        searchInputDOM: null,
        announcementDOM: null,

        // Callbacks
        onSpecialSearchTerm: null,
        performSearchCallback: null,
        summarizeSearch: null
    };

    // ========================================
    // SEARCH HANDLING
    // ========================================

    /**
     * Handles keydown events in the search input
     * @param {KeyboardEvent} e - Keyboard event
     */
    function handleSearchKeydown(e) {
        if (e.key === 'Escape') {
            clearSearch({ keepFocus: true });
        } else if (e.key === 'Enter' && Utils.isMobileLayout()) {
            // The results are there already: the keyboard goes, and the map comes back above them
            state.searchInputDOM.blur();
            Sheet.lowerAfterTyping();
        }
    }

    /**
     * Clears the search input and results
     * @param {Object} [options]
     * @param {boolean} [options.keepFocus] - Stay in the box (Escape); otherwise a phone's keyboard closes
     */
    function clearSearch({ keepFocus = false } = {}) {
        if (state.searchInputDOM) {
            state.searchInputDOM.value = '';
        }
        showResults(false);
        scheduleSearch('');
        announceResults();
        if (state.searchInputDOM && !keepFocus) {
            state.searchInputDOM.blur();
        }
    }

    /**
     * Mobile: while there is a term, the results take the sheet, opening it and
     * covering any venue it shows; without one, that venue comes back.
     */
    function showResults(on) {
        if (typeof Sheet === 'undefined' || !Utils.isMobileLayout()) return;
        Sheet.showResultsOverDetail(on);
        if (!on) return;
        if (state.screenKeyboard?.matches) Sheet.raiseForTyping();
        else if (Sheet.getCurrentSnap() < Sheet.SNAP_PEEK) Sheet.open();
    }

    function scheduleSearch(term) {
        clearTimeout(state.searchTimer);
        const version = ++state.searchVersion;
        const run = () => {
            if (version === state.searchVersion) state.performSearchCallback?.(term);
        };
        if (term) {
            state.searchTimer = setTimeout(run, Constants.TIME.SEARCH_DEBOUNCE_MS);
        } else {
            // The cleared input paints before the map/list reset. Versioning
            // cancels both a pending typed query and a superseded clear.
            requestAnimationFrame(() => { state.searchTimer = setTimeout(run, 0); });
        }
    }

    /**
     * Announces the results once they have settled, not with every letter.
     * @param {boolean} [isTyped] - Count it when there are none
     */
    function announceResults(isTyped = false) {
        clearTimeout(state.settledTimer);
        state.settledTimer = setTimeout(() => {
            const { text, isEmpty } = state.summarizeSearch?.() || { text: '', isEmpty: false };
            if (state.announcementDOM) state.announcementDOM.textContent = text;
            if (isTyped && isEmpty && state.searchInputDOM.value.trim().length > 1 && typeof Analytics !== 'undefined') {
                Analytics.count('search_empty');
            }
        }, SETTLED_MS);
    }

    /** Announces how many events a filter change left, or what it did to the open search. */
    function announceFilterResult(countText) {
        if (state.searchInputDOM?.value.trim()) return announceResults();
        clearTimeout(state.settledTimer);
        state.settledTimer = setTimeout(() => {
            if (state.announcementDOM) state.announcementDOM.textContent = countText;
        }, SETTLED_MS);
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Initializes the SearchController module
     * @param {Object} config - Configuration object
     * @param {Function} [config.onSpecialSearchTerm] - Callback for special search terms (debug, noto)
     * @param {Function} config.performSearchCallback - Callback to perform search
     * @param {Function} [config.summarizeSearch] - () => { text, isEmpty } of the last search
     */
    function init(config) {
        state.onSpecialSearchTerm = config.onSpecialSearchTerm || null;
        state.performSearchCallback = config.performSearchCallback;
        state.summarizeSearch = config.summarizeSearch || null;

        state.searchInputDOM = document.getElementById('omni-search-input');

        if (!state.searchInputDOM) {
            console.warn("SearchController: searchInputDOM not found.");
            return;
        }

        // Screen readers only follow a live region that was there before its text
        state.announcementDOM = document.createElement('div');
        state.announcementDOM.className = 'visually-hidden';
        state.announcementDOM.setAttribute('role', 'status');
        document.body.appendChild(state.announcementDOM);

        // Fingers type on the screen, and that keyboard covers the lower half of it
        state.screenKeyboard = window.matchMedia?.('(pointer: coarse)');

        // The button in the box. It leaves the keyboard as it is, unless there is nothing to clear.
        const clearButton = document.getElementById('clear-search-btn');
        clearButton?.addEventListener('pointerdown', (e) => e.preventDefault());
        clearButton?.addEventListener('click', () => {
            const isTyping = document.activeElement === state.searchInputDOM && !!state.searchInputDOM.value;
            clearSearch({ keepFocus: isTyping });
            if (!isTyping) Sheet.lowerAfterTyping();
        });

        // Add keydown handler for Escape and Enter
        state.searchInputDOM.addEventListener('keydown', handleSearchKeydown);

        state.searchInputDOM.addEventListener('input', (e) => {
            const searchTerm = e.target.value.toLowerCase();

            // Handle special terms immediately (no debounce)
            if (state.onSpecialSearchTerm) {
                state.onSpecialSearchTerm(searchTerm);
            }

            // Debounce regular search
            scheduleSearch(searchTerm);

            // Right away, not after the debounce (renderFilters' auto-open)
            showResults(!!searchTerm);
            announceResults(true);
        });

        // Back to the box from a venue opened out of the results: show them again
        state.searchInputDOM.addEventListener('click', () => {
            if (state.searchInputDOM.value) showResults(true);
        });

        state.searchInputDOM.addEventListener('focus', (e) => {
            const searchTerm = e.target.value.toLowerCase();
            if (searchTerm && state.performSearchCallback) {
                state.performSearchCallback(searchTerm);
            }
        });
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        init,
        clearSearch,
        announceFilterResult,
        announceResults
    };
})();
