const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createDocument } = require('./helpers/miniDom.cjs');
const { closedSaved, plainStars } = require('./helpers/uiHarness.cjs');

const NOW = Date.parse('2026-12-23T17:00:00Z'); // noon in New York

function setup({ userAgent = '', maxTouchPoints = 0 } = {}) {
    class FixedDate extends Date {
        constructor(...args) { super(...(args.length ? args : [NOW])); }
        static now() { return NOW; }
    }
    const document = createDocument();
    const frames = [], counted = [], toggled = [], onWindow = {}, files = new Map(), folded = [];
    class FileURL extends URL {
        static createObjectURL(blob) { files.set(`blob:${files.size}`, blob); return `blob:${files.size - 1}`; }
        static revokeObjectURL(url) { files.delete(url); }
    }
    const context = vm.createContext({
        document, console, URL: FileURL, URLSearchParams, Blob, Date: FixedDate, Intl,
        navigator: { userAgent, maxTouchPoints },
        window: {
            innerWidth: 390, innerHeight: 844, location: { hostname: 'events.test' }, __CITY__: { timezone: 'America/New_York' },
            addEventListener: (type, fn) => { onWindow[type] = fn; }, removeEventListener: type => { delete onWindow[type]; }
        },
        Analytics: { count: name => counted.push(name) },
        URLParams: { generateEventUrl: ({ id }) => `https://events.test/?event=${id}` },
        PopoverSupport: { supported: true, isOpen: el => el.dataset.open === 'true' },
        // Calls back once with what `folded` says of the text it watches: its lines, of 20px each
        getComputedStyle: () => ({ lineHeight: '20px' }),
        ResizeObserver: class {
            constructor(fn) { this.fn = fn; }
            observe(el) { Object.assign(el, { scrollHeight: 20 * (folded.at(-1) || 4) }); this.fn(); }
            disconnect() {}
        },
        TransitLines: { createNearby: venue => {
            if (!venue.station) return null;
            const line = document.createElement('p');
            line.className = 'transit-nearby';
            line.textContent = venue.station;
            return line;
        } },
        requestAnimationFrame: fn => frames.push(fn),
        IconManager: { createElement: () => document.createElement('span') },
        PreferenceUI: plainStars(document), SavedView: closedSaved(),
        DiscoveryRanking: { placeKey: () => 'place', score: () => 0 },
        FormatSelector: { isSoleSelection: () => false, toggleSole: format => toggled.push(format),
            displayName: format => ({ Service: 'Worship Service' })[format] || format },
        Motion: { slideCard() {} }
    });
    for (const [file, name] of [['core/constants.js', 'Constants'], ['core/utils.js', 'Utils'], ['core/colorUtils.js', 'ColorUtils'], ['core/formatColors.js', 'FormatColors'],
        ['core/schedule.js', 'Schedule'], ['ui/eventTimes.js', 'EventTimes'], ['ui/calendarLinks.js', 'CalendarLinks'], ['ui/popupContentBuilder.js', 'PopupContentBuilder']]) {
        vm.runInContext(`${fs.readFileSync(path.join(__dirname, '..', file), 'utf8')}\nthis.${name} = ${name};`, context);
    }
    const builder = context.PopupContentBuilder;
    context.FormatColors.configure({ Performance: ['Concert'], Gathering: ['Service'], Participatory: ['Storytime'] });
    const found = { of: undefined };
    context.Utils.configureTagKinds({ Bebop: ['Jazz'] });
    builder.init({ getFound: () => found.of, createInteractiveTagButton: tag => {
        const chip = document.createElement('button');
        chip.className = 'tag-button';
        chip.dataset.tag = tag;
        chip.textContent = tag;
        return chip;
    } });
    const occ = day => ({ start: context.Utils.parseDateInZone(day, '7pm'), end: context.Utils.parseDateInZone(day, '7pm'), originalStartTime: '7pm' });
    const event = (id, extra = {}) => ({ id, name: `Event ${id}`, description: `About ${id}`, tags: [], locationKey: 'k', occurrences: [occ('2026-12-23')], ...extra });
    // Mounts popup content the way a popup does, and runs its layout frame
    const open = (events, { venue = { name: 'Venue', address: '1 Main St' }, tagStates = {}, forced = null, view = null, lead = null, others, area = null, onOpen } = {}) => {
        const root = document.createElement('div');
        document.body.append(root);
        root.append(builder.createLocationPopupContent(venue, events, { tagStates }, new Set(),
            { getLocationInfo: () => venue, getAreaName: () => area, others, onOpen }, forced, null, view, lead));
        frames.splice(0).forEach(fn => fn());
        return root;
    };
    // A popover opens and closes from its button
    const openMenu = root => {
        const button = root.querySelector('.popup-calendar-button');
        const menu = root.querySelector('.popup-calendar-menu');
        assert.equal(button.getAttribute('popovertarget'), menu.id);
        button.addEventListener('click', () => {
            const opening = menu.dataset.open !== 'true';
            menu.dispatch('beforetoggle', { newState: opening ? 'open' : 'closed' });
            menu.dataset.open = opening;
        });
        button.click();
        return { button, menu };
    };
    return { document, builder, open, openMenu, event, occ, counted, toggled, onWindow, files, folded, context, found };
}
const cardOf = root => root.querySelector('.event-card');
const shownId = root => cardOf(root).dataset.eventId;
const rowsOf = root => root.querySelectorAll('.event-row');
const rowIds = root => rowsOf(root).map(row => row.closest('[data-event-id]').dataset.eventId);
const nameOf = root => root.querySelector('.event-card-name').childNodes[0].textContent;

test('a venue opens as the card of one event, on the color of its format, with the others below', () => {
    const { document, open, event, context } = setup();
    const root = open([event(1, { event_type: 'Concert' }), event(2), event(3, { event_type: 'Service' })], { area: 'Old Town' });
    const paper = context.FormatColors.paper('Performance');
    assert.equal(cardOf(root).style['--paper'], paper);
    assert.equal(document.documentElement.style['--card-paper'], paper, 'the grip of the sheet lies on it too');
    assert.equal(nameOf(root), 'Event 1');
    assert.equal(root.querySelector('.event-card-time').textContent, '7pmtoday');
    assert.equal(root.querySelector('.event-card-place').textContent, 'Venue · Old Town');
    assert.equal(root.querySelector('.event-card-text').innerHTML, 'About 1');
    assert.equal(root.querySelector('.event-card-more').children[0].textContent, '2 more here');
    assert.deepEqual(rowsOf(root).map(row => row.querySelector('.event-row-text').children.map(el => el.textContent)), [['Event 2', '7pm'], ['Event 3', '7pm']]);
});

test('every event on a card has its star, also the rows', () => {
    const { open, event } = setup();
    const root = open([event(1), event(2), event(3)]);
    assert.deepEqual(root.querySelectorAll('.save-toggle').map(star => star.dataset.keepId), ['1', '2', '3']);
    assert.deepEqual(root.querySelectorAll('.follow-toggle').map(button => button.dataset.keepId), ['Venue'], 'a place is followed');
    assert.ok(root.querySelectorAll('.event-row').every(row => !row.querySelector('.save-toggle')), 'a button does not hold a button');
});

test('among the saved events a card lists what else is on there as the rest of the venue', () => {
    const { open, event } = setup();
    const others = () => ({ events: [2, 3, 4, 5, 6, 7].map(id => event(id)), isShown: false, isFiltered: false, isSavedView: true, onShow() {} });
    const card = open([event(1)], { others: others() });
    const button = card.querySelector('.popup-other-events-button');
    assert.equal(button.textContent, 'Show 6 more events here');
    button.click();
    assert.equal(card.querySelector('.event-card-more h3').textContent, 'Also here');
    assert.equal(rowsOf(card).length, 4);
    card.querySelector('.event-card-more .list-part-more').click();
    assert.equal(rowsOf(card).length, 6);
});

test('pressing another event turns the card to it, with the first one among the rest', () => {
    const { document, open, event, counted } = setup();
    const chosen = [];
    const root = open([1, 2, 3].map(id => event(id)), { onOpen: event => chosen.push(event.id) });
    assert.deepEqual(counted, [], 'a card that opens by itself is not a choice');
    rowsOf(root)[1].click();
    assert.equal(shownId(root), '3');
    assert.deepEqual(rowIds(root), ['1', '2']);
    assert.equal(document.activeElement, root.querySelector('.event-card-name'));
    assert.deepEqual([chosen, counted], [[3], ['event_expand']]);
});

test('a long name is set smaller', () => {
    const { open, event } = setup();
    const size = length => ['is-long', 'is-longer'].filter(name => open([event(1, { name: 'x'.repeat(length) })]).querySelector('.event-card-name').classList.contains(name));
    assert.deepEqual([size(28), size(29), size(61)], [[], ['is-long'], ['is-longer']]);
});

test('a venue with much on lists a few events, and all of them on request', () => {
    const { document, open, event } = setup();
    const ids = count => Array.from({ length: count }, (_, i) => event(i + 1));
    assert.equal(rowsOf(open(ids(6))).length, 5, 'one more is shown rather than announced');
    const root = open(ids(9));
    assert.deepEqual(rowIds(root), ['2', '3', '4', '5']);
    root.querySelector('.event-card-more .list-part-more').click();
    assert.equal(rowsOf(root).length, 8);
    assert.equal(document.activeElement, rowsOf(root)[4], 'the button goes away and hands over the focus');
});

test('the rest of a long description waits behind a button; a short one has none', () => {
    const { document, open, event, folded } = setup();
    const more = root => root.querySelectorAll('.event-card-link').find(button => button.textContent === 'Read more');
    assert.equal(more(open([event(1)])).hidden, true);
    folded.push(5);
    const oneMore = open([event(1)]);
    assert.equal(more(oneMore).hidden, true, 'the button would take the line the text needs');
    assert.equal(oneMore.querySelector('.event-card-text').classList.contains('is-whole'), true);
    folded.push(6);
    const root = open([event(1)]);
    assert.equal(more(root).hidden, false);
    assert.equal(root.querySelector('.event-card-text').classList.contains('is-whole'), false);
    more(root).click();
    assert.equal(more(root), undefined);
    const text = root.querySelector('.event-card-text');
    assert.equal(text.classList.contains('is-open'), true);
    assert.equal(document.activeElement, text);
    assert.equal(open([event(1, { description: '' })]).querySelector('.event-card-text'), null);
});

test('the venue on a card says how to get there, and the rest on request', () => {
    const { open, event } = setup();
    const venue = { name: 'Hall', address: '1 Main St', description: 'A hall', station: 'Union St' };
    const root = open([event(1)], { venue });
    assert.equal(root.querySelector('.event-card-venue-name').childNodes[0].textContent, 'Hall');
    assert.ok(root.querySelector('.event-card-venue-name .follow-toggle'));
    assert.equal(root.querySelector('.transit-nearby').textContent, 'Union St');
    const about = root.querySelector('.event-card-about'), info = root.querySelector('.popup-info-panel');
    assert.deepEqual([info.hidden, about.getAttribute('aria-expanded'), about.getAttribute('aria-label')], [true, 'false', 'About Hall']);
    about.click();
    assert.deepEqual([info.hidden, about.getAttribute('aria-expanded')], [false, 'true'], 'one press is one change');
    root.querySelector('.event-card-venue-head').click();
    assert.equal(info.hidden, true, 'the whole row works');
    assert.equal(open([event(1)], { venue: { name: 'Hall' } }).querySelector('.event-card-about'), null, 'nothing is known about it');
});

test('a countdown moves on while the card is open', () => {
    const { builder, open, event, occ, context } = setup();
    const soon = { ...occ('2026-12-23'), start: context.Utils.parseDateInZone('2026-12-23', '12:25pm') };
    const root = open([event(1, { occurrences: [soon] })]);
    const time = root.querySelector('.event-card-time');
    assert.match(time.textContent, /^In 25 min/);
    assert.ok(time.querySelector('.is-live'));
    time.replaceChildren();
    builder.refreshTimes();
    assert.match(time.textContent, /^In 25 min/);
    root.remove();
    time.replaceChildren();
    builder.refreshTimes();
    assert.equal(time.textContent, '', 'a card that is gone is left alone');
});

test('the format chip shows the clearer name and filters by the stored one', () => {
    const { open, event, toggled } = setup();
    const service = open([event(1, { event_type: 'Service' })]).querySelector('.event-format-chip');
    const storytime = open([event(2, { event_type: 'Storytime', tags: ['Storytime', 'Family'] })]).querySelector('.event-format-chip');
    assert.deepEqual([service.textContent, service.dataset.format], ['Worship Service', 'Service']);
    service.click();
    assert.deepEqual(toggled, ['Service']);
    assert.equal(storytime.textContent, 'Storytime');
    assert.deepEqual(storytime.parentNode.children.map(chip => chip.textContent), ['Storytime', 'Family'], 'the same-named topic is not repeated');
});

test('links are named by their site, once per site', () => {
    const { open, event } = setup();
    const root = open([event(1, { urls: ['https://www.example.com/a', 'https://www.example.com/b', 'https://tickets.test/x', 'javascript:alert(1)'] })]);
    const links = root.querySelectorAll('.popup-external-link');
    assert.deepEqual(links.map(a => a.getAttribute('aria-label')), ['Event page on example.com (opens in new tab)', 'Event page on tickets.test (opens in new tab)']);
    assert.match(links[0].innerHTML, /<span>example\.com<\/span>$/, 'the name can be read');
});

test("the venue's own site leads an event's links, and shared sites come last", () => {
    const { open, event } = setup();
    const hosts = (urls, venue) => open([event(1, { urls: urls.map(host => `https://${host}/x`) })], { venue: { name: 'Hall', address: '1 Main St', ...venue } })
        .querySelectorAll('.popup-external-link').map(a => new URL(a.href).hostname);
    const urls = ['www.instagram.com', 'listings.test', 'docs.google.com', 'tickets.hall.test', 'other.test'];
    assert.deepEqual(hosts(urls, { website_url: 'https://www.hall.test/' }),
        ['tickets.hall.test', 'listings.test', 'other.test', 'www.instagram.com', 'docs.google.com']);
    assert.deepEqual(hosts(urls, { website_url: 'https://www.instagram.com/hall' }),
        ['listings.test', 'tickets.hall.test', 'other.test', 'www.instagram.com', 'docs.google.com']);
    const root = open([event(1, { urls: ['https://a.test/', 'https://b.test/'] })]);
    assert.deepEqual(root.querySelector('.popup-actions').children.map(el => el.classList[0]),
        ['popup-external-link', 'popup-calendar-button', 'popup-calendar-menu', 'popup-share-link', 'popup-external-link']);
    assert.equal(root.querySelectorAll('.popup-action-main').length, 1);
});

test('the address opens directions, in the map app of the device', () => {
    const { open, event } = setup();
    const venue = { name: 'Rock &amp; Bowl', address: '1 Main St, Town', emoji: '🎳' };
    const root = open([event(1)], { venue });
    const link = root.querySelector('.popup-directions-link');
    assert.equal(link.href, 'https://www.google.com/maps/dir/?api=1&destination=Rock%20%26%20Bowl%2C%201%20Main%20St%2C%20Town');
    assert.equal(link.getAttribute('aria-label'), 'Directions to Rock & Bowl, 1 Main St, Town (opens in new tab)');
    assert.equal(root.querySelector('.popup-info-address'), null, 'the address shows once');

    const href = device => { const page = setup(device); return page.open([page.event(1)], { venue: { name: 'Park', address: 'Park, Town' } }).querySelector('.popup-directions-link').href; };
    assert.equal(href({ userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0)', maxTouchPoints: 5 }), 'https://maps.apple.com/?daddr=Park%2C%20Town');
    assert.equal(href({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', maxTouchPoints: 5 }), 'https://maps.apple.com/?daddr=Park%2C%20Town');
    assert.match(href({ userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)' }), /^https:\/\/www\.google\.com\/maps/);
});

test('a pin that stands for an area promises no directions; a street corner does', () => {
    const { open, event } = setup();
    const root = venue => open([event(1)], { venue: { emoji: '📍', ...venue } });
    const area = root({ name: 'Old Town', address: 'Elm St & 7th Ave, Town' });
    assert.equal(area.querySelector('.popup-directions-link'), null);
    assert.equal(area.querySelector('.event-card-venue'), null, 'nor anything else about a place');
    assert.equal(area.querySelector('.event-card-place'), null);
    for (const name of ['Elm St & Oak Ave', '71 E 111th St']) {
        assert.ok(root({ name, address: `${name}, Town` }).querySelector('.popup-directions-link'), name);
    }
    assert.equal(root({ name: 'No address' }).querySelector('.popup-directions-link'), null);
});

test('the calendar menu names the date it adds and offers each calendar', async () => {
    const { document, open, openMenu, event, occ, onWindow, files } = setup();
    const later = { ...event(1), occurrences: [occ('2026-12-23'), occ('2026-12-30')], matching_occurrences: [occ('2026-12-30')] };
    const root = open([later, event(2)]);
    const { button, menu } = openMenu(root);
    assert.equal(button.getAttribute('aria-expanded'), 'true');
    assert.equal(menu.querySelector('.popup-calendar-date').textContent, 'Adds Dec 30, 7pm');
    const [google, file] = menu.querySelectorAll('.popup-calendar-option');
    assert.equal(new URL(google.href).searchParams.get('dates'), '20261231T000000Z/20261231T020000Z');
    assert.equal(new URL(google.href).searchParams.get('location'), 'Venue, 1 Main St');
    assert.match(new URL(google.href).searchParams.get('details'), /About 1.*https:\/\/events\.test\/\?event=1$/s);
    assert.equal(file.download, 'event-1-20261230.ics');
    assert.match(await files.get(file.href).text(), /^BEGIN:VCALENDAR\r\n[^]*SUMMARY:Event 1\r\n/);
    assert.equal(files.get(file.href).type, 'text/calendar;charset=utf-8');

    // Using the menu or its empty parts leaves the card open
    menu.querySelector('.popup-calendar-date').click();
    assert.equal(menu.dataset.open, 'true');
    assert.equal(shownId(root), '1');
    google.click();
    assert.equal(menu.dataset.open, 'false');
    assert.equal(shownId(root), '1');

    // Escape closes the menu alone and puts focus back
    button.click();
    menu.querySelector('.popup-calendar-option').focus();
    const escape = { key: 'Escape', preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; } };
    onWindow.keydown(escape);
    assert.deepEqual([escape.prevented, escape.stopped, menu.dataset.open], [true, true, 'false']);
    assert.equal(document.activeElement, button);
    assert.deepEqual(Object.keys(onWindow), [], 'a closed menu listens to nothing');
});

test('a menu that goes away with its popup stops listening for Escape', () => {
    const { open, openMenu, event, onWindow } = setup();
    const root = open([event(1)]);
    openMenu(root);
    root.remove();
    const escape = { key: 'Escape', preventDefault: () => assert.fail('not ours'), stopPropagation: () => assert.fail('not ours') };
    onWindow.keydown(escape);
    assert.deepEqual(Object.keys(onWindow), []);
});

test('an online event sends nobody to the organizer, unless people can also come', () => {
    const place = extra => {
        const page = setup();
        const { menu } = page.openMenu(page.open([page.event(1, extra)]));
        return new URL(menu.querySelector('.popup-calendar-option').href).searchParams.get('location');
    };
    assert.equal(place({ tags: ['Virtual'] }), 'Online');
    assert.equal(place({ tags: ['Virtual'], description: 'Join in person or on Zoom' }), 'Venue, 1 Main St');
    assert.equal(place({ tags: ['Jazz'] }), 'Venue, 1 Main St');
});

test('text from a listing is never markup in a link', () => {
    const { open, event } = setup();
    const root = open([event(1)], { venue: { name: 'Venue', address: '1 <img src=x onerror=alert(1)> St' } });
    const html = root.querySelector('.popup-directions-link').innerHTML;
    assert.doesNotMatch(html, /<img/);
    assert.match(html, /&lt;img/);
});

test('an event that is over has no calendar button, and the native apps no file', () => {
    let page = setup();
    assert.equal(page.open([page.event(1, { occurrences: [page.occ('2026-12-20')] })]).querySelector('.popup-calendar-button'), null);
    page = setup({ userAgent: 'Safari/604.1 FomoApp/1.0' });
    const { menu } = page.openMenu(page.open([page.event(1)]));
    assert.deepEqual(menu.querySelectorAll('.popup-calendar-option').map(a => a.getAttribute('aria-label')), ['Google Calendar (opens in new tab)']);
});

test('a venue link must be http or https', () => {
    const { open, event } = setup();
    const venue = { name: 'Venue', website_urls: ['javascript:alert(1)', 'https://www.example.com/', 'data:text/html,x'] };
    const links = info => open([event(1)], { venue: info }).querySelectorAll('.popup-info-links a').map(a => a.href);
    assert.deepEqual(links(venue), ['https://www.example.com/']);
    // The export gives a venue with one site website_url alone
    assert.deepEqual(links({ name: 'Venue', website_url: 'https://one.test/' }), ['https://one.test/']);
    assert.deepEqual(links({ name: 'Venue', website_url: 'javascript:alert(1)' }), []);
});

test('names and descriptions are written as escaped HTML or plain text', () => {
    const { open, event } = setup();
    const markup = '<img src=x onerror=alert(1)>';
    const root = open([event(1, { name: markup, description: `**Free** ${markup}` }), event(2, { name: markup })], { venue: { name: `A &amp; B ${markup}` } });
    assert.equal(nameOf(root), markup);
    assert.equal(root.querySelector('.event-card-text').innerHTML, '<strong>Free</strong> &lt;img src=x onerror=alert(1)&gt;');
    assert.equal(rowsOf(root)[0].querySelector('.event-row-text').children[0].textContent, markup);
    assert.equal(root.querySelector('.event-card-venue-name').childNodes[0].textContent, `A & B ${markup}`);
});

test('it says when it comes again; more dates wait behind a button that hands over focus', () => {
    const { document, open, event, occ } = setup();
    const lines = root => root.querySelectorAll('.event-card-dates').map(line => line.textContent);
    assert.deepEqual(lines(open([event(1)])), [], 'once');
    assert.deepEqual(lines(open([event(1, { occurrences: ['2026-12-23', '2026-12-26', '2027-01-04'].map(occ) })])), ['Also Sat, Dec 26 and Mon, Jan 4']);

    const root = open([event(1, { occurrences: ['2026-12-16', '2026-12-23', '2026-12-30', '2027-01-06', '2027-01-13'].map(occ), matching_occurrences: [occ('2026-12-23')] })]);
    assert.deepEqual(lines(root), ['Wednesdays, 3 more dates']);
    const more = root.querySelector('.event-card-dates .event-card-link');
    more.focus();
    more.click();
    const all = root.querySelector('.event-card-dates');
    assert.equal(all.textContent, 'Dec 23: 7pm; Dec 30: 7pm; Jan 6: 7pm; Jan 13: 7pm');
    assert.equal(document.activeElement, all);
});

test('a rebuild keeps the chosen event, what was unfolded, the scroll and the focus', () => {
    const { document, builder, open, event } = setup();
    const venue = { name: 'Venue', address: '1 Main St', description: 'A venue' };
    const events = [1, 2, 3].map(id => event(id, { tags: ['Jazz'] }));
    const root = open(events, { venue });
    rowsOf(root)[1].click();
    root.querySelector('.event-card-about').click();
    root.querySelector('.event-card-scroll').scrollTop = 120;
    root.querySelector('[data-tag="Jazz"]').focus();

    const view = builder.readView(root);
    root.remove();
    const rebuilt = open(events, { venue, view, lead: 2 });
    builder.restoreFocus(rebuilt, view);
    assert.equal(shownId(rebuilt), '3', 'the event on the marker has changed, the card has not');
    assert.equal(rebuilt.querySelector('.popup-info-panel').hidden, false);
    assert.equal(rebuilt.querySelector('.event-card-scroll').scrollTop, 120);
    assert.equal(document.activeElement.dataset.tag, 'Jazz');

    // The chip is gone from the next one
    const next = builder.readView(rebuilt);
    rebuilt.remove();
    const last = open(events.map(event => ({ ...event, tags: [] })), { venue, view: next });
    builder.restoreFocus(last, next);
    assert.equal(document.activeElement, last.querySelector('.event-card-name'), 'focus stays in the popup');
});

test('the card of an event opened from the list stays where it is scrolled to when it is built anew', () => {
    const { builder, open, event } = setup();
    const events = [event(1), event(2)], root = open(events, { forced: 2 });
    root.querySelector('.event-card-scroll').scrollTop = 120;
    const scrolled = forced => open(events, { forced, view: builder.readView(root) }).querySelector('.event-card-scroll').scrollTop;
    assert.equal(scrolled(2), 120, 'following its place or saving an event is no reason to go to the top');
    assert.notEqual(scrolled(1), 120, 'another event starts at the top');
});

test('a card nobody turned follows the marker, and starts folded', () => {
    const { builder, open, event } = setup();
    const venue = { name: 'Venue', description: 'A venue' }, events = [event(1), event(2)];
    const root = open(events, { venue });
    root.querySelector('.event-card-about').click();
    const rebuilt = open(events, { venue, view: builder.readView(root), lead: 2 });
    assert.equal(shownId(rebuilt), '2');
    assert.equal(rebuilt.querySelector('.popup-info-panel').hidden, true);
});

test("the marker's event is on the card while it passes the tag filters", () => {
    const { open, event } = setup();
    const ids = root => [shownId(root), ...rowIds(root)];
    const events = [1, 2, 3, 4, 5].map(id => event(id, { tags: [id === 4 ? 'Trivia' : 'Jazz'] }));
    assert.deepEqual(ids(open(events)), ['1', '2', '3', '4', '5']);
    assert.deepEqual(ids(open(events, { lead: 4 })), ['4', '1', '2', '3', '5']);
    assert.deepEqual(ids(open(events, { lead: 4, forced: 5 })), ['5', '1', '2', '3', '4'], 'a search result goes before it');
    assert.deepEqual(ids(open(events, { lead: 4, tagStates: { Jazz: 'selected' } })), ['1', '2', '3', '5', '4']);
    const mixed = [event(1), event(2, { section: 'Ongoing' }), event(3)];
    assert.deepEqual(ids(open(mixed)), ['1', '3', '2'], 'those of its section come next');
    assert.deepEqual(ids(open(mixed, { lead: 2 })), ['2', '1', '3']);
});

test('focus outside the popup is left alone by a rebuild', () => {
    const { document, builder, open, event } = setup();
    const input = document.createElement('input');
    document.body.append(input);
    const root = open([event(1)]);
    input.focus();
    const view = builder.readView(root);
    assert.equal(view.focus, null);
    builder.restoreFocus(open([event(1)], { view }), view);
    assert.equal(document.activeElement, input);
});

test('a card offers the events that the dates and filters leave out', () => {
    const { open, event, occ, document } = setup();
    let shown = 0;
    const others = extra => ({ events: [event(3, { occurrences: [occ('2027-01-09')] }), event(2, { occurrences: [occ('2026-12-01'), occ('2026-12-30')] })],
        isShown: false, isFiltered: false, onShow: () => shown++, ...extra });
    const root = open([event(1)], { others: others() });
    const button = root.querySelector('.popup-other-events-button');
    assert.equal(button.textContent, 'Show 2 more events at other times');
    button.click();
    assert.deepEqual([rowIds(root), shown], [['2', '3'], 1], 'soonest first');
    assert.match(rowsOf(root)[0].querySelector('.event-row-text').children[1].textContent, /Dec 30, 7pm/, 'by the next date');
    assert.equal(document.activeElement.textContent, 'At other times');
    assert.equal(root.querySelector('.popup-other-events-button'), null);

    assert.deepEqual(rowIds(open([event(1)], { others: others({ isShown: true }) })), ['2', '3'], 'a rebuild keeps them');
    assert.equal(open([event(1)], { others: { events: [] } }).querySelector('.popup-other-events-button'), null);
});

test('a venue where nothing matches has a card of its own, which turns to an event', () => {
    const { document, open, event, counted } = setup();
    const others = { events: [event(2), event(3)], isShown: false, isFiltered: true, onShow() {} };
    const root = open([], { others, venue: { name: 'Hall', address: '1 Main St', description: 'A hall' } });
    const card = root.querySelector('.venue-card');
    assert.equal(card.querySelector('.venue-card-name').childNodes[0].textContent, 'Hall');
    assert.equal(card.querySelector('.venue-card-empty').textContent, 'No events here match these dates and filters.');
    assert.ok(card.querySelector('.popup-directions-link'));
    assert.equal(card.querySelector('.popup-info-description').textContent, 'A hall');
    const button = card.querySelector('.popup-other-events-button');
    assert.equal(button.textContent, 'Show 2 more events outside these dates and filters');
    button.click();
    others.isShown = true;
    rowsOf(root)[1].click();
    assert.deepEqual([card.classList.contains('venue-card'), card.classList.contains('event-card')], [false, true]);
    assert.equal(shownId(root), '3');
    assert.deepEqual(rowIds(root), ['2'], 'it is not listed twice');
    assert.equal(document.activeElement, root.querySelector('.event-card-name'));
    assert.deepEqual(counted, ['event_expand']);
});

test('the tags that an interest wants come first, with what is above them and its words', () => {
    const { open, event, found } = setup();
    const chips = () => open([event(1, { tags: ['Chess', 'Bebop', 'Food'], display_tags: ['Chess', 'Bebop', 'Food'], event_type: 'Concert' })])
        .querySelector('.popup-tags-container').children.map(chip => [chip.textContent, 'wanted' in chip.dataset]);
    assert.deepEqual(chips(), [['Concert', false], ['Chess', false], ['Bebop', false], ['Food', false]]);
    found.of = { tags: ['Free', 'Jazz', 'Food'], words: ['“swing”'], paperOf: wanted => `paper of ${wanted}` };
    assert.deepEqual(chips(), [['Concert', false], ['Free', true], ['Bebop', true], ['Food', true], ['“swing”', true], ['Chess', false]]);
});
