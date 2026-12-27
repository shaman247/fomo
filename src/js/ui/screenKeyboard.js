/**
 * How much of the page the on-screen keyboard covers, as --keyboard-inset on the root.
 *
 * Phones lay the keyboard over the page without telling the layout: what is fixed to the
 * bottom stays behind it. The sheet, the phone's list of filters and the dialogs end above
 * it with this. The Android app makes its window smaller instead, so there it stays at 0.
 */
const ScreenKeyboard = (() => {
    /** The browser's own bars also cover some of the page, but never this much (px). */
    const LEAST_HEIGHT = 120;

    /**
     * @param {number} pageHeight - Height of the layout. Not window.innerHeight, which Safari
     *   makes smaller by what it has scrolled the page for the keyboard
     * @param {{height: number, offsetTop: number, scale: number}} view - window.visualViewport
     * @returns {number} px covered at the bottom
     */
    function coveredHeight(pageHeight, view) {
        // A page that is pinched larger shows less of itself, too
        if (view.scale > 1.01) return 0;
        const covered = Math.round(pageHeight - view.height - view.offsetTop);
        return covered >= LEAST_HEIGHT ? covered : 0;
    }

    function init() {
        const view = window.visualViewport;
        if (!view) return;
        let shown = 0;
        const update = () => {
            const covered = coveredHeight(document.documentElement.clientHeight, view);
            if (covered !== shown) {
                shown = covered;
                document.documentElement.style.setProperty('--keyboard-inset', `${covered}px`);
            }
            // Safari scrolled the page to show the field, top bar and all. It is in view
            // without that, now that there is room above the keyboard.
            if (window.scrollY > 0) requestAnimationFrame(() => window.scrollTo(0, 0));
        };
        view.addEventListener('resize', update);
        view.addEventListener('scroll', update);
    }

    return { init, coveredHeight };
})();
