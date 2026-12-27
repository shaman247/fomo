/**
 * The headline over the map: what it shows, in words (HeadlineText). Each word opens the
 * filter it comes from, and that filter's menu goes below the headline, under its word, so
 * the words are in view while they change. Below it: the number of events, which opens and
 * closes the list (Sheet), and the weather (Weather).
 *
 * On desktop it lies on the map or the open list, below the top bar. On a phone it is in the
 * bar, between the logo and the buttons, so the app counts it when it centers the map.
 */
const Headline = (() => {
    const LONG = 44, MEDIUM = 28;               // letters, from which it is set smaller
    const LEAST_SIZE = { phone: 20, desktop: 24 }; // px, down to which it is fitted into one line
    const PHONE_LINES = 2, LEAST_WRAPPED = 16;  // beside the logo there is room for so many
    const phone = window.matchMedia('(max-width: 768px)');

    let element, title;
    let getView = () => null;
    let siteName = '', shown = '', countText = '', queued = false;
    let wordMenu = '';  // the filter whose menu a word opened

    // ========================================
    // MENUS
    // ========================================

    /** The filter whose menu is open, or ''. */
    function openMenu() {
        if (FilterList.isDocked()) return FilterList.unfolded();
        if (UIManager.isCalendarOpen()) return 'date';
        return FilterList.KINDS.find(kind => kind !== 'date' && PopoverSupport.isOpen(FilterList.menuOf(kind))) || '';
    }

    function closeMenu(kind) {
        if (FilterList.isDocked()) FilterList.close();
        else if (kind === 'date') UIManager.closeCalendar();
        else PopoverSupport.hide(FilterList.menuOf(kind));
    }

    function openFilter(kind) {
        if (kind === 'interest') { InterestsDialog.open(Interests.selection()[0]); return; }
        if (kind === 'search') { document.getElementById('omni-search-input').focus(); return; }
        if (FilterList.isDocked()) { FilterList.open(kind); return; }
        wordMenu = kind;
        if (kind === 'date') UIManager.openCalendar();
        else PopoverSupport.show(FilterList.menuOf(kind));
    }

    /**
     * Where the menu of a filter goes when a word opened it, instead of below its button.
     * @returns {{left: number, bottom: number}|null}
     */
    function menuPlace(kind) {
        if (wordMenu !== kind) return null;
        const word = title.querySelector(`[data-kind="${kind}"]`) || title;
        return { left: word.getBoundingClientRect().left, bottom: element.getBoundingClientRect().bottom - 1 };
    }

    /** Underlines the word whose menu is open: it is the menu's label for as long. */
    function markOpen() {
        const kind = openMenu();
        if (kind !== wordMenu) wordMenu = '';
        for (const word of title.querySelectorAll('.headline-word')) {
            if (word.dataset.kind !== 'search') word.setAttribute('aria-expanded', String(word.dataset.kind === kind));
        }
    }

    // ========================================
    // THE WORDS
    // ========================================

    function createPart({ text, kind, isName }, isJoin) {
        const part = document.createElement(kind ? 'button' : 'span');
        part.className = kind ? 'headline-word' : isJoin && !isName ? 'headline-join' : '';
        part.textContent = text;
        if (!kind) return part;
        part.type = 'button';
        part.dataset.kind = kind;
        if (kind !== 'search') part.setAttribute('aria-haspopup', 'dialog');
        // A press outside a menu closes it before the click comes: the second one on its word only closes it
        let wasOpen = false;
        part.addEventListener('pointerdown', () => { wasOpen = openMenu() === kind; });
        part.addEventListener('click', event => {
            event.stopPropagation(); // PopoverSupport closes menus on clicks elsewhere
            if (wasOpen || openMenu() === kind) closeMenu(kind); else openFilter(kind);
            wasOpen = false;
        });
        return part;
    }

    function paintTitle(parts) {
        const text = parts.map(part => part.text).join(' ');
        if (text === shown) return;
        const focusedKind = title.contains(document.activeElement) && document.activeElement.dataset.kind;
        shown = text;
        title.replaceChildren(...parts.flatMap((part, i) => i ? [' ', createPart(part, true)] : [createPart(part, parts.length > 1)]));
        if (focusedKind) title.querySelector(`[data-kind="${focusedKind}"]`)?.focus({ preventScroll: true });
        element.dataset.length = text.length > LONG ? 'long' : text.length > MEDIUM ? 'medium' : 'short';
        document.title = `${text} | ${siteName}`;
        markOpen();
    }

    function paint() {
        queued = false;
        const view = getView();
        if (!view) return;
        // A search from an assistant's link has its own words above, and none of the filters
        title.hidden = view.isQuery;
        if (view.isQuery) { shown = ''; document.title = siteName; }
        else if (view.isSavedView) paintTitle([{ text: 'Saved Events' }]);
        else paintTitle(HeadlineText.compose({ term: view.term, place: MapPlace.find(view) }));
        OwnRow.paint();
        measure();
        FilterList.paint(countText); // its list goes below the headline
    }

    /**
     * What it is about may have changed. Written once a frame at most.
     * @param {string} [text] - How many events the map shows: "353 events"
     */
    function update(text = countText) {
        countText = text;
        if (!element || queued) return;
        queued = true;
        requestAnimationFrame(paint);
    }

    // ========================================
    // SIZE AND PLACE
    // ========================================

    /** A title that is a little too long for its line gets smaller instead of wrapping. */
    function fit() {
        title.style.fontSize = '';
        title.style.whiteSpace = 'nowrap';
        const style = getComputedStyle(element);
        const room = element.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        const ratio = room / title.scrollWidth;
        const size = Math.floor(parseFloat(getComputedStyle(title).fontSize) * ratio * 2) / 2;
        const isFitted = ratio < 1 && size >= LEAST_SIZE[phone.matches ? 'phone' : 'desktop'];
        if (isFitted) title.style.fontSize = `${size}px`;
        if (ratio >= 1 || isFitted) return;
        title.style.whiteSpace = '';
        if (phone.matches) fitWrapped();
    }

    /** As many lines as there is room for on a phone, in the largest letters that allows. */
    function fitWrapped() {
        const { fontSize, lineHeight } = getComputedStyle(title);
        const leading = parseFloat(lineHeight) / parseFloat(fontSize);
        for (let size = Math.floor(parseFloat(fontSize)); size >= LEAST_WRAPPED; size--) {
            title.style.fontSize = `${size}px`;
            if (title.offsetHeight <= PHONE_LINES * size * leading + 2) return;
        }
    }

    function measure() {
        fit();
        document.documentElement.style.setProperty('--headline-height', `${element.offsetHeight}px`);
        // The title may have another line now, and the menu goes below it
        if (wordMenu && wordMenu !== 'date') FilterList.menuOf(wordMenu).dispatchEvent(new Event('fomo:place'));
    }

    /**
     * @param {Object} config
     * @param {Function} config.getView - () => what MapPlace.find takes, `term`, the text in
     *   the search box, and `isQuery` or `isSavedView`, whether a structured search or
     *   the saved events have taken the filters' place; null while there is no map
     * @param {Function} config.onResize - Called when it takes more or less room on the map
     */
    function init(config) {
        getView = config.getView;
        element = document.getElementById('headline');
        title = element.querySelector('.headline-title');
        siteName = document.title;
        const place = () => {
            document.getElementById(phone.matches ? 'filter-panel' : 'app-container').append(element);
            OwnRow.place(element, phone.matches);
        };
        phone.addEventListener('change', () => { place(); update(); });
        place();
        FilterList.init({ onToggle: markOpen });

        // What the menus themselves say comes before they are open or closed
        const markSoon = () => setTimeout(markOpen);
        for (const kind of FilterList.KINDS) if (kind !== 'date') FilterList.menuOf(kind).addEventListener('beforetoggle', markSoon);
        UIManager.onCalendarToggle(markSoon);

        // Also when the search field on a phone takes its place. A frame later, because
        // measuring changes the sizes that are watched.
        new ResizeObserver(() => requestAnimationFrame(() => { measure(); config.onResize(); })).observe(element);
    }

    return { init, update, menuPlace };
})();
