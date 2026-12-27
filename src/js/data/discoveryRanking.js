/** Explicit, on-device preferences and a small, inspectable discovery baseline. */
const DiscoveryRanking = (() => {
    const storageKey = `fomo.interests.v1:${window.__CITY__?.domain || location.host}`;
    const types = new Set(['place', 'event', 'tag', 'term']);
    const normalize = value => String(value || '').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
    let entries = [];
    let likes = []; // the tags, words and places of the reader's interests (Interests), which keeps them
    let likesKey = '';
    let taste = () => 0; // (event, place) => how well it fits those interests, 0 to 1
    let revision = 0;
    let cache = new WeakMap();
    const baselineCache = new WeakMap();
    const normalizedTags = new Map();
    let ambiguousPlaces = new Set();
    const appealGroups = [
        ['festival', 'street fair'],
        ['concert', 'live music', 'performance', 'theater', 'comedy', 'screening'],
        ['exhibition', 'art opening'],
        ['free', 'free admission']
    ];
    // Starting within this many hours counts as soon; until this long after the
    // start, someone can still walk in without missing much.
    const SOON_HOURS = 4, JUST_STARTED_HOURS = 1, WORTH_JOINING_HOURS = 1;
    // Under chosen hours, what starts in them goes ahead of what began before, and that
    // ahead of what has no listed time: more than appeal (at most 6) and timing (3) add up to.
    const HOURS_POINTS = 10;
    let storageAvailable = true;
    const indexes = { event: new Map(), place: new Map(), tag: new Map(), term: new Map() };

    function placeKey(place) {
        if (/^[1-9]\d*$/.test(String(place?.id || ''))) return `id:${place.id}`;
        return `${normalize(place?.name)}|${normalize(place?.address)}`;
    }

    function migratePlaces(places) {
        const aliases = new Map();
        for (const place of places) {
            const id = placeKey(place);
            if (!id.startsWith('id:')) continue;
            const legacy = `${normalize(place.name)}|${normalize(place.address)}`;
            if (!aliases.has(legacy)) aliases.set(legacy, { id, label: place.name });
            else if (aliases.get(legacy)?.id !== id) aliases.set(legacy, null);
        }
        if (typeof SimilarityModel !== 'undefined') SimilarityModel.registerPlaces(places);
        const nextAmbiguous = new Set([...aliases].filter(([, target]) => !target).map(([key]) => key));
        const ambiguityChanged = ambiguousPlaces.size !== nextAmbiguous.size
            || [...ambiguousPlaces].some(key => !nextAmbiguous.has(key));
        ambiguousPlaces = nextAmbiguous;
        const canonical = new Set(entries.filter(e => e.type === 'place' && e.id.startsWith('id:')).map(e => e.id));
        const unique = new Map();
        let changed = false;
        for (const entry of entries) {
            const target = entry.type === 'place' && aliases.get(entry.id);
            if (target) {
                changed = true;
                if (canonical.has(target.id)) continue;
            }
            const next = target ? clean({ ...entry, ...target }) : entry;
            unique.set(`${next.type}:${next.id}`, next);
        }
        // Identity migration is background maintenance, not a profile edit that
        // should replace the user's current map/list while more dates load.
        if (changed) { entries = [...unique.values()]; publish(false); }
        else if (ambiguityChanged) reindex();
    }

    function clean(entry) {
        if (!entry || !types.has(entry.type) || ![1, -1].includes(entry.stance)) return null;
        const id = String(entry.id || '').slice(0, 500);
        const label = String(entry.label || '').trim().slice(0, 250);
        if (!id || !label) return null;
        const key = ['tag', 'term'].includes(entry.type) ? normalize(id) : id;
        if (!key) return null;
        return { type: entry.type, id: key,
            label, stance: entry.stance };
    }

    function reindex() {
        Object.values(indexes).forEach(index => index.clear());
        // What is of no interest stays so when an interest has it, too
        [...likes, ...entries].forEach(e => indexes[e.type].set(e.id, e));
        revision++;
        cache = new WeakMap();
        if (typeof SimilarityModel !== 'undefined') SimilarityModel.setPreferences([...entries, ...likes.filter(like => indexes[like.type].get(like.id) === like)]);
    }

    /**
     * @param {Array<{type: 'tag'|'term'|'place', id: string, label: string}>} wanted - Liked as well, for as long as the reader's
     *   interests have them. What is like them comes first; how well an event fits them is said by setTaste
     * @param {string} [key] - Changes with everything that `taste` goes by
     */
    function setLikes(wanted, key = '') {
        const next = wanted.map(like => clean({ ...like, stance: 1 })).filter(Boolean), nextKey = key + JSON.stringify(next);
        if (nextKey === likesKey) return;
        likesKey = nextKey;
        likes = next;
        reindex();
    }

    const setTaste = fit => { taste = fit; };

    /** Forgets these, now that an interest has them. @param {Array<{type: string, id: string}>} taken - Some of `entries()` */
    function drop(taken) {
        const keys = new Set(taken.map(({ type, id }) => `${type}:${id}`));
        entries = entries.filter(({ type, id }) => !keys.has(`${type}:${id}`));
        publish(false);
    }

    /** A stored label is "name — venue" or "name — address"; the name can hold a dash too. */
    function splitLabel(label) {
        const at = label.lastIndexOf(' — ');
        return at < 0 ? [label, ''] : [label.slice(0, at), label.slice(at + 3)];
    }

    function load() {
        try {
            const stored = JSON.parse(localStorage.getItem(storageKey) || '[]');
            const unique = new Map();
            if (Array.isArray(stored)) stored.slice(0, 200).forEach(raw => {
                const e = clean(raw);
                if (e) unique.set(`${e.type}:${e.id}`, e);
            });
            entries = [...unique.values()];
        } catch (_) { entries = []; }
        reindex();
    }

    /** @param {string} [type] - what was changed, if it is one kind only: a star changes no other event's score */
    function publish(notify = true, type = null) {
        reindex();
        try { localStorage.setItem(storageKey, JSON.stringify(entries)); storageAvailable = true; }
        catch (_) { storageAvailable = false; }
        if (notify) document.dispatchEvent(new CustomEvent('fomo:preferences-changed', { detail: { type } }));
    }

    function set(type, id, label, stance) {
        const e = clean({ type, id, label, stance });
        if (!e) return false;
        const index = entries.findIndex(old => old.type === e.type && old.id === e.id);
        if (index < 0 && entries.length >= 200) return false;
        if (index < 0) entries.push(e); else entries[index] = e;
        publish(true, type);
        return true;
    }

    function migrateTagAliases(redirects) {
        const mapping = new Map(Object.entries(redirects || {}).map(([a, b]) => [normalize(a), b]));
        const unique = new Map();
        let changed = false;
        // Existing canonical preferences win if old and new names disagree.
        const sorted = [...entries].sort((a, b) => Number(!mapping.has(a.id)) - Number(!mapping.has(b.id)));
        for (const entry of sorted) {
            const target = entry.type === 'tag' && mapping.get(entry.id);
            const next = target ? clean({ ...entry, id: target, label: target }) : entry;
            changed ||= !!target && (next.id !== entry.id || next.label !== entry.label);
            unique.set(`${next.type}:${next.id}`, next);
        }
        if (changed) { entries = [...unique.values()]; publish(); }
    }

    function remove(type, id) {
        entries = entries.filter(e => !(e.type === type && e.id === id));
        publish(true, type);
    }

    function baseline(event) {
        if (baselineCache.has(event)) return baselineCache.get(event);
        const tags = new Set((event.tags || []).map(tag => {
            if (!normalizedTags.has(tag)) normalizedTags.set(tag, normalize(tag));
            return normalizedTags.get(tag);
        }));
        // These are broad-appeal hypotheses, not measured popularity. Groups
        // cap correlated tags so Music + Concert + Live Music doesn't triple count.
        let appeal = appealGroups.reduce((n, group) => n + Number(group.some(t => tags.has(t))), 0);
        const hosts = new Set();
        for (const url of event.urls || []) {
            try { hosts.add(new URL(url).hostname.replace(/^www\./, '')); } catch (_) {}
        }
        appeal += Math.min(2, Math.max(0, hosts.size - 1));
        baselineCache.set(event, appeal);
        return appeal;
    }

    /**
     * After midnight, the hours until the early morning: what starts later is on
     * the coming day, behind what is still on. At other times, no limit.
     */
    function nightHoursLeft(now) {
        if (nightOf.now !== now) {
            const left = Constants.TIME.EARLY_MORNING_CUTOFF_HOUR - Utils.minuteOfDayInZone(now) / 60;
            Object.assign(nightOf, { now, left: left > 0 ? left : Infinity });
        }
        return nightOf.left;
    }
    const nightOf = { now: null, left: Infinity }; // one pass scores every event for the same instant

    /**
     * Points for a session someone can still make, most for one that starts soon.
     * A run of days gets none: it can be seen on another day. Nor does what is over.
     * @param {Object[]} occurrences - Parsed occurrences
     * @param {Date} now
     * @returns {number} 0 to 3
     */
    function timing(occurrences, now) {
        let best = 0;
        for (const occurrence of occurrences) {
            if (best === 3) break;
            if (Utils.isRun(occurrence)) continue;
            let points = 1; // nearly over, or no time listed
            if (Utils.isTimeListed(occurrence.originalStartTime)) {
                const hours = (occurrence.start - now) / 3600000;
                if (hours >= 0) points = hours <= SOON_HOURS ? 3 : hours <= nightHoursLeft(now) ? 2 : 1;
                else if (Utils.isOccurrenceOver(occurrence, now)) points = 0;
                else if (hours >= -JUST_STARTED_HOURS || Utils.listedEnd(occurrence) - now >= WORTH_JOINING_HOURS * 3600000) points = 2;
            }
            if (points > best) best = points;
        }
        return best;
    }

    function details(event, place) {
        const pk = placeKey(place);
        const cached = cache.get(event);
        if (cached && cached.pk === pk && cached.description === event.description) return cached.value;
        const matches = [];
        const add = entry => { if (entry && !likes.includes(entry)) matches.push(entry); }; // `taste` has weighed those
        add(indexes.event.get(String(event.id)));
        const legacyPlace = `${normalize(place?.name)}|${normalize(place?.address)}`;
        add(indexes.place.get(pk) || (!ambiguousPlaces.has(legacyPlace) && indexes.place.get(legacyPlace)));
        // Audience/topic tags come from the event. Do not inherit a venue's
        // audience (a library can host both children's and adult programming).
        if (indexes.tag.size) new Set([...(event.tags || []), ...(place?.tags || []).filter(tag => tag.startsWith('venue:'))].map(normalize)).forEach(tag => add(indexes.tag.get(tag)));
        if (indexes.term.size) {
            const fields = [event.name, event.description, event.location, ...(event.tags || []), ...(event.keywords || [])]
                .filter(Boolean).map(s => ` ${normalize(s)} `);
            indexes.term.forEach((entry, term) => {
                if (fields.some(field => field.includes(` ${term} `))) add(entry);
            });
        }
        const personal = matches.reduce((sum, e) => sum + e.stance, 0) + taste(event, place);
        const appeal = baseline(event);
        const similarity = typeof SimilarityModel !== 'undefined' ? SimilarityModel.score(event) : 0;
        // event.timing and event.hoursPlace: from FilterManager, for the dates and times on screen
        const value = { personal, appeal, similarity,
            score: personal * 100 + similarity * 20 + appeal + (event.timing || 0) - (event.hoursPlace || 0) * HOURS_POINTS, matches };
        cache.set(event, { pk, description: event.description, value });
        return value;
    }

    function score(event, place) { return details(event, place).score; }

    function topPlaces(candidates, limit, pinned = []) {
        const sorted = [...candidates].sort((a, b) => b.score - a.score || (a.distance || 0) - (b.distance || 0) || a.key.localeCompare(b.key));
        const eligible = new Set(sorted.map(c => c.key));
        const chosen = new Set(pinned.filter(key => eligible.has(key)).slice(0, limit));
        for (const c of sorted) { if (chosen.size >= limit) break; chosen.add(c.key); }
        return chosen;
    }

    load();
    document.addEventListener?.('fomo:similarity-changed', () => {
        // Model downloads and deferred scoring only prepare the next interaction.
        // Publishing preferences-changed here makes each scoring batch redraw the
        // map/list, which can queue more scoring and keep "Updating events" cycling.
        // Invalidate cached scores without changing the currently displayed view.
        revision++;
        cache = new WeakMap();
    });
    window.addEventListener('storage', e => {
        if (e.key === storageKey || e.key === null) {
            load();
            document.dispatchEvent(new CustomEvent('fomo:preferences-changed'));
        }
    });
    return { normalize, placeKey, set, migratePlaces, migrateTagAliases, setLikes, setTaste, drop, splitLabel, remove, details, score, baseline, timing, topPlaces,
        entries: () => entries.map(e => ({ ...e })), revision: () => revision,
        canPersist: () => storageAvailable,
        stance: (type, id) => indexes[type]?.get(['tag', 'term'].includes(type) ? normalize(id) : String(id))?.stance || 0 };
})();
