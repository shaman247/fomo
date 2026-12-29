"""
Links a visitor should not be sent to.

Two kinds, both left out of the export as long as the event has another link:

* pages `scripts/check_main_links.py` opened and found broken, finished or behind
  a sign-in (table `broken_links`);
* addresses that are no page for visitors whatever they answer (`not_a_page`): a
  picture or PDF flyer, a Google Calendar entry, the join link of an online
  meeting, a booking system's member area.

The links stay stored: the merger still recognises a listing by them. An event
whose links are all of these kinds keeps them; the check then adds the site's
own events page behind them, which the export shows instead.
"""

import hashlib
import re
from datetime import datetime, timedelta
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from link_sessions import page_key

# A mark counts this long. The check runs more often and opens marked pages again,
# so a mark only gets this old when the check has stopped running.
MARK_DAYS = 45

# A calendar entry, an add-to-calendar form or a whole calendar on Google. Its
# appointment pages (/calendar/u/0/appointments/...) do take bookings.
GOOGLE_CALENDAR_URL_RE = re.compile(
    r'^https?://(?:(?:www\.)?google\.com/calendar|calendar\.google\.com(?:/calendar)?)'
    r'(?![^?#]*/appointments/)(?:[/?#]|$)', re.I)

# (pattern, reason). A pattern belongs here when every such address is wrong for a
# visitor; one broken page belongs in the table.
_NOT_A_PAGE = tuple((re.compile(pattern, re.I), reason) for pattern, reason in (
    (r'^[^?#]+\.(?:jpe?g|png|gif|webp|avif|svg)(?:[?#]|$)', 'picture'),
    (r'^[^?#]+\.pdf(?:[?#]|$)', 'PDF file'),
    (GOOGLE_CALENDAR_URL_RE.pattern, 'Google Calendar'),
    (r'^https?://(?:[\w-]+\.)*zoom\.us/(?:j|s|w|my)/', 'online meeting'),
    (r'^https?://meet\.google\.com/', 'online meeting'),
    (r'^https?://teams\.(?:microsoft|live)\.com/(?:l/meetup-join|meet)/', 'online meeting'),
    (r'^https?://clients\.mindbodyonline\.com/', 'member sign-in'),
    (r'^https?://widgets\.mindbodyonline\.com/', 'part of a page'),
))


def not_a_page(url):
    """Why `url` is no page for a visitor, or None."""
    return next((reason for pattern, reason in _NOT_A_PAGE if pattern.search(url or '')), None)


def visitor_address(url):
    """`url` as a visitor should get it: the target of a Google redirect, the form
    instead of its editor, the published page instead of an editor's preview."""
    parts = urlsplit(url)
    host = (parts.hostname or '').lower()
    if host in ('google.com', 'www.google.com') and parts.path == '/url':
        query = dict(parse_qsl(parts.query))
        target = query.get('q') or query.get('url') or ''
        return target if target.startswith(('http://', 'https://')) else url
    form = host == 'docs.google.com' and re.match(
        r'^/forms/(?:u/\d+/)?d/(?!e/)([\w-]+)/(?:edit|viewform)$', parts.path)
    if form:
        return f'https://docs.google.com/forms/d/{form[1]}/viewform'
    if re.search(r'(?:^|&)preview=true(?:&|$)', parts.query):
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                 if k not in ('preview', 'preview_id', 'preview_nonce', '_thumbnail_id')]
        return urlunsplit(parts._replace(query=urlencode(query)))
    return url


def url_hash(url):
    """Key of a page in `broken_links`; one row for every spelling of its address."""
    return hashlib.sha1(page_key(url).encode()).hexdigest()


def load_broken_links(cursor):
    """{url_hash} of the pages the last checks found unusable."""
    cursor.execute(
        "SELECT url_hash FROM broken_links WHERE checked_at >= %s",
        (datetime.now() - timedelta(days=MARK_DAYS),))
    return {row[0] for row in cursor.fetchall()}


def visitor_links(urls, broken=frozenset()):
    """(links worth showing, links of this event found not to open)."""
    urls = list(dict.fromkeys(map(visitor_address, urls)))
    failed = [url for url in urls if broken and url_hash(url) in broken]
    return [url for url in urls if url not in failed and not not_a_page(url)], failed
