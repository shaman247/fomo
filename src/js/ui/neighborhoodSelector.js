/** Geographic OR filter, independent of event formats and topic tags. */
const NeighborhoodSelector = (() => {
    const areaName = name => name.startsWith('venue:') ? name.slice(6) : name;
    let children = {}, roots = [], names = [], branches = new Map();
    let selected = null; // null = no filter, everywhere
    let onChange;
    let configured = false;
    let eventCounts = {}, totalCount = 0;
    let ancestors = new Map();

    function count(name) { return eventCounts[name] || 0; }
    function updateCounts(events, locations = {}) {
        const counts = {}, seen = new Set();
        for (const event of events) {
            const id = event.id ?? event;
            if (seen.has(id)) continue;
            seen.add(id);
            const matched = new Set();
            for (const tag of [...(event.tags || []), ...(locations[event.locationKey]?.tags || [])]) {
                for (const name of ancestors.get(areaName(tag)) || []) matched.add(name);
            }
            for (const name of matched) counts[name] = (counts[name] || 0) + 1;
        }
        const changed = totalCount !== seen.size || names.some(name => count(name) !== (counts[name] || 0));
        eventCounts = counts;
        totalCount = seen.size;
        if (changed) panel.refresh();
    }
    function visibleNames() {
        const query = Utils.normalizeForSearch(panel.query());
        const direct = new Set(names.filter(name => query
            ? Utils.normalizeForSearch(name).includes(query) : count(name) > 0 || selected?.has(name)));
        // Include the ancestor path so even an empty matching area is reachable.
        return names.filter(name => direct.has(name)
            || [...(branches.get(name) || [])].some(child => direct.has(child)));
    }

    function configure(childrenOf, geographicTags, options = globalThis.__CITY__?.neighborhoodSelector || {}) {
        childrenOf = Object.fromEntries(Object.entries(childrenOf || {}).map(([name, children]) => [areaName(name), children.map(areaName)]));
        const allowed = new Set([...(geographicTags || [])].map(areaName));
        allowed.delete('Neighborhood');
        const configuredGroups = options.groups || {};
        for (const name of Object.keys(configuredGroups)) allowed.add(name);
        const groupParents = new Map();
        for (const [parent, members] of Object.entries(configuredGroups)) {
            for (const child of members) groupParents.set(child, parent);
        }
        const order = preferred => (a, b) => {
            const rank = name => { const index = preferred.indexOf(name); return index < 0 ? Infinity : index; };
            return (rank(a) - rank(b)) || a.localeCompare(b);
        };
        if (!configured) {
            (options.expanded || []).forEach(panel.expand);
            configured = true;
        }
        names = [...allowed].sort((a, b) => a.localeCompare(b));
        children = {};
        const nested = new Set();
        for (const name of names) {
            children[name] = [...new Set([...(childrenOf?.[name] || []), ...(configuredGroups[name] || [])])]
                .filter(child => allowed.has(child) && child !== name
                    && (!groupParents.has(child) || groupParents.get(child) === name))
                .sort(order(configuredGroups[name] || []));
            children[name].forEach(child => nested.add(child));
        }
        roots = names.filter(name => !nested.has(name));
        branches = new Map();
        function descend(name, seen = new Set()) {
            if (seen.has(name)) return;
            seen.add(name);
            for (const child of children[name] || []) descend(child, seen);
            return seen;
        }
        for (const name of names) branches.set(name, descend(name));
        ancestors = new Map();
        for (const [parent, branch] of branches) {
            for (const child of branch) {
                if (!ancestors.has(child)) ancestors.set(child, []);
                ancestors.get(child).push(parent);
            }
        }
        // Keep malformed cyclic components reachable without recursing forever.
        const reachable = new Set(roots.flatMap(name => [...branches.get(name)]));
        for (const name of names) if (!reachable.has(name)) {
            roots.push(name);
            branches.get(name).forEach(child => reachable.add(child));
        }
        roots.sort(order(options.order || []));
        if (selected !== null) selected = new Set([...selected].filter(name => allowed.has(name)));
        normalize();
        panel.refresh();
    }
    function normalize() {
        // None and all of them both mean no filter
        if (!selected?.size || selected.size === names.length) selected = null;
    }
    function selection() { return selected === null ? null : names.filter(name => selected.has(name)); }
    function setSelection(values) {
        selected = values == null ? null : new Set(values.filter(name => branches.has(name)));
        normalize();
        panel.sync();
    }
    function fromLegacyTags(values) {
        values = values.map(areaName);
        if (values.includes('Neighborhood')) return null;
        return [...new Set(values.flatMap(name => [...(branches.get(name) || [])]))];
    }
    function groupState(name) {
        const branch = branches.get(name) || new Set();
        const count = [...branch].filter(n => selected?.has(n)).length;
        return { checked: count > 0 && count === branch.size, indeterminate: count > 0 && count < branch.size };
    }
    function setGroupSelection(name, checked) {
        const next = new Set(selection() || []);
        for (const child of branches.get(name) || []) {
            if (checked) next.add(child); else next.delete(child);
        }
        setSelection([...next]);
        onChange?.();
    }
    function matches(event, location) {
        if (selected === null) return true;
        const tags = new Set([...(event.tags || []), ...(location?.tags || [])].map(areaName));
        const geographic = [...tags].filter(name => branches.has(name));
        // Ignore inherited borough/region tags when a more specific area is known.
        // Otherwise clearing one neighborhood would still match its checked borough.
        return geographic.some(name => selected.has(name)
            && !geographic.some(other => other !== name && branches.get(name).has(other)));
    }
    /** What is selected by the highest names that hold it all: "Brooklyn", not all that is in it. */
    function highest() {
        const complete = selected === null ? [] : names.filter(name => groupState(name).checked);
        return complete.filter(name => !complete.some(parent => parent !== name && branches.get(parent).has(name)));
    }
    function label() {
        if (selected === null) return 'Everywhere';
        const top = highest();
        if (top.length === 1 && branches.get(top[0]).size === selected.size) return top[0];
        const count = top.length || selected.size;
        return `${count} ${count === 1 ? 'Area' : 'Areas'}`;
    }
    function node(name, visible, path = []) {
        const nextPath = [...path, name];
        const key = JSON.stringify(nextPath);
        return panel.group({ key, name, contents: `${name} neighborhoods`,
            row: panel.checkbox({ key, text: name, state: () => groupState(name),
                onChange: checked => setGroupSelection(name, checked) }),
            children: children[name].filter(child => !nextPath.includes(child) && visible.has(child))
                .map(child => () => node(child, visible, nextPath)) });
    }
    function draw() {
        const visible = new Set(visibleNames());
        const tree = roots.filter(name => visible.has(name)).map(name => node(name, visible));
        return [
            panel.checkbox({ key: '', text: 'Everywhere',
                state: () => ({ checked: selected === null, indeterminate: selected !== null }),
                onChange: () => { setSelection(null); onChange?.(); } }),
            ...(tree.length ? tree : [panel.message(panel.query() ? 'No matching areas' : 'No matching events')])
        ];
    }
    const panel = createSelectorPanel({ id: 'neighborhood', noun: 'Neighborhoods', label, isOn: () => selected !== null, draw, width: 330,
        search: { placeholder: 'Find an area', name: 'Find a neighborhood or region' } });
    function init(childrenOf, geographicTags, values, callback) {
        onChange = callback;
        configure(childrenOf, geographicTags);
        setSelection(values);
        panel.attach();
    }
    /** Every area these tags are in: "Astoria" is in Queens, too. */
    const areasOf = tags => new Set((tags || []).flatMap(tag => ancestors.get(areaName(tag)) || []));
    /** How many areas it holds, itself included: the larger, the less it says. */
    const areaSize = name => branches.get(name)?.size || 0;
    /** The most specific area these tags name ("Astoria", not "Queens"), or ''. */
    function smallestArea(tags) {
        let smallest = '';
        for (const tag of tags || []) {
            const name = areaName(tag);
            if (branches.has(name) && (!smallest || branches.get(name).size < branches.get(smallest).size)) smallest = name;
        }
        return smallest;
    }
    return { init, configure, updateCounts, smallestArea, areasOf, areaSize, all: () => names, highest, count, setSearch: panel.setSearch, visibleNames, selection, setSelection, fromLegacyTags, matches, groupState, setGroupSelection, label };
})();
