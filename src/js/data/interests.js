/**
 * Interests: filters of one's own, kept under a name. "Dance nights" is Swing, Contra, any
 * event with the words "square dance", and all that is on at one club.
 *
 * The row below the headline (OwnRow) turns them on: one, or all of one's own. The dates and
 * the filters narrow that further, so an interest says what and where, never when. What was on
 * last is on again when the map opens.
 *
 * Nobody has to say how the tags in one go together, see "What fits". Any of its topics will do,
 * and events with more of them, or that are more about them, come first (`fitOf`, for
 * DiscoveryRanking; also while everything is shown). A condition narrows: Free and Food are free
 * food. A place stands beside the topics: what is on there fits whatever it is about, and goes
 * first when it is one of them, too. Events that only come close are left out, and the list
 * offers them (`close`).
 *
 * The places that the reader follows (the button on a card, PreferenceUI) are one of the
 * interests, "My places": it is there from the first place to the last, and holds nothing else.
 *
 * Everything stays in this browser. A link holds the whole interest; whoever opens it has it
 * as a guest until they keep it.
 *
 * @typedef {Object} Interest
 * @property {string} id
 * @property {string} name - '' while it goes by what is in it, see nameOf
 * @property {Array<[string, 'selected'|'required'|'forbidden']>} tags - Topics, venue types,
 *   organizers, and words as "word:square dance"
 * @property {string[]} formats
 * @property {string[]} areas - The highest ones: "Brooklyn", not all that is in it
 * @property {Array<[number, string]>} places - The id of each and its name, for when nothing is on there
 * @property {string} color - One of InterestLook.COLORS, or '' for the usual one
 * @property {string} icon - Its name in the catalog of icons, or '' while it goes by what is in it
 *
 * @module Interests
 */
const Interests = (() => {
    const KEY = `fomo.interestSets.v1:${window.__CITY__?.domain || location.host}`;
    const MOST = { interests: 40, parts: 60, places: 200, name: 60, part: 100, likes: 100, linked: 5, link: 6000 };
    const STATES = ['selected', 'required', 'forbidden'];
    const WORD = 'word:';
    const GUEST = 'guest:';
    const ALL = 'all';
    const PLACES = 'places';        // the id of "My places"
    // How sure one is of an event, 0 to 1. What it is about counts most (SimilarityModel.about), so an event
    // all about one topic can go before one that has two of them in passing
    const FIT = { topic: .8, passing: .5, unknown: .75, clearly: .5, place: .7, condition: .5, close: .35 };

    let own = [], guests = [];
    let last = [];                  // what the map opens with: ids, or ALL, also of those still to come
    let selected = null;            // ids; null = no filter, everything
    let isKept = true;              // whether the browser saves them
    let redirects = {};             // old name of a tag -> its name now
    let revision = 0;
    const aliases = new Map();      // id of a guest that was kept -> its id now, for the browser's Back
    let tests = new WeakMap();      // interest -> its test of an event, see compile
    let left = [];                  // events that come close to what is on, see filter
    let isWide = false;             // whether they are shown as well
    const fitted = new WeakMap();   // event -> { key, fit }, see fitOf
    let likesFrom = null;           // id of the one made from old likes, until the tags have loaded
    let tookStars = false;          // whether places came over from the stars they had
    const texts = new Map();        // event id -> { name, description, text }: events are copied for every filter

    const cut = (value, length) => String(value ?? '').trim().slice(0, length);
    const isWord = tag => tag.startsWith(WORD);
    const isEmpty = ({ tags, formats, areas, places }) => !tags.length && !formats.length && !areas.length && !places.length;

    // ========================================
    // KEEPING THEM
    // ========================================

    /** An interest from storage, a link or the filters, with only what it may have. */
    function clean({ id, name, tags, formats, areas, places, color, icon } = {}) {
        const names = list => [...new Set((Array.isArray(list) ? list : []).filter(value => typeof value === 'string')
            .map(value => cut(value, MOST.part)).filter(Boolean))].slice(0, MOST.parts);
        const byTag = new Map();
        for (const [raw, state] of (Array.isArray(tags) ? tags : []).filter(Array.isArray)) {
            const tag = typeof raw === 'string' && (isWord(raw) ? WORD + DiscoveryRanking.normalize(cut(raw.slice(WORD.length), MOST.part)) : cut(raw, MOST.part));
            if (tag && tag !== WORD && STATES.includes(state)) byTag.set(tag, state);
        }
        const byPlace = new Map();
        for (const [placeId, label] of (Array.isArray(places) ? places : []).filter(Array.isArray)) {
            if (Number.isSafeInteger(placeId) && placeId > 0) byPlace.set(placeId, cut(label, MOST.part) || 'A place');
        }
        return { id: cut(id, 40), name: cut(name, MOST.name), tags: [...byTag].slice(0, MOST.parts), formats: names(formats), areas: names(areas),
            places: [...byPlace].slice(0, MOST.places), color: asKey(color), icon: asKey(icon) };
    }

    /** The name of a color or an icon. Whether there is one of that name, InterestLook knows. */
    const asKey = value => typeof value === 'string' && /^[a-z0-9-]{1,80}$/.test(value) ? value : '';

    function save() {
        try { localStorage.setItem(KEY, JSON.stringify({ interests: own, start: last })); isKept = true; }
        catch { isKept = false; }
    }

    function load() {
        let stored = null;
        try { stored = JSON.parse(localStorage.getItem(KEY)); } catch { /* storage is off, or holds something else */ }
        const ids = new Set();
        own = (Array.isArray(stored?.interests) ? stored.interests : []).map(clean)
            .filter(interest => interest.id && !interest.id.startsWith(GUEST) && !isEmpty(interest) && !ids.has(interest.id) && ids.add(interest.id)).slice(0, MOST.interests + 1);
        last = stored?.start === ALL ? ALL : (Array.isArray(stored?.start) ? stored.start : []).filter(id => ids.has(id));
        // Tags and words that were liked before there were interests
        const liked = stored ? [] : DiscoveryRanking.entries().filter(({ type, stance }) => stance === 1 && (type === 'tag' || type === 'term'));
        if (liked.length) {
            own = [clean({ id: likesFrom = newId(), name: 'What I like', tags: liked.map(({ type, label }) => [type === 'term' ? WORD + label : label, 'selected']) })];
            save();
            if (isKept) DiscoveryRanking.drop(liked);
        }
        takeStars();
    }

    /**
     * Places had a star before one could follow them. A star from before places had ids waits until they have
     * loaded, and DiscoveryRanking has given it one.
     */
    function takeStars() {
        const starred = DiscoveryRanking.entries().filter(({ type, id, stance }) => type === 'place' && stance === 1 && /^id:\d+$/.test(id));
        if (!starred.length) return false;
        const places = [...(get(PLACES)?.places || []), ...starred.map(({ id, label }) => [Number(id.slice('id:'.length)), DiscoveryRanking.splitLabel(label)[0]])];
        own = [clean({ ...get(PLACES), id: PLACES, places }), ...own.filter(({ id }) => id !== PLACES)];
        tookStars = true;
        save();
        if (isKept) DiscoveryRanking.drop(starred);
        return true;
    }

    const newId = () => `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;

    /** Those that say what comes first: the ones that are on, or all of one's own while everything is shown. */
    const speaking = () => selected ? selected.map(get) : own.filter(interest => !isEmpty(interest));

    /** What comes first in the list and on the map. Events are not alike for being free, so conditions stay here. */
    function passOnLikes() {
        const places = new Map(speaking().flatMap(({ places }) => places));
        const wanted = speaking().flatMap(({ tags }) => tags).filter(([tag, state]) => state !== 'forbidden' && !Utils.conditionOf(tag)).map(([tag]) => tag);
        DiscoveryRanking.setLikes([...[...new Set(wanted)]
            .map(tag => isWord(tag) ? { type: 'term', id: tag.slice(WORD.length), label: tag.slice(WORD.length) } : { type: 'tag', id: tag, label: tag }),
        ...[...places].map(([id, label]) => ({ type: 'place', id: `id:${id}`, label }))].slice(0, MOST.likes), JSON.stringify(speaking()));
    }

    /**
     * @param {boolean} isView - Whether other events fit now, or only names, buttons and the order change
     * @param {boolean} [isChoice] - Whether others are on
     */
    function tell(isView, isChoice = false) {
        revision++;
        document.dispatchEvent(new CustomEvent('fomo:interests-changed', { detail: { isView, isChoice } }));
    }

    function changed(isView) {
        save();
        passOnLikes();
        tell(isView);
    }

    const get = id => own.find(interest => interest.id === id) || guests.find(interest => interest.id === id);
    const isOn = id => Boolean(selected?.includes(id));
    const allIds = () => own.filter(interest => !isEmpty(interest)).map(({ id }) => id);

    /** Whether all of one's own are on, and they are more than one. */
    function isAll() {
        const ids = allIds();
        return ids.length > 1 && selected?.length === ids.length && ids.every(isOn);
    }

    const isFull = () => own.filter(({ id }) => id !== PLACES).length >= MOST.interests;

    /** @returns {Interest|null} the new one; null when there are as many as fit */
    function add(content = {}) {
        if (isFull()) return null;
        const interest = clean({ ...content, id: newId() });
        own = [...own, interest];
        changed(false);
        return interest;
    }

    /** @param {Partial<Interest>} change */
    function update(id, change) {
        const old = own.find(interest => interest.id === id);
        if (!old) return;
        const next = clean({ ...old, ...change, id }), wasOn = isOn(id), wasAll = isAll();
        own = own.map(interest => interest === old ? next : interest);
        // A new one is among all of them once something is in it. With nothing in it, it is no filter
        if (wasAll) choose(allIds());
        else if (wasOn && isEmpty(next)) choose(selected.filter(other => other !== id));
        const isOther = ['tags', 'formats', 'areas', 'places'].some(part => JSON.stringify(old[part]) !== JSON.stringify(next[part]));
        changed((wasOn || isOn(id)) && isOther);
    }

    /** @returns {function()} puts it back as it was */
    function remove(id) {
        const before = own, wasOn = isOn(id);
        own = own.filter(interest => interest.id !== id);
        if (wasOn) choose(selected.filter(other => other !== id));
        changed(wasOn);
        return () => {
            const at = before.findIndex(interest => interest.id === id);
            own = [...own.slice(0, at), before[at], ...own.slice(at)];
            if (wasOn) choose([...(selected || []), id]);
            changed(wasOn);
        };
    }

    const isFollowed = placeId => Boolean(get(PLACES)?.places.some(([id]) => id === placeId));

    /** @param {{id: number, name: string}} place @returns {boolean} false when there are as many as fit */
    function follow({ id, name }) {
        const mine = get(PLACES), places = mine?.places || [];
        if (isFollowed(id)) return true;
        if (places.length >= MOST.places) return false;
        // Not to come last any more
        if (DiscoveryRanking.stance('place', `id:${id}`) === -1) DiscoveryRanking.remove('place', `id:${id}`);
        if (mine) update(PLACES, { places: [...places, [id, name]] });
        else {
            const wasAll = isAll();
            own = [clean({ id: PLACES, places: [[id, name]] }), ...own]; // the first of one's own in the row
            if (wasAll) choose(allIds());
            changed(wasAll);
        }
        return true;
    }

    function unfollow(id) {
        const left = (get(PLACES)?.places || []).filter(([other]) => other !== id);
        if (left.length) update(PLACES, { places: left });
        else if (get(PLACES)) remove(PLACES);
    }

    /** Leaves out those with nothing in them. @returns {string[]} the names given to them */
    function dropEmpty() {
        const empty = own.filter(isEmpty);
        if (!empty.length) return [];
        own = own.filter(interest => !isEmpty(interest));
        changed(false);
        return empty.map(({ name }) => name).filter(Boolean);
    }

    const rename = tag => Object.hasOwn(redirects, tag) ? redirects[tag] : tag;
    const withNewNames = interest => clean({ ...interest, tags: interest.tags.map(([tag, state]) => [rename(tag), state]) });

    /** Tags have new names now and then. Called when they have loaded, and it is known which are conditions. */
    function migrateTags(byOldName) {
        redirects = byOldName || {};
        tests = new WeakMap();
        splitLikes();
        if (own.some(({ tags }) => tags.some(([tag]) => rename(tag) !== tag))) {
            own = own.map(withNewNames);
            save();
        }
        guests = guests.map(withNewNames);
        passOnLikes();
    }

    /** Called when places have loaded: they have new names now and then, and stars from before they had ids can come over. */
    function migratePlaces(loaded) {
        const names = new Map(loaded.map(({ id, name, short_name: shortName }) => [id, Utils.formatPlain(shortName || name || '')]).filter(([, name]) => name));
        const withNames = interest => interest.places.some(([id, name]) => names.has(id) && names.get(id) !== name)
            ? clean({ ...interest, places: interest.places.map(([id, name]) => [id, names.get(id) || name]) }) : interest;
        const before = [...own, ...guests];
        own = own.map(withNames);
        guests = guests.map(withNames);
        const isRenamed = [...own, ...guests].some((interest, i) => interest !== before[i]);
        const hasMore = takeStars();
        if (isRenamed && !hasMore) save();
        if (!isRenamed && !hasMore) return;
        passOnLikes();
        tell(false);
    }

    /** Whoever liked Free and Jazz did not ask for free jazz only: what was a condition among old likes gets its own. */
    function splitLikes() {
        const from = own.find(({ id }) => id === likesFrom);
        likesFrom = null;
        const groups = new Map();
        for (const part of from?.tags || []) {
            const group = Utils.conditionOf(part[0]);
            groups.set(group, [...(groups.get(group) || []), part]);
        }
        if (groups.size < 2) return;
        const [first, ...others] = [...groups].sort(([a], [b]) => Boolean(a) - Boolean(b)).map(([, tags]) => tags);
        own = own.flatMap(interest => interest === from ? [clean({ ...from, tags: first }), ...others.map(tags => clean({ id: newId(), tags }))] : [interest]);
        save();
    }

    // ========================================
    // WHICH ARE ON
    // ========================================

    function setIds(ids) {
        const known = [...new Set(ids || [])].map(id => aliases.get(id) || id).filter(id => get(id) && !isEmpty(get(id)));
        // In the order of the row
        selected = known.length ? [...own, ...guests].map(({ id }) => id).filter(id => known.includes(id)) : null;
        left = [];
        isWide = false;
    }

    /** What the reader has on, and will have the next time. A guest is gone by then, and changes nothing. */
    function choose(ids) {
        setIds(ids);
        const mine = (selected || []).filter(id => !id.startsWith(GUEST));
        if (!selected || mine.length) last = isAll() ? ALL : mine;
    }

    /** @param {string[]|null} ids - null for everything */
    function setSelection(ids, { isQuiet = false } = {}) {
        const before = JSON.stringify([selected, last]);
        choose(ids);
        const isOther = before !== JSON.stringify([selected, last]);
        if (isOther) { save(); passOnLikes(); }
        // Said even when they were on: another view, such as the saved events, may lie over them
        if (!isQuiet) tell(true, true);
        else if (isOther) revision++;
    }

    // ========================================
    // WHAT FITS
    // ========================================

    /** All that is written about an event, for whole words to be found in. */
    function textOf(event) {
        const known = texts.get(event.id);
        if (known && known.name === event.name && known.description === event.description) return known.text;
        const text = [event.name, event.description, event.location, ...(event.tags || []), ...(event.keywords || [])]
            .filter(Boolean).map(part => ` ${DiscoveryRanking.normalize(part)} `).join('|');
        texts.set(event.id, { name: event.name, description: event.description, text });
        return text;
    }

    /** Whether the words are in it as they stand, or with an s. */
    function hasWords(event, words) {
        const text = textOf(event);
        return text.includes(` ${words} `) || text.includes(` ${words}s `);
    }

    /**
     * What an event has of an interest: null when it does not fit, else { topics, met, isThere, isClose }, the topics and
     * words it has, the conditions it meets, whether it is at one of the places, and whether it lacks a condition. It
     * needs a topic, a venue type and an area, where the interest has some, or to be at one of the places; and in any case
     * one of the formats and everything that is required. `known`: Utils.eventFilterTags of the event.
     */
    function compile({ tags, formats, areas, places }) {
        const there = new Set(places.map(([id]) => id)), inState = wanted => tags.filter(([, state]) => state === wanted).map(([tag]) => tag);
        const required = inState('required'), forbidden = inState('forbidden'), groups = new Map();
        for (const tag of inState('selected')) groups.set(groupOf(tag), [...(groups.get(groupOf(tag)) || []), tag]);
        const { tag: topics = [], venue: venues = [], ...rest } = Object.fromEntries(groups), conditions = Object.values(rest);
        const always = required.filter(tag => groupOf(tag) === 'tag');
        const isElsewhere = !there.size || Boolean(topics.length || venues.length || areas.length); // whether it says more than the places
        const match = (event, known, place) => {
            if (formats.length && !formats.includes(FormatSelector.formatOf(event.event_type))) return null;
            const has = tag => isWord(tag) ? hasWords(event, tag.slice(WORD.length)) : known.has(tag);
            if (forbidden.some(has) || !required.every(has)) return null;
            const isThere = there.has(place?.id), found = topics.filter(has);
            if (!isThere) {
                if (!isElsewhere || (venues.length && !venues.some(has)) || (topics.length && !found.length)) return null;
                if (areas.length) {
                    const within = NeighborhoodSelector.areasOf([...known]);
                    if (!areas.some(area => within.has(area))) return null;
                }
            }
            const met = conditions.map(group => group.filter(has)), isClose = met.some(group => !group.length);
            return isClose && !hasSubject ? null : { topics: [...always, ...found], met: met.flat(), isThere, isClose };
        };
        // Whether it says what an event is about. "Free" does not, nor does "Brooklyn"
        const hasSubject = Boolean(topics.length || always.length || formats.length || venues.length || there.size);
        return { match, hasSubject, conditions: conditions.flat() };
    }

    const groupOf = tag => isWord(tag) ? 'tag' : Utils.tagGroup(tag);

    function testOf(interest) {
        if (!tests.has(interest)) tests.set(interest, compile(interest));
        return tests.get(interest);
    }

    function fits(interest, event, place) {
        const match = testOf(interest).match(event, Utils.eventFilterTags(event, place), place);
        return Boolean(match && !match.isClose);
    }

    /**
     * The events that fit an interest that is on; all of them when none is. Those that come close are kept apart: food
     * that is not marked free, and what is only free while there are interests that say more.
     */
    function filter(events, placeOf) {
        left = [];
        if (!selected) return events;
        const on = selected.map(id => testOf(get(id))), saysMore = on.some(({ hasSubject }) => hasSubject);
        return events.filter(event => {
            const place = placeOf(event), known = Utils.eventFilterTags(event, place);
            let isClose = false;
            for (const { match, hasSubject } of on) {
                const found = match(event, known, place);
                if (found && !found.isClose && (hasSubject || !saysMore)) return true;
                isClose ||= Boolean(found);
            }
            if (isClose) left.push(event);
            return isClose && isWide;
        });
    }

    /**
     * The events that come close to what is on, whether they are shown, and what they are like.
     * @returns {{events: Object[], isShown: boolean, reason: function(number): string}}
     */
    function close() {
        const on = (selected || []).map(get), quoted = labels => labels.map(label => `“${label}”`).join(' & ');
        const lacking = on.length === 1 ? partsOf(on[0]).filter(({ value }) => testOf(on[0]).conditions.includes(value)).map(({ label }) => label) : [];
        const bare = on.filter(interest => !testOf(interest).hasSubject).map(nameOf);
        const isOnlyBare = bare.length && on.every(interest => !testOf(interest).hasSubject || !testOf(interest).conditions.length);
        return { events: left, isShown: isWide, reason: count => lacking.length ? `${count === 1 ? 'is' : 'are'} not marked ${quoted(lacking)}`
            : isOnlyBare ? `${count === 1 ? 'fits' : 'fit'} only ${quoted(bare)}` : count === 1 ? 'comes close' : 'come close' };
    }

    function showClose(isShown) {
        isWide = isShown;
        tell(true);
    }

    // ========================================
    // HOW WELL IT FITS
    // ========================================

    /** Several reasons for an event are worth more than one, and never less. */
    const together = shares => 1 - shares.reduce((rest, share) => rest * (1 - share), 1);

    /** How much an event is about a topic or words that it has. */
    function weigh(tag, event) {
        if (isWord(tag)) return ` ${DiscoveryRanking.normalize(event.name)} `.includes(` ${tag.slice(WORD.length)}`) ? 1 : FIT.unknown;
        const about = typeof SimilarityModel === 'undefined' ? null : SimilarityModel.about(event, DiscoveryRanking.normalize(tag));
        return about === null ? FIT.unknown : FIT.passing + (1 - FIT.passing) * Math.min(1, about / FIT.clearly);
    }

    /**
     * How well an event fits what is on, or while everything is shown, one's interests.
     * @returns {{score: number, matched: Array<{interest: Interest, topics: string[], met: string[], isThere: boolean, isClose: boolean}>}} score: 0 to 1
     */
    function fitOf(event, place) {
        const key = `${revision}|${typeof SimilarityModel === 'undefined' ? '' : SimilarityModel.revision()}`, before = fitted.get(event);
        if (before?.key === key) return before.fit;
        const matched = [], shares = [], wanted = speaking(), tags = wanted.length && Utils.eventFilterTags(event, place);
        let isPlaceCounted = false; // being in two of one's lists makes a place no better
        for (const interest of wanted) {
            const { match, hasSubject } = testOf(interest), found = match(event, tags, place);
            if (!found) continue;
            matched.push({ interest, ...found });
            const topics = found.topics.length || found.isThere ? found.topics.map(tag => weigh(tag, event)) : [FIT.unknown];
            const share = !hasSubject ? FIT.condition : together([...topics.map(weight => weight * FIT.topic), ...(found.isThere && !isPlaceCounted ? [FIT.place] : [])]);
            isPlaceCounted ||= found.isThere;
            shares.push(found.isClose ? share * FIT.close : share);
        }
        const fit = { score: together(shares), matched };
        fitted.set(event, { key, fit });
        return fit;
    }

    /** Topics without those that another one implies: Jazz, not Music and Jazz. */
    const withoutBroader = tags => tags.filter(tag => !tags.some(other => other !== tag && Utils.isTagBelow(other, tag)));

    /** Whether an event has more than one of the things that are on and lacks none: two topics, one at one of the places, two interests, or beside those that only come close, the condition. */
    function isBest(event, place) {
        const fitting = selected ? fitOf(event, place).matched.filter(({ isClose }) => !isClose) : [];
        const isOnlyThere = ({ topics, isThere }) => isThere && !topics.length; // one reason, in however many interests
        const matched = [...fitting.filter(match => !isOnlyThere(match)), ...fitting.filter(isOnlyThere).slice(0, 1)];
        return matched.length > 1 || (matched.length === 1 && (withoutBroader(matched[0].topics).length + Number(matched[0].isThere) > 1
            || (isWide && matched[0].met.length > 0 && testOf(matched[0].interest).hasSubject)));
    }

    /** What an event has of what is on: { tags, words, of }, as in the interests. of: tag or words -> the first interest that has it. */
    function foundIn(event, place) {
        const of = new Map(), tags = [], words = [];
        for (const { interest, met, topics } of selected ? fitOf(event, place).matched : []) {
            for (const tag of [...met, ...topics]) {
                const key = isWord(tag) ? labelOf(tag) : tag;
                if (of.has(key)) continue;
                of.set(key, interest);
                (isWord(tag) ? words : tags).push(key);
            }
        }
        return { tags, words, of };
    }

    /** Why it is here, in a few words: the interests it fits, or what it has of the one that is on. Nothing where all would say the same. */
    function reasonsFor(event, place) {
        if (!selected) return [];
        const { matched } = fitOf(event, place);
        if (selected.length > 1) return matched.map(({ interest }) => ({ text: nameOf(interest), interest }));
        const text = partsFound(matched, place);
        return text ? [{ text, interest: get(selected[0]) }] : [];
    }

    const whyOf = (event, place) => reasonsFor(event, place).map(({ text }) => text).join(' · ');

    function partsFound(matched, place) {
        const { tags, places } = get(selected[0]), isPlain = tags.filter(([, state]) => state !== 'forbidden').length + Math.min(places.length, 1) < 2;
        if (isPlain || !matched.length) return '';
        const [{ met, topics, isThere }] = matched, has = [...met, ...withoutBroader(topics)].map(labelOf);
        // A place alone is not said: where it is stands in the row already
        return [...has, ...(isThere && has.length ? [places.find(([id]) => id === place.id)[1]] : [])].join(' · ');
    }

    /** Whether descriptions that load later can add events. */
    const looksForWords = () => Boolean(selected?.some(id => get(id).tags.some(([tag]) => isWord(tag))));

    // ========================================
    // IN WORDS
    // ========================================

    const labelOf = tag => isWord(tag) ? `“${tag.slice(WORD.length)}”` : Utils.getTagDisplayName(tag);

    /** What is in it, in the order of the filters: { kind, group, value, label, state }. Those of one group are alternatives. */
    function partsOf({ tags, formats, areas, places = [] }) {
        const kindOf = tag => isWord(tag) ? 'tag' : Utils.tagFilterFacet(tag);
        const other = kind => value => ({ kind, group: kind, value, label: kind === 'format' ? FormatSelector.displayName(value) : value, state: 'selected' });
        const parts = tags.map(([tag, state]) => ({ kind: kindOf(tag), group: groupOf(tag), value: tag, label: labelOf(tag), state }));
        return [...parts.filter(({ kind }) => kind === 'tag'), ...formats.map(other('format')),
            ...parts.filter(({ kind }) => kind === 'venue'), ...areas.map(other('neighborhood')),
            ...places.map(([id, name]) => ({ kind: 'place', group: 'place', value: id, label: name, state: 'selected' }))];
    }

    /** Its name, or what is in it: "Swing & Contra", "Free Food in Brooklyn". For others, "My places" goes by what is in it, too. */
    const nameForOthers = interest => interest.name || HeadlineText.nameOf(partsOf(interest).filter(({ state }) => state !== 'forbidden')) || 'New interest';
    const nameOf = interest => interest.id === PLACES ? 'My places' : nameForOthers(interest);

    /** Whether the name of what is on has its area, so that the headline need not. */
    const isPlaceSaid = () => selected?.length === 1 && !get(selected[0]).name && get(selected[0]).areas.length > 0;

    /** Those that are on, for the button and the headline; '' for everything. */
    function label() {
        if (!selected) return '';
        if (isAll()) return 'My Interests';
        if (selected.length === 1 && selected[0] === PLACES) return 'My Places';
        const names = selected.map(id => nameOf(get(id)));
        return names.length > 2 ? `${names[0]}, ${names[1]} & More` : names.join(' & ');
    }

    // ========================================
    // LINKS
    // ========================================

    // Dance nights~tags:Swing,word:square dance~areas:Brooklyn
    const LISTS = { tags: 'selected', required: 'required', excluded: 'forbidden' };
    const encode = text => text.replace(/[%,~]/g, sign => `%${sign.charCodeAt(0).toString(16).toUpperCase()}`);
    const decode = text => { try { return decodeURIComponent(text); } catch { return text; } };

    /** An interest as one value for `?interest=`. */
    function toLinkValue(interest) {
        const lists = [...Object.entries(LISTS).map(([list, wanted]) => [list, interest.tags.filter(([, state]) => state === wanted).map(([tag]) => tag)]),
            ['formats', interest.formats], ['areas', interest.areas], ['places', interest.places.map(([id, name]) => `${id} ${name}`)],
            ...['color', 'icon'].map(part => [part, interest[part] ? [interest[part]] : []])];
        return [encode(nameForOthers(interest)), ...lists.filter(([, names]) => names.length).map(([list, names]) => `${list}:${names.map(encode).join(',')}`)].join('~');
    }

    function fromLinkValue(value) {
        const [name, ...lists] = String(value).slice(0, MOST.link).split('~');
        const found = Object.fromEntries(lists.map(list => [list.slice(0, list.indexOf(':')), list.slice(list.indexOf(':') + 1).split(',').map(decode)]));
        const places = (found.places || []).map(place => /^(\d+) (.+)$/.exec(place)).filter(Boolean).map(([, id, label]) => [Number(id), label]);
        return clean({ name: decode(name), formats: found.formats, areas: found.areas, places, color: found.color?.[0], icon: found.icon?.[0],
            tags: Object.entries(LISTS).flatMap(([list, state]) => (found[list] || []).map(tag => [tag, state])) });
    }

    /** The map with only this interest on. */
    function linkTo(interest) {
        const url = new URL(window.location.origin + window.location.pathname);
        url.searchParams.set('interest', toLinkValue(interest));
        return url.href;
    }

    const contentOf = ({ tags, formats, areas, places }) => JSON.stringify([[...tags].sort(), [...formats].sort(), [...areas].sort(), places.map(([id]) => id).sort()]);

    /**
     * Turns on what the page was opened with.
     * @param {string[]} [linked] - The values of `?interest=`
     * @param {boolean} [isPlain] - The address asks for nothing else, so what was on last is on
     */
    function start(linked = [], isPlain = false) {
        guests = [];
        const ids = linked.slice(0, MOST.linked).map(fromLinkValue).map(withNewNames).filter(interest => !isEmpty(interest)).map(interest => {
            // One's own link, or one that was kept
            const known = own.find(other => contentOf(other) === contentOf(interest) && nameForOthers(other) === nameOf(interest));
            if (known) return known.id;
            const guest = { ...interest, id: `${GUEST}${guests.length}` };
            guests.push(guest);
            return guest.id;
        });
        setIds(ids.length ? ids : !isPlain ? null : last === ALL ? allIds() : last);
        passOnLikes();
    }

    /** Makes a guest one's own. */
    function keep(id) {
        const guest = guests.find(interest => interest.id === id);
        if (!guest || isFull()) return null;
        const interest = clean({ ...guest, id: newId() }), wasOn = isOn(id), wasAll = isAll(), others = (selected || []).filter(other => other !== id);
        own = [...own, interest];
        guests = guests.filter(other => other !== guest);
        aliases.set(id, interest.id);
        if (wasOn) choose([...others, interest.id]); else if (wasAll) choose(allIds());
        changed(false);
        return interest;
    }

    load();
    DiscoveryRanking.setTaste((event, place) => fitOf(event, place).score);
    window.addEventListener('storage', e => {
        if (e.key !== KEY && e.key !== null) return;
        const before = JSON.stringify(own);
        load();
        if (JSON.stringify(own) === before) return; // another tab only has others on
        setIds(selected);
        passOnLikes();
        tell(true);
    });

    return {
        WORD, PLACES, isWord, isEmpty, get, add, update, remove, dropEmpty, migrateTags, migratePlaces, setSelection, isOn, isAll,
        follow, unfollow, isFollowed, followed: () => get(PLACES)?.places.map(([id]) => id) || [], tookStars: () => tookStars,
        fits, filter, close, showClose, fitOf, isBest, foundIn, reasonsFor, whyOf, looksForWords, partsOf, nameOf, nameForOthers, isPlaceSaid, label, toLinkValue, linkTo, start, keep,
        all: () => own, guests: () => guests, selection: () => selected && [...selected],
        canPersist: () => isKept, revision: () => revision
    };
})();
