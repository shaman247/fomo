/**
 * The row of what is one's own, below the headline: everything, the saved events, all
 * interests together, each of them ("My places" first), and a plus for a new one. One press
 * shows just that. The plus is always there, the others once something is saved or came with a link.
 *
 * What is pressed takes the place of the filters for what and where, and of the search: the
 * same button always shows the same. The dates and times stay, and filters set afterwards
 * narrow it. The interest that is on opens its page when it is pressed again (InterestsDialog).
 *
 * Here is also what makes an interest of the filters that are on, for Save beside Clear and
 * for the plus.
 *
 * @module OwnRow
 */
const OwnRow = (() => {
    const PEEK = 28; // px of the next button that stay in view, so that the row looks unfinished
    const ARROW = '<span class="open-arrow" aria-hidden="true"></span>';

    let app = null;                 // see init
    let row, star;
    let shownOn = null;             // what was pressed when the row was last painted
    const buttons = new Map();      // key -> its button

    const own = () => Interests.all().filter(interest => !Interests.isEmpty(interest));

    // ========================================
    // SHOWING ONE
    // ========================================

    /** @param {string[]|null} ids - Interests; null for everything on these dates */
    function show(ids) {
        SavedView.leave({ isBack: true });
        app.takeFilters();
        Interests.setSelection(ids);
    }

    // ========================================
    // FROM THE FILTERS
    // ========================================

    /** The filters that are on, as an interest that shows the same events; null when none can say it. */
    function filtersAsInterest() {
        const filters = app.getFilters(), on = Interests.selection() || [];
        if (!filters || on.length > 1) return null;
        const base = on.length ? Interests.get(on[0]) : { tags: [], formats: [], areas: [], places: [] };
        // Two choices of one kind narrow each other, and in an interest they are alternatives
        const groups = new Set(Interests.partsOf(base).map(({ group }) => group));
        const parts = Interests.partsOf(filters);
        if (parts.some(({ group }) => groups.has(group))) return null;
        // So are topics and areas beside places, while Free narrows those as well
        if (groups.has('place') && parts.some(({ group }) => ['tag', 'venue', 'neighborhood'].includes(group))) return null;
        return { name: base.name ? `${base.name}: ${Interests.nameOf(filters)}` : '', tags: [...base.tags, ...filters.tags],
            formats: [...base.formats, ...filters.formats], areas: [...base.areas, ...filters.areas], places: base.places };
    }

    /** Keeps the filters that are on. It is on instead of them, so the map stays as it is. */
    function saveFilters() {
        const content = filtersAsInterest(), interest = content && Interests.add(content);
        if (content && !interest) ToastNotifier.showToast(InterestsDialog.FULL, 'info', 4000);
        if (!interest) return;
        show([interest.id]);
        ToastNotifier.showToast(`Saved as “${Interests.nameOf(interest)}”`, 'info', 8000,
            { label: 'Rename', run: () => InterestsDialog.open(interest.id, { isNaming: true }) });
    }

    // ========================================
    // THE ROW
    // ========================================

    function pressInterest(id) {
        const isAlone = buttons.get(id).classList.contains('has-page');
        if (isAlone) InterestsDialog.open(id); else show([id]);
    }

    /** What is in the row, in order: { key, text, interest, isOn, press }. */
    function read() {
        const isElsewhere = SavedView.isOpen() || app.isQuery(), on = isElsewhere ? null : Interests.selection();
        const isAll = !isElsewhere && Interests.isAll(), mine = own(), guests = Interests.guests();
        const add = { key: 'new', text: '+', name: 'New interest', press: () => InterestsDialog.open('new', { content: filtersAsInterest() }) };
        // Nothing to choose from yet
        if (!mine.length && !guests.length && !SavedView.hasAny() && !SavedView.isOpen()) return [add];
        const describe = interest => ({ key: interest.id, text: Interests.nameOf(interest), interest, isOn: !isAll && Boolean(on?.includes(interest.id)),
            hasPage: on?.length === 1 && on[0] === interest.id, press: () => pressInterest(interest.id) });
        return [
            { key: 'everything', text: 'Everything', isOn: !isElsewhere && !on && !app.getFilters(), press: () => show(null) },
            { key: 'saved' },
            ...(mine.length > 1 ? [{ key: 'mine', text: 'All mine', name: 'All my interests', isOn: isAll, press: () => show(own().map(({ id }) => id)) }] : []),
            ...mine.map(describe),
            ...guests.map(describe),
            ...(guests.length ? [{ key: 'keep', text: 'Keep', name: 'Keep what was shared with you', press: () => { for (const { id } of [...Interests.guests()]) Interests.keep(id); } }] : []),
            add
        ];
    }

    function create(key) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'own-button';
        button.dataset.own = /^(everything|mine|keep|new)$/.test(key) ? key : 'interest';
        const label = document.createElement('span');
        label.className = 'own-label';
        button.append(label);
        button.addEventListener('click', () => button.press());
        return button;
    }

    /** Its icon beside its name, and its color for when it is on. */
    function dress(button, interest) {
        button.style.setProperty('--own', InterestLook.paperOf(interest));
        const icon = InterestLook.idOf(InterestLook.iconOf(interest));
        if (button.dataset.icon === icon) return;
        button.dataset.icon = icon;
        button.querySelector('.own-icon')?.remove();
        button.insertBefore(InterestLook.createIcon(interest, 'own-icon'), button.querySelector('.own-label'));
    }

    /** Brings the pressed one into view, with a part of the one beside it. */
    function reveal(button) {
        const start = button.offsetLeft - row.offsetLeft - PEEK, end = start + button.offsetWidth + 2 * PEEK;
        if (row.scrollLeft > start) row.scrollLeft = start;
        else if (row.scrollLeft + row.clientWidth < end) row.scrollLeft = end - row.clientWidth;
    }

    /** Headline calls this with every change of what the map shows. */
    function paint() {
        if (!row) return;
        row.hidden = false;
        const items = read(), focused = row.contains(document.activeElement) ? document.activeElement : null;
        let pressed = null;
        const elements = items.map(({ key, text, name, interest, isOn, hasPage, press }) => {
            if (key === 'saved') return star;
            if (!buttons.has(key)) buttons.set(key, create(key));
            const button = buttons.get(key), label = button.querySelector('.own-label');
            button.press = press;
            if (interest) dress(button, interest);
            if (label.textContent !== text) label.textContent = text;
            if (isOn !== undefined) button.setAttribute('aria-pressed', String(isOn));
            if (isOn && !pressed) pressed = key;
            if (Boolean(hasPage) !== button.classList.contains('has-page')) {
                button.classList.toggle('has-page', Boolean(hasPage));
                if (hasPage) button.insertAdjacentHTML('beforeend', ARROW); else label.nextElementSibling?.remove();
            }
            button.title = hasPage ? `Change or share “${text}”` : name || text;
            if (name) button.setAttribute('aria-label', name);
            return button;
        });
        row.classList.toggle('has-plus-only', items.length === 1);
        for (const key of [...buttons.keys()]) if (!items.some(item => item.key === key)) buttons.delete(key);
        if (elements.length !== row.children.length || elements.some((element, i) => row.children[i] !== element)) {
            row.replaceChildren(...elements);
            if (focused) (elements.includes(focused) ? focused : elements[0]).focus({ preventScroll: true });
        }
        if (pressed && pressed !== shownOn) reveal(buttons.get(pressed));
        shownOn = pressed;
    }

    /** Beside the number of events on desktop, below the headline in the bar on phones. Headline moves it along with itself. */
    function place(headline, isPhone) {
        if (isPhone) headline.after(row); else headline.querySelector('#list-toggle').after(row);
    }

    /**
     * @param {Object} config
     * @param {Function} config.getFilters - () => the filters that are on, and the search, as { tags, formats, areas }, or null
     * @param {Function} config.takeFilters - Turns those off
     * @param {Function} config.isQuery - Whether a structured search has taken the filters' place
     */
    function init(config) {
        app = config;
        row = document.getElementById('own-row');
        star = document.getElementById('saved-button');
        document.getElementById('save-filters-btn').addEventListener('click', saveFilters);
        for (const type of ['fomo:interests-changed', 'fomo:preferences-changed']) document.addEventListener(type, paint);
    }

    return { init, paint, place, show, saveFilters, canSave: () => Boolean(filtersAsInterest()), isShown: () => Boolean(row && !row.hidden) };
})();
