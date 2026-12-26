/**
 * Rail and ferry lines on the map, each in its own color, lines that share a tunnel side by
 * side, and the nearest stops in an event's card. Quiet until you are close enough to use
 * them: stops from zoom 12.5, their lines' badges from 14 and names from 14.6. A button by
 * the zoom buttons takes them off the map, which is remembered; the cards keep their stops.
 *
 * The data is a file of the city config (`transit`; no file, no transit lines):
 *   systems   {id: {name, short, kind, badge, color, routes: {id: color}}}
 *             kind: 'metro' (solid lines), 'rail' (like a railway) or 'ferry' (dotted)
 *             badge: 'routes' (each route's letter in its color), 'dots' (the name, then a dot
 *             per route) or, if missing, the name in the color of the stop's first route
 *   lines     GeoJSON lines: c color, o place in a bundle (0 is its middle), s system
 *   stations  [name, lng, lat, system, routes]
 */
const TransitLines = (() => {
    const STORAGE_KEY = 'transitLines';
    const LINES = 'transit-lines', STOPS = 'transit-stops';                             // sources
    const LINE_LAYERS = { metro: 'transit-metro', rail: 'transit-rail', ferry: 'transit-ferry' };
    const DOT_LAYER = 'transit-stop-dot', BADGE_LAYER = 'transit-stop';
    const LAYERS = [...Object.values(LINE_LAYERS), DOT_LAYER, BADGE_LAYER];
    const MOST_IN_A_ROW = 7;                                                            // badges on the map
    const WALK = { most: 1600, further: 320, others: 900, detour: 1.25, perMinute: 80 }; // meters

    let map = null, button = null, isShown = true, paintedTheme = '';
    let systems = {}, lines = null, stations = [];
    let loading = null;

    // ========================================
    // DATA
    // ========================================

    /** Asks for the file once. Resolves when it is here, or has failed: then there are no lines. */
    function load() {
        const url = globalThis.__CITY__?.transit;
        if (!url) return Promise.resolve();
        return loading ??= fetch(url, { priority: 'low' }).then(response => {
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            return response.json();
        }).then(data => {
            ({ systems, lines } = data);
            stations = data.stations.map(([name, lng, lat, system, routes]) => ({ name, lng, lat, system, routes }));
        }).catch(error => {
            console.warn('Transit lines did not load:', error);
            loading = null; // the next card asks again
        });
    }

    /** The badges of a stop: { text, color, shape }, shape 'round', 'dot' or none. */
    function badges({ system, routes }, isShort) {
        const { name, short = name, badge, color, routes: colors = {} } = systems[system];
        if (badge === 'routes') return routes.map(route => ({ text: route, color: colors[route], shape: route.length === 1 ? 'round' : '' }));
        const own = { text: isShort ? short : name, color: badge !== 'dots' && colors[routes[0]] || color, shape: '' };
        return badge === 'dots' ? [own, ...routes.map(route => ({ text: '', color: colors[route], shape: 'dot' }))] : [own];
    }

    const toOklch = color => {
        const n = parseInt(color.slice(1), 16);
        return ColorUtils.rgbToOklch(n >> 16, n >> 8 & 255, n & 255);
    };
    const inkOn = color => toOklch(color).L > 0.75 ? '#141310' : '#ffffff';

    /** The official color, kept clear of the ground it is drawn on. */
    function lineColor(color, theme) {
        const { L, C, h } = toOklch(color);
        return theme === 'light' ? ColorUtils.oklchToHex(Math.min(L, 0.72), C, h)
            : ColorUtils.oklchToHex(Math.max(L, 0.56), C * (L < 0.4 ? 0.85 : 1), h);
    }

    // ========================================
    // ON THE MAP
    // ========================================

    const imageId = (station, theme) => ['transit', theme, station.system, ...station.routes].join('-');

    /** A row of badges (two, for the largest stations) as a map image. */
    function drawBadges(station, theme) {
        const all = badges(station, true), perRow = all.length > MOST_IN_A_ROW ? Math.ceil(all.length / 2) : all.length;
        const size = 20, gap = 2, edge = 2, dot = 9, scale = Math.max(2, Math.ceil(devicePixelRatio));
        const context = document.createElement('canvas').getContext('2d'), { canvas } = context;
        const font = '700 13.5px InterVariable, Inter, sans-serif';
        context.font = font;
        const widthOf = badge => badge.shape === 'dot' ? dot : badge.shape === 'round' ? size : Math.ceil(context.measureText(badge.text).width) + 10;
        const rows = [];
        for (let i = 0; i < all.length; i += perRow) rows.push(all.slice(i, i + perRow));
        const widths = rows.map(row => row.reduce((sum, badge) => sum + widthOf(badge) + gap, -gap));
        const width = Math.max(...widths) + 2 * edge, height = rows.length * (size + gap) - gap + 2 * edge;
        canvas.width = width * scale;
        canvas.height = height * scale;
        context.scale(scale, scale);
        Object.assign(context, { font, textAlign: 'center', textBaseline: 'alphabetic' });
        const block = (x, y, w, h, radius, color) => {
            context.fillStyle = color;
            context.beginPath();
            context.roundRect(x, y, w, h, radius);
            context.fill();
        };
        // A plate keeps the stop's own dot from showing between its badges
        block(0.5, 0.5, width - 1, height - 1, 12, theme === 'light' ? '#ffffff' : '#17181b');
        rows.forEach((row, i) => {
            let x = (width - widths[i]) / 2;
            const y = edge + i * (size + gap);
            for (const badge of row) {
                const w = widthOf(badge), isDot = badge.shape === 'dot', side = isDot ? dot : size;
                block(x, y + (size - side) / 2, w, side, badge.shape ? side / 2 : 5, badge.color);
                context.fillStyle = inkOn(badge.color);
                if (badge.text) context.fillText(badge.text, x + w / 2, y + size / 2 + 4.85);
                x += w + gap;
            }
        });
        return [context.getImageData(0, 0, canvas.width, canvas.height), { pixelRatio: scale }];
    }

    /** Stops with fewer lines give way to those with more, and all of them to the railroads'. */
    function stopFeature(station) {
        const { badge } = systems[station.system];
        return {
            type: 'Feature',
            geometry: { type: 'Point', coordinates: [station.lng, station.lat] },
            properties: {
                name: station.name,
                dark: imageId(station, 'dark'), light: imageId(station, 'light'),
                rows: badges(station, true).length > MOST_IN_A_ROW ? 2 : 1,
                rank: -station.routes.length - (badge === 'routes' ? 0 : badge === 'dots' ? 0.5 : 2)
            }
        };
    }

    const byZoom = (...stops) => ['interpolate', ['linear'], ['zoom'], ...stops];

    function addLayers() {
        if (!map.getSource(LINES)) map.addSource(LINES, { type: 'geojson', data: lines, tolerance: 0.2 });
        if (!map.getSource(STOPS)) map.addSource(STOPS, { type: 'geojson', data: { type: 'FeatureCollection', features: stations.map(stopFeature) } });
        // Names of streets and areas stay on top of the lines
        const before = map.getLayer('roads-labels-major') ? 'roads-labels-major' : undefined;
        const width = share => byZoom(...[[10, 0.8], [12, 1.3], [14, 2.1], [16, 3.4], [18, 5]].flatMap(([zoom, px]) => [zoom, px * share]));
        const offset = byZoom(...[[10, 0.8], [12, 1.3], [14, 2.1], [16, 3.4], [18, 5]].flatMap(([zoom, px]) => [zoom, ['*', ['get', 'o'], px + 0.25]]));
        const addLines = (kind, share, cap, dashes) => map.addLayer({
            id: LINE_LAYERS[kind], type: 'line', source: LINES,
            filter: ['in', ['get', 's'], ['literal', Object.keys(systems).filter(id => systems[id].kind === kind)]],
            // Round, so a line that changes sides at a junction does not show a gap
            layout: { 'line-cap': cap, 'line-join': 'round' },
            paint: { 'line-width': width(share), 'line-offset': offset, ...(dashes && { 'line-dasharray': dashes }) }
        }, before);
        addLines('metro', 1, 'round');
        addLines('rail', 0.9, 'butt', [4, 1.5]);
        addLines('ferry', 0.7, 'round', [0.1, 2.6]);
        map.addLayer({
            id: DOT_LAYER, type: 'circle', source: STOPS, minzoom: 12.5,
            paint: { 'circle-radius': byZoom(12.5, 1.4, 14, 2.8, 17, 4.2), 'circle-stroke-width': byZoom(13, 0.4, 15, 1.1) }
        }, before);
        map.addLayer({
            id: BADGE_LAYER, type: 'symbol', source: STOPS, minzoom: 14,
            layout: {
                'icon-padding': 3, 'icon-size': byZoom(14, 0.84, 16, 1, 18, 1.15),
                'text-field': ['step', ['zoom'], '', 14.6, ['get', 'name']], 'text-font': ['Inter Regular'],
                'text-size': byZoom(14.6, 12.5, 16, 14, 18, 15.5), 'text-anchor': 'top', 'text-max-width': 9, 'text-optional': true,
                'text-offset': ['match', ['get', 'rows'], 2, ['literal', [0, 1.65]], ['literal', [0, 0.95]]],
                'symbol-sort-key': ['get', 'rank']
            }
        }, before);
        paintedTheme = '';
    }

    function paint(theme) {
        paintedTheme = theme;
        for (const station of stations) {
            const id = imageId(station, theme);
            if (!map.hasImage(id)) map.addImage(id, ...drawBadges(station, theme));
        }
        const isLight = theme === 'light', style = getComputedStyle(document.documentElement);
        const token = name => style.getPropertyValue(name).trim();
        const colors = [...new Set(lines.features.map(line => line.properties.c))];
        const color = ['match', ['get', 'c'], ...colors.flatMap(c => [c, lineColor(c, theme)]), '#888888'];
        for (const [kind, id] of Object.entries(LINE_LAYERS)) {
            const most = kind !== 'metro' ? 0.8 : isLight ? 0.95 : 0.9;
            map.setPaintProperty(id, 'line-color', color);
            map.setPaintProperty(id, 'line-opacity', byZoom(10, most * 0.62, 13, most * 0.85, 15, most));
        }
        map.setPaintProperty(DOT_LAYER, 'circle-color', isLight ? '#ffffff' : '#f2efe6');
        map.setPaintProperty(DOT_LAYER, 'circle-stroke-color', isLight ? '#333333' : '#15161a');
        map.setLayoutProperty(BADGE_LAYER, 'icon-image', ['get', theme]);
        map.setPaintProperty(BADGE_LAYER, 'text-color', token('--primary-text'));
        map.setPaintProperty(BADGE_LAYER, 'text-halo-color', token('--primary-bg'));
        map.setPaintProperty(BADGE_LAYER, 'text-halo-width', 2.2);
    }

    /** Puts on the map what is missing there: at first, and after a change of theme, which drops every layer. */
    function draw() {
        if (!lines || !map.style) return;
        const hasLayers = Boolean(map.getLayer(BADGE_LAYER));
        if (!hasLayers && (!isShown || !map.isStyleLoaded())) return;
        if (!hasLayers) addLayers();
        const theme = Utils.getCurrentTheme(), visibility = isShown ? 'visible' : 'none';
        if (isShown && paintedTheme !== theme) paint(theme);
        for (const id of LAYERS) {
            if ((map.getLayoutProperty(id, 'visibility') || 'visible') !== visibility) map.setLayoutProperty(id, 'visibility', visibility);
        }
    }

    function toggle() {
        isShown = !isShown;
        if (isShown) Utils.SafeStorage.removeItem(STORAGE_KEY); else Utils.SafeStorage.setItem(STORAGE_KEY, 'off');
        button.setAttribute('aria-pressed', String(isShown));
        draw();
    }

    function createToggle() {
        const toggleButton = document.createElement('button');
        toggleButton.type = 'button';
        toggleButton.id = 'transit-toggle';
        toggleButton.title = 'Show transit lines';
        toggleButton.setAttribute('aria-label', 'Transit lines');
        toggleButton.setAttribute('aria-pressed', String(isShown));
        toggleButton.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M12 2c-4.4 0-8 .5-8 4v9.500A3.500 3.500 0 0 0 7.500 19L6 20.500v.5h2.200l2-2h3.600l2 2H18v-.5L16.500 19a3.500 3.500 0 0 0 3.500-3.500V6c0-3.500-3.600-4-8-4Zm-4.500 15a1.500 1.500 0 1 1 0-3 1.500 1.500 0 0 1 0 3Zm3.500-7H6V6h5v4Zm2 0V6h5v4h-5Zm3.500 7a1.500 1.500 0 1 1 0-3 1.500 1.500 0 0 1 0 3Z"/></svg>';
        toggleButton.addEventListener('click', toggle);
        return toggleButton;
    }

    /**
     * Adds the button and the lines. Called when the app has started: nothing waits for it.
     * @param {maplibregl.Map} mapInstance
     */
    function init(mapInstance) {
        if (!globalThis.__CITY__?.transit) return;
        map = mapInstance;
        isShown = Utils.SafeStorage.getItem(STORAGE_KEY) !== 'off';
        button = createToggle();
        document.querySelector('.maplibregl-ctrl-bottom-right .maplibregl-ctrl-group')?.prepend(button);
        for (const type of ['style.load', 'idle']) map.on(type, () => queueMicrotask(draw));
        if (isShown) load().then(draw);
        // Shown later: the file is asked for then
        button.addEventListener('click', () => { if (isShown) load().then(draw); });
    }

    // ========================================
    // IN A CARD
    // ========================================

    /**
     * The stops to walk to: the nearest one with frequent trains, a second if it is about as
     * close and has other lines, and any railroad or ferry that is no farther than that.
     * @param {{lat: number, lng: number}} at
     */
    function nearest(at) {
        const near = stations.map(station => ({ ...station, meters: Utils.calculateHaversineDistance(at, station) }))
            .filter(station => station.meters < WALK.most).sort((a, b) => a.meters - b.meters);
        const isMetro = station => systems[station.system].kind === 'metro';
        const [first, ...metros] = near.filter(isMetro);
        const second = metros.find(({ meters, routes }) => meters < first.meters + WALK.further && routes.some(route => !first.routes.includes(route)));
        const reach = first ? Math.min(WALK.others, first.meters + WALK.further) : WALK.most, seen = new Set();
        const others = near.filter(station => !isMetro(station) && station.meters < reach && !seen.has(station.system) && seen.add(station.system));
        return [first, second, ...others.slice(0, 2)].filter(Boolean);
    }

    function createBadge({ text, color, shape }) {
        const badge = document.createElement('i');
        badge.className = ['transit-badge', shape && `is-${shape}`].filter(Boolean).join(' ');
        badge.textContent = text;
        badge.style.background = color;
        badge.style.color = inkOn(color);
        return badge;
    }

    /** "F G  Carroll St  16 min walk", one line per stop. Filled in when the file has loaded. */
    function createNearby(venue) {
        const at = { lat: Number(venue.lat), lng: Number(venue.lng) };
        if (!globalThis.__CITY__?.transit || !Number.isFinite(at.lat) || !Number.isFinite(at.lng)) return null;
        const box = document.createElement('div');
        box.className = 'transit-nearby';
        const fill = () => box.append(...nearest(at).map(station => {
            const line = document.createElement('p'), marks = document.createElement('span'), name = document.createElement('b');
            marks.className = 'transit-badges';
            marks.append(...badges(station).map(createBadge));
            name.textContent = station.name;
            // A street grid is longer than a straight line
            const minutes = Math.max(1, Math.round(station.meters * WALK.detour / WALK.perMinute));
            line.append(marks, ' ', name, ` ${minutes} min walk`);
            return line;
        }));
        if (lines) fill(); else load().then(() => { if (lines) fill(); });
        return box;
    }

    return { init, load, nearest, createNearby };
})();
