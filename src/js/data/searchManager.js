/**
 * SearchManager Module
 *
 * Handles all search and filtering operations for locations, events, and tags.
 * Includes the reading of a query, scoring algorithms, result grouping, and
 * sorting logic.
 *
 * A query is read once (readQuery), and that reading serves the results, the
 * map markers (matcher) and the message above the results (describe).
 *
 * @module SearchManager
 */
const SearchManager = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    /**
     * Scoring weights for different match types
     */
    const SCORE_WEIGHTS = {
        MATCHING_BOOST: 10,        // Boost for items matching current filters
        MULTI_TAG_MATCH: 3,        // Points per matched tag (when 2+ tags selected)
        VISIBILITY_BOOST: 5,       // Boost for currently visible items
        MAX_PROXIMITY_BONUS: 5,    // Max points for proximity to map center
        EXACT_TAG_MATCH: 1000,     // Large boost for exact tag matches
        VISIBLE_TAG_MULTIPLIER: 5, // Multiplier for visible tag frequency
        GLOBAL_FREQ_TIEBREAKER: 0.01 // Global tag frequency tiebreaker
    };

    /** Words that count only when a query has no others ("the" may be the start of a name). */
    const SMALL_WORDS = new Set(['a', 'an', 'and', 'at', 'by', 'for', 'from', 'in', 'n', 'near', 'of', 'on', 'or', 'the', 'this', 'to', 'with']);

    /** What people add to a query that is true of everything here, without apostrophes. */
    const FILLER = ['things to do', 'something to do', 'what to do', 'whats on', 'what is on', 'whats happening', 'what is happening',
        'happening', 'near me', 'around me', 'nearby', 'events', 'event'];

    /** What is typed for a date preset of UIManager. */
    const TIME_WORDS = new Map([
        ['this weekend', 'This Weekend'], ['this week', 'This Week'], ['weekend', 'This Weekend'],
        ['today', 'Today'], ['tonight', 'Tonight'], ['tomorrow', 'Tomorrow']
    ]);
    /** "next weekend" is not the coming one. */
    const OTHER_TIMES = new Set(['next', 'last', 'every']);

    /** Every word that may be left out once it is complete ("jazz toni" is on its way to "jazz tonight"). */
    const OPTIONAL_WORDS = [...SMALL_WORDS, ...[...FILLER, ...TIME_WORDS.keys()].flatMap(phrase => phrase.split(' '))];

    /** relevance() from here on: the query as typed is in a name. */
    const AS_TYPED = 5;

    /** More words than this is a pasted text; the rest is ignored. */
    const MAX_WORDS = 12;

    /** Words whose places are remembered (about 27 KB each), see findWord. */
    const MAX_KEPT_WORDS = 60;

    // ========================================
    // STATE
    // ========================================

    /**
     * Search state and configuration
     */
    const state = {
        // App state references (injected during init)
        appState: null,
        // See renewLookups
        lookups: null
    };

    // ========================================
    // UTILITY FUNCTIONS
    // ========================================

    /**
     * Calculates proximity bonus based on distance from map center
     * @param {number} distance - Distance in meters
     * @param {number} maxBonus - Maximum bonus points
     * @param {number} maxDistance - Distance at which bonus becomes 0
     * @returns {number} Proximity bonus score
     */
    function calculateProximityBonus(distance, maxBonus, maxDistance) {
        return Math.max(0, maxBonus * (1 - distance / maxDistance));
    }

    /**
     * Counts how many selected tags match an item's tags
     * @param {Set} itemTags - Set of tags for the item
     * @param {Set} selectedTags - Set of currently selected tags
     * @returns {number} Number of matching tags
     */
    function countMatchingTags(itemTags, selectedTags) {
        if (selectedTags.size < 2) return 0;
        return [...itemTags].filter(tag => selectedTags.has(tag)).length;
    }

    // ========================================
    // WORDS
    // ========================================

    /** Letters and digits of any script; not punctuation, spaces, symbols or emoji. */
    function isWordChar(code) {
        return (code >= 97 && code <= 122) || (code >= 48 && code <= 57)
            || (code >= 0xC0 && code < 0x2000 && code !== 0xD7 && code !== 0xF7)
            || (code >= 0x3040 && code < 0xD800);
    }

    /** Whether a word of the text starts with this one (or a phrase does, spaces included). */
    function hasWordStart(text, word) {
        // Chinese and Japanese do not separate words.
        if (word.charCodeAt(0) >= 0x2E80) return text.includes(word);
        for (let at = text.indexOf(word); at !== -1; at = text.indexOf(word, at + 1)) {
            if (at === 0 || !isWordChar(text.charCodeAt(at - 1))) return true;
        }
        return false;
    }

    const isAnywhere = (text, word) => text.includes(word);
    const isWhole = (text, word) => nameMatch(text, word) > 1;

    /** The ways to write a word: women's or womens, stand-up, stand up or standup, r&b or r and b. */
    function spellingsOf(word) {
        const spellings = new Set([word]);
        if (/[-/]/.test(word)) for (const gap of ['-', ' ', '']) spellings.add(word.replace(/[-/]/g, gap));
        if (word.includes('&')) for (const and of [' & ', ' and ', 'n']) spellings.add(word.replace('&', and));
        if (word.includes("'")) spellings.add(word.replace(/'/g, ''));
        else if (word.length > 3 && /[^s]s$/.test(word)) spellings.add(`${word.slice(0, -1)}'s`);
        return [...spellings];
    }

    /** A name or phrase with those differences taken out, to compare them. */
    const plainName = text => !/['&\u2013\u2014/-]| n /.test(text) ? text
        : text.replace(/\s*&\s*|\s'?n'?\s/g, ' and ').replace(/'/g, '').replace(/[-\u2013\u2014/\s]+/g, ' ');

    /** How a phrase occurs in a name: 3 is all of it, 2 in whole words, 1 up to the start of a word, 0 not. */
    function nameMatch(name, phrase) {
        if (name === phrase) return 3;
        let best = 0;
        for (let at = name.indexOf(phrase); at !== -1; at = name.indexOf(phrase, at + 1)) {
            if (at !== 0 && isWordChar(name.charCodeAt(at - 1))) continue;
            const end = at + phrase.length;
            if (end === name.length || !isWordChar(name.charCodeAt(end))) return 2;
            best = 1;
        }
        return best;
    }

    /**
     * Edits between a typed word and a real one: a letter added, left out or
     * changed, or two neighbors swapped. Infinity above the limit.
     */
    function editDistance(typed, word, limit) {
        let before = [], previous = Array.from({ length: word.length + 1 }, (_, i) => i);
        for (let i = 1; i <= typed.length; i++) {
            const row = [i];
            let least = i;
            for (let j = 1; j <= word.length; j++) {
                const same = typed[i - 1] === word[j - 1];
                row[j] = Math.min(previous[j - 1] + (same ? 0 : 1), previous[j] + 1, row[j - 1] + 1);
                if (!same && i > 1 && j > 1 && typed[i - 1] === word[j - 2] && typed[i - 2] === word[j - 1]) {
                    row[j] = Math.min(row[j], before[j - 2] + 1);
                }
                if (row[j] < least) least = row[j];
            }
            if (least > limit) return Infinity;
            before = previous;
            previous = row;
        }
        return previous[word.length] <= limit ? previous[word.length] : Infinity;
    }

    // ========================================
    // LOOKUPS
    // ========================================

    /**
     * What the search derives from the data, each part when first needed. Data is
     * merged, described and refreshed meanwhile: every reading of a query comes
     * through here first and starts over when that happened.
     */
    function renewLookups() {
        const { searchIndex: index, allEvents: events, locationsByLatLng } = state.appState;
        // A sample is enough: descriptions come for whole files of events, and
        // once most are loaded they come with a new index.
        let described = 0;
        for (let row = 0; row < events.length; row += 1 + (events.length >> 11)) if (events[row].description) described++;
        const old = state.lookups;
        if (old && old.index === index && old.events === events && old.count === events.length && old.described === described) return;

        const venueRows = new Map(Object.keys(locationsByLatLng).map((key, row) => [key, row]));
        const venueOf = new Int32Array(events.length); // row of an event -> row of its venue
        events.forEach(({ locationKey }, row) => {
            if (!venueRows.has(locationKey)) venueRows.set(locationKey, venueRows.size);
            venueOf[row] = venueRows.get(locationKey);
        });
        state.lookups = { index, events, count: events.length, described, venueRows, venueOf,
            eventRows: null, eventNames: [], venues: new Map(), areas: new Map(), words: new Map(), corrections: new Map(),
            tagsByName: null, compounds: null, vocabulary: null, query: null };
    }

    function organizerName(id) {
        return state.lookups.index?.organizers?.get(id)
            ?? Utils.normalizeForSearch(state.appState.organizersById[id]?.name || '');
    }

    /** The names of an area and of every area around it, as searchable text; '' for other tags. */
    function areaText(tag) {
        const { areas } = state.lookups;
        if (!areas.has(tag)) areas.set(tag, state.appState.neighborhoodTags?.has(tag) ? findAreaText(tag) : '');
        return areas.get(tag);
    }

    function findAreaText(tag) {
        const plain = name => name.startsWith('venue:') ? name.slice(6) : name;
        const parentsOf = state.appState.tagParentsOf || {};
        const groups = Object.entries(globalThis.__CITY__?.neighborhoodSelector?.groups || {});
        const names = new Set([plain(tag)]);
        for (const area of names) { // grows as parents are found
            for (const parent of [...(parentsOf[`venue:${area}`] || []), ...(parentsOf[area] || [])]) names.add(plain(parent));
            for (const [group, members] of groups) if (members.includes(area)) names.add(group);
        }
        names.delete('Neighborhood');
        return [...names].map(Utils.normalizeForSearch).join('\n');
    }

    /**
     * The searchable text of a venue.
     * @returns {{ names: string[], place: string, all: string }} names are
     *   plainName; place is its names and areas; all adds its aliases, type and keywords
     */
    function venueText(key) {
        const { venues, index } = state.lookups;
        let venue = venues.get(key);
        if (!venue) {
            const { name, short_name: shortName, tags = [] } = state.appState.locationsByLatLng[key] || {};
            const names = [name, shortName].filter(Boolean).map(Utils.normalizeForSearch);
            const areas = tags.map(areaText).filter(Boolean);
            venue = { names: names.map(plainName), place: [...names, ...areas].join('\n'),
                all: [index?.locations?.get(key) || '', ...areas].join('\n') };
            venues.set(key, venue);
        }
        return venue;
    }

    /** The name and short name of an event, plainName. */
    function eventNames(row, asWritten) {
        return state.lookups.eventNames[row] ||= asWritten.map(plainName);
    }

    const venueAliases = key => (state.appState.locationsByLatLng[key]?.aliases || []).map(Utils.normalizeForSearch);

    /** Names and curated aliases of tags -> tags, and those of several words by how they look as one: openmic -> open-mic. */
    function readTagNames() {
        const known = state.lookups;
        known.tagsByName = new Map();
        known.compounds = new Map();
        for (const [tag, terms] of Object.entries(state.appState.tagSearchTerms || {})) {
            for (const term of terms) {
                if (known.tagsByName.has(term)) known.tagsByName.get(term).push(tag);
                else known.tagsByName.set(term, [tag]);
                if (!/[ -]/.test(term)) continue;
                const words = term.split(' / ')[0].split(/[ -]+/);
                if (words.length > 1) known.compounds.set(words.join(''), words.join('-'));
            }
        }
    }

    /** Tags with this name or alias ("movies" is one of Film), in the singular too. */
    function tagsNamed(word) {
        if (!state.lookups.tagsByName) readTagNames();
        const singular = word.length < 4 || !/[^s]s$/.test(word) ? [] : [word.slice(0, -1), word.replace(/ies$/, 'y')];
        return [word, ...singular].map(name => state.lookups.tagsByName.get(name)).find(Boolean) || [];
    }

    /**
     * Where a word is. Kept while typing goes on, as what has "jaz" is all that can have "jazz".
     * @param {string} text - A word, or a phrase
     * @param {Function} [isIn] - hasWordStart, isWhole or isAnywhere
     * @returns {{ text, spellings: string[], isIn: Function, tags: string[], eventTags: Set, events: Uint8Array, venues: Uint8Array, isKnown: boolean }}
     *   isIn: whether a text has it, in any spelling. tags: those called this,
     *   eventTags: and those of events with it in their name. events: 1 for each that has it in its own text or tags. venues: 2 for each
     *   that has it in its names or area, 1 only in its aliases, type or keywords.
     */
    function findWord(text, isIn = hasWordStart) {
        const { words, index, events: allEvents, venueRows } = state.lookups;
        const prefix = isIn === isAnywhere ? '*' : '', key = `${isIn === isWhole ? '=' : prefix}${text}`;
        if (words.has(key)) return words.get(key);
        if (words.size >= MAX_KEPT_WORDS) words.clear();

        const spellings = isIn === hasWordStart ? spellingsOf(text) : [text];
        const isInText = spellings.length === 1 ? content => isIn(content, text)
            : content => spellings.some(spelling => isIn(content, spelling));
        let within = null;
        for (let end = text.length - 1; end > 0 && !within; end--) {
            const shorter = words.get(prefix + text.slice(0, end));
            if (shorter && spellings.every(spelling => shorter.spellings.some(start => spelling.startsWith(start)))) within = shorter;
        }
        const tags = isIn === isAnywhere ? [] : [...new Set(spellings.flatMap(tagsNamed))];
        // The text of an event has its tags, but not what else they are called.
        const others = tags.filter(tag => !isInText(Utils.normalizeForSearch(tag)));
        const eventTags = new Set(tags);
        index?.normalizedTags?.forEach((name, tag) => { if (isInText(name)) eventTags.add(tag); });
        const hasOther = item => others.length > 0 && Boolean(item?.tags) && others.some(tag => item.tags.includes(tag));

        const events = new Uint8Array(allEvents.length), venues = new Uint8Array(venueRows.size);
        let isKnown = tags.length > 0;
        for (let row = 0; row < events.length; row++) {
            if ((!within || within.events[row]) && isInText(index?.events?.get(allEvents[row].id) || '')
                || hasOther(allEvents[row])) isKnown = events[row] = 1;
        }
        for (const [place, row] of venueRows) {
            const venue = venueText(place);
            if (!within || within.venues[row]) venues[row] = isInText(venue.place) ? 2 : isInText(venue.all) ? 1 : 0;
            if (!venues[row] && hasOther(state.appState.locationsByLatLng[place])) venues[row] = 1;
            if (venues[row]) isKnown = true;
        }
        const { tagSearchTerms, organizersById } = state.appState;
        isKnown = Boolean(isKnown)
            || Object.values(tagSearchTerms || {}).some(terms => terms.some(isInText))
            || Object.keys(organizersById || {}).some(id => isInText(organizerName(id)));
        const word = { text, spellings, isIn: isInText, tags, eventTags, events, venues, isKnown };
        words.set(key, word);
        return word;
    }

    /** The letters a-z of a word, as bits. */
    function lettersOf(word) {
        let letters = 0;
        for (let i = 0; i < word.length; i++) {
            const letter = word.charCodeAt(i) - 97;
            if (letter >= 0 && letter < 26) letters |= 1 << letter;
        }
        return letters;
    }

    function countBits(bits) {
        let count = 0;
        for (; bits; bits &= bits - 1) count++;
        return count;
    }

    /** The words of names, tags and areas -> how often they occur, and their letters. Not those of descriptions, which have typos of their own. */
    function vocabulary() {
        const known = state.lookups;
        if (!known.vocabulary) {
            const counts = new Map();
            const add = (text, weight) => {
                for (const word of text.split(/[^\p{L}\p{N}]+/u)) {
                    if (word.length > 1) counts.set(word, (counts.get(word) || 0) + weight);
                }
            };
            new Set([...(known.index?.eventNames?.values() || [])].map(names => names[0] || '')).forEach(name => add(name, 1));
            for (const key of known.venueRows.keys()) {
                [venueText(key).place, ...venueAliases(key)].forEach(text => add(text, 1));
            }
            for (const id of Object.keys(state.appState.organizersById || {})) add(organizerName(id), 1);
            for (const terms of Object.values(state.appState.tagSearchTerms || {})) terms.forEach(term => add(term, 10));
            known.vocabulary = new Map();
            // A single occurrence is as likely to be another typo.
            counts.forEach((count, word) => { if (count > 1) known.vocabulary.set(word, { count, letters: lettersOf(word) }); });
        }
        return known.vocabulary;
    }

    /** Where a word can be cut into two real ones. */
    function cutsOf(typed) {
        const real = vocabulary(), cuts = [];
        for (let at = 2; at < typed.length - 1; at++) {
            if (real.has(typed.slice(0, at)) && real.has(typed.slice(at))) cuts.push(at);
        }
        return cuts;
    }

    /**
     * What a word that nothing has was meant to be: two words that occur together
     * (popup), or the closest real word, one edit away or two for a long one. A
     * wrong guess is worse than none, so the first letter has to be right, a short
     * word becomes only the name of a tag, and a word made of real ones is no
     * typo: "swingers" is not singers, "teahouse" not steakhouse.
     */
    function closestWord(typed) {
        if (typed.length < 4 || /\d/.test(typed)) return null;
        const cuts = cutsOf(typed);
        const pair = cuts.map(at => findWord(`${typed.slice(0, at)}-${typed.slice(at)}`)).find(word => word.isKnown);
        if (pair) return pair.text;

        const real = vocabulary();
        const root = typed.replace(/(?:s|ed|[eo]rs?|ing)$/, '');
        const stem = root !== typed && root.length > 3 && real.has(root) ? root.replace(/e$/, '') : '';
        const limit = typed.length < 8 || cuts.length || stem ? 1 : 2;
        const typedLetters = lettersOf(typed);
        let best = null;
        for (const [word, { count, letters }] of real) {
            if (Math.abs(word.length - typed.length) > 1 || !word.startsWith(stem)) continue;
            if (word[0] !== typed[0] && (word[0] !== typed[1] || word[1] !== typed[0])) continue;
            // Each edit accounts for one letter that only one of them has: rules out nearly all.
            if (countBits(typedLetters & ~letters) > limit || countBits(letters & ~typedLetters) > limit) continue;
            if (typed.length < 5 && !tagsNamed(word).length) continue;
            const edits = editDistance(typed, word, limit);
            if (edits > limit) continue;
            if (!best || edits < best.edits || (edits === best.edits && count > best.count)) best = { word, edits, count };
        }
        return best?.word || null;
    }

    // ========================================
    // READING A QUERY
    // ========================================

    /** A typed word at the start of words, else anywhere in them, else what it was meant to be. See findWord. */
    function readWord(typed) {
        const { corrections } = state.lookups;
        if (!state.lookups.compounds) readTagNames();
        const word = findWord(state.lookups.compounds.get(typed) || typed);
        if (word.isKnown) return word;
        if (typed.length > 2) {
            const inside = findWord(typed, isAnywhere);
            if (inside.isKnown) return inside;
        }
        if (!corrections.has(typed)) corrections.set(typed, closestWord(typed));
        const meant = corrections.get(typed);
        return meant ? findWord(meant) : word;
    }

    /**
     * The words, and for two that are also written as one ("stand up") the same with that one.
     * @param {number[]} positions - Of the words in parts
     * @returns {Array<Array>} One of these has to match
     */
    function readingsOf(words, positions, parts) {
        const readings = [words];
        for (let n = 1; n < words.length; n++) {
            const [first, second] = [parts[positions[n - 1]], parts[positions[n]]];
            if (positions[n] !== positions[n - 1] + 1 || first.length < 2 || second.length < 2) continue;
            const joined = findWord(first + second, isWhole);
            if (joined.isKnown) readings.push([...words.slice(0, n - 1), joined, ...words.slice(n + 1)]);
        }
        return readings;
    }

    /** The typed words. A hyphen joins short parts (sci-fi) and separates long ones (hip-hop); "r and b" is one word, r&b. */
    function splitWords(typed) {
        return typed.replace(/(^|\s)([a-z])(?: ?& ?| (?:and|'?n'?) )([a-z])(?=\s|$)/g, '$1$2&$3').split(' ')
            .map(word => word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}+]+$/gu, ''))
            .flatMap(word => {
                const parts = word.split(/[-/]/);
                return parts.every(part => part.length > 2) ? parts : [word];
            }).filter(Boolean).slice(0, MAX_WORDS);
    }

    /** Whether an event is called this, or the name of a venue or organizer starts with it. */
    function isName(phrase) {
        const { index, venueRows } = state.lookups;
        const startsWith = name => name.startsWith(phrase) && !isWordChar(name.charCodeAt(phrase.length));
        for (const key of venueRows.keys()) {
            if (venueText(key).names.some(startsWith) || venueAliases(key).some(startsWith)) return true;
        }
        for (const id of Object.keys(state.appState.organizersById || {})) if (startsWith(organizerName(id))) return true;
        for (const names of index?.eventNames?.values() || []) if (names.includes(phrase)) return true;
        return false;
    }

    /** Whether this is the whole name (plainName) of a venue or organizer. */
    function isFullName(phrase) {
        for (const key of state.lookups.venueRows.keys()) {
            if (venueText(key).names.includes(phrase) || venueAliases(key).includes(phrase)) return true;
        }
        return Object.keys(state.appState.organizersById || {}).some(id => organizerName(id) === phrase);
    }

    /**
     * @param {string} term - What is in the search box
     * @returns {{ typed: string, name: string, words: Array, readings: Array<Array>, phrase: string, presets: string[], corrected: string|null }}
     *   typed: the whole query, normalized; name: the same, plainName. words: what
     *   to look for, all of them; none means anything goes ("near me"). readings:
     *   see readingsOf. phrase: the words as one text, plainName. presets: the date presets it names. corrected: the query as understood,
     *   when a word had to be replaced.
     */
    function readQuery(term) {
        renewLookups();
        const known = state.lookups;
        if (known.query?.term === term) return known.query;

        const typed = Utils.normalizeForSearch(term).trim().replace(/\s+/g, ' ');
        const parts = splitWords(typed);
        const presets = [];
        let left = [], hasFiller = false; // left: positions of the words to look for
        for (let i = 0; i < parts.length;) {
            const length = [3, 2, 1].find(n => {
                const phrase = parts.slice(i, i + n).join(' ').replace(/'/g, '');
                return FILLER.includes(phrase) || (TIME_WORDS.has(phrase) && !OTHER_TIMES.has(parts[i - 1]));
            });
            if (!length) { left.push(i++); continue; }
            const preset = TIME_WORDS.get(parts.slice(i, i + length).join(' '));
            if (!preset) hasFiller = true;
            else if (!presets.includes(preset)) presets.push(preset);
            i += length;
        }

        let words, readings, corrected = null;
        const telling = left.filter(i => !SMALL_WORDS.has(parts[i]));
        const hasSmallWord = parts.some(part => SMALL_WORDS.has(part));
        if (!parts.length) {
            words = typed ? [findWord(typed)] : [];
        } else if (hasSmallWord && !presets.length && (telling.length === 1 ? isName(typed) : isFullName(plainName(typed)))) {
            // A place is looked for as a whole: "the met" would find every metal
            // show, "museum of modern art" ten more museums.
            words = [findWord(typed)];
        } else {
            if (telling.length || presets.length || hasFiller) left = telling;
            words = left.map(i => readWord(parts[i]));
            readings = readingsOf(words, left, parts);
            const last = parts.length - 1;
            if (!/\s$/.test(term) && words.length > 1 && left.at(-1) === last
                && OPTIONAL_WORDS.some(word => word.startsWith(parts[last])) && !hasMatch(readings)) {
                words.pop();
                readings = readingsOf(words, left, parts);
            }
            const understood = [...parts], letters = text => text.replace(/[^\p{L}\p{N}]/gu, '');
            words.forEach((word, n) => { if (letters(word.text) !== letters(parts[left[n]])) understood[left[n]] = word.text; });
            if (understood.some((part, i) => part !== parts[i])) corrected = understood.join(' ');
        }
        known.query = { term, typed, name: plainName(typed), words, readings: readings || [words],
            phrase: plainName(words.map(word => word.text).join(' ')), presets, corrected, matches: null };
        return known.query;
    }

    /**
     * What to tell about how a search was understood.
     * @returns {{ corrected: string|null, presets: string[], isDated: boolean, isOpen: boolean }}
     *   corrected: the search as understood, when a word had to be replaced.
     *   presets: the date presets it names that are not the ones in view.
     *   isDated: it names the dates in view, so events of other dates are left out.
     *   isOpen: it has nothing to look for ("near me"), so the results are what is in view.
     */
    function describe(term) {
        const { words, corrected, presets } = readQuery(term);
        const active = typeof UIManager !== 'undefined' && UIManager.activePresets ? UIManager.activePresets() : [];
        const others = presets.filter(label => !active.includes(label));
        return { corrected, presets: others, isDated: presets.length > 0 && !others.length, isOpen: !words.length };
    }

    // ========================================
    // MATCHING
    // ========================================

    /**
     * Which events and venues have every word of a query. For an event, a word may
     * be in its own text or in the names and area of its venue. The venue's type,
     * keywords and aliases only narrow down what the event's own text has: not
     * everything at a jazz club is jazz.
     * @param {Object} query - See readQuery
     * @returns {{ events: Uint8Array, venues: Uint8Array }|null} 1 for each that
     *   matches; null when there is nothing to look for
     */
    function findMatches(query) {
        if (query.words.length) query.matches ||= matchReadings(query.readings);
        return query.matches;
    }

    const hasMatch = readings => Object.values(matchReadings(readings)).some(flags => flags.includes(1));

    function matchReadings(readings) {
        const { venueOf, venueRows } = state.lookups;
        const events = new Uint8Array(venueOf.length), venues = new Uint8Array(venueRows.size);
        for (const words of readings) {
            for (let row = 0; row < venues.length; row++) if (words.every(word => word.venues[row])) venues[row] = 1;
            for (let row = 0; row < events.length; row++) {
                let isMatch = true, hasOwn = false, needsOwn = false;
                for (const word of words) {
                    const inVenue = word.venues[venueOf[row]];
                    if (word.events[row]) hasOwn = true;
                    else if (inVenue === 1) needsOwn = true;
                    else if (!inVenue) { isMatch = false; break; }
                }
                if (isMatch && (hasOwn || !needsOwn)) events[row] = 1;
            }
        }
        return { events, venues };
    }

    /**
     * The events and venues a search term finds, for the map to show what the results do.
     * @param {string} term
     * @returns {{ event: Function, location: Function }|null} Tests of an event
     *   and of a location key; null when the term leaves nothing out
     */
    function matcher(term) {
        const matches = term?.trim() ? findMatches(readQuery(term)) : null;
        if (!matches) return null;
        const known = state.lookups;
        known.eventRows ||= new Map(known.events.map((event, row) => [event.id, row]));
        return {
            event: event => matches.events[known.eventRows.get(event.id)] === 1,
            location: key => matches.venues[known.venueRows.get(key)] === 1
        };
    }

    /**
     * How well a query fits, ahead of distance and preferences: as typed in a
     * name (5-7), its words together in a name (2-4), every word in the names,
     * tags or area (1), or some only in a description or keyword (0). A single
     * word in a longer name says little more than a tag, so it counts as one
     * for what is not on the dates and filters of the map.
     */
    function relevance({ name, phrase, readings }, isMatching, howNamed, isPlain) {
        const asTyped = howNamed(name);
        const together = !asTyped && phrase && phrase !== name ? howNamed(phrase) : 0;
        const howWell = asTyped || together;
        if (howWell && (isMatching || howWell === 3 || (asTyped ? name : phrase).includes(' '))) {
            return howWell + (asTyped ? AS_TYPED - 1 : 1);
        }
        return howWell || readings.some(words => words.length && words.every(isPlain)) ? 1 : 0;
    }

    function eventRelevance(row, query, isMatching) {
        const { index, events, venueOf } = state.lookups;
        const { id, tags = [] } = events[row], asWritten = index?.eventNames?.get(id) || [];
        // One or two letters match nearly every event, and the same way in both forms.
        const names = query.name.length > 2 ? eventNames(row, asWritten) : asWritten;
        return relevance(query, isMatching,
            phrase => Math.max(nameMatch(names[0] || '', phrase), names.length < 2 || names[1] === names[0] ? 0 : nameMatch(names[1], phrase)),
            ({ isIn, eventTags, venues }) => venues[venueOf[row]] === 2 || tags.some(tag => eventTags.has(tag))
                || asWritten.some(name => isIn(name)));
    }

    function locationRelevance(key, query, isMatching) {
        const { names } = venueText(key), aliases = venueAliases(key).map(plainName);
        const venueTags = state.appState.locationsByLatLng[key]?.tags || [];
        // An alias is not shown: one word of it is not a reason to go first.
        const inAlias = (alias, phrase) => alias === phrase ? 3 : !hasWordStart(alias, phrase) ? 0
            : phrase.includes(' ') && alias.startsWith(phrase) ? nameMatch(alias, phrase) : 1;
        return relevance(query, isMatching,
            phrase => Math.max(...names.map(name => nameMatch(name, phrase)), ...aliases.map(alias => inAlias(alias, phrase))),
            ({ tags, venues }) => venues[state.lookups.venueRows.get(key)] === 2 || tags.some(tag => venueTags.includes(tag)));
    }

    const byRelevance = (a, b) => (b.textMatch || 0) - (a.textMatch || 0)
        || (b.score || 0) - (a.score || 0);

    /** Whether one of a tag's names or aliases has every word, and whether one is the query. */
    function tagMatch(tag, { typed, words, readings }) {
        const terms = state.appState.tagSearchTerms?.[tag]
            || [state.appState.searchIndex?.tags?.get(tag) || Utils.normalizeForSearch(tag)];
        const exact = terms.includes(typed) || (words.length > 0 && terms.includes(words.map(word => word.text).join(' ')))
            || (words.length === 1 && terms.some(term => words[0].spellings.includes(term)));
        return { exact, matches: exact || readings.some(reading => terms.some(term => reading.every(({ isIn }) => isIn(term)))) };
    }

    const matchTag = (tag, term) => tagMatch(tag, readQuery(term));

    // ========================================
    // SEARCH FUNCTIONS
    // ========================================

    /**
     * Scores a location and creates a result object. displayName in every
     * result is plain text, for textContent.
     */
    function scoreLocation(key, location, isVisible, isMatching, selectedTags) {
        let score = 1;

        if (isMatching) {
            score += SCORE_WEIGHTS.MATCHING_BOOST;
        }

        if (selectedTags.size >= 2 && location.tags) {
            score += countMatchingTags(new Set(location.tags), selectedTags) * SCORE_WEIGHTS.MULTI_TAG_MATCH;
        }

        const distance = state.appState.locationDistances[key] || 0;
        score += calculateProximityBonus(distance, SCORE_WEIGHTS.MAX_PROXIMITY_BONUS, Constants.DISTANCE.MAX_PROXIMITY_METERS);

        if (isVisible) {
            score += SCORE_WEIGHTS.VISIBILITY_BOOST;
        }

        return {
            type: 'location',
            ref: key,
            displayName: Utils.formatPlain(Utils.getDisplayName(location)),
            emoji: location.emoji,
            icon_id: location.icon_id,
            score: score + DiscoveryRanking.stance('place', DiscoveryRanking.placeKey(location)) * 100,
            isVisible: isVisible
        };
    }

    /**
     * Searches locations based on the query and current filters
     * @param {Object} query - See readQuery
     * @param {{ venues: Uint8Array }|null} matches - See findMatches
     */
    function searchLocations(query, matches, selectedTags, matchingLocationKeys, visibleLocationKeys) {
        const results = [];

        if (matches) {
            for (const [key, row] of state.lookups.venueRows) {
                const location = state.appState.locationsByLatLng[key];
                if (location && matches.venues[row]) {
                    const isMatching = matchingLocationKeys.has(key);
                    const result = scoreLocation(key, location, visibleLocationKeys.has(key), isMatching, selectedTags);
                    result.textMatch = locationRelevance(key, query, isMatching);
                    results.push(result);
                }
            }
        } else {
            // Nothing to look for: only iterate visible + limited matching locations
            const HIDDEN_LIMIT = query.typed ? Infinity : 100;

            // All visible matching locations
            for (const key of visibleLocationKeys) {
                const location = state.appState.locationsByLatLng[key];
                if (location) {
                    results.push(scoreLocation(key, location, true, matchingLocationKeys.has(key), selectedTags));
                }
            }

            // Limited hidden (matching but not visible) locations
            let hiddenCount = 0;
            for (const key of matchingLocationKeys) {
                if (hiddenCount >= HIDDEN_LIMIT) break;
                if (visibleLocationKeys.has(key)) continue;
                const location = state.appState.locationsByLatLng[key];
                if (location) {
                    results.push(scoreLocation(key, location, false, true, selectedTags));
                    hiddenCount++;
                }
            }
        }

        return results;
    }

    /**
     * Scores an event and creates a result object
     * @param {Object} event - Event object
     * @param {boolean} isVisible - Whether event is in viewport
     * @param {boolean} isMatching - Whether event matches current filters
     * @param {Map} selectedTags - Map of tag -> weight
     * @returns {Object} Result object
     */
    function scoreEvent(event, isVisible, isMatching, selectedTags) {
        let score = 1;

        if (isMatching) {
            score += SCORE_WEIGHTS.MATCHING_BOOST;
        }

        if (selectedTags.size >= 2) {
            const locationInfo = event.locationKey ? state.appState.locationsByLatLng[event.locationKey] : null;
            const combinedTags = new Set([...(event.tags || []), ...(locationInfo?.tags || [])]);
            score += countMatchingTags(combinedTags, selectedTags) * SCORE_WEIGHTS.MULTI_TAG_MATCH;
        }

        if (event.locationKey) {
            const distance = state.appState.locationDistances[event.locationKey] || 0;
            score += calculateProximityBonus(distance, SCORE_WEIGHTS.MAX_PROXIMITY_BONUS, Constants.DISTANCE.MAX_PROXIMITY_METERS);
        }

        if (isVisible) {
            score += SCORE_WEIGHTS.VISIBILITY_BOOST;
        }

        return {
            type: 'event',
            ref: event.id,
            // On demand: a short term matches thousands of events, few are shown
            get displayName() { return Utils.formatPlain(Utils.getDisplayName(event)); },
            emoji: event.emoji,
            icon_id: event.icon_id,
            score: score + DiscoveryRanking.score(event, state.appState.locationsByLatLng[event.locationKey]),
            isVisible: isVisible
        };
    }

    /**
     * Of the events called exactly what was looked for, only the best goes ahead
     * of longer names: a dozen nights called "Karaoke" would hide every other one.
     */
    function keepOneFirst(results) {
        const exact = results.filter(({ textMatch }) => textMatch === AS_TYPED + 2 || textMatch === AS_TYPED - 1);
        const best = exact.reduce((a, b) => (b.score > a.score ? b : a), exact[0]);
        for (const result of exact) if (result !== best) result.textMatch--;
    }

    /**
     * Searches events based on the query and current filters
     * @param {Object} query - See readQuery
     * @param {{ events: Uint8Array }|null} matches - See findMatches
     * @param {Set|null} datedIds - Events in view, when the query names the dates in view
     * @param {Set} selectedTags
     * @returns {Array} Array of event results
     */
    function searchEvents(query, matches, datedIds, selectedTags) {
        const results = [];
        const visibleEvents = state.appState.currentlyVisibleMatchingEvents;
        const matchingEvents = state.appState.currentlyMatchingEvents;
        const visibleIds = new Set(visibleEvents.map(e => e.id));

        if (matches) {
            const matchingIds = new Set(matchingEvents.map(e => e.id));
            state.appState.allEvents.forEach((event, row) => {
                if (!matches.events[row]) return;
                const isMatching = matchingIds.has(event.id);
                const textMatch = eventRelevance(row, query, isMatching);
                // "tonight" can also be part of a name, on any date
                if (datedIds && !datedIds.has(event.id) && textMatch < AS_TYPED) return;
                const result = scoreEvent(event, visibleIds.has(event.id), isMatching, selectedTags);
                result.textMatch = textMatch;
                results.push(result);
            });
            keepOneFirst(results);
        } else {
            // Nothing to look for: use the pre-computed visible/matching sets
            // instead of scanning all events
            // Without a word typed nobody sees these; with one, all of them count
            const HIDDEN_LIMIT = query.typed ? Infinity : 100;

            // "tonight" and "happening" are also in names: a few of those go first.
            // On other dates, one with a filler word has to be called just that.
            const NAMED_LIMIT = 3;
            const namedIds = new Set();
            if (query.typed) {
                const matchingIds = new Set(matchingEvents.map(e => e.id));
                state.appState.allEvents.forEach((event, row) => {
                    const textMatch = eventRelevance(row, query, true);
                    if (textMatch < (query.presets.length || matchingIds.has(event.id) ? AS_TYPED : AS_TYPED + 2)) return;
                    const result = scoreEvent(event, visibleIds.has(event.id), visibleIds.has(event.id), selectedTags);
                    result.textMatch = textMatch;
                    results.push(result);
                });
                results.sort(byRelevance).splice(NAMED_LIMIT);
                results.forEach(result => namedIds.add(result.ref));
            }

            // All visible matching events
            for (const event of visibleEvents) {
                if (!namedIds.has(event.id)) results.push(scoreEvent(event, true, true, selectedTags));
            }

            // Limited hidden (matching but not visible) events
            let hiddenCount = 0;
            for (const event of matchingEvents) {
                if (hiddenCount >= HIDDEN_LIMIT) break;
                if (visibleIds.has(event.id) || namedIds.has(event.id)) continue;
                results.push(scoreEvent(event, false, true, selectedTags));
                hiddenCount++;
            }
        }

        return results;
    }

    /**
     * Scores a single tag's relevance signal. Shared by searchTags, the chip
     * bar, and the descendant dropdown (FilterPanelUI) so tuning SCORE_WEIGHTS
     * keeps all three rankings in sync.
     * @param {Object} signal
     * @param {number} signal.dynamicFreq - Dynamic (filter-scoped) tag frequency
     * @param {number} signal.visibleFreq - Proximity-weighted visible tag frequency
     * @param {number} signal.globalFreq - Global tag frequency (tiebreaker)
     * @param {boolean} signal.isExactMatch - Search term exactly matches the tag
     * @returns {number} Relevance score
     */
    function scoreTagSignal({ dynamicFreq, visibleFreq, globalFreq, isExactMatch }) {
        let score = dynamicFreq;

        // Boost score significantly for exact matches
        if (isExactMatch) {
            score += SCORE_WEIGHTS.EXACT_TAG_MATCH;
        }

        // Add proximity-weighted score for visible tags
        if (visibleFreq > 0) {
            score += visibleFreq * SCORE_WEIGHTS.VISIBLE_TAG_MULTIPLIER;
            score += SCORE_WEIGHTS.VISIBILITY_BOOST;
        }

        // Add global frequency tiebreaker
        score += globalFreq * SCORE_WEIGHTS.GLOBAL_FREQ_TIEBREAKER;

        return score;
    }

    /**
     * Searches tags based on the search term and current filters
     * @param {Object} query - See readQuery
     * @param {Object} dynamicFrequencies - Current dynamic tag frequencies
     * @returns {Array} Array of tag results
     */
    function searchTags(query, dynamicFrequencies) {
        const results = [];

        // Nothing to look for: skip geotags via precomputed list. Else keep all hierarchy tags.
        // (allAvailableTags is already hierarchy-filtered at load — no per-iteration check needed.)
        const tagList = !query.words.length && state.appState.searchableTagsForEmptyTerm
            ? state.appState.searchableTagsForEmptyTerm
            : state.appState.allAvailableTags;

        tagList.forEach(tag => {
            const match = tagMatch(tag, query);
            if (match.matches) {
                const visibleFreq = state.appState.visibleTagFrequencies[tag] || 0;

                const score = scoreTagSignal({
                    dynamicFreq: dynamicFrequencies[tag] || 0,
                    visibleFreq,
                    globalFreq: state.appState.tagFrequencies[tag] || 0,
                    isExactMatch: match.exact
                });

                results.push({
                    type: 'tag',
                    ref: tag,
                    score: score,
                    textMatch: match.exact ? 1 : 0,
                    isVisible: visibleFreq > 0
                });
            }
        });

        return results;
    }

    /**
     * Searches organizers based on the query
     * @param {Object} query - See readQuery
     * @returns {Array} Array of organizer results
     */
    function searchOrganizers(query) {
        const results = [];
        if (!query.words.length || !state.appState.organizersById) return results;

        const matchingEvents = state.appState.currentlyMatchingEvents;

        // Build organizer -> matching event count lookup. A merged event can have
        // several organizers (organizer_ids), each counted toward its own total.
        const orgEventCounts = {};
        for (const event of matchingEvents) {
            for (const orgId of (event.organizer_ids || [])) {
                const key = String(orgId);
                orgEventCounts[key] = (orgEventCounts[key] || 0) + 1;
            }
        }

        for (const [id, org] of Object.entries(state.appState.organizersById)) {
            const name = organizerName(id);
            if (!query.readings.some(words => words.every(({ isIn }) => isIn(name)))) continue;

            const matchCount = orgEventCounts[id] || 0;
            let score = matchCount;

            // Exact match boost
            if ([query.name, query.phrase].includes(plainName(name))) {
                score += SCORE_WEIGHTS.EXACT_TAG_MATCH;
            }

            results.push({
                type: 'organizer',
                ref: id,
                displayName: org.name,
                emoji: org.emoji || null,
                icon_id: org.icon_id,
                score: score,
                isVisible: matchCount > 0,
                eventCount: matchCount
            });
        }

        return results;
    }

    /**
     * Performs a search across locations, events, tags and organizers
     * @param {string} term - What is in the search box
     * @param {Object} dynamicFrequencies - Current dynamic tag frequencies
     * @param {Array<[string, string]>} selectedTagsWithColors - Array of [tag, color] tuples
     * @returns {Array} Array of search results
     */
    function search(term, dynamicFrequencies, selectedTagsWithColors) {
        const query = readQuery(term);
        const matches = findMatches(query);

        // Create a set of selected tags for scoring
        const selectedTags = new Set(selectedTagsWithColors.map(([tag]) => tag));

        const matchingLocationKeys = state.appState.currentlyMatchingLocationKeys;
        const visibleLocationKeys = state.appState.currentlyVisibleMatchingLocationKeys;
        const datedIds = matches && describe(term).isDated
            ? new Set(state.appState.allEventsFilteredByDateAndLocation.map(e => e.id)) : null;

        // Perform searches
        const locationResults = searchLocations(query, matches, selectedTags, matchingLocationKeys, visibleLocationKeys);
        const eventResults = searchEvents(query, matches, datedIds, selectedTags);
        const tagResults = searchTags(query, dynamicFrequencies);
        const organizerResults = searchOrganizers(query);

        // Combine all results (each search yields unique items, so no dedup is needed)
        return [...locationResults, ...eventResults, ...tagResults, ...organizerResults];
    }

    // ========================================
    // RESULT GROUPING AND SORTING
    // ========================================

    /**
     * Groups search results by type and separates visible from hidden items
     * @param {Array} searchResults - Array of search result objects
     * @param {string} searchTerm - Current search term
     * @param {Function} getSelectedLocationKey - Function to get selected location key
     * @param {Function} getTagState - Function to get tag state
     * @returns {Object} Object with groupedResults and hiddenResults
     */
    function groupAndSortResults(searchResults, searchTerm, getSelectedLocationKey, getTagState) {
        const groupedResults = {
            locations: [],
            events: [],
            tags: [],
            organizers: []
        };

        const hiddenResults = {
            locations: [],
            events: [],
            tags: [],
            organizers: []
        };

        const hasSearchTerm = searchTerm && searchTerm.trim().length > 0;

        // Separate visible and hidden items
        searchResults.forEach(result => {
            const type = result.type;
            const targetGroup = (result.isVisible === false && !hasSearchTerm) ? hiddenResults : groupedResults;

            if (type === 'location') targetGroup.locations.push(result);
            else if (type === 'event') targetGroup.events.push(result);
            else if (type === 'tag') targetGroup.tags.push(result);
            else if (type === 'organizer') targetGroup.organizers.push(result);
        });

        // Sort locations (selected location first)
        const selectedLocationKey = getSelectedLocationKey();
        const sortLocations = (a, b) => {
            const isASelected = a.ref === selectedLocationKey;
            const isBSelected = b.ref === selectedLocationKey;
            if (isASelected !== isBSelected) return isASelected ? -1 : 1;
            return byRelevance(a, b);
        };

        groupedResults.locations.sort(sortLocations);
        hiddenResults.locations.sort((a, b) => (b.score || 0) - (a.score || 0));

        // Sort events
        groupedResults.events.sort(byRelevance);
        hiddenResults.events.sort((a, b) => (b.score || 0) - (a.score || 0));

        // Filter and sort tags (exclude selected/required/forbidden tags)
        const filterTags = (result) => {
            const tagState = getTagState(result.ref);
            return tagState === 'unselected';
        };

        groupedResults.tags = groupedResults.tags.filter(filterTags);
        hiddenResults.tags = hiddenResults.tags.filter(filterTags);

        groupedResults.tags.sort(byRelevance);
        hiddenResults.tags.sort((a, b) => (b.score || 0) - (a.score || 0));

        // Sort organizers by score
        groupedResults.organizers.sort((a, b) => (b.score || 0) - (a.score || 0));
        hiddenResults.organizers.sort((a, b) => (b.score || 0) - (a.score || 0));

        return { groupedResults, hiddenResults };
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Initializes the SearchManager module
     * @param {Object} config - Configuration object
     * @param {Object} config.appState - Reference to app state
     */
    function init(config) {
        state.appState = config.appState;
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        init,
        search,
        matcher,
        describe,
        groupAndSortResults,
        scoreTagSignal,
        matchTag
    };
})();
