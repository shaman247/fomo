/**
 * Detect Android app and add body class for app-specific styling
 * Must run before DOMContentLoaded to apply styles early
 */
(function() {
    // Android only: the iOS app's UA also contains "FomoApp", but iOS must NOT
    // get this class — its .fomo-android-app 36px safe-area fallback undercuts
    // the real env(safe-area-inset-top) (62px on Dynamic Island iPhones).
    if (navigator.userAgent.includes('FomoApp') && /Android/i.test(navigator.userAgent)) {
        document.documentElement.classList.add('fomo-android-app');
    }
})();

/**
 * Main application entry point - initializes the events mapping application
 * Coordinates all modules and manages application state
 */
document.addEventListener('DOMContentLoaded', () => {
    // City/region config injected by build.js (window.__CITY__). Defensive default
    // keeps the app from hard-crashing if served unbuilt; the build always injects it.
    const CITY = (typeof window !== 'undefined' && window.__CITY__) || { map: {} };

    /**
     * Main application object - orchestrates all modules and manages global state
     * @namespace App
     */
    const App = {
        /**
         * Application state object
         * @type {Object}
         * @property {maplibregl.Map|null} map - MapLibre map instance
         * @property {HTMLElement|null} debugContainer - Container for debug visualization
         * @property {boolean} debugMode - Debug mode toggle state
         * @property {Object|null} visibleCenter - Visible center accounting for filter panel
         * @property {Object} locationDistances - Map of locationKey -> distance from center
         * @property {Array} allEvents - All loaded events
         * @property {Object} eventsById - Event lookup by ID
         * @property {Object} tagConfig - Tag configuration (geotags)
         * @property {Object} locationsByLatLng - Location info by coordinates
         * @property {Object} tagFrequencies - Global tag frequency counts
         * @property {Object|null} datePickerInstance - Flatpickr instance
         * @property {Array} allAvailableTags - All tags available in dataset
         * @property {Object} eventTagIndex - Tag to event IDs index
         * @property {Array} allEventsFilteredByDateAndLocation - Events filtered by date/location
         * @property {Set} geotagsSet - Set of geotags from config
         * @property {Object} eventsByLatLngInDateRange - Events by location in date range
         * @property {Array} currentlyMatchingEvents - Events matching current filters
         * @property {Set} currentlyMatchingLocationKeys - Location keys with matching events
         * @property {Array} currentlyVisibleMatchingEvents - Visible matching events
         * @property {Set} currentlyVisibleMatchingLocationKeys - Visible location keys
         * @property {Object} visibleTagFrequencies - Tag frequencies for visible events
         * @property {string|null} forceDisplayEventId - Event ID to force display in popup
         * @property {Array} lastSelectedDates - Last selected date range
         * @property {string|null} selectedLocationKey - Currently selected location key
         * @property {boolean} isInitialLoad - Whether in initial load phase
         */
        state: {
            map: null,
            debugContainer: null,
            debugMode: false,
            visibleCenter: null,
            locationDistances: {}, // Map of locationKey -> distance from center
            allEvents: [],
            eventsById: Object.create(null), // ids also come from links and storage: no inherited names
            tagConfig: {},
            hierarchyTagsSet: new Set(),
            tagDescendantsOf: {},
            tagParentsOf: {},
            tagChildrenOf: {},
            tagEmojiMap: {},
            tagIconMap: {},
            tagSearchTerms: {},
            locationsByLatLng: {},
            tagFrequencies: {},
            datePickerInstance: null,
            allAvailableTags: [],
            eventTagIndex: {},
            allEventsFilteredByDate: [],
            allEventsFilteredByDateAndLocation: [],
            geotagsSet: new Set(),
            eventsByLatLngInDateRange: {},
            currentlyMatchingEvents: [],
            currentlyMatchingLocationKeys: new Set(),
            currentlyVisibleMatchingEvents: [],
            currentlyVisibleMatchingLocationKeys: new Set(),
            visibleTagFrequencies: {},
            forceDisplayEventId: null,
            lastSelectedDates: [],
            selectedLocationKey: null,
            searchTerm: '', // Current search term for marker filtering
            currentFilteredLocations: null, // Locations after tag/date filtering (before search)
            organizersById: {}, // Organizer data keyed by website ID
            isInitialLoad: true, // Track if we're in initial load phase
            dataFromCache: false, // Whether this session rendered from the DataCache snapshot
            todayStr: null, // Today's date (in the city timezone) captured at load
            firstDayStr: null, // The first day that is not over: today, or yesterday until the early morning
        },

        /**
         * Application configuration object
         * @type {Object}
         * @property {string} DATA_DIR - Base directory for per-day event/location data chunks
         * @property {string} MANIFEST_URL - URL for the chunk manifest (maps day0..dayN to dates)
         * @property {string} REMAINDER_CHUNK - Name of the chunk holding events beyond the dated days
         * @property {string} TAG_CONFIG_URL - URL for tag configuration
         * @property {string} TAG_HIERARCHY_URL - URL for the tag hierarchy
         * @property {string} ORGANIZERS_URL - URL for organizer data
         * @property {Date} START_DATE - Default start date for date range
         * @property {Date} END_DATE - Default end date for date range
         * @property {Array<string>} TAG_COLOR_PALETTE_DARK - Color palette for dark theme
         * @property {Array<string>} TAG_COLOR_PALETTE_LIGHT - Color palette for light theme
         * @property {Array<number>} MAP_INITIAL_VIEW - Initial map center [lat, lng]
         * @property {number} MAP_INITIAL_ZOOM - Initial map zoom level
         * @property {string} MAP_STYLE_DARK - Map style URL for dark theme
         * @property {string} MAP_STYLE_LIGHT - Map style URL for light theme
         * @property {number} MAP_MAX_ZOOM - Maximum zoom level
         */
        config: {
            // Event data is split into per-day chunks. Phase 1 fetches the
            // chunk matching the user's current NYC date; Phase 2 fetches the
            // others. manifest.json maps "day0".."dayN" → calendar dates.
            DATA_DIR: 'data/',
            MANIFEST_URL: 'data/manifest.json',
            REMAINDER_CHUNK: 'remainder',
            TAG_CONFIG_URL: 'data/tags.json',
            TAG_HIERARCHY_URL: 'data/tag_hierarchy.json',
            ORGANIZERS_URL: 'data/organizers.json',
            // SHA-256 of every data file (pipeline/query_snapshot.py, build.js);
            // lets the background refresh skip unchanged files.
            INVENTORY_URL: 'data/query-manifest.json',

            // Calendar days (device-local midnight Dates) counted from the
            // city's today; FilterManager maps them to the city's days. After
            // midnight the first is yesterday, whose night is still on.
            START_DATE: Utils.nightTodayInZone(),
            END_DATE: (today => new Date(today.getFullYear(), today.getMonth(), today.getDate() + 90))(Utils.todayInZone()),
            TAG_COLOR_PALETTE_DARK: [
                '#b03540', '#3d8578', '#c07030', '#3d70a0', '#5da035',
                '#a04570', '#7da030', '#3d5ca8', '#b58030', '#3d7580', '#a03d78',
                '#6aa035', '#903d68', '#b55530', '#3d68a0', '#308578', '#a85035',
                '#5d3ca8', '#a88035', '#4d8538', '#903d5d', '#3d4d50', '#708038'
            ],
            TAG_COLOR_PALETTE_LIGHT: [
                '#e08085', '#85c0b0', '#e8a875', '#85aad8', '#9dd085',
                '#e085a8', '#b8d075', '#8595e0', '#e0b875', '#85adb8', '#e085b0',
                '#a8d085', '#c88598', '#e09075', '#85a0d8', '#75c0b0', '#e89075',
                '#9585e0', '#e0b085', '#8dc090', '#c88590', '#859098', '#a8b075'
            ],
            MAP_INITIAL_VIEW: CITY.map.center,
            MAP_INITIAL_ZOOM: CITY.map.zoom,
            MAP_STYLE_DARK: 'data/map-style-dark.json?v=9',
            MAP_STYLE_LIGHT: 'data/map-style-light.json?v=9',
            MAP_MAX_ZOOM: 20
        },

        /**
         * Cached DOM elements for efficient access
         * @type {Object}
         * @property {HTMLElement} resultsContainer - Container for search results
         * @property {HTMLElement} datePicker - Date picker input element
         * @property {HTMLElement} datePickerSizer - Hidden element for measuring date picker width
         * @property {HTMLElement} filterContainer - Main filter container
         * @property {HTMLElement} filterPanel - Filter panel element
         * @property {HTMLElement} omniSearchInput - Search input element
         */
        elements: {
            resultsContainer: document.getElementById('results-container'),
            datePicker: document.getElementById('date-picker'),
            datePickerSizer: document.getElementById('date-picker-sizer'),
            filterContainer: document.getElementById('filter-container'),
            filterPanel: document.getElementById('filter-panel'),
            omniSearchInput: document.getElementById('omni-search-input'),
        },

        /**
         * Parse URL parameters and clean up the address bar
         * @memberof App
         * @returns {Object} Parsed URL parameters
         * @private
         */
        _parseAndCleanUrlParams() {
            const urlParams = URLParams.parse();
            this.state.urlParams = urlParams;
            // Structured links are FomoQueries' and stay in the address bar
            this._isPlainStart = !Object.keys(urlParams).length && !/[?&]qv?=/.test(window.location.search);

            // Clean up URL parameters from address bar after parsing
            // This prevents confusion when users interact with the map and change the view
            if (Object.keys(urlParams).length > 0) {
                this._sharedUrl = window.location.href;
                const cleanUrl = window.location.origin + window.location.pathname;
                window.history.replaceState({}, '', cleanUrl);
            }

            return urlParams;
        },

        /**
         * Open the popup of the event a shared link names (?event=), once its
         * chunk has loaded. Runs after the first render and again after every load.
         * @memberof App
         * @returns {boolean} Whether the event was found and opened
         * @private
         */
        _openUrlEvent() {
            const id = this.state.urlParams?.event;
            const event = id && this.state.eventsById[id];
            const ll = event && Utils.parseLocationKey(event.locationKey);
            if (!ll) return false;
            delete this.state.urlParams.event;
            MarkerController.flyToLocationAndOpenPopup(ll.lat, ll.lng, event.id);
            return true;
        },

        /**
         * Select the tags of a shared link that exist in the loaded data. Tags
         * of dates that are still loading are tried again after each merge, once
         * each, so a tag the visitor has cleared since is never selected again.
         * @returns {boolean} Whether any tag was applied
         * @private
         */
        _applyLinkTags() {
            if (!this._linkTags) return false;
            const { states, missing } = URLParams.resolveTags(this._linkTags, {
                availableTags: this.state.allAvailableTags,
                redirects: this.state.tagRedirects,
                isOrganizer: Utils.isKnownOrganizerTag
            });
            for (const [tag, state] of Object.entries(states)) FilterPanelUI.setTagState(tag, state);
            this._linkTags = Object.values(missing).some(names => names.length) ? missing : null;
            return Object.keys(states).length > 0;
        },

        /**
         * The filters that an interest can hold: what and where, not when.
         * @returns {{tags: Array, formats: string[], areas: string[]}|null} null when none is on
         * @private
         */
        _filtersForInterest() {
            const states = FilterPanelUI.getTagStates(), { selectedGroups } = Utils.partitionTagStates(states);
            // Beside a required tag the selected ones make no difference here, but in an interest they would
            const tags = Object.entries(states).filter(([tag, state]) => state === 'selected' ? selectedGroups.some(group => group.has(tag)) : state !== 'unselected');
            const formats = FormatSelector.selection() || [], areas = NeighborhoodSelector.highest(), term = this.state.searchTerm.trim();
            // What is searched for narrows the tags
            if (term) tags.push([Interests.WORD + term, tags.some(([, state]) => state !== 'forbidden') ? 'required' : 'selected']);
            return tags.length || formats.length || areas.length ? { tags, formats, areas } : null;
        },

        /** Whether what the map shows is chosen by the interests that are on: not among the saved events, nor for a structured search. */
        _isByInterest() {
            return Interests.selection() !== null && !SavedView.isOpen() && !FomoQueries.active();
        },

        /**
         * The events that only come close to what is on, as far as the other filters allow them, and how to show or hide them.
         * @returns {{text: string, label: string, offer: string, isShown: boolean, action: Function}|null} null without any
         */
        _closeMatches() {
            const { events, isShown, reason } = this._isByInterest() ? Interests.close() : { events: [] };
            if (!events.length) return null;
            const { selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups } = Utils.partitionTagStates(FilterPanelUI.getTagStates());
            const placeOf = event => this.state.locationsByLatLng[event.locationKey];
            const count = ListView.count(events.filter(event => FormatSelector.matches(event) && NeighborhoodSelector.matches(event, placeOf(event))
                && Utils.matchesTagSets(event.tags || [], placeOf(event)?.tags || [], Utils.organizerTagsForEvent(event), selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups)));
            if (!count) return null;
            const number = count.toLocaleString('en-US'), why = reason(count);
            return { text: `${number} ${isShown ? 'of these' : 'more'} ${why}.`, label: isShown ? 'Hide' : 'Show', offer: `Show ${number} that ${why}`,
                isShown, action: () => Interests.showClose(!isShown) };
        },

        /** Says whose interest the map shows when a link brought one (Keep is in the row, and stays there), or where the stars of places went. */
        _greet() {
            const [guest, ...others] = Interests.guests();
            if (guest) ToastNotifier.showToast(others.length ? 'These interests were shared with you' : `“${Interests.nameOf(guest)}” was shared with you`, 'info', 6000);
            else if (Interests.tookStars()) ToastNotifier.showToast('The places you starred are under “My places” now', 'info', 8000);
        },

        /**
         * Initialize all core modules (emoji, theme, map, etc.)
         * @memberof App
         * @private
         * @async
         */
        async _startMap() {
            // Everything here is independent of the event/tag data, so it can run
            // (and kick off the base map's style/tile/glyph downloads) in PARALLEL
            // with DataLoader.loadInitial() instead of waiting for it. The base map needs
            // only the theme (for its style URL) and the initial center/zoom.
            IconManager.init();
            this.initThemeManager();
            ThemeManager.initTheme();

            // The map-label webfont must be loaded before the map bakes its TinySDF glyph
            // atlas, or labels render in the fallback font until reload.
            await ThemeManager.loadMapFont();

            this.initMap();
            // Search/filter managers must be ready before the map can fire a
            // moveend→performSearch (which happens during the parallel load).
            this.initSearchAndFilterManagers();
        },

        /**
         * Initialize the modules that depend on the loaded event/tag data.
         * Runs after both _startMap() and DataLoader.loadInitial() have completed.
         * @memberof App
         * @private
         */
        _initDataDependentModules() {
            this.initMarkerController();
            this.initFilterPanelUI();
        },

        /**
         * Setup UI components and event listeners
         * @memberof App
         * @param {Object} urlParams - Parsed URL parameters
         * @private
         */
        _setupUIComponents(urlParams) {
            FormatColors.configure(this.state.formats);
            FormatSelector.configure(this.state.formats, this.state.formatLabels);
            NeighborhoodSelector.configure(this.state.tagChildrenOf, this.state.neighborhoodTags);
            urlParams.tags = (urlParams.tags || []).map(t => this.state.tagRedirects[t] || t);
            const legacyNeighborhoods = (urlParams.tags || []).filter(t => this.state.neighborhoodTags.has(t));
            const legacyFormats = (urlParams.tags || []).filter(t => this.state.formatOnlyTags.has(t));
            urlParams.tags = [...new Set((urlParams.tags || [])
                .filter(t => !this.state.formatOnlyTags.has(t) && !this.state.neighborhoodTags.has(t))
                .map(t => this.state.tagRedirects[t] || t))];
            const onFilterChange = () => {
                SavedView.leave(); // a chip on a card there is a filter, too
                this._requestFilterUpdate(true);
                HistoryManager.push();
            };
            FormatSelector.init(this.state.formats, urlParams.formats ?? (legacyFormats.length ? FormatSelector.fromLegacyTags(legacyFormats) : null),
                onFilterChange, this.state.formatLabels);
            NeighborhoodSelector.init(this.state.tagChildrenOf, this.state.neighborhoodTags,
                urlParams.neighborhoods ?? (legacyNeighborhoods.length ? NeighborhoodSelector.fromLegacyTags(legacyNeighborhoods) : null), onFilterChange);
            TimeSelector.init(urlParams.time, () => { UIManager.syncTimes(); onFilterChange(); }, UIManager.isShowingOnlyToday);
            Interests.start(urlParams.interests, this._isPlainStart);
            InterestLook.init(() => this.state);
            OwnRow.init({ getFilters: () => this._filtersForInterest(), isQuery: () => FomoQueries.active(), takeFilters: () => {
                FilterPanelUI.dropFilters();
                if (!this.elements.omniSearchInput.value && !this.state.searchTerm) return;
                this.elements.omniSearchInput.value = '';
                this.performSearch('');
            } });
            document.addEventListener('fomo:interests-changed', ({ detail }) => {
                if (this.state.isInitialLoad) return;
                if (detail.isChoice) SavedView.leave();
                this._requestFilterUpdate(detail.isView, { isQuiet: !detail.isView });
                HistoryManager.push();
            });
            // Apply URL parameter tag selections before date picker init
            // This ensures tags are selected when the date picker triggers initial filtering
            this._linkTags = { tags: urlParams.tags, requiredTags: urlParams.requiredTags, excludedTags: urlParams.excludedTags };
            this._applyLinkTags();
            const word = this._linkTags && URLParams.retiredTagSearch(this._linkTags, name =>
                !this.state.hierarchyTagsSet.has(name) && Object.hasOwn(this.state.tagIconMap, name));
            if (word) this.elements.omniSearchInput.value = word;

            UIManager.initDatePicker(this.elements, this.config, this.state, {
                onTimesChange: () => {
                    this._requestFilterUpdate(true);
                    HistoryManager.push();
                },
                onDatePickerClose: (selectedDates) => {
                    const [newStart, newEnd] = selectedDates;
                    const [oldStart, oldEnd] = this.state.lastSelectedDates;

                    if (oldStart && oldEnd && newStart && newEnd && newStart.getTime() === oldStart.getTime() && newEnd.getTime() === oldEnd.getTime()) {
                        return;
                    }

                    this.state.lastSelectedDates = selectedDates;
                    // During init, skip display — filterAndDisplayEvents is called explicitly after map loads
                    if (this.state.isInitialLoad) this.updateFilteredEventList({ skipDisplay: true });
                    else {
                        this._requestFilterUpdate(true);
                        // Try files that failed before again when these dates need them.
                        if (!DataLoader.selectedDatesReady()) this._loadRest();
                    }

                    HistoryManager.push();
                }
            });
            FilterPanelUI.initOmniSearch({
                onSpecialSearchTerm: (term) => this.handleSpecialSearchTerms(term)
            });
            document.getElementById('clear-filters-btn')?.addEventListener('click', () => {
                FilterPanelUI.clearFilters();
                // The button is hidden now; stay in the same row
                document.getElementById('time-selector-button').focus({ preventScroll: true });
            });
            UIManager.watchPointer();
            UIManager.initLogoMenu({
                onShareView: () => this.shareCurrentView()
            });
            Headline.init({
                getView: () => this.state.map && {
                    map: this.state.map,
                    center: this.state.visibleCenter || this.state.map.getCenter(),
                    locations: this.state.locationsByLatLng,
                    eventKeys: this.state.currentlyVisibleMatchingLocationKeys,
                    term: this.state.searchTerm,
                    isQuery: FomoQueries.active() && !SavedView.isOpen(),
                    isSavedView: SavedView.isOpen()
                },
                onResize: () => { HeadlineRoom.keep(); MapManager.refreshPromotedMarkers(); }
            });
            HeadlineRoom.init(this.state.map);
            ModalManager.initSettingsModal({
                onThemeChange: (theme) => {
                    ThemeManager.applyThemeChange(theme);
                }
            });
            // Note: Welcome modal is initialized earlier in init() so it can be closed during loading
            FeedbackManager.init();
        },

        /**
         * Update the Phase 1 loading progress bar.
         * @memberof App
         * @private
         * @param {number} pct - Percentage (0-100)
         */
        _setLoadingProgress(pct) {
            const container = document.getElementById('loading-container');
            if (!container) return;
            const bar = container.querySelector('.loading-progress-bar');
            const wrapper = container.querySelector('.loading-progress');
            if (bar) bar.style.width = `${pct}%`;
            if (wrapper) wrapper.setAttribute('aria-valuenow', String(pct));
        },

        /**
         * Show main UI and hide loading screen
         * @memberof App
         * @private
         */
        _showMainUI() {
            const loadingContainer = document.getElementById('loading-container');
            const logoContainer = document.getElementById('logo-container');
            const sheet = document.getElementById('sheet');

            if (loadingContainer) loadingContainer.style.display = 'none';
            if (logoContainer) logoContainer.classList.remove('initially-hidden');
            this.elements.filterContainer.classList.remove('initially-hidden');
            if (sheet) sheet.classList.remove('initially-hidden');
            for (const id of ['headline', 'own-row']) document.getElementById(id).classList.remove('initially-hidden');
            // Re-measure the top-bar clearance now the loading screen is gone and
            // the real top bar has settled (the init-time measurement was stale).
            if (typeof Sheet !== 'undefined') Sheet.measureTopOffset();

            // Remove tags-collapsed so panel is visible
            this.elements.filterPanel.classList.remove('tags-collapsed');
        },

        /**
         * Show in the logo menu when the listings were last updated, and make it
         * stand out once that is more than two days ago.
         * @private
         */
        _showDataDate() {
            const element = document.getElementById('data-updated');
            const exported = new Date(this.state.manifest?.exportedAt || NaN);
            if (!element || isNaN(exported)) return; // exports from before 2026-12 carry no date
            const days = Utils.dayIndexInZone(new Date()) - Utils.dayIndexInZone(exported);
            const stale = days > 2;
            const date = exported.toLocaleDateString('en-US', { timeZone: CITY.timezone, month: 'short', day: 'numeric' });
            element.textContent = `🗓️ Updated ${date}${stale ? `, ${days}\u00a0days\u00a0ago` : ''}`;
            element.classList.toggle('stale', stale);
            element.hidden = false;
        },

        /**
         * The pill over the map while more events load, or with a "Try again"
         * button when some did not. See DataLoader's onStatus.
         * @private
         */
        _showLoadStatus(status, percent) {
            const indicator = document.getElementById('phase2-loading-indicator');
            if (!indicator) return;
            const missing = status === 'missing' ? DataLoader.missingParts() : null;
            const text = missing ? {
                dates: "Some events for these dates didn't load",
                events: "Some other dates didn't load",
                details: "Some event details didn't load"
            }[missing] : status === 'dates' ? 'Loading more events for these dates' : 'Loading more dates';
            const label = indicator.querySelector('.phase2-label');
            // The label is a live region: write it only when it changes.
            if (label.textContent !== text) label.textContent = text;
            indicator.querySelector('.phase2-progress').textContent = missing ? '' : `${percent}%`;
            for (const part of ['.phase2-spinner', '.phase2-progress']) indicator.querySelector(part).hidden = !!missing;
            indicator.querySelector('.phase2-retry').hidden = !missing;
            indicator.classList.toggle('visible', status !== 'done');
            indicator.classList.toggle('done', status === 'done');
        },

        /**
         * Load everything that is not loaded yet, then settle a shared event link.
         * @private
         */
        async _loadRest() {
            await DataLoader.loadRest();
            if (!this.state.urlParams?.event || this._openUrlEvent()) return;
            const missing = DataLoader.missingParts();
            if (missing === 'dates' || missing === 'events') {
                ToastNotifier.showToast("That event hasn't loaded yet. Please try again.", 'info', 4000);
            } else {
                delete this.state.urlParams.event;
                ToastNotifier.showToast('That event is no longer listed', 'info', 4000);
            }
        },

        /**
         * Startup failed: say so on the loading screen, whose button reloads the page.
         * @private
         */
        _showStartupError(error) {
            console.error("Failed to initialize app with initial data:", error);

            // Cold cache + offline gets a clearer message than the generic
            // one (offline WITH a cached snapshot never lands here).
            const message = (typeof navigator !== 'undefined' && navigator.onLine === false)
                ? "You're offline and no saved events are available yet. Connect to the internet once to enable offline use."
                : 'The map could not be loaded. Please try again in a moment.';
            // The shared link was taken off the address bar; trying again needs it.
            if (this._sharedUrl) window.history.replaceState({}, '', this._sharedUrl);

            const loadingContainer = document.getElementById('loading-container');
            if (loadingContainer && loadingContainer.style.display !== 'none') {
                loadingContainer.querySelector('.loading-message').textContent = message;
                loadingContainer.classList.add('failed');
            } else {
                ToastNotifier.showToast(message, 'error', Constants.UI.TOAST_DURATION_LONG);
            }
        },

        /**
         * Initialize the application
         * Loads data in two phases: initial data for quick startup, then full dataset
         * Sets up all modules, UI components, and event listeners
         * @async
         * @returns {Promise<void>}
         */
        async init() {
            window.fomoStarted = true; // the startup check in index.html can stand down
            let urlParams;

            // --- Phase 1: Load Initial Data ---
            try {
                // Open the on-device data cache and decide the session's data
                // source ONCE: a complete cached snapshot → render instantly from
                // IndexedDB (fresh data revalidates in the background afterwards);
                // otherwise → network with write-through into the cache. One atomic
                // decision so a render generation never mixes cached and fresh files.
                DataLoader.init({
                    state: this.state,
                    config: this.config,
                    callbacks: {
                        onMerged: merged => this._showMergedData(merged),
                        onReplaced: () => this._useReplacedData(),
                        onStatus: (status, percent) => this._showLoadStatus(status, percent)
                    }
                });
                PreferenceUI.init();
                InterestsDialog.init(() => this.state, key => NeighborhoodSelector.smallestArea(this.state.locationsByLatLng[key]?.tags));
                document.addEventListener('fomo:preferences-changed', ({ detail }) => {
                    if (this.state.isInitialLoad) return;
                    // A star says itself what it did, and only the map and the saved events follow it
                    this._requestFilterUpdate(SavedView.isOpen(), { isQuiet: detail?.type === 'event' });
                });
                await DataCache.init();
                this.state.dataFromCache = DataCache.isUsable();

                // Parse URL parameters
                urlParams = this._parseAndCleanUrlParams();

                // Initialize welcome modal early so it can be closed during loading
                ModalManager.initWelcomeModal();

                // Show welcome modal for first-time visitors
                ModalManager.showWelcomeModalIfFirstVisit();

                // Yield to allow modal event handlers to be registered before heavy work
                await new Promise(resolve => setTimeout(resolve, 0));

                this._setLoadingProgress(5);

                // Start the base map and load the data CONCURRENTLY. The map's
                // style/tiles/glyphs and the event/location JSON are independent,
                // so overlapping them shaves the (previously serial) map-init tail
                // off the time-to-interactive — the largest remaining win on slow
                // connections.
                await Promise.all([
                    this._startMap(),
                    DataLoader.loadInitial()
                ]);
                this._setLoadingProgress(45);

                // Modules that need the loaded data, then UI wiring.
                let mapReady = false;
                this.state.mapLoadPromise.then(() => { mapReady = true; }, () => { /* awaited below */ });
                this._initDataDependentModules();
                // The loading screen covers the map and controls until
                // _showMainUI, and moveend and the controls ignore input while
                // isInitialLoad is set, so yields before the reveal change
                // nothing on screen; they keep the page responsive (BL18).
                await DataManager.yieldToMain();
                this._setupUIComponents(urlParams);
                this._setLoadingProgress(65);

                // Wait for the base map tiles to be ready before showing markers
                // (prevents markers over a blank/ocean background). Glyphs/labels
                // are intentionally NOT awaited here — see initMap's mapLoadPromise.
                // Artwork is loaded lazily for visible icons by IconManager.
                if (mapReady) {
                    // Usual network load: the map finished long ago, so the
                    // first render runs as several shorter tasks.
                    this._setLoadingProgress(85);
                    await DataManager.yieldToMain();
                    await this._filterAndDisplayEventsYielding();
                } else {
                    // Usual cache load: the data beat the map. Score the dated
                    // events while waiting (stopping once the map is ready), and
                    // render in ONE task, in the map load event's own task: a
                    // yield there would let the map's first (expensive) frame
                    // run before the reveal and delay it.
                    this._prewarmDiscoveryScores(this.state.allEventsFilteredByDate || [], () => mapReady)
                        .catch(() => {});
                    await this.state.mapLoadPromise;
                    this._setLoadingProgress(85);
                    this.filterAndDisplayEvents();
                }
                this._setLoadingProgress(100);
                this._showMainUI();
                this._showDataDate();
                // Time to markers, for Analytics: marked on the first frame that
                // draws them (startTime = ms since navigation).
                const markerSource = this.state.dataFromCache ? 'cache' : 'network';
                MapManager.onFirstMarkersRendered(() => {
                    try {
                        performance.mark('fomo:markers-visible', { detail: { source: markerSource } });
                    } catch (error) { /* User Timing unavailable */ }
                });

                // Mark initial load as complete
                this.state.isInitialLoad = false;
                this._greet();

                // Initialize browser history for back/forward navigation
                HistoryManager.init(this.state.map, {
                    getQuery: () => FomoQueries.query(),
                    getQueryUrl: () => {
                        try { if (FomoQueries.active()) return FomoQueries.shareUrl(); } catch (_) { /* Large queries still work without a share link. */ }
                        const url = new URL(location.href); url.searchParams.delete('q'); url.searchParams.delete('qv'); return url.href;
                    },
                    restoreQuery: query => FomoQueries.restore(query),
                    getSaved: () => SavedView.isOpen(),
                    setSaved: isOpen => SavedView.restore(isOpen),
                    getSelectedLocationKey: () => this.state.selectedLocationKey,
                    getTagStates: () => FilterPanelUI.getTagStates(),
                    getInterests: () => Interests.selection(),
                    setInterests: ids => Interests.setSelection(ids, { isQuiet: true }),
                    getFormats: () => FormatSelector.selection(),
                    getNeighborhoods: () => NeighborhoodSelector.selection(),
                    setNeighborhoods: values => NeighborhoodSelector.setSelection(values),
                    getTimes: () => TimeSelector.selection(),
                    setTimes: values => { TimeSelector.setSelection(values); UIManager.syncTimes(); },
                    canonicalTag: tag => this.state.tagRedirects[tag] || tag,
                    setFormats: values => FormatSelector.setSelection(values),
                    getSelectedDates: () => this.state.datePickerInstance?.selectedDates || [],
                    getSearchTerm: () => this.state.searchTerm,
                    setDates: dates => {
                        this.state.lastSelectedDates = dates;
                        UIManager.setDates(dates);
                    },
                    performSearch: (term) => {
                        this.elements.omniSearchInput.value = term;
                        this.performSearch(term);
                    },
                    updateFilteredEventList: () => this.updateFilteredEventList(),
                    onFilterChange: () => {
                        this.filterAndDisplayEvents();
                    },
                });
                this._openUrlEvent();
            } catch (error) {
                this._showStartupError(error);
                return; // Stop if initial load fails
            }

            // --- Phase 2: everything else ---
            document.querySelector('#phase2-loading-indicator .phase2-retry')
                ?.addEventListener('click', () => this._loadRest());
            // Descriptions of what is on screen come first, so search and an open
            // popup have them soon. Dates that are still filling in come before that.
            if (DataLoader.selectedDatesReady() && await DataLoader.loadInitialDescriptions()) {
                MarkerController.refreshOpenPopupContent();
            }
            TransitLines.init(this.state.map);
            await this._loadRest();
            FomoQueries.init(this);

            // --- Offline/refresh wiring (post-critical-path) ---
            // The service worker registers only now so its shell precache
            // never competes with the loads above for bandwidth.
            DataLoader.lastRefreshCheck = Date.now();
            this._registerServiceWorker();
            Weather.init();
            if (this.state.dataFromCache) {
                // Rendered from the snapshot — revalidate against the server
                // shortly and silently merge any changes (no-op offline).
                setTimeout(() => DataLoader.backgroundRefresh(), 3000);
            }
            document.addEventListener('visibilitychange', () => this._onVisibilityRecheck());
        },

        /**
         * DataLoader merged more events. Other dates become visible on the next
         * interaction, so the current map and list stay put. The dates on screen
         * are an outstanding request until all of their events are in, and so are
         * the filters of a shared link and open search results, which descriptions
         * can add to.
         * @param {{described: boolean}} merged - whether loaded events got descriptions
         * @private
         */
        _showMergedData({ described }) {
            const searchNeedsIt = described && this.state.searchTerm.trim() && Sheet.isBrowseVisible();
            if (SavedView.isWaiting() || (described && Interests.looksForWords())) this.updateFilteredEventList();
            else if (this._applyLinkTags() || this._datesIncomplete || searchNeedsIt) this.filterAndDisplayEvents();
            else this._updateListLabel(); // the number of what is saved goes by what is loaded
            if (described) MarkerController.refreshOpenPopupContent();
        },

        /**
         * The background refresh swapped in a new dataset: rebuild what was
         * derived from the old one before anything renders.
         * @private
         */
        _useReplacedData() {
            FormatColors.configure(this.state.formats);
            FormatSelector.configure(this.state.formats, this.state.formatLabels);
            NeighborhoodSelector.configure(this.state.tagChildrenOf, this.state.neighborhoodTags);
            // Viewport aggregates and labels were computed against the old dataset.
            this._viewportCache = null;
            MarkerController.invalidateLabels();
            this._showDataDate();
            this._showLoadStatus('done');
        },

        /**
         * visibilitychange handler for long-lived sessions (the WebView apps
         * stay resident for days). Crossing midnight, or the end of the night,
         * invalidates the whole fixed-at-load date pipeline (config.START_DATE, chunk selection) —
         * reload, keeping the view and filters. Otherwise revalidate data at
         * most hourly.
         * @private
         */
        _onVisibilityRecheck() {
            if (document.visibilityState !== 'visible' || this.state.isInitialLoad) return;
            if (this.state.todayStr && (Utils.getTodayInZone() !== this.state.todayStr
                || Utils.calendarDayIndex(this.config.START_DATE) !== Utils.nightDayInZone(new Date()))) {
                try {
                    // Dates that are over fall back to today, see UIManager.initDatePicker.
                    window.location.replace(this._currentViewUrl());
                } catch (error) {
                    window.location.reload();
                }
                return;
            }
            // Leave out what ended while the tab was away, and rank what is next first.
            const STALE_TODAY_MS = 15 * 60 * 1000;
            if (Date.now() - this._datesFilteredAt > STALE_TODAY_MS
                && Utils.calendarDayIndex(this.state.datePickerInstance.selectedDates[0]) <= Utils.dayIndexInZone(new Date())) {
                MarkerController.invalidateLabels();
                ListView.rankAgain();
                this.updateFilteredEventList();
            }
            const REFRESH_CHECK_INTERVAL_MS = 60 * 60 * 1000;
            // A tab that becomes visible again is often a laptop waking up, whose
            // network isn't back yet (2026-12-02/04: a refresh started the moment
            // a Mac Safari tab woke never reached the server). Give it a few
            // seconds, and skip it if the tab is hidden again by then: the next
            // visibilitychange will try again.
            const REFRESH_AFTER_VISIBLE_MS = 5000;
            if (Date.now() - (DataLoader.lastRefreshCheck || 0) > REFRESH_CHECK_INTERVAL_MS) {
                clearTimeout(this._visibleRefreshTimer);
                this._visibleRefreshTimer = setTimeout(() => {
                    if (document.visibilityState === 'visible') DataLoader.backgroundRefresh();
                }, REFRESH_AFTER_VISIBLE_MS);
                if ('serviceWorker' in navigator) {
                    navigator.serviceWorker.getRegistration()
                        .then(reg => reg && reg.update())
                        .catch(() => {});
                }
            }
        },

        /**
         * Register the service worker (app-shell + map-tile offline cache).
         * Deferred to the end of init so the precache never competes with the
         * critical path. Feature-detected: iOS WKWebView exposes
         * navigator.serviceWorker only with App-Bound Domains configured.
         * @private
         */
        _registerServiceWorker() {
            if (!('serviceWorker' in navigator)) return;
            if (CITY.swEnabled === false) return;
            // Relative path → correct scope at the origin root in prod and
            // under a subpath (e.g. localhost/fomo/dist/) in local testing.
            navigator.serviceWorker.register('sw.js').catch(() => {});
        },

        /**
         * Initialize the ThemeManager module
         * Sets up theme switching functionality and callbacks for theme-dependent updates
         * @memberof App
         */
        initThemeManager() {
            // Initialize ThemeManager
            ThemeManager.init({
                appState: this.state,
                config: this.config,
                onThemeChange: (theme) => {
                    // Reassign colors for selected tags with new theme palette
                    TagColorManager.reassignTagColors();
                    FilterPanelUI.refreshTagSelector();
                }
            });
        },

        /**
         * Handle special search terms (Easter eggs)
         * - "debug": Toggle debug mode visualization
         * @memberof App
         * @param {string} term - The search term to check
         */
        handleSpecialSearchTerms(term) {
            if (term === 'debug') {
                this.state.debugMode = !this.state.debugMode;
                this.updateDebugOverlay();
            }
        },

        /**
         * Read the current omni-search input value, lowercased
         * @memberof App
         * @returns {string} The current search term
         */
        _getCurrentSearchTerm() {
            return this.elements.omniSearchInput.value.toLowerCase();
        },

        /**
         * Perform search across locations, events, and tags
         * Uses SearchManager for scoring and TagFilterUI for rendering
         * @memberof App
         * @param {string} term - The search term
         */
        performSearch(term) {
            FomoQueries.invalidate();
            const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
            const run = () => {
                const previousTerm = this.state.searchTerm;
                this.state.searchTerm = term;
                if (term !== previousTerm) this._updateListLabel();

                if (DataLoader.viewPending) {
                    this.filterAndDisplayEvents();
                    return;
                }

                if (FP) FP.mark('fp:search:start');
                // No term + debug off: renderFilters takes the ListView branch
                // and never reads the results — skip the scoring pass.
                let results = [];
                if (term || this.state.debugMode) {
                    const dynamicFrequencies = FilterPanelUI.getDynamicFrequencies();
                    const selectedTagsWithColors = TagColorManager.getSelectedTagsWithColors();
                    results = SearchManager.search(term, dynamicFrequencies, selectedTagsWithColors);
                }
                if (FP) {
                    FP.mark('fp:search:scored');
                    FP.measure('fp:search:scoring', 'fp:search:start', 'fp:search:scored');
                }

                FilterPanelUI.render(results, term, this.state.debugMode);
                this._updateListLabel(); // an open list counts what it has just drawn

                if (term !== previousTerm && this.state.currentFilteredLocations) {
                    const locationsToDisplay = this._applySearchTermFilter(this.state.currentFilteredLocations);
                    MarkerController.displayEventsOnMap(locationsToDisplay);
                }
            };
            return FP ? FP.wrap(`performSearch "${term}"`, run) : run();
        },

        /**
         * Opens the place that a search found. Tags and organizers it found are filters
         * (TagStateManager.createSearchResultButton), and events rows of ListView.
         * @memberof App
         * @param {Object} result - The search result; `ref` is the location key
         */
        handleSearchResultClick(result) {
            const ll = Utils.parseLocationKey(result.ref);
            if (ll) MarkerController.flyToLocationAndOpenPopup(ll.lat, ll.lng, null);
        },

        /**
         * Update the list of events filtered by date range
         * Rebuilds event lookups and tag index, then triggers display update
         * @memberof App
         */
        updateFilteredEventList({ skipDisplay = false } = {}) {
            const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
            const run = () => {
                if (FP) FP.mark('fp:dates:start');

                const chosen = SavedView.collect() ?? FomoQueries.currentViewEvents();
                if (chosen) {
                    this.state.allEventsFilteredByDate = chosen;
                    this.state.allEventsFilteredByDateAndLocation = chosen;
                    DataManager.groupEventsByLatLngInDateRange(this.state);
                    if (!skipDisplay) this.filterAndDisplayEvents();
                    return;
                }
                const selectedDates = this.state.datePickerInstance.selectedDates;
                if (selectedDates.length < 1) {
                    this.state.allEventsFilteredByDate = [];
                    this.state.allEventsFilteredByDateAndLocation = [];
                } else {
                    // A lone start date (mid range-pick) acts as a single-day
                    // range (start, start) so filtering applies on the first click.
                    const startDate = selectedDates[0];
                    const endDate = selectedDates.length >= 2 ? selectedDates[1] : selectedDates[0];
                    // All that follows, the numbers in the other filters too, is about what fits the interests
                    this.state.allEventsFilteredByDate = Interests.filter(FilterManager.filterEventsByDateRange(startDate, endDate,
                        TimeSelector.hasHours() ? TimeSelector : null, TimeSelector.showsOver()), event => this.state.locationsByLatLng[event.locationKey]);
                    this._datesFilteredAt = Date.now();
                    const events = this.state.allEventsFilteredByDate.filter(FormatSelector.matches)
                        .filter(event => NeighborhoodSelector.matches(event, this.state.locationsByLatLng[event.locationKey]));

                    if (FP) {
                        FP.mark('fp:dates:byRange');
                        FP.measure('fp:dates:filterByDateRange', 'fp:dates:start', 'fp:dates:byRange');
                    }

                    this.state.allEventsFilteredByDateAndLocation = events;
                }

                if (FP) FP.mark('fp:dates:filtered');

                DataManager.groupEventsByLatLngInDateRange(this.state);

                if (FP) {
                    FP.mark('fp:dates:grouped');
                    FP.measure('fp:dates:groupByLatLng', 'fp:dates:filtered', 'fp:dates:grouped');
                }

                // Index the whole date range so facet counts can include alternatives
                // outside the selected format/area. Filtering still intersects base IDs.
                DataManager.buildTagIndex(this.state, this.state.allEventsFilteredByDate);

                if (FP) {
                    FP.mark('fp:dates:tagIndex');
                    FP.measure('fp:dates:buildTagIndex', 'fp:dates:grouped', 'fp:dates:tagIndex');
                }

                if (!skipDisplay) {
                    this.filterAndDisplayEvents();
                }
            };
            return FP ? FP.wrap('updateFilteredEventList', run) : run();
        },

        /**
         * Initialize the MapLibre GL map with tiles, controls, and event handlers
         * Sets up map layers, markers, and interactive behaviors
         * @memberof App
         */
        initMap() {
            // Determine initial view: URL params > default
            const urlParams = this.state.urlParams || {};
            let initialView, initialZoom;

            if (urlParams.lat !== undefined && urlParams.lng !== undefined) {
                // URL parameters take highest priority
                initialView = [urlParams.lat, urlParams.lng];
                initialZoom = urlParams.zoom !== undefined ? urlParams.zoom : this.config.MAP_INITIAL_ZOOM;
            } else {
                // Fall back to default
                initialView = this.config.MAP_INITIAL_VIEW;
                initialZoom = this.config.MAP_INITIAL_ZOOM;
            }

            // Get MapLibre style URL for current theme
            const styleUrl = ThemeManager.getStyleUrlForCurrentTheme();

            // Create native MapLibre GL map
            this.state.map = new maplibregl.Map({
                container: 'map',
                style: styleUrl,
                center: [initialView[1], initialView[0]], // MapLibre uses [lng, lat]
                zoom: initialZoom,
                maxZoom: this.config.MAP_MAX_ZOOM,
                attributionControl: false,
                dragPan: false, // Disable initially, re-enable without inertia below
                // Brief native symbol fades keep filtering and map movement smooth.
                fadeDuration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 150
            });

            // Re-enable drag pan without inertia (momentum after releasing)
            this.state.map.dragPan.enable({
                maxSpeed: 0
            });

            // Attribution is displayed in about.html instead of on the map

            // Add zoom control (navigation control)
            const navControl = new maplibregl.NavigationControl({
                showCompass: true,
                showZoom: true,
                visualizePitch: true
            });
            this.state.map.addControl(navControl, 'bottom-right');

            // The compass turns the map back at the speed of its other moves
            // The compass button resets bearing and pitch to 0
            const compassButton = document.querySelector('.maplibregl-ctrl-compass');
            if (compassButton) {
                compassButton.addEventListener('click', (e) => {
                    e.stopPropagation();
                    e.preventDefault();
                    this.state.map.easeTo({
                        bearing: 0,
                        pitch: 0,
                        duration: Motion.MAP_MS
                    });
                }, true); // Use capture to intercept before MapLibre's handler
            }

            // Initialize MapManager with the MapLibre map. Marker colors are
            // derived live from each emoji (TagColorManager.getColorForEmoji), so
            // there's no color map to feed in.
            MapManager.init(this.state.map);

            // Create debug container for DOM-based debug overlay
            const mapContainer = this.state.map.getContainer();
            this.state.debugContainer = document.createElement('div');
            this.state.debugContainer.id = 'debug-overlay';
            this.state.debugContainer.style.position = 'absolute';
            this.state.debugContainer.style.top = '0';
            this.state.debugContainer.style.left = '0';
            this.state.debugContainer.style.width = '100%';
            this.state.debugContainer.style.height = '100%';
            this.state.debugContainer.style.pointerEvents = 'none';
            this.state.debugContainer.style.zIndex = '1000';
            mapContainer.appendChild(this.state.debugContainer);

            // Create a promise that resolves once the map is ready to show
            // markers. We resolve as soon as the base vector tiles for the
            // initial viewport have loaded (geography is painted → no markers
            // over a blank/ocean background) WITHOUT waiting for the map's full
            // `load` event. (Labels render locally via TinySDF from the Inter
            // webfont — there are no glyph PBF downloads to wait on — but the
            // full `load` still trails tile availability.)
            this.state.mapLoadPromise = new Promise((resolve, reject) => {
                const map = this.state.map;
                let resolved = false;

                const onReady = () => {
                    if (resolved) return;
                    resolved = true;
                    map.off('sourcedata', onSourceData);
                    map.off('load', onReady);

                    // Adjust the initial view so the visible center (accounting for filter panel)
                    // ends up at the desired initial view coordinates (from URL params or default)
                    const desiredVisibleCenter = { lat: initialView[0], lng: initialView[1] };
                    ViewportManager.adjustMapToVisibleCenter(map, desiredVisibleCenter, false);

                    // Load emoji images and set up WebGL marker interactions.
                    // Emoji images are warmed asynchronously after both the map
                    // and Phase-1 data are ready, before the first marker render.
                    MapManager.setupMarkerInteractions();

                    // Give the sheet the map instance (popupopen/popupclose firing)
                    Sheet.setMap(map);

                    // Fade in the map container
                    const mapContainerEl = document.getElementById('map-container');
                    if (mapContainerEl) {
                        mapContainerEl.classList.add('map-loaded');
                    }

                    resolve();
                };

                // Fire as soon as the base source's viewport tiles are all in.
                const onSourceData = (e) => {
                    if (e.sourceId === 'protomaps' && e.isSourceLoaded && map.isStyleLoaded()) {
                        onReady();
                    }
                };
                map.on('sourcedata', onSourceData);

                // Fallback: the full `load` event always resolves us, covering
                // edge cases (e.g. no tiles for the viewport, or sourcedata
                // already fired before this handler attached).
                map.on('load', onReady);

                // Without its style the map never loads. Tiles that fail are not
                // fatal: the map then loads without them.
                map.on('error', ({ error }) => {
                    if (!resolved && !map.isStyleLoaded() && /map-style/.test(error?.url || '')) reject(error);
                });
            });

            // Handle popup open events (custom event fired by MapManager or Sheet)
            this.state.map.on('popupopen', (e) => {
                const { locationKey, popup, lngLat } = e;
                if (locationKey) {
                    this.state.selectedLocationKey = locationKey;

                    // The push below runs before the deferred fit-pan, so the
                    // history entry always stores the PRE-pan camera. On
                    // restore the map jumps back to that camera, so the
                    // fit-pan must re-run (instantly) or the popup reopens
                    // cut off. Capture the flag now — it may clear before rAF.
                    const restoring = HistoryManager.isRestoring();
                    if (!restoring) Motion.openPopup(popup);
                    if (!popup && Utils.isMobileLayout()) {
                        // Bottom sheet (mobile) — pan marker to visible area above the sheet
                        requestAnimationFrame(() => this._centerAboveSheet(lngLat, restoring ? 0 : Motion.MAP_MS));
                    } else {
                        // Desktop popup — measure and pan to fit
                        requestAnimationFrame(() => {
                            const popupElement = popup.getElement();
                            if (!popupElement) return;

                            const contentElement = popupElement.querySelector('.maplibre-popup-content');
                            const actualWidth = contentElement ? contentElement.offsetWidth : popupElement.offsetWidth;
                            const actualHeight = contentElement ? contentElement.offsetHeight : popupElement.offsetHeight;

                            const panOffset = ViewportManager.calculatePopupPanOffset(
                                this.state.map,
                                lngLat,
                                actualHeight,
                                actualWidth
                            );

                            if (panOffset) {
                                this.state.map.panBy([-panOffset.panX, -panOffset.panY], { animate: !restoring, duration: Motion.MAP_MS });
                            }
                        });
                    }

                    // Re-run search to update the UI with the selected location
                    this.performSearch(this._getCurrentSearchTerm());

                    // From card to card is one visit: "back" leads out of it, not through all of them
                    if (ListView.isStepping()) HistoryManager.replace(); else HistoryManager.push();
                }
            });

            this.state.map.on('moveend', () => {
                // The map is created in parallel with the data load and fires
                // moveend (e.g. from the initial adjustMapToVisibleCenter) before
                // the data-dependent modules (MarkerController/FilterPanelUI) are
                // ready. Skip during init — the explicit filterAndDisplayEvents()
                // at the end of init() performs the first render.
                if (this.state.isInitialLoad) return;
                if (DataLoader.viewPending) {
                    this.filterAndDisplayEvents();
                    return;
                }
                const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
                const run = () => {
                    if (FP) FP.mark('fp:moveend:start');
                    this.updateVisibleItems();
                    if (FP) {
                        FP.mark('fp:moveend:visibleItems');
                        FP.measure('fp:moveend:updateVisibleItems', 'fp:moveend:start', 'fp:moveend:visibleItems');
                    }
                    MarkerController.refreshLabelsForViewport();
                    if (FP) {
                        FP.mark('fp:moveend:labels');
                        FP.measure('fp:moveend:refreshLabels', 'fp:moveend:visibleItems', 'fp:moveend:labels');
                    }
                    clearTimeout(this._moveendSearchTimeout);
                    this._moveendSearchTimeout = setTimeout(() => {
                        this.performSearch(this._getCurrentSearchTerm());
                    }, 150);
                    this.updateDebugOverlay();
                };
                if (FP) FP.wrap('moveend', run); else run();
            });

            // Handle popup close events (custom event fired by MapManager)
            this.state.map.on('popupclose', (e) => {
                const { locationKey } = e;
                if (!locationKey) return;

                if (this.state.selectedLocationKey === locationKey) {
                    this.state.selectedLocationKey = null;
                    // Re-run search to update the UI and remove the selected location
                    this.performSearch(this._getCurrentSearchTerm());

                    HistoryManager.push();
                }
            });
        },

        /**
         * Initialize the MarkerController module
         * Sets up marker creation, updating, and lifecycle management
         * @memberof App
         */
        initMarkerController() {
            // Initialize MarkerController with provider objects
            MarkerController.init({
                appState: this.state,
                filterProvider: {
                    // Saved events are shown whatever the filters say
                    getTagStates: () => SavedView.isOpen() ? {} : FilterPanelUI.getTagStates(),
                    getSelectedDates: () => this.state.datePickerInstance.selectedDates
                },
                eventProvider: {
                    getForceDisplayEventId: () => this.state.forceDisplayEventId,
                    setForceDisplayEventId: (id) => { this.state.forceDisplayEventId = id; }
                }
            });
        },

        /**
         * Initialize the filter panel UI and search functionality
         * Sets up SearchManager, FilterManager, and FilterPanelUI with callbacks
         * @memberof App
         */
        /**
         * Initialize SearchManager + FilterManager. These only need appState/
         * config (no loaded data), so they run in _startMap — BEFORE the map can
         * fire a moveend→performSearch. Initializing them late (after the data
         * load) left a window on slow connections where a search ran against a
         * not-yet-initialized SearchManager (null appState).
         * @memberof App
         */
        initSearchAndFilterManagers() {
            SearchManager.init({
                appState: this.state
            });
            FilterManager.init({
                appState: this.state,
                config: this.config
            });
        },

        initFilterPanelUI() {
            FilterPanelUI.init({
                allAvailableTags: this.state.allAvailableTags,
                tagDescendantsOf: this.state.tagDescendantsOf,
                tagParentsOf: this.state.tagParentsOf,
                tagChildrenOf: this.state.tagChildrenOf,
                structuralFormatTags: this.state.structuralFormatTags,
                neighborhoodTags: this.state.neighborhoodTags,
                tagEmojiMap: this.state.tagEmojiMap,
                initialGlobalFrequencies: this.state.tagFrequencies,
                resultsContainerDOM: this.elements.resultsContainer,
                onFilterChangeCallback: (datesChanged = false) => {
                    if (datesChanged) UIManager.syncTimes();
                    const wasInSaved = SavedView.isOpen();
                    SavedView.leave();
                    this._requestFilterUpdate(datesChanged || wasInSaved);
                    HistoryManager.push();
                },
                onSearchResultClick: (result) => this.handleSearchResultClick(result),
                performSearch: (term) => this.performSearch(term),
                getSearchTerm: () => this._getCurrentSearchTerm(),
                getVisibleTagFrequencies: () => this.state.visibleTagFrequencies,
                getEventFilterTags: event => Utils.eventFilterTags(event, this.state.locationsByLatLng[event.locationKey]),
                colorProvider: {
                    assignColorToTag: (tag) => TagColorManager.assignColorToTag(tag),
                    unassignColorFromTag: (tag) => TagColorManager.unassignColorFromTag(tag)
                }
            });
            const placesOf = events => [...new Set(events.map(event => event.locationKey))];
            const covered = () => !Sheet.isOpen() ? {} : Utils.isMobileLayout() ? { bottom: window.innerHeight * Sheet.getCurrentSnap() }
                : { left: document.getElementById('sheet').offsetWidth };
            // Moves the map to where these events are, beside or above the open sheet
            const showOnMap = events => ViewportManager.fitToLocations(this.state.map, placesOf(events), covered());
            FilterPanelUI.setAppProviders({
                getSelectedLocationKey: () => this.state.selectedLocationKey,
                getEvent: id => this.state.eventsById[id],
                getLocation: key => this.state.locationsByLatLng[key],
                getMissingParts: () => DataLoader.missingParts(),
                getClose: () => this._closeMatches(),
                showOnMap
            });
            FilterPanelUI.render([]); // Render with empty results initially

            // Initialize PopupContentBuilder for creating marker popups
            const placeOf = event => this.state.locationsByLatLng[event.locationKey];
            PopupContentBuilder.init({
                getFound: event => {
                    if (!this._isByInterest()) return undefined;
                    const found = Interests.foundIn(event, placeOf(event)), isOne = Interests.selection().length === 1;
                    return { ...found, paperOf: wanted => isOne ? '' : InterestLook.paperOf(found.of.get(wanted)) }; // that of one is on the page, see InterestLook.paint
                },
                createInteractiveTagButton: (tag) => FilterPanelUI.createInteractiveTagButton(tag),
                hierarchyTagsSet: this.state.hierarchyTagsSet,
                tagEmojiMap: this.state.tagEmojiMap,
                tagIconMap: this.state.tagIconMap,
                getDebugMode: () => this.state.debugMode
            });

            ListView.init({
                // Only events within the current map window (re-filtered on every
                // pan via updateVisibleItems), sorted by distance + capped in render.
                getMatchingEvents: () => this.state.currentlyVisibleMatchingEvents,
                getAllMatchingEvents: () => this.state.currentlyMatchingEvents,
                showOnMap,
                // The button says which hours; that these go too, it does not
                getNote: () => SavedView.isOpen() ? SavedView.getNote() : TimeSelector.hasHours() && !FomoQueries.active()
                    ? { text: 'Multi-day events without listed hours are hidden.', label: 'Show any time', action: TimeSelector.showAny } : null,
                getClose: () => this._closeMatches(),
                isBest: event => this._isByInterest() && Interests.isBest(event, placeOf(event)),
                getWhy: event => this._isByInterest() ? Interests.reasonsFor(event, placeOf(event))
                    .map(({ text, interest }) => ({ text, paper: Interests.selection().length > 1 ? InterestLook.paperOf(interest) : '' })) : [],
                getLocationInfo: (key) => this.state.locationsByLatLng[key],
                getLocationDistances: () => this.state.locationDistances,
                getVisibleCenter: () => this.state.visibleCenter || ViewportManager.getVisibleCenter(),
                getContainer: () => document.getElementById('results-container'),
                getAreaName: (key) => NeighborhoodSelector.smallestArea(this.state.locationsByLatLng[key]?.tags),
                getDays: () => UIManager.getDays(),
                getSaved: SavedView.list
            });
            SavedView.init({
                getState: () => this.state,
                getSearchTerm: () => this.elements.omniSearchInput.value,
                setSearchTerm: term => { this.elements.omniSearchInput.value = this.state.searchTerm = term; },
                render: () => this.updateFilteredEventList(),
                showOnMap,
                isOnMap: events => ViewportManager.areInView(this.state.map, placesOf(events), covered()),
                announce: SearchController.announceFilterResult
            });
            const TIMES_MS = 30 * 1000;
            setInterval(() => {
                if (document.visibilityState !== 'visible') return;
                ListView.refreshTimes();
                PopupContentBuilder.refreshTimes();
            }, TIMES_MS);

            // The sheet hosting the list view / search results. Whenever its
            // browse content newly becomes visible (open / snap up / detail
            // dismissed), re-render the panel so the (otherwise skipped) list
            // view populates.
            if (typeof Sheet !== 'undefined') {
                ScreenKeyboard.init();
                Sheet.init({
                    onToggle: (open, { opened } = {}) => {
                        // Events may have come after the last render
                        if (open && DataLoader.viewPending) this.filterAndDisplayEvents();
                        else if (open) FilterPanelUI.rerender();
                        this._updateListLabel();
                        if (open && !opened) ListView.showOpened();
                        setTimeout(() => MapManager.refreshPromotedMarkers(), 300);
                    },
                    // The map it uncovers needs its names: once it is there (sheet.css, 0.42s)
                    onSnap: () => {
                        this._keepOpenPlaceInView();
                        setTimeout(() => MapManager.refreshPromotedMarkers(), 450);
                    },
                    getSteps: ListView.steps,
                    getBrowseName: () => SavedView.isOpen() ? 'Saved' : this.state.searchTerm.trim() ? 'Results' : 'List'
                });
            }
        },

        /** Phones: puts a place in the middle of the map that the open sheet leaves free. */
        _centerAboveSheet({ lng, lat }, duration) {
            const { filterPanelHeight } = ViewportManager.getFilterPanelDimensions();
            const sheetHeight = window.innerHeight * Math.max(Sheet.getCurrentSnap(), Sheet.SNAP_PEEK);
            this.state.map.easeTo({ center: [lng, lat], offset: [0, (filterPanelHeight - sheetHeight) / 2], duration });
        },

        /** A sheet pulled up over the place its card is about takes the map along. */
        _keepOpenPlaceInView() {
            const MARKER_ROOM = 30;
            const key = Sheet.getCurrentLocationKey(), at = key && key === this.state.selectedLocationKey && Utils.parseLocationKey(key);
            if (!at) return;
            const { map } = this.state, height = window.innerHeight;
            const y = map.getContainer().getBoundingClientRect().top + map.project([at.lng, at.lat]).y;
            const wasInView = y > 0 && y < height * (1 - Sheet.SNAP_PEEK);
            if (wasInView && y > height * (1 - Sheet.getCurrentSnap()) - MARKER_ROOM) this._centerAboveSheet(at, 300);
        },

        /**
         * Keep the locations whose venue or one of whose events the search finds
         * @memberof App
         * @param {Object} filteredLocations - Locations with events after tag/date filtering
         * @returns {Object} Filtered locations matching the search term
         * @private
         */
        _applySearchTermFilter(filteredLocations) {
            const matches = SearchManager.matcher(this.state.searchTerm);
            if (!matches) return filteredLocations;
            return Object.fromEntries(Object.entries(filteredLocations)
                .filter(([key, events]) => matches.location(key) || events.some(matches.event)));
        },

        /**
         * Filter events by tags and display them on the map
         * Updates matching events, groups by location, and updates markers
         * @memberof App
         * @param {Object} [options={}] - Optional configuration
         */
        _requestFilterUpdate(datesChanged = false, { isQuiet = false } = {}) {
            FomoQueries.invalidate();
            PopupContentBuilder.syncFormatChips();
            this._updateFilterButtons();
            this._pendingDateUpdate = this._pendingDateUpdate || datesChanged;
            const status = document.getElementById('filter-update-status');
            if (status && !isQuiet) status.hidden = false;
            this._isUpdateSaid = this._isUpdateSaid || !isQuiet;
            if (this._filterUpdateQueued) return;
            this._filterUpdateQueued = true;
            // Allow the selected control and status to paint first. Read the
            // latest state when this runs, not a snapshot of the first click.
            requestAnimationFrame(() => setTimeout(() => {
                this._filterUpdateQueued = false;
                const updateDates = this._pendingDateUpdate;
                this._pendingDateUpdate = false;
                try {
                    if (updateDates) this.updateFilteredEventList();
                    else this.filterAndDisplayEvents();
                } finally {
                    if (status) status.hidden = true;
                }
                if (this._isUpdateSaid) SearchController.announceFilterResult(this._countText());
                this._isUpdateSaid = false;
            }, 0));
        },

        /** Show Clear while a filter other than the dates is on, and Save while an interest can hold those that are. */
        _updateFilterButtons() {
            const clear = document.getElementById('clear-filters-btn'), save = document.getElementById('save-filters-btn');
            if (clear) clear.hidden = !FilterPanelUI.hasBarFilters();
            if (save) save.hidden = !OwnRow.canSave();
        },

        filterAndDisplayEvents(options = {}) {
            // Run every step synchronously; the generator's yields are split
            // points only _filterAndDisplayEventsYielding pauses at.
            for (const _step of this._filterAndDisplaySteps(options)) { /* no pause */ }
        },

        /**
         * filterAndDisplayEvents for the first render: the same steps in the
         * same order, with a yield to the main thread at each split point, and
         * the matching events' discovery scores computed ahead of the marker
         * render in ~8 ms slices (DiscoveryRanking caches them per event, so
         * the render then reads cached values). Only init() uses this — later
         * calls stay synchronous so a render can never interleave with another.
         * @returns {Promise<void>}
         * @private
         */
        async _filterAndDisplayEventsYielding(options = {}) {
            for (const step of this._filterAndDisplaySteps(options)) {
                if (step && step.prewarm) await this._prewarmDiscoveryScores(step.prewarm);
                await DataManager.yieldToMain();
            }
        },

        /**
         * Compute (and cache) discovery scores for events about to render, in
         * ~8 ms slices. Rendering reads the cached values (same inputs, same
         * results); anything not prewarmed is scored during the render as before.
         * @param {Array<Object>} events
         * @param {Function} [stop] - checked between slices; true ends early
         * @private
         */
        async _prewarmDiscoveryScores(events, stop) {
            const locations = this.state.locationsByLatLng;
            let sliceStart = performance.now();
            for (let i = 0; i < events.length; i++) {
                DiscoveryRanking.details(events[i], locations[events[i].locationKey]);
                if ((i & 63) === 63 && performance.now() - sliceStart >= 8) {
                    await DataManager.yieldToMain();
                    if (stop && stop()) return;
                    sliceStart = performance.now();
                }
            }
        },

        /**
         * The body of filterAndDisplayEvents as a generator. Each `yield` comes
         * after a step whose results the following steps read (counts, then
         * matching/visible sets, then markers, then the panel);
         * `yield {prewarm}` hands over the events the marker render will score.
         * @private
         */
        *_filterAndDisplaySteps(options = {}) {
            // Show the events of these dates that are loaded; each later merge
            // renders again until all of them are.
            this._datesIncomplete = !DataLoader.selectedDatesReady();
            if (DataLoader.viewPending) {
                DataLoader.viewPending = false;
                // Labels are cached by filters and dates, not by data.
                MarkerController.invalidateLabels();
                this.updateFilteredEventList({ skipDisplay: true });
                FilterPanelUI.refreshAvailableTags({
                    allAvailableTags: this.state.allAvailableTags,
                    initialGlobalFrequencies: this.state.tagFrequencies
                });
            }
            if (!this.state.datePickerInstance) {
                console.warn("filterAndDisplayEvents called before datePicker is initialized.");
                return;
            }

            const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
            if (FP) FP.mark('fp:fade:start');

            // Find any open popup
            const openPopupInfo = MarkerController.findOpenPopup();
            const openPopup = openPopupInfo?.popup;

            const selectedDates = this.state.datePickerInstance.selectedDates;
            // A lone start date (mid range-pick) is treated as a single-day
            // range, so only bail when nothing is selected at all.
            if (selectedDates.length < 1) {
                return;
            }

            const currentTagStates = FilterPanelUI.getTagStates();
            this._updateFilterButtons();

            // Facet counts use dates + every other facet, across the whole map:
            // topics honour the venue types and conditions that are chosen, and vice versa,
            // see Utils.tagGroup. Deduplication and ancestor counts live in each selector.
            const tagMatches = FilterManager.filterEventsByTags(
                currentTagStates, this.state.allEventsFilteredByDate || []);
            const areaMatches = tagMatches.filter(event =>
                NeighborhoodSelector.matches(event, this.state.locationsByLatLng[event.locationKey]));
            const formatMatches = tagMatches.filter(FormatSelector.matches);
            const selectorEvents = (this.state.allEventsFilteredByDate || []).filter(event =>
                FormatSelector.matches(event) && NeighborhoodSelector.matches(event, this.state.locationsByLatLng[event.locationKey]));
            const chosenTags = Object.entries(currentTagStates).filter(([, state]) => state !== 'unselected');
            const withoutOwn = new Map([...new Set(chosenTags.map(([tag]) => Utils.tagGroup(tag)))].map(group =>
                [group, FilterManager.filterEventsByTags(Object.fromEntries(chosenTags.filter(([tag]) => Utils.tagGroup(tag) !== group)), selectorEvents)]));
            const selectorMatches = FilterManager.filterEventsByTags(currentTagStates, selectorEvents);
            TagSelector.updateCounts(selectorMatches, this.state.locationsByLatLng, withoutOwn);
            VenueSelector.updateCounts(selectorMatches, this.state.locationsByLatLng, withoutOwn);
            FormatSelector.updateCounts(areaMatches);
            NeighborhoodSelector.updateCounts(formatMatches, this.state.locationsByLatLng);
            const allMatchingEventsFlatList = SavedView.collect() ?? FomoQueries.currentViewEvents() ?? areaMatches.filter(FormatSelector.matches);

            if (FP) {
                FP.mark('fp:fade:byTags');
                FP.measure('fp:fade:filterByTags', 'fp:fade:start', 'fp:fade:byTags');
            }
            yield;

            // Store the computed lists in the state for use by other functions like search
            this.state.currentlyMatchingEvents = allMatchingEventsFlatList;

            // Group events by location
            const filteredLocations = FilterManager.groupEventsByLocation(allMatchingEventsFlatList);
            this.state.currentlyMatchingLocationKeys = new Set(Object.keys(filteredLocations));
            this.state.currentFilteredLocations = filteredLocations;

            if (FP) {
                FP.mark('fp:fade:grouped');
                FP.measure('fp:fade:groupByLoc', 'fp:fade:byTags', 'fp:fade:grouped');
            }

            // After updating all matching items, update the visible subset as well.
            this.updateVisibleItems();

            if (FP) {
                FP.mark('fp:fade:viewport');
                FP.measure('fp:fade:updateVisibleItems', 'fp:fade:grouped', 'fp:fade:viewport');
            }
            yield { prewarm: allMatchingEventsFlatList };

            // Update open popup/bottom sheet content if there is one
            if (openPopupInfo) {
                MarkerController.updateOpenPopupContent(openPopup);
            }

            // Apply search term filter for marker display
            const locationsToDisplay = this._applySearchTermFilter(filteredLocations);

            MarkerController.displayEventsOnMap(locationsToDisplay);

            if (FP) {
                FP.mark('fp:fade:markers');
                FP.measure('fp:fade:displayOnMap', 'fp:fade:viewport', 'fp:fade:markers');
            }
            yield;

            FilterPanelUI.updateView(allMatchingEventsFlatList);

            if (FP) {
                FP.mark('fp:fade:end');
                FP.measure('fp:fade:updateView-wall', 'fp:fade:markers', 'fp:fade:end');
            }
        },

        /**
         * Update the visible items based on current map viewport
         * Calculates viewport bounds, distances, and filters events by visibility
         * @memberof App
         */
        updateVisibleItems() {
            if (!this.state.map) return;

            // Viewport bounds + per-location haversine distances depend only on
            // the camera (center/zoom/bearing/pitch), the window/panel size, and
            // the set of locations — NOT on tag filters. Recomputing them on
            // every tag toggle re-runs a haversine over all ~2400 locations for
            // nothing (~2.3ms). Cache by a view signature and reuse when the map
            // hasn't moved; moveend/resize/Phase-2-load change the signature and
            // force a fresh compute.
            const m = this.state.map;
            const c = m.getCenter();
            const viewSig = [
                c.lng.toFixed(6), c.lat.toFixed(6),
                m.getZoom().toFixed(4), m.getBearing().toFixed(2), m.getPitch().toFixed(2),
                window.innerWidth, window.innerHeight,
                Object.keys(this.state.locationsByLatLng).length,
                this.state.isInitialLoad ? 1 : 0,
                OwnRow.isShown() // it takes a strip of the map on phones
            ].join('|');

            let viewportData;
            if (this._viewportCache && this._viewportCache.sig === viewSig) {
                viewportData = this._viewportCache.data;
            } else {
                viewportData = ViewportManager.updateViewportCalculations(
                    m,
                    this.state.locationsByLatLng,
                    this.state.isInitialLoad
                );
                if (!viewportData) return;
                this._viewportCache = { sig: viewSig, data: viewportData };
            }

            if (!viewportData) return;

            // Update state with calculated values
            this.state.visibleCenter = viewportData.visibleCenter;
            this.state.locationDistances = viewportData.locationDistances;

            // Use FilterManager to filter by viewport
            const viewportResults = FilterManager.filterEventsByViewport(
                this.state.currentlyMatchingEvents,
                viewportData.bounds,
                viewportData.visibleCenter,
                viewportData.locationDistances
            );

            this.state.currentlyVisibleMatchingEvents = viewportResults.visibleEvents;
            this.state.currentlyVisibleMatchingLocationKeys = viewportResults.visibleLocationKeys;
            this.state.visibleTagFrequencies = viewportResults.visibleTagFrequencies;
            this._updateListLabel();
        },

        /** Say on the button that opens the list, and in the headline, what is in it. */
        _updateListLabel() {
            const text = this._countText();
            SavedView.paint();
            Sheet.setListLabel(this.state.searchTerm.trim() ? 'Search results' : text);
            Headline.update(text);
        },

        /** "353 events", or how many are elsewhere when the map shows none. */
        _countText() {
            const saved = SavedView.countText();
            if (saved) return saved;
            // An open list leaves out what it covers itself, down to nothing
            const inView = (Sheet.isBrowseVisible() ? ListView.total() : null) ?? ListView.count();
            const count = inView || ListView.count(this.state.currentlyMatchingEvents);
            if (!count) return 'No events';
            return `${count.toLocaleString('en-US')} ${count === 1 ? 'event' : 'events'}${inView ? '' : ' elsewhere'}`;
        },

        /**
         * Update debug visualization overlay
         * Delegates to ViewportManager for rendering
         * @memberof App
         */
        updateDebugOverlay() {
            ViewportManager.updateDebugOverlay(
                this.state.map,
                this.state.debugContainer,
                this.state.debugMode
            );
        },

        /**
         * A link to the current map view, dates and filters
         * @returns {string}
         * @private
         */
        _currentViewUrl() {
            // Get current visible center (accounting for filter panel) and zoom
            const center = ViewportManager.calculateVisibleCenter(this.state.map) || this.state.map.getCenter();
            const { selectedTags, requiredTags, forbiddenTags } = Utils.partitionTagStates(FilterPanelUI.getTagStates());
            const params = {
                lat: center.lat,
                lng: center.lng,
                zoom: this.state.map.getZoom(),
                tags: selectedTags,
                requiredTags,
                excludedTags: forbiddenTags,
                interests: Interests.selection()?.map(id => Interests.toLinkValue(Interests.get(id))),
                formats: FormatSelector.selection(),
                neighborhoods: NeighborhoodSelector.selection(),
                time: TimeSelector.linkValue()
            };
            const selectedDates = this.state.datePickerInstance?.selectedDates || [];
            if (selectedDates.length >= 2) {
                params.start = selectedDates[0];
                params.end = selectedDates[1];
            }
            return FomoQueries.shareUrl() || URLParams.generateShareUrl(params);
        },

        /**
         * Share or copy a link to the current view
         */
        shareCurrentView() {
            try {
                // Share sheet on phones, clipboard elsewhere
                ShareLink.share({ url: this._currentViewUrl(), title: document.title });
            } catch (error) {
                console.error('Error generating share URL:', error);
                ToastNotifier.showToast('Could not make a link to this view', 'error', 3000);
            }
        }
    };

    App.init();
});
