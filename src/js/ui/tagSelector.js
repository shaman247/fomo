/** Venue membership is explicit city data; the Venue subtree also supports new exports. */
const VenueTags = (() => {
    let names = new Set();
    function configure(childrenOf, options = globalThis.__CITY__?.venueSelector || {}) {
        const scoped = Object.keys(childrenOf).some(name => name.startsWith('venue:'));
        names = new Set(scoped ? [] : (options.tags || []));
        function visit(name) {
            if (visited.has(name)) return;
            visited.add(name);
            names.add(name);
            for (const child of childrenOf[name] || []) visit(child);
        }
        const visited = new Set();
        visit('Venue');
    }
    return { configure, has: name => name.startsWith('venue:') || names.has(name) };
})();

/** Shared hierarchical navigation, with independently scoped labels and resets. */
function createTagSelector({ id, noun, searchLabel, includes }) {
    let names = [], children = {}, roots = [], branches = new Map();
    let onChange, counts = {}, lastState = '';
    const activeEntries = () => Object.entries(TagStateManager.getTagStates())
        .filter(([name, state]) => includes(name) && state !== 'unselected');
    const active = name => TagStateManager.getTagState(name) !== 'unselected';
    // Homonym variants are named "<Tag> / <Qualifier>" (Horror / Film, Pool /
    // Billiards). Flat places (button, active list, aria) need both halves, so
    // they read "Horror (Film)". In the tree a variant drops the half its parent
    // row already says: "Horror" under Film, but "Film" under Opera, where every
    // child would otherwise read "Opera".
    const variantParts = name => {
        const at = id === 'venue' ? -1 : name.indexOf(' / ');
        return at === -1 ? null : [name.slice(0, at), name.slice(at + 3)];
    };
    const displayName = name => {
        if (id === 'venue') return Utils.getTagDisplayName(name);
        const parts = variantParts(name);
        return parts ? `${parts[0]} (${parts[1]})` : name;
    };
    const treeLabel = (name, parent) => {
        const parts = variantParts(name);
        if (!parts) return displayName(name);
        return parent === parts[0] ? parts[1] : parts[0];
    };
    const compareNames = (a, b) => displayName(a).localeCompare(displayName(b));

    function configure(childrenOf, availableNames) {
        VenueTags.configure(childrenOf);
        // Build navigation from the complete graph, not just currently assigned
        // tags. A missing/zero-count parent must never promote its child to a root.
        const candidates = new Set([...availableNames, ...Object.keys(childrenOf),
            ...Object.values(childrenOf).flat()].filter(includes));
        const configuredRoots = globalThis.__CITY__?.filterRoots?.[id] || [];
        const scoped = [...candidates].some(name => name.startsWith('venue:'));
        roots = configuredRoots.map(name => id === 'venue' && scoped ? `venue:${name}` : name)
            .filter(name => candidates.has(name)).sort(compareNames);
        children = {};
        for (const name of candidates) {
            children[name] = [...new Set(childrenOf[name] || [])]
                .filter(child => candidates.has(child) && child !== name)
                .sort((a, b) => treeLabel(a, name).localeCompare(treeLabel(b, name)) || compareNames(a, b));
        }
        function descend(name, seen = new Set()) {
            if (seen.has(name)) return seen;
            seen.add(name);
            for (const child of children[name] || []) descend(child, seen);
            return seen;
        }
        const reachable = new Set(roots.flatMap(name => [...descend(name)]));
        names = [...reachable].sort(compareNames);
        branches = new Map(names.map(name => [name, descend(name)]));
        // Unapproved/disconnected components stay out of navigation, including
        // cycles. Active legacy selections remain removable in the active list.
        panel.refresh();
    }
    function count(name) { return counts[name] || 0; }
    function tally(events, locations) {
        const result = {}, seen = new Set();
        for (const event of events) {
            const id = event.id ?? event;
            if (seen.has(id)) continue;
            seen.add(id);
            for (const tag of Utils.eventFilterTags(event, locations[event.locationKey])) {
                result[tag] = (result[tag] || 0) + 1;
            }
        }
        return result;
    }
    /**
     * @param {Event[]} events - What all filters leave
     * @param {Map<string, Event[]>} [withoutOwn] - By group (Utils.tagGroup): what they leave without the tags of that
     *   group, as another of its tags adds events
     */
    function updateCounts(events, locations = {}, withoutOwn = new Map()) {
        const next = tally(events, locations);
        for (const [group, others] of withoutOwn) {
            const found = tally(others, locations);
            for (const name of names) if (Utils.tagGroup(name) === group) next[name] = found[name] || 0;
        }
        const changed = names.some(name => count(name) !== (next[name] || 0));
        counts = next;
        if (changed) panel.refresh();
        else refresh();
    }
    function visibleNames() {
        const query = Utils.normalizeForSearch(panel.query());
        const direct = new Set(names.filter(name => query
            ? [name, displayName(name)].some(term => Utils.normalizeForSearch(term).includes(query))
            : active(name) || count(name) > 0));
        return names.filter(name => [...branches.get(name)].some(child => direct.has(child)));
    }
    function groupState(name) {
        const state = TagStateManager.getTagState(name);
        return { checked: state === 'selected' || state === 'required',
            indeterminate: state === 'forbidden' || (state === 'unselected'
                && [...(branches.get(name) || [])].some(child => child !== name && active(child))) };
    }
    function setTagSelection(name, checked) {
        // Each checkbox represents a real tag, preserving the existing OR/required/
        // excluded semantics. Choosing a parent uses its exported inherited membership.
        TagStateManager.setTagState(name, checked ? 'selected' : 'unselected');
        commit();
    }
    function clear() {
        for (const [name] of activeEntries()) TagStateManager.setTagState(name, 'unselected');
        commit();
    }
    function commit() {
        refresh();
        TagStateManager.updateAllTagVisuals();
        onChange?.();
    }
    function label() {
        const entries = activeEntries();
        if (!entries.length) return `All ${noun}`;
        if (entries.length > 1) return `${entries.length} ${noun}`;
        const [name, state] = entries[0];
        return state === 'forbidden' ? `Exclude ${displayName(name)}` : displayName(name);
    }
    /** Tag states also change outside the panel. The list of active filters may need new rows. */
    function refresh() {
        if (JSON.stringify(activeEntries()) === lastState) panel.sync();
        else panel.refresh();
    }
    function tagRow(name, key, text = displayName(name)) {
        const row = panel.checkbox({ key, text, name: displayName(name), state: () => groupState(name),
            onChange: () => setTagSelection(name, !active(name)) });
        const state = TagStateManager.getTagState(name);
        if (state === 'required' || state === 'forbidden') {
            const badge = document.createElement('span');
            badge.className = 'tag-selector-state';
            badge.textContent = state === 'required' ? 'Required' : 'Excluded';
            row.append(badge);
        }
        row.addEventListener('contextmenu', event => {
            event.preventDefault();
            const cycle = ['unselected', 'selected', 'required', 'forbidden'];
            TagStateManager.setTagState(name, cycle[(cycle.indexOf(TagStateManager.getTagState(name)) + 1) % cycle.length]);
            commit();
        });
        return row;
    }
    function node(name, visible, path = []) {
        const nextPath = [...path, name];
        const key = JSON.stringify(nextPath);
        return panel.group({ key, name: displayName(name), foldKey: name, contents: `${displayName(name)} tags`,
            row: tagRow(name, key, treeLabel(name, path.at(-1))),
            children: children[name].filter(child => !nextPath.includes(child) && visible.has(child))
                .map(child => () => node(child, visible, nextPath)) });
    }
    function draw() {
        const entries = activeEntries();
        lastState = JSON.stringify(entries);
        const rows = [panel.checkbox({ key: '', text: `All ${noun}`, onChange: clear,
            state: () => { const none = activeEntries().length === 0; return { checked: none, indeterminate: !none }; } })];
        // Active filters remain removable even if a date/format change gives them
        // zero matches, or an organizer is selected outside the curated hierarchy.
        if (entries.length) {
            const selected = document.createElement('div');
            selected.className = 'tag-selector-active';
            selected.setAttribute('role', 'group');
            selected.setAttribute('aria-label', `Active ${id} filters`);
            selected.append(...entries.map(([name]) => tagRow(name, `active:${name}`)));
            rows.push(selected);
        }
        const visible = new Set(visibleNames());
        const tree = roots.filter(name => visible.has(name)).map(name => node(name, visible));
        return [...rows, ...(tree.length ? tree
            : [panel.message(panel.query() ? `No matching ${noun.toLowerCase()}` : 'No matching events')])];
    }
    const panel = createSelectorPanel({ id, noun, label, isOn: () => activeEntries().length > 0, draw, width: 350, search: { placeholder: searchLabel } });
    function init(config) {
        onChange = config.onChange;
        configure(config.childrenOf, config.names);
        panel.attach();
    }
    return { init, configure, updateCounts, count, setSearch: panel.setSearch, visibleNames, groupState, setTagSelection, clear, label, refresh,
        displayName, treeLabel, childrenOf: name => children[name] || [] };
}

const TagSelector = createTagSelector({ id: 'tag', noun: 'Tags', searchLabel: 'Find a tag',
    includes: name => !VenueTags.has(name) });
const VenueSelector = createTagSelector({ id: 'venue', noun: 'Venues', searchLabel: 'Find a venue type',
    includes: name => VenueTags.has(name) });
