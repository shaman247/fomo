"""What the event and venue pages show (src/pages/), made from the export in src/data.

    ./venv/bin/python pipeline/page_data.py      write it again from the current export

Written to src/data/pages/, gzipped (PHP unpacks them):

    events/<id % 256>.json.gz   {id: event}: what its page, preview picture and calendar entry need
    venues/<id % 64>.json.gz    {id: venue with a summary of its events}
    days/<day number % 128>.json.gz  {day, rows}: what the lists (/events) and /mcp choose from, best first
    runs.json.gz                the same for what lasts several days, such as exhibitions
    lists.json.gz               the areas and topics that have lists, and when the sites were last read
    city.json.gz                name, domain, timezone and the colors of the event formats
    redirects.json.gz           {id of a merged event: id of the event it became}
    sitemap*.xml.gz
    icons/*.png                 the event icons for the preview pictures: PHP can't draw SVG

Files are split by id, so an event stays in its file and an upload sends only changed files.
main.py runs this after each export, and uploader.py sends the result with the data files.
"""
import base64
import gzip
import json
import os
import re
import subprocess
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

from city_config import get_config
from delivery import is_online_only
from event_types import TYPE_LABELS
from exporter import display_name, drop_repeated_dates

ROOT = Path(__file__).resolve().parents[1]
EVENT_FILES, VENUE_FILES, DAY_FILES = 256, 64, 128  # as in src/pages/lib.php
LIST_DAYS = 100                         # days ahead that have a list; must stay below DAY_FILES
SLUG_LENGTH = 60                        # as in URLParams.eventSlug (src/js/core/urlParams.js)
ICON_SIZE = 160

# How much a kind of event says for itself in a list that shows 40 of 1,400. Kinds left out get 0.
TYPE_SCORES = {**dict.fromkeys(('Concert', 'Theater Show', 'Comedy Show', 'Screening', 'Festival', 'Talk', 'Reading', 'Storytime', 'Market', 'Fair', 'Tour',
                                'Party', 'Club Night', 'Pop-Up', 'Community Celebration', 'Immersive Experience'), 15),
               **dict.fromkeys(('Workshop', 'Tasting', 'Exhibition', 'Open House', 'Outing', 'Conference', 'Sports'), 8),
               **dict.fromkeys(('Drop-In Service', 'Exam', 'Voting', 'Self-Paced Challenge', 'Service', 'Civic Meeting'), -15)}
STALE_DAYS = 30             # not seen on its site for this long before the newest crawl: listed last
SITEMAP_MINIMUM = 40        # events in the next week before a list is offered to search engines ...
SITEMAP_WHENS = {'today': 200, 'tonight': 200, 'this-weekend': 120}  # ... and before a part of the week is. Every other list says noindex (list.php)
NEAR_COPY = 0.75            # an area's list of a topic with this share of all the topic's events in the next four weeks (one week varies too much) is left out too

# The app's own icon catalog and dot colors, read from its source: they are built for browsers.
APP_LOOKS = r'''
const read = name => require('fs').readFileSync(`src/js/core/${name}.js`, 'utf8');
const catalog = new Function(read('eventIconCatalog') + ';return IconCatalog')();
const { FormatColors } = new Function('Utils', read('colorUtils') + read('formatColors') + ';return { FormatColors }')({ getCurrentTheme: () => 'dark' });
console.log(JSON.stringify({
    icons: Object.fromEntries(Object.entries(catalog.icons).filter(([, icon]) => icon).map(([id, icon]) => [id, icon.url.split('/').pop()])),
    emoji: catalog.emoji, fallback: catalog.fallbackId,
    colors: Object.fromEntries(process.argv.slice(1).map(format => [format, [FormatColors.dotColor(format, 'dark'), FormatColors.dotColor(format, 'light')]])),
}));
'''


def slug(text):
    """The words in an address: "Sh*t & Champagne" -> "sh-t-champagne"."""
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode().lower()
    text = re.sub(r'[^a-z0-9]+', '-', text.replace("'", '')).strip('-')
    return text[:SLUG_LENGTH].rsplit('-', 1)[0] if len(text) > SLUG_LENGTH else text


def path_of(kind, id, name):
    words = slug(name)
    return f'/{kind}/{id}' + (f'-{words}' if words else '')


def _read(path):
    with open(path, encoding='utf-8') as stream:
        return json.load(stream)


def _load_export(directory):
    """(events, venues, descriptions) by id, from the chunks the manifest names."""
    manifest = _read(directory / 'manifest.json')
    chunks = [f'day{i}' for i in range(len(manifest['days']))] + manifest.get('remainderChunks', ['remainder'])
    events, venues, descriptions = {}, {}, {}
    for chunk in chunks:
        events.update((event['id'], event) for event in _read(directory / f'events.{chunk}.json'))
        descriptions.update(_read(directory / f'events.{chunk}.desc.json'))
        places = 'remainder' if chunk.startswith('remainder') else chunk
        venues.update((venue['id'], venue) for venue in _read(directory / f'locations.{places}.json') if venue.get('id'))
    return events, venues, descriptions, date.fromisoformat(manifest['days'][0]), manifest.get('exportedAt')


def _specific_tags(hierarchy):
    """A function that keeps an event's most specific tags, as the app's popups do, without its format."""
    parents = {tag['name']: tag['parents'] for tag in hierarchy['tags']}
    formats = {*hierarchy['format_only_tags'], 'Format'}
    known = {}

    def ancestors(tag):
        if tag not in known:
            known[tag] = set()  # a loop in the hierarchy ends here
            known[tag] = {a for parent in parents.get(tag, []) for a in ({parent} | ancestors(parent))}
        return known[tag]

    def specific(tags):
        general = {a for tag in tags for a in ancestors(tag)}
        return [tag for tag in tags if tag not in general and tag not in formats]
    return specific


def _sitemap(domain, paths):
    """`paths`: (path, day it last changed or None, its last day or None). index.php leaves out what is over, and the notes with the days."""
    return ('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
            + ''.join(f'<url><loc>{escape(f"https://{domain}{path}")}</loc>' + (f'<lastmod>{changed}</lastmod>' if changed else '')
                      + '</url>' + (f'<!--{last}-->' if last else '') + '\n' for path, changed, last in paths) + '</urlset>\n')


def _minutes(time):
    """"7:30pm" as minutes after midnight, or None (minutes() in src/pages/lib.php)."""
    m = re.match(r'\s*(\d{1,2})(?::(\d\d))?\s*([ap])\.?m', time or '', re.I)
    return (int(m[1]) % 12 + (12 if m[3].lower() == 'p' else 0)) * 60 + int(m[2] or 0) if m else None


def _is_run(occurrence):
    """Several days, as an exhibition; "10pm - 4am" is not (occurrence() in src/pages/lib.php)."""
    day, time, last, end = occurrence[:4]
    if not last or last <= day:
        return False
    start, stop = _minutes(time), _minutes(end)
    if start is None or stop is None:
        return True
    return (date.fromisoformat(last) - date.fromisoformat(day)).days * 1440 + stop - start >= 1440


def _score(record, days, newest):
    """What a list shows first: rare over routine, described over bare, seen lately over stale."""
    score = TYPE_SCORES.get(record['type'], 0)
    score += 30 if days == 1 else 20 if days <= 3 else 8 if days <= 8 else 0
    score += 10 if len(record['text']) >= 80 else 0
    score += 10 if record['sites'] > 1 else 0
    score -= 20 if record['online'] else 0
    if record['checked'] and newest and (date.fromisoformat(newest) - date.fromisoformat(record['checked'])).days > STALE_DAYS:
        score -= 40
    return score


def _area_names(config):
    """({address: (name, its geotags)} of the areas in the city config, {address: name} of those and every geotag)."""
    areas = (config['frontend'].get('list_pages') or {}).get('areas') or {}
    groups = {re.sub('^the-', '', slug(name)): (name, set(tags)) for name, tags in areas.items()}
    return groups, {slug(tag): tag for tag in sorted(config.get('geotags') or [])} | {key: name for key, (name, _) in groups.items()}


def _areas(venue, groups, names):
    """The addresses of the areas a venue is in, the largest first."""
    tags = {tag.removeprefix('venue:') for tag in venue.get('tags') or []}
    return [key for key, (_, members) in groups.items() if tags & members] + sorted(
        key for key in {slug(tag) for tag in tags} if key in names and key not in groups)


def _lists(events, venues, config, today, exported):
    """{file name: content} of the lists. `events`: {id: (record, all tags)}."""
    settings = config['frontend'].get('list_pages') or {}
    groups, names = _area_names(config)
    topics = {key: (set(t.get('tags') or []), set(t.get('types') or [])) for key, t in (settings.get('topics') or {}).items()}
    areas = {id: _areas(venue, groups, names) for id, venue in venues.items()}

    newest = max((record['checked'] for record, _ in events.values() if record['checked']), default=None)
    last = today + timedelta(days=LIST_DAYS - 1)
    week = {(today + timedelta(days=i)).isoformat() for i in range(7)}
    month = {(today + timedelta(days=i)).isoformat() for i in range(28)}
    by_day, runs, counts, in_month = defaultdict(list), [], defaultdict(int), defaultdict(int)
    for id, (record, tags) in events.items():
        single = [o for o in record['dates'] if not _is_run(o)]
        spans = [o for o in record['dates'] if _is_run(o)]
        days = sorted({o[0] for o in single})
        row = {'id': id, 'name': record['name'], 'type': TYPE_LABELS.get(record['type'], record['type']), 'tags': record['tags'], 'free': record['free'], 'online': record['online'],
               'at': record['venue'], 'venue': venues.get(record['venue'], {}).get('name') or '', 'lat': record['lat'], 'lng': record['lng'],
               'areas': areas.get(record['venue'], []), 'topics': [key for key, (t, types) in topics.items() if t & tags or record['type'] in types],
               'days': len(days), 'score': _score(record, len(days) or 1, newest)}
        for day in days:
            if today.isoformat() <= day <= last.isoformat():
                by_day[day].append(row | {'dates': [o for o in single if o[0] == day]})
        if spans:
            runs.append(row | {'dates': spans})
        if week.intersection(days):
            for area in [None, *row['areas']]:
                for topic in [None, *row['topics']]:
                    counts[area, topic, False] += 1
                    counts[area, topic, True] += row['free']
        if month.intersection(days):
            for area in [None, *row['areas']]:
                for topic in row['topics']:
                    in_month[area, topic] += 1

    best = lambda rows: sorted(rows, key=lambda row: (-row['score'], row['id']))
    files = {f'days/{n}.json': {} for n in range(DAY_FILES)}
    for i in range(LIST_DAYS):
        day = today + timedelta(days=i)
        files[f'days/{day.toordinal() % DAY_FILES}.json'] = {'day': day.isoformat(), 'rows': best(by_day[day.isoformat()])}
    files['runs.json'] = {'rows': best(runs)}
    files['lists.json'] = {
        'areas': {key: {'name': names[key], 'main': key in groups, 'week': counts[key, None, False]}
                  for key in [*groups, *sorted(set(names) - set(groups))] if any(key in found for found in areas.values())},
        'region': settings.get('region') or config['frontend']['site_name'],
        'topics': {key: {'name': t['name'], 'phrase': t.get('phrase') or f"{t['name'].lower()} events"}
                   for key, t in (settings.get('topics') or {}).items()},
        'checked': newest, 'exported': exported, 'lastDay': last.isoformat()}

    # Not every mix is worth a search result: the main areas and topics, alone or by two, and neighborhoods by themselves
    paths = ['/events']
    for (area, topic, free), count in sorted(counts.items(), key=lambda item: (-item[1], str(item[0]))):
        parts = [area, 'free' if free else None, topic]
        used = len(parts) - parts.count(None)
        if area and topic and in_month[area, topic] >= NEAR_COPY * in_month[None, topic]:
            continue
        if count >= SITEMAP_MINIMUM and used <= (2 if area is None or area in groups else 1):
            base = '/'.join(['/events', *filter(None, parts)])
            paths += [f'{base}/{when}' for when, minimum in SITEMAP_WHENS.items() if count >= minimum and (used < 2 or when == 'this-weekend')]
            paths += [base] if used else []
    files['sitemap-lists.xml'] = _sitemap(config['frontend']['domain'], ((path, None, None) for path in (paths if settings else [])))
    return files


def records(directory, looks, config, redirects=None, facts=None):
    """{file name: content} of everything but the icons, and the names of the icons used.

    `facts`: {event id: [day its site last listed it, number of sites, day it last changed]}, from load_facts().
    """
    directory = Path(directory)
    events, venues, descriptions, today, exported = _load_export(directory)
    organizers, hierarchy = _read(directory / 'organizers.json'), _read(directory / 'tag_hierarchy.json')
    specific = _specific_tags(hierarchy)
    category = {event_type: name for name, types in hierarchy['format_groups'].items() for event_type in types}

    def icon(record):
        emoji = re.sub('[\ufe0e\ufe0f]', '', (record.get('emoji') or '').strip())
        icons = looks['icons']
        return icons.get(record.get('icon_id')) or icons.get(looks['emoji'].get(emoji)) or icons[looks['fallback']]

    event_files, venue_files, at_venue, listed = defaultdict(dict), defaultdict(dict), defaultdict(list), {}
    for id, event in sorted(events.items()):
        place = event.get('place_id')
        name = display_name(event['name'])
        dates = drop_repeated_dates(event['occurrences'], today)
        text = descriptions.get(str(id)) or ''
        names = dict.fromkeys(organizers[str(o)]['name'] for o in event.get('organizer_ids') or [] if str(o) in organizers)
        tags = set(event.get('tags') or [])
        checked, sites, changed = (facts or {}).get(id) or (None, 0, None)
        event_files[id % EVENT_FILES][id] = record = {
            'name': name, 'slug': slug(name), 'icon': icon(event), 'dates': dates,
            'text': '' if text.strip().rstrip('.').lower() == 'no description available' else text,
            'category': category.get(event.get('event_type'), 'Other'), 'type': event.get('event_type') or 'Other',
            'urls': event.get('urls') or [], 'tags': specific(event.get('tags') or []), 'free': 'Free' in tags,
            'venue': place or 0, 'room': event.get('sublocation') or '', 'lat': event['lat'], 'lng': event['lng'],
            'by': [organizer for organizer in names if organizer != venues.get(place, {}).get('name')],
            'online': 'Virtual' in tags, 'onlineOnly': 'Virtual' in tags and is_online_only(name, [event.get('location'), event.get('sublocation')], text),
            'checked': checked, 'sites': sites, 'changed': changed}
        listed[id] = record, tags
        at_venue[place].append({'id': id, 'name': name, 'slug': slug(name), 'icon': icon(event), 'category': record['category'], 'dates': dates})
    area_names = _area_names(config)
    for id, venue in sorted(venues.items()):
        if id in at_venue:
            venue_files[id % VENUE_FILES][id] = {
                'name': venue['name'], 'slug': slug(venue['name']), 'address': venue.get('address') or '', 'icon': icon(venue),
                'lat': venue['lat'], 'lng': venue['lng'], 'text': venue.get('description') or '',
                'url': venue.get('website_url') or '', 'areas': _areas(venue, *area_names), 'events': at_venue[id]}

    frontend = config['frontend']
    domain = frontend['domain']
    files = {f'events/{n}.json': event_files[n] for n in range(EVENT_FILES)}
    files.update({f'venues/{n}.json': venue_files[n] for n in range(VENUE_FILES)})
    files['city.json'] = {'name': frontend['site_name'], 'domain': domain, 'timezone': frontend['timezone'],
                          'about': frontend['description'], 'currency': frontend.get('currency'), 'colors': looks['colors']}
    files['redirects.json'] = {old: new for old, new in (redirects or {}).items() if new in events and old not in events}
    files['sitemap-events.xml'] = _sitemap(domain, ((path_of('event', id, r['name']), r['changed'], max((o[2] or o[0] for o in r['dates']), default=None)) for f in range(EVENT_FILES)
                                                    for id, r in event_files[f].items()))
    files['sitemap-venues.xml'] = _sitemap(domain, ((path_of('venue', id, r['name']), None, None) for f in range(VENUE_FILES)
                                                    for id, r in venue_files[f].items()))
    files['sitemap.xml'] = ('<?xml version="1.0" encoding="UTF-8"?>\n<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
                            + ''.join(f'<sitemap><loc>https://{domain}/sitemap-{kind}.xml</loc></sitemap>\n' for kind in ('lists', 'events', 'venues'))
                            + '</sitemapindex>\n')
    files.update(_lists(listed, venues, config, today, exported))
    for record, _ in listed.values():  # after the lists, whose topics and scores go by the stored name
        record['type'] = TYPE_LABELS.get(record['type'], record['type'])
    icons = {record['icon'] for name, file in files.items() if name.startswith(('events/', 'venues/')) for record in file.values()}
    return files, icons


def load_redirects(cursor):
    """{id of a merged event: the event that has its dates now}, through chains of merges."""
    cursor.execute('SELECT duplicate_id, survivor_id FROM event_merge_redirects')
    direct = {}
    for row in cursor.fetchall():
        old, new = (row['duplicate_id'], row['survivor_id']) if isinstance(row, dict) else row
        direct[old] = new
    final = {}
    for old in direct:
        new, seen = direct[old], {old}
        while new in direct and new not in seen:
            seen.add(new)
            new = direct[new]
        final[old] = new
    return final


def load_facts(cursor):
    """{event id: [day a crawl last found it on a site, number of sites that list it, day its record last changed]}.

    A venue's website and its Instagram account are two websites with one name: they count once.
    """
    cursor.execute("""
        SELECT e.id, DATE(MAX(cr.crawled_at)), COUNT(DISTINCT w.name), DATE(e.updated_at)
        FROM events e
        JOIN event_sources es ON es.event_id = e.id
        JOIN crawl_events ce ON ce.id = es.crawl_event_id
        JOIN crawl_results cr ON cr.id = ce.crawl_result_id
        JOIN websites w ON w.id = cr.website_id
        WHERE e.archived = FALSE AND e.suppressed = FALSE
        GROUP BY e.id
    """)
    return {id: [checked and str(checked), sites, changed and str(changed)] for id, checked, sites, changed in cursor.fetchall()}


def app_looks(formats):
    result = subprocess.run(['node', '-e', APP_LOOKS, *formats], cwd=ROOT, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def draw_icons(names, target):
    """PNGs of the icons that have none yet, drawn by a browser. Icon file names change with their content."""
    target = Path(target)
    target.mkdir(parents=True, exist_ok=True)
    missing = sorted(name for name in names if not (target / f'{Path(name).stem}.png').exists())
    if missing:
        # main.py's publish step runs inside an event loop, where Playwright's sync API refuses to start; a thread has none
        with ThreadPoolExecutor(max_workers=1) as executor:
            executor.submit(_draw_missing_icons, missing, target).result()
    return len(missing)


def _draw_missing_icons(missing, target):
    import io
    from PIL import Image
    from playwright.sync_api import sync_playwright
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        for start in range(0, len(missing), 100):
            batch = {}
            for name in missing[start:start + 100]:
                kind = 'svg+xml' if name.endswith('.svg') else name.rsplit('.', 1)[1]
                data = base64.b64encode((ROOT / 'src/images/event-icons' / name).read_bytes()).decode()
                batch[name] = f'data:image/{kind};base64,{data}'
            drawn = page.evaluate('''async ([icons, size]) => Object.fromEntries(await Promise.all(Object.entries(icons).map(async ([name, src]) => {
                const image = new Image(); image.src = src; await image.decode();
                const canvas = Object.assign(document.createElement('canvas'), { width: size, height: size });
                const w = image.naturalWidth || size, h = image.naturalHeight || size, scale = size / Math.max(w, h);
                canvas.getContext('2d').drawImage(image, (size - w * scale) / 2, (size - h * scale) / 2, w * scale, h * scale);
                return [name, canvas.toDataURL()];
            })))''', [batch, ICON_SIZE])
            for name, url in drawn.items():
                image = Image.open(io.BytesIO(base64.b64decode(url.split(',', 1)[1])))
                image.quantize(256, method=Image.Quantize.FASTOCTREE).save(target / f'{Path(name).stem}.png', optimize=True)
        browser.close()


def write_page_data(directory=None, redirects=None, facts=None):
    """Write data/pages for the export in `directory`. Files whose content is the same stay untouched."""
    directory = Path(directory or ROOT / 'src/data')
    target = directory / 'pages'
    looks = app_looks([*_read(directory / 'tag_hierarchy.json')['format_groups'], 'Other'])
    if redirects is None and (target / 'redirects.json.gz').exists():  # made without the database: keep what is known
        redirects = {int(old): new for old, new in json.loads(gzip.decompress((target / 'redirects.json.gz').read_bytes())).items()}
    if facts is None:
        facts = {int(id): [r.get('checked'), r.get('sites', 0), r.get('changed')] for path in (target / 'events').glob('*.json.gz')
                 for id, r in json.loads(gzip.decompress(path.read_bytes())).items()}
    files, icons = records(directory, looks, get_config(), redirects, facts)
    for name, content in files.items():
        path = target / f'{name}.gz'
        path.parent.mkdir(parents=True, exist_ok=True)
        text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, separators=(',', ':'))
        packed = gzip.compress(text.encode('utf-8'), 9, mtime=0)  # the same content gives the same bytes
        if not path.exists() or path.read_bytes() != packed:
            temporary = path.with_name(f'.{path.name}.tmp')
            temporary.write_bytes(packed)
            os.replace(temporary, path)
    drawn = draw_icons(icons, target / 'icons')
    events = sum(len(file) for name, file in files.items() if name.startswith('events/'))
    venues = sum(len(file) for name, file in files.items() if name.startswith('venues/'))
    print(f'  Pages: {events:,} events, {venues:,} venues, {len(icons)} icons ({drawn} new)')
    return {'events': events, 'venues': venues, 'icons': len(icons)}


def page_files(directory):
    """Paths below `directory` (src/data) of everything the pages need, for the uploader: lists after the events they name."""
    pages = Path(directory) / 'pages'
    names = [str(path.relative_to(directory)) for path in pages.rglob('*') if path.is_file() and not path.name.startswith('.')]
    return sorted(names, key=lambda name: (name.startswith(('pages/days/', 'pages/lists', 'pages/runs')), name))


if __name__ == '__main__':
    from db import create_connection
    connection = create_connection()
    try:
        write_page_data(redirects=load_redirects(connection.cursor()), facts=load_facts(connection.cursor()))
    finally:
        connection.close()
