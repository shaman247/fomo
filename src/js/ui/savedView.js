/**
 * The saved events, those with a star, take the place of what the dates and filters choose, on
 * the same map and in the same list (ListView), whenever they are. The filters and the search
 * are put away meanwhile and come back as they were.
 *
 * Two ways in: the star with the number of what is saved, in the row of what is one's own
 * (OwnRow), and the menu below the logo. The star, the button in the filters' place, the
 * other buttons of the row and the browser's Back lead out again.
 *
 * What is saved is kept by DiscoveryRanking; the star buttons are PreferenceUI's.
 *
 * @module SavedView
 */
const SavedView = (() => {
    const phone = window.matchMedia('(max-width: 768px)');
    const MAP_MS = 800; // as ViewportManager.fitToLocations, on the way in

    let app = null;                 // see init
    let button, exit, footer;
    let isOn = false;
    let before = null;              // how things were when it opened: { term, isListOpen, camera }
    const shown = new Map();        // the entries on screen: a cleared star can be set again until it closes
    let cleared = [];               // what the Clear button took out, for its Undo
    let view = null;                // what the entries are now, see collect
    const kept = new Map();         // elements of the list by id, with what they show

    const saved = () => DiscoveryRanking.entries().filter(({ type, stance }) => stance === 1 && type === 'event');
    const plural = (n, word) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;

    // ========================================
    // WHAT IS SAVED, AND WHEN IT IS
    // ========================================

    /** Whether every event is loaded, so one that is missing is really not listed. */
    function isEverythingLoaded() {
        return !app.getState().isInitialLoad && [null, 'details'].includes(DataLoader.missingParts());
    }

    /** The event with the dates that are not over yet, whatever dates are chosen; null when all are. */
    function upcoming(event, now) {
        const left = (event?.occurrences || []).filter(occurrence => !Utils.isOccurrenceOver(occurrence, now));
        return left.length ? { ...event, matching_occurrences: left } : null;
    }

    /**
     * Reads anew what the entries are. App calls this whenever it chooses events.
     * @returns {Event[]|null} the saved events that are not over; null while this is closed
     */
    function collect() {
        if (!isOn) return null;
        const now = new Date(), isLoaded = isEverythingLoaded(), { eventsById } = app.getState();
        for (const entry of saved()) shown.set(entry.id, entry);
        view = { events: [], over: [], waiting: 0 };
        for (const entry of shown.values()) {
            const event = eventsById[entry.id], next = upcoming(event, now);
            if (next) view.events.push(next);
            else if (!event && !isLoaded) view.waiting++;
            else if (PreferenceUI.isSaved(entry)) view.over.push({ entry, event });
        }
        return view.events;
    }

    const current = () => { if (!view) collect(); return view; };

    /** "5 events", for the button that opens the list; null while this is closed. */
    function countText() {
        if (!isOn) return null;
        const { events } = current();
        return events.length ? plural(events.length, 'event') : 'Nothing upcoming';
    }

    // ========================================
    // IN THE LIST
    // ========================================

    function create(tag, className, ...content) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        el.append(...content);
        return el;
    }

    /** An item of the list that ListView has no row for; the same element for as long as it shows the same. */
    function block(id, look, build) {
        if (kept.get(id)?.look !== look) {
            const el = create('div', '', build());
            el.setAttribute('role', 'listitem');
            el.firstElementChild.dataset.eventId = id;
            kept.set(id, { look, el });
        }
        return { id, el: kept.get(id).el };
    }

    const note = (id, text) => block(id, text, () => create('p', 'saved-note', text));

    function describeOver({ entry, event }) {
        if (!event) return DiscoveryRanking.splitLabel(entry.label);
        const place = app.getState().locationsByLatLng[event.locationKey];
        return [event.name, [EventTimes.words(event).text, Utils.formatPlain(Utils.getDisplayName(place) || event.location || '')].filter(Boolean).join(' · ')];
    }

    function clearOver() {
        cleared = view.over.map(({ entry }) => entry);
        for (const entry of cleared) { shown.delete(entry.id); DiscoveryRanking.remove(entry.type, entry.id); }
    }

    function undoClear() {
        const entries = cleared;
        cleared = [];
        for (const { type, id, label, stance } of entries) DiscoveryRanking.set(type, id, label, stance);
    }

    /**
     * What ListView shows: the events in parts by their time, then these parts.
     * @returns {{events: Event[], parts: Object[], footer: HTMLElement}|null}
     */
    function list() {
        if (!isOn) return null;
        const { events, over, waiting } = current(), parts = [];
        if (waiting) parts.push({ key: 'waiting', items: [note('waiting', `${plural(waiting, 'more event')} not loaded yet.`)] });
        if (over.length || cleared.length) {
            const lines = over.map(describeOver);
            parts.push({ key: 'gone', label: 'Over or no longer listed', tab: 'Over', count: over.length,
                action: over.length ? { label: 'Clear', run: clearOver } : { label: 'Undo', run: undoClear },
                items: [over.length ? block('gone', JSON.stringify(lines), () => create('ul', 'saved-over', ...lines.map(([name, details]) =>
                    create('li', '', create('b', '', name), details))))
                    : note('gone', `Cleared ${plural(cleared.length, 'event')}.`)] });
        }
        if (!events.length && !parts.length) {
            parts.push({ key: 'none', items: [note('none', 'Nothing saved yet. Press the star beside an event, and it will be here.')] });
        }
        return { events, parts, footer };
    }

    /** Said above the list. */
    function getNote() {
        return DiscoveryRanking.canPersist() ? null : { text: 'Kept for this visit only: this browser does not let the page save anything.' };
    }

    // ========================================
    // OPENING AND CLOSING
    // ========================================

    function camera() {
        const map = app.getState().map;
        return { center: map.getCenter(), zoom: map.getZoom(), bearing: map.getBearing(), pitch: map.getPitch() };
    }

    /** Moves the map. "Back" leads to where it arrives, not to where it set off. */
    function travel(move) {
        app.getState().map.once('moveend', () => { if (!HistoryManager.isRestoring()) HistoryManager.replace(); });
        move();
    }

    /** An entry for "Back". Closing a card has made one already. */
    const remember = hadCard => { if (hadCard) HistoryManager.replace(); else HistoryManager.push(); };

    function setOn(on) {
        isOn = on;
        document.documentElement.classList.toggle('saved-active', on);
        shown.clear(); kept.clear(); cleared = [];
        view = null;
        // Labels are kept by dates and filters, which stay the same
        MarkerController.invalidateLabels();
        paint();
    }

    /** Closes an open card. @returns {boolean} whether one was open, whose closing made a history entry */
    function closeCard() {
        const popup = MapManager.getCurrentPopup();
        if (popup) popup.remove();
        else if (Sheet.isDetailMode()) Sheet.closeDetail();
        else return false;
        return true;
    }

    function open() {
        if (isOn) { Sheet.open(); return; }
        // Whoever has a calendar turns it off below the list, also once nothing is saved
        if (!saved().length && !SavedCalendar.isOn()) {
            // The list has a star beside every event
            Sheet.open();
            ToastNotifier.showToast('Nothing saved yet. Press the star beside an event to save it.', 'info', 7000);
            return;
        }
        if (typeof Analytics !== 'undefined') Analytics.count('favorites_view');
        before = { term: app.getSearchTerm(), isListOpen: Sheet.isOpen() && !Sheet.isDetailMode(), camera: camera() };
        setOn(true);
        const hadCard = closeCard();
        app.setSearchTerm('');
        app.render();
        Sheet.open();
        remember(hadCard);
        const all = current().events.filter(({ locationKey }) => locationKey);
        if (all.length && !app.isOnMap(all)) travel(() => app.showOnMap(all));
        app.announce(`Saved: ${countText()}`);
    }

    /** Back to the dates and filters, the search, the list and the map as they were. */
    function close() {
        if (!isOn) return;
        const { term, isListOpen, camera: from } = before || {}, hadFocus = document.activeElement === exit;
        setOn(false);
        const hadCard = closeCard();
        if (!isListOpen) Sheet.dismissToMini();
        app.setSearchTerm(term || '');
        app.render();
        remember(hadCard);
        // Whoever moved the map or opened a card on the way stays there
        if (from) travel(() => app.getState().map.easeTo({ ...from, duration: MAP_MS }));
        if (hadFocus) (button.offsetParent ? button : document.getElementById('logo-container')).focus({ preventScroll: true });
    }

    /**
     * Something else was chosen for the map to show. The caller renders.
     * @param {Object} [options]
     * @param {boolean} [options.isBack] - To where the map was before, unless the visitor moved it since
     */
    function leave({ isBack = false } = {}) {
        if (!isOn) return;
        const from = isBack && before?.camera;
        setOn(false);
        if (from) travel(() => app.getState().map.easeTo({ ...from, duration: MAP_MS }));
    }

    /** For HistoryManager, which puts back the rest of the entry itself. @returns {boolean} whether this changes anything */
    function restore(on) {
        if (on === isOn) return false;
        const wasListOpen = before?.isListOpen;
        setOn(on);
        before = null;
        // The entries do not say whether the list was open on desktop
        if (!phone.matches) { if (on) Sheet.open(); else if (!wasListOpen) Sheet.close(); }
        return true;
    }

    // ========================================
    // THE BUTTON
    // ========================================

    /** Paints the number of what is saved and not over. App calls this when events were loaded or time has passed. */
    function paint() {
        if (!button) return;
        const now = new Date(), entries = saved(), isLoaded = isEverythingLoaded(), { eventsById = {} } = app.getState();
        const count = entries.filter(({ id }) => eventsById[id] ? upcoming(eventsById[id], now) : !isLoaded).length;
        button.hidden = !entries.length && !isOn;
        button.setAttribute('aria-pressed', String(isOn));
        button.setAttribute('aria-label', `Saved events, ${count}`);
        const number = button.querySelector('span'), text = count ? String(count) : '';
        if (number.textContent !== text) number.textContent = text;
    }

    /**
     * @param {Object} config
     * @param {Function} config.getState - () => App.state
     * @param {Function} config.getSearchTerm - () => the text in the search box
     * @param {Function} config.setSearchTerm - Puts a text there, without searching
     * @param {Function} config.render - Chooses the events anew and shows them
     * @param {Function} config.showOnMap - Moves the map to where these events are
     * @param {Function} config.isOnMap - Whether all of these events are in view
     * @param {Function} config.announce - Says something to screen readers
     */
    function init(config) {
        app = config;
        button = document.getElementById('saved-button');
        exit = document.getElementById('saved-close');
        footer = create('div', 'saved-footer', ...SavedCalendar.init());

        button.addEventListener('click', () => { if (isOn) close(); else open(); });
        exit.addEventListener('click', close);
        document.querySelectorAll('[data-open-saved]').forEach(el => el.addEventListener('click', open));
        document.addEventListener('fomo:preferences-changed', paint);
        // A search that an assistant sends takes over
        document.addEventListener('fomo:query-applied', () => { if (isOn) { leave(); app.render(); } });
        for (const type of ['movestart', 'popupopen']) {
            app.getState().map.on(type, e => { if (before && (type === 'popupopen' || e.originalEvent)) before.camera = null; });
        }
        paint();
    }

    return {
        init, open, close, leave, restore, collect, list, getNote, countText, paint, upcoming,
        isOpen: () => isOn,
        /** Whether some of what is saved has not been loaded. */
        isWaiting: () => isOn && current().waiting > 0,
        hasAny: () => saved().length > 0
    };
})();
