/**
 * SectionRenderer Module
 *
 * Draws the results of a search in sections: tags, places and organizers as chips,
 * events as the rows of the event list. Headings and the buttons for more look as in
 * that list. A section can be moved to the end (right-click, or GestureHandler).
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
    const CHIP_LIMIT = 8;
    const ROW_LIMIT = 6;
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
        createEventRows: null,
        describePlace: null,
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
     * Creates the section heading: its name and number of results, like a part of the event list
     * @param {string} sectionTitle - Section title
     * @param {string} sectionKey - Section identifier
     * @param {number} count - How many results it has
     * @returns {HTMLElement} Section header element
     */
    function createSectionHeader(sectionTitle, sectionKey, count) {
        const header = document.createElement('h3');
        header.id = `results-heading-${sectionKey}`;
        header.className = 'list-part';
        const number = document.createElement('span');
        number.className = 'list-part-count';
        number.textContent = count.toLocaleString('en-US');
        header.append(sectionTitle, ' ', number);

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
     * The address of places that would otherwise read the same.
     * @returns {Map<Object, string>} Search result -> text
     */
    function placeDetails(items) {
        const namesakes = sharedBy(items.filter(({ type }) => type === 'location'), result => result.displayName || result.ref).flat();
        return new Map(namesakes.map(result => [result, state.describePlace?.(result)]).filter(([, text]) => text));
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

    /** Chips, in as many lines as they take. */
    function createChips(items, sectionKey) {
        const details = sectionKey === 'tags' ? tagDetails(items) : placeDetails(items);
        const chips = document.createElement('div');
        chips.className = 'search-results-chips';
        chips.append(...items.map(result => state.createSearchResultButton(result, details.get(result))));
        return chips;
    }

    /** Events as rows, first those on the map. */
    function createRows(items) {
        const rows = document.createElement('div'), elements = state.createEventRows(items);
        rows.setAttribute('role', 'list');
        rows.setAttribute('aria-label', 'Events');
        rows.append(...elements);
        const firstOff = elements.findIndex(el => el.classList.contains('is-off-map'));
        if (firstOff > 0) {
            const note = document.createElement('p');
            note.className = 'search-results-note';
            note.textContent = 'Not on the map now';
            rows.insertBefore(note, elements[firstOff]);
        }
        return rows;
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

        // The first results (visible, then hidden), and a button for the others
        const allItems = [...results, ...(hiddenItems || [])], isRows = sectionKey === 'events';
        const header = createSectionHeader(sectionTitle, sectionKey, allItems.length);
        sectionWrapper.setAttribute('role', 'group');
        sectionWrapper.setAttribute('aria-labelledby', header.id);

        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'list-part-more';
        function show(limit) {
            // No button for just one or two
            const items = allItems.length <= limit + 2 ? allItems : allItems.slice(0, limit);
            const left = allItems.length - items.length, body = isRows ? createRows(items) : createChips(items, sectionKey);
            more.textContent = `Show ${Math.min(left, SECTION_ITEM_STEP)} more`;
            more.setAttribute('aria-label', `${more.textContent} ${sectionTitle.toLowerCase()}`);
            sectionWrapper.replaceChildren(header, body, ...(left ? [more] : []));
            return body;
        }
        const firstLimit = isRows ? ROW_LIMIT : CHIP_LIMIT;
        more.addEventListener('click', () => {
            const shown = state.limits.get(sectionKey) || firstLimit;
            state.limits.set(sectionKey, shown + SECTION_ITEM_STEP);
            show(shown + SECTION_ITEM_STEP).querySelectorAll('.tag-button, .list-row')[shown]?.focus({ preventScroll: true });
        });
        show(state.limits.get(sectionKey) || firstLimit);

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
     * @param {Function} config.createEventRows - (results) => a row element for each event
     * @param {Function} [config.describePlace] - (result) => what tells a place from its namesakes
     * @param {Function} config.onSectionReorder - Callback when sections are reordered
     */
    function init(config) {
        state.resultsContainerDOM = config.resultsContainerDOM;
        state.sectionOrder = config.sectionOrder;
        state.createSearchResultButton = config.createSearchResultButton;
        state.createEventRows = config.createEventRows;
        state.describePlace = config.describePlace || null;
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
