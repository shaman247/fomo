/**
 * Favorites as a calendar that calendar apps follow: the panel under the lists in the
 * Favorites dialog.
 *
 * Off until someone turns it on. Then the ids of saved events and places go to
 * api/calendar.php, which answers with a token for the calendar's address and a key for
 * changing it. Both stay in this browser. Every later change to Favorites is sent too.
 */
const FavoritesCalendar = (() => {
    const STORE = 'fomoCalendar', SEND_DELAY_MS = 1500, REFRESH_MS = 60 * 60 * 1000;
    const PLACE_DAYS = 30; // as in pages/calendar_store.php
    const ALERTS = [['', 'Never'], ['30', '30 minutes before'], ['60', '1 hour before'], ['180', '3 hours before'], ['1440', '1 day before']];
    const OFFLINE = 'Could not reach the server. Your calendar will catch up the next time you open the map.';
    const FAILURES = { 404: 'This calendar was turned off. You can make a new one.', 429: 'That was a lot of changes. Your calendar will catch up later.' };

    let panel, status, timer;
    let sending = Promise.resolve();

    const read = () => { try { return JSON.parse(localStorage.getItem(STORE)); } catch { return null; } };
    const write = value => { try { value ? localStorage.setItem(STORE, JSON.stringify(value)) : localStorage.removeItem(STORE); } catch { /* storage is off */ } };
    const plural = (n, word) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;
    const say = text => { status.textContent = text; status.hidden = !text; };

    // ---- What is sent ----

    function favorites() {
        const ids = (type, pattern) => DiscoveryRanking.entries().filter(e => e.type === type && e.stance === 1)
            .map(e => Number(pattern.exec(e.id)?.[1])).filter(Boolean).sort((a, b) => a - b);
        return { events: ids('event', /^(\d+)$/), places: ids('place', /^id:(\d+)$/) };
    }

    async function post(body) {
        const response = await fetch('api/calendar.php', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        if (!response.ok) throw Object.assign(new Error(`calendar: ${response.status}`), { status: response.status });
        return response.json();
    }

    /**
     * Sends Favorites when they differ from what the calendar holds, one request at a time.
     * @param {Object} [settings] - {withPlaces, alert}; makes the calendar if there is none
     * @param {boolean} [isRefresh] - Send the same again: its number of dates changes with the days
     */
    function send(settings, isRefresh = false) {
        sending = sending.catch(() => {}).then(async () => {
            const current = read();
            if (!current && !settings) return;
            const { withPlaces = false, alert = null } = { ...current, ...settings };
            const wanted = { ...favorites(), withPlaces, alert }, sent = JSON.stringify(wanted);
            if (!isRefresh && current?.sent === sent) return;
            const { token, key, dates, total, atPlaces } = await post({ action: 'save', token: current?.token, key: current?.key, ...wanted });
            write({ token, key, withPlaces, alert, sent, dates, total, atPlaces, places: wanted.places.length, sentAt: Date.now() });
        });
        return sending;
    }

    function sendSoon() {
        if (!read()) return;
        clearTimeout(timer);
        timer = setTimeout(() => send().then(draw, failed), SEND_DELAY_MS);
    }

    function failed(error) {
        if (error?.status === 404) write(null);
        say(FAILURES[error?.status] || OFFLINE);
        draw();
    }

    // ---- The panel ----

    function el(tag, props = {}, ...children) {
        const { key, ...rest } = props;
        const node = Object.assign(document.createElement(tag), rest);
        if (key) node.dataset.key = key; // finds the focused control again after drawing
        node.append(...children);
        return node;
    }

    function draw() {
        const current = read(), { events, places } = favorites();
        panel.hidden = !current && !events.length && !places.length; // nothing to put in a calendar yet
        const focused = panel.contains(document.activeElement) ? document.activeElement.dataset.key : null;
        const icon = el('span', { textContent: '📅' });
        icon.setAttribute('aria-hidden', 'true');
        const summary = el('summary', { key: 'summary' }, icon, current ? 'Your calendar follows your favorites' : 'Put your favorites in your calendar');
        const body = el('div', { className: 'calendar-feed-body' });
        if (panel.open) body.append(...(current ? controls(current) : introduction()));
        panel.replaceChildren(summary, body);
        if (focused) (panel.querySelector(`[data-key="${focused}"]`) || summary).focus();
    }

    const change = settings => { say(''); send(settings).then(draw, failed); };
    const row = (...children) => el('div', { className: 'calendar-feed-actions' }, ...children);
    const button = (key, textContent, onclick) => el('button', { type: 'button', key, textContent, onclick });
    const small = textContent => el('p', { className: 'calendar-feed-small', textContent });

    function introduction() {
        return [
            el('p', { textContent: 'Your calendar app can follow your saved events. When you save or remove one, or its time changes, your calendar catches up by itself, usually within a day.' }),
            small('This keeps a list of your saved events and places on our server, without your name. Anyone who has the calendar’s link can see what is in it.'),
            row(button('on', 'Make my calendar', () => change({})))
        ];
    }

    function controls(current) {
        const address = `${location.host}/calendar/${current.token}.ics`;
        const link = (key, textContent, href, props) => el('a', { key, textContent, href, ...props });
        // The apps' web views don't open webcal: links; there the address is copied
        const openers = navigator.userAgent.includes('FomoApp') ? [] : [
            link('open', 'Open in calendar app', `webcal://${address}`),
            link('google', 'Google Calendar', `https://calendar.google.com/calendar/render?cid=${encodeURIComponent(`webcal://${address}`)}`, { target: '_blank', rel: 'noopener' })
        ];
        const places = el('input', { type: 'checkbox', key: 'places', checked: current.withPlaces, disabled: !current.places && !current.withPlaces,
            onchange: e => change({ withPlaces: e.target.checked }) });
        const alert = el('select', { key: 'alert', onchange: e => change({ alert: e.target.value ? Number(e.target.value) : null }) },
            ...ALERTS.map(([value, textContent]) => el('option', { value, textContent, selected: value === String(current.alert ?? '') })));
        const held = current.total > current.dates ? `The next ${plural(current.dates, 'date')} of ${current.total.toLocaleString('en-US')} are in it.`
            : current.dates ? `${plural(current.dates, 'date')} in it now.` : 'Nothing in it yet: save an event with its star.';
        return [
            el('p', { textContent: held }),
            row(...openers, button('copy', 'Copy link', () => copy(`${location.protocol}//${address}`))),
            el('label', { className: 'calendar-feed-check' }, places, el('span', {}, 'Also everything at my saved places',
                el('small', { textContent: current.places ? `${plural(current.atPlaces, 'more date')} at ${plural(current.places, 'place')} in the next ${PLACE_DAYS} days` : 'You have no saved places yet' }))),
            el('label', { className: 'calendar-feed-alert' }, el('span', { textContent: 'Remind me' }), alert),
            small('Some calendar apps, such as Google Calendar, leave these reminders out and use the ones you set there.'),
            row(button('off', 'Turn off', turnOff))
        ];
    }

    async function copy(address) {
        try {
            await navigator.clipboard.writeText(address);
            say('Link copied. Add it in your calendar app as a subscription.');
        } catch {
            say(address);
        }
    }

    async function turnOff() {
        const { token, key } = read() || {};
        try {
            await post({ action: 'delete', token, key });
        } catch (error) {
            if (error.status !== 404) { say('Could not reach the server, so the calendar is still on. Try again later.'); return; }
        }
        write(null);
        say('Turned off. The calendar is deleted from our server; you can now remove it from your calendar app.');
        draw();
    }

    /** Call after PreferenceUI.init(), which makes the dialog. */
    function init() {
        const dialog = document.getElementById('interests-dialog');
        if (!dialog || !DiscoveryRanking.canPersist()) return;
        panel = el('details', { id: 'calendar-feed' });
        status = el('p', { id: 'calendar-feed-status', hidden: true });
        status.setAttribute('role', 'status');
        panel.addEventListener('toggle', () => {
            draw();
            if (panel.open && Date.now() - (read()?.sentAt || Infinity) > REFRESH_MS) send(null, true).then(draw, () => {});
        });
        dialog.querySelector('#interests-entries').after(panel, status);
        dialog.addEventListener('close', () => say(''));
        document.addEventListener('fomo:preferences-changed', () => { draw(); sendSoon(); });
        draw();
        sendSoon(); // what an earlier visit could not send
    }

    return { init };
})();
