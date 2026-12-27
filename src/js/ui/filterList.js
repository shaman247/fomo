/**
 * The filters on a phone: one button in the top bar opens a list of them all, each with
 * what it is set to. A row unfolds its filter's menu in place, one at a time, and the
 * others stay in view.
 *
 * The menus are the ones the desktop has (createSelectorPanel, and Flatpickr's calendar),
 * moved into their rows while the layout is a phone's. They draw themselves when they are
 * told that they open, so they are told just that. The fields they belong to stay in the
 * page, hidden: a row reads its value from them.
 */
const FilterList = (() => {
    const FILTERS = { date: 'Date', time: 'Time', format: 'Format', neighborhood: 'Area', tag: 'Tags', venue: 'Venues' };
    const KINDS = Object.keys(FILTERS);

    /** A row looks cut off when at least this much of it is seen, and this much is missing (px). */
    const LEAST_CUT = 12;
    const HALF_ROW = 21;

    let button, list, foot, clearButton, saveButton, doneButton;
    let docked = false, unfolded = '', typingTimer = 0;
    let onToggle = () => {};
    const rows = new Map();   // kind -> { item, row, value, body }
    const homes = new Map();  // kind -> the element its menu comes after on desktop

    const fieldOf = kind => document.getElementById(kind === 'date' ? 'date-picker' : `${kind}-selector-button`);
    const menuOf = kind => kind === 'date' ? UIManager.getCalendar() : document.getElementById(`${kind}-selector-panel`);

    function create(tag, className, text) {
        const element = document.createElement(tag);
        element.className = className;
        if (tag === 'button') element.type = 'button';
        if (text !== undefined) element.textContent = text;
        return element;
    }

    function createRow(kind) {
        const item = create('section', 'filter-list-item'), row = create('button', 'filter-list-row');
        const value = create('b', ''), body = create('div', 'filter-list-body');
        item.dataset.kind = kind;
        body.id = `filter-list-${kind}`;
        body.hidden = true;
        row.setAttribute('aria-expanded', 'false');
        row.setAttribute('aria-controls', body.id);
        row.append(create('span', '', FILTERS[kind]), value);
        row.addEventListener('click', () => unfold(unfolded === kind ? '' : kind));
        item.append(row, body);
        rows.set(kind, { item, row, value, body });
        return item;
    }

    /**
     * @param {Object} config
     * @param {Function} config.onToggle - Called when the list or one of its filters opens or closes
     */
    function init(config) {
        onToggle = config.onToggle;
        button = document.getElementById('filters-button');
        list = document.getElementById('filter-list');
        clearButton = create('button', 'filter-list-clear', 'Clear');
        clearButton.addEventListener('click', () => {
            document.getElementById('clear-filters-btn').click();
            doneButton.focus({ preventScroll: true }); // this one goes
        });
        saveButton = create('button', 'filter-list-save', 'Save');
        saveButton.addEventListener('click', () => { close(); document.getElementById('save-filters-btn').click(); });
        doneButton = create('button', 'filter-list-done');
        doneButton.addEventListener('click', close);
        foot = create('div', 'filter-list-foot');
        foot.append(clearButton, saveButton, doneButton);
        list.append(...KINDS.map(createRow), foot);
        list.addEventListener('beforetoggle', event => {
            if (event.target !== list) return;
            const isOpening = event.newState === 'open';
            button.setAttribute('aria-expanded', String(isOpening));
            list.classList.toggle('is-open', isOpening);
            if (isOpening) place(); else unfold('');
        });
        // The keyboard leaves little room, so the filter that is typed in gets all of it (menus.css).
        // Not taken back at once, or the tap that leaves the field would land beside what it hit.
        list.addEventListener('focusin', event => {
            const isTyping = event.target.matches('.neighborhood-search') && window.matchMedia('(pointer: coarse)').matches;
            clearTimeout(typingTimer);
            if (isTyping) list.classList.add('is-typing');
            else typingTimer = setTimeout(stopTyping, 300);
        });
        list.addEventListener('focusout', () => {
            clearTimeout(typingTimer);
            typingTimer = setTimeout(stopTyping, 300);
        });
        new ResizeObserver(cutThroughRow).observe(rows.get('date').body); // also another month
        const phone = window.matchMedia('(max-width: 768px)');
        phone.addEventListener('change', () => dock(phone.matches));
        dock(phone.matches);
    }

    function stopTyping() {
        clearTimeout(typingTimer);
        list.classList.remove('is-typing');
    }

    /**
     * A calendar of six weeks leaves no room for the last filters. The list then ends in the
     * middle of a row, not between two, or nothing would show that it goes on.
     */
    function cutThroughRow() {
        list.style.removeProperty('--filter-list-spare');
        if (unfolded !== 'date' || list.scrollHeight <= list.clientHeight) return;
        const end = foot.getBoundingClientRect().top;
        const boxes = KINDS.map(kind => {
            const { top, height } = rows.get(kind).item.getBoundingClientRect();
            return { seen: end - top - list.scrollTop, height };
        });
        if (boxes.some(({ seen, height }) => seen >= LEAST_CUT && seen <= height - LEAST_CUT)) return;
        const last = boxes.findLast(({ seen, height }) => seen > height - LEAST_CUT);
        if (last) list.style.setProperty('--filter-list-spare', `${Math.round(last.seen - last.height + HALF_ROW)}px`);
    }

    /** Right below the headline, over the row of what is one's own: a calendar needs the room. */
    function place() {
        const bottom = Math.max(...['filter-container', 'headline'].map(id => document.getElementById(id).getBoundingClientRect().bottom));
        list.style.setProperty('--filter-list-top', `${bottom + 5}px`);
    }

    /** Moves the menus into their rows, or back to where they are on desktop. */
    function dock(isPhone) {
        if (isPhone === docked) return;
        close();
        docked = isPhone;
        for (const kind of KINDS) {
            const menu = menuOf(kind);
            if (!menu) continue;
            if (docked) homes.set(kind, menu.previousElementSibling);
            menu.classList.toggle('is-docked', docked);
            if (kind !== 'date') {
                menu.toggleAttribute('popover', !docked);
                menu.setAttribute('role', docked ? 'group' : 'dialog');
            }
            if (docked) rows.get(kind).body.append(menu);
            else if (kind === 'date') document.body.append(menu);
            else homes.get(kind).after(menu);
        }
    }

    function setMenuOpen(kind, isOpen) {
        if (kind === 'date') { UIManager.showDockedCalendar(isOpen); return; }
        const states = ['closed', 'open'];
        menuOf(kind).dispatchEvent(Object.assign(new Event('beforetoggle'),
            { oldState: states[Number(!isOpen)], newState: states[Number(isOpen)] }));
    }

    function unfold(kind) {
        if (kind === unfolded) return;
        stopTyping();
        const previous = unfolded;
        unfolded = kind;
        for (const [name, isOpen] of [[previous, false], [kind, true]]) {
            if (!name) continue;
            const { item, row, body } = rows.get(name);
            item.classList.toggle('is-open', isOpen);
            row.setAttribute('aria-expanded', String(isOpen));
            body.hidden = !isOpen;
            setMenuOpen(name, isOpen);
        }
        if (kind) rows.get(kind).item.scrollIntoView({ block: 'nearest' });
        onToggle();
    }

    /** Opens the list with this filter unfolded. */
    function open(kind) {
        PopoverSupport.show(list);
        unfold(kind);
    }

    function close() {
        PopoverSupport.hide(list);
    }

    /**
     * What each filter is set to, on its row and as a number on the button.
     * @param {string} countText - "353 events", for the button that closes the list
     */
    function paint(countText) {
        let count = 0;
        for (const [kind, { row, value }] of rows) {
            const field = fieldOf(kind), isOn = field.classList.contains('is-on');
            const text = kind === 'date' ? field.value : field.firstElementChild.textContent;
            if (value.textContent !== text) value.textContent = text;
            row.classList.toggle('is-on', isOn);
            if (isOn) count++;
        }
        button.querySelector('.filters-button-count').textContent = count || '';
        button.setAttribute('aria-label', count ? `Filters, ${count} on` : 'Filters');
        clearButton.hidden = document.getElementById('clear-filters-btn').hidden;
        const save = document.getElementById('save-filters-btn');
        saveButton.hidden = save.hidden;
        saveButton.setAttribute('aria-label', save.getAttribute('aria-label'));
        doneButton.textContent = /^\d/.test(countText) ? `Show ${countText}` : 'Show the map';
        if (PopoverSupport.isOpen(list)) place(); // the headline above may have another line
    }

    return {
        KINDS, init, open, close, paint, fieldOf, menuOf,
        /** Whether the filters are in the list, as on phones. */
        isDocked: () => docked,
        /** The filter unfolded in the open list, or ''. */
        unfolded: () => unfolded
    };
})();
