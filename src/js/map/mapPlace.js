/**
 * The name of the area the map shows ("Astoria", "Brooklyn"), for the headline: the
 * smallest one that covers most of the middle of the map.
 *
 * Each point of a grid goes to the area of its nearest venue, so this measures ground, not
 * venues. By ground alone a few venues across a river can own its shore while every event is
 * on this side. So the name also has to fit the events in view: it stands with three in ten
 * of the places that have them, or with one in ten if no other area has most. Else ground
 * and events decide together, and the more places have events, the more they count.
 */
const MapPlace = (() => {
    const REACH = 0.42;         // of the shorter side of the window, from the middle
    const STEPS = 4;            // grid points on each side of the middle
    const NEAR = 0.4;           // of the reach: farther from a venue, open water belongs to no one
    const MOST = 0.58, STILL_MOST = 0.5; // the name on show holds on a little longer, so it does not flicker at a border

    let shown = '';

    /** Adds `weight` to every area in the list. */
    function vote(votes, areas, weight) {
        for (const area of areas) votes.set(area, (votes.get(area) || 0) + weight);
        return weight;
    }

    /**
     * @param {Object} view
     * @param {maplibregl.Map} view.map
     * @param {{lng: number, lat: number}} view.center - Of the part of the map nothing covers
     * @param {Object} view.locations - Venues by location key
     * @param {Iterable<string>} view.eventKeys - Location keys of what matches in view
     * @returns {string} An area of the neighborhood filter, or '' when none covers most of it
     */
    function find({ map, center, locations, eventKeys }) {
        const middle = map.project([center.lng, center.lat]);
        const reach = Math.min(window.innerWidth, window.innerHeight) * REACH, step = reach / STEPS;
        const venues = [];
        for (const [key, location] of Object.entries(locations)) {
            const at = Utils.parseLocationKey(key);
            if (!at) continue;
            const point = map.project([at.lng, at.lat]), x = point.x - middle.x, y = point.y - middle.y;
            if (Math.abs(x) > reach * (1 + NEAR) || Math.abs(y) > reach * (1 + NEAR)) continue;
            const areas = NeighborhoodSelector.areasOf(location.tags);
            if (areas.size) venues.push({ x, y, areas });
        }

        const ground = new Map(), events = new Map();
        let groundTotal = 0, eventTotal = 0;
        for (let gx = -reach; gx <= reach; gx += step) {
            for (let gy = -reach; gy <= reach; gy += step) {
                const fromMiddle = (gx * gx + gy * gy) / (reach * reach);
                if (fromMiddle > 1) continue;
                let best = null, nearest = (reach * NEAR) ** 2;
                for (const venue of venues) {
                    const distance = (venue.x - gx) ** 2 + (venue.y - gy) ** 2;
                    if (distance < nearest) { nearest = distance; best = venue; }
                }
                if (best) groundTotal += vote(ground, best.areas, Math.exp(-fromMiddle * 2.5));
            }
        }
        for (const key of eventKeys) {
            const areas = NeighborhoodSelector.areasOf(locations[key]?.tags);
            if (areas.size) eventTotal += vote(events, areas, 1);
        }
        return choose({ ground, groundTotal, events, eventTotal });
    }

    function choose({ ground, groundTotal, events, eventTotal }) {
        if (!groundTotal && !eventTotal) return shown;
        const names = [...new Set([...ground.keys(), ...events.keys()])], { areaSize } = NeighborhoodSelector;
        const ofGround = name => groundTotal ? (ground.get(name) || 0) / groundTotal : 0;
        const ofEvents = name => eventTotal ? (events.get(name) || 0) / eventTotal : 0;
        const smallestWithMost = share => names.filter(name => share(name) >= (name === shown ? STILL_MOST : MOST))
            .sort((a, b) => areaSize(a) - areaSize(b) || share(b) - share(a))[0] || '';
        const isApart = (a, b) => !NeighborhoodSelector.areasOf([a]).has(b) && !NeighborhoodSelector.areasOf([b]).has(a);

        const name = smallestWithMost(ofGround);
        const fits = name && (ofEvents(name) >= 0.3
            || (ofEvents(name) >= 0.1 && !names.some(other => ofEvents(other) > 0.5 && isApart(other, name))));
        if (!eventTotal || fits) return shown = name;
        const trust = 2 * eventTotal / (eventTotal + 5);
        return shown = smallestWithMost(groundTotal ? other => (ofGround(other) + trust * ofEvents(other)) / (1 + trust) : ofEvents);
    }

    return { find };
})();
