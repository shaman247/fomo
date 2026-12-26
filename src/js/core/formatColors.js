/** One flat paper color for each family of formats. Type membership comes from the exported taxonomy. */
const FormatColors = (() => {
    // OKLCH [lightness, chroma, hue], all light enough for dark ink. The same colors are
    // --paper-<family> in css/variables.css, for what is drawn before this runs; a test compares them.
    const PAPERS = Object.freeze({ Performance: [.755, .135, 32], Social: [.775, .13, 345], Participatory: [.86, .15, 92],
        Outing: [.8, .13, 148], Browsable: [.8, .1, 215], Gathering: [.77, .1, 275], Other: [.77, .035, 80] });
    const dotChroma = .18; // of the dark map's dots, which blend their hues (DotDensityLayer)
    let categories = new Map();
    const colors = new Map();
    const known = category => Object.hasOwn(PAPERS, category) ? category : 'Other';
    function configure(formats = {}) {
        categories = new Map(Object.entries(formats).flatMap(([category, types]) => types.map(type => [type, known(category)])));
    }
    const categoryFor = event => categories.get(event?.event_type) || 'Other';
    function hex(lightness, chroma, hue) {
        const key = `${lightness}|${chroma}|${hue}`;
        if (!colors.has(key)) colors.set(key, ColorUtils.oklchToHex(lightness, chroma, hue));
        return colors.get(key);
    }
    const paper = category => hex(...PAPERS[known(category)]);
    const paperOf = event => paper(categoryFor(event));
    // The papers are too pale for dots on a light map
    function dotColor(category, theme = Utils.getCurrentTheme()) {
        const [lightness, chroma, hue] = PAPERS[known(category)];
        return theme === 'dark' ? paper(category) : hex(lightness - .2, chroma * 1.15, hue);
    }
    function dotExpression(theme = Utils.getCurrentTheme()) {
        return ['match', ['get', 'formatCategory'],
            ...Object.keys(PAPERS).flatMap(category => [category, dotColor(category, theme)]), dotColor('Other', theme)];
    }
    // Circular components let overlapping dark-map dots blend without a red/0° seam.
    function direction(category) {
        const name = known(category), hue = PAPERS[name][2] * Math.PI / 180;
        return name === 'Other' ? [0, 0] : [Math.cos(hue), Math.sin(hue)];
    }
    return { PAPERS, configure, categoryFor, paper, paperOf, dotColor, dotExpression, direction, dotChroma };
})();
