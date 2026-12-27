/**
 * The page of an interest: its name and look, what is in it, and the buttons to show, share and
 * delete it. The title is the field for its name, which can be left to what is in it; the icon
 * beside it unfolds the colors and icons (InterestLook). A new one starts with broad topics to
 * press. One that came with a link can only be looked at until it is kept. The interests
 * themselves are listed in the row below the headline (OwnRow). The page of "My places" has the
 * places that one follows instead, each with what is on there next.
 *
 * The same dialog has a page for what is of no interest at all, from the settings.
 *
 * There is nothing to save: what is added or removed counts at once, on the map behind the
 * dialog as well. An interest with nothing in it is gone when the dialog closes. Changing
 * Interests or DiscoveryRanking sends an event, and the page redraws itself on it.
 */
const InterestsDialog = (() => {
    const SLICE_MS = 8; // the longest that looking through all events may hold up the page
    const FULL = 'You have as many as fit. Remove one to add another.';
    const DISLIKED = 'disliked';
    const LEAST_TOPICS = 8; // a broad topic has at least as many below it: Music, but not Virtual

    let getState = () => ({}), getAreaName = () => '';
    let dialog, title, body, status;
    let shownId = null;     // the interest that is open, or DISLIKED
    let page = {};          // parts of the page that change: { finder, paint, foot, look, name, closeResults }
    let begun = null;       // a new one with what it began with: { id, content }
    let findVersion = 0, countVersion = 0, timer = 0;

    function create(tag, className = '', text) {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (tag === 'button') element.type = 'button';
        if (text !== undefined) element.textContent = text;
        return element;
    }

    function createButton(text, run, className = 'setting-button') {
        const button = create('button', className, text);
        button.addEventListener('click', run);
        return button;
    }

    function createList(className, label, items) {
        const list = create('ul', className);
        list.setAttribute('role', 'list'); // Safari drops it from a list without bullets
        list.setAttribute('aria-label', label);
        list.append(...items);
        return list;
    }

    /** Where the focus goes when what had it is gone. A field would bring up a phone's keyboard. */
    const restFocus = () => (page.finder && !window.matchMedia('(pointer: coarse)').matches ? page.finder : title).focus({ preventScroll: true });

    /** @param {{label: string, run: function()}} [action] - A button beside it */
    function say(text, action) {
        status.replaceChildren(text);
        if (action) status.append(' ', createButton(action.label, () => { say(''); action.run(); }, 'interest-link'));
        status.hidden = !text;
    }

    /** Lets the page answer, when it is time to. @returns {function(): Promise|null} */
    function breather() {
        let start = performance.now(), count = 0;
        return () => {
            if (++count % 100 || performance.now() - start < SLICE_MS) return null;
            return new Promise(resolve => setTimeout(resolve)).then(() => { start = performance.now(); });
        };
    }

    // ========================================
    // CHIPS
    // ========================================

    const PENCIL = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 20l1-4.5L16.5 4l3.5 3.5L8.5 19z"/></svg>';
    const CROSS = '<svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';

    /** Something that was chosen. Pressing it takes it out again; without `remove` it only says what it is. */
    function createChip({ key, label, tag, title: hint = label, emoji, icon = null, kind }, remove) {
        const item = create('li'), chip = create(remove ? 'button' : 'span', 'tag-button interest-chip state-selected');
        chip.dataset.chip = key;
        chip.dataset.kind = kind;
        if (tag && emoji) Utils.appendChipContent(chip, emoji, tag);
        else chip.append(...(icon ? [IconManager.createElement(icon, { className: 'chip-emoji event-icon' })] : []), label);
        item.append(chip);
        if (!remove) return item;
        chip.insertAdjacentHTML('beforeend', CROSS);
        chip.title = hint;
        chip.setAttribute('aria-label', `Remove ${hint}`);
        chip.addEventListener('click', () => {
            const beside = (item.nextElementSibling || item.previousElementSibling)?.firstElementChild.dataset.chip;
            remove();
            const next = [...body.querySelectorAll('[data-chip]')].find(other => other.dataset.chip === beside);
            if (next) next.focus({ preventScroll: true }); else restFocus();
        });
        return item;
    }

    const emojiOf = tag => getState().tagEmojiMap?.[tag];

    // ========================================
    // FINDING
    // ========================================

    /** @typedef {{ key: string, label: string, hint: string, add: function(): (boolean|void) }} Finding */

    /**
     * What has these words in its name, the whole name first. Null when the text has changed since.
     * @param {Array<{items: Iterable, read: Function, limit: number}|Finding>} sources - `read` tells
     *   what an item is: { key, label, context, hint, add }
     */
    async function find(query, sources, version) {
        const found = [], seen = new Set(), pause = breather();
        for (const source of sources) {
            if (!source.items) { found.push(source); continue; }
            const exact = [], partial = [];
            for (const item of source.items) {
                const wait = pause();
                if (wait) { await wait; if (version !== findVersion) return null; }
                const finding = source.read(item);
                if (!finding || !DiscoveryRanking.normalize(`${finding.label} ${finding.context || ''}`).includes(query) || seen.has(finding.key)) continue;
                seen.add(finding.key);
                const bucket = DiscoveryRanking.normalize(finding.label) === query ? exact : partial;
                if (bucket.length < source.limit) bucket.push({ ...finding, isExact: bucket === exact });
            }
            found.push(...[...exact, ...partial].slice(0, source.limit));
        }
        return found;
    }

    /**
     * A search box with what it finds below. Enter takes what has just the name that was
     * typed, or the words as they are.
     * @param {string} label
     * @param {function(string, string): Array} sourcesFor - (query, text as typed) => what to look through
     */
    function createFinder(label, sourcesFor) {
        const area = create('div', 'interest-find'), input = create('input'), results = create('ul', 'interest-results');
        let found = [], pending = null;
        Object.assign(input, { id: 'interest-finder', type: 'search', maxLength: 100, autocomplete: 'off', placeholder: label });
        input.setAttribute('aria-label', label);
        input.setAttribute('aria-controls', results.id = 'interest-results');
        results.setAttribute('role', 'list');
        results.setAttribute('aria-label', 'What was found');
        results.hidden = true;

        const clear = () => { findVersion++; clearTimeout(timer); found = []; pending = null; results.replaceChildren(); results.hidden = true; };
        function take(finding) {
            if (finding.add() === false) { say(FULL); return; }
            input.value = '';
            clear();
            input.focus({ preventScroll: true });
        }
        async function look() {
            const version = ++findVersion, query = DiscoveryRanking.normalize(input.value);
            if (!query) return clear();
            const next = await find(query, sourcesFor(query, input.value.trim()), version);
            if (!next || version !== findVersion) return;
            found = next;
            results.replaceChildren(...found.map(finding => {
                const item = create('li'), button = createButton('', () => take(finding), 'interest-result');
                button.append(create('span', '', finding.label), create('small', '', finding.hint));
                item.append(button);
                return item;
            }));
            results.hidden = !found.length;
            results.scrollIntoView({ block: 'nearest' });
        }
        input.addEventListener('input', () => {
            clear(); // what was found for the last text must not be pressed for this one
            timer = setTimeout(() => { pending = look(); }, 120);
        });
        input.addEventListener('keydown', async event => {
            // Enter also confirms a word typed with a Japanese, Chinese or Korean keyboard.
            // Safari ends the composition before this event; only keyCode 229 tells it there.
            if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
            event.preventDefault();
            if (!found.length) { clearTimeout(timer); await (pending = look()); }
            const best = found.find(finding => finding.isExact) || found.find(finding => finding.isWords);
            if (best) take(best);
        });
        area.append(input, results);
        page.finder = input;
        page.closeResults = () => { if (results.hidden) return false; clear(); return true; };
        return area;
    }

    // ========================================
    // ONE INTEREST
    // ========================================

    // What is in it, by the filter it comes from. How tags go together is not the reader's concern, see Interests
    const GROUPS = [
        ['Tags', part => part.kind === 'tag' && part.state === 'selected'],
        ['Always with', part => part.state === 'required'],
        ['Format', part => part.kind === 'format'],
        ['Places', part => part.kind === 'place'],
        ['Venues', part => part.kind === 'venue' && part.state === 'selected'],
        ['Area', part => part.kind === 'neighborhood'],
        ['Never with', part => part.state === 'forbidden']
    ];

    /** The broad topics, those with the most events first: Music, Art, Film. */
    function broadTopics() {
        const { allAvailableTags = [], tagParentsOf = {}, tagChildrenOf = {}, tagFrequencies = {} } = getState();
        const count = names => names?.length ?? names?.size ?? 0;
        return allAvailableTags.filter(tag => Utils.tagFilterFacet(tag) === 'tag' && !count(tagParentsOf[tag]) && count(tagChildrenOf[tag]) >= LEAST_TOPICS)
            .sort((a, b) => (tagFrequencies[b] || 0) - (tagFrequencies[a] || 0));
    }

    function addTag(tag, state = 'selected') {
        const interest = Interests.get(shownId);
        const had = interest.tags.length;
        Interests.update(shownId, { tags: [...interest.tags, [tag, state]] });
        return Interests.get(shownId).tags.length > had;
    }

    function addTo(list, value) {
        const had = Interests.get(shownId)[list].length;
        Interests.update(shownId, { [list]: [...Interests.get(shownId)[list], value] });
        return Interests.get(shownId)[list].length > had;
    }

    function removePart({ kind, value }) {
        const interest = Interests.get(shownId), without = list => list.filter(name => name !== value);
        if (kind === 'format') Interests.update(shownId, { formats: without(interest.formats) });
        else if (kind === 'place') Interests.update(shownId, { places: interest.places.filter(([id]) => id !== value) });
        else if (kind === 'neighborhood') Interests.update(shownId, { areas: without(interest.areas) });
        else Interests.update(shownId, { tags: interest.tags.filter(([tag]) => tag !== value) });
    }

    /** Places, without those that it has already. A pin for an area is none. */
    function placeSource(limit, add) {
        const has = new Set(Interests.get(shownId).places.map(([id]) => id));
        return { limit, items: getState().rawLocations || [], read: ({ id, name, short_name: shortName, address, emoji }) => {
            if (!Number.isSafeInteger(id) || has.has(id) || (emoji || '').includes('📍')) return null;
            const label = Utils.formatPlain(shortName || name);
            return { key: `place:${id}`, label, context: `${name} ${address || ''}`, hint: Utils.formatAddress(address) || 'Place', add: () => add(id, label) };
        } };
    }

    const addPlace = (id, name) => addTo('places', [id, name]);

    /** Topics, words, places, kinds of event, areas, venue types and organizers, without what it has already. */
    function interestSources(query, text) {
        const { tags, formats, areas } = Interests.get(shownId), state = getState();
        const has = new Set(tags.map(([tag]) => tag));
        const readTag = hint => tag => !has.has(tag) && { key: tag, label: Utils.getTagDisplayName(tag), hint, add: () => addTag(tag) };
        const all = state.allAvailableTags || [], isVenue = tag => Utils.tagFilterFacet(tag) === 'venue';
        return [
            { limit: 3, items: all.filter(tag => !isVenue(tag)), read: readTag('Tag') },
            ...(has.has(Interests.WORD + query) ? [] : [{ key: 'words', isWords: true, label: `“${text}”`, hint: 'Any event with these words', add: () => addTag(Interests.WORD + query) }]),
            placeSource(3, addPlace),
            { limit: 2, items: FormatSelector.all(), read: format => !formats.includes(format) && { key: `format:${format}`, label: FormatSelector.displayName(format), hint: 'Format', add: () => addTo('formats', format) } },
            { limit: 2, items: NeighborhoodSelector.all(), read: area => !areas.includes(area) && { key: `area:${area}`, label: area, hint: 'Area', add: () => addTo('areas', area) } },
            { limit: 2, items: all.filter(isVenue), read: readTag('Kind of venue') },
            { limit: 2, items: Object.keys(state.organizersById || {}).map(Utils.makeOrganizerTag).filter(Boolean), read: readTag('Organizer') }
        ];
    }

    function createTopic(tag, press) {
        const item = create('li'), chip = createButton('', press, 'tag-button state-unselected');
        item.dataset.tag = tag;
        chip.dataset.kind = 'tag';
        Utils.appendChipContent(chip, emojiOf(tag) || '🏷️', tag, { tagIcon: true });
        item.append(chip);
        return item;
    }

    /** Broad topics to begin with. They stay where they are, and a second press takes one out again. */
    function createStarters(id, topics) {
        const section = create('section', 'interest-group');
        const chips = topics.map(tag => createTopic(tag, () => {
            if (Interests.get(id).tags.some(([name]) => name === tag)) removePart({ kind: 'tag', value: tag });
            else if (!addTag(tag)) say(FULL);
        }));
        section.append(create('h3', '', 'Pick what you like'), createList('interest-chips', 'Topics', chips));
        return { section, paint() {
            const has = new Set(Interests.get(id).tags.map(([tag]) => tag));
            chips.forEach(({ firstElementChild: chip }, i) => {
                const isIn = has.has(topics[i]);
                chip.setAttribute('aria-pressed', String(isIn));
                chip.classList.toggle('state-selected', isIn);
                chip.classList.toggle('state-unselected', !isIn);
            });
        } };
    }

    /** More tags like those it has. */
    async function paintSuggestions(list, id, starters) {
        const tags = Interests.get(id).tags.map(([tag]) => tag), known = tags.filter(tag => !Interests.isWord(tag) && !Utils.conditionOf(tag));
        if (!known.length) { list.parentElement.hidden = true; return; }
        // What was just taken goes at once, the others when there are new ones
        for (const item of [...list.children].filter(({ dataset }) => tags.includes(dataset.tag))) {
            const beside = item.nextElementSibling || item.previousElementSibling, hadFocus = item.contains(document.activeElement);
            item.remove();
            if (hadFocus) { if (beside) beside.firstElementChild.focus({ preventScroll: true }); else restFocus(); }
        }
        const topics = (getState().allAvailableTags || []).filter(tag => Utils.tagFilterFacet(tag) === 'tag' && !starters.includes(tag));
        if (typeof SimilarityModel === 'undefined' || !await SimilarityModel.load() || !isShown(id)) return;
        const found = await SimilarityModel.suggest('tag', topics, Utils.isMobileLayout() ? 5 : 8, known.map(DiscoveryRanking.normalize));
        if (!isShown(id) || JSON.stringify(tags) !== JSON.stringify(Interests.get(id).tags.map(([tag]) => tag))) return;
        const hadFocus = list.contains(document.activeElement);
        list.replaceChildren(...found.map(({ label }) => {
            const item = createTopic(label, () => { if (!addTag(label)) say(FULL); });
            item.firstElementChild.setAttribute('aria-label', `Add ${label}`);
            return item;
        }));
        list.parentElement.hidden = !found.length;
        if (hadFocus) { if (found.length) list.firstElementChild.firstElementChild.focus({ preventScroll: true }); else restFocus(); }
    }

    /** How many coming events fit. */
    async function paintCount(line, id) {
        const version = ++countVersion, interest = Interests.get(id), { allEvents = [], locationsByLatLng = {} } = getState();
        if (Interests.isEmpty(interest)) { line.textContent = ''; return; }
        const pause = breather();
        let count = 0;
        for (const event of allEvents) {
            const wait = pause();
            if (wait) { await wait; if (version !== countVersion) return; }
            if (Interests.fits(interest, event, locationsByLatLng[event.locationKey])) count++;
        }
        const number = count.toLocaleString('en-US'), isPlaces = id === Interests.PLACES;
        line.textContent = count ? `${number} coming ${count === 1 ? 'event' : 'events'}${isPlaces ? '' : count === 1 ? ' fits' : ' fit'}`
            : isPlaces ? 'Nothing is listed there yet.' : 'No coming event fits all of this yet.';
    }

    const isShown = id => dialog.open && shownId === id && Boolean(Interests.get(id));

    function showOnMap(id) {
        begun = null;
        dialog.close();
        OwnRow.show([id]);
    }

    /** The buttons at the lower edge, below the number of events that fit. */
    function createFoot(id, isGuest) {
        const foot = create('div', 'interest-foot'), count = create('p', 'interest-note');
        count.setAttribute('role', 'status');
        const main = isGuest ? createButton('Keep', () => { const kept = Interests.keep(id); if (kept) goTo(kept.id); else say(FULL); }, 'setting-button interest-show')
            : createButton('Show events', () => showOnMap(id), 'setting-button interest-show');
        const share = createButton('Share', () => {
            const current = Interests.get(id);
            begun = null; // someone has it now
            ShareLink.share({ url: Interests.linkTo(current), title: Interests.nameForOthers(current), say: text => say(text) });
        }, 'setting-button interest-share');
        const remove = createButton('Delete', () => {
            const name = Interests.nameOf(Interests.get(id)), undo = Interests.remove(id);
            dialog.close();
            ToastNotifier.showToast(`Deleted “${name}”`, 'info', 8000, { label: 'Undo', run: undo });
        });
        foot.append(count, main, share, ...(isGuest || id === Interests.PLACES ? [] : [remove])); // each place has its own cross
        return { foot, paint(isEmpty) {
            main.disabled = isEmpty;
            share.hidden = remove.hidden = isEmpty;
            paintCount(count, id);
        } };
    }

    /** What the page is called, also for a screen reader when it opens. */
    function setTitle(text, field = null) {
        dialog.setAttribute('aria-label', text);
        if (!field) title.textContent = text;
    }

    /**
     * The title as the field for the name. It is as wide and high as its text (`data-text`, see interests.css), so that
     * it looks like any title until it is pressed. A name that says just what is in it is none: it goes on changing.
     */
    function createNameField(id) {
        const box = create('span', 'interest-name'), field = create('textarea'), pencil = create('label', 'interest-pencil');
        const ownName = () => Interests.nameOf({ ...Interests.get(id), name: '' }), fit = () => { box.dataset.text = field.value || field.placeholder; };
        Object.assign(field, { id: 'interest-name', rows: 1, maxLength: 60, autocomplete: 'off', spellcheck: false, enterKeyHint: 'done' });
        field.setAttribute('aria-label', 'Name');
        pencil.htmlFor = field.id;
        pencil.title = 'Rename';
        pencil.innerHTML = PENCIL;
        field.addEventListener('input', () => {
            if (/\s{2}|[\n\t]/.test(field.value)) field.value = field.value.replace(/\s+/g, ' '); // pasted lines
            Interests.update(id, { name: field.value.trim() === ownName() ? '' : field.value });
            fit();
        });
        field.addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
            event.preventDefault();
            field.blur();
        });
        field.addEventListener('blur', () => paint());
        function paint() {
            const interest = Interests.get(id);
            if (!interest) return;
            field.placeholder = ownName();
            // Not while it is written in: an empty one would fill itself
            if (document.activeElement !== field) field.value = Interests.isEmpty(interest) ? interest.name : Interests.nameOf(interest);
            setTitle(Interests.nameOf(interest), field);
            fit();
        }
        box.append(field);
        title.replaceChildren(box, pencil);
        return { field, paint };
    }

    /** Its icon and color beside the title, and what the press on it unfolds at the top of the page. */
    function createLook(id, isGuest) {
        const look = isGuest ? InterestLook.createTile(false) : InterestLook.createEditor(id);
        title.before(look.tile);
        page.look = look;
        return isGuest ? { paint: () => look.paint(Interests.get(id)) } : look;
    }

    /** @param {boolean} isNew - It was begun just now */
    function drawInterest(id, isNew) {
        const isGuest = Interests.guests().some(interest => interest.id === id);
        const topics = isNew && Interests.isEmpty(Interests.get(id)) ? broadTopics() : [], starters = topics.length ? createStarters(id, topics) : null;
        const finder = isGuest ? null : createFinder(topics.length ? 'Or search topics, places, words' : 'Add a topic, a place, any words', interestSources);
        const groups = create('div', 'interest-groups'), more = create('section', 'interest-group'), suggestions = createList('interest-chips', 'Tags to add', []);
        more.append(create('h3', '', 'You may also like'), suggestions);
        more.hidden = true;
        const name = isGuest ? null : createNameField(id), foot = createFoot(id, isGuest), look = createLook(id, isGuest);

        let shown = null;
        page.paint = () => {
            const current = Interests.get(id), isEmpty = Interests.isEmpty(current);
            if (name) name.paint(); else setTitle(Interests.nameOf(current));
            look.paint();
            // With their icons, as places can load later
            const all = Interests.partsOf(current).map(part => ({ ...part, icon: /^(place|format)$/.test(part.kind) ? InterestLook.iconOfPart(part) : null }));
            const content = JSON.stringify(all);
            if (content === shown) return; // only its name or look changed
            shown = content;
            // Broad topics are lit where they are
            const parts = all.filter(part => !(part.state === 'selected' && topics.includes(part.value)));
            const filled = GROUPS.map(([heading, isIn]) => [heading, parts.filter(isIn)]).filter(([, group]) => group.length);
            groups.replaceChildren(...filled.map(([heading, group]) => {
                const section = create('section', 'interest-group');
                // Tags alone need no word for what they are
                if (filled.length > 1 || heading !== 'Tags') section.append(create('h3', '', heading));
                section.append(createList('interest-chips', heading, group.map(part => createChip({ key: `${part.kind}:${part.value}`, label: part.label,
                    kind: part.kind, tag: part.value, emoji: emojiOf(part.value), icon: part.icon }, isGuest ? null : () => removePart(part)))));
                return section;
            }));
            starters?.paint();
            foot.paint(isEmpty);
            if (!isGuest) paintSuggestions(suggestions, id, topics);
        };
        const intro = isGuest ? create('p', 'interest-note', 'This was shared with you. Keep it to have it here the next time, and to change it.') : '';
        // The suggestions come a moment later than the rest, so nothing is below them to be pushed from under a finger
        body.replaceChildren(...[look.section, intro, starters?.section, finder, groups, more].filter(Boolean));
        dialog.append(foot.foot);
        page.foot = foot.foot;
        page.name = name?.field;
        page.paint();
    }

    // ========================================
    // MY PLACES
    // ========================================

    /** The places with these ids as they are now: { place, locationKey, count, next }, the last for the event that is on next. */
    function lookUpPlaces(ids) {
        const { locationsByLatLng = {}, allEvents = [] } = getState(), now = new Date(), byKey = new Map(), byId = new Map();
        for (const [locationKey, place] of Object.entries(locationsByLatLng)) {
            if (!ids.has(place.id)) continue;
            byKey.set(locationKey, { place, locationKey, count: 0, next: null });
            byId.set(place.id, byKey.get(locationKey));
        }
        const startOf = event => Schedule.isMultiDay(event) ? Infinity : Schedule.next(event, now).start.getTime();
        for (const event of byKey.size ? allEvents : []) {
            const found = byKey.get(event.locationKey), coming = found && SavedView.upcoming(event, now);
            if (!coming) continue;
            found.count++;
            if (!found.next || startOf(coming) < startOf(found.next)) found.next = coming;
        }
        return byId;
    }

    /** "37 events · Next: Today, 6pm". */
    function wordsFor(found) {
        if (!found?.count) return DataLoader.missingParts() && DataLoader.missingParts() !== 'details' ? 'Not loaded yet' : 'No upcoming events';
        const when = EventTimes.words(found.next), isOn = when.isLive || Schedule.isMultiDay(found.next);
        // An hour alone is today's
        return `${found.count} ${found.count === 1 ? 'event' : 'events'} · ${isOn ? when.text : `Next: ${/^\d/.test(when.lead) ? 'Today, ' : ''}${when.lead}`}`;
    }

    /** A place with what is on there. Pressing it opens its card, the cross stops following it. */
    function createPlaceRow([id, name], found) {
        const item = create('li', 'place-row'), text = create('span', 'place-row-text'), remove = createButton('', () => {
            const beside = (item.nextElementSibling || item.previousElementSibling)?.dataset.place;
            Interests.update(Interests.PLACES, { places: Interests.get(Interests.PLACES).places.filter(([other]) => other !== id) });
            const next = body.querySelector(`[data-place="${beside}"] .place-row-remove`);
            if (next) next.focus({ preventScroll: true }); else restFocus();
        }, 'place-row-remove');
        item.dataset.place = id;
        const place = found?.place || { emoji: '📍' }, area = found && getAreaName(found.locationKey);
        text.append(create('b', '', name), create('small', '', [wordsFor(found), area && !name.includes(area) ? area : ''].filter(Boolean).join(' · ')));
        const open = create(found ? 'button' : 'span', 'place-row-open');
        open.append(IconManager.createElement(place, { className: 'place-row-icon' }), text);
        if (found) open.addEventListener('click', () => {
            dialog.close();
            const { lat, lng } = Utils.parseLocationKey(found.locationKey);
            MarkerController.flyToLocationAndOpenPopup(lat, lng, null);
        });
        remove.innerHTML = CROSS;
        remove.title = `Stop following ${name}`;
        remove.setAttribute('aria-label', remove.title);
        item.append(open, remove);
        return item;
    }

    function drawPlaces() {
        // What is added here goes on top, below the field: a phone's keyboard leaves room for one row
        const added = [], rank = ([id]) => (added.indexOf(id) + 1) || Infinity;
        const finder = createFinder('Add a place', () => [placeSource(6, (id, name) => { added.unshift(id); Interests.follow({ id, name }); })]);
        const list = createList('place-rows', 'Places you follow', []), foot = createFoot(Interests.PLACES, false), look = createLook(Interests.PLACES, false);
        let shown = null;
        page.paint = () => {
            look.paint();
            const { places } = Interests.get(Interests.PLACES), content = JSON.stringify(places);
            if (content === shown) return;
            shown = content;
            const found = lookUpPlaces(new Set(places.map(([id]) => id)));
            list.replaceChildren(...[...places].sort((a, b) => (rank(a) === rank(b) ? a[1].localeCompare(b[1]) : rank(a) - rank(b))).map(place => createPlaceRow(place, found.get(place[0]))));
            foot.paint(!places.length);
        };
        body.replaceChildren(look.section, create('p', 'interest-note', 'What’s on at these places comes first. To add one, search here or press Follow on its card.'), finder, list);
        dialog.append(foot.foot);
        page.foot = foot.foot;
        page.paint();
    }

    // ========================================
    // OF NO INTEREST
    // ========================================

    /** What an entry of no interest is called and looks like now. */
    function lookOf({ type, id, label }) {
        const data = getState();
        if (type === 'term') return { label: `“${label}”`, kind: 'tag' };
        if (type === 'tag') {
            const tag = Object.keys(data.tagEmojiMap || {}).find(name => DiscoveryRanking.normalize(name) === id);
            return { label: Utils.getTagDisplayName(tag || label), tag, emoji: data.tagEmojiMap?.[tag], kind: 'tag' };
        }
        const item = type === 'place' ? (data.rawLocations || []).find(place => DiscoveryRanking.placeKey(place) === id) : data.eventsById?.[id];
        const emoji = item?.emoji || (type === 'place' ? '📍' : '🎟️');
        return { label: item?.name || DiscoveryRanking.splitLabel(label)[0], title: label, emoji, icon: { icon_id: item?.icon_id, emoji }, kind: type };
    }

    function dislike(type, id, label) {
        if (type === 'place' && /^id:\d+$/.test(id)) Interests.unfollow(Number(id.slice('id:'.length)));
        return DiscoveryRanking.set(type, id, label, -1);
    }

    function dislikeSources(query, text) {
        const state = getState(), isNew = (type, id) => DiscoveryRanking.stance(type, id) !== -1, limit = Utils.isMobileLayout() ? 2 : 3;
        const read = (type, idOf, contextOf, hintOf) => item => {
            const id = idOf(item), name = item.name, context = contextOf(item);
            return isNew(type, id) && { key: `${type}:${id}`, label: name, context, hint: hintOf(context),
                add: () => dislike(type, id, [name, context].filter(Boolean).join(' — ')) };
        };
        return [
            { limit: limit + 1, items: state.allAvailableTags || [], read: tag => isNew('tag', tag) && { key: `tag:${tag}`, label: Utils.getTagDisplayName(tag),
                hint: Utils.tagFilterFacet(tag) === 'venue' ? 'Kind of venue' : 'Tag', add: () => dislike('tag', tag, tag) } },
            ...(isNew('term', query) ? [{ key: 'words', isWords: true, label: `“${text}”`, hint: 'Any event with these words', add: () => dislike('term', query, text) }] : []),
            { limit, items: state.rawLocations || [], read: read('place', DiscoveryRanking.placeKey, place => place.address, address => Utils.formatAddress(address) || 'Place') },
            { limit, items: state.allEvents || [], read: read('event', event => String(event.id), event => event.location, location => location || 'Event') }
        ];
    }

    function drawDisliked() {
        const chips = createList('interest-chips interest-disliked', 'Not interested', []);
        page.paint = () => {
            const disliked = DiscoveryRanking.entries().filter(({ stance }) => stance === -1);
            chips.replaceChildren(...disliked.map(entry => createChip({ key: `${entry.type}:${entry.id}`, ...lookOf(entry) }, () => DiscoveryRanking.remove(entry.type, entry.id))));
        };
        body.replaceChildren(create('p', 'interest-note', 'Events with these come last.'), createFinder('Add a tag, a place or any words', dislikeSources), chips);
        page.paint();
    }

    // ========================================
    // THE DIALOG
    // ========================================

    const contentOf = id => JSON.stringify(Interests.get(id));

    /** Takes down the page that is open. */
    function leavePage() {
        findVersion++; countVersion++;
        clearTimeout(timer);
        page.foot?.remove();
        page.look?.tile.remove();
        page = {};
        shownId = null;
        say('');
    }

    /** @param {string} id - An interest, or DISLIKED */
    function goTo(id, isNew = false) {
        leavePage();
        shownId = id;
        setTitle(id === DISLIKED ? 'Not interested' : id === Interests.PLACES ? 'My places' : 'New interest'); // or its name, see drawInterest
        if (id === DISLIKED) drawDisliked(); else if (id === Interests.PLACES) drawPlaces(); else drawInterest(id, isNew);
        body.scrollTop = 0;
    }

    /**
     * @param {string} id - An interest, 'new' for one that is begun now, or 'disliked'
     * @param {Object} [options]
     * @param {Object|null} [options.content] - What a new one begins with
     * @param {boolean} [options.isNaming] - Whether it is opened for its name
     */
    function open(id, { content = null, isNaming = false } = {}) {
        const isNew = id === 'new';
        if (isNew) id = Interests.add(content || {})?.id;
        if (isNew && !id) ToastNotifier.showToast(FULL, 'info', 4000);
        if (id !== DISLIKED && !Interests.get(id)) return;
        begun = isNew ? { id, content: contentOf(id) } : null;
        FilterList.close();
        ModalManager.show(dialog);
        goTo(id, isNew);
        // Not a field that nobody asked for: phones would bring up the keyboard
        if (isNaming) { page.name.focus(); page.name.select(); } else title.focus({ preventScroll: true });
    }

    /**
     * @param {function(): Object} provider - App.state
     * @param {function(string): string} areaName - location key -> neighborhood
     */
    function init(provider, areaName) {
        getState = provider;
        getAreaName = areaName;
        dialog = create('dialog', 'modal-content');
        dialog.id = 'interests-dialog';
        dialog.innerHTML = `<div class="modal-header"><h2 id="interests-title" tabindex="-1" autofocus></h2><button type="button" id="interests-close" class="modal-close-btn" aria-label="Close"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg></button></div>
            <div class="modal-body interests-body"></div>
            <p id="interests-status" role="status" hidden></p>`;
        document.body.append(dialog);
        title = dialog.querySelector('#interests-title');
        body = dialog.querySelector('.interests-body');
        status = dialog.querySelector('#interests-status');
        dialog.querySelector('#interests-close').addEventListener('click', () => dialog.close());
        dialog.addEventListener('close', () => {
            leavePage();
            // Closed as it was begun, from the filters
            if (begun && Interests.get(begun.id) && contentOf(begun.id) === begun.content) Interests.remove(begun.id);
            const [name] = Interests.dropEmpty();
            if (name) ToastNotifier.showToast(`“${name}” is gone: nothing was in it`, 'info', 4000);
        });
        // Escape closes what was found first, then the colors and icons
        dialog.addEventListener('cancel', event => { if (page.closeResults?.() || page.look?.close?.()) event.preventDefault(); });
        ModalManager.closeOnBackdropClick(dialog);

        document.querySelector('[data-open-disliked]')?.addEventListener('click', event => {
            event.currentTarget.closest('dialog')?.close();
            open(DISLIKED);
        });
        document.querySelector('[data-new-interest]')?.addEventListener('click', () => open('new'));
        const repaint = () => {
            if (!dialog.open || !page.paint) return;
            if (shownId !== DISLIKED && !Interests.get(shownId)) dialog.close(); // deleted in another tab
            else page.paint();
            if (!Interests.canPersist() || !DiscoveryRanking.canPersist()) say('Kept for this visit only: this browser does not let the page save anything.');
        };
        document.addEventListener('fomo:interests-changed', repaint);
        document.addEventListener('fomo:preferences-changed', repaint);
    }

    return { init, open, FULL };
})();
