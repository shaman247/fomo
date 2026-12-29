/**
 * DataLoader Module
 *
 * Downloads the exported data files and keeps the app state built from them:
 *
 * 1. loadInitial(): the files the first render needs.
 * 2. loadRest(): every other date, the descriptions and whatever failed before.
 * 3. backgroundRefresh(): newer files for a session that started from the
 *    on-device snapshot (DataCache) or stayed open for hours.
 *
 * DataManager turns downloaded files into state; the App renders it when this
 * module calls back. Methods are looked up on the object, so a test can replace
 * one step of a load.
 *
 * @module DataLoader
 */
const DataLoader = {
    // Tail chunks to download for the first render when the requested dates have
    // no day file (a day range past the day files, or an export that is days
    // old). The rest of those dates fills in from loadRest().
    FIRST_TAIL_CHUNKS: 2,
    MAX_DOWNLOADS: 4,
    // backgroundRefresh: past the HTTP cache (see _fetchFreshSnapshot), and behind
    // the map tiles and whatever else the visitor is waiting for.
    REFRESH_FETCH: { cache: 'no-cache', priority: 'low' },

    /** @type {Object} the App's state (shared reference) */
    state: null,
    /** @type {Object} the App's config (shared reference) */
    config: null,
    /**
     * @type {Object}
     * onMerged(): more data is in the state (never called while it is half merged).
     * onReplaced(): backgroundRefresh() swapped in a new dataset.
     * onStatus(status, percent): 'dates' (the selected dates are still arriving),
     *   'background' (other dates are), 'done', or 'missing' (see missingParts()).
     */
    callbacks: null,

    /** Merged data the last render did not include; the next render consumes it. */
    viewPending: false,

    init({ state, config, callbacks }) {
        this.state = state;
        this.config = config;
        this.callbacks = callbacks;
        this._sessionHashes = new Map();      // url -> hash of each file fetched this session
        this._cachePutPromises = [];
        this._locationLoads = new Map();      // location file -> promise, shared by the tail chunks
        this._mergedLocations = new Set();
        this._descriptionMaps = new Map();    // chunk -> descriptions waiting for their events
        this._loadedDescriptions = new Set(); // chunks
        this._tailStarts = new Map();         // chunk -> first date in it, see _chunksForDates
        this._organizersLoaded = false;
    },

    // ========================================
    // CHUNKS AND DATES
    // ========================================

    // Tail partitions share one venue payload to avoid repeated transfers.
    _locationChunk(chunk) {
        return /^remainder\d+$/.test(chunk) ? 'remainder' : chunk;
    },

    _chunkUrl(kind, chunk) {
        const dir = this.config.DATA_DIR;
        return kind === 'locations' ? `${dir}locations.${this._locationChunk(chunk)}.json`
            : kind === 'descriptions' ? `${dir}events.${chunk}.desc.json` : `${dir}events.${chunk}.json`;
    },

    _tailChunks(manifest) {
        return Array.isArray(manifest?.remainderChunks) ? manifest.remainderChunks : [this.config.REMAINDER_CHUNK];
    },

    /**
     * Every chunk that can hold a current event. The day file of a day that is
     * over is left out: its events that go on are in the tail as well.
     */
    _dataChunks(manifest) {
        const first = this.state.firstDayStr || '';
        const days = (manifest?.days || []).flatMap((day, i) => (day >= first ? [`day${i}`] : []));
        return [...days, ...this._tailChunks(manifest)];
    },

    /**
     * The chunks that hold every event between two dates (YYYY-MM-DD). A date
     * with a day file needs only that file; any other date needs the tail.
     *
     * manifest.chunkDates gives each tail chunk's [first, last] date; chunks with
     * the shortest range come first, because they hold most of the events that
     * happen only on the requested dates. Exports without it sort the tail by the
     * events' first date, so a chunk that starts after `end` ends the search. Its
     * start is known only once it is loaded (_noteTailStart).
     */
    _chunksForDates(start, end = start) {
        const manifest = this.state.manifest;
        const days = manifest?.days || [];
        const chunks = days.flatMap((day, i) => day >= start && day <= end ? [`day${i}`] : []);
        const dayCount = Math.round((Date.parse(end) - Date.parse(start)) / 86400000) + 1;
        if (chunks.length === dayCount) return chunks;

        const tail = this._tailChunks(manifest);
        const ranges = manifest?.chunkDates;
        if (ranges) {
            const from = days.includes(start)
                ? new Date(Date.parse(days[days.length - 1]) + 86400000).toISOString().slice(0, 10) : start;
            const length = chunk => (ranges[chunk] ? Date.parse(ranges[chunk][1]) - Date.parse(ranges[chunk][0]) : Infinity);
            return chunks.concat(tail
                .filter(c => !ranges[c] || (ranges[c][0] <= end && ranges[c][1] >= from))
                .sort((a, b) => length(a) - length(b)));
        }
        const starts = tail.map(c => this._tailStarts.get(c));
        const known = starts.filter(Boolean);
        const sorted = known.every((day, i) => !i || known[i - 1] <= day);
        const past = sorted ? starts.findIndex(day => day > end) : -1;
        return chunks.concat(past < 0 ? tail : tail.slice(0, past));
    },

    _noteTailStart(chunk, events) {
        const dates = (events?.[0]?.occurrences || []).map(occurrence => occurrence[0]).filter(Boolean);
        if (dates.length && this._locationChunk(chunk) !== chunk) {
            this._tailStarts.set(chunk, dates.reduce((a, b) => (a < b ? a : b)));
        }
    },

    _isLoaded(chunk) {
        return this.state.loadedChunks.has(chunk);
    },

    _selectedDateChunks() {
        const dates = this.state.datePickerInstance?.selectedDates || [];
        if (!dates.length) return [];
        const last = new Date(dates[1] || dates[0]);
        // Late hours include what starts after midnight, which is in the next day's file
        if (typeof TimeSelector !== 'undefined' && TimeSelector.runsPastMidnight()) last.setDate(last.getDate() + 1);
        return this._chunksForDates(URLParams.formatDate(dates[0]), URLParams.formatDate(last));
    },

    /** Whether every event of the dates in the date picker is loaded. */
    selectedDatesReady() {
        return this._selectedDateChunks().every(chunk => this._isLoaded(chunk));
    },

    // ========================================
    // FILES
    // ========================================

    /**
     * Load one data file for the current render generation: from the
     * DataCache snapshot in cache mode, from the network (with write-
     * through into the cache) otherwise. A cache miss falls back to the
     * network for that file; the background refresh reconciles shortly.
     * @param {string} url - fetch path, e.g. 'data/events.day0.json'
     * @param {{quiet?: boolean}} [options] - quiet: the caller reports failures
     * @returns {Promise<Object>} parsed JSON
     */
    async _loadDataFile(url, options) {
        if (this.state.dataFromCache) {
            const entry = await DataCache.read(url);
            if (entry) return entry.data;
            console.warn(`DataCache miss for ${url}; fetching from network.`);
            return (await DataManager.fetchDataHashed(url, undefined, { cache: 'no-cache' }, undefined, options)).data;
        }
        // A schema reset must not refill IndexedDB with stale HTTP-cached JSON.
        // The cache stores the response bytes (a cheap copy), not the parsed data.
        const { data, bytes, hash } = await DataManager.fetchDataHashed(url, undefined, { cache: 'no-cache' }, undefined, options);
        this._sessionHashes.set(url, hash);
        this._cachePutPromises.push(DataCache.put(url, bytes, hash));
        return data;
    },

    /** A chunk's events together with the venues they need. */
    async _loadChunk(chunk) {
        const locationsUrl = this._chunkUrl('locations', chunk);
        if (!this._locationLoads.has(locationsUrl)) {
            const load = this._loadDataFile(locationsUrl, { quiet: true });
            this._locationLoads.set(locationsUrl, load);
            // The next chunk that needs a file that failed downloads it again.
            load.catch(() => this._locationLoads.delete(locationsUrl));
        }
        const [events, locations] = await Promise.all([
            this._loadDataFile(this._chunkUrl('events', chunk), { quiet: true }),
            this._locationLoads.get(locationsUrl)
        ]);
        this._noteTailStart(chunk, events);
        return { chunk, events: events || [], locations: locations || [], locationsUrl };
    },

    /** The venues in these chunks that are not in the state yet. */
    _newLocations(chunks) {
        return chunks.flatMap(({ locations, locationsUrl }) => {
            if (this._mergedLocations.has(locationsUrl)) return [];
            this._mergedLocations.add(locationsUrl);
            return locations;
        });
    },

    /** State fields built from the tag files. */
    _taxonomy(tagConfig, tagHierarchy) {
        const maps = DataManager.buildTagHierarchyMaps(tagHierarchy || { tags: [], keywords: [] });
        const geotags = tagConfig?.geotags || [];
        return {
            tagConfig: tagConfig || {},
            geotagsSet: new Set(geotags.map(tag => tag.toLowerCase())),
            hierarchyTagsSet: maps.hierarchyTagsSet,
            tagDescendantsOf: maps.descendantsOf,
            tagParentsOf: maps.parentsOf,
            tagChildrenOf: maps.childrenOf,
            tagEmojiMap: maps.tagEmojiMap,
            tagIconMap: maps.tagIconMap,
            tagSearchTerms: maps.tagSearchTerms,
            formats: maps.formats,
            formerFormats: maps.formerFormats,
            formatLabels: maps.formatLabels,
            formatOnlyTags: maps.formatOnlyTags,
            neighborhoodTags: new Set([...maps.neighborhoodTags, ...geotags.filter(tag => maps.hierarchyTagsSet.has(tag))]),
            tagRedirects: maps.tagRedirects
        };
    },

    /**
     * Organizers take part in the tag filters as namespaced pseudo-tags (e.g.
     * "organizer:123"). Folding their emojis into the tag maps renders them like
     * any other tag wherever a chip is drawn.
     */
    _addOrganizers(target, organizersById) {
        target.organizersById = organizersById || {};
        for (const [id, org] of Object.entries(target.organizersById)) {
            const orgTag = Utils.makeOrganizerTag(id);
            if (orgTag && org && org.emoji) target.tagEmojiMap[orgTag] = org.emoji;
            if (orgTag && org?.icon_id) target.tagIconMap[orgTag] = org.icon_id;
        }
    },

    // ========================================
    // FIRST RENDER
    // ========================================

    /**
     * Load and process what the first render needs. Throws when there is
     * nothing to show; organizers, and all but one of the event chunks, may be
     * missing and are tried again by loadRest().
     */
    async loadInitial() {
        // Step 1: Fetch the manifest first — it's tiny (~60 bytes) and tells
        // us which day-chunk maps to today's date in the city. In cache mode this
        // (like every _loadDataFile below) reads the IndexedDB snapshot
        // instead of the network.
        const state = this.state;
        const manifest = await this._loadDataFile(this.config.MANIFEST_URL);

        state.manifest = manifest || { days: [] };
        // An older cached app may have saved a new manifest but downloaded
        // only the legacy remainder. Keep that complete snapshot usable offline.
        if (state.dataFromCache && manifest?.remainderChunks?.length) {
            const required = manifest.remainderChunks.flatMap(c => [this._chunkUrl('events', c), this._chunkUrl('descriptions', c)]);
            const legacy = this._chunkUrl('events', this.config.REMAINDER_CHUNK);
            const present = await DataCache.hasKeys([...required, legacy]);
            if (present.has(legacy) && required.some(url => !present.has(url))) {
                state.manifest = { ...manifest, remainderChunks: undefined };
            }
        }
        state.loadedChunks = new Set();

        // Step 2: Cover the URL's date range (or today). The day files of those
        // dates render complete, and loading other dates never replaces that view.
        // Dates without a day file start with a few tail chunks and fill in; the
        // snapshot is on the device already, so those dates start complete.
        const todayStr = Utils.getTodayInZone();
        state.todayStr = todayStr;
        // At 1am a link to "Tonight" starts yesterday, and that day is not over yet
        const firstDay = URLParams.formatDate(Utils.nightTodayInZone());
        state.firstDayStr = firstDay;
        // A link past the calendar's last day opens on today (UIManager.initialDateRange).
        const { start: urlStart, end: urlEnd } = state.urlParams?.start > this.config.END_DATE ? {} : state.urlParams || {};
        const end = urlEnd ? URLParams.formatDate(urlEnd) : null;
        const start = urlStart && (!end || end >= firstDay)
            ? URLParams.formatDate(urlStart) : todayStr;
        const requestedStart = start < firstDay ? firstDay : start;
        const tail = new Set(this._tailChunks(state.manifest));
        let needed = this._chunksForDates(requestedStart, end && end >= requestedStart ? end : requestedStart);
        // A very old export can have nothing for today; the app still opens.
        if (!needed.length) needed = [...tail];
        const initChunks = [...needed.filter(c => !tail.has(c)),
            ...needed.filter(c => tail.has(c)).slice(0, state.dataFromCache ? undefined : this.FIRST_TAIL_CHUNKS)];

        // Step 3: Fetch everything else in a SINGLE parallel batch, so the
        // events chunk downloads concurrently with the metadata.
        const [tagConfig, tagHierarchy, organizers, chunks] = await Promise.all([
            this._loadDataFile(this.config.TAG_CONFIG_URL),
            this._loadDataFile(this.config.TAG_HIERARCHY_URL),
            this._loadDataFile(this.config.ORGANIZERS_URL, { quiet: true }).catch(() => null),
            Promise.all(initChunks.map(c => this._loadChunk(c).catch(error => ({ error }))))
        ]);
        const arrived = chunks.filter(chunk => !chunk.error);
        if (!arrived.length) throw chunks[0].error;
        // The last file's JSON.parse ran in this task; process in the next.
        await DataManager.yieldToMain();

        Object.assign(state, this._taxonomy(tagConfig, tagHierarchy));
        Utils.configureTagKinds(state.tagParentsOf);
        DiscoveryRanking.migrateTagAliases(state.tagRedirects);
        Interests.migrateTags(state.tagRedirects);
        IconManager.setTagIcons(state.tagIconMap, state.tagEmojiMap);
        this._addOrganizers(state, organizers);
        this._organizersLoaded = !!organizers;
        Utils.registerOrganizers(state.organizersById);

        // Initialize TagColorManager with color palettes. Emoji colors are
        // extracted live per emoji (no precomputed table needed).
        TagColorManager.init({
            darkPalette: this.config.TAG_COLOR_PALETTE_DARK,
            lightPalette: this.config.TAG_COLOR_PALETTE_LIGHT,
            tagEmojiMap: state.tagEmojiMap
        });

        DataManager.processInitialData([], this._newLocations(arrived), state, this.config);
        await DataManager.processFullDataAsync(arrived.flatMap(({ events }) => events), [], state, this.config);
        arrived.forEach(({ chunk }) => state.loadedChunks.add(chunk));
        SimilarityModel.registerPlaces(state.rawLocations);
        DataManager.calculateTagFrequencies(state);
        DataManager.processTagHierarchy(state, this.config);
        DataManager.buildTagIndex(state);
        await DataManager.buildSearchIndexAsync(state);
    },

    /**
     * Descriptions are split out of the event payload (largest, worst-
     * compressing field) and loaded AFTER the markers are on the map, so they
     * never block time-to-interactive.
     * @returns {Promise<boolean>} true if any loaded event was updated
     */
    async loadInitialDescriptions() {
        await Promise.all([...this.state.loadedChunks].map(async chunk => {
            const url = this._chunkUrl('descriptions', chunk);
            const map = await this._loadDataFile(url, { quiet: true }).catch(() => null);
            if (map) this._descriptionMaps.set(chunk, map);
        }));
        return this._applyDescriptions(true);
    },

    /**
     * Merge the description maps whose events are loaded.
     * @param {boolean} reindex - re-index the events for search now (false when
     *   the caller rebuilds the index anyway)
     * @returns {boolean} true if any loaded event was updated
     */
    _applyDescriptions(reindex) {
        let changed = false;
        for (const [chunk, map] of this._descriptionMaps) {
            if (!this._isLoaded(chunk)) continue;
            if (DataManager.applyDescriptions(map, this.state, reindex)) changed = true;
            this._descriptionMaps.delete(chunk);
            this._loadedDescriptions.add(chunk);
        }
        return changed;
    },

    // ========================================
    // EVERYTHING ELSE
    // ========================================

    /** The files of this export that are not loaded yet. */
    _missingFiles() {
        const files = this._organizersLoaded ? [] : [{ kind: 'organizers', url: this.config.ORGANIZERS_URL }];
        for (const chunk of this._dataChunks(this.state.manifest)) {
            if (!this._isLoaded(chunk)) files.push({ kind: 'events', chunk });
            if (!this._loadedDescriptions.has(chunk) && !this._descriptionMaps.has(chunk)) {
                files.push({ kind: 'descriptions', chunk, url: this._chunkUrl('descriptions', chunk) });
            }
        }
        return files;
    },

    /**
     * What a finished load left out: 'dates' (events of the selected dates),
     * 'events' (of other dates), 'details' (descriptions or organizers only) or
     * null when everything is loaded.
     */
    missingParts() {
        const files = this._missingFiles();
        if (!files.length) return null;
        if (!files.some(file => file.kind === 'events')) return 'details';
        return this.selectedDatesReady() ? 'events' : 'dates';
    },

    /**
     * Take the most useful file off the queue: events of the selected dates,
     * then their descriptions, the day files, and the rest in list order. Asked
     * anew for each download, so a date picked meanwhile goes first.
     */
    _takeNextFile(queue) {
        const wanted = this._selectedDateChunks();
        const rank = ({ kind, chunk }) => {
            const position = wanted.indexOf(chunk);
            if (position >= 0) return kind === 'events' ? position : 1000 + position;
            return kind === 'organizers' || chunk.startsWith('day') ? 2000 : 3000;
        };
        let best = 0;
        for (let i = 1; i < queue.length; i++) if (rank(queue[i]) < rank(queue[best])) best = i;
        return queue.splice(best, 1)[0];
    },

    /**
     * Whether the files that arrived are worth a merge now. Merging and
     * rendering take longer with every event already loaded, so dates that are
     * still incomplete fill in by at least doubling, whatever the connection.
     */
    _isMergeDue(arrived, pending) {
        if (!arrived.length) return false;
        const wanted = new Set(this._selectedDateChunks());
        if (!this.selectedDatesReady()) {
            const isWanted = file => file.kind === 'events' && wanted.has(file.chunk);
            const ready = arrived.filter(isWanted).length;
            const shown = [...wanted].filter(chunk => this._isLoaded(chunk)).length;
            return ready > 0 && (ready >= shown || ![...pending].some(isWanted));
        }
        // The selected dates' details and the nearby day files become usable
        // before the distant tail is downloaded.
        const isNear = file => file.kind === 'organizers' || wanted.has(file.chunk) || file.chunk.startsWith('day');
        return arrived.some(isNear) && ![...pending].some(isNear);
    },

    /**
     * Load every file that is not loaded yet, merging what arrives into the live
     * state. A file that fails is left out and the others still count: calling
     * this again (another date picked, or the visitor's "Try again") loads what
     * is missing. Does nothing while a load or a refresh is running.
     */
    async loadRest() {
        if (this._loadingRest || this._refreshInFlight) return;
        this._loadingRest = true;
        const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
        if (FP && FP.enabled) FP.start('Phase 2: full data load');
        const queue = this._missingFiles();
        try {
            const total = queue.length;
            const pending = new Set(queue);
            const arrived = [];
            let failures = 0, failuresInARow = 0, lastError = null;
            let wake = () => {};
            const report = () => this.callbacks.onStatus(this.selectedDatesReady() ? 'background' : 'dates',
                Math.round((total - pending.size) / total * 100));

            // Bounded concurrency keeps the first files ahead of the rest instead
            // of flooding the connection. When every worker fails in a row the
            // connection is gone; the rest would fail the same way, only slower.
            const download = async () => {
                while (queue.length && failuresInARow < this.MAX_DOWNLOADS) {
                    const file = this._takeNextFile(queue);
                    try {
                        file.data = file.kind === 'events' ? await this._loadChunk(file.chunk)
                            : await this._loadDataFile(file.url, { quiet: true });
                        arrived.push(file);
                        failuresInARow = 0;
                    } catch (error) {
                        failures++;
                        failuresInARow++;
                        lastError = error;
                    }
                    pending.delete(file);
                    report();
                    wake();
                }
            };
            let downloading = true;
            if (total) report();
            const downloads = Promise.all(Array.from({ length: Math.min(this.MAX_DOWNLOADS, total) }, download))
                .then(() => { downloading = false; wake(); });
            while (downloading || arrived.length) {
                if (!downloading || this._isMergeDue(arrived, pending)) {
                    if (arrived.length) await this._mergeFiles(arrived.splice(0));
                    if (downloading) report();
                } else {
                    await new Promise(resolve => { wake = resolve; });
                }
            }
            await downloads;

            if (failures) {
                console.error(`Could not load ${failures + queue.length} of ${total} data files:`, lastError);
            }
        } catch (error) {
            queue.length = 0; // downloads still running take no more files
            console.error('Failed to load full dataset:', error);
        } finally {
            this._loadingRest = false;
            if (FP && FP.enabled) FP.flush();
        }
        DiscoveryRanking.migratePlaces(this.state.rawLocations);
        Interests.migratePlaces(this.state.rawLocations);
        const missing = this.missingParts();
        this.callbacks.onStatus(missing ? 'missing' : 'done', 100);
        // Everything fetched this session is now in the DataCache; verify coverage
        // and stamp the snapshot complete so the NEXT session can start instantly
        // from cache (fire-and-forget).
        if (!missing && !this.state.dataFromCache) this._markSnapshotComplete();
    },

    /** Merge downloaded files into the live state, search index included. */
    async _mergeFiles(files) {
        const FP = (typeof window !== 'undefined' && window.FilterProfiler) || null;
        let last = 'fp:p2:merge-start';
        const measure = (name, mark) => {
            if (!FP || !FP.enabled) return;
            FP.mark(mark);
            FP.measure(name, last, mark);
            last = mark;
        };
        if (FP && FP.enabled) FP.mark(last);

        const chunks = [];
        for (const { kind, chunk, data } of files) {
            if (kind === 'events') chunks.push(data);
            else if (kind === 'descriptions') this._descriptionMaps.set(chunk, data || {});
            else {
                this._addOrganizers(this.state, data);
                Utils.registerOrganizers(this.state.organizersById);
                this._organizersLoaded = true;
            }
        }
        if (chunks.length) {
            // Chunked merge — yields to main thread between batches so map clicks
            // and typing stay responsive during the heavy ~30k-event processing.
            await DataManager.processFullDataAsync(chunks.flatMap(({ events }) => events),
                this._newLocations(chunks), this.state, this.config);
            chunks.forEach(({ chunk }) => this.state.loadedChunks.add(chunk));
        }
        measure('fp:p2:processFullData', 'fp:p2:processFullData');

        // Merge descriptions before the search index is (re)built below.
        const described = this._applyDescriptions(false);
        measure('fp:p2:sync:descriptions', 'fp:p2:sync:descriptions');

        // Staged and yielding; publishes frequencies and available tags together.
        await DataManager.calculateTagStatsAsync(this.state, this.config);
        measure('fp:p2:tagFreq+hierarchy', 'fp:p2:tagHier');
        await DataManager.buildSearchIndexAsync(this.state);
        measure('fp:p2:buildSearchIndex', 'fp:p2:searchIndex');

        this.viewPending = true;
        this.callbacks.onMerged({ described });
        measure('fp:p2:filterAndDisplayEvents', 'fp:p2:render');
    },

    // ========================================
    // OFFLINE SNAPSHOT
    // ========================================

    /** Every file required before the loaded snapshot may be used offline. */
    _snapshotUrls(manifest) {
        const urls = [this.config.MANIFEST_URL, this.config.TAG_CONFIG_URL, this.config.TAG_HIERARCHY_URL, this.config.ORGANIZERS_URL];
        for (const chunk of this._dataChunks(manifest)) {
            urls.push(...['events', 'locations', 'descriptions'].map(kind => this._chunkUrl(kind, chunk)));
        }
        return [...new Set(urls)];
    },

    /**
     * After a network-mode session has loaded everything, verify the cache
     * actually holds every expected file and stamp the snapshot complete +
     * record per-file hashes. If anything is missing (e.g. storage ran out),
     * the stamp is skipped and the next session simply loads from the network
     * again — self-healing.
     */
    async _markSnapshotComplete() {
        try {
            await Promise.all(this._cachePutPromises);
            const expected = this._snapshotUrls(this.state.manifest);
            const present = await DataCache.hasKeys(expected);
            const hashes = {};
            for (const url of expected) {
                const hash = this._sessionHashes.get(url);
                if (!present.has(url) || !hash) return;
                hashes[url] = hash;
            }
            await DataCache.replaceSnapshot([], this._snapshotMeta(this.state.manifest, hashes));
        } catch (error) {
            console.warn('Could not finalize offline snapshot:', error);
        }
    },

    _snapshotMeta(manifest, hashes) {
        return { complete: true, manifestDays: [...(manifest.days || [])], savedAt: Date.now(), hashes };
    },

    // ========================================
    // BACKGROUND REFRESH
    // ========================================

    /**
     * Re-fetch the full dataset and, if anything changed, rebuild the app
     * state on a detached staging object and swap it in — silently, with
     * the user's filters/search/open popup preserved. All failures are
     * swallowed (typically: offline). Runs at most once concurrently.
     */
    async backgroundRefresh() {
        if (this._refreshInFlight || this._loadingRest || this.state.isInitialLoad) return;
        this._refreshInFlight = true;
        this.lastRefreshCheck = Date.now();
        try {
            const fresh = await this._fetchFreshSnapshot();

            // Skip-if-identical: content hashes (not Last-Modified — the
            // pipeline re-uploads identical bytes) decide whether any
            // reprocessing/re-render happens at all. The snapshot may also
            // hold day files that are over by now.
            const meta = DataCache.getMeta();
            const cachedHashes = (meta && meta.hashes) || {};
            const unchanged = [...fresh.files].every(([url, file]) => file.hash === cachedHashes[url]);
            if (unchanged) {
                if (meta) DataCache.setMeta({ ...meta, savedAt: Date.now() });
                return;
            }

            await this._applyFreshSnapshot(fresh);
            await this._persistFreshSnapshot(fresh);
        } catch (error) {
            console.warn('Background data refresh failed (will retry later):', error);
        } finally {
            this._refreshInFlight = false;
        }
    },

    /**
     * Collect every data file of the current server generation, downloading
     * only what changed. Throws if ANY download fails: a partial snapshot is
     * never applied.
     *
     * The published inventory (`query-manifest.json`: the SHA-256 of every
     * data file, written by the uploader and by build.js) names the files
     * whose bytes match the cached copy. Those are not downloaded: their
     * entry carries the hash only, and _applyFreshSnapshot reads the bytes
     * from IndexedDB if another file did change. So an unchanged refresh
     * costs the inventory, the 158-byte manifest and tags.json (which the
     * inventory doesn't list). Without this, every refresh re-downloaded all
     * ~135 files: WebKit never revalidates them (0 of ~7,900 Safari/iOS data
     * responses were a 304 in Dec 2026), so each one cost ~12.5 MB.
     *
     * The inventory is trusted only when its manifest.json hash matches the
     * manifest just downloaded. Every export rewrites the manifest
     * (`exportedAt`), so a stale inventory or a publish in progress shows up
     * there, and the refresh then downloads every file as before.
     * @returns {Promise<{manifest: Object, chunks: string[], files: Map}>}
     */
    async _fetchFreshSnapshot() {
        const cfg = this.config;
        const files = new Map();
        const cachedHashes = DataCache.getMeta()?.hashes || {};
        // EVERY download bypasses the 1-hour HTTP data cache: a same-day
        // re-export changes the chunk files but NOT their URLs, so a plain
        // fetch could hash stale HTTP-cache bytes. Files identical to the
        // cached copy are not parsed (data stays undefined until
        // _applyFreshSnapshot needs it). quiet: the refresh warns once on
        // failure; the visitor never sees it, so nothing goes to the
        // client error reporter.
        const download = (url, knownHash) => DataManager.fetchDataHashed(
            url, 30000, this.REFRESH_FETCH, knownHash, { quiet: true });

        let inventory = null;
        try {
            const { data } = await download(cfg.INVENTORY_URL);
            if (data && data.version === 1 && data.files && typeof data.files === 'object') inventory = data.files;
        } catch (error) {
            // A server answer (a 404 on a deployment without an inventory)
            // means a full refresh; a network failure means try again later.
            if (!error.status) throw error;
        }
        const sha = (url) => {
            const name = url.startsWith(cfg.DATA_DIR) ? url.slice(cfg.DATA_DIR.length) : url;
            return inventory && typeof inventory[name] === 'string' ? `sha256:${inventory[name]}` : null;
        };

        const manifestFile = await download(cfg.MANIFEST_URL);
        files.set(cfg.MANIFEST_URL, manifestFile);
        const manifest = manifestFile.data;
        if (inventory && manifestFile.hash !== sha(cfg.MANIFEST_URL)) inventory = null;

        const unique = this._snapshotUrls(manifest).filter(url => url !== cfg.MANIFEST_URL);
        const reusable = inventory ? unique.filter(u => sha(u) && sha(u) === cachedHashes[u]) : [];
        const present = reusable.length ? await DataCache.hasKeys(reusable) : new Set();
        for (const url of present) {
            files.set(url, { data: undefined, bytes: undefined, hash: cachedHashes[url], unchanged: true });
        }

        // Four downloads at a time, like loadRest: a refresh that wakes on a
        // flaky connection doesn't queue ~135 requests behind each other
        // (each with its own stall timer), and stops at the first failure.
        const queue = unique.filter(u => !files.has(u));
        let failure = null;
        const worker = async () => {
            while (queue.length && !failure) {
                const url = queue.shift();
                try {
                    files.set(url, await download(url, cachedHashes[url]));
                } catch (error) {
                    failure = failure || error;
                }
            }
        };
        await Promise.all(Array.from({ length: Math.min(this.MAX_DOWNLOADS, queue.length) }, worker));
        if (failure) throw failure;
        return { manifest: manifest || { days: [] }, chunks: this._dataChunks(manifest), files };
    },

    /**
     * Rebuild the full app dataset from a fresh snapshot on a detached
     * staging object (reusing the standard processing pipeline — every
     * DataManager processor takes `state` as an explicit parameter), then
     * atomically swap it into the live state and re-render.
     * @param {{manifest: Object, chunks: string[], files: Map}} fresh
     */
    async _applyFreshSnapshot(fresh) {
        const cfg = this.config;
        // Files identical to the cached copy arrived unparsed, and files the
        // inventory showed unchanged weren't downloaded at all (their bytes
        // are in IndexedDB); parse them one per task (a single loop would be
        // one multi-second task).
        for (const [url, file] of fresh.files) {
            if (file.data !== undefined) continue;
            if (!file.bytes) {
                const entry = await DataCache.get(url);
                if (entry && entry.bytes) {
                    file.bytes = entry.bytes;
                } else {
                    // The record went missing since the hash check: download it.
                    Object.assign(file, await DataManager.fetchDataHashed(
                        url, 30000, this.REFRESH_FETCH, undefined, { quiet: true }));
                    if (file.data !== undefined) continue;
                }
            }
            file.data = DataCache.parseBytes(file.bytes);
            await new Promise(resolve => setTimeout(resolve, 0));
        }
        const get = (url) => (fresh.files.get(url) || {}).data;

        const staging = this._taxonomy(get(cfg.TAG_CONFIG_URL), get(cfg.TAG_HIERARCHY_URL));
        this._addOrganizers(staging, get(cfg.ORGANIZERS_URL));
        const allEventData = [];
        const allLocationData = [];
        for (const c of fresh.chunks) {
            allEventData.push(...(get(this._chunkUrl('events', c)) || []));
        }
        for (const url of new Set(fresh.chunks.map(c => this._chunkUrl('locations', c)))) {
            allLocationData.push(...(get(url) || []));
        }

        // Empty initial pass initializes the location/event shells through
        // the same code path the live load uses; the full dataset then
        // merges with the standard chunked (main-thread-yielding) pipeline.
        DataManager.processInitialData([], [], staging, cfg);
        await DataManager.processFullDataAsync(allEventData, allLocationData, staging, cfg);
        for (const c of fresh.chunks) {
            DataManager.applyDescriptions(get(this._chunkUrl('descriptions', c)), staging, false);
        }
        await DataManager.calculateTagStatsAsync(staging, cfg);
        await DataManager.buildSearchIndexAsync(staging);

        this._swapRefreshedState(staging, fresh);
        this.viewPending = true;
    },

    /** Clear+refill an object in place (identity preserved). */
    _refillObject(target, source) {
        for (const key of Object.keys(target)) delete target[key];
        Object.assign(target, source);
    },

    /** Clear+refill a Set in place (identity preserved). */
    _refillSet(target, source) {
        target.clear();
        for (const value of source) target.add(value);
    },

    /**
     * Atomically point the live state at the staged dataset. Synchronous
     * (<1 ms) so no interaction can observe a half-swapped state.
     *
     * CRITICAL: FilterPanelUI.init / PopupContentBuilder.init /
     * TagColorManager.init captured REFERENCES to the hierarchy maps and
     * Sets — those must be refilled IN PLACE, never reassigned. Everything
     * else is read live through the shared appState reference.
     */
    _swapRefreshedState(staging, fresh) {
        const s = this.state;

        // In-place refills (references captured by UI modules at init)
        for (const key of ['tagDescendantsOf', 'tagParentsOf', 'tagChildrenOf', 'tagEmojiMap', 'tagIconMap', 'tagSearchTerms']) {
            this._refillObject(s[key], staging[key]);
        }
        for (const key of ['hierarchyTagsSet', 'structuralFormatTags', 'geotagsSet', 'neighborhoodTags']) {
            this._refillSet(s[key], staging[key]);
        }

        // Straight reassignments (read live via appState)
        s.manifest = fresh.manifest;
        s.loadedChunks = new Set(fresh.chunks);
        for (const key of ['formats', 'formerFormats', 'formatLabels', 'formatOnlyTags', 'tagRedirects', 'tagConfig', 'organizersById',
            'allEvents', 'eventsById', 'rawLocations', '_rawLocationSeen', 'coordOffsetByVenue', 'locationsByLatLng',
            'tagColors', 'tagFrequencies', 'allAvailableTags', 'searchableTagsForEmptyTerm', 'searchIndex']) {
            s[key] = staging[key];
        }

        // Nothing of the old export is left to load.
        this._loadedDescriptions = new Set(fresh.chunks);
        this._descriptionMaps.clear();
        this._tailStarts.clear();
        this._organizersLoaded = true;

        // Organizer pseudo-tag display names live in a Utils-level registry.
        Utils.registerOrganizers(s.organizersById);
        Utils.configureTagKinds(s.tagParentsOf);
        DiscoveryRanking.migrateTagAliases(s.tagRedirects);
        Interests.migrateTags(s.tagRedirects);
        DiscoveryRanking.migratePlaces(s.rawLocations);
        Interests.migratePlaces(s.rawLocations);
        this.callbacks.onReplaced();
    },

    /**
     * Persist an applied fresh snapshot into the DataCache. One transaction:
     * a tab closed midway keeps the previous snapshot, never a mix of both.
     */
    async _persistFreshSnapshot(fresh) {
        const hashes = {};
        const changed = [];
        const cachedHashes = DataCache.getMeta()?.hashes || {};
        for (const [url, file] of fresh.files) {
            hashes[url] = file.hash;
            // The stored record already holds the exact bytes of an equal hash.
            if (cachedHashes[url] !== file.hash) changed.push({ url, bytes: file.bytes, hash: file.hash });
        }
        await DataCache.replaceSnapshot(changed, this._snapshotMeta(fresh.manifest, hashes));
    }
};
