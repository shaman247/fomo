/**
 * What the filter panels share (times, formats, areas, tags, venues): the button's
 * label, the popover's place and size, search, foldable groups, and rows that are
 * drawn only while the panel is open. The filters' counts change with every filter
 * step and data chunk; a closed panel only notes that it is out of date.
 *
 * @param {Object} config
 * @param {string} config.id            `<id>-selector-button` and `-panel` in the page
 * @param {string} config.noun          Names the button for screen readers
 * @param {Function} config.label       () => text of the button
 * @param {Function} config.isOn        () => whether the filter leaves anything out
 * @param {Function} config.draw        () => the rows, made with checkbox/group/message
 * @param {Object} [config.search]      { placeholder, name } for panels with a search box
 * @param {number|Function} config.width Panel width in px, or a function returning it
 */
function createSelectorPanel({ id, noun, label, isOn, draw, search: searchBox, width }) {
    let button, panel, body, searchInput;
    let open = false, stale = true, groupCount = 0, search = '';
    const expanded = new Set(), searchCollapsed = new Set();
    const checkboxes = new Map(); // input -> () => ({ checked, indeterminate })

    function setSearch(value) { search = value; searchCollapsed.clear(); }
    /** The groups folded the other way from their default: a search opens them all. */
    const folds = () => search.trim() ? searchCollapsed : expanded;
    const isExpanded = name => folds().has(name) !== Boolean(search.trim());

    function checkbox({ key, text, name = text, hint, dot, state, onChange }) {
        const row = document.createElement('label');
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.dataset.focusKey = key;
        if (name !== text) input.setAttribute('aria-label', name);
        input.addEventListener('change', () => onChange(input.checked));
        checkboxes.set(input, state);
        Object.assign(input, state());
        row.append(input, document.createTextNode(text));
        if (dot) {
            const element = document.createElement('span');
            element.className = 'format-dot';
            element.style.setProperty('--dot', dot);
            row.append(element);
        }
        if (hint) {
            const element = document.createElement('span');
            element.className = 'tag-selector-state';
            element.textContent = hint;
            row.append(element);
        }
        return row;
    }

    /** A row with children below it, which are built when they are first shown. */
    function group({ row, key, name, foldKey = name, contents, children }) {
        const element = document.createElement('div');
        const heading = document.createElement('div');
        heading.className = 'format-selector-group-heading';
        heading.append(row);
        element.append(heading);
        if (!children?.length) return element;

        const list = document.createElement('div');
        list.className = 'format-selector-children';
        list.id = `${id}-group-${groupCount++}`;
        list.setAttribute('role', 'group');
        list.setAttribute('aria-label', contents);
        const disclosure = document.createElement('button');
        disclosure.type = 'button';
        disclosure.className = 'format-selector-disclosure';
        disclosure.dataset.focusKey = key;
        disclosure.setAttribute('aria-controls', list.id);
        const arrow = document.createElement('span');
        arrow.className = 'open-arrow';
        arrow.setAttribute('aria-hidden', 'true');
        disclosure.append(arrow);
        const showExpanded = () => {
            const shown = isExpanded(foldKey);
            list.hidden = !shown;
            disclosure.setAttribute('aria-expanded', String(shown));
            disclosure.setAttribute('aria-label', `${shown ? 'Collapse' : 'Expand'} ${name}`);
            if (shown && !list.childElementCount) list.append(...children.map(child => child()));
        };
        disclosure.addEventListener('click', () => {
            if (folds().has(foldKey)) folds().delete(foldKey); else folds().add(foldKey);
            showExpanded();
        });
        showExpanded();
        heading.append(disclosure);
        element.append(list);
        return element;
    }

    function message(text) {
        const element = document.createElement('p');
        element.className = 'selector-empty-message';
        element.textContent = text;
        return element;
    }

    /** Below the button, or below the headline when one of its words opened the panel. It begins where they do, if the window is wide enough. */
    function position() {
        const wanted = Math.min(typeof width === 'function' ? width(panel) : width, window.innerWidth - 16);
        const word = typeof Headline === 'undefined' ? null : Headline.menuPlace(id);
        const rect = word || button.getBoundingClientRect();
        panel.style.width = `${wanted}px`;
        panel.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - wanted - 8))}px`;
        panel.style.top = `${rect.bottom + 6}px`;
        panel.style.maxHeight = `${Math.max(100, window.innerHeight - rect.bottom - 22)}px`;
    }

    function redraw() {
        const focused = body.contains(document.activeElement) ? document.activeElement : null;
        const scrollTop = panel.scrollTop;
        stale = false;
        groupCount = 0;
        checkboxes.clear();
        body.replaceChildren(...draw());
        if (focused) {
            const same = [...body.querySelectorAll(focused.tagName)].find(el => el.dataset.focusKey === focused.dataset.focusKey);
            (same || searchInput || body.querySelector('input'))?.focus({ preventScroll: true });
        }
        panel.scrollTop = scrollTop;
    }

    function syncButton() {
        button.querySelector('span').textContent = label();
        button.setAttribute('aria-label', `${noun}: ${label()}`);
        button.classList.toggle('is-on', isOn());
    }

    /** The rows themselves changed. */
    function refresh() {
        if (!panel) return;
        syncButton();
        stale = true;
        if (!open) return;
        redraw();
        position();
    }

    /** Only what is selected changed: update the button and the checkboxes. */
    function sync() {
        if (!panel) return;
        syncButton();
        if (open) for (const [input, state] of checkboxes) Object.assign(input, state());
        else stale = true;
    }

    /** Connects the panel to the page. */
    function attach() {
        button = document.getElementById(`${id}-selector-button`);
        panel = document.getElementById(`${id}-selector-panel`);
        body = document.createElement('div');
        if (searchBox) {
            searchInput = document.createElement('input');
            searchInput.type = 'search';
            searchInput.className = 'neighborhood-search';
            searchInput.placeholder = searchBox.placeholder;
            searchInput.setAttribute('aria-label', searchBox.name || searchBox.placeholder);
            searchInput.addEventListener('input', () => { setSearch(searchInput.value); redraw(); });
            panel.append(searchInput);
        }
        panel.append(body);
        panel.addEventListener('beforetoggle', event => {
            open = event.newState === 'open';
            button.setAttribute('aria-expanded', String(open));
            if (!open) return;
            if (stale) redraw();
            position();
        });
        const reposition = () => { if (open) position(); };
        panel.addEventListener('fomo:place', reposition);
        window.addEventListener('resize', reposition);
        refresh();
    }

    return { attach, refresh, sync, checkbox, group, message, setSearch, query: () => search.trim(), expand: name => expanded.add(name) };
}

/** Event formats are an independent OR filter, intersected with dates and topics. */
const FormatSelector = (() => {
    let groups = {};
    let types = [];
    let typeLabels = {}; // clearer names for some formats, published with the taxonomy
    let selected = null; // null = no filter, every format
    let onChange;
    let eventCounts = {}, totalCount = 0;

    function formatOf(type) { return types.includes(type) ? type : 'Other'; }
    /** What people read for a format. Links, selections and event data keep the stored name. */
    function displayName(type) { return typeLabels[type] || type; }
    function count(type) { return eventCounts[type] || 0; }
    function categoryCount(category) {
        return [...new Set(groups[category] || [])].reduce((sum, type) => sum + count(type), 0);
    }
    function visibleTypes() { return types.filter(type => count(type) > 0); }
    function updateCounts(events) {
        const counts = {}, seen = new Set();
        for (const event of events) {
            const id = event.id ?? event;
            if (seen.has(id)) continue;
            seen.add(id);
            const type = formatOf(event.event_type);
            counts[type] = (counts[type] || 0) + 1;
        }
        const changed = totalCount !== seen.size || types.some(type => count(type) !== (counts[type] || 0));
        eventCounts = counts;
        totalCount = seen.size;
        if (changed) panel.refresh();
    }

    function configure(categories, labels) {
        groups = { ...(categories || {}), 'Other': ['Other'] };
        typeLabels = labels || {}; // exports from before 2026-12-25 have none
        types = [...new Set(Object.values(groups).flat())];
        if (selected !== null) selected = new Set([...selected].filter(t => types.includes(t)));
        normalizeSelection();
        panel.refresh();
    }
    function selection() { return selected === null ? null : types.filter(t => selected.has(t)); }
    function setSelection(values) {
        selected = values == null ? null : new Set(values.filter(t => types.includes(t)));
        normalizeSelection();
        panel.sync();
    }
    function normalizeSelection() {
        // None and all of them both mean no filter
        if (!selected?.size || selected.size === types.length) selected = null;
    }
    function groupState(category) {
        const formats = groups[category] || [];
        const count = formats.filter(type => selected?.has(type)).length;
        return { checked: formats.length > 0 && count === formats.length,
            indeterminate: count > 0 && count < formats.length };
    }
    function setGroupSelection(category, checked) {
        const next = new Set(selection() || []);
        for (const type of groups[category] || []) {
            if (checked) next.add(type); else next.delete(type);
        }
        commit([...next]);
    }
    /** The formats that an old link names as tags, one by one or by their former groups. */
    function fromLegacyTags(names, former = {}) {
        if (names.includes('Format')) return null;
        return [...new Set(names.flatMap(name => former[name === 'Outings' ? 'Outing' : name] || (types.includes(name) ? [name] : [])))];
    }
    function matches(event) {
        return selected === null || selected.has(formatOf(event.event_type));
    }
    function isSoleSelection(type) { return selected?.size === 1 && selected.has(formatOf(type)); }
    /** Filter to just this format, or back to all events when it already is the only one. */
    function toggleSole(type) { commit(isSoleSelection(type) ? null : [formatOf(type)]); }
    function label() {
        if (selected === null) return 'All Events';
        const category = Object.keys(groups).find(name =>
            new Set(groups[name]).size === selected.size && groupState(name).checked);
        return category || (selected.size === 1 ? displayName(selection()[0]) : `${selected.size} Formats`);
    }
    function commit(values) {
        setSelection(values);
        onChange?.();
    }
    function setFormat(type, checked) {
        const next = new Set(selection() || []);
        if (checked) next.add(type); else next.delete(type);
        commit([...next]);
    }
    /** The color of a group (variables.css), beside its name: nothing else says what the dots on the map mean. */
    const dotOf = category => `var(--paper-${category.toLowerCase()}, var(--paper-other))`;
    const formatRow = (type, dot, text = displayName(type)) => panel.checkbox({ key: type, text, dot,
        state: () => ({ checked: Boolean(selected?.has(type)) }),
        onChange: checked => setFormat(type, checked) });
    function draw() {
        const rows = [panel.group({ row: panel.checkbox({ key: '', text: 'All Events',
            state: () => ({ checked: selected === null, indeterminate: selected !== null }),
            onChange: () => commit(null) }) })];
        for (const [category, formats] of Object.entries(groups)) {
            const isSelected = type => Boolean(selected?.has(type));
            if (categoryCount(category) === 0 && !formats.some(isSelected)) continue;
            if (formats.length === 1) { // nothing to unfold
                rows.push(panel.group({ row: formatRow(formats[0], dotOf(category), category) }));
                continue;
            }
            // A category can share its name with one of its formats
            const key = `group:${category}`;
            rows.push(panel.group({ key, name: category, contents: `${category} formats`,
                row: panel.checkbox({ key, text: category, dot: dotOf(category), state: () => groupState(category),
                    onChange: checked => setGroupSelection(category, checked) }),
                children: formats.filter(type => count(type) > 0 || isSelected(type)).map(type => () => formatRow(type)) }));
        }
        if (!totalCount) rows.push(panel.message('No matching events'));
        return rows;
    }
    /** Wide enough for every format, also those in a folded category. */
    function width(element) {
        const style = getComputedStyle(element.querySelector('label'));
        const context = document.createElement('canvas').getContext('2d');
        context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
        const textWidth = text => context.measureText(text).width
            + Math.max(0, text.length - 1) * (parseFloat(style.letterSpacing) || 0);
        const px = (el, property) => el ? parseFloat(getComputedStyle(el)[property]) || 0 : 0;
        const rowChrome = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
            + px(element.querySelector('input'), 'width') + parseFloat(style.columnGap);
        const indent = px(element.querySelector('.format-selector-children'), 'paddingLeft');
        const disclosureWidth = px(element.querySelector('.format-selector-disclosure'), 'width');
        const dotWidth = px(element.querySelector('.format-dot'), 'width') + parseFloat(style.columnGap);
        const contentWidth = Math.max(
            ...types.map(type => textWidth(displayName(type)) + indent),
            ...Object.keys(groups).map(category => textWidth(category) + dotWidth + disclosureWidth),
            textWidth('All Events')
        );
        return Math.ceil(contentWidth + rowChrome + px(element, 'borderLeftWidth') + px(element, 'borderRightWidth'));
    }
    const panel = createSelectorPanel({ id: 'format', noun: 'Event formats', label, isOn: () => selected !== null, draw, width });
    function init(categories, values, callback, labels) {
        onChange = callback;
        configure(categories, labels);
        setSelection(values);
        panel.attach();
    }
    return { init, configure, groups: () => groups, all: () => types, formatOf, updateCounts, count, categoryCount, visibleTypes, fromLegacyTags, selection, setSelection, groupState, setGroupSelection, matches, isSoleSelection, toggleSole, label, displayName };
})();
