/**
 * How an interest looks: its color and its icon, and the part of its page where one picks them.
 *
 * Both can be left alone. Then the color is that of all interests, and the icon is that of
 * what is in it, first its topics; "My places" have a pin. The icon stands beside its name in
 * the row (OwnRow) and on its page. The color is on its button while it is on, on what the
 * list and the cards say it matched, and for "My places" on the Follow button.
 *
 * An interest keeps the name of a color, not its value, so the palette can change. Every icon
 * is one of the catalog (IconManager). They are found by what they are called, in a file that
 * config/event-icons/build.cjs makes, and by the names of the tags that have them.
 *
 * @module InterestLook
 */
const InterestLook = (() => {
    const DEFAULT = 'sand';
    // The papers of the formats, and some more like them. In the order of the rainbow, with the plain ones first
    const COLORS = Object.freeze({
        [DEFAULT]: ['Sand', 'other'], silver: ['Silver', 'silver'], pink: ['Pink', 'social'], coral: ['Coral', 'performance'],
        orange: ['Orange', 'orange'], yellow: ['Yellow', 'participatory'], lime: ['Lime', 'lime'], green: ['Green', 'outing'],
        teal: ['Teal', 'teal'], blue: ['Blue', 'browsable'], violet: ['Violet', 'gathering'], purple: ['Purple', 'purple']
    });
    const PIN = '📍', PLAIN = '🔖';                        // of an area, and of words alone
    const ALWAYS = ['❤️', '⭐', '🔥', '🎉', '✨', '🏠'];     // offered whatever is in it
    const MOST = { offered: 24, found: 40, relatives: 4 };
    const CHECK = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';

    let getState = () => ({});
    let places = { of: null, count: 0, byId: new Map() };
    let labels = {}, loading = null; // icon -> "label|label", once somebody picks one
    let words = null;                // icon -> { name, texts }, see readNames

    const has = (object, key) => Object.prototype.hasOwnProperty.call(object, key);
    const colorOf = interest => has(COLORS, interest?.color) ? interest.color : DEFAULT;
    const paperNamed = color => `var(--paper-${COLORS[color][1]})`;
    /** @returns {string} a CSS color */
    const paperOf = interest => paperNamed(colorOf(interest));

    // ========================================
    // THE ICON
    // ========================================

    /** The place with this id, once it has loaded. */
    function placeOf(id) {
        const loaded = getState().rawLocations || [];
        if (places.of !== loaded || places.count !== loaded.length) places = { of: loaded, count: loaded.length, byId: new Map(loaded.map(place => [place.id, place])) };
        return places.byId.get(id);
    }

    const iconOfPlace = id => { const { icon_id, emoji } = placeOf(id) || {}; return { icon_id, emoji: emoji || PIN }; };

    /** The icon of something in an interest (see Interests.partsOf), or null: words have none. */
    function iconOfPart({ kind, value }) {
        if (kind === 'place') return iconOfPlace(value);
        if (kind === 'neighborhood') return { emoji: PIN };
        const { tagIconMap = {}, tagEmojiMap = {} } = getState(), icon_id = has(tagIconMap, value) ? tagIconMap[value] : null, emoji = tagEmojiMap[value];
        return icon_id || emoji ? { icon_id, emoji } : null;
    }

    /** What it has as long as nobody picked one. "Free" says less than "Food", so conditions come last. */
    function ownIconOf(interest) {
        if (interest.id === Interests.PLACES) return { emoji: PIN };
        const parts = Interests.partsOf(interest).filter(({ state }) => state !== 'forbidden');
        const rank = ({ kind, value }) => kind === 'neighborhood' ? 3 : kind === 'tag' && !Interests.isWord(value) && Utils.conditionOf(value) ? 2 : kind === 'tag' ? 0 : 1;
        for (const wanted of [0, 1, 2, 3]) {
            const icon = parts.filter(part => rank(part) === wanted).map(iconOfPart).find(Boolean);
            if (icon) return icon;
        }
        return { emoji: PLAIN };
    }

    const isKnown = icon => Boolean(icon) && has(IconCatalog.icons, icon);
    /** @returns {{icon_id: string, emoji: string}} as IconManager takes it */
    const iconOf = interest => isKnown(interest.icon) ? { icon_id: interest.icon } : ownIconOf(interest);
    const idOf = record => IconManager.resolve(record).id;

    /** Calls back once it is known what the icons are called. Without the file, the names of tags have to do. */
    function loadLabels(then) {
        loading ||= fetch(IconCatalog.namesUrl).then(answer => answer.ok ? answer.json() : Promise.reject(Error(String(answer.status))))
            .then(found => { labels = found; words = null; }, () => { loading = null; });
        loading.then(then);
    }

    /** What to find icons by: first what they are called, then the tags that have them. */
    function readNames() {
        if (words) return words;
        const { tagIconMap = {}, tagEmojiMap = {} } = getState();
        words = new Map();
        const add = (record, name) => {
            const id = idOf(record);
            if (id === IconCatalog.fallbackId) return;
            if (!words.has(id)) words.set(id, { name, texts: [] });
            words.get(id).texts.push(` ${DiscoveryRanking.normalize(name)}`);
        };
        for (const [icon_id, names] of Object.entries(labels)) if (has(IconCatalog.icons, icon_id)) for (const name of names.split('|')) add({ icon_id }, name);
        for (const tag of new Set([...Object.keys(tagIconMap), ...Object.keys(tagEmojiMap)])) if (!Utils.isOrganizerTag(tag)) add(iconOfPart({ kind: 'tag', value: tag }) || {}, Utils.getTagDisplayName(tag));
        return words;
    }

    /** Icons that have something to do with an interest: of what is in it, of what is near that, and some for anything. */
    function offer(interest) {
        const { tagParentsOf = {}, tagChildrenOf = {}, tagFrequencies = {}, allAvailableTags = [] } = getState();
        const parts = Interests.partsOf(interest).filter(({ state }) => state !== 'forbidden'), topics = parts.filter(({ kind }) => kind === 'tag').map(({ value }) => value);
        const common = tags => [...(tags || [])].filter(tag => has(tagFrequencies, tag)).sort((a, b) => tagFrequencies[b] - tagFrequencies[a]);
        const near = topics.flatMap(tag => [...common(tagChildrenOf[tag]), ...[...(tagParentsOf[tag] || [])].flatMap(parent => common(tagChildrenOf[parent]))].slice(0, MOST.relatives));
        const broad = common(allAvailableTags.filter(tag => Utils.tagFilterFacet(tag) === 'tag' && ![...(tagParentsOf[tag] || [])].length));
        const records = [ownIconOf(interest), ...parts.map(iconOfPart), ...near.map(value => iconOfPart({ kind: 'tag', value })), ...ALWAYS.map(emoji => ({ emoji })),
            ...broad.map(value => iconOfPart({ kind: 'tag', value }))].filter(Boolean);
        return [...new Set([idOf(records[0]), ...(isKnown(interest.icon) ? [idOf(iconOf(interest))] : []), ...records.map(idOf)])].slice(0, MOST.offered);
    }

    /** Icons for these words, the best first; for an emoji, that one. */
    function find(text) {
        const emoji = text.trim().replace(/[\uFE0E\uFE0F]/g, '');
        if (has(IconCatalog.emoji, emoji)) return [idOf({ emoji })];
        const wanted = DiscoveryRanking.normalize(text).split(' ').filter(Boolean);
        if (!wanted.length) return [];
        const found = [];
        for (const [id, { texts }] of readNames()) {
            const fitting = texts.filter(name => wanted.every(word => name.includes(` ${word}`)));
            if (fitting.length) found.push([id, Math.min(...fitting.map(name => name.length))]); // the shortest says little else
        }
        return found.sort(([, a], [, b]) => a - b).slice(0, MOST.found).map(([id]) => id);
    }

    // ========================================
    // ON THE PAGE
    // ========================================

    function create(tag, className = '', text) {
        const element = document.createElement(tag);
        if (className) element.className = className;
        if (tag === 'button') element.type = 'button';
        if (text !== undefined) element.textContent = text;
        return element;
    }

    const createIcon = (interest, className) => IconManager.createElement(iconOf(interest), { className: `${className} event-icon` });

    /** Its icon on its color, beside the title. @returns {{tile: HTMLElement, paint: function(Interest)}} */
    function createTile(isButton) {
        const tile = create(isButton ? 'button' : 'span', 'interest-tile');
        let shown = null;
        return { tile, paint(interest) {
            tile.style.setProperty('--own', paperOf(interest));
            const icon = idOf(iconOf(interest));
            if (icon === shown) return;
            shown = icon;
            tile.replaceChildren(createIcon(interest, 'interest-tile-icon'), ...(isButton ? [create('span', 'open-arrow')] : []));
        } };
    }

    /** One of several that can be picked. */
    function createChoice(className, name, pick) {
        const button = create('button', className);
        button.title = name;
        button.setAttribute('aria-label', name);
        button.addEventListener('click', pick);
        return button;
    }

    /**
     * The tile as a button, and what it unfolds: the colors, and the icons with a field to find more.
     * @param {string} id
     * @returns {{tile: HTMLElement, section: HTMLElement, paint: function(), close: function(): boolean}} close: whether it was open
     */
    function createEditor(id) {
        const { tile, paint: paintTile } = createTile(true), section = create('section', 'interest-look');
        const get = () => Interests.get(id);
        const colors = create('div', 'interest-colors'), icons = create('div', 'interest-icons'), input = create('input'), none = create('p', 'interest-note', 'No icon found. Try another word, or an emoji.');
        for (const [group, name] of [[colors, 'Color'], [icons, 'Icon']]) { group.setAttribute('role', 'group'); group.setAttribute('aria-label', name); }
        Object.assign(input, { id: 'interest-icon-finder', type: 'search', maxLength: 60, autocomplete: 'off', placeholder: 'Find an icon' });
        input.setAttribute('aria-label', 'Find an icon');
        none.setAttribute('role', 'status');
        section.id = 'interest-look';
        section.hidden = none.hidden = true;
        tile.title = 'Color and icon';
        tile.setAttribute('aria-label', 'Color and icon');
        tile.setAttribute('aria-controls', section.id);

        const swatches = Object.entries(COLORS).map(([color, [name]]) => {
            const swatch = createChoice('interest-swatch', name, () => Interests.update(id, { color: color === DEFAULT ? '' : color }));
            swatch.style.setProperty('--own', paperNamed(color));
            swatch.innerHTML = CHECK;
            swatch.dataset.color = color;
            return swatch;
        });
        colors.append(...swatches);

        let listed = [], timer = 0;
        function mark() {
            const interest = get(), icon = idOf(iconOf(interest)), color = colorOf(interest);
            section.style.setProperty('--own', paperOf(interest));
            for (const swatch of swatches) swatch.setAttribute('aria-pressed', String(swatch.dataset.color === color));
            const names = readNames();
            for (const button of icons.children) {
                button.setAttribute('aria-pressed', String(button.dataset.icon === icon));
                button.title = names.get(button.dataset.icon)?.name || 'Icon';
                button.setAttribute('aria-label', button.title);
            }
        }
        function list(ids) {
            if (ids.join() === listed.join()) return;
            listed = ids;
            icons.replaceChildren(...ids.map(icon => {
                // The one it has by itself goes on changing with what is in it
                const button = createChoice('interest-icon', 'Icon', () => Interests.update(id, { icon: icon === idOf(ownIconOf(get())) ? '' : icon }));
                button.dataset.icon = icon;
                button.append(IconManager.createElement({ icon_id: icon }, { className: 'interest-icon-art event-icon' }));
                return button;
            }));
        }
        function look() {
            clearTimeout(timer);
            if (section.hidden || !get()) return; // closed or deleted meanwhile
            const text = input.value.trim(), found = text ? find(text) : offer(get());
            none.hidden = found.length > 0;
            list(found);
            mark();
        }
        function show(isOpen) {
            section.hidden = !isOpen;
            tile.setAttribute('aria-expanded', String(isOpen));
            if (!isOpen) return;
            input.value = '';
            look();
            loadLabels(look);
            section.parentElement.scrollTop = 0;
        }
        input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(look, 120); });
        input.addEventListener('keydown', event => {
            if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229) return;
            event.preventDefault();
            look();
            if (input.value.trim()) icons.firstElementChild?.click();
        });
        // A phone's keyboard leaves the page so little room that the colors would fill it: the icons are what one looks for
        let room = 0;
        const watcher = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(([{ target, contentRect }]) => {
            if (contentRect.height < room) target.scrollTop += input.getBoundingClientRect().top - target.getBoundingClientRect().top - 4;
            room = contentRect.height;
        });
        input.addEventListener('focus', () => { room = 0; watcher?.observe(section.parentElement); });
        input.addEventListener('blur', () => watcher?.disconnect());
        tile.addEventListener('click', () => show(section.hidden));
        section.append(colors, input, none, icons);
        show(false);
        return { tile, section, paint() { paintTile(get()); if (!section.hidden) mark(); }, close() {
            if (section.hidden) return false;
            const hadFocus = section.contains(document.activeElement);
            show(false);
            if (hadFocus) tile.focus({ preventScroll: true });
            return true;
        } };
    }

    // ========================================
    // EVERYWHERE ELSE
    // ========================================

    /** The colors that styles need: of the one that is on, and of "My places". */
    function paint() {
        const on = Interests.selection(), { style } = document.documentElement;
        style.setProperty('--own', paperOf(on?.length === 1 ? Interests.get(on[0]) : null));
        style.setProperty('--my-places', paperOf(Interests.get(Interests.PLACES)));
    }

    /** @param {function(): Object} provider - App.state */
    function init(provider) {
        getState = provider;
        document.addEventListener('fomo:interests-changed', paint);
        paint();
    }


    return { COLORS, init, paint, paperOf, iconOf, iconOfPart, idOf, createIcon, createTile, createEditor, loadLabels, find };
})();
