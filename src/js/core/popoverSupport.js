/**
 * Popover API guard + fallback (BL97).
 *
 * WebKit before Safari 17 (iOS 16) has no Popover API: `:popover-open` is an invalid
 * selector there, so `el.matches(':popover-open')` throws a SyntaxError — that aborted
 * app init from FormatSelector.updateCounts. Without the API the `popover` attribute is
 * also inert, so the selector panels would render permanently and their buttons would
 * do nothing. On those browsers this module hides `[popover]` elements until opened and
 * wires `popovertarget` buttons, Escape and outside clicks, dispatching the same
 * `beforetoggle` event (with `newState`) the selectors already listen for.
 */
const PopoverSupport = (() => {
    const supported = typeof HTMLElement !== 'undefined'
        && Object.prototype.hasOwnProperty.call(HTMLElement.prototype, 'popover');
    const OPEN_CLASS = 'popover-fallback-open';

    function isOpen(el) {
        if (!el) return false;
        if (!supported) return el.classList.contains(OPEN_CLASS);
        try { return el.matches(':popover-open'); } catch (_) { return el.classList.contains(OPEN_CLASS); }
    }

    function fire(el, newState) {
        const event = new Event('beforetoggle');
        event.newState = newState;
        event.oldState = newState === 'open' ? 'closed' : 'open';
        el.dispatchEvent(event);
    }
    function show(el) {
        if (isOpen(el)) return;
        document.querySelectorAll(`[popover].${OPEN_CLASS}`).forEach(other => { if (other !== el) hide(other); });
        fire(el, 'open');
        el.classList.add(OPEN_CLASS);
    }
    function hide(el) {
        if (!isOpen(el)) return;
        fire(el, 'closed');
        el.classList.remove(OPEN_CLASS);
    }

    if (!supported && typeof document !== 'undefined') {
        document.documentElement.classList.add('no-popover');
        document.addEventListener('click', event => {
            const trigger = event.target.closest?.('[popovertarget]');
            if (trigger) {
                const target = document.getElementById(trigger.getAttribute('popovertarget'));
                if (target) {
                    event.preventDefault();
                    if (isOpen(target)) hide(target); else show(target);
                    return;
                }
            }
            document.querySelectorAll(`[popover].${OPEN_CLASS}`).forEach(el => {
                if (!el.contains(event.target)) hide(el);
            });
        });
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') document.querySelectorAll(`[popover].${OPEN_CLASS}`).forEach(hide);
        });
    }

    return {
        supported, isOpen,
        show: el => { if (!supported) show(el); else if (!isOpen(el)) el.showPopover(); },
        hide: el => { if (!supported) hide(el); else if (isOpen(el)) el.hidePopover(); }
    };
})();
