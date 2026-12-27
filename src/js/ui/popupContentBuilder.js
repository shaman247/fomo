/**
 * PopupContentBuilder Module
 *
 * Builds what a marker opens, on desktop in a popup and on phones in the sheet: the card
 * of the event the marker shows. On a block in the color of its format stand the time and
 * the name; below it what the event is, then the venue and how to get there, then what else
 * is on there. Pressing one of those turns the card to it. A venue where nothing matches
 * the dates and filters has a card of its own.
 *
 * @module PopupContentBuilder
 */
const PopupContentBuilder = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    // Events at the venue listed before "Show all"
    const LISTED_EVENTS = 4;
    const SHOWN_LINES = 4; // of a long description, as in popups.css

    // Names longer than this are set smaller, and smaller still
    const LONG_NAME = 28, LONGER_NAME = 60;

    // Section display order: Events first, Ongoing second, custom alphabetical
    const SECTION_ORDER = { 'Events': 0, 'Ongoing': 1 };

    const icon = shapes => `<svg xmlns="http://www.w3.org/2000/svg" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${shapes}</svg>`;
    const LINK_ICON = icon('<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path><polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line>');
    const SHARE_ICON = icon('<path d="M4 12v7a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-7"></path><polyline points="16 6 12 2 8 6"></polyline><line x1="12" y1="2" x2="12" y2="15"></line>');
    const CALENDAR_ICON = icon('<rect x="3" y="4" width="18" height="18" rx="2"></rect><line x1="16" y1="2" x2="16" y2="6"></line><line x1="8" y1="2" x2="8" y2="6"></line><line x1="3" y1="10" x2="21" y2="10"></line>');
    const DIRECTIONS_ICON = icon('<polyline points="15 14 20 9 15 4"></polyline><path d="M4 20v-7a4 4 0 0 1 4-4h12"></path>');

    // Sites that hold pages of unrelated events and venues: another link says more
    // about where it goes.
    const SHARED_SITES = ['instagram.com', 'facebook.com', 'tiktok.com', 'x.com', 'twitter.com', 'google.com'];

    // Space between a menu and its button, and between a menu and the screen's edge
    const MENU_GAP = 6, MENU_MARGIN = 8;

    // ========================================
    // STATE
    // ========================================

    const state = {
        createInteractiveTagButton: null,
        getFound: () => undefined,
        hierarchyTagsSet: new Set(),
        tagEmojiMap: {},
        tagIconMap: {},
        getDebugMode: () => false,
        // The open card's time and how to write it anew: see refreshTimes
        time: null
    };

    function create(tag, className, ...content) {
        const el = document.createElement(tag);
        if (className) el.className = className;
        el.append(...content);
        return el;
    }

    function createButton(className, text, onClick) {
        const button = create('button', className, text);
        button.type = 'button';
        button.addEventListener('click', onClick);
        return button;
    }

    // ========================================
    // TAG HELPERS
    // ========================================

    /**
     * Creates a display-only keyword tag span (non-clickable)
     */
    function createKeywordTagSpan(tag) {
        const span = document.createElement('span');
        span.className = 'tag-keyword';
        Utils.appendChipContent(span, state.tagEmojiMap[tag], tag);
        return span;
    }

    function syncFormatChip(chip) {
        const sole = FormatSelector.isSoleSelection(chip.dataset.format);
        chip.classList.toggle('state-selected', sole);
        chip.classList.toggle('state-unselected', !sole);
    }

    /**
     * Creates the event's format chip. Formats are FormatSelector's filter, not
     * tags: a click filters to just this format, a second click shows all again.
     */
    function createFormatChip(format) {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'tag-button event-format-chip';
        chip.dataset.format = format;
        chip.dataset.kind = 'format';
        syncFormatChip(chip);
        // Most formats are not curated tags, so the icon comes from the icon map
        // rather than tagEmojiMap.
        const iconRecord = { icon_id: state.tagIconMap[format], emoji: state.tagEmojiMap[format] };
        if (iconRecord.icon_id || iconRecord.emoji) {
            chip.appendChild(IconManager.createElement(iconRecord, { className: 'chip-emoji event-icon' }));
        }
        chip.append(FormatSelector.displayName(format));
        chip.addEventListener('click', () => FormatSelector.toggleSole(format));
        return chip;
    }

    /** Re-applies selection state to rendered format chips after the format filter changes. */
    function syncFormatChips() {
        document.querySelectorAll('.event-format-chip').forEach(syncFormatChip);
    }

    /**
     * Creates the appropriate element for a tag: interactive button for curated tags,
     * display-only span for keyword tags
     */
    function createTagElement(tag) {
        const isCurated = state.hierarchyTagsSet.size === 0 || state.hierarchyTagsSet.has(tag);
        if (isCurated && state.createInteractiveTagButton) {
            return state.createInteractiveTagButton(tag);
        }
        return createKeywordTagSpan(tag);
    }

    /**
     * An event's format, then its tags; or a venue's tags. Null without any. Only curated
     * tags (from the tag hierarchy), not keywords, unless in debug mode.
     * @param {{tags: string[], words: string[], paperOf?: function(string): string}} [found] - What it has of the interests that are on. That comes first, in
     *   the color of the pressed button of the row
     */
    function createTags(tags, format = null, found = { tags: [], words: [] }) {
        const wantedFor = tag => found.tags.find(wanted => wanted === tag || Utils.isTagBelow(tag, wanted)), isWanted = tag => wantedFor(tag) !== undefined;
        const shown = (tags || []).filter(tag => tag !== format // the format's own chip says it
            && (!state.hierarchyTagsSet.size || state.getDebugMode() || state.hierarchyTagsSet.has(tag)));
        // The card has only the narrowest tags, and what was wanted can be above them
        const wanted = [...found.tags.filter(tag => !shown.some(other => other === tag || Utils.isTagBelow(other, tag))), ...shown.filter(isWanted)];
        const mark = (chip, wanted) => {
            chip.dataset.wanted = '';
            const paper = found.paperOf?.(wanted);
            if (paper) chip.style.setProperty('--own', paper);
            return chip;
        };
        const chips = [format && createFormatChip(format), ...wanted.map(tag => mark(createTagElement(tag), wantedFor(tag))),
            ...found.words.map(words => mark(create('span', 'tag-button', words), words)), ...shown.filter(tag => !isWanted(tag)).map(createTagElement)].filter(Boolean);
        return chips.length ? create('div', 'tag-tags-container popup-tags-container', ...chips) : null;
    }

    // ========================================
    // LINKS
    // ========================================

    /** The first http(s) URL of each site: Map of site -> URL. */
    function urlsBySite(urls) {
        const bySite = new Map();
        for (const url of urls || []) {
            if (!Utils.isValidUrl(url)) continue;
            try {
                const site = new URL(url).hostname.replace(/^www\./, '');
                if (!bySite.has(site)) bySite.set(site, url);
            } catch {
                // Not a URL after all
            }
        }
        return bySite;
    }

    // Locations can link to a directory page and the venue's own site, etc.
    // The export lists website_urls only when there is more than one.
    const venueSites = venue => urlsBySite(venue?.website_urls || [venue?.website_url]);

    /** Whether two sites belong together: venue.org and tickets.venue.org do. */
    const isSameSite = (a, b) => a === b || a.endsWith(`.${b}`) || b.endsWith(`.${a}`);

    /**
     * An event's links, one per site: the venue's own site first, sites that hold
     * everyone's pages last, the rest in the order the export gives them.
     * @returns {Array<[string, string]>} [site, URL]
     */
    function eventLinks(event, venue) {
        const isShared = site => SHARED_SITES.some(shared => isSameSite(site, shared));
        const own = [...venueSites(venue).keys()].filter(site => !isShared(site));
        const rank = ([site]) => own.some(ownSite => isSameSite(site, ownSite)) ? 0 : isShared(site) ? 2 : 1;
        // Some sources list their flyer too. It is no page to visit, unless there is no other
        const pages = (event.urls || []).filter(url => !/\.(?:jpe?g|png|gif|webp|avif|svg)(?:[?#]|$)/i.test(url));
        return [...urlsBySite(pages.length ? pages : event.urls)].sort((a, b) => rank(a) - rank(b));
    }

    /** A link to another site, which opens beside the map. */
    function createExternalLink({ href, className, text, name, icon }) {
        const link = document.createElement('a');
        link.className = className;
        link.href = href;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        link.title = `${name} (opens in new tab)`;
        link.setAttribute('aria-label', link.title);
        link.innerHTML = `${icon}<span>${Utils.escapeHtml(text)}</span>`;
        return link;
    }

    // ========================================
    // DIRECTIONS
    // ========================================

    /**
     * Whether a place is known only by its area ("Old Town"): it has a pushpin, and its
     * name is not a street address or corner.
     */
    const isArea = venue => (venue.emoji || '').includes('\u{1F4CD}') && !/[\d&]/.test(venue.name);

    /** Whether directions lead to the venue. */
    const hasDirections = venue => Boolean(venue.address) && !isArea(venue);

    /** Venue and address on one line, without saying "Central Park" twice. */
    function placeLine(venue) {
        const name = Utils.formatPlain(venue.name || ''), address = Utils.formatAddress(venue.address);
        if (!name || address.toLowerCase().startsWith(name.toLowerCase())) return address;
        return address ? `${name}, ${address}` : name;
    }

    /** Apple Maps on iPhones and iPads, which always have it, and Google Maps elsewhere. */
    function directionsUrl(venue) {
        const place = encodeURIComponent(placeLine(venue));
        // An iPad calls itself a Mac, but a Mac has no touch screen
        const isAppleTouch = /iPhone|iPad|iPod/.test(navigator.userAgent)
            || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
        return isAppleTouch ? `https://maps.apple.com/?daddr=${place}`
            : `https://www.google.com/maps/dir/?api=1&destination=${place}`;
    }

    function createDirectionsLink(venue) {
        return createExternalLink({
            href: directionsUrl(venue), className: 'popup-directions-link', icon: DIRECTIONS_ICON,
            text: Utils.formatAddress(venue.address), name: `Directions to ${placeLine(venue)}`
        });
    }

    // ========================================
    // INFO PANEL
    // ========================================

    /** What is known about a venue, or null. */
    function createInfoPanel(locationInfo, displayTags = []) {
        const panel = document.createElement('div');
        panel.className = 'popup-info-panel';

        if (locationInfo.description) {
            const descP = document.createElement('p');
            descP.className = 'popup-info-description';
            descP.textContent = locationInfo.description;
            panel.appendChild(descP);
        }

        const links = Array.from(venueSites(locationInfo), ([site, href]) => createExternalLink({
            href, className: 'popup-venue-link popup-action', icon: LINK_ICON, text: site, name: `Venue page on ${site}`
        }));
        if (links.length > 0) {
            const linksDiv = document.createElement('div');
            linksDiv.className = 'popup-info-links popup-actions';
            linksDiv.append(...links);
            panel.appendChild(linksDiv);
        }

        // Otherwise it is there already, as a link
        if (locationInfo.address && !hasDirections(locationInfo)) {
            const addressP = document.createElement('p');
            addressP.className = 'popup-info-address';
            addressP.textContent = Utils.formatAddress(locationInfo.address);
            panel.appendChild(addressP);
        }

        const tags = createTags(displayTags);
        if (tags) panel.appendChild(tags);
        return panel.childElementCount ? panel : null;
    }

    // ========================================
    // ACTIONS
    // ========================================

    /** What to do with the event: its page, "Add to calendar", "Share", then its other links. */
    function createEventActions(event, venue) {
        const row = document.createElement('div');
        row.className = 'popup-actions';
        const urls = eventLinks(event, venue);
        const [main, ...others] = urls.map(([site, href]) => createExternalLink({
            href, className: 'popup-external-link popup-action', icon: LINK_ICON, text: site, name: `Event page on ${site}`
        }));
        if (main) {
            main.classList.add('popup-action-main');
            row.appendChild(main);
        }
        row.append(...createCalendarMenu(event, venue, urls[0]?.[1]), createShareButton(event), ...others);
        return row;
    }

    function createActionButton(className, icon, text) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = `${className} popup-action`;
        button.innerHTML = `${icon}<span>${text}</span>`;
        return button;
    }

    /** The address of this event's own page. */
    function eventUrl(event) {
        return URLParams.generateEventUrl(event);
    }

    /** Share button that hands out the address of this event's own page. */
    function createShareButton(event) {
        const button = createActionButton('popup-share-link', SHARE_ICON, 'Share');
        button.title = 'Share this event';
        button.setAttribute('aria-label', 'Share this event');
        button.addEventListener('click', () => {
            ShareLink.share({ url: eventUrl(event), title: event.name || document.title });
        });
        return button;
    }

    // ========================================
    // CALENDAR MENU
    // ========================================

    let menuCount = 0; // makes menu ids unique
    let calendarFileUrl = null; // the last menu's file, kept until the next one

    /**
     * "Add to calendar" button and its menu, or nothing when every date is over.
     * The menu is filled when it opens: by then another date can be the next one,
     * and the description may have loaded.
     */
    function createCalendarMenu(event, venue, site) {
        if (!CalendarLinks.nextOccurrence(event)) return [];
        // The short name leaves room for "Share" in the same line on a phone
        const button = createActionButton('popup-calendar-button', CALENDAR_ICON, Utils.isMobileLayout() ? 'Calendar' : 'Add to calendar');
        button.setAttribute('aria-label', 'Add to calendar');
        const menu = document.createElement('div');
        menu.className = 'popup-calendar-menu';
        menu.id = `popup-calendar-${++menuCount}`;
        menu.setAttribute('popover', 'auto');
        menu.setAttribute('role', 'dialog');
        menu.setAttribute('aria-label', 'Add to calendar');
        button.setAttribute('popovertarget', menu.id);
        button.setAttribute('aria-controls', menu.id);
        button.setAttribute('aria-expanded', 'false');

        // The button toggles the menu, with and without the Popover API. A menu
        // whose popup was closed or rebuilt is gone without a `beforetoggle`.
        const isOpen = () => menu.isConnected && PopoverSupport.isOpen(menu);
        const close = () => {
            if (isOpen()) button.click();
            else listen(false);
        };
        const onKeydown = (e) => {
            if (!isOpen()) { listen(false); return; }
            if (e.key !== 'Escape') return;
            // Only the menu closes, not the popup or sheet it is in
            e.preventDefault();
            e.stopPropagation();
            const hadFocus = menu.contains(document.activeElement);
            close();
            if (hadFocus) button.focus({ preventScroll: true });
        };
        const listen = (on) => {
            const update = on ? 'addEventListener' : 'removeEventListener';
            window[update]('keydown', onKeydown, true);
            if (PopoverSupport.supported) {
                // The menu does not move with the text behind it
                window[update]('scroll', close, true);
                window[update]('resize', close);
            }
        };
        menu.addEventListener('beforetoggle', (e) => {
            const isOpening = e.newState === 'open';
            button.setAttribute('aria-expanded', String(isOpening));
            if (isOpening) {
                fillCalendarMenu(menu, event, venue, site);
                if (PopoverSupport.supported) placeMenu(menu, button);
            }
            listen(isOpening);
        });
        menu.addEventListener('click', (e) => {
            if (e.target.closest('.popup-calendar-option')) close();
        });
        return [button, menu];
    }

    /**
     * Where a calendar entry says to go. An online event is on the map at its
     * organizer's venue: that gets no address, unless people can also come.
     */
    function calendarPlace(event, venue) {
        const isOnline = event.tags?.includes('Virtual') && !/\bin[- ]person|\bhybrid/i.test(`${event.name} ${event.description || ''}`);
        if (isOnline) return 'Online';
        return venue ? placeLine(venue) : event.location;
    }

    function fillCalendarMenu(menu, event, venue, site) {
        const entry = CalendarLinks.entry(event, {
            place: calendarPlace(event, venue), site, url: eventUrl(event)
        });
        const date = document.createElement('div');
        date.className = 'popup-calendar-date';
        // The last date can end while the popup is open
        date.textContent = entry ? `Adds ${entry.when}` : 'This event is over';
        menu.replaceChildren(date);
        if (!entry) return;

        menu.appendChild(createExternalLink({
            href: CalendarLinks.googleUrl(entry), className: 'popup-calendar-option', icon: '',
            text: 'Google Calendar', name: 'Google Calendar'
        }));
        if (!CalendarLinks.canSaveFiles()) return;
        const file = document.createElement('a');
        file.className = 'popup-calendar-option';
        // A blob, not a data: URL, which iOS ignores
        if (calendarFileUrl) URL.revokeObjectURL(calendarFileUrl);
        calendarFileUrl = URL.createObjectURL(new Blob([CalendarLinks.ics(entry)], { type: 'text/calendar;charset=utf-8' }));
        file.href = calendarFileUrl;
        file.download = CalendarLinks.fileName(entry);
        file.title = 'Downloads a calendar file (.ics)';
        file.textContent = 'Apple / Outlook';
        menu.appendChild(file);
    }

    /** Puts a menu below its button, or above it where there is more room, inside the screen. */
    function placeMenu(menu, button) {
        const { left, top, bottom } = button.getBoundingClientRect();
        menu.style.display = 'block'; // a closed popover has no size
        const { offsetWidth: width, offsetHeight: height } = menu;
        menu.style.display = '';
        const below = bottom + MENU_GAP;
        const fitsBelow = below + height <= window.innerHeight - MENU_MARGIN;
        menu.style.top = `${fitsBelow ? below : Math.max(MENU_MARGIN, top - MENU_GAP - height)}px`;
        menu.style.left = `${Math.max(MENU_MARGIN, Math.min(left, window.innerWidth - width - MENU_MARGIN))}px`;
    }

    // ========================================
    // ORDER
    // ========================================

    /**
     * Comparator for section names: "Events" first, then "Ongoing",
     * then any custom section alphabetically.
     */
    function compareSections(a, b) {
        const orderA = SECTION_ORDER[a] ?? 2;
        const orderB = SECTION_ORDER[b] ?? 2;
        return orderA !== orderB ? orderA - orderB : a.localeCompare(b);
    }

    /**
     * Sorts events at a single location in the order the card and the marker
     * show them: tag-matching events first, then by number of matching
     * selected tags, then by date proximity to the reference date. A forced
     * event (typically from a search hit) is pinned to the top, else the lead
     * event (the one the marker shows) for as long as it passes the tag filters.
     *
     * @returns {{ sortedEvents: Array, forcedEvent: Object|null }} Each item
     *   in sortedEvents is { event, isMatchingTags, selectedTagMatchCount,
     *   startTime, distanceFromReference }.
     */
    function sortEventsForLocation(eventsAtLocation, ctx) {
        const { activeFilters, filterFunctions, selectedStartDate = null, forceDisplayEventId = null, leadEventId = null } = ctx;

        // Tag-state Sets can be expensive to derive when called per-location in a
        // tight loop (e.g. MarkerController's label computation). Callers may
        // precompute and pass them in via ctx.tagSets.
        const { selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups } =
            ctx.tagSets || Utils.partitionTagStates(activeFilters.tagStates);
        const hasActiveTagFilters = selectedTagsSet.size > 0;

        const forcedEvent = forceDisplayEventId
            ? (eventsAtLocation.find(e => e.id === forceDisplayEventId) || null)
            : null;

        const referenceDate = selectedStartDate
            ? selectedStartDate.getTime()
            : (activeFilters.sliderStartDate ? activeFilters.sliderStartDate.getTime() : 0);

        const sortedEvents = eventsAtLocation.map(event => {
            const locInfo = event.locationKey ? filterFunctions.getLocationInfo(event.locationKey) : null;
            const combinedTags = event.tags || [];
            const locationTags = locInfo?.tags || [];
            // Organizers participate as pseudo-tags, so a selected/required/
            // forbidden organizer must count toward this event's match — otherwise
            // organizer-selected events wouldn't auto-expand or sort to the top.
            // A merged event can have several organizers.
            const orgTags = Utils.organizerTagsForEvent(event);

            // selectedTagsSet here also contains required tags (it feeds
            // selectedTagMatchCount below); the predicate's selected tier uses
            // selectedGroups, which exclude them, so the boolean is unaffected.
            const isMatchingTags = Utils.matchesTagSets(
                combinedTags, locationTags, orgTags,
                selectedTagsSet, requiredTagsSet, forbiddenTagsSet, selectedGroups
            );

            let selectedTagMatchCount = 0;
            if (hasActiveTagFilters && isMatchingTags) {
                for (const tag of combinedTags) if (selectedTagsSet.has(tag)) selectedTagMatchCount++;
                for (const tag of locationTags) if (selectedTagsSet.has(tag)) selectedTagMatchCount++;
                for (const tag of orgTags) if (selectedTagsSet.has(tag)) selectedTagMatchCount++;
            }

            const startTime = event.occurrences?.[0]?.start?.getTime() || 0;
            const endTime = event.occurrences?.[0]?.end?.getTime() || startTime;
            const isOngoingOnReferenceDate = startTime <= referenceDate && endTime >= referenceDate;
            let distanceFromReference = Math.abs(startTime - referenceDate);
            if (isOngoingOnReferenceDate) {
                distanceFromReference = Math.max(0, distanceFromReference - Constants.TIME.FIVE_DAYS_MS);
            }

            return { event, isMatchingTags, selectedTagMatchCount, startTime, distanceFromReference,
                discoveryScore: DiscoveryRanking.score(event, locInfo) };
        });

        sortedEvents.sort((a, b) => {
            if (a.isMatchingTags !== b.isMatchingTags) return b.isMatchingTags - a.isMatchingTags;
            if (a.discoveryScore !== b.discoveryScore) return b.discoveryScore - a.discoveryScore;
            if (a.selectedTagMatchCount !== b.selectedTagMatchCount) return b.selectedTagMatchCount - a.selectedTagMatchCount;
            return a.distanceFromReference - b.distanceFromReference;
        });

        const first = sortedEvents.findIndex(d => forcedEvent ? d.event === forcedEvent
            : d.event.id === leadEventId && d.isMatchingTags);
        if (first > 0) sortedEvents.unshift(...sortedEvents.splice(first, 1));

        return { sortedEvents, forcedEvent };
    }

    /**
     * The events at a venue in the order its card lists them: those of the marker's
     * section first (see getDefaultSectionAndEvents).
     */
    function orderEvents(events, ctx) {
        const { sectionEvents } = getDefaultSectionAndEvents(events, ctx), inSection = new Set(sectionEvents);
        const rest = sortEventsForLocation(events, ctx).sortedEvents.map(({ event }) => event).filter(event => !inSection.has(event));
        return [...sectionEvents, ...rest];
    }

    /** The events with the one of this id first, if it is among them. */
    function withFirst(events, id) {
        const first = events.find(event => String(event.id) === String(id));
        return first ? [first, ...events.filter(event => event !== first)] : events;
    }

    // ========================================
    // THE EVENT CARD
    // ========================================

    /** The block of color: when it is and what, with its picture printed into it. */
    function createCardHead(event) {
        const time = create('p', 'event-card-time');
        const paint = () => {
            const { lead, rest, isLive } = EventTimes.words(event);
            time.replaceChildren(create('b', isLive ? 'is-live' : '', lead), create('span', '', rest));
        };
        paint();
        state.time = { el: time, paint };

        const text = Utils.formatPlain(event.name || ''), name = create('h2', 'event-card-name', text);
        name.append('\u00a0', PreferenceUI.createStar(event));
        if (text.length > LONG_NAME) name.classList.add(text.length > LONGER_NAME ? 'is-longer' : 'is-long');
        name.tabIndex = -1;
        return create('div', 'event-card-head', IconManager.createElement(event, { className: 'event-card-art' }), time, name);
    }

    /** When it comes again: how often or its next dates, and all of them on request. */
    function createDates(event, card) {
        const { sameDay, dates, more } = EventTimes.again(event), lines = [];
        if (sameDay) lines.push(create('p', 'event-card-dates', sameDay));
        if (!dates) return lines;
        const line = create('p', 'event-card-dates', dates);
        lines.push(line);
        if (!more) return lines;
        const button = createButton('event-card-link', `${more} more ${more === 1 ? 'date' : 'dates'}`, () => {
            markOpened(card, 'dates');
            const all = createAllDates(event);
            line.replaceWith(all);
            // The button goes away: hand its focus to the dates it revealed
            all.focus({ preventScroll: true });
        });
        line.append(', ', button);
        if (isOpened(card, 'dates')) lines.splice(-1, 1, createAllDates(event));
        return lines;
    }

    function createAllDates(event) {
        const { matchingText, otherText } = Utils.buildEventDateTime(event);
        const all = create('p', 'event-card-dates', create('span', 'event-card-dates-shown', matchingText),
            matchingText && otherText ? '; ' : '', otherText);
        all.tabIndex = -1;
        return all;
    }

    /** All of it: a card has room for a second line, which a list has not. */
    const venueName = venue => venue?.short_name || venue?.name || '';

    /** The description, with a button for the rest of a long one. */
    function createDescription(event, card) {
        if (!event.description) return [];
        const text = create('p', 'event-card-text');
        text.innerHTML = Utils.formatAndSanitize(event.description);
        if (isOpened(card, 'text')) { text.classList.add('is-open'); return [text]; }
        const more = createButton('event-card-link', 'Read more', () => {
            markOpened(card, 'text');
            watcher.disconnect();
            text.classList.add('is-open');
            more.remove();
            text.tabIndex = -1;
            text.focus({ preventScroll: true });
        });
        more.hidden = true;
        // Cut short, the button takes a line itself: a text that needs just that line is shown whole
        const watcher = new ResizeObserver(() => {
            const isWhole = text.scrollHeight < (SHOWN_LINES + 1.5) * parseFloat(getComputedStyle(text).lineHeight);
            text.classList.toggle('is-whole', isWhole);
            more.hidden = isWhole;
        });
        watcher.observe(text);
        return [text, more];
    }

    /** The venue: its name, how to get there, and what is known about it on request. */
    function createVenueSection(venue, displayTags, card) {
        const name = Utils.formatPlain(venueName(venue));
        const heading = create('h3', 'event-card-venue-name', name, ' ', PreferenceUI.createFollowButton(venue));
        const row = create('div', 'event-card-venue-head', IconManager.createElement(venue, { className: 'event-card-venue-icon' }), heading);
        const section = create('section', 'event-card-venue', row);
        if (hasDirections(venue)) section.append(createDirectionsLink(venue));
        const transit = TransitLines.createNearby(venue);
        if (transit) section.append(transit);

        const info = createInfoPanel(venue, displayTags);
        if (!info) return section;
        const about = createButton('event-card-about', 'About', () => show(info.hidden));
        about.setAttribute('aria-label', `About ${name}`);
        function show(on) {
            info.hidden = !on;
            about.setAttribute('aria-expanded', String(on));
            markOpened(card, 'venue', on);
        }
        info.hidden = !isOpened(card, 'venue');
        about.setAttribute('aria-expanded', String(!info.hidden));
        row.append(about);
        row.addEventListener('click', e => { if (!e.target.closest('button')) about.click(); });
        section.append(info);
        return section;
    }

    /** One of the other events at the venue, with its star. Pressing it turns the card to it. */
    function createEventRow(event, onOpen) {
        const { rest, lead, text } = EventTimes.words(event);
        // An hour alone is today's, and the hours of what is on for days are in the text already
        const when = rest === 'today' ? lead : text, often = Schedule.runOf(event) ? '' : Schedule.howOften(event);
        const words = create('span', 'event-row-text', create('b', '', Utils.formatPlain(event.name || '')),
            create('span', '', [when, often].filter(Boolean).join(' · ')));
        const row = createButton('event-row', '', () => onOpen(event));
        row.append(IconManager.createElement(event, { className: 'event-row-icon' }), words);
        const item = create('div', 'event-row-item', row, PreferenceUI.createStar(event));
        item.dataset.eventId = event.id;
        return item;
    }

    /** The first of these rows, and a button for the rest. */
    function cutRows(rows, card) {
        if (rows.length <= LISTED_EVENTS + 1 || isOpened(card, 'events')) return rows;
        const all = createButton('list-part-more', `Show all ${rows.length}`, () => {
            markOpened(card, 'events');
            all.replaceWith(...rows.slice(LISTED_EVENTS));
            rows[LISTED_EVENTS].firstElementChild.focus({ preventScroll: true });
        });
        return [...rows.slice(0, LISTED_EVENTS), all];
    }

    /** What else is on at the venue, on the dates and by the filters chosen. */
    function createEventsSection(events, card, onOpen) {
        return create('section', 'event-card-more', create('h3', '', `${events.length} more here`),
            ...cutRows(events.map(event => createEventRow(event, onOpen)), card));
    }

    /**
     * The venue's events that the dates and filters leave out: a button that says how many
     * there are, and the events once it is pressed, soonest first.
     * @param {{events: Event[], isShown: boolean, isFiltered: boolean, isSavedView: boolean, onShow: function()}} others
     *   isSavedView: they are left out because they are not saved
     */
    function createOtherEvents({ events, isShown, isFiltered, isSavedView, onShow }, onOpen, card) {
        const section = create('section', 'event-card-more');
        const where = isSavedView ? 'here' : isFiltered ? 'outside these dates and filters' : 'at other times';
        function show() {
            const heading = create('h3', '', isSavedView ? 'Also here' : where[0].toUpperCase() + where.slice(1));
            // By the next date; one that is over, by its last
            const now = new Date();
            const dated = events.map(event => {
                const next = event.occurrences.find(occurrence => !Utils.isOccurrenceOver(occurrence, now)) || event.occurrences.at(-1);
                return { event, start: next.start.getTime() };
            });
            const rows = dated.sort((a, b) => a.start - b.start).map(({ event }) => createEventRow(event, onOpen));
            // Asked for with a button that says how many there are, they are all shown
            section.replaceChildren(heading, ...(isSavedView ? cutRows(rows, card) : rows));
            return heading;
        }

        if (isShown) { show(); return section; }
        section.append(createButton('list-part-more popup-other-events-button',
            `Show ${events.length} more ${events.length === 1 ? 'event' : 'events'} ${where}`, () => {
                onShow();
                // The button goes away: hand its focus to what it revealed
                const heading = show();
                heading.tabIndex = -1;
                heading.focus({ preventScroll: true });
                // They are below the part of the card that is in view
                const scroll = section.closest('.event-card-scroll');
                if (scroll) scroll.scrollTop += heading.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 8;
            }));
        return section;
    }

    /** Fills the card with the first of these events, and what else is on at the venue. */
    function fillEventCard(card, venue, displayTags, events, filterFunctions) {
        const [event, ...more] = events;
        const paper = FormatColors.paperOf(event);
        card.dataset.eventId = event.id;
        card.style.setProperty('--paper', paper);
        // On phones the sheet's grip lies on the block of color too
        document.documentElement.style.setProperty('--card-paper', paper);

        const body = create('div', 'event-card-body'), scroll = create('div', 'event-card-scroll', body);
        if (!isArea(venue)) {
            const name = Utils.formatPlain(venueName(venue) || event.location || ''), area = filterFunctions.getAreaName?.(event.locationKey);
            body.append(create('p', 'event-card-place', create('b', '', name), area && !name.includes(area) ? ` · ${area}` : ''));
        }
        body.append(...createDates(event, card), createEventActions(event, venue), ...createDescription(event, card));
        const tags = createTags(event.display_tags || event.tags, event.event_type, state.getFound(event));
        if (tags) body.append(tags);
        if (!isArea(venue)) scroll.append(createVenueSection(venue, displayTags, card));

        const open = chosen => turnTo(chosen, card, venue, displayTags, events, filterFunctions);
        if (more.length) scroll.append(createEventsSection(more, card, open));
        if (filterFunctions.others?.events.length) scroll.append(createOtherEvents(filterFunctions.others, open, card));

        card.replaceChildren(createCardHead(event), scroll);
    }

    /** Turns the card to another event at the venue, for a visitor who pressed it. */
    function turnTo(chosen, card, venue, displayTags, events, filterFunctions) {
        const { others, onOpen } = filterFunctions;
        if (others) others.events = others.events.filter(other => other !== chosen);
        card.classList.remove('venue-card');
        card.classList.add('event-card');
        delete card.dataset.opened;
        card.dataset.chosen = '';
        fillEventCard(card, venue, displayTags, withFirst(events.includes(chosen) ? events : [chosen, ...events], chosen.id), filterFunctions);
        Motion.slideCard(card, 1);
        focusTitle(card);
        onOpen?.(chosen);
        if (typeof Analytics !== 'undefined') Analytics.count('event_expand');
    }

    /** A venue where nothing matches: what it is, and what is on there otherwise. */
    function fillVenueCard(card, venue, displayTags, filterFunctions) {
        const name = create('h2', 'venue-card-name', Utils.formatPlain(venueName(venue)), ' ', isArea(venue) ? '' : PreferenceUI.createFollowButton(venue));
        name.tabIndex = -1;
        const head = create('div', 'venue-card-head', IconManager.createElement(venue, { className: 'venue-card-icon' }), create('div', '', name));
        if (hasDirections(venue)) head.lastElementChild.append(createDirectionsLink(venue));

        const scroll = create('div', 'event-card-scroll'), { others } = filterFunctions;
        if (others?.events.length) {
            scroll.append(create('p', 'venue-card-empty', 'No events here match these dates and filters.'),
                createOtherEvents(others, chosen => turnTo(chosen, card, venue, displayTags, [], filterFunctions), card));
        }
        const info = createInfoPanel(venue, displayTags);
        if (info) scroll.append(info);
        card.replaceChildren(head, scroll);
    }

    // ========================================
    // VIEW STATE ACROSS REBUILDS
    // ========================================

    // What the visitor unfolded on a card ("text venue"), so a rebuild can leave it open
    const isOpened = (card, part) => (card.dataset.opened || '').split(' ').includes(part);
    function markOpened(card, part, on = true) {
        const parts = (card.dataset.opened || '').split(' ').filter(other => other && other !== part);
        card.dataset.opened = [...parts, ...(on ? [part] : [])].join(' ');
    }

    // Identifies a control by what it does, so its counterpart can be found in rebuilt content
    function controlKey(control) {
        // A rebuilt menu is closed: its button stands for what was in it
        const el = control.closest('.popup-calendar-menu')?.previousElementSibling || control;
        const own = el.dataset.tag || el.dataset.format || el.dataset.keepId || el.getAttribute('href');
        return [el.closest('[data-event-id]')?.dataset.eventId, el.classList[0], own].join('|');
    }

    /**
     * What the visitor did to an open card: the event they turned it to, what they unfolded,
     * how far they scrolled and which control has focus. Pass it to createLocationPopupContent
     * and restoreFocus when the content is rebuilt.
     * @param {HTMLElement|null} root - Element containing the popup content
     * @returns {{eventId: string, isChosen: boolean, opened: string, scrollTop: number, focus: string|null}|null}
     */
    function readView(root) {
        const card = root?.querySelector('.event-card, .venue-card');
        if (!card) return null;
        const focused = document.activeElement;
        return {
            eventId: card.dataset.eventId || '',
            isChosen: 'chosen' in card.dataset,
            opened: card.dataset.opened || '',
            scrollTop: card.querySelector('.event-card-scroll').scrollTop,
            focus: focused && root.contains(focused) ? controlKey(focused) : null
        };
    }

    const titleOf = root => root?.querySelector('.event-card-name, .venue-card-name');

    /** Puts focus back on the same control after a rebuild, if it was in the popup. */
    function restoreFocus(root, view) {
        if (!root || !view?.focus) return;
        const controls = [...root.querySelectorAll('a[href], button, [tabindex]')];
        (controls.find(el => controlKey(el) === view.focus) || titleOf(root))?.focus({ preventScroll: true });
    }

    /** Moves focus to what a card is about. */
    const focusTitle = root => titleOf(root)?.focus({ preventScroll: true });

    // ========================================
    // MAIN BUILDER
    // ========================================

    function createLocationPopupContent(locationInfo, eventsAtLocation, activeFilters, geotagsSet, filterFunctions, forceDisplayEventId = null, selectedStartDate = null, previousView = null, leadEventId = null) {
        const card = create('div', 'maplibre-popup-content');
        if (!locationInfo) return card;
        card.setAttribute('role', 'group');
        card.setAttribute('aria-label', Utils.formatPlain(locationInfo.name));

        // The venue's leaf tags, without the areas it is in
        const displayTags = (locationInfo.display_tags || locationInfo.tags || []).filter(tag => !geotagsSet.has(tag.toLowerCase()));
        state.time = null;
        if (!eventsAtLocation.length) {
            card.classList.add('venue-card');
            fillVenueCard(card, locationInfo, displayTags, filterFunctions);
        } else {
            card.classList.add('event-card');
            let events = orderEvents(eventsAtLocation, { activeFilters, filterFunctions, selectedStartDate, forceDisplayEventId, leadEventId });
            // The event a visitor turned the card to stays, whatever the filters say
            const isKept = !forceDisplayEventId && previousView?.isChosen;
            events = withFirst(events, forceDisplayEventId ?? (isKept ? previousView.eventId : null));
            const isSame = previousView && String(events[0].id) === previousView.eventId;
            if (isSame && isKept) card.dataset.chosen = '';
            if (isSame) card.dataset.opened = previousView.opened;
            fillEventCard(card, locationInfo, displayTags, events, filterFunctions);
        }
        // The content scrolls only once it is in the page. Also for an event opened from the list, whose card is
        // built anew at the first change: there is a previous view only when that happens in place
        if (previousView && (card.dataset.eventId || '') === previousView.eventId) {
            requestAnimationFrame(() => { card.querySelector('.event-card-scroll').scrollTop = previousView.scrollTop; });
        }
        return card;
    }

    /** Moves the countdown of an open card on. The app calls this while the page is in view. */
    function refreshTimes() {
        if (state.time?.el.isConnected) state.time.paint();
    }

    // ========================================
    // PUBLIC API
    // ========================================

    function init(config) {
        state.createInteractiveTagButton = config.createInteractiveTagButton || null;
        state.getFound = config.getFound || state.getFound;
        state.hierarchyTagsSet = config.hierarchyTagsSet || new Set();
        state.tagEmojiMap = config.tagEmojiMap || {};
        state.tagIconMap = config.tagIconMap || {};
        state.getDebugMode = config.getDebugMode || (() => false);
    }

    /**
     * Computes the default section ("Events" first, then "Ongoing", then
     * custom alphabetical — preferring the first section with a tag-matching
     * event when ctx has filter state) plus that section's events, in one
     * sortEventsForLocation pass. Used by MarkerController to compute marker
     * label events, and for the order of the card's events.
     * Returns { defaultSection, sectionEvents } where sectionEvents is the array
     * of events (not sortData) in the order of the card.
     */
    function getDefaultSectionAndEvents(events, ctx) {
        const { sortedEvents } = sortEventsForLocation(events, ctx);

        const sectionsSet = new Set();
        for (const e of events) sectionsSet.add(e.section || 'Events');
        const orderedSections = [...sectionsSet].sort(compareSections);

        let defaultSection = orderedSections[0] || 'Events';
        if (ctx && ctx.activeFilters) {
            const best = sortedEvents.find(d => d.isMatchingTags);
            if (best) defaultSection = best.event.section || 'Events';
        }

        const sectionEvents = [];
        for (const d of sortedEvents) {
            if ((d.event.section || 'Events') === defaultSection) {
                sectionEvents.push(d.event);
            }
        }
        return { defaultSection, sectionEvents };
    }

    return {
        init,
        createLocationPopupContent,
        readView,
        restoreFocus,
        focusTitle,
        refreshTimes,
        getDefaultSectionAndEvents,
        syncFormatChips
    };
})();
