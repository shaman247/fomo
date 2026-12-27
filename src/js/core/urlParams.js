const URLParams = (() => {
    // ========================================
    // VALIDATION CONSTANTS
    // ========================================

    const VALIDATION = {
        // Coordinate bounds
        LAT_MIN: -90,
        LAT_MAX: 90,
        LNG_MIN: -180,
        LNG_MAX: 180,

        // Zoom bounds (MapLibre standard)
        ZOOM_MIN: 1,
        ZOOM_MAX: 20,

        // Date bounds (reasonable range)
        YEAR_MIN: 2000,
        YEAR_MAX: 2100,

        // Tag lists. Names are not judged by their characters ("21+", "Comedy /
        // Film"): resolveTags keeps only the ones the loaded data has.
        MAX_TAG_LENGTH: 100,
        MAX_TAGS_COUNT: 200,
        MAX_TAG_LIST_LENGTH: 8000,

        // Input length limits (prevent DoS)
        MAX_PARAM_LENGTH: 1000,

        // Event ids are backend row ids
        EVENT_ID_PATTERN: /^[\w-]{1,64}$/
    };

    // One comma-separated list of names per tag state: the URL parameter, the key
    // it has in parse()/generateShareUrl(), and the state it sets. Later lists
    // win when a link names a tag twice.
    const TAG_LISTS = [
        { param: 'tags', key: 'tags', state: 'selected' },
        { param: 'required', key: 'requiredTags', state: 'required' },
        { param: 'excluded', key: 'excludedTags', state: 'forbidden' }
    ];

    const EVENT_SLUG_LENGTH = 60; // as in pipeline/page_data.py

    /**
     * Parse URL parameters and return an object with the values
     * Supported parameters:
     * - lat: latitude for map center
     * - lng: longitude for map center
     * - zoom: map zoom level
     * - start: start date (YYYY-MM-DD format)
     * - end: end date (YYYY-MM-DD format)
     * - time: time of day, see TimeSelector.linkValue
     * - tags, required, excluded: comma-separated tag names, one list per tag
     *   state. Pass the result to resolveTags once data has loaded.
     * - event: id of an event whose popup opens once it is loaded
     * - interest: an interest with all that is in it, see Interests.toLinkValue. There
     *   can be several
     */
    function parse() {
        const urlParams = new URLSearchParams(window.location.search);
        const params = {};
        // Structured links are decoded by FomoQueries; retain the URL until then.
        if (urlParams.has("qv") || urlParams.has("q")) return params;
        const warnings = [];

        const lat = readNumber(urlParams, warnings, 'lat', 'Latitude', VALIDATION.LAT_MIN, VALIDATION.LAT_MAX, parseFloat);
        if (lat !== undefined) params.lat = lat;

        const lng = readNumber(urlParams, warnings, 'lng', 'Longitude', VALIDATION.LNG_MIN, VALIDATION.LNG_MAX, parseFloat);
        if (lng !== undefined) params.lng = lng;

        const zoom = readNumber(urlParams, warnings, 'zoom', 'Zoom', VALIDATION.ZOOM_MIN, VALIDATION.ZOOM_MAX, parseFloat);
        if (zoom !== undefined) params.zoom = zoom;

        const start = readDate(urlParams, warnings, 'start', 'Start date');
        if (start !== undefined) params.start = start;

        const end = readDate(urlParams, warnings, 'end', 'End date');
        if (end !== undefined) params.end = end;

        for (const { param, key } of TAG_LISTS) {
            const names = parseTagList(urlParams.get(param), param, warnings);
            if (names.length > 0) params[key] = names;
        }

        if (urlParams.has('formats')) {
            params.formats = (urlParams.get('formats') || '').slice(0, 2000).split(',').map(t => t.trim()).filter(Boolean);
        }

        const interests = urlParams.getAll('interest').filter(Boolean);
        if (interests.length) params.interests = interests;

        // Parts of the day or 'from-to' hours; TimeSelector drops what it does not know.
        if (urlParams.has('time')) {
            params.time = (urlParams.get('time') || '').slice(0, 200).split(',').map(t => t.trim()).filter(Boolean);
        }

        if (urlParams.has('neighborhoods')) {
            try {
                const raw = urlParams.get('neighborhoods');
                if (raw.length > 30000) throw new Error('Neighborhood selection too long');
                const values = JSON.parse(raw);
                if (!Array.isArray(values) || !values.every(v => typeof v === 'string')) throw new Error('Invalid neighborhoods');
                params.neighborhoods = values;
            } catch { warnings.push('Invalid neighborhood selection, ignoring'); }
        }

        const event = urlParams.get('event');
        if (event !== null) {
            if (VALIDATION.EVENT_ID_PATTERN.test(event)) params.event = event;
            else warnings.push('Invalid event id, ignoring');
        }

        // Log warnings if any validation issues occurred
        if (warnings.length > 0) {
            console.warn('URL parameter validation warnings:', warnings);
        }

        return params;
    }

    /**
     * Read and validate a numeric URL parameter.
     * Returns the parsed number, or undefined when the param is absent, too long,
     * or out of range. Unparseable (NaN) input is silently ignored — only
     * parseable-but-out-of-range values produce a warning.
     */
    function readNumber(urlParams, warnings, key, label, min, max, parseFn) {
        const raw = urlParams.get(key);
        if (raw === null) return undefined;
        if (raw.length > VALIDATION.MAX_PARAM_LENGTH) {
            warnings.push(`${label} parameter too long, ignoring`);
            return undefined;
        }
        const num = parseFn(raw);
        if (!isNaN(num) && num >= min && num <= max) {
            return num;
        }
        if (!isNaN(num)) {
            warnings.push(`Invalid ${label.toLowerCase()} value: ${raw} (must be between ${min} and ${max})`);
        }
        return undefined;
    }

    /**
     * Read and validate a YYYY-MM-DD date URL parameter via parseDate().
     * Returns a Date, or undefined when the param is absent, too long, or invalid.
     */
    function readDate(urlParams, warnings, key, label) {
        const raw = urlParams.get(key);
        if (raw === null) return undefined;
        if (raw.length > VALIDATION.MAX_PARAM_LENGTH) {
            warnings.push(`${label} parameter too long, ignoring`);
            return undefined;
        }
        const result = parseDate(raw);
        if (result.date) {
            return result.date;
        }
        if (result.error) {
            warnings.push(`Invalid ${label.toLowerCase()}: ${result.error}`);
        }
        return undefined;
    }

    /**
     * Parse a date string in YYYY-MM-DD format with validation
     * Returns an object with { date: Date|null, error: string|null }
     */
    function parseDate(dateStr) {
        if (!dateStr || typeof dateStr !== 'string') {
            return { date: null, error: 'Empty or invalid date string' };
        }

        // Check for YYYY-MM-DD format
        const dateRegex = /^(\d{4})-(\d{2})-(\d{2})$/;
        const match = dateStr.match(dateRegex);

        if (!match) {
            return { date: null, error: `Invalid date format "${dateStr}" (expected YYYY-MM-DD)` };
        }

        const year = parseInt(match[1], 10);
        const month = parseInt(match[2], 10) - 1; // Months are 0-indexed
        const day = parseInt(match[3], 10);

        // Validate year bounds
        if (year < VALIDATION.YEAR_MIN || year > VALIDATION.YEAR_MAX) {
            return { date: null, error: `Year ${year} out of range (${VALIDATION.YEAR_MIN}-${VALIDATION.YEAR_MAX})` };
        }

        const date = new Date(year, month, day);

        // Verify the date is valid and matches the input
        if (isNaN(date.getTime()) ||
            date.getFullYear() !== year ||
            date.getMonth() !== month ||
            date.getDate() !== day) {
            return { date: null, error: `Invalid date "${dateStr}"` };
        }

        return { date, error: null };
    }

    // A comma separates names, so one inside a name is written %2C (and % as %25)
    // before the URL encoding. Links made before this rule never contained a %.
    const encodeTagName = tag => tag.replace(/[%,]/g, encodeURIComponent);
    function decodeTagName(raw) {
        try {
            return decodeURIComponent(raw);
        } catch {
            return raw;
        }
    }

    /** Names in one tag-list parameter, within the length and count limits. */
    function parseTagList(raw, param, warnings) {
        if (!raw) return [];
        if (raw.length > VALIDATION.MAX_TAG_LIST_LENGTH) {
            warnings.push(`${param} is too long, keeping the names that fit`);
            // The last name may be cut in half, so drop it
            raw = raw.slice(0, VALIDATION.MAX_TAG_LIST_LENGTH).replace(/,[^,]*$/, '');
        }
        const names = raw.split(',').map(name => decodeTagName(name.trim())).filter(Boolean);
        if (names.length > VALIDATION.MAX_TAGS_COUNT) {
            warnings.push(`Too many names in ${param} (${names.length}), limiting to ${VALIDATION.MAX_TAGS_COUNT}`);
        }
        return names.slice(0, VALIDATION.MAX_TAGS_COUNT).filter(name => name.length <= VALIDATION.MAX_TAG_LENGTH);
    }

    /**
     * Match a link's tag names to tags that exist in the loaded data. Changes
     * nothing: apply `states`, and call again with `missing` as more data loads.
     * @param {{tags?: string[], requiredTags?: string[], excludedTags?: string[]}} linkTags
     * @param {Object} known
     * @param {string[]} known.availableTags - Filterable tags in the loaded data
     * @param {Object} [known.redirects] - Old tag name to current name
     * @param {function(string): boolean} [known.isOrganizer] - Whether an
     *   organizer:<id> pseudo-tag is a loaded organizer
     * @returns {{states: Object<string, string>, missing: Object}} states maps a
     *   current tag name to 'selected', 'required' or 'forbidden'; missing has
     *   the names not found, in the shape of linkTags
     */
    function resolveTags(linkTags, { availableTags, redirects = {}, isOrganizer = () => false }) {
        const available = new Set(availableTags);
        let byLowerCase = null; // built only when a name does not match exactly
        const find = name => {
            const current = Object.hasOwn(redirects, name) ? redirects[name] : name;
            if (available.has(current) || isOrganizer(current)) return current;
            byLowerCase ??= new Map(availableTags.map(tag => [tag.toLowerCase(), tag]));
            return byLowerCase.get(current.toLowerCase());
        };

        const states = {};
        const missing = {};
        for (const { key, state } of TAG_LISTS) {
            missing[key] = [];
            for (const name of linkTags[key] || []) {
                const tag = find(name);
                if (tag === undefined) missing[key].push(name);
                else states[tag] = state;
            }
        }
        return { states, missing };
    }

    /**
     * What to search for when a link's only tag is search-only now (a filter once,
     * a keyword today). With other tags beside it the link keeps those instead:
     * a search would narrow them, not add to them.
     * @param {{tags?: string[], requiredTags?: string[]}} linkTags
     * @param {function(string): boolean} isSearchOnly
     * @returns {string} The word, or ''
     */
    function retiredTagSearch({ tags = [], requiredTags = [] }, isSearchOnly) {
        const names = [...tags, ...requiredTags];
        return names.length === 1 && isSearchOnly(names[0]) ? names[0] : '';
    }

    /**
     * Format a Date object as YYYY-MM-DD
     */
    function formatDate(date) {
        if (!(date instanceof Date) || isNaN(date.getTime())) {
            return '';
        }

        const year = date.getFullYear();
        const month = String(date.getMonth() + 1).padStart(2, '0');
        const day = String(date.getDate()).padStart(2, '0');

        return `${year}-${month}-${day}`;
    }

    /**
     * Generate a shareable URL with the given parameters
     * @param {Object} params - Parameters to include in the URL
     * @param {number} params.lat - Latitude
     * @param {number} params.lng - Longitude
     * @param {number} params.zoom - Zoom level
     * @param {Date} [params.start] - Start date
     * @param {Date} [params.end] - End date
     * @param {Array<string>|null} [params.time] - Time of day, see TimeSelector.linkValue
     * @param {Array<string>} [params.tags] - Selected tags
     * @param {Array<string>} [params.requiredTags] - Required tags
     * @param {Array<string>} [params.excludedTags] - Excluded tags
     * @param {Array<string>} [params.interests] - See Interests.toLinkValue
     * @returns {string} The shareable URL
     */
    function generateShareUrl(params) {
        const baseUrl = window.location.origin + window.location.pathname;
        const urlParams = new URLSearchParams();

        urlParams.set('lat', params.lat.toFixed(5));
        urlParams.set('lng', params.lng.toFixed(5));
        urlParams.set('zoom', params.zoom.toFixed(2));

        if (params.start && params.end) {
            urlParams.set('start', formatDate(params.start));
            urlParams.set('end', formatDate(params.end));
        }

        for (const { param, key } of TAG_LISTS) {
            if (params[key]?.length > 0) urlParams.set(param, params[key].map(encodeTagName).join(','));
        }

        for (const interest of params.interests || []) urlParams.append('interest', interest);
        if (params.time?.length) urlParams.set('time', params.time.join(','));
        if (Array.isArray(params.formats)) urlParams.set('formats', params.formats.join(','));
        if (Array.isArray(params.neighborhoods)) urlParams.set('neighborhoods', JSON.stringify(params.neighborhoods));
        return `${baseUrl}?${urlParams.toString()}`;
    }

    /** The words in an address, as pipeline/page_data.py slug() writes them. */
    function eventSlug(name) {
        const words = name.normalize('NFKD').replace(/[^\x00-\x7f]/g, '').toLowerCase()
            .replace(/'/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
        return words.length > EVENT_SLUG_LENGTH ? words.slice(0, EVENT_SLUG_LENGTH).replace(/-[^-]*$/, '') : words;
    }

    /**
     * The address of an event's own page (src/pages/), which has a preview picture and
     * a link back to the map. The page is found by the id: the words are for people.
     * @param {Object} event - Event with id and name
     * @returns {string} The shareable URL
     */
    function generateEventUrl(event) {
        const slug = eventSlug(event.name || '');
        return new URL(`event/${event.id}${slug && `-${slug}`}`, window.location.origin + window.location.pathname).href;
    }

    return {
        parse,
        resolveTags,
        retiredTagSearch,
        parseDate,
        formatDate,
        generateShareUrl,
        generateEventUrl
    };
})();
