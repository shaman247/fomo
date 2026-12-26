/**
 * The star buttons, and the Favorites dialog: what was saved, when it is, and the
 * way there. Edits DiscoveryRanking's explicit profile, which never records
 * searches implicitly.
 */
const PreferenceUI = (() => {
    let getState = () => ({});
    let dialog, title, finder, typeInput, results, profileList, status, editor;
    let selectedEntry = null;
    let cancelDrag = () => {};
    let timer, waitTimer;
    let suggestionVersion = 0;
    let renderedLook = null;        // what the profile list shows, see renderProfile
    const unstarred = new Map();    // entries whose star was cleared in the dialog; kept until it closes
    let cleared = [];               // entries the Clear button removed, for its Undo
    const names = { event: 'Events', place: 'Places', tag: 'Tags', term: 'Searches' };
    const prompts = { event: 'Find an event to add', place: 'Find a place to add', tag: 'Find a tag to add', term: 'Type a search to save' };
    const LIST_FULL = 'Your Favorites list is full. Remove an entry to add another.';
    const NOT_LOADED = 'Not loaded yet';

    function button(text, action) {
        const el = document.createElement('button');
        el.type = 'button'; el.textContent = text;
        el.addEventListener('click', e => { e.stopPropagation(); action(); });
        return el;
    }

    function createControls(type, id, label) {
        const group = document.createElement('span');
        group.className = 'preference-controls';
        group.setAttribute('role', 'group');
        group.setAttribute('aria-label', `Your interest in ${label}`);
        for (const [stance, text] of [[1, 'Favorite'], [-1, 'Not interested']]) {
            const b = button(text, () => {
                if (DiscoveryRanking.stance(type, id) === stance) DiscoveryRanking.remove(type, id);
                else if (!DiscoveryRanking.set(type, id, label, stance)) announce(LIST_FULL);
            });
            b.dataset.preferenceType = type;
            b.dataset.preferenceId = id;
            b.dataset.stance = stance;
            b.setAttribute('aria-pressed', String(DiscoveryRanking.stance(type, id) === stance));
            group.appendChild(b);
        }
        return group;
    }

    function updateFavoriteButton(b) {
        const active = DiscoveryRanking.stance(b.dataset.preferenceType, b.dataset.preferenceId) === 1;
        b.textContent = active ? '★' : '☆';
        b.setAttribute('aria-pressed', String(active));
        const action = `${active ? 'Remove' : 'Add'} ${b.dataset.favoriteLabel} ${active ? 'from' : 'to'} Favorites`;
        b.setAttribute('aria-label', action); b.title = action;
    }

    function createFavoriteButton(type, id, label, beforeToggle = () => {}) {
        const b = button('', () => {
            beforeToggle();
            if (DiscoveryRanking.stance(type, id) === 1) DiscoveryRanking.remove(type, id);
            else if (!DiscoveryRanking.set(type, id, label, 1)) announce(LIST_FULL);
        });
        b.className = 'favorite-toggle';
        b.dataset.preferenceType = type; b.dataset.preferenceId = id;
        b.dataset.stance = '1'; b.dataset.favoriteLabel = label;
        updateFavoriteButton(b);
        return b;
    }

    function announce(text) {
        if (status) { status.textContent = text; status.hidden = !text; }
        // A star in a popup can fail too; the dialog's status line is not on screen then.
        if (text && dialog && !dialog.open && typeof ToastNotifier !== 'undefined') {
            ToastNotifier.showToast(text, 'info', 4000);
        }
    }

    function refreshControls() {
        document.querySelectorAll('[data-preference-type]').forEach(b => {
            if (b.classList.contains('favorite-toggle')) { updateFavoriteButton(b); return; }
            b.setAttribute('aria-pressed', String(DiscoveryRanking.stance(b.dataset.preferenceType,
                b.dataset.preferenceId) === Number(b.dataset.stance)));
        });
        profileList?.querySelectorAll('.saved-row').forEach(row => {
            const star = row.querySelector('.favorite-toggle');
            if (star) row.classList.toggle('is-unstarred', star.getAttribute('aria-pressed') !== 'true');
        });
    }

    const keyOf = entry => `${entry.type}:${entry.id}`;

    /** The control that stands for an entry in the list: its chip, row or, without either, star. */
    function controlFor(entry) {
        return entry && [...profileList.querySelectorAll('[data-interest-id]')].find(b =>
            b.dataset.interestId === entry.id && b.dataset.interestType === entry.type);
    }

    function focusEntry(entry) {
        (controlFor(entry) || title).focus();
    }

    function closeEditor(restoreFocus = false) {
        const previous = selectedEntry;
        selectedEntry = null;
        editor.hidden = true;
        profileList.querySelectorAll('[aria-expanded]').forEach(b => b.setAttribute('aria-expanded', 'false'));
        if (restoreFocus && previous) focusEntry(previous);
    }

    function editEntry(entry) {
        if (selectedEntry?.type === entry.type && selectedEntry.id === entry.id) {
            closeEditor(true); return;
        }
        closeEditor();
        selectedEntry = entry;
        editor.replaceChildren(); editor.hidden = false;
        const name = document.createElement('strong'); name.textContent = entry.label;
        const actions = document.createElement('div'); actions.className = 'interest-edit-actions';
        actions.append(button(entry.stance === 1 ? 'Move to Not interested' : 'Move to Favorites', () => {
            closeEditor();
            DiscoveryRanking.set(entry.type, entry.id, entry.label, -entry.stance);
            focusEntry(entry);
        }), button('Remove', () => {
            const item = controlFor(entry)?.closest('li');
            const beside = (item?.nextElementSibling || item?.previousElementSibling)?.querySelector('[data-interest-id]')?.dataset;
            closeEditor(); DiscoveryRanking.remove(entry.type, entry.id);
            focusEntry(beside && { type: beside.interestType, id: beside.interestId });
        }), button('Done', () => closeEditor(true)));
        editor.appendChild(name);
        if (entry.type === 'term') {
            const input = document.createElement('input');
            input.value = entry.label; input.maxLength = 200;
            input.setAttribute('aria-label', 'Edit saved search');
            const save = () => {
                if (!DiscoveryRanking.normalize(input.value)) { announce('Enter a search phrase.'); input.focus(); return; }
                closeEditor();
                DiscoveryRanking.renameTerm(entry.id, input.value);
                focusEntry({ type: 'term', id: DiscoveryRanking.normalize(input.value) });
            };
            input.addEventListener('keydown', e => {
                // Enter also confirms a word typed with a Japanese, Chinese or Korean keyboard.
                // Safari ends the composition before this event; only keyCode 229 tells it there.
                if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229) return;
                e.preventDefault(); save();
            });
            editor.append(input, button('Save search', save));
        }
        editor.appendChild(actions);
        const chip = controlFor(entry);
        chip?.setAttribute('aria-expanded', 'true');
        chip?.scrollIntoView({ block: 'nearest' }); // the editor took the bottom of the list
        editor.querySelector('input, button').focus();
    }

    function makeDraggable(chip, entry) {
        // A shortcut for the mouse. A finger or pen scrolls the list instead: tapping
        // the chip offers the same move, as it does to keyboard users.
        chip.addEventListener('dragstart', e => e.preventDefault()); // the icon is an image, which browsers drag themselves
        chip.addEventListener('pointerdown', down => {
            if (!down.isPrimary || down.button !== 0 || down.pointerType !== 'mouse') return;
            let dragging = false, ghost, target, frame;
            let x = down.clientX, y = down.clientY;
            const origin = chip.getBoundingClientRect();
            chip.setPointerCapture(down.pointerId);
            const highlight = () => {
                target?.classList.remove('is-drop-target');
                target = document.elementFromPoint(x, y)?.closest('.interest-stance');
                target?.classList.add('is-drop-target');
            };
            const scroll = () => {
                const r = profileList.getBoundingClientRect();
                if (x >= r.left && x <= r.right) {
                    if (y < r.top + 45) profileList.scrollTop -= 10;
                    else if (y > r.bottom - 45) profileList.scrollTop += 10;
                }
                highlight(); frame = requestAnimationFrame(scroll);
            };
            const move = e => {
                x = e.clientX; y = e.clientY;
                if (!dragging && Math.hypot(x - down.clientX, y - down.clientY) < 8) return;
                e.preventDefault();
                if (!dragging) {
                    dragging = true; closeEditor(); results.hidden = true;
                    chip.dataset.dragged = 'true'; chip.classList.add('is-dragging');
                    if (entry.stance === 1) profileList.classList.add('is-moving-favorite');
                    ghost = chip.cloneNode(true); ghost.classList.add('interest-drag-ghost');
                    ghost.removeAttribute('id'); ghost.setAttribute('aria-hidden', 'true'); ghost.tabIndex = -1;
                    ghost.style.width = `${origin.width}px`; dialog.appendChild(ghost);
                    frame = requestAnimationFrame(scroll);
                }
                const bounds = dialog.getBoundingClientRect();
                ghost.style.left = `${x - bounds.left - dialog.clientLeft - Math.min(40, origin.width / 2)}px`;
                ghost.style.top = `${y - bounds.top - dialog.clientTop - origin.height / 2}px`;
                highlight();
            };
            const finish = e => {
                cancelAnimationFrame(frame);
                target?.classList.remove('is-drop-target'); ghost?.remove(); chip.classList.remove('is-dragging');
                profileList.classList.remove('is-moving-favorite');
                chip.removeEventListener('pointermove', move);
                chip.removeEventListener('pointerup', finish);
                chip.removeEventListener('pointercancel', finish);
                chip.removeEventListener('lostpointercapture', finish);
                if (chip.hasPointerCapture(down.pointerId)) chip.releasePointerCapture(down.pointerId);
                cancelDrag = () => {};
                if (dragging && e?.type === 'pointerup' && target) {
                    DiscoveryRanking.set(entry.type, entry.id, entry.label, Number(target.dataset.stance));
                    focusEntry(entry);
                }
                // The click following pointerup must not open the chip editor.
                setTimeout(() => delete chip.dataset.dragged, 0);
            };
            cancelDrag = () => finish();
            chip.addEventListener('pointermove', move);
            chip.addEventListener('pointerup', finish);
            chip.addEventListener('pointercancel', finish);
            chip.addEventListener('lostpointercapture', finish);
        });
    }

    // ========================================
    // WHAT AN ENTRY IS NOW
    // ========================================

    /** Whether every event is loaded, so one that is missing is really not listed. */
    function isEverythingLoaded() {
        if (getState().isInitialLoad) return false;
        return [null, 'details'].includes(DataLoader.missingParts());
    }

    let placeIndex = {};
    /** The place an entry names and its key on the map, once it has listed events. */
    function findPlace(id) {
        const places = getState().locationsByLatLng || {};
        if (placeIndex.places !== places) {
            placeIndex = { places, byId: new Map(Object.entries(places).map(([locationKey, place]) =>
                [DiscoveryRanking.placeKey(place), { locationKey, place }])) };
        }
        return placeIndex.byId.get(id);
    }

    /** A stored label is "name — venue" or "name — address"; the name can hold a dash too. */
    function splitLabel(label) {
        const at = label.lastIndexOf(' — ');
        return at < 0 ? [label, ''] : [label.slice(0, at), label.slice(at + 3)];
    }

    function chipDisplay(entry) {
        const data = getState();
        if (entry.type === 'term') return { emoji: '🔎', label: entry.label };
        if (entry.type === 'tag') {
            const tag = Object.keys(data.tagEmojiMap || {}).find(name => DiscoveryRanking.normalize(name) === entry.id);
            return { emoji: data.tagEmojiMap?.[tag] || '🏷️', label: entry.label };
        }
        const item = entry.type === 'place' ? findPlace(entry.id)?.place : data.eventsById?.[entry.id];
        return { icon_id: item?.icon_id, emoji: item?.emoji || (entry.type === 'place' ? '📍' : '🎟️'),
            label: item?.name || splitLabel(entry.label)[0] };
    }

    function dateText(occurrence, now, isRun = Utils.isRun(occurrence)) {
        // Of a run that is on, only the end matters: "Through Feb 7"
        const isOn = isRun && occurrence.start <= now;
        const shown = isOn ? { ...occurrence, precision: { ...occurrence.precision, start: 'as_of' } } : occurrence;
        return Utils.buildEventDateTime({ occurrences: [shown] }).matchingText;
    }

    /** What a saved event's row says. `over` puts it with the events that are over or gone. */
    function describeEvent(entry, now, everythingLoaded) {
        const event = getState().eventsById?.[entry.id];
        if (!event) {
            const [name, venue] = splitLabel(entry.label);
            return { entry, name, details: [everythingLoaded ? '' : NOT_LOADED, venue], over: everythingLoaded, isWaiting: !everythingLoaded,
                icon: { emoji: '🎟️' }, order: [Infinity, 0, 0] };
        }
        const place = getState().locationsByLatLng?.[event.locationKey];
        const venue = Utils.formatPlain(Utils.getDisplayName(place) || event.location || '');
        const occurrences = event.occurrences || [];
        const left = occurrences.filter(occurrence => !Utils.isOccurrenceOver(occurrence, now));
        if (!left.length) {
            const last = occurrences.at(-1);
            return { entry, name: event.name, details: ['Over', last ? dateText(last, now) : '', venue], over: true,
                icon: event, order: [Infinity, 0, 0] };
        }
        // Like the event list: a dated session is more use than the run it belongs to
        const run = Schedule.isOpenDaily(event) ? Schedule.runOf(event, now) : null;
        const next = run || left.find(occurrence => !Utils.isRun(occurrence)) || left[0];
        const isRun = Boolean(run) || Utils.isRun(next);
        return { entry, name: event.name, details: [dateText(next, now, isRun), isRun ? '' : Schedule.howOften(event, now), venue], over: false, icon: event,
            locationKey: event.locationKey,
            // A run that is on counts as today, after the day's dated events, the first to end first
            order: [Math.max(Utils.dayIndexInZone(next.start), Utils.dayIndexInZone(now)), Number(isRun),
                (isRun ? next.end : next.start).getTime()] };
    }

    function describePlace(entry, everythingLoaded) {
        const { locationKey, place } = findPlace(entry.id) || {};
        const [name, address] = splitLabel(entry.label);
        if (!place) {
            return { entry, name, details: [everythingLoaded ? 'No upcoming events' : NOT_LOADED, address],
                isWaiting: !everythingLoaded, icon: { emoji: '📍' } };
        }
        return { entry, name: Utils.formatPlain(place.name), details: [place.address || ''], icon: place, locationKey };
    }

    // ========================================
    // SAVED EVENTS AND PLACES
    // ========================================

    /** Closes the dialog and opens a saved event or place on the map. */
    function openOnMap(entry) {
        // Looked up now: loading more dates can move a venue onto another key
        const event = entry.type === 'event' ? getState().eventsById?.[entry.id] : null;
        const locationKey = event ? event.locationKey : findPlace(entry.id)?.locationKey;
        const ll = Utils.parseLocationKey(locationKey);
        if (!ll) { renderProfile(); return; }
        if (typeof Analytics !== 'undefined') Analytics.count('favorite_open');
        const isInSheet = Sheet.isDetailMode() && Sheet.getCurrentLocationKey() === locationKey;
        dialog.close();
        MarkerController.flyToLocationAndOpenPopup(ll.lat, ll.lng, event ? event.id : null);
        // The sheet leaves a venue it already shows as it is, without the event asked for
        if (isInSheet) MarkerController.refreshOpenPopupContent();
        // The dialog gave focus back to the menu button: carry it on to what was asked for
        PopupContentBuilder.focusTitle(MapManager.getCurrentPopup()?.getElement() || document.querySelector('#sheet .sheet-detail'));
    }

    function buildRow(item) {
        const { entry, name, over } = item;
        const row = document.createElement('li');
        row.className = 'saved-row';
        const canOpen = Boolean(item.locationKey) && !over;
        const main = canOpen ? button('', () => openOnMap(entry)) : document.createElement('div');
        main.className = 'saved-main';
        main.appendChild(IconManager.createElement(item.icon, { className: 'saved-icon event-icon', onAccent: color => {
            if (canOpen && entry.type === 'event' && color) {
                const isLight = Utils.getCurrentTheme() === 'light';
                main.style.setProperty('--saved-accent', MapManager.toEventLabelColor(color, { lightness: isLight ? 48 : 76, chroma: 0.13 }));
            }
        } }));
        const details = item.details.filter(Boolean);
        const text = document.createElement('span'); text.className = 'saved-text';
        for (const [className, content] of [['saved-name', name], ['saved-details', details.join(' · ')]]) {
            if (!content) continue;
            const line = document.createElement('span');
            line.className = className; line.textContent = content;
            text.appendChild(line);
        }
        main.appendChild(text);
        row.appendChild(main);
        let control = main;
        if (canOpen) main.setAttribute('aria-label', [`Open ${name}`, ...details].join(', '));
        if (!over) {
            // The row stays until the dialog closes, so a slip can be undone where it happened
            const star = createFavoriteButton(entry.type, entry.id, entry.label, () => unstarred.set(keyOf(entry), entry));
            star.dataset.favoriteLabel = name;
            updateFavoriteButton(star);
            row.appendChild(star);
            if (!canOpen) control = star;
        }
        control.dataset.interestType = entry.type; control.dataset.interestId = entry.id;
        return row;
    }

    function clearOver(items) {
        cleared = items.map(item => item.entry);
        whileQuiet(() => cleared.forEach(entry => DiscoveryRanking.remove(entry.type, entry.id)));
        profileList.querySelector('.saved-over button')?.focus();
    }

    function undoClear() {
        const entries = cleared;
        cleared = [];
        whileQuiet(() => entries.forEach(entry => DiscoveryRanking.set(entry.type, entry.id, entry.label, entry.stance)));
        profileList.querySelector('.saved-over button')?.focus();
    }

    // ========================================
    // THE LISTS
    // ========================================

    function createSection(name, level = 'h3') {
        const section = document.createElement('section');
        const heading = document.createElement(level);
        heading.textContent = name;
        section.appendChild(heading);
        return section;
    }

    function createList(className, label, items) {
        const list = document.createElement('ul');
        list.className = className;
        list.setAttribute('role', 'list'); // Safari drops it from a list without bullets
        list.setAttribute('aria-label', label);
        list.append(...items);
        return list;
    }

    function createNote(text) {
        const note = document.createElement('p');
        note.className = 'interest-note'; note.textContent = text;
        return note;
    }

    function buildChip(entry) {
        const item = document.createElement('li');
        const chip = button('', () => { if (!chip.dataset.dragged) editEntry(entry); });
        const display = chipDisplay(entry);
        Utils.appendChipContent(chip, display.emoji, display.label, { tagIcon: entry.type === 'tag', iconRecord: display });
        if (entry.stance === 1) chip.style.setProperty('--chip-color', TagColorManager.getColorForEmoji(display.emoji));
        chip.className = 'tag-button interest-chip ' + (entry.stance === 1 ? 'state-selected' : 'state-unselected');
        chip.dataset.interestType = entry.type; chip.dataset.interestId = entry.id;
        chip.title = entry.label; chip.setAttribute('aria-expanded', 'false');
        chip.setAttribute('aria-controls', 'interest-editor');
        makeDraggable(chip, entry); item.appendChild(chip);
        return item;
    }

    function buildFavorites({ events, over, places, chips, isEmpty }) {
        const favorites = document.createElement('div');
        favorites.className = 'interest-stance'; favorites.dataset.stance = 1;
        if (isEmpty) {
            favorites.appendChild(createNote('Nothing saved yet. Press the star ☆ next to an event or a place to save it here, '
                + 'or use the box above to add places, tags and searches.'));
        } else {
            const section = createSection(names.event);
            section.appendChild(events.length ? createList('saved-list', names.event, events.map(buildRow))
                : createNote(over.length ? 'No upcoming events saved.' : 'No events saved yet. Press the star ☆ next to an event to save it here.'));
            favorites.appendChild(section);
        }
        if (places.length) {
            const section = createSection(names.place);
            section.appendChild(createList('saved-list', names.place, places.map(buildRow)));
            favorites.appendChild(section);
        }
        for (const type of ['tag', 'term']) {
            const entries = chips.filter(entry => entry.stance === 1 && entry.type === type);
            if (!entries.length) continue;
            const section = createSection(names[type]);
            section.appendChild(createList('interest-chips', names[type], entries.map(buildChip)));
            favorites.appendChild(section);
        }
        if (over.length || cleared.length) {
            const heading = 'Over or no longer listed';
            const section = createSection(heading);
            section.className = 'saved-over';
            if (over.length) {
                const clear = button('Clear', () => clearOver(over));
                clear.setAttribute('aria-label', `Clear events that are over or no longer listed (${over.length})`);
                section.append(clear, createList('saved-list', heading, over.map(buildRow)));
            } else {
                const note = createNote(cleared.length === 1 ? 'Cleared 1 event.' : `Cleared ${cleared.length} events.`);
                note.id = 'interests-cleared';
                const undo = button('Undo', undoClear);
                undo.setAttribute('aria-describedby', note.id);
                section.append(undo, note);
            }
            favorites.appendChild(section);
        }
        return favorites;
    }

    function buildNotInterested(chips) {
        const entries = chips.filter(entry => entry.stance === -1);
        const section = createSection('Not interested');
        section.className = 'interest-stance'; section.dataset.stance = -1;
        // Still in the page when empty: a chip can be dropped on it
        section.hidden = !entries.length;
        for (const [type, name] of Object.entries(names)) {
            const subset = entries.filter(entry => entry.type === type);
            if (!subset.length) continue;
            const group = createSection(name, 'h4'); group.className = 'interest-category';
            group.appendChild(createList('interest-chips', `Not interested: ${name}`, subset.map(buildChip)));
            section.appendChild(group);
        }
        return section;
    }

    /** Other dates load in the background: fill in the rows that wait for them as they arrive. */
    function waitForData() {
        waitTimer = setTimeout(() => { if (selectedEntry) waitForData(); else renderProfile(); }, 500);
    }

    /** Shows the profile as it is now. Rows that would look the same are left alone. */
    function renderProfile() {
        clearTimeout(waitTimer);
        const now = new Date();
        const everythingLoaded = isEverythingLoaded();
        const entries = DiscoveryRanking.entries();
        const saved = new Map([...unstarred].filter(([, entry]) => !DiscoveryRanking.stance(entry.type, entry.id)));
        for (const entry of entries) if (entry.stance === 1) saved.set(keyOf(entry), entry);
        const ofType = type => [...saved.values()].filter(entry => entry.type === type);
        const byName = (a, b) => a.name.localeCompare(b.name) || keyOf(a.entry).localeCompare(keyOf(b.entry));
        const events = ofType('event').map(entry => describeEvent(entry, now, everythingLoaded))
            .sort((a, b) => a.order.reduce((sum, value, i) => sum || (value === b.order[i] ? 0 : value - b.order[i]), 0) || byName(a, b));
        const view = {
            events: events.filter(item => !item.over),
            over: events.filter(item => item.over && DiscoveryRanking.stance('event', item.entry.id) === 1),
            places: ofType('place').map(entry => describePlace(entry, everythingLoaded)).sort(byName),
            chips: entries.filter(entry => entry.stance === -1 || entry.type === 'tag' || entry.type === 'term'),
            isEmpty: !saved.size
        };
        if (dialog.open && [...view.events, ...view.places].some(item => item.isWaiting)) waitForData();

        const look = JSON.stringify([view.isEmpty, cleared.length,
            [...view.events, ...view.places, ...view.over].map(item => [keyOf(item.entry), item.name, item.details, item.over, item.locationKey]),
            view.chips.map(entry => [keyOf(entry), entry.label, entry.stance, chipDisplay(entry)])]);
        if (look === renderedLook) return;
        renderedLook = look;
        cancelDrag(); closeEditor();
        const focused = profileList.contains(document.activeElement) ? document.activeElement : null;
        const { interestType, preferenceType, interestId, preferenceId } = focused?.dataset || {};
        const scrollTop = profileList.scrollTop;
        profileList.replaceChildren(buildFavorites(view), buildNotInterested(view.chips));
        refreshControls();
        profileList.scrollTop = scrollTop;
        if (!focused) return;
        const control = controlFor({ type: interestType ?? preferenceType, id: interestId ?? preferenceId });
        const isStar = focused.classList.contains('favorite-toggle');
        ((isStar && control?.closest('.saved-row')?.querySelector('.favorite-toggle')) || control || title).focus({ preventScroll: true });
    }

    /** Runs several profile changes as one: the dialog follows once, at the end. */
    let quiet = false;
    function whileQuiet(change) {
        quiet = true;
        change();
        quiet = false;
        onPreferencesChanged();
    }

    function onPreferencesChanged() {
        if (quiet) return;
        refreshControls();
        if (dialog.open) {
            renderProfile();
            if (!results.hidden && !finder.value.trim()) suggestions();
        }
        announce(DiscoveryRanking.canPersist() ? '' : 'Updated for this visit. Browser storage is unavailable.');
    }

    async function suggestions() {
        const version = ++suggestionVersion;
        const type = typeInput.value;
        const raw = finder.value.trim();
        const query = DiscoveryRanking.normalize(raw);
        const data = getState();
        const found = [];
        // Suggestions already showing stay until the next ones are ready
        if (query || type === 'term' || !results.classList.contains('is-model-suggestions')) {
            results.replaceChildren();
            results.hidden = !query;
        }
        results.classList.toggle('is-model-suggestions', !query);
        if (!query) {
            if (type === 'term' || typeof SimilarityModel === 'undefined') return;
            if (!await SimilarityModel.load() || version !== suggestionVersion) return;
            const values = type === 'event' ? data.allEvents || []
                : type === 'place' ? data.rawLocations || [] : data.allAvailableTags || [];
            found.push(...await SimilarityModel.suggest(type, values, Utils.isMobileLayout() ? 4 : 6));
            if (version !== suggestionVersion || !dialog.open) return;
            if (!found.length && results.contains(document.activeElement)) title.focus();
            results.replaceChildren();
            results.hidden = !found.length;
        }
        else if (type === 'term') found.push({ id: query, label: raw });
        else {
            const values = type === 'event' ? data.allEvents || []
                : type === 'place' ? data.rawLocations || [] : data.allAvailableTags || [];
            const seen = new Set();
            const exact = [], partial = [];
            const limit = Utils.isMobileLayout() ? 4 : 6;
            let sliceStart = performance.now();
            let scanned = 0;
            for (const item of values) {
                if (++scanned % 200 === 0 && performance.now() - sliceStart >= 8) {
                    await new Promise(resolve => setTimeout(resolve, 0));
                    if (version !== suggestionVersion) return;
                    sliceStart = performance.now();
                }
                const label = type === 'tag' ? item : item.name;
                const context = type === 'event' ? item.location : type === 'place' ? item.address : '';
                if (!DiscoveryRanking.normalize(`${label} ${context || ''}`).includes(query)) continue;
                const id = type === 'event' ? String(item.id)
                    : type === 'place' ? DiscoveryRanking.placeKey(item) : DiscoveryRanking.normalize(item);
                if (seen.has(id)) continue;
                seen.add(id);
                const bucket = DiscoveryRanking.normalize(label) === query ? exact : partial;
                if (bucket.length < limit) bucket.push({ id, label, context });
            }
            found.push(...(exact.length ? exact : partial).slice(0, limit));
        }
        if (!found.length && query) {
            const row = document.createElement('li');
            row.textContent = 'No matches in loaded events. Try another name or save it as a search term.';
            results.appendChild(row);
        }
        if (!query && found.length) {
            const heading = document.createElement('li');
            heading.className = 'interest-suggestions-label';
            heading.textContent = 'Suggested favorites';
            results.appendChild(heading);
        }
        found.forEach(item => {
            const row = document.createElement('li');
            const savedLabel = item.context ? `${item.label} — ${item.context}` : item.label;
            const title = query ? document.createElement('span') : button('', () => {
                results.focus(); // the button goes away
                if (!DiscoveryRanking.set(type, item.id, savedLabel, 1)) announce(LIST_FULL);
            });
            if (query) title.textContent = item.label;
            else {
                title.className = 'tag-button interest-suggestion-chip';
                Utils.appendChipContent(title, type === 'tag' ? data.tagEmojiMap?.[item.label] || '🏷️'
                    : item.emoji || (type === 'place' ? '📍' : '🎟️'), item.label, { tagIcon: type === 'tag' });
                title.setAttribute('aria-label', `Add ${item.label} to Favorites`);
                title.title = savedLabel;
            }
            if (query && item.context) { const context = document.createElement('small'); context.textContent = item.context; title.appendChild(context); }
            row.appendChild(title);
            if (query) row.appendChild(createControls(type, item.id, savedLabel));
            results.appendChild(row);
        });
    }

    // ========================================
    // THE DIALOG
    // ========================================

    function showPrompt() {
        finder.placeholder = prompts[typeInput.value];
        finder.setAttribute('aria-label', prompts[typeInput.value]);
    }

    function open() {
        finder.value = '';
        results.replaceChildren(); results.hidden = true;
        if (!dialog.open) dialog.showModal();
        dialog.querySelector('#interests-close').focus();
        renderProfile(); announce('');
        profileList.scrollTop = 0;
        if (!DiscoveryRanking.entries().some(entry => entry.stance === 1)) suggestions();
    }

    function init(provider) {
        getState = provider;
        dialog = document.createElement('dialog');
        dialog.className = 'modal-content';
        dialog.id = 'interests-dialog'; dialog.setAttribute('aria-labelledby', 'interests-title');
        dialog.innerHTML = `<div class="modal-header"><h2 id="interests-title" tabindex="-1">⭐ Favorites</h2><button type="button" id="interests-close" class="modal-close-btn" aria-label="Close Favorites">×</button></div>
            <div class="modal-body interests-body"><div class="interests-search-area"><div class="interests-finder"><select id="interest-type" aria-label="Type of favorite to add"><option value="place">Place</option><option value="tag">Tag</option><option value="event">Event</option><option value="term">Search</option></select>
            <input id="interest-finder" type="search" maxlength="200" autocomplete="off" aria-controls="interest-suggestions"></div>
            <ul id="interest-suggestions" role="list" aria-label="Favorites to add" tabindex="-1" hidden></ul></div>
            <div id="interests-entries"></div>
            <div id="interest-editor" role="region" aria-label="Edit favorite" hidden></div>
            <p id="interests-status" role="status" hidden></p></div>`;
        document.body.appendChild(dialog);
        title = dialog.querySelector('#interests-title');
        finder = dialog.querySelector('#interest-finder');
        typeInput = dialog.querySelector('#interest-type');
        results = dialog.querySelector('#interest-suggestions');
        profileList = dialog.querySelector('#interests-entries');
        status = dialog.querySelector('#interests-status');
        editor = dialog.querySelector('#interest-editor');
        showPrompt();
        dialog.addEventListener('close', () => {
            suggestionVersion++; clearTimeout(waitTimer);
            cancelDrag(); closeEditor();
            unstarred.clear(); cleared = []; renderedLook = null;
        });
        dialog.addEventListener('cancel', e => {
            const isCoveringList = !results.hidden && finder.value.trim();
            if (!editor.hidden || isCoveringList) {
                e.preventDefault(); closeEditor(true); results.hidden = true;
            }
        });
        dialog.addEventListener('click', e => {
            if (!e.target.closest('.interests-search-area')) results.hidden = true;
        });
        dialog.querySelector('.interests-search-area').addEventListener('focusout', e => {
            // Results lie over the list: they must not hide what the keyboard moves on to
            if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) results.hidden = true;
        });
        dialog.querySelector('#interests-close').addEventListener('click', () => dialog.close());
        ModalManager.closeOnBackdropClick(dialog);
        finder.addEventListener('input', () => {
            clearTimeout(timer);
            suggestionVersion++;
            // Stale suggestions must not remain clickable for the new query.
            results.replaceChildren();
            timer = setTimeout(suggestions, 120);
        });
        typeInput.addEventListener('change', () => { showPrompt(); suggestions(); });
        finder.addEventListener('focus', suggestions);
        document.querySelectorAll('[data-open-interests]').forEach(b => b.addEventListener('click', open));
        document.addEventListener('fomo:preferences-changed', onPreferencesChanged);
    }
    return { init, open, createControls, createFavoriteButton: (type, id, label) => createFavoriteButton(type, id, label) };
})();
