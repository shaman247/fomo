/**
 * The words of the headline: what the map shows, from the dates, the filters and the place
 * in view. "Christmas Day in New York City", "Free Comedy Tonight on the Lower East Side".
 *
 * How the city calls itself, which word goes before its places and its holidays are
 * `headline` in the city config.
 */
const HeadlineText = (() => {
    const CONFIG = globalThis.__CITY__?.headline || {};

    // ========================================
    // WHERE
    // ========================================

    /** The names of a list, with * for any words, as one expression. */
    const pattern = names => new RegExp(`^(?:${names.map(name =>
        name.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replaceAll('*', '.+')).join('|')})$`);
    // Whole names before the ones with *: "in" for one island where all others have "on"
    const PLACE_WORDS = [name => !name.includes('*'), name => name.includes('*')].flatMap(isKind =>
        Object.entries(CONFIG.place_words || {}).map(([word, names]) => [word, names.filter(isKind)])
            .filter(([, names]) => names.length).map(([word, names]) => [word, pattern(names)]));

    /** The word before a place: "on the" (Lower East Side), "in" where the config says nothing. */
    const placeWord = name => PLACE_WORDS.find(([, names]) => names.test(name))?.[0] || 'in';

    /** @param {string} place - The area the map shows, see MapPlace; '' when it shows several */
    function where(place) {
        const chosen = NeighborhoodSelector.selection() ? NeighborhoodSelector.label() : '';
        if (/^\d+ Areas?$/.test(chosen)) return ['in', chosen];
        const name = chosen || place;
        if (name && name !== CONFIG.whole) return [placeWord(name), name];
        // No one place fills the view: it takes in the city and more
        return CONFIG.city ? [name ? 'in' : 'around', CONFIG.city] : null;
    }

    // ========================================
    // WHEN
    // ========================================

    const WEEKDAYS = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'];
    const PARTS = { morning: 'Morning', afternoon: 'Afternoon', evening: 'Evening', night: 'Night' };
    const MS_PER_DAY = 24 * 60 * 60 * 1000;

    /** Whether "12-25", "11-4th-thu" or "05-last-mon" is this day. */
    function isDay(rule, date) {
        const [, month, day, nth, weekday] = /^(\d\d)-(?:(\d\d)|(\d|last)(?:st|nd|rd|th)?-(\w{3}))$/.exec(rule) || [];
        if (Number(month) !== date.getMonth() + 1) return false;
        if (day) return Number(day) === date.getDate();
        if (WEEKDAYS.indexOf(weekday) !== date.getDay()) return false;
        const last = new Date(date.getFullYear(), date.getMonth() + 1, 0).getDate();
        return nth === 'last' ? date.getDate() + 7 > last : Math.ceil(date.getDate() / 7) === Number(nth);
    }

    /** A day with a name of its own: [by day, by night (if it has one)], or null. */
    const holiday = date => [Object.entries(CONFIG.holidays || {}).find(([rule]) => isDay(rule, date))?.[1] ?? []].flat();

    const shortDate = date => date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });

    function when() {
        const [from, to = from] = UIManager.getDates();
        if (!from) return 'Today';
        if (UIManager.isShowingAllDates()) return 'Coming Up';
        const today = Utils.todayInZone(), night = Utils.nightTodayInZone(), isAfterMidnight = +night < +today;
        const days = Math.round((from - today) / MS_PER_DAY), presets = UIManager.activePresets();
        const times = (TimeSelector.selection() || []).filter(time => time !== 'now');
        const part = times.length === 1 ? PARTS[times[0]] || '' : '';

        if (+from !== +to) {
            const named = ['This Weekend', 'This Week'].find(name => presets.includes(name));
            const range = from.getMonth() === to.getMonth() ? `${shortDate(from)}–${to.getDate()}` : `${shortDate(from)} – ${shortDate(to)}`;
            return (named || range) + (part && `, ${part}s`);
        }

        const isTonight = presets.includes('Tonight'), isEvening = days === 0 && !times.length && TimeSelector.isEvening();
        const [byDay, byNight] = holiday(from);
        if (byDay) {
            const isNight = isTonight || isEvening || ['Evening', 'Night'].includes(part);
            return (isNight && byNight) || byDay + (isNight || part ? ` ${part || 'Night'}` : '');
        }
        // At 1am, tonight is the night that is on; the evening of the date has its weekday
        if (isTonight || (isAfterMidnight && +from === +night && part === 'Night')) return 'Tonight';
        if (days === 0 && !(isAfterMidnight && /Evening|Night/.test(part))) {
            return isEvening || part === 'Night' ? 'Tonight' : part ? `This ${part}` : 'Today';
        }
        if (days === 1) return `Tomorrow${part && ` ${part}`}`;
        const weekday = from.toLocaleDateString('en-US', { weekday: 'long' });
        return days > 0 && days < 7 ? `${weekday}${part && ` ${part}`}` : `${weekday}, ${shortDate(from)}`;
    }

    // ========================================
    // WHAT
    // ========================================

    // Tags that go before what is there ("Free Comedy") instead of naming it
    const ADJECTIVES = new Set(['Free', 'Outdoor', 'Indoor', 'Family', 'LGBTQ+', 'Queer', 'Latin', 'Virtual', 'Live',
        'Online', 'Live Stream', '18+', '21+', 'All Ages', 'Sensory Friendly']);
    // Conditions that go after it; others get "with"
    const AFTER = { Seniors: 'for Seniors', 'Young Adults': 'for Young Adults', ASL: 'in ASL', Zoom: 'on Zoom' };
    // Names of one word or more that say what is there only in another form
    const PLURALS = {
        // Families of formats
        Performance: 'Performances', Participatory: 'Things to Do', Browsable: 'Things to See', Social: 'Parties',
        Gathering: 'Talks & Gatherings', Outing: 'Outings', Other: 'Other Events',
        // Venue types
        'Arts & Culture': 'Arts & Culture Venues', 'Food & Drink': 'Food & Drink Spots', Outdoor: 'Outdoor Spaces',
        Government: 'Government Offices',
        // Formats
        Volunteer: 'Volunteering', Screening: 'Screenings', Reading: 'Readings', Tasting: 'Tastings',
        'Civic Meeting': 'Civic Meetings', Service: 'Services', 'Drop-In Service': 'Drop-In Services'
    };
    const UNCOUNTED = /([^s]s|ing|ness|Service)$/;

    /** "Houses of Worship", "Public Libraries", "Churches". Names that are plural or not counted stay as they are. */
    function plural(name) {
        if (Object.hasOwn(PLURALS, name)) return PLURALS[name];
        const [, head, rest] = /^(.+?)( (?:of|for|in|at|with|on|by) .+)$/.exec(name) || [];
        if (head) return plural(head) + rest;
        const both = / (&|and) /.exec(name);
        if (both) return name.split(both[0]).map(plural).join(both[0]);
        if ((UNCOUNTED.test(name) && !/Building$/.test(name)) || /^[A-Z]{3,}$/.test(name)) return name;
        if (/[^aeiou]y$/.test(name)) return name.replace(/y$/, 'ies');
        return name + (/(s|x|z|ch|sh)$/.test(name) ? 'es' : 's');
    }

    const list = names => names.length < 3 ? names.join(' & ') : `${names[0]}, ${names[1]} & More`;

    /**
     * Tags and formats as one phrase. Conditions stand before or after what they narrow, topics are joined with "&", as
     * any of them will do: "Free Food", "Jazz & Swing Classes", "Crafts for Seniors", "Outdoor Events".
     * @param {Array<{value: string, label: string}>} tags - Topics and conditions
     * @param {string} [kind] - The formats in words
     */
    function phrase(tags, kind = '') {
        if (!tags.length) return kind;
        const isCondition = ({ value }) => Boolean(Utils.conditionOf(value)), isBefore = ({ label }) => ADJECTIVES.has(label);
        const split = (all, test) => [all.filter(test), all.filter(tag => !test(tag))].map(part => part.map(({ label }) => label));
        const [before, after] = split(tags.filter(isCondition), isBefore), [bare, named] = split(tags.filter(tag => !isCondition(tag)), isBefore);
        const noun = [list([...bare, ...named]), kind || (named.length ? '' : 'Events')].filter(Boolean).join(' ');
        return [...before, noun, ...after.map(label => AFTER[label] || `with ${label}`)].join(' ');
    }

    /**
     * What an interest without a name goes by. Its places stand beside the topics: "Salsa & Barbès", "Comedy in Brooklyn or at
     * Comedy Cellar", but "Free Events at Barbès".
     * @param {Array} parts - See Interests.partsOf
     */
    function nameOf(parts) {
        const places = list(parts.filter(({ kind }) => kind === 'place').map(({ label }) => label));
        const others = parts.filter(({ kind }) => kind !== 'place'), isTopic = ({ kind, value }) => kind === 'tag' && !Utils.conditionOf(value);
        if (!places || !others.length) return places || nameWithoutPlaces(others);
        if (others.every(isTopic)) return list(parts.map(({ label }) => label));
        const isNarrowing = part => part.kind === 'format' || (part.kind === 'tag' && !isTopic(part));
        if (!others.every(isNarrowing)) return `${nameWithoutPlaces(others)} or at ${places}`;
        const kinds = list(others.filter(({ kind }) => kind === 'format').map(({ label }) => plural(label)));
        return `${phrase(others.filter(({ kind }) => kind === 'tag'), kinds)} at ${places}`;
    }

    function nameWithoutPlaces(parts) {
        const ofKind = wanted => parts.filter(({ kind }) => kind === wanted), areas = ofKind('neighborhood').map(({ label }) => label);
        const tags = ofKind('tag'), kind = list(ofKind('format').map(({ label }) => plural(label))), venues = list(ofKind('venue').map(({ label }) => plural(label)));
        const what = tags.length === 1 && !kind ? tags[0].label : phrase(tags, kind);
        const [first = '', ...more] = [what, venues && (what ? `at ${venues}` : venues)].filter(Boolean);
        const where = areas.length && (first ? `${placeWord(areas[0])} ${list(areas)}` : list(areas));
        return [first, ...more, where].filter(Boolean).join(' ');
    }

    /** The chosen formats in words; a family with all of its formats goes by its own name. */
    function kinds() {
        const chosen = FormatSelector.selection();
        if (!chosen) return '';
        const label = FormatSelector.label();
        if (!/^\d+ /.test(label)) return plural(label);
        let rest = chosen;
        const names = [];
        for (const [family, formats] of Object.entries(FormatSelector.groups())) {
            if (formats.length < 2 || !formats.every(format => rest.includes(format))) continue;
            names.push(family);
            rest = rest.filter(format => !formats.includes(format));
        }
        names.push(...rest.map(FormatSelector.displayName));
        return names.length < 4 ? list(names.map(plural)) : '';
    }

    function what(term) {
        const byState = (...wanted) => Object.entries(TagStateManager.getTagStates())
            .filter(([, state]) => wanted.includes(state)).map(([tag]) => tag);
        const isVenue = tag => Utils.tagFilterFacet(tag) === 'venue', name = Utils.getTagDisplayName;
        const chosen = byState('selected', 'required'), tags = chosen.filter(tag => !isVenue(tag)).map(tag => ({ value: tag, label: name(tag) }));
        const kind = kinds() || (FormatSelector.selection() ? (tags.length ? 'Events' : 'Some Events') : '');
        // Picked from its results, a tag says what was searched for
        const isPicked = [...chosen.map(name), ...(FormatSelector.selection() || []).map(FormatSelector.displayName)]
            .some(picked => picked.toLowerCase() === term.toLowerCase());
        return {
            term: term && !isPicked && `“${term}”`,
            subject: phrase(tags, kind),
            isFormat: Boolean(kind && !tags.length),
            venues: list(chosen.filter(isVenue).map(tag => plural(name(tag)))),
            without: list(byState('forbidden').map(name))
        };
    }

    // ========================================
    // TOGETHER
    // ========================================

    /**
     * What the interests that are on are called, as the first words: "Dance Nights Tonight",
     * "Dance nights: Concerts Tonight".
     */
    function interests(isAlone) {
        const label = Interests.label();
        return label && label[0].toUpperCase() + label.slice(1) + (isAlone ? '' : ':');
    }

    /**
     * The headline as parts, in order: { text, kind }. `kind` is the filter the words come
     * from, 'interest' for the page of the one that is on, 'search' for the search box, or
     * missing for a word in between ("in", "on") and for several interests (`isName`).
     * @param {Object} view
     * @param {string} view.place - The area the map shows, see MapPlace
     * @param {string} view.term - What is in the search box
     */
    function compose({ place, term }) {
        const { subject, isFormat, venues, without, term: quoted } = what(term.trim()), day = when(), parts = [];
        const add = (text, kind) => { if (text) parts.push({ text, kind }); };
        const names = interests(!quoted && !subject), isOne = Interests.selection()?.length === 1;
        if (names) parts.push(isOne ? { text: names, kind: 'interest' } : { text: names, isName: true }); // several have no page to open
        add(quoted, 'search');
        add(subject, isFormat ? 'format' : 'tag');
        const isFirst = !parts.length;
        // "Concerts Tonight", but "Concerts on Friday" and "Concerts on Christmas Day"
        if (!isFirst && !/^(Today|Tonight|Tomorrow|This|Coming)|–/.test(day)) add('on');
        add(isFirst ? day : day.replace(/^The /, 'the '), 'date');
        add(venues && `at ${venues}`, 'venue');
        const [word, name] = (Interests.isPlaceSaid() && !NeighborhoodSelector.selection() ? null : where(place)) || [];
        add(word);
        add(name, 'neighborhood');
        add(without && `without ${without}`, 'tag');
        return parts;
    }

    return { compose, placeWord, holiday, plural, nameOf };
})();
