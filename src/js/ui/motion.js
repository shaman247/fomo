/**
 * Motion Module
 *
 * Short movements that answer what the visitor just did: a popup grows out of
 * its marker, a ring leads the eye to the marker a row or popup is about, rows
 * arrive as the list opens. What a press does is plain CSS (motion.css).
 *
 * Nothing here plays when the visitor prefers reduced motion, and nothing waits
 * for an animation: everything is in its final place from the start.
 *
 * @module Motion
 */
const Motion = (() => {
    // --ease-settle in variables.css
    const EASE = 'cubic-bezier(0.2, 0.8, 0.2, 1)';

    // Rows that arrive one after another; more than fit on a screen
    const REVEALED_ROWS = 14;

    let ring = null; // the ring now spreading, { el, stop }

    function play(el, frames, options) {
        if (!el?.animate || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return null;
        return el.animate(frames, { easing: EASE, ...options });
    }

    /** One ring spreading from a location on the map. It stays there while the map moves. */
    function ping(locationKey) {
        const map = MapManager.getMap(), at = Utils.parseLocationKey(locationKey);
        ring?.stop();
        if (!map || !at) return;
        const el = document.createElement('div');
        el.className = 'marker-ring';
        const place = () => {
            const { x, y } = map.project([at.lng, at.lat]);
            el.style.left = `${x}px`;
            el.style.top = `${y}px`;
        };
        map.getCanvasContainer().append(el);
        const animation = play(el, [{ transform: 'scale(0.7)', opacity: 0.95 }, { transform: 'scale(2.6)', opacity: 0 }], { duration: 700 });
        const mine = ring = {
            stop() {
                map.off('move', place);
                el.remove();
                if (ring === mine) ring = null;
            }
        };
        if (!animation) return mine.stop();
        place();
        map.on('move', place);
        animation.onfinish = mine.stop;
    }

    /** The desktop popup grows out of its marker. */
    function openPopup(popup) {
        play(popup?.getElement()?.querySelector('.maplibregl-popup-content'),
            [{ transform: 'translateY(14px) scale(0.93)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 200 });
    }

    /** The first rows of a list that has just opened. */
    function revealRows(container) {
        [...(container?.querySelectorAll('.list-view-scroll > div') || [])].slice(0, REVEALED_ROWS).forEach((row, i) => play(row,
            [{ opacity: 0, transform: 'translateY(10px)' }, { opacity: 1, transform: 'none' }],
            { duration: 260, delay: 40 + i * 22, fill: 'backwards' }));
    }

    /** Details that unfold under a title. */
    function unfold(el) {
        play(el, [{ opacity: 0, transform: 'translateY(-4px)' }, { opacity: 1, transform: 'none' }], { duration: 200 });
    }

    /** A card that turns to another event: its block of color is laid down, and the picture lands in it. */
    function turnCard(head) {
        play(head, [{ clipPath: 'inset(0 100% 0 0)' }, { clipPath: 'inset(0)' }], { duration: 260 });
        play(head.firstElementChild, [{ transform: 'translateX(40px)', opacity: 0 }, { transform: 'none', opacity: 1 }], { duration: 380 });
    }

    return { ping, openPopup, revealRows, unfold, turnCard };
})();
