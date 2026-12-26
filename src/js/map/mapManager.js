/**
 * MapManager - WebGL Symbol Layer based marker rendering
 * Uses MapLibre native layers instead of DOM markers for GPU-accelerated performance
 * @module MapManager
 */
const MapManager = (() => {
    const state = {
        mapInstance: null,

        // Popup state
        currentPopup: null,
        currentPopupLocationKey: null,
        popupOpener: null,  // element focus returns to when the popup closes

        // Feature state tracking
        hoveredFeatureId: null,
        activeFeatureId: null,

        // "<locationKey>|<eventName>" while the hover layer's label is
        // overridden to show a specific event (list-row hover), else null
        hoverLabelEventSig: null,
        hoverIconImageId: null,

        // Dots have no layer of hit targets: a click finds the nearest one (_dotAt)
        dotKey: null,        // the dot under the mouse, or just tapped
        dotTimer: null,      // its highlight, once the mouse rests on it
        dotTapTimer: null,   // its opening, once a tap is not half of a double tap
        mousePoint: null,    // where the mouse is; read once a frame (mouseFrame)
        mouseFrame: null,
        mouseOnMarker: false, // on an icon or label, not a dot
        pointerType: 'mouse',
        tapSkipsDots: false, // the tap under way is meant for something else

        // Bidirectional lookups between locationKey and feature ID
        locationKeyToFeatureId: new Map(),
        locationKeyToLabelFeatureIds: new Map(),
        featureIdToLocationKey: new Map(),
        locationKeyToEventId: new Map(), // the event whose icon and name each marker shows

        // All artwork uses the same lazy, themed sprite cache.
        iconDescriptors: new Map(),
        loadedIcons: new Set(),
        pendingIcons: new Set(),
        iconFades: new Map(),
        iconFadeFrame: null,
        markerFades: new Map(),
        fadedFeatureIds: new Set(),
        promotedIconIds: new Map(),
        accentedFeatureIds: new Set(),
        iconEpoch: 0,
        iconTheme: null,

        // Cache for restoring after style.load (theme change)
        sourceDataCache: null,
        layersAdded: false,
        // The MapLibre Style our feature states and custom layers were applied
        // to (see _ensureLayers).
        markerStyle: null,
        rankedPlaces: [],
        promotedPlaces: new Set(),
        promotedSignature: null,
        symbolSignature: null,
        settleTimer: null,
        measureContext: null,

        // Pending clean reload after MapLibre failed to apply feature state
        // to a tile (see _guardTileFeatureState).
        featureStateHealTimer: null,

        // Popup content callbacks by locationKey
        popupContentCallbacks: new Map()
    };

    // An event on the map is its emoji and its name on one pill. A place without room
    // for a name keeps the emoji on a tile, which is the pill's own left end. CSS px.
    const TILE = 32, TILE_RADIUS = 7;
    const SHAPE_MARGIN = 5;  // around the tile in its image, for its smooth edge
    const NAME_AT = 18;      // where a name begins, from the middle of the emoji
    const PILL_END = 10;     // from the end of the name to the end of the pill
    // `on`: the one that is hovered or open, in the accent color
    const PILL_COLORS = {
        dark: { fill: '#3b3c42', text: '#ececec', onFill: '#74b3a5', onText: '#141310' },
        light: { fill: '#ffffff', text: '#141310', onFill: '#70a892', onText: '#141310' }
    };

    // MapLibre sets `map.style` to null when the WebGL context is lost (iOS
    // Safari drops it in background tabs) and deletes it on remove(); 5.x then
    // threw from getLayer() in our resize listener (BL79), and 6.x still throws
    // from hasImage/updateImage/setFeatureState. Every style call that a map
    // event, timer, frame or decode can reach checks this first.
    function _styleReady(map) {
        return !!(map && map.style);
    }

    // ========================================
    // INITIALIZATION
    // ========================================

    function init(mapInstance) {
        state.mapInstance = mapInstance;

        // Add the marker source/layers as soon as the style is parsed. This
        // fires well before the map's `load`/`idle` events (which wait on tile
        // downloads), so emoji markers can render early. Labels are drawn
        // locally via TinySDF from the Inter webfont — no glyph PBF downloads.
        // MapLibre fires `style.load` on both initial load and setStyle()
        // (theme switch).
        mapInstance.on('style.load', _ensureLayers);

        // Ensure source/layers exist whenever the map becomes idle, too.
        // Safety net covering any path where style.load didn't (re-)create them.
        mapInstance.on('idle', _ensureLayers);
        // A wheel zoom's moveend trails the camera's last frame by ~200ms
        // while MapLibre waits for the gesture to continue. Promote as soon
        // as the camera settles so markers and titles don't wait for it.
        mapInstance.on('move', () => {
            clearTimeout(state.settleTimer);
            state.settleTimer = setTimeout(refreshPromotedMarkers, 50);
        });
        mapInstance.on('moveend', () => {
            clearTimeout(state.settleTimer);
            refreshPromotedMarkers();
        });
        mapInstance.on('resize', refreshPromotedMarkers);
        _guardTileFeatureState(mapInstance);
        _cutWaterOutOfLand(mapInstance);

        // Try immediate setup if style is already loaded
        if (mapInstance.isStyleLoaded()) {
            _addSourceAndLayers();
        }
    }

    // ========================================
    // SOURCE AND LAYERS
    // ========================================

    /**
     * Called on map idle — re-creates source/layers if they were destroyed
     * by setStyle() (theme change). No-op if layers already exist.
     */
    function _ensureLayers() {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.isStyleLoaded()) return;
        if (map.getSource('markers')) {
            // A WebGL context restore (and MapLibre's worker restart) rebuilds
            // the style from a snapshot: our source, layers, filters and images
            // come back, but feature state and custom layers do not (BL79).
            if (map.style !== state.markerStyle) _restoreAfterSnapshot();
            return;
        }

        state.layersAdded = false;
        state.promotedSignature = null;
        state.symbolSignature = null;
        _cancelIconFades();
        state.loadedIcons.clear();
        _addSourceAndLayers();
        if (state.sourceDataCache) {
            _restoreAfterStyleChange();
        }
    }

    function _addSourceAndLayers() {
        const map = state.mapInstance;
        if (!map || state.layersAdded) return;

        // Add GeoJSON source with auto-generated numeric IDs for feature-state
        map.addSource('markers', {
            type: 'geojson',
            data: { type: 'FeatureCollection', features: [] },
            generateId: true
        });

        // Each location emits an icon feature and its event name, once per length
        // (_buildEventLabel). Tile, pill and icon are three layers, and the same three
        // again on top for what is hovered or open. MapLibre places the top layer
        // first, so a name never covers another place's icon.
        _drawShapes();
        const colors = _pillColors();
        const iconLayout = (image, overrides) => ({
            'icon-image': image, 'icon-allow-overlap': true, 'icon-ignore-placement': true,
            'symbol-sort-key': ['get', 'sortKey'], ...overrides
        });
        const pillLayout = (image, overrides) => {
            const size = _getLabelSize(), above = (TILE - size * 1.15) / 2;
            return iconLayout(image, {
                'text-field': _getTextFieldExpression(), 'text-font': _getMarkerTextFont(), 'text-size': size,
                'text-anchor': 'left', 'text-justify': 'left', 'text-offset': [NAME_AT / size, 0],
                'text-max-width': 60, 'text-letter-spacing': 0, 'text-line-height': 1.15,
                'icon-text-fit': 'both', 'icon-text-fit-padding': [above, PILL_END, above, NAME_AT + TILE / 2], ...overrides
            });
        };
        // Highlighted symbols stay in collision placement, but the layers on top draw
        // them. Removing them would free room for unrelated labels.
        const unlessOnTop = opacity => ['case', ['any',
            ['boolean', ['feature-state', 'hover'], false],
            ['boolean', ['feature-state', 'active'], false]], 0, opacity];
        const iconOpacity = unlessOnTop(['coalesce', ['feature-state', 'iconOpacity'], 1]);
        const nameOpacity = unlessOnTop(1);
        const addLayer = (id, layout, paint = {}) => map.addLayer({
            id, type: 'symbol', source: 'markers', filter: ['==', ['get', 'locationKey'], ''], layout, paint
        });

        map.addLayer({
            id: 'marker-dots', type: 'circle', source: 'markers',
            filter: IS_ICON,
            paint: {
                'circle-radius': 3,
                'circle-color': FormatColors.dotExpression(),
                'circle-opacity': 0.55,
                'circle-stroke-width': 0
            }
        });
        addLayer('marker-tile', iconLayout('marker-tile'), { 'icon-opacity': iconOpacity });
        // Colliding names are dropped independently of their icons
        addLayer('marker-pill', pillLayout('marker-pill', { 'text-padding': 8 }),
            { 'text-color': colors.text, 'text-opacity': nameOpacity, 'icon-opacity': nameOpacity });
        // The name starts right beside the emoji, so the emoji may not claim that room
        addLayer('marker-symbols', iconLayout(_getIconImageExpression(), { 'icon-ignore-placement': false, 'icon-padding': [2, -8, 2, 2] }),
            { 'icon-opacity': iconOpacity });
        addLayer('marker-tile-on', iconLayout('marker-tile-on'));
        addLayer('marker-pill-on', pillLayout(_pillWhere(_getTextFieldExpression()), { 'text-allow-overlap': true, 'text-ignore-placement': true }),
            { 'text-color': colors.onText });
        addLayer('marker-symbols-hover', iconLayout(_getIconImageExpression()));

        // Freshly created layers have the default hover text-field (no
        // per-event label override).
        state.hoverLabelEventSig = null;
        state.layersAdded = true;
        state.markerStyle = map.style;

        // Icons only. A click that misses them all may still open a dot (_dotAt).
        map.addLayer({
            id: 'marker-hit-targets', type: 'circle', source: 'markers',
            filter: ['==', ['get', 'locationKey'], ''],
            paint: { 'circle-radius': Utils.isMobileLayout() ? 12 : 9, 'circle-opacity': 0 }
        });
        _syncDotTheme();
    }

    /**
     * Brings a snapshot-restored style back in line with what the manager
     * tracks. The snapshot is taken when the context goes, so marker data,
     * hover or popup changes made while the style was gone are missing too.
     */
    function _restoreAfterSnapshot() {
        const map = state.mapInstance;
        state.markerStyle = map.style;
        if (state.sourceDataCache) map.getSource('markers').setData(state.sourceDataCache);
        state.promotedSignature = null;
        state.symbolSignature = null;
        if (state.hoveredFeatureId !== null) _setMarkerFeatureState(state.hoveredFeatureId, { hover: true });
        if (state.activeFeatureId !== null) _setMarkerFeatureState(state.activeFeatureId, { active: true });
        for (const id of state.accentedFeatureIds) {
            const accent = state.sourceDataCache?.features[id]?.properties.color;
            if (accent) _setMarkerFeatureState(id, { accent });
        }
        _syncDotTheme(); // the dark-theme density layer is a custom layer
        _updateHoverFilter(); // also re-promotes and re-filters
    }

    function _syncDotTheme() {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.getLayer('marker-dots')) return;
        const dark = Utils.getCurrentTheme() === 'dark';
        if (dark && !map.getLayer('marker-dot-density')) {
            map.addLayer(DotDensityLayer.create(() => ({ places: state.rankedPlaces, promoted: state.promotedPlaces })), 'marker-tile');
        } else if (!dark && map.getLayer('marker-dot-density')) map.removeLayer('marker-dot-density');
        map.setPaintProperty('marker-dots', 'circle-color', FormatColors.dotExpression());
        map.setPaintProperty('marker-dots', 'circle-opacity', dark ? 0 : .55);
    }

    function refreshPromotedMarkers() {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.getLayer('marker-symbols')) return;
        const canvas = map.getCanvas();
        const rect = canvas.getBoundingClientRect();
        // The canvas extends beyond the window for map tilt/overscan. Budget
        // actual visible pixels, not that larger backing canvas.
        const viewport = document.getElementById('map-container').getBoundingClientRect();
        const left = Math.max(0, viewport.left, rect.left), top = Math.max(0, viewport.top, rect.top);
        const right = Math.min(innerWidth, viewport.right, rect.right), bottom = Math.min(innerHeight, viewport.bottom, rect.bottom);
        const cover = ['filter-panel', 'sheet'].map(id => document.getElementById(id))
            .filter(el => el && !el.classList.contains('initially-hidden'))
            .map(el => el.getBoundingClientRect());
        // The headline lies straight on the map, so it needs some clear space around it
        const headline = document.getElementById('headline');
        if (headline && !headline.classList.contains('initially-hidden')) {
            const r = headline.getBoundingClientRect();
            cover.push({ left: r.left, right: r.right + 16, top: r.top - 18, bottom: r.bottom + 18 });
        }
        const bounds = map.getBounds();
        const candidates = state.rankedPlaces.filter(c => {
            if (!bounds.contains(c.coordinates)) return false;
            const p = map.project(c.coordinates);
            const x = p.x + rect.left, y = p.y + rect.top;
            c.labelRoom = right - x;
            c.distance = Math.hypot(x - (left + right) / 2, y - (top + bottom) / 2);
            if (x < left + 12 || y < top + 12 || x > right - 12 || y > bottom - 12) return false;
            return !cover.some(r => x >= r.left && x <= r.right && y >= r.top && y <= r.bottom);
        });
        const hovered = state.featureIdToLocationKey.get(state.hoveredFeatureId);
        const active = state.featureIdToLocationKey.get(state.activeFeatureId);
        // The overlay draws a hovered dot's icon without promoting it, so moving
        // over dots neither takes icons off the map nor re-places labels.
        const pinned = [active, hovered === state.dotKey ? null : hovered].filter(Boolean);
        const limit = Utils.isMobileLayout() ? 10 : 20;
        const chosen = DiscoveryRanking.topPlaces(candidates, limit, pinned);
        state.promotedPlaces = chosen;
        const previousIcons = state.promotedIconIds;
        state.promotedIconIds = new Map();
        for (const key of chosen) {
            const fid = state.locationKeyToFeatureId.get(key);
            const icon = state.sourceDataCache?.features[fid];
            if (icon) {
                const imageId = icon.properties.iconImageId;
                state.promotedIconIds.set(key, imageId);
                // MapLibre can skip placement fades on reloaded icon buckets.
                // Cached artwork therefore needs a per-marker fade as well.
                if (!state.loadedIcons.has(imageId)) _hideMarker(fid);
                else if (previousIcons.get(key) !== imageId) _fadeInMarker(key, imageId);
                _addIconImage(imageId);
            }
        }
        // Pinning can change Set order without changing membership. Keep the
        // filter stable so hovering an existing icon never re-lays out symbols.
        const promotedKeys = [...chosen].sort();
        const minTiers = _minLabelTiers(promotedKeys, candidates);
        const symbolSignature = JSON.stringify([promotedKeys, minTiers, active]);
        if (symbolSignature !== state.symbolSignature) {
            state.symbolSignature = symbolSignature;
            // The overlay always draws the open place's label. Placing it first here
            // makes the labels it would cover give way, not the other way round.
            const sortKey = active === undefined ? ['get', 'sortKey']
                : ['-', ['get', 'sortKey'], ['case', ['==', ['get', 'locationKey'], active], 20000, 0]];
            const keyFilter = ['in', ['get', 'locationKey'], ['literal', promotedKeys]];
            for (const id of ['marker-tile', 'marker-symbols']) {
                map.setLayoutProperty(id, 'symbol-sort-key', sortKey);
                map.setFilter(id, ['all', keyFilter, IS_ICON]);
            }
            const pairs = Object.entries(minTiers).flat();
            map.setLayoutProperty('marker-pill', 'symbol-sort-key', sortKey);
            map.setFilter('marker-pill', ['all', keyFilter, IS_NAME, ...(pairs.length === 0 ? []
                : [['>=', ['get', 'labelTier'], ['match', ['get', 'locationKey'], ...pairs, 0]]])]);
        }
        const signature = JSON.stringify(promotedKeys);
        if (signature !== state.promotedSignature) {
            state.promotedSignature = signature;
            map.setFilter('marker-hit-targets', ['all', IS_ICON,
                ['in', ['get', 'locationKey'], ['literal', [...chosen]]]]);
            map.setFilter('marker-dots', ['all', IS_ICON,
                ['!', ['in', ['get', 'locationKey'], ['literal', [...chosen]]]]]);
        }
    }

    // MapLibre collides labels with each other but not with the window edge,
    // so a long tier next to the right edge would run off screen. Returns
    // {locationKey: lowest label tier that fits} for promoted labels whose
    // longer tiers overflow the visible map; the shortest tier always stays.
    function _minLabelTiers(keys, candidates) {
        const room = new Map(candidates.map(c => [c.key, c.labelRoom]));
        const minTiers = {};
        for (const key of keys) {
            const ids = state.locationKeyToLabelFeatureIds.get(key);
            if (!room.has(key) || !ids || ids.length < 2) continue;
            const space = room.get(key) - NAME_AT - PILL_END - 4;
            let i = 0;
            while (i < ids.length - 1 && _labelWidth(state.sourceDataCache.features[ids[i]].properties) > space) i++;
            if (i > 0) minTiers[key] = state.sourceDataCache.features[ids[i]].properties.labelTier;
        }
        return minTiers;
    }

    const _labelWidths = new Map();

    /** Rendered width of a label's text, measured in the map-label webfont. */
    function _labelWidth({ eventLabel: text }) {
        const size = _getLabelSize();
        const cacheKey = `${size}|${text}`;
        let width = _labelWidths.get(cacheKey);
        if (width !== undefined) return width;
        state.measureContext ??= document.createElement?.('canvas')?.getContext('2d') || null;
        if (!state.measureContext) return 0;
        state.measureContext.font = `${size}px "Inter Regular"`;
        width = state.measureContext.measureText(text).width;
        if (_labelWidths.size >= 4096) _labelWidths.clear();
        _labelWidths.set(cacheKey, width);
        return width;
    }

    const IS_ICON = ['==', ['get', 'labelType'], 'icon'], IS_NAME = ['==', ['get', 'labelType'], 'expanded'];

    function _getLabelSize() {
        return Utils.isMobileLayout() ? 14.5 : 16;
    }

    const _pillColors = () => PILL_COLORS[Utils.getCurrentTheme() === 'dark' ? 'dark' : 'light'];

    /** A pill only behind a name: an icon feature has none, unless a list row lends it one. */
    const _pillWhere = name => ['case', ['==', ['to-string', name], ''], '', 'marker-pill-on'];

    /** The pixels of a tile: a square with round corners. */
    function _shape(fill, dpr) {
        const side = Math.round((TILE + SHAPE_MARGIN * 2) * dpr), radius = TILE_RADIUS * dpr, straight = (TILE - 1) / 2 * dpr - radius;
        const rgb = [1, 3, 5].map(i => parseInt(fill.slice(i, i + 2), 16)), data = new Uint8Array(side * side * 4);
        for (let y = 0; y < side; y++) for (let x = 0; x < side; x++) {
            const dx = Math.abs(x + .5 - side / 2) - straight, dy = Math.abs(y + .5 - side / 2) - straight;
            const outside = Math.hypot(Math.max(dx, 0), Math.max(dy, 0)) + Math.min(Math.max(dx, dy), 0) - radius;
            data.set([...rgb, Math.round(Math.min(1, Math.max(0, .5 - outside)) * 255)], (y * side + x) * 4);
        }
        return { width: side, height: side, data };
    }

    /** Puts the tile and the pill into the map's images, in the colors of the theme. */
    function _drawShapes() {
        const map = state.mapInstance, colors = _pillColors(), dpr = Math.min(window.devicePixelRatio || 1, 2);
        const end = SHAPE_MARGIN + TILE, grows = [[18 * dpr, (end + SHAPE_MARGIN - 18) * dpr]];
        const pill = { pixelRatio: dpr, stretchX: grows, stretchY: grows, content: [SHAPE_MARGIN, SHAPE_MARGIN, end, end].map(v => v * dpr) };
        for (const [id, fill, options] of [['marker-tile', colors.fill, { pixelRatio: dpr }], ['marker-pill', colors.fill, pill],
            ['marker-tile-on', colors.onFill, { pixelRatio: dpr }], ['marker-pill-on', colors.onFill, pill]]) {
            if (map.hasImage(id)) map.removeImage(id);
            map.addImage(id, _shape(fill, dpr), options);
        }
    }

    /** Marker-label fontstack. */
    function _getMarkerTextFont() {
        return ['Inter Regular'];
    }

    /** The event's name. Icon features carry no text. */
    function _getTextFieldExpression() {
        return ['case', IS_NAME, ['get', 'eventLabel'], ''];
    }

    /**
     * Recolors an event label by keeping a base color's hue but pinning its
     * OKLCH lightness and chroma to theme-dependent targets, so every label
     * reads as equally bright and equally saturated regardless of hue.
     * Returns an sRGB hex (parsed equally well by CSS and MapLibre).
     * OKLCH math lives in the shared ColorUtils module (core/colorUtils.js).
     *   opts.lightness — OKLCH L as a 0–100 percentage
     *   opts.chroma    — OKLCH chroma (≈0–0.37); gamut-clamped per hue
     */
    // Memo for _toEventLabelColor: pure math over a bounded input space
    // (emoji-derived palette × theme × the few fixed opts variants).
    const _labelColorCache = new Map();

    function _toEventLabelColor(hexColor, opts = {}) {
        const theme = Utils.getCurrentTheme();
        const cacheKey = `${theme}|${hexColor}|${opts.lightness ?? ''}|${opts.chroma ?? ''}`;
        const cached = _labelColorCache.get(cacheKey);
        if (cached !== undefined) return cached;
        const themeL = Utils.getCurrentTheme() === 'dark' ? 74 : 50;
        const hue = ColorUtils.oklchHueFromHex(hexColor || '#888');
        const targetL = (opts.lightness ?? themeL) / 100;
        const targetC = hue === null ? 0 : (opts.chroma ?? 0.06);
        const result = ColorUtils.oklchToHex(targetL, targetC, hue ?? 0);
        if (_labelColorCache.size >= 4096) _labelColorCache.clear(); // safety valve; never expected to hit
        _labelColorCache.set(cacheKey, result);
        return result;
    }

    // Label lengths tried, longest first. A name longer than the first is
    // capped there; the main layer then places the longest one that fits.
    const LABEL_TIER_LENGTHS = [56, 46, 38, 31, 26, 22];

    /**
     * Builds the event label parts.
     * Returns the first event's name as `tiers` — the full name (capped at
     * the longest tier length), then shorter ellipsized variants. `name` is
     * the longest tier. How many more events there are is for the card to say.
     */
    function _buildEventLabel(events) {
        if (!events || events.length === 0) return { name: '', tiers: [] };
        const first = events[0];
        // Strip country-flag emoji on every platform: the SDF label font has no
        // glyph for regional-indicator pairs, so they render as tofu in labels.
        // Compose accents before SDF glyph layout and truncation: decomposed
        // names such as "Simo\u0301n" otherwise give the accent its own advance.
        const rawName = Utils.stripCountryFlagEmoji((first && (first.short_name || first.name)) || '').normalize('NFC');
        if (!rawName) return { name: '', tiers: [] };

        // Only truncate when it actually saves space — slicing 23 chars down
        // to "22 chars + …" leaves the label the same length but less readable.
        const MIN_SAVINGS = 3;
        const tiers = [];
        if (rawName.length <= LABEL_TIER_LENGTHS[0] + MIN_SAVINGS) tiers.push(rawName);
        for (const len of LABEL_TIER_LENGTHS) {
            if (rawName.length <= len + MIN_SAVINGS) continue;
            // Prefer ending on a whole word when one ends close to the cut.
            let cut = rawName.slice(0, len);
            const space = cut.lastIndexOf(' ');
            if (rawName[len] !== ' ' && space >= len - 8) cut = cut.slice(0, space);
            const tier = cut.replace(/[\s,:;&/|+–—-]+$/, '') + '…';
            if (tier !== tiers.at(-1)) tiers.push(tier);
        }

        return { name: tiers[0], tiers };
    }

    // ========================================
    // SHARED ARTWORK SPRITES
    // ========================================

    function _getIconImageExpression() {
        return ['coalesce', ['get', 'iconImageId'], ''];
    }

    function _eventIcon(event) {
        const descriptor = IconManager.resolve(event);
        const iconImageId = `icon-${descriptor.id}-${descriptor.revision}`;
        state.iconDescriptors.set(iconImageId, descriptor);
        return { iconImageId, color: IconManager.getColor(event), formatCategory: FormatColors.categoryFor(event) };
    }

    function _addIconImage(imageId) {
        const map = state.mapInstance;
        const descriptor = state.iconDescriptors.get(imageId);
        if (!descriptor || !_styleReady(map) || state.loadedIcons.has(imageId) || state.pendingIcons.has(imageId)) return;
        const epoch = state.iconEpoch;
        const theme = Utils.getCurrentTheme();
        const pixelRatio = Math.min(window.devicePixelRatio || 1, 2);
        // Must match the sprite IconManager.prepare draws: updateImage rejects a size change.
        const size = IconManager.mapSpriteSize(pixelRatio);
        // A fixed transparent slot prevents missing-image warnings during decode.
        if (!map.hasImage(imageId)) map.addImage(imageId,
            { width: size, height: size, data: new Uint8Array(size * size * 4) }, { pixelRatio });
        state.pendingIcons.add(imageId);
        IconManager.prepare(descriptor, theme, true).then(result => {
            if (state.iconEpoch !== epoch) return;
            // The style went away mid-decode: leave the icon unloaded so the
            // next promotion decodes it again.
            if (!_styleReady(map)) { state.pendingIcons.delete(imageId); return; }
            if (!map.hasImage(imageId)) return;
            if (result.pixels.width === size) _fadeInIconImage(imageId, result.pixels);
            else {
                // The DPR changed mid-decode (window moved to another display).
                map.removeImage(imageId);
                map.addImage(imageId, result.pixels, { pixelRatio: result.pixelRatio });
            }
            state.pendingIcons.delete(imageId);
            state.loadedIcons.add(imageId);
            for (const [key, id] of state.promotedIconIds) if (id === imageId) _fadeInMarker(key, imageId);
            if (state.loadedIcons.size > 128) {
                const keep = new Set([state.hoverIconImageId]);
                for (const key of [...state.promotedPlaces, state.dotKey]) {
                    const fid = state.locationKeyToFeatureId.get(key);
                    keep.add(state.sourceDataCache?.features[fid]?.properties.iconImageId);
                }
                for (const oldId of state.loadedIcons) {
                    if (state.loadedIcons.size <= 128) break;
                    if (keep.has(oldId)) continue;
                    if (map.hasImage(oldId)) map.removeImage(oldId);
                    state.loadedIcons.delete(oldId);
                }
            }
            if (state.sourceDataCache) {
                const keys = new Set(state.sourceDataCache.features
                    .filter(f => f.properties.iconImageId === imageId).map(f => f.properties.locationKey));
                state.sourceDataCache.features.forEach(f => {
                    if (keys.has(f.properties.locationKey)) f.properties.color = result.accent;
                });
                // Artwork and its accent are paint-only updates. Replacing the
                // GeoJSON here restarts collision placement for every label.
                for (const key of keys) {
                    const id = state.locationKeyToFeatureId.get(key);
                    if (id !== undefined) {
                        _setMarkerFeatureState(id, { accent: result.accent });
                        state.accentedFeatureIds.add(id);
                    }
                }
            }
        }).catch(() => {
            if (state.iconEpoch === epoch) state.pendingIcons.delete(imageId);
        });
    }

    /** Without its artwork a marker is an empty tile, so it is not drawn until the artwork is there. */
    function _hideMarker(fid) {
        state.fadedFeatureIds.add(fid);
        _setMarkerFeatureState(fid, { iconOpacity: 0 });
    }

    function _fadeInMarker(key, imageId) {
        const fid = state.locationKeyToFeatureId.get(key);
        if (fid === undefined) return;
        if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
            if (state.fadedFeatureIds.has(fid)) _setMarkerFeatureState(fid, { iconOpacity: 1 });
            return;
        }
        _hideMarker(fid);
        state.markerFades.set(key, { imageId, start: performance.now() });
        if (state.iconFadeFrame === null) state.iconFadeFrame = requestAnimationFrame(_animateIconFades);
    }

    // Symbol placement can finish fading while its sprite is still a transparent
    // loading slot. Fade the decoded pixels separately, without re-placing labels.
    function _fadeInIconImage(imageId, pixels) {
        if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
            state.mapInstance.updateImage(imageId, pixels);
            return;
        }
        state.iconFades.set(imageId, {
            pixels,
            frame: { width: pixels.width, height: pixels.height, data: new Uint8Array(pixels.data) },
            start: performance.now()
        });
        if (state.iconFadeFrame === null) state.iconFadeFrame = requestAnimationFrame(_animateIconFades);
    }

    function _animateIconFades(now) {
        state.iconFadeFrame = null;
        const map = state.mapInstance;
        if (!_styleReady(map)) {
            // Nothing can take the frames. Forget the fading icons as loaded so
            // the next promotion after the style returns decodes and fades them.
            for (const imageId of state.iconFades.keys()) state.loadedIcons.delete(imageId);
            state.iconFades.clear();
            _resetMarkerFades();
            return;
        }
        for (const [imageId, fade] of state.iconFades) {
            if (!map.hasImage(imageId)) {
                state.iconFades.delete(imageId);
                continue;
            }
            const opacity = Math.min(1, Math.max(0, (now - fade.start) / 150));
            if (opacity === 1) {
                map.updateImage(imageId, fade.pixels);
                state.iconFades.delete(imageId);
            } else {
                for (let i = 3; i < fade.frame.data.length; i += 4) {
                    fade.frame.data[i] = Math.round(fade.pixels.data[i] * opacity);
                }
                map.updateImage(imageId, fade.frame);
            }
        }
        for (const [key, fade] of state.markerFades) {
            const id = state.locationKeyToFeatureId.get(key);
            if (id === undefined || state.promotedIconIds.get(key) !== fade.imageId) {
                if (id !== undefined) _setMarkerFeatureState(id, { iconOpacity: 1 });
                state.markerFades.delete(key);
                continue;
            }
            const opacity = Math.min(1, Math.max(0, (now - fade.start) / 150));
            _setMarkerFeatureState(id, { iconOpacity: opacity });
            if (opacity === 1) state.markerFades.delete(key);
        }
        if (state.iconFades.size || state.markerFades.size) state.iconFadeFrame = requestAnimationFrame(_animateIconFades);
    }

    function _cancelIconFades() {
        if (state.iconFadeFrame !== null) cancelAnimationFrame(state.iconFadeFrame);
        state.iconFadeFrame = null;
        state.iconFades.clear();
        _resetMarkerFades();
    }

    function _resetMarkerFades() {
        state.markerFades.clear();
        for (const id of state.fadedFeatureIds) _setMarkerFeatureState(id, { iconOpacity: null });
        state.fadedFeatureIds.clear();
    }

    function _syncIconEpoch() {
        const key = Utils.getCurrentTheme();
        if (key === state.iconTheme) return;
        state.iconTheme = key;
        reloadIconImages();
    }

    function reloadIconImages() {
        const map = state.mapInstance;
        if (!map) return;
        state.iconEpoch++;
        _cancelIconFades();
        for (const id of state.accentedFeatureIds) _setMarkerFeatureState(id, { accent: null });
        state.accentedFeatureIds.clear();
        state.pendingIcons.clear();
        state.loadedIcons.clear();
        state.iconTheme = Utils.getCurrentTheme();
        _clearHoverLabelEvent();
        if (_styleReady(map)) map.listImages().filter(id => id.startsWith('icon-')).forEach(id => map.removeImage(id));
        refreshPromotedMarkers();
    }

    // ========================================
    // MARKER DATA MANAGEMENT
    // ========================================

    function updateMarkerData(filteredLocations, locationsByLatLng, popupContentCallbacks, matchingLocations = filteredLocations, openPopupLead = null) {
        const map = state.mapInstance;
        if (!map) return;
        _resetMarkerFades();
        _syncIconEpoch();

        // Clear stale feature-state before replacing data — MapLibre preserves
        // feature-state across setData(), so old hover/active states would
        // "stick" to whatever feature inherits the same auto-generated ID.
        // The hover-label override references the old data too.
        _clearHoverLabelEvent();
        _releaseDot();
        if (state.hoveredFeatureId !== null) {
            _setMarkerFeatureState(state.hoveredFeatureId, { hover: false });
            state.hoveredFeatureId = null;
        }
        if (state.activeFeatureId !== null) {
            _setMarkerFeatureState(state.activeFeatureId, { active: false });
            state.activeFeatureId = null;
        }
        // Generated IDs can now belong to different icons, including their
        // asynchronously resolved paint colors.
        for (const id of state.accentedFeatureIds) _setMarkerFeatureState(id, { accent: null });
        state.accentedFeatureIds.clear();

        // Store callbacks
        state.popupContentCallbacks = popupContentCallbacks;

        // Build GeoJSON features — up to two per location:
        //   1. Icon (lowest sortKey → placed first, populates collision grid)
        //   2. Event label; a label that collides is simply dropped.
        const iconFeatures = [];
        const expandedLabelFeatures = [];
        state.rankedPlaces = [];
        state.locationKeyToFeatureId.clear();
        state.locationKeyToLabelFeatureIds.clear();
        state.featureIdToLocationKey.clear();
        state.locationKeyToEventId.clear();

        for (const locationKey in filteredLocations) {
            const events = filteredLocations[locationKey];
            if (events.length === 0) continue;

            const ll = Utils.parseLocationKey(locationKey);
            if (!ll) continue;
            const { lat, lng } = ll;
            if (lat === 0 && lng === 0) continue;

            const locationInfo = locationsByLatLng[locationKey];
            if (!locationInfo) continue;

            const ranked = [...(matchingLocations[locationKey] || events)].sort((a, b) =>
                DiscoveryRanking.score(b, locationInfo) - DiscoveryRanking.score(a, locationInfo) || Number(a.id) - Number(b.id));
            // Scores can change after a click (likes are scored in the background), and
            // the click itself moves the map, which ranks again: under an open popup the
            // marker shows what the popup leads with.
            if (locationKey === openPopupLead?.locationKey) {
                const lead = ranked.findIndex(event => event.id === openPopupLead.eventId);
                if (lead > 0) ranked.unshift(...ranked.splice(lead, 1));
            }
            state.locationKeyToEventId.set(locationKey, ranked[0].id);
            const { iconImageId, color, formatCategory } = _eventIcon(ranked[0]);
            const { tiers: eventLabelTiers } = _buildEventLabel(ranked);
            state.rankedPlaces.push({ key: locationKey, coordinates: [lng, lat], formatCategory,
                score: ranked.length ? DiscoveryRanking.score(ranked[0], locationInfo) : 0 });

            // Icon feature — no text (the default text-field expression skips
            // icons), placed first via low sortKey.
            iconFeatures.push({
                type: 'Feature',
                geometry: { type: 'Point', coordinates: [lng, lat] },
                properties: {
                    locationKey,
                    labelType: 'icon',
                    iconImageId,
                    formatCategory,
                    color,
                    sortKey: -10000 - lat
                }
            });

            // One label feature per length tier, all on the same anchor, so
            // they always collide with each other. The tier offset is far
            // below any real latitude gap: each location tries its own tiers
            // longest first, and the first that clears its neighbours wins.
            eventLabelTiers.forEach((eventLabel, labelTier) => {
                expandedLabelFeatures.push({
                    type: 'Feature',
                    geometry: { type: 'Point', coordinates: [lng, lat] },
                    properties: {
                        locationKey,
                        labelType: 'expanded',
                        labelTier,
                        eventLabel,
                        color,
                        sortKey: -5000 - lat + labelTier * 1e-7
                    }
                });
            });
        }

        // Order: icons, then expanded labels. Icons map 1:1 to locations
        // (0..N-1) and own the feature-state for hover/active rings. Expanded
        // labels are sparse (none without an event label, several with a
        // long one), so we record their feature IDs explicitly while
        // building the array.
        const features = [];
        iconFeatures.forEach((f, i) => {
            features.push(f);
            const lk = f.properties.locationKey;
            state.locationKeyToFeatureId.set(lk, i);
            state.featureIdToLocationKey.set(i, lk);
        });
        expandedLabelFeatures.forEach((f) => {
            const id = features.length;
            features.push(f);
            state.featureIdToLocationKey.set(id, f.properties.locationKey);
            _addLabelFeatureId(f.properties.locationKey, id);
        });

        const geojson = { type: 'FeatureCollection', features };
        state.sourceDataCache = geojson;

        const source = _styleReady(map) && map.getSource('markers');
        if (source) {
            source.setData(geojson);
        }

        // Re-apply active state if popup is open
        if (state.currentPopupLocationKey) {
            const fid = state.locationKeyToFeatureId.get(state.currentPopupLocationKey);
            if (fid !== undefined) {
                state.activeFeatureId = fid;
                _setMarkerFeatureState(fid, { active: true });
            }
        }
        _updateHoverFilter();
    }

    function _restoreAfterStyleChange() {
        const map = state.mapInstance;
        if (!map || !state.sourceDataCache) return;

        // Style reloads can destroy images even when the theme is unchanged.
        reloadIconImages();

        // Restore data
        const source = map.getSource('markers');
        if (source) {
            source.setData(state.sourceDataCache);
        }

        // Rebuild lookup maps — icons are emitted first; labelType disambiguates
        state.locationKeyToFeatureId.clear();
        state.locationKeyToLabelFeatureIds.clear();
        state.featureIdToLocationKey.clear();
        state.sourceDataCache.features.forEach((f, i) => {
            const locKey = f.properties.locationKey;
            state.featureIdToLocationKey.set(i, locKey);
            if (f.properties.labelType === 'icon') {
                state.locationKeyToFeatureId.set(locKey, i);
            } else {
                _addLabelFeatureId(locKey, i);
            }
        });

        // Restore active state
        if (state.currentPopupLocationKey) {
            const fid = state.locationKeyToFeatureId.get(state.currentPopupLocationKey);
            if (fid !== undefined) {
                state.activeFeatureId = fid;
                _setMarkerFeatureState(fid, { active: true });
            }
        }
        _updateHoverFilter();

        // Update theme-dependent layer properties
        applyThemeToLayers();
    }

    // ========================================
    // INTERACTIONS
    // ========================================

    /**
     * Shows the hovered and/or open location on the layers on top, with its
     * name even when the main layer dropped it on collision.
     * Called whenever hover or active state changes.
     *
     * Show every feature (icon + event label) for the hovered/active keys,
     * regardless of the main layer's collision result. This
     * keeps the per-hover work to setFilter() with no
     * queryRenderedFeatures() scan.
     */
    function _updateHoverFilter() {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.getLayer('marker-symbols-hover')) return;

        const keys = new Set();
        if (state.hoveredFeatureId !== null) {
            const lk = state.featureIdToLocationKey.get(state.hoveredFeatureId);
            if (lk) keys.add(lk);
        }
        if (state.activeFeatureId !== null) {
            const lk = state.featureIdToLocationKey.get(state.activeFeatureId);
            if (lk) keys.add(lk);
        }

        let keyFilter;
        if (keys.size === 0) {
            keyFilter = ['==', ['get', 'locationKey'], '']; // matches nothing
        } else if (keys.size === 1) {
            keyFilter = ['==', ['get', 'locationKey'], [...keys][0]];
        } else {
            keyFilter = ['in', ['get', 'locationKey'], ['literal', [...keys]]];
        }

        for (const id of ['marker-tile-on', 'marker-symbols-hover']) map.setFilter(id, ['all', keyFilter, IS_ICON]);
        // It overlaps freely, so it shows the longest name only. Icon features stay in:
        // the name of a hovered list row is drawn on one (_setHoverLabelEvent).
        map.setFilter('marker-pill-on', ['all', keyFilter,
            ['==', ['coalesce', ['get', 'labelTier'], 0], 0]]);
        refreshPromotedMarkers();
    }

    /**
     * Overrides the hover layer's icon and label for `locationKey` to show
     * `labelEvent` — the desktop list view hovers individual
     * events, which may not be the event the location's default label picked.
     * The override renders on the location's icon feature (which exists even
     * when the main layer emitted no expanded label) and blanks that
     * location's expanded feature so the label isn't
     * doubled. Any other location in the hover layer (the active popup's)
     * keeps the default label.
     */
    function _setHoverLabelEvent(locationKey, labelEvent) {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.getLayer('marker-symbols-hover')) return;
        const iconFid = state.locationKeyToFeatureId.get(locationKey);
        const icon = (iconFid !== undefined && state.sourceDataCache)
            ? state.sourceDataCache.features[iconFid]
            : null;
        const { name } = _buildEventLabel([labelEvent]);
        if (!icon || !name) {
            _clearHoverLabelEvent();
            return;
        }
        const hoverImageId = _eventIcon(labelEvent).iconImageId;
        state.hoverIconImageId = hoverImageId;
        _addIconImage(hoverImageId);
        const sig = `${locationKey}|${name}|${hoverImageId}`;
        if (sig === state.hoverLabelEventSig) return;
        state.hoverLabelEventSig = sig;
        map.setLayoutProperty('marker-symbols-hover', 'icon-image',
            ['case', ['==', ['get', 'locationKey'], locationKey], hoverImageId, _getIconImageExpression()]);
        _setHoverName(['case', ['==', ['get', 'locationKey'], locationKey],
            ['case', IS_ICON, name, ''], _getTextFieldExpression()]);
    }

    function _setHoverName(name) {
        state.mapInstance.setLayoutProperty('marker-pill-on', 'text-field', name);
        state.mapInstance.setLayoutProperty('marker-pill-on', 'icon-image', _pillWhere(name));
    }

    /** Restore the hover layer's default event icon and label. */
    function _clearHoverLabelEvent() {
        const map = state.mapInstance;
        if (!_styleReady(map) || state.hoverLabelEventSig === null || !map.getLayer('marker-symbols-hover')) return;
        state.hoverLabelEventSig = null;
        state.hoverIconImageId = null;
        _setHoverName(_getTextFieldExpression());
        map.setLayoutProperty('marker-symbols-hover', 'icon-image', _getIconImageExpression());
    }

    /**
     * Transitions the hover feature-state to `iconFid` — an icon feature ID,
     * or null to clear. No-op when unchanged (or when iconFid is undefined,
     * i.e. an unresolvable locationKey): clears the previous feature's hover
     * state, sets the new one, then refreshes the hover-label filter.
     */
    // Search/popup interactions can precede the initial source or a style reload.
    // Keep logical active state in the caller; the restore path reapplies it later.
    function _setMarkerFeatureState(id, value) {
        const map = state.mapInstance;
        if (_styleReady(map) && map.getSource('markers')) {
            map.setFeatureState({ source: 'markers', id }, value);
            const key = state.featureIdToLocationKey.get(id);
            for (const labelId of state.locationKeyToLabelFeatureIds.get(key) || []) {
                if (labelId !== id) map.setFeatureState({ source: 'markers', id: labelId }, value);
            }
        }
    }

    // MapLibre applies feature state to tiles during render, and a markers tile
    // can be left pairing a reloaded feature index with older raw tile data (a
    // stale reload response landing after a newer setData). Applying state to
    // that tile then throws "feature index out of bounds" from the render loop.
    // On 5.x the half-updated bucket also makes the next placement throw "Length
    // of new data is N, which doesn't match current length of 0". 6.16 still
    // throws the first error (rarely, but reproducibly). Contain the throw at
    // the tile and heal it with one clean reload of the current data. The tile class isn't exported, so its prototype is taken from the
    // first loaded tile; if a future MapLibre changes this shape the guard simply
    // does nothing. Re-check with .scratch/frontend_smoke/race.py before removing.
    function _guardTileFeatureState(map) {
        const onTile = (event) => {
            const tileProto = event && event.sourceId === 'markers' && event.tile && Object.getPrototypeOf(event.tile);
            if (!tileProto || typeof tileProto.setFeatureState !== 'function') return;
            map.off('sourcedata', onTile);
            if (tileProto.__fomoFeatureStateGuard) return;
            const apply = tileProto.setFeatureState;
            tileProto.setFeatureState = function (...args) {
                try {
                    return apply.apply(this, args);
                } catch (error) {
                    _scheduleFeatureStateHeal();
                    return undefined;
                }
            };
            tileProto.__fomoFeatureStateGuard = true;
        };
        map.on('sourcedata', onTile);
    }

    /**
     * The map has no land under the harbor and the ocean, so the gradient behind the
     * canvas shows there. Rivers and lakes lie on top of land. To give them the same
     * gradient, the style's `water` layer is drawn as an eraser: what is under it
     * becomes transparent again. MapLibre offers no such blending, so this uses two of its
     * internals (6.16: Painter.renderLayer, and colorModeForRenderPass of what it is
     * given). Should they change, the layer shows its own color, one from the middle of
     * the gradient. Its opacity just under 1 keeps it out of the pass that never blends.
     */
    function _cutWaterOutOfLand(map) {
        // The class, not the instance: a restored WebGL context brings a new painter
        const painterProto = map.painter && Object.getPrototypeOf(map.painter);
        if (typeof painterProto?.renderLayer !== 'function' || painterProto.__fomoCutsWater) return;
        const draw = painterProto.renderLayer;
        painterProto.renderLayer = function (...args) {
            const frame = args[4];
            if (args[2]?.id !== 'water' || typeof frame?.colorModeForRenderPass !== 'function') return draw.apply(this, args);
            const usual = frame.colorModeForRenderPass;
            frame.colorModeForRenderPass = function () {
                const mode = usual.call(this), { ZERO, ONE_MINUS_SRC_ALPHA } = WebGLRenderingContext;
                return new mode.constructor([ZERO, ONE_MINUS_SRC_ALPHA], mode.blendColor, mode.mask);
            };
            try {
                return draw.apply(this, args);
            } finally {
                frame.colorModeForRenderPass = usual;
            }
        };
        painterProto.__fomoCutsWater = true;
    }

    function _scheduleFeatureStateHeal() {
        if (state.featureStateHealTimer !== null) return;
        state.featureStateHealTimer = setTimeout(() => {
            state.featureStateHealTimer = null;
            const map = state.mapInstance;
            const source = _styleReady(map) && map.getSource('markers');
            if (source && state.sourceDataCache) source.setData(state.sourceDataCache);
        }, 0);
    }

    function _addLabelFeatureId(locationKey, id) {
        const ids = state.locationKeyToLabelFeatureIds.get(locationKey);
        if (ids) ids.push(id);
        else state.locationKeyToLabelFeatureIds.set(locationKey, [id]);
    }

    function _setHoveredIcon(iconFid) {
        const map = state.mapInstance;
        if (!map || iconFid === undefined || iconFid === state.hoveredFeatureId) return;
        if (state.hoveredFeatureId !== null) {
            _setMarkerFeatureState(state.hoveredFeatureId, { hover: false });
        }
        state.hoveredFeatureId = iconFid;
        if (iconFid !== null) {
            _setMarkerFeatureState(iconFid, { hover: true });
        }
        _updateHoverFilter();
    }

    /**
     * Programmatically highlight a location's marker (icon + label) by its
     * locationKey, mirroring a mouse hover. Used by the desktop list view so
     * hovering a list row highlights the corresponding marker. Shares the same
     * `hoveredFeatureId` state as real mouse hover, so the two interleave
     * cleanly. No-op if the location has no currently-rendered marker.
     *
     * With `labelEvent`, the icon and label show that specific event.
     */
    function highlightLocationByKey(locationKey, { labelEvent = null } = {}) {
        const map = state.mapInstance;
        if (!map) return;
        const iconFid = state.locationKeyToFeatureId.get(locationKey);
        if (iconFid === undefined) return;
        if (labelEvent) _setHoverLabelEvent(locationKey, labelEvent);
        else _clearHoverLabelEvent();
        _setHoveredIcon(iconFid);
    }

    /** Clear any hover highlight set via highlightLocationByKey or mouse hover. */
    function clearHoverHighlight() {
        _clearHoverLabelEvent();
        _setHoveredIcon(null);
    }

    /**
     * When icon-padding causes overlapping hit areas, MapLibre returns
     * features sorted by symbol-sort-key — not by proximity to the cursor.
     * This picks the feature whose geometry is closest to the event point.
     */
    function _closestFeature(e) {
        const features = e.features;
        if (!features || features.length === 0) return null;
        if (features.length === 1) return features[0];

        const pt = e.lngLat;
        let best = features[0];
        let bestDist = Infinity;
        for (const f of features) {
            const coords = f.geometry.coordinates;
            const dx = coords[0] - pt.lng;
            const dy = coords[1] - pt.lat;
            const d = dx * dx + dy * dy;
            if (d < bestDist) { bestDist = d; best = f; }
        }
        return best;
    }

    // A theme setStyle() drops the marker layers until _ensureLayers() re-adds
    // them on the next idle, and querying a missing layer makes MapLibre report
    // an error (BL89), so a click in that window queries only what exists.
    const CLICKABLE_LAYERS = ['marker-hit-targets', 'marker-tile', 'marker-pill', 'marker-symbols',
        'marker-tile-on', 'marker-pill-on', 'marker-symbols-hover'];

    function _clickableFeaturesAt(map, point) {
        if (!_styleReady(map)) return [];
        const layers = CLICKABLE_LAYERS.filter(id => map.getLayer(id));
        if (!layers.length) return [];
        // Leaves out the icon drawn for a highlighted dot, also in the frames after
        // the mouse has moved on: it would cover the dots around it.
        return map.queryRenderedFeatures(point, { layers }).filter(({ properties: { locationKey } }) =>
            state.promotedPlaces.has(locationKey) || locationKey === state.currentPopupLocationKey);
    }

    // How far from its center a dot takes a click, in CSS pixels: a mouse gets
    // the size of an icon's hit target, a finger 44px across.
    const DOT_REACH = 9;
    const DOT_REACH_TOUCH = 22;
    const DOT_HOVER_DELAY = 80;
    const DOUBLE_TAP_WAIT = 250;

    /**
     * The dot closest to a point on the map, or null when none is in reach.
     * Reads the places both dot styles are drawn from, not the rendered layer:
     * that is faster, works with either style, and cannot return a place that
     * was just filtered out but is still on screen.
     */
    function _dotAt(map, point) {
        if (!_styleReady(map) || !map.getLayer('marker-dots')) return null;
        const reach = state.pointerType === 'touch' ? DOT_REACH_TOUCH : DOT_REACH;
        const corners = [[-reach, -reach], [reach, -reach], [reach, reach], [-reach, reach]]
            .map(([dx, dy]) => map.unproject([point.x + dx, point.y + dy]));
        const lngs = corners.map(c => c.lng), lats = corners.map(c => c.lat);
        const west = Math.min(...lngs), east = Math.max(...lngs);
        const south = Math.min(...lats), north = Math.max(...lats);
        let closest = null, closestDistance = reach;
        for (const place of state.rankedPlaces) {
            const [lng, lat] = place.coordinates;
            if (lng < west || lng > east || lat < south || lat > north || state.promotedPlaces.has(place.key)) continue;
            const p = map.project(place.coordinates);
            const distance = Math.hypot(p.x - point.x, p.y - point.y);
            if (distance > closestDistance) continue;
            closest = place;
            closestDistance = distance;
        }
        return closest;
    }

    /** Forgets the dot under the pointer. Its highlight is up to the caller. */
    function _releaseDot() {
        if (state.dotKey === null) return;
        clearTimeout(state.dotTimer);
        state.dotKey = null;
        state.mapInstance.getCanvas().style.cursor = '';
    }

    /**
     * Marks a dot as the one a click would open, or none. The cursor changes at
     * once; the icon and label follow after `delay`, so that a mouse crossing the
     * map does not flash every venue on its way.
     */
    function _setHoveredDot(key, delay = DOT_HOVER_DELAY) {
        if (key === state.dotKey) return;
        const highlighted = state.dotKey !== null && state.hoveredFeatureId === state.locationKeyToFeatureId.get(state.dotKey);
        _releaseDot();
        if (highlighted) _setHoveredIcon(null);
        if (key === null) return;
        state.dotKey = key;
        state.mapInstance.getCanvas().style.cursor = 'pointer';
        const highlight = () => {
            const fid = state.locationKeyToFeatureId.get(key);
            _clearHoverLabelEvent();
            _loadHoverIcon(fid);
            _setHoveredIcon(fid);
        };
        if (delay) state.dotTimer = setTimeout(highlight, delay);
        else highlight();
    }

    // Promoted places have theirs already
    function _loadHoverIcon(fid) {
        const imageId = state.sourceDataCache?.features[fid]?.properties.iconImageId;
        if (imageId) _addIconImage(imageId);
    }

    /**
     * Highlights what a click at the mouse would open: an icon or its label
     * anywhere on them, else the closest dot.
     */
    function _hoverAtMouse() {
        state.mouseFrame = null;
        const map = state.mapInstance, point = state.mousePoint;
        if (!point) return;
        const features = _clickableFeaturesAt(map, point);
        const feature = features.length ? _closestFeature({ features, lngLat: map.unproject([point.x, point.y]) }) : null;
        const iconFid = feature ? state.locationKeyToFeatureId.get(feature.properties.locationKey) : undefined;
        if (iconFid !== undefined) {
            _releaseDot();
            state.mouseOnMarker = true;
            map.getCanvas().style.cursor = 'pointer';
            // The marker itself always shows the default label
            _clearHoverLabelEvent();
            _setHoveredIcon(iconFid);
            return;
        }
        _leaveMarker();
        if (map.isMoving()) return;
        _setHoveredDot(_dotAt(map, point)?.key ?? null);
    }

    function _leaveMarker() {
        if (!state.mouseOnMarker) return;
        state.mouseOnMarker = false;
        state.mapInstance.getCanvas().style.cursor = '';
        _setHoveredIcon(null);
    }

    function _leaveDots() {
        state.mousePoint = null;
        _setHoveredDot(null);
    }

    function _openDot({ key, coordinates }) {
        state.dotTapTimer = null;
        _setHoveredDot(null);
        // The filters can change between a tap and its opening
        if (!state.locationKeyToFeatureId.has(key)) return;
        openPopupAtCoordinates(key, coordinates);
        if (typeof Analytics !== 'undefined') Analytics.count('dot_tap');
    }

    /**
     * Whether a tap on the map has something open to close. A finger reaches a dot
     * from almost half of a phone's map, and unlike a mouse it gets no warning, so
     * meanwhile dots do not react. The list docked beside a wide map can stay.
     */
    function _hasSomethingToClose() {
        if (state.currentPopup || document.querySelector(LAYERS_ABOVE_POPUP)) return true;
        if (document.activeElement?.matches('input, textarea')) return true; // the keyboard
        return typeof Sheet !== 'undefined' && (Sheet.isDetailMode() || (Utils.isMobileLayout() && Sheet.isOpen()));
    }

    function setupMarkerInteractions() {
        const map = state.mapInstance;
        if (!map) return;

        map.on('mousemove', (e) => {
            if (state.pointerType === 'touch') return; // a tap's own mousemove: nothing would end the hover
            state.mousePoint = e.point;
            state.mouseFrame ??= requestAnimationFrame(_hoverAtMouse);
        });
        map.on('mouseout', () => {
            _leaveDots();
            _leaveMarker();
        });
        map.on('movestart', _leaveDots);

        map.getCanvas().addEventListener('pointermove', (e) => { state.pointerType = e.pointerType; }, { passive: true });
        // Capture, so this sees what is open before the same press closes it
        document.addEventListener('pointerdown', (e) => {
            state.pointerType = e.pointerType;
            state.tapSkipsDots = e.pointerType === 'touch' && _hasSomethingToClose();
            if (state.dotTapTimer === null) return;
            clearTimeout(state.dotTapTimer);
            state.dotTapTimer = null;
            _setHoveredDot(null);
        }, { capture: true, passive: true });
        // Some browsers send a click after a long press, too
        map.on('contextmenu', () => { state.tapSkipsDots = true; });

        map.on('click', (e) => {
            // Icons and labels first, the closest one to the click point
            const features = _clickableFeaturesAt(map, e.point);
            const feature = _closestFeature({ ...e, features });
            if (feature) {
                _openPopupForLocation(feature.properties.locationKey, e.lngLat);
                return;
            }

            // Then the closest dot. Tapping twice zooms the map: a tap waits for a
            // second one, which arrives with the zoom under way.
            const touch = state.pointerType === 'touch';
            const dot = touch && (state.tapSkipsDots || map.isZooming()) ? null : _dotAt(map, e.point);
            if (dot && touch) {
                _setHoveredDot(dot.key, 0);
                state.dotTapTimer = setTimeout(() => _openDot(dot), DOUBLE_TAP_WAIT);
                return;
            }
            if (dot) {
                _openDot(dot);
                return;
            }

            // Empty map: dismiss the sheet (mobile: snap closed; desktop:
            // collapse the left-docked panel). MapLibre only fires 'click' on a
            // genuine click, not after a drag-pan, so dragging from empty space
            // leaves the sheet open.
            const sheetActive = typeof Sheet !== 'undefined' && (Sheet.isOpen() || Sheet.isDetailMode());
            // If a popup is open, this click only closes the popup (handled by the
            // popup's own closeOnClick) — leave the sheet open. The next empty
            // click, with no popup, collapses/dismisses the sheet.
            if (sheetActive && !state.currentPopup) Sheet.dismissToMini();
        });

        // Escape closes the popup, unless something above it is open: that takes
        // the key first. Capture, so this sees those layers before they close.
        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape' || !state.currentPopup) return;
            if (document.querySelector(LAYERS_ABOVE_POPUP)) return;
            // The search box clears itself on Escape
            if (document.activeElement?.matches('input, textarea')) return;
            e.preventDefault(); // or the list behind it closes too
            state.currentPopup.remove();
        }, true);
    }

    // Open dialogs, calendar, logo menu and filter panels
    const LAYERS_ABOVE_POPUP = 'dialog[open], .flatpickr-calendar.open, #logo-container[aria-expanded="true"], [popovertarget][aria-expanded="true"]';

    /**
     * Sets a popup's content. MapLibre recreates the close button each time, but
     * only names the first one.
     */
    function setPopupContent(popup, content) {
        popup.setDOMContent(content);
        popup.getElement()?.querySelector('.maplibregl-popup-close-button')?.setAttribute('aria-label', 'Close popup');
    }

    /**
     * After a popup closes, moves focus back to what opened it. Only when the
     * popup had focus: removing it then leaves focus on the body.
     */
    function _returnFocus(opener) {
        if (document.activeElement && document.activeElement !== document.body) return;
        const canvas = state.mapInstance.getCanvas();
        // The list may have been rebuilt meanwhile: find the same row or result again.
        // Focusing a text field would open the keyboard on a tablet.
        const { eventId, resultType, resultRef } = opener?.dataset || {};
        const selector = eventId ? `[data-event-id="${CSS.escape(eventId)}"]`
            : resultRef ? `[data-result-type="${CSS.escape(resultType)}"][data-result-ref="${CSS.escape(resultRef)}"]` : null;
        const target = opener?.isConnected ? opener
            : selector && document.querySelector(`#results-container ${selector}`);
        if (target && !target.matches('input, textarea')) target.focus({ preventScroll: true });
        if (document.activeElement === document.body) canvas.focus({ preventScroll: true });
    }

    function _openPopupForLocation(locationKey, lngLat) {
        const map = state.mapInstance;
        if (!map) return;

        const callback = state.popupContentCallbacks.get(locationKey);

        // Replace the open popup. Clearing currentPopup first keeps its close handler
        // quiet: this is one step for the visitor, so it is one history entry. With
        // nothing to show instead, it closes like any other popup.
        const previous = state.currentPopup;
        const opener = previous?.getElement()?.contains(document.activeElement) ? state.popupOpener : document.activeElement;
        if (previous) {
            if (callback) state.currentPopup = null;
            previous.remove();
        }
        if (!callback) return;

        // Create wrapper
        const wrapper = document.createElement('div');
        wrapper.className = 'maplibre-popup-content';
        wrapper.appendChild(callback());

        // Clear previous active state
        if (state.activeFeatureId !== null) {
            _setMarkerFeatureState(state.activeFeatureId, { active: false });
            state.activeFeatureId = null;
        }

        // Set new active state
        const fid = state.locationKeyToFeatureId.get(locationKey);
        if (fid !== undefined) {
            state.activeFeatureId = fid;
            _setMarkerFeatureState(fid, { active: true });
            _loadHoverIcon(fid);
        }
        _updateHoverFilter();

        // Mobile shows popup content inside the sheet (detail mode).
        const useSheetDetail = Utils.isMobileLayout();
        if (useSheetDetail && typeof Sheet !== 'undefined') {
            state.currentPopup = null;
            state.currentPopupLocationKey = locationKey;
            Sheet.openDetail(locationKey, lngLat, wrapper);
            // popupopen event is fired by Sheet.openDetail()
            return;
        }

        // Desktop: standard MapLibre popup
        const popup = new maplibregl.Popup({
            closeButton: false, // a click on the map or Escape closes it
            closeOnClick: true,
            focusAfterOpen: false,
            maxWidth: 'none',
            anchor: 'bottom',
            offset: [0, -26]
        });

        // Handle popup close
        popup.on('close', () => {
            if (state.currentPopup === popup) {
                const closedLocationKey = state.currentPopupLocationKey;

                // Clear active state
                if (state.activeFeatureId !== null) {
                    _setMarkerFeatureState(state.activeFeatureId, { active: false });
                    state.activeFeatureId = null;
                }

                state.currentPopup = null;
                state.currentPopupLocationKey = null;
                _updateHoverFilter();

                map.fire('popupclose', {
                    popup,
                    locationKey: closedLocationKey,
                    lngLat
                });
                _returnFocus(state.popupOpener);
            }
        });

        popup.setLngLat([lngLat.lng, lngLat.lat]).addTo(map);
        setPopupContent(popup, wrapper);
        // Opening moves focus into the popup; a later rebuild must not take it
        // away from whatever the visitor is using by then. MapLibre's own focusing
        // would scroll a popup off screen into view, and with it the map's container,
        // which nothing scrolls back.
        popup.getElement()?.querySelector('[tabindex], a[href], button:not([disabled])')?.focus({ preventScroll: true });

        state.currentPopup = popup;
        state.currentPopupLocationKey = locationKey;
        state.popupOpener = opener;

        map.fire('popupopen', {
            popup,
            locationKey,
            lngLat
        });
    }

    // ========================================
    // PUBLIC POPUP API
    // ========================================

    function openPopupAtCoordinates(locationKey, lngLat) {
        _openPopupForLocation(locationKey, { lng: lngLat[0], lat: lngLat[1] });
    }

    function registerPopupCallback(locationKey, callback) {
        state.popupContentCallbacks.set(locationKey, callback);
    }

    function getCurrentPopup() {
        return state.currentPopup;
    }

    function getCurrentPopupLocationKey() {
        return state.currentPopupLocationKey;
    }

    /** The event whose icon and name the marker of a place shows, or null without a marker. */
    function getMarkerEventId(locationKey) {
        return state.locationKeyToEventId.get(locationKey) ?? null;
    }

    // ========================================
    // THEME
    // ========================================

    /** Refreshes marker colors and labels after the map style changes. */
    function applyThemeToLayers() {
        const map = state.mapInstance;
        if (!_styleReady(map) || !map.getLayer('marker-symbols')) return;

        _syncIconEpoch();
        _syncDotTheme();
        _drawShapes();
        map.setPaintProperty('marker-pill', 'text-color', _pillColors().text);
        map.setPaintProperty('marker-pill-on', 'text-color', _pillColors().onText);
        _clearHoverLabelEvent();

        if (state.sourceDataCache) {
            state.sourceDataCache.features.forEach(f => {
                const iconId = state.locationKeyToFeatureId.get(f.properties.locationKey);
                const icon = state.sourceDataCache.features[iconId];
                const descriptor = state.iconDescriptors.get(icon?.properties.iconImageId);
                if (descriptor) f.properties.color = IconManager.getColor({ icon_id: descriptor.id });
            });
            for (const key of state.promotedPlaces) {
                const id = state.locationKeyToFeatureId.get(key);
                if (id === undefined) continue;
                _setMarkerFeatureState(id, { accent: state.sourceDataCache.features[id].properties.color });
                state.accentedFeatureIds.add(id);
            }
            refreshPromotedMarkers();
        }
    }

    // ========================================
    // UTILITY
    // ========================================

    function getMap() {
        return state.mapInstance;
    }

    /**
     * Clears active marker highlight state.
     * Called by the Sheet on detail close to remove the highlight ring.
     */
    function clearActiveState() {
        const map = state.mapInstance;
        if (state.activeFeatureId !== null && map) {
            _setMarkerFeatureState(state.activeFeatureId, { active: false });
            state.activeFeatureId = null;
        }
        state.currentPopupLocationKey = null;
        _updateHoverFilter();
    }

    /**
     * Calls `callback` once, on the first frame that actually draws marker
     * symbols: time to markers as the visitor sees them (Analytics), which is
     * later than handing the data to MapLibre. Each frame schedules one trailing
     * check 100 ms later, so the cost stays small and the last frame is still seen.
     */
    function onFirstMarkersRendered(callback) {
        const map = state.mapInstance;
        if (!map) return;
        let timer = null;
        const check = () => {
            timer = null;
            if (!_styleReady(map) || !map.getLayer('marker-symbols')) return;
            let drawn;
            try {
                drawn = map.queryRenderedFeatures({ layers: ['marker-symbols'] }).length > 0;
            } catch (error) {
                // Newer data is on its way to a tile that still draws the previous data
                onRender();
                return;
            }
            if (!drawn) return;
            map.off('render', onRender);
            callback();
        };
        const onRender = () => { if (timer === null) timer = setTimeout(check, 100); };
        map.on('render', onRender);
        onRender();
    }

    // ========================================
    // PUBLIC API
    // ========================================

    return {
        init,
        toEventLabelColor: _toEventLabelColor,
        applyThemeToLayers,
        getMap,
        getCurrentPopup,
        getCurrentPopupLocationKey,
        getMarkerEventId,
        setPopupContent,
        clearActiveState,
        reloadIconImages,
        updateMarkerData,
        refreshPromotedMarkers,
        setupMarkerInteractions,
        openPopupAtCoordinates,
        registerPopupCallback,
        highlightLocationByKey,
        clearHoverHighlight,
        onFirstMarkersRendered
    };
})();
