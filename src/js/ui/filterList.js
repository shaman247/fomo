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
    const FILTERS = { date: 'Date', time: 'Time', format: 'Kind', neighborhood: 'Area', tag: 'Tags', venue: 'Venues' };
    const KINDS = Object.keys(FILTERS);

    let button, list, clearButton, doneButton;
    let docked = false, unfolded = '';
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
        doneButton = create('button', 'filter-list-done');
        doneButton.addEventListener('click', close);
        const foot = create('div', 'filter-list-foot');
        foot.append(clearButton, doneButton);
        list.append(...KINDS.map(createRow), foot);
        list.addEventListener('beforetoggle', event => {
            if (event.target !== list) return;
            const isOpening = event.newState === 'open';
            button.setAttribute('aria-expanded', String(isOpening));
            list.classList.toggle('is-open', isOpening);
            if (isOpening) place(); else unfold('');
        });
        const phone = window.matchMedia('(max-width: 768px)');
        phone.addEventListener('change', () => dock(phone.matches));
        dock(phone.matches);
    }

    /** Right below the top bar. */
    function place() {
        list.style.setProperty('--filter-list-top', `${document.getElementById('filter-panel').getBoundingClientRect().bottom + 5}px`);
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
        const previous = unfolded;
        unfolded = kind;
        for (const [name, isOpen] of [[previous, false], [kind, true]]) {
            if (!name) continue;
            const { item, row, body } = rows.get(name);
            item.classList.toggle('is-open', isOpen);
            row.setAttribute('aria-expanded', String(isOpen));
            body.hidden = !isOpen;
            setMenuOpen(name, isOpen);
            if (isOpen) Motion.unfold(body);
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
