/**
 * SectionRenderer Module
 *
 * Handles rendering of search result sections.
 * Manages section display, section ordering, and scroll position preservation.
 *
 * Features:
 * - Render search result sections (locations, events, tags)
 * - Section toggle and reordering support
 *
 * @module SectionRenderer
 */
const SectionRenderer = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    /**
     * Metadata for each result section type
     */
    const SECTION_METADATA = {
        locations: {
            title: 'Places',
        },
        events: {
            title: 'Events',
        },
        tags: {
            title: 'Tags',
        },
        organizers: {
            title: 'Organizers',
        }
    };

    // Results shown per section at first, and how many more its button adds
    const SECTION_ITEM_LIMIT = 10;
    const SECTION_ITEM_STEP = 50;

    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     * Note: sectionOrder is set via init() from FilterPanelUI
     */
    const state = {
        // DOM elements
        resultsContainerDOM: null,

        // Section state - set via init() based on device type
        sectionOrder: [],

        // Search state
        debugMode: false,
        lastSearchResults: [],
        lastSearchTerm: '',
        limits: new Map(), // section -> how many of its results are shown, for this search

        // Callbacks
        createSearchResultButton: null,
        describeResult: null,
        onSectionReorder: null,
        onAfterRender: null,

    };

    // ========================================
    // UTILITY FUNCTIONS
    // ========================================

    /**
     * Determines if the current window is small (mobile-like)
     * @returns {boolean} True if window width is at or below the mobile breakpoint
     */
    function isSmallWindow() {
        return Utils.isMobileLayout();
    }

    // ========================================
    // SECTION RENDERING
    // ========================================

    /**
     * Creates the section heading, styled as a chip in the same row as the results
     * @param {string} sectionTitle - Section title
     * @param {string} sectionKey - Section identifier
     * @returns {HTMLElement} Section header element
     */
    function createSectionHeader(sectionTitle, sectionKey) {
        const header = document.createElement('h3');
        header.id = `results-heading-${sectionKey}`;
        header.className = 'tag-button section-heading';
        const label = document.createElement('span');
        label.className = 'section-label';
        label.textContent = sectionTitle;
        header.appendChild(label);

        // Right-click to dismiss section (move to bottom)
        header.addEventListener('contextmenu', (e) => {
            e.preventDefault();
            e.stopPropagation();

            const currentIndex = state.sectionOrder.indexOf(sectionKey);
            if (currentIndex === -1) return;

            state.sectionOrder.splice(currentIndex, 1);
            state.sectionOrder.push(sectionKey);

            // Notify parent of reorder
            if (state.onSectionReorder) {
                state.onSectionReorder(state.sectionOrder);
            }

            renderFilters(state.lastSearchResults.groupedResults, state.lastSearchResults.hiddenResults, state.lastSearchTerm, state.debugMode);
        });

        return header;
    }

    /** The items that share a key with another one, grouped. */
    function sharedBy(items, keyOf) {
        const groups = new Map();
        for (const item of items) {
            const key = keyOf(item);
            if (groups.has(key)) groups.get(key).push(item); else groups.set(key, [item]);
        }
        return [...groups.values()].filter(group => group.length > 1);
    }

    /**
     * What to add to results that would otherwise read the same: the venue, or
     * the next time and the venue when two share it.
     * @returns {Map<Object, string>} Search result -> text
     */
    function distinguishingDetails(items) {
        const details = new Map();
        if (!state.describeResult) return details;
        for (const namesakes of sharedBy(items, result => result.displayName || result.ref)) {
            const described = namesakes.map(result => ({ result, ...state.describeResult(result) }));
            for (const { result, venue } of described) if (venue) details.set(result, venue);
            for (const group of sharedBy(described, item => item.venue || '')) {
                for (const { result, venue, time } of group) {
                    const text = [time, venue].filter(Boolean).join(' · ');
                    if (text) details.set(result, text);
                }
            }
        }
        return details;
    }

    /**
     * The half of a tag's name that its chip leaves out, written as in the Tags
     * filter: Comedy / Film is "Comedy (Film)". Of two that still read the same,
     * the one that is a type of venue says so.
     * @returns {Map<Object, string>} Search result -> text
     */
    function tagDetails(items) {
        const halves = new Map(items.map(result => [result, result.ref.split(' / ').slice(1)]));
        for (const namesakes of sharedBy(items, result => [Utils.getTagDisplayName(result.ref), ...halves.get(result)].join(' / '))) {
            for (const result of namesakes) if (result.ref.startsWith('venue:')) halves.get(result).push('Venue');
        }
        return new Map([...halves].filter(([, half]) => half.length).map(([result, half]) => [result, `(${half.join(', ')})`]));
    }

    /**
     * Renders a single result section
     * @param {Array} results - Visible results
     * @param {Array} hiddenItems - Hidden results
     * @param {string} sectionTitle - Section title
     * @param {string} sectionKey - Section identifier
     */
    function renderSection(results, hiddenItems, sectionTitle, sectionKey) {
        const hasHiddenItems = hiddenItems && hiddenItems.length > 0;

        // Skip section if there are no results
        if (results.length === 0 && !hasHiddenItems) return;

        // Create section wrapper
        const sectionWrapper = document.createElement('div');
        sectionWrapper.className = 'search-results-section';
        sectionWrapper.dataset.sectionKey = sectionKey;

        // Create section header
        const header = createSectionHeader(sectionTitle, sectionKey);
        sectionWrapper.setAttribute('role', 'group');
        sectionWrapper.setAttribute('aria-labelledby', header.id);

        // The first results (visible, then hidden), and a button for the others
        const allItems = [...results, ...(hiddenItems || [])];
        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'search-results-more';
        function show(limit) {
            const items = allItems.slice(0, limit);
            const details = sectionKey === 'tags' ? tagDetails(items) : distinguishingDetails(items);
            const buttons = items.map(result => state.createSearchResultButton(result, details.get(result)));
            const left = allItems.length - items.length;
            more.textContent = `Show ${Math.min(left, SECTION_ITEM_STEP)} more of ${allItems.length.toLocaleString('en-US')}`;
            more.setAttribute('aria-label', `${more.textContent} ${sectionTitle.toLowerCase()}`);
            sectionWrapper.replaceChildren(header, ...buttons, ...(left ? [more] : []));
            return buttons;
        }
        more.addEventListener('click', () => {
            const shown = state.limits.get(sectionKey) || SECTION_ITEM_LIMIT;
            state.limits.set(sectionKey, shown + SECTION_ITEM_STEP);
            show(shown + SECTION_ITEM_STEP)[shown]?.focus({ preventScroll: true });
        });
        show(state.limits.get(sectionKey) || SECTION_ITEM_LIMIT);

        state.resultsContainerDOM.appendChild(sectionWrapper);
    }

    /**
     * Main render function for the filter UI
     * @param {Object} groupedResults - Grouped search results by type
     * @param {Object} hiddenResults - Hidden results by type
     * @param {string} searchTerm - Current search term
     */
    function renderFilters(groupedResults = {}, hiddenResults = {}, searchTerm = '', debugMode = false) {
        const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
        if (FP) FP.mark('fp:sections:start');

        state.debugMode = debugMode;
        state.lastSearchResults = { groupedResults, hiddenResults };
        if (searchTerm !== state.lastSearchTerm) state.limits.clear();
        state.lastSearchTerm = searchTerm;

        if (!state.resultsContainerDOM) return;

        // Clear and reset scroll
        state.resultsContainerDOM.innerHTML = '';
        state.resultsContainerDOM.scrollTop = 0;

        // On desktop, hide sections when there's no search term (unless debug mode)
        if (!isSmallWindow() && !searchTerm && !debugMode) {
            if (FP) {
                FP.mark('fp:sections:skipped');
                FP.measure('fp:sections:skip-build', 'fp:sections:start', 'fp:sections:skipped');
            }
            if (state.onAfterRender) {
                state.onAfterRender();
            }
            if (FP) {
                FP.mark('fp:sections:end');
                FP.measure('fp:sections:onAfterRender', 'fp:sections:skipped', 'fp:sections:end');
            }
            return;
        }

        // Check if we have any results
        const hasResults = Object.values(groupedResults).some(arr => arr && arr.length > 0) ||
                          Object.values(hiddenResults).some(arr => arr && arr.length > 0);

        if (!hasResults) {
            // Container was already cleared above; still notify the parent so
            // the chip bar resyncs to the current term.
            if (state.onAfterRender) {
                state.onAfterRender();
            }
            return;
        }

        // Render sections in the specified order
        state.sectionOrder.forEach(sectionKey => {
            const metadata = SECTION_METADATA[sectionKey];
            if (!metadata) return;

            const results = groupedResults[sectionKey] || [];
            const hidden = hiddenResults[sectionKey] || [];

            renderSection(results, hidden, metadata.title, sectionKey);
        });

        if (FP) {
            FP.mark('fp:sections:built');
            FP.measure('fp:sections:build', 'fp:sections:start', 'fp:sections:built');
        }

        // Notify parent (e.g., FilterPanelUI) that rendering is complete
        if (state.onAfterRender) {
            state.onAfterRender();
        }

        if (FP) {
            FP.mark('fp:sections:end');
            FP.measure('fp:sections:onAfterRender', 'fp:sections:built', 'fp:sections:end');
        }
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Initializes the SectionRenderer module
     * @param {Object} config - Configuration object
     * @param {HTMLElement} config.resultsContainerDOM - Container for search results
     * @param {Array<string>} config.sectionOrder - Section order array
     * @param {Function} config.createSearchResultButton - Callback to create result buttons
     * @param {Function} [config.describeResult] - (result) => { venue, time } or null
     * @param {Function} config.onSectionReorder - Callback when sections are reordered
     */
    function init(config) {
        state.resultsContainerDOM = config.resultsContainerDOM;
        state.sectionOrder = config.sectionOrder;
        state.createSearchResultButton = config.createSearchResultButton;
        state.describeResult = config.describeResult || null;
        state.onSectionReorder = config.onSectionReorder;
        state.onAfterRender = config.onAfterRender || null;
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        // Initialization
        init,

        // Rendering
        renderFilters,
    };
})();
