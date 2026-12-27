/**
 * The two buttons for keeping something: the star, which saves an event, and Follow, which
 * shows what is on at a place from now on. SavedView shows the saved events, and
 * DiscoveryRanking keeps them. The places are an interest, "My places" (Interests), as are tags
 * and words.
 */
const PreferenceUI = (() => {
    const LIST_FULL = 'You have saved as much as fits. Remove something to add more.';
    // The app font has no star. On a square of 24
    const STAR_PATH = 'M12 2.4l2.95 6.2 6.75.9-4.95 4.7 1.25 6.75L12 17.6l-6 3.35 1.25-6.75L2.3 9.5l6.75-.9z';

    const THIS_VISIT = 'only: this browser does not let the page save anything.';

    const isSaved = ({ id }) => DiscoveryRanking.stance('event', String(id)) === 1;

    function setPressed(button, isOn, action) {
        button.setAttribute('aria-pressed', String(isOn));
        button.setAttribute('aria-label', action);
        button.title = action;
    }

    function createToggle(className, id, name, press) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = className;
        Object.assign(button.dataset, { keepId: id, keepName: name });
        button.addEventListener('click', event => { event.stopPropagation(); press(); });
        return button;
    }

    // ========================================
    // SAVING AN EVENT
    // ========================================

    function paintStar(star) {
        const { keepId: id, keepName: name } = star.dataset, isOn = isSaved({ id });
        setPressed(star, isOn, isOn ? `Remove ${name} from your saved events` : `Save ${name}`);
    }

    function save({ id, name, location }) {
        if (isSaved({ id })) { DiscoveryRanking.remove('event', String(id)); return; }
        const isFirst = !SavedView.hasAny();
        if (!DiscoveryRanking.set('event', String(id), [name, location].filter(Boolean).join(' — '), 1)) ToastNotifier.showToast(LIST_FULL, 'info', 4000);
        // Where it went. Later the number on the button says it
        else if (isFirst && !SavedView.isOpen()) ToastNotifier.showToast('Event saved', 'info', 5000, { label: 'Show saved events', run: SavedView.open });
        else if (!DiscoveryRanking.canPersist()) ToastNotifier.showToast(`Saved for this visit ${THIS_VISIT}`, 'info', 5000);
    }

    function createStar(event) {
        const star = createToggle('save-toggle', event.id, event.name, () => save(event));
        star.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${STAR_PATH}"/></svg>`;
        paintStar(star);
        return star;
    }

    // ========================================
    // FOLLOWING A PLACE
    // ========================================

    function paintFollow(button) {
        const { keepId: id, keepName: name } = button.dataset, isOn = Interests.isFollowed(Number(id));
        setPressed(button, isOn, isOn ? `Stop following ${name}` : `Follow ${name}`);
        button.textContent = isOn ? 'Following' : 'Follow';
    }

    function follow(id, name) {
        if (Interests.isFollowed(id)) { Interests.unfollow(id); return; }
        const isFirst = !Interests.followed().length;
        if (!Interests.follow({ id, name })) ToastNotifier.showToast(LIST_FULL, 'info', 4000);
        else if (isFirst) ToastNotifier.showToast(`Following ${name}`, 'info', 6000, { label: 'Show my places', run: () => OwnRow.show([Interests.PLACES]) });
        else if (!Interests.canPersist()) ToastNotifier.showToast(`Following it for this visit ${THIS_VISIT}`, 'info', 5000);
    }

    /** @returns {HTMLElement|string} '' for a place that cannot be told from others later on */
    function createFollowButton({ id, name, short_name: shortName }) {
        if (!Number.isSafeInteger(id)) return '';
        const label = Utils.formatPlain(shortName || name || ''), button = createToggle('follow-toggle', id, label, () => follow(id, label));
        paintFollow(button);
        return button;
    }

    function init() {
        const paint = (type, selector, paintOne) => document.addEventListener(type, () => document.querySelectorAll(selector).forEach(paintOne));
        paint('fomo:preferences-changed', '.save-toggle', paintStar);
        paint('fomo:interests-changed', '.follow-toggle', paintFollow);
    }

    return { init, createStar, createFollowButton, isSaved, STAR_PATH };
})();
