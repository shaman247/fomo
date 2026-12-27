/**
 * Motion Module
 *
 * An animation shows where something came from. So these move, and nothing else does:
 * - What opens over the page comes a few pixels from the side of what opened it: the desktop
 *   popup (here), menus, the calendar, dialogs and messages (motion.css)
 * - The list slides in from its edge and back to it (sheet.css)
 * - The next card slides in from the side it lies on
 * - The map travels to a place
 * What changes in place changes at once: rows, the title, what unfolds inside a card or a
 * menu. So does what closes, except the list. A press shows on every button (motion.css).
 *
 * Nothing here plays when the visitor prefers reduced motion, and nothing waits
 * for an animation: everything is in its final place from the start.
 *
 * @module Motion
 */
const Motion = (() => {
    // --ease-settle and --arrive in variables.css
    const EASE = 'cubic-bezier(0.2, 0.8, 0.2, 1)', ARRIVE_MS = 180;

    /** How long the map takes to a place nearby. */
    const MAP_MS = 300;

    function play(el, from) {
        if (!el?.animate || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
        el.animate([{ transform: from, opacity: 0 }, { transform: 'none', opacity: 1 }], { easing: EASE, duration: ARRIVE_MS });
    }

    /** The desktop popup comes up from its marker. */
    function openPopup(popup) {
        play(popup?.getElement()?.querySelector('.maplibregl-popup-content'), 'translateY(8px)');
    }

    /** The next event comes from the right, the previous one from the left. */
    function slideCard(card, direction) {
        play(card, `translateX(${direction * 32}px)`);
    }

    return { MAP_MS, openPopup, slideCard };
})();
