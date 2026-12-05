"""
Web crawling module for the event processing pipeline.

Uses Crawl4AI to crawl event websites and store content in the database.
"""

import asyncio
import contextlib
import contextvars
import functools
import html as html_lib
import inspect
import itertools
import json
import re
import time
import urllib.parse
import weakref
from datetime import datetime, timedelta
from crawl4ai import CacheMode
import db
import site_profiles
import detail_identity
from crawl_body import parse_json_body
from constants import MAX_PAGES_DEFAULT, get_user_agent
from iframe_content import install_safe_iframe_processing

# Default timeout for crawl operations (in seconds)
DEFAULT_CRAWL_TIMEOUT = 180


def _combine_js(*parts):
    """Concatenate js snippets into one script, dropping empties."""
    return "\n".join(p for p in parts if p)

# Minimum content size (in bytes) to consider a crawl successful.
# Crawls with less content than this are likely failed (e.g., JS-rendered
# pages that didn't load properly) and should be marked as failed.
MIN_CRAWL_CONTENT_SIZE = 500

# Bot-challenge interstitials (Cloudflare, Imperva) render as a tiny page that
# slips past MIN_CRAWL_CONTENT_SIZE (observed 505-870 bytes), so without an
# explicit check they get stored as a *successful* crawl that extracts 0 events
# — which then feeds the merger's archival logic and can retire live events.
# These challenges are transient and IP-reputation scored: the same URL that is
# challenged mid-run fetches cleanly minutes later, so detection triggers a
# retry rather than a permanent per-site setting change.
BOT_CHALLENGE_MARKERS = (
    'performing security verification',
    'verification successful. waiting for',
    'sorry, you have been blocked',
    'checking your browser before accessing',
    'attention required! | cloudflare',
    'just a moment...',
    'please enable cookies',
    # CollectiveAccess/Pawtucket's own throttle (kentlergallery.org and friends):
    # "Please confirm that you are not a robot" + a reCAPTCHA, served at ~1.5KB of
    # markdown — well past MIN_CRAWL_CONTENT_SIZE, so it would otherwise land as a
    # healthy 0-event crawl and archive the site's live listings.
    'confirm that you are not a robot',
    'this site is exceeding recaptcha enterprise free quota',
    'select all images with',
    'slide right to secure your access',
    # hCaptcha "unblock request" wall (captcha-public/images/ss_captcha.png):
    # "...your activity and behavior on this site made us think that you are a
    # bot". w485 Brooklyn Army Terminal stored it as a 2,626-byte `processed`
    # 0-event crawl on 2026-10-24 and 2026-10-28. The image tile is stripped
    # before matching, so key on the body sentence. 0 hits in 39.8K crawls
    # over 120 days other than those two.
    'made us think that you are a bot',
    # Queue-it waiting rooms ("You can close this page without losing your place
    # in line" / "# You are now in line" / "Queue ID: ..."). The Shed (w383) served
    # its SafetyNet queue to a detail fetch on 2026-11-05 and it reached the
    # enricher; Carnegie Hall (w331) stored one as a `processed` listing crawl on
    # 2026-06-09. SafetyNet queues release in seconds, so a retry gets the page.
    'without losing your place in line',
    'you are now in line',
)

# Cloudflare's 5xx interstitials are the same class of problem: the origin (or
# the CF edge) failed, but CF serves a small, well-formed HTML *error* page with
# a 200-ish body from the crawler's perspective. Observed at 953 bytes for
# website 88 on 2026-07-20 — comfortably past MIN_CRAWL_CONTENT_SIZE, so it was
# stored as a successful 0-event crawl and the merger archived live events.
# These are transient too (bad gateway / origin timeout), so they route through
# the same detect-and-retry path rather than any permanent site change.
CLOUDFLARE_ERROR_CODES = ('502', '503', '520', '521', '522', '523', '524')

# "Error code 502", "Error code: 522", etc. CF renders the code next to the
# human-readable title ("Bad gateway", "Web server is down", ...).
_CF_ERROR_CODE_RE = re.compile(
    r'error\s*code[:\s]*(?:' + '|'.join(CLOUDFLARE_ERROR_CODES) + r')\b'
)

# Corroborating evidence that the small page came from Cloudflare rather than
# being a real page that happens to mention an error code.
CLOUDFLARE_MARKERS = (
    'cloudflare',
    '5xx-error-landing',
)

# Challenge interstitials are tiny; requiring a small page avoids false
# positives on real event pages that happen to quote one of the phrases.
BOT_CHALLENGE_MAX_CHARS = 4000


def _is_cloudflare_error_page(lowered):
    """True if the (lowercased) body is a Cloudflare 5xx error interstitial.

    Requires BOTH a Cloudflare fingerprint and a 5xx code from the CF-origin
    family, so a genuine page quoting "error code 502" is not flagged.
    """
    if not any(marker in lowered for marker in CLOUDFLARE_MARKERS):
        return False
    return bool(_CF_ERROR_CODE_RE.search(lowered))


# The detectors above all sniff the *body*. But crawl4ai itself already
# classifies a WAF block as a hard failure and hands back
# `success=False, error_message="Blocked by anti-bot protection: HTTP 403 with
# HTML content (919 bytes)"`. Relying on body markers alone missed exactly that
# case: on 2026-09-05 all 23 of AMC Empire 25's URLs were 403s whose block page
# rendered to ~15 chars of markdown each, matching no BOT_CHALLENGE_MARKERS. The
# per-URL header lines then accumulated to 2,300 chars, clearing
# MIN_CRAWL_CONTENT_SIZE, and a 100%-blocked crawl was stored as `processed`
# with 0 events. Trust the crawler's own verdict as well as the body.
BLOCKED_ERROR_MARKERS = (
    'blocked by anti-bot protection',
    'http 403',
    'http 429',
)


def _is_blocked_error(error_message):
    """True if crawl4ai reported this fetch as a WAF/rate-limit block.

    Same transient, IP-reputation-scored class as BOT_CHALLENGE_MARKERS, so it
    routes to the same retry-with-backoff path rather than a site setting change.
    """
    if not error_message:
        return False
    lowered = str(error_message).lower()
    return any(marker in lowered for marker in BLOCKED_ERROR_MARKERS)


# ---------------------------------------------------------------------------
# Per-host block circuit breaker.
#
# A WAF that has decided to 403 us does so for every URL on the host for the
# rest of the run, and each refused fetch still costs the full page budget
# (~13s for a JS-rendered page) plus two backoff retries. Ten AMC theatres x 24
# showtime URLs at that rate monopolised every worker slot on 2026-09-09 06:35:
# no site finished inside the 300s stall watchdog, the batch was killed, and
# 0 of 227 sites crawled. The block was not a browser wedge - it was fast
# failures re-queued faster than anything else could get a turn.
#
# So: count consecutive hard blocks per host across the whole process (one
# pipeline run). The moment a host trips, the site that tripped it spends ONE
# immediate probe retry on the blocked URL: if that clears (a transient
# challenge - w81 Center for Fiction 2026-09-09 returned 403 on every first
# fetch and real pages on every retry) the breaker closes and the crawl
# continues normally; if it does not, the site's remaining URLs on that host
# are skipped unfetched and its queued blocked URLs are not retried. Each later
# website on an open host still gets one probe fetch (plus that one probe
# retry) - a success clears the breaker. Bounded cost per blocked site: one or
# two fetches instead of N fetches plus 2N retries. The state is
# process-scoped, so the next run starts closed.
# ---------------------------------------------------------------------------
# How hard the in-loop probe retry tries: one attempt, short backoff. It runs
# inside the site's crawl_timeout window, unlike the post-loop retry pass.
PROBE_RETRY_ATTEMPTS = 1
PROBE_RETRY_BACKOFF = 5
HOST_BLOCK_TRIP_THRESHOLD = 3
_host_block_strikes = {}


def _host_of(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or '').lower()
    except ValueError:
        return ''


def _record_host_block(url):
    """Count a hard block against url's host; return the new strike count."""
    host = _host_of(url)
    if not host:
        return 0
    _host_block_strikes[host] = _host_block_strikes.get(host, 0) + 1
    if _host_block_strikes[host] == HOST_BLOCK_TRIP_THRESHOLD:
        print(f"    ⚠️  Host circuit OPEN for {host}: {HOST_BLOCK_TRIP_THRESHOLD} consecutive blocks "
              f"this run - remaining URLs on this host are skipped (one probe per site)")
    return _host_block_strikes[host]


def _record_host_success(url):
    """A real fetch from the host closes its breaker (strikes are consecutive)."""
    _host_block_strikes.pop(_host_of(url), None)


def _host_circuit_open(url):
    return _host_block_strikes.get(_host_of(url), 0) >= HOST_BLOCK_TRIP_THRESHOLD


def reset_host_circuits():
    """Close every breaker (tests; a fresh run starts closed anyway)."""
    _host_block_strikes.clear()


def _is_bot_challenge(content):
    """True if content is an interstitial (bot challenge or CF 5xx), not real content."""
    if not content:
        return False
    # Image-grid challenges repeat long signed payload URLs for every tile.
    # Measure the readable body, otherwise a challenge alone exceeds the size
    # ceiling. Real listing text still counts in full and protects mixed pages.
    readable = re.sub(r'!\[[^\]]*\]\((?:\\.|[^)\\])*\)', '', content)
    if len(readable) > BOT_CHALLENGE_MAX_CHARS:
        return False
    lowered = readable.lower()
    if any(marker in lowered for marker in BOT_CHALLENGE_MARKERS):
        return True
    return _is_cloudflare_error_page(lowered)


# --- Soft 404s: "this page is gone", served as HTTP 200 -----------------------
#
# A deleted, disbanded or newly-private Meetup group answers /<slug>/events/ with
# HTTP 200 and a full ~59 KB page (~4.1 KB once rendered to markdown) whose body
# reads "Group not found". It clears MIN_CRAWL_CONTENT_SIZE and matches no
# BOT_CHALLENGE_MARKERS, so it is stored as a perfectly healthy crawl that simply
# extracted 0 events — forever, with nothing downstream able to tell it apart
# from a group that genuinely has nothing scheduled. Current empty group pages
# omit the "Upcoming events" heading without a consistent empty-state sentence;
# absence of that heading alone is not evidence of a deleted group.
# Same silent-failure family as the Cloudflare
# interstitials above; found on 6 Meetup sites on 2026-08-31.
#
# Two things make this class different from a bot challenge, and shape the
# handling below:
#   * It is **permanent**, not IP-reputation scored, so it must NOT be retried —
#     it routes straight to a failed crawl instead of _refetch_past_challenge.
#   * It is per-URL, so a multi-URL website loses only the dead URL; the crawl
#     as a whole only fails when nothing survives.
# Storing it as `failed` is what matters: a failed crawl blocks the merger's
# archival path and surfaces in the run log, instead of quietly reporting zero.
#
# Scoping. Each marker is an exact sentence lifted from the platform's own error
# body — never a loose substring like "group not found", which appears in
# Meetup's shipped i18n bundle on *every* group page and would fire on healthy
# listings the day crawl4ai stops stripping <script> tags. The body must also be
# small: a real listing page that merely quotes one of these sentences (a blog
# post about disbanded groups, say) carries far more markup around it.
#
# This is a general mechanism, not a Meetup branch, because the *shape* is not
# Meetup-specific — 200-with-a-tombstone is how most SPA event platforms answer a
# dead permalink. Adding the next platform is one line in the tuple rather than a
# new code path, exactly as BOT_CHALLENGE_MARKERS already mixes Cloudflare,
# Imperva and CollectiveAccess phrases behind one predicate.
SOFT_404_MARKERS = (
    # Meetup: group deleted/disbanded (canonical urlname becomes a UUID
    # tombstone) or switched to private. Both render this same body.
    "sorry, the group you're looking for doesn't exist",
    # Building for the Arts / bfany.org (Theater Row, w195): the "On Stage" list
    # is rendered by a ticketing widget whose relative join_waitlist.php /
    # show_page.php links resolve against bfany.org, where those files do not
    # exist. Every harvested detail URL therefore answers with this one site-wide
    # error body (~890 chars rendered), which the enricher was reading as if it
    # were the show page. Found on all 25 detail URLs, 2026-09-16.
    "we are sorry, but you found a page that does not exist",
)

# Observed Meetup soft-404 bodies are 4.1-4.4 KB of markdown; the smallest real
# Meetup group page in crawl_results is ~5.9 KB. The ceiling sits above the
# former and below nothing real that carries these sentences.
SOFT_404_MAX_CHARS = 8000

# Meetup serves U+2019 in "you're"/"doesn't"; other platforms use ASCII. Fold
# every apostrophe variant to ' so one marker spelling covers both.
_APOSTROPHE_VARIANTS = str.maketrans({'\u2019': "'", '\u2018': "'", '\u02bc': "'", '\u00b4': "'"})


def _is_soft_404(content):
    """True if the body is a platform "this no longer exists" page served as 200.

    Permanent by nature: callers must fail the URL rather than retry it.
    """
    if not content or len(content) > SOFT_404_MAX_CHARS:
        return False
    lowered = content.lower().translate(_APOSTROPHE_VARIANTS)
    return any(marker in lowered for marker in SOFT_404_MARKERS)


# --- Paginated listing rows that run past the end of a shrunk listing (BL75) --
#
# Some sites are crawled as fixed rows `/events/`, `/events/page/2/` ...
# `/page/6/`. When the listing shrinks, the trailing rows 404 and the whole
# crawl used to be stored failed ("Incomplete crawl: fetched 5 of 6 URLs"), so
# nothing merged: Live at the Barbershop w6044, 2026-10-25. A clear not-found on
# such a row is the end of the listing, not a failed fetch - but only when an
# earlier page of the same listing fetched, the page right before it fetched
# (or itself ended the listing), and no LATER page of that listing fetched.
# Everything else (timeouts, 5xx, challenges, 404 on a non-pagination URL)
# still fails the crawl as incomplete (BL01/BL29).
_PAGINATION_PATH_RE = re.compile(r'^(.*?)/page/(\d+)/?$', re.IGNORECASE)
_PAGINATION_QUERY_KEYS = ('page', 'paged')
END_OF_LISTING_STATUSES = (404, 410)


def _listing_page(url):
    """(listing key, page number, has pagination segment) for a URL, or None.

    A URL without a pagination segment is its listing's page 1.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    path = parts.path or '/'
    number = None
    match = _PAGINATION_PATH_RE.match(path)
    if match:
        path, number = match.group(1), int(match.group(2))
    query = []
    for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True):
        if number is None and key.lower() in _PAGINATION_QUERY_KEYS and value.isdigit():
            number = int(value)
            continue
        query.append((key, value))
    listing = ((parts.hostname or '').lower(), path.rstrip('/') or '/', tuple(sorted(query)))
    return listing, (number if number is not None else 1), number is not None


def _end_of_listing_urls(urls, succeeded, not_found):
    """The not-found URLs that are the end of a shrunk paginated listing.

    `urls` is every URL of the crawl, `succeeded` the ones that fetched, and
    `not_found` the ones that came back as a clear HTTP 404/410 or soft 404.
    """
    listings = {}
    for url in urls:
        position = _listing_page(url)
        if position:
            listings.setdefault(position[0], {}).setdefault(position[1], []).append(url)
    candidates = []
    for url in set(not_found):
        position = _listing_page(url)
        if position and position[2] and position[1] >= 2:
            candidates.append((position[1], url, position[0]))
    accepted = set()
    for number, url, listing in sorted(candidates):
        pages = listings.get(listing, {})
        earlier = {n: rows for n, rows in pages.items() if n < number}
        if not any(row in succeeded for rows in earlier.values() for row in rows):
            continue
        if any(row in succeeded for n, rows in pages.items() if n > number for row in rows):
            continue  # a later page exists, so this one is a broken page, not the end
        previous = earlier[max(earlier)]
        if all(row in succeeded or row in accepted for row in previous):
            accepted.add(url)
    return accepted



# --- Future-month template rows not published yet (BL117) ---------------------
#
# A `{{next_month}}`-style row points at a calendar page the site publishes on
# its own schedule. Puzzled Pint (w2604) posts `/events/january-2027/` some time
# in December, so the Dec 1 crawl 404'd on it and the whole crawl was stored
# failed although the current month fetched fine. A clear not-found on a row
# whose template looks ahead a month is "not published yet" - provided some
# other row of the crawl fetched. Any other failure on such a row (timeout, 5xx,
# challenge) still fails the crawl as incomplete.
_FUTURE_MONTH_TOKEN_RE = re.compile(
    r'\{\{(?:next_month(?:_num|_year)?|month_(?:num|year)\+\d+)\}\}')


def _is_future_month_template(raw_url):
    return bool(raw_url) and bool(_FUTURE_MONTH_TOKEN_RE.search(raw_url))


def _unpublished_month_urls(future_month_urls, succeeded, not_found):
    """Not-found future-month rows, when at least one other row fetched."""
    if not succeeded:
        return set()
    return {url for url in set(not_found) if url in future_month_urls and url not in succeeded}


# --- js_code that knows its own capture is incomplete -------------------------
#
# A pager js_code loads page 1 normally, then fetches later pages in-page (sync
# XHR or awaited fetch). When the origin's WAF lets the document through but
# 403s those follow-up requests, the old scripts skipped the failed page and
# returned whatever they had, so page 1 alone was stored as `processed` and the
# merger saw a truncated inventory: DOROT w2134 74 -> 10 events and St. John the
# Divine w3190 12 -> 1 on 2026-10-10 (Cloudflare `cf-mitigated: challenge` on
# `/calendar/page/2/` and the Nov-Jan month views). The crawler cannot see an
# in-page request fail, so the script has to say so (BL29).
#
# Contract: on any non-2xx (or thrown) fetch the script REPLACES the body with
#   <h1>FOMO-CRAWL-INCOMPLETE</h1><p><reason></p>
# Replacing, not appending, matters: fit_markdown prunes a small note off a big
# page, while a tiny body falls back to raw_markdown and keeps the token. The
# <p> keeps crawl4ai's structural anti-bot check from calling the page a block.
# The URL then takes the bot-challenge retry path (fresh full browser, backoff):
# these walls are as transient as a page-level challenge, DOROT's 09-24 crawl
# came back whole two hours after a 10-event one. Unresolved, it fails the
# crawl with the script's own reason. DOC NYC (wu 1700) used a size-only form
# of this (a sub-MIN_CRAWL_CONTENT_SIZE body), which a second URL would mask.
JSCODE_INCOMPLETE_SENTINEL = 'FOMO-CRAWL-INCOMPLETE'
_JSCODE_INCOMPLETE_RE = re.compile(re.escape(JSCODE_INCOMPLETE_SENTINEL) + r'[\s#*:_-]*([^\n]*)')


def _jscode_incomplete_reason(content):
    """The script's reason if a js_code marked this capture incomplete, else None."""
    if not content:
        return None
    match = _JSCODE_INCOMPLETE_RE.search(content)
    if not match:
        return None
    return match.group(1).strip()[:200] or 'no reason given'


# A JSON API feed that legitimately has nothing to serve right now
# ({"data":{"events":[],"has_next_page":false},"success":true} = 65 bytes) turns
# into a ~163-byte combined_markdown (the URL line plus the payload) and trips
# MIN_CRAWL_CONTENT_SIZE, so a *successful* crawl whose correct answer is "0
# events" is stored as status='failed'. That is only cosmetically safe today (a
# failed status blocks archival), but it fires on every JSON-feed source that
# empties out and it buries genuine failures in the same bucket.
#
# The carve-out is deliberately narrow so it cannot widen the Cloudflare hole:
# challenge and 5xx interstitials are HTML rendered to markdown and never parse
# as JSON, and _is_bot_challenge() is still consulted here (as well as per-URL,
# earlier). A truncated/garbled body also fails json.loads, so it keeps failing.
def _is_json_api_payload(content):
    """True if the crawl body is nothing but a well-formed JSON API document.

    `combined_markdown` is built as "<url>\\n<body>" per URL, and crawl4ai
    sometimes fences a raw JSON body, so both are stripped before parsing.
    Only objects and arrays count — a bare scalar ("null", "0", a quoted error
    string) is not a well-formed API response and must keep failing.
    """
    if not content or _is_bot_challenge(content):
        return False
    parsed = parse_json_body(content)
    if parsed is None:
        return False
    if isinstance(parsed, dict):
        # An empty object carries no API shape at all — treat like garbage.
        return bool(parsed)
    return isinstance(parsed, list)


# crawl4ai runs its own "structural integrity" detector (antibot_detector.py,
# tier 3) over every document under 50KB: a small page with no semantic HTML
# element (<p>, <li>, <a>, <pre>, …) is reported as
# `success=False, error_message="Blocked by anti-bot protection: Structural:
# no_content_elements on small page (710 bytes, 571 chars visible)"`. A JSON API
# answer has exactly that shape, and its *empty* answer — the smallest document
# a feed ever returns — is the one most likely to trip it. crawl4ai skips the
# check for a raw JSON body it recognises, but not for one a browser or an
# in-page script has wrapped in HTML, and _is_blocked_error() then discards the
# body and routes the URL through the challenge retries, which fail the same
# way: w4615 Girls Gone Hiking (api.lu.ma calendar feed) was stored as a failed
# crawl on 2026-09-21 with a perfectly healthy, empty feed in hand.
#
# A structural verdict over a JSON document is therefore a false positive: an
# empty feed is a successful 0-event crawl, not a block. Deliberately narrow —
# HTML keeps the structural check (challenge and CF error interstitials are
# always HTML), and every other verdict (HTTP 403/429, a body marker) keeps its
# meaning even when the body happens to parse as JSON.
_STRUCTURAL_VERDICT_RE = re.compile(r'structural:', re.IGNORECASE)
# The HTTP-status verdicts, which must never be waved through on body shape.
_STATUS_VERDICT_MARKERS = ('http 403', 'http 429')
_PRE_BLOCK_RE = re.compile(r'<pre\b[^>]*>([\s\S]*?)</pre>', re.IGNORECASE)


def _response_content_type(result):
    """The response's Content-Type header, if the crawler reported one."""
    headers = getattr(result, 'response_headers', None)
    if not isinstance(headers, dict):
        return None
    for key, value in headers.items():
        if str(key).lower() == 'content-type':
            return value
    return None


def _is_json_document(html, content_type=None):
    """True if a fetched document is JSON: by content-type, or by its body.

    Accepts the raw payload and the browser's rendering of it (Chrome wraps a
    JSON response in ``<html><body><pre>{…}</pre>``), because the crawler sees
    the post-render DOM, not the wire bytes.
    """
    if content_type and 'json' in str(content_type).lower():
        return True
    if not html:
        return False
    stripped = html.strip()
    if not stripped:
        return False
    if stripped[0] in '{[':
        return parse_json_body(stripped) is not None
    match = _PRE_BLOCK_RE.search(stripped)
    if not match:
        return False
    return parse_json_body(html_lib.unescape(match.group(1))) is not None


def _is_structural_json_false_positive(error_message, html, content_type=None,
                                       markdown=None):
    """True if a block verdict is only the structural check over a JSON feed."""
    if not _is_blocked_error(error_message):
        return False
    lowered = str(error_message).lower()
    if not _STRUCTURAL_VERDICT_RE.search(lowered):
        return False
    if any(marker in lowered for marker in _STATUS_VERDICT_MARKERS):
        return False
    return _is_json_document(html, content_type) or _is_json_api_payload(markdown)


def _is_empty_origin_response(result):
    """Recognize an explicit HTTP 200 / zero-byte origin response.

    Only an empty browser shell plus Content-Length: 0 qualifies. Missing
    content alone can be a rendering failure or a real block, and an in-page
    script may have populated an initially empty document with useful data.
    """
    if getattr(result, 'status_code', None) != 200:
        return False
    headers = getattr(result, 'response_headers', None)
    if not isinstance(headers, dict):
        return False
    headers = {str(k).lower(): str(v).strip() for k, v in headers.items()}
    if headers.get('content-length') != '0' or headers.get('cf-mitigated'):
        return False
    error = getattr(result, 'error_message', None)
    near_empty = re.fullmatch(
        r'Blocked by anti-bot protection: Near-empty content \(\d+ bytes\) with HTTP 200',
        str(error).strip(), flags=re.IGNORECASE)
    if error and ((not _STRUCTURAL_VERDICT_RE.search(str(error)) and not near_empty) or
                  any(m in str(error).lower() for m in _STATUS_VERDICT_MARKERS)):
        return False
    html = getattr(result, 'html', None) or ''
    shell = re.sub(r'<!doctype\s+html\s*>|</?(?:html|head|body)\s*>', '', html,
                   flags=re.IGNORECASE).strip()
    markdown = getattr(result, 'markdown', None)
    return not shell and not any((getattr(markdown, field, None) or '').strip()
                                for field in ('fit_markdown', 'raw_markdown'))


try:
    from crawl4ai import AsyncWebCrawler, BrowserConfig, CrawlerRunConfig
    from crawl4ai.markdown_generation_strategy import DefaultMarkdownGenerator
    from crawl4ai.content_filter_strategy import PruningContentFilter
    from crawl4ai.deep_crawling import BestFirstCrawlingStrategy
    from crawl4ai.deep_crawling.filters import FilterChain, URLPatternFilter
except ImportError:
    print("Error: crawl4ai is required.")
    print("Install it with: pip install crawl4ai")
    raise


def _build_md_generator(filter_threshold, ignore_links):
    """Build a DefaultMarkdownGenerator with an optional pruning content filter.

    If filter_threshold is explicitly 0 or None, the filter is disabled entirely
    and raw markdown is used.
    """
    if filter_threshold is not None and float(filter_threshold) > 0:
        threshold = float(filter_threshold)
        return DefaultMarkdownGenerator(
            content_filter=PruningContentFilter(
                threshold=threshold, threshold_type="fixed", min_word_threshold=0
            ),
            options={"ignore_links": ignore_links},
        )
    # No content filter - use raw markdown
    return DefaultMarkdownGenerator(
        options={"ignore_links": ignore_links},
    )


_DATE_OFFSET_RE = re.compile(r'\{\{date([+-]\d+)?\}\}')
_MDY_OFFSET_RE = re.compile(r'\{\{mdy([+-]\d+)?\}\}')
_MONTH_OFFSET_RE = re.compile(r'\{\{month_(num|year)\+(\d+)\}\}')


def _order_crawl_urls(urls):
    """Order each date-template family numerically, retaining other URL positions.

    Database order for equal sort_order values is not a calendar order. Keep
    explicit priority groups and unrelated navigation/JS sequences intact.
    """
    ordered = list(urls)
    families = {}
    for index, item in enumerate(urls):
        url = item['url'] if isinstance(item, dict) else item
        offsets = [int(m.group(1) or 0) for regex in (_DATE_OFFSET_RE, _MDY_OFFSET_RE)
                   for m in regex.finditer(url)]
        if not offsets:
            continue
        shape = _MDY_OFFSET_RE.sub('{{mdy}}', _DATE_OFFSET_RE.sub('{{date}}', url))
        priority = item.get('sort_order') if isinstance(item, dict) else None
        families.setdefault((priority, shape), []).append((index, min(offsets), item))
    for entries in families.values():
        for slot, (_, _, item) in zip(entries, sorted(entries, key=lambda entry: entry[1])):
            ordered[slot[0]] = item
    return ordered


def _fresh_run_config(config):
    """crawl4ai mutates config.url; never share that state across detail workers."""
    return config.clone() if isinstance(config, CrawlerRunConfig) else config


def resolve_url_templates(url):
    """Resolve date template placeholders in URLs.

    Supported placeholders:
        {{month}}           - current month name, lowercase (e.g. "february")
        {{month_num}}       - current month, zero-padded number (e.g. "02")
        {{year}}            - current year (e.g. "2026")
        {{next_month}}      - next month name, lowercase
        {{next_month_num}}  - next month, zero-padded number (handles Dec→Jan)
        {{next_month_year}} - year of the next month (handles Dec→Jan rollover)
        {{month_num+N}} / {{month_year+N}}
                            - zero-padded number / year of the month N months
                              ahead (e.g. the eCatholic aggregateStream month
                              feed for a third month: `/events` already covers
                              this month and next; BL115 2026-11-27)
        {{date}}          - today's date in ISO format (YYYY-MM-DD)
        {{date+N}}          - today + N days, ISO format (e.g. {{date+7}})
        {{date-N}}          - today - N days, ISO format
        {{mdy}} / {{mdy+N}} / {{mdy-N}}
                            - same offsets in MM/DD/YY form (e.g. "08/15/26"),
                              for query strings that expect US short dates
                              (e.g. the Queens Public Library Solr filter)
    """
    if '{{' not in url:
        return url
    now = datetime.now()
    today = now.date()
    next_month_date = (now.replace(day=1) + timedelta(days=32)).replace(day=1)
    replacements = {
        '{{month}}': now.strftime('%B').lower(),
        '{{month_num}}': now.strftime('%m'),
        '{{year}}': str(now.year),
        '{{next_month}}': next_month_date.strftime('%B').lower(),
        '{{next_month_num}}': next_month_date.strftime('%m'),
        '{{next_month_year}}': str(next_month_date.year),
    }
    for placeholder, value in replacements.items():
        url = url.replace(placeholder, value)

    def _month_ahead(match):
        year, month0 = divmod(now.month - 1 + int(match.group(2)), 12)
        return f'{month0 + 1:02d}' if match.group(1) == 'num' else str(now.year + year)

    url = _MONTH_OFFSET_RE.sub(_month_ahead, url)
    url = _DATE_OFFSET_RE.sub(
        lambda m: (today + timedelta(days=int(m.group(1) or 0))).isoformat(),
        url,
    )
    url = _MDY_OFFSET_RE.sub(
        lambda m: (today + timedelta(days=int(m.group(1) or 0))).strftime('%m/%d/%y'),
        url,
    )
    return url


async def _refetch_past_challenge(url, url_config, user_agent, attempts=2, backoff=15,
                                  timeout=120, *, headed=False, use_stealth=False,
                                  detail_identity_url=None, expected_session=None):
    """Re-fetch a URL that returned a bot-challenge interstitial.

    Uses a fresh, full-featured browser: ``text_mode``/``light_mode`` strip the
    image, font and canvas machinery Cloudflare's JS challenge needs to finish
    (that is the "Verification successful. Waiting for X to respond" dead end),
    and a new browser instance drops any challenge cookie that got wedged in the
    shared crawler. Returns recovered markdown, or None if still challenged.

    Called *after* the main crawl loop's timeout window so the backoff sleeps
    never eat into ``crawl_timeout``. ``timeout`` bounds each individual
    re-fetch; the detail-crawl path passes a smaller value so its total retry
    budget stays inside Step 5's stall watchdog (see ``crawl_event_url``).
    """
    for attempt in range(1, attempts + 1):
        await asyncio.sleep(backoff * attempt)
        browser_config = get_browser_config(
            javascript_enabled=True,
            text_mode=False,
            light_mode=False,
            use_stealth=use_stealth,
            headed=headed,
            user_agent=user_agent,
        )
        try:
            async with AsyncWebCrawler(config=browser_config) as retry_crawler:
                install_safe_iframe_processing(retry_crawler)
                content = ""
                results = await asyncio.wait_for(
                    retry_crawler.arun(url=url, config=_fresh_run_config(url_config)), timeout=timeout
                )
                # A returned retry is progress for Step 2's stall watchdog. A
                # site in its challenge-retry loop finishes no site and no
                # shared-browser fetch for minutes (w363 CUNY, 11 x 403 pages
                # at ~30-50s each, killed at "285/290 done" on 2026-11-13).
                # A timed-out or wedged retry never gets here, so a real hang
                # still stops the clock.
                note_crawl_progress()
                for result in results:
                    if result and detail_identity_url:
                        identity_error = detail_identity.detail_rejection_reason(
                            detail_identity_url, result, expected_session)
                        if identity_error:
                            print(f"    Rejected detail ({identity_error}): {detail_identity_url}")
                            return None
                    if (not result or not result.success or _http_error_status(result)
                            or not result.markdown):
                        content = ""
                        break
                    chunk = result.markdown.fit_markdown
                    if not chunk or len(chunk) < 500:
                        chunk = result.markdown.raw_markdown
                    if (not chunk or _is_bot_challenge(chunk) or _is_soft_404(chunk)
                            or _jscode_incomplete_reason(chunk)):
                        content = ""
                        break
                    content += chunk + "\n\n"
            if (content and not _is_bot_challenge(content) and not _is_soft_404(content)
                    and not _jscode_incomplete_reason(content)):
                print(f"      Challenge cleared on retry {attempt} ({len(content)} chars)")
                return content
            print(f"      Retry {attempt}: still challenged")
        except Exception as exc:
            print(f"      Retry {attempt} errored: {exc}")
    return None


# Custom-fetch source plugins (site_profiles CrawlMode.CUSTOM) are synchronous:
# urllib/requests calls, time.sleep backoffs, and a few that spin a private
# event loop or sync Playwright in a pool thread and block on .result(). Called
# directly from crawl_website they ran ON the event loop and froze every other
# crawl worker: on 2026-10-02 a chain of plugins (tenement → williams → pw →
# brownstone → queens_complete → fuub, 09:53:35–10:03:38) held the loop for ten
# minutes, so eight unrelated browser crawls whose pages had already loaded
# could not process them, and all eight per-site wait_for deadlines fired the
# instant the loop came back ("Crawl timed out after 180/240 seconds" ×8 at
# 10:03:38; crawl4ai timed one 2-second fetch at 642s). A worker that drew
# consecutive custom sites never yielded at all — get_nowait, sync DB calls and
# the fetcher contain no await.
#
# run_custom_fetcher runs the fetcher in a thread instead. At most one fetch
# per plugin MODULE runs at a time (an asyncio.Lock, so waiting never blocks
# the loop): before this fix plugins were implicitly serialized by the frozen
# loop, and many websites share one platform plugin (Eventbrite, LibCal, Luma),
# so unbounded concurrency would turn a serial API walk into a burst. Distinct
# plugins and browser crawls now proceed in parallel. Plugins that touch the DB
# open their own connection (fareharbor/pools/resy), so no connection crosses
# threads; crawl_website's own cursor stays on the loop thread.
_plugin_locks = weakref.WeakKeyDictionary()  # event loop -> {plugin key: asyncio.Lock}
_custom_fetches_in_flight = 0


def custom_fetches_in_flight():
    """Number of crawl workers currently waiting on a custom-fetch plugin.

    main.py's crawl watchdog uses it to tell a wedged browser (no progress
    while browser crawls are in flight) from a long plugin fetch running in
    its thread (queens_complete takes ~6 minutes and never touches the browser).
    """
    return _custom_fetches_in_flight


# Monotonic time the shared browser last returned a fetch in crawl_website.
# main.py's Step 2 watchdog counts it as progress alongside finished sites: a
# site with many URLs (AMC: 24 URLs x 6-15s) can run past STALL_TIMEOUT while
# every fetch returns promptly, and was aborted at "0/7 done" on 2026-10-08.
# A wedged browser returns nothing, so this clock stops with it. Challenge
# retries (_refetch_past_challenge) stamp it too, once per returned re-fetch.
_last_crawl_progress = 0.0


def note_crawl_progress():
    global _last_crawl_progress
    _last_crawl_progress = time.monotonic()


def last_crawl_progress():
    """time.monotonic() of the last browser fetch that returned (0.0 = none)."""
    return _last_crawl_progress


def _plugin_key(fetcher):
    func = fetcher
    while isinstance(func, functools.partial):
        func = func.func
    return getattr(func, '__module__', None) or id(func)


async def run_custom_fetcher(profile, urls):
    """Call a custom-fetch profile's fetcher off the event loop.

    Returns the fetcher's ``(markdown, n_events)``. A fetcher opts into the
    website's URL list by naming a ``urls`` parameter; zero-arg fetchers are
    called as before. Exceptions propagate unchanged. Cancelling the await
    (a crawl_timeout on a mixed site) abandons the thread's result; the thread
    itself runs to completion, as a blocking call always did.
    """
    fetcher = profile.fetcher
    if 'urls' in inspect.signature(fetcher).parameters:
        call = functools.partial(fetcher, urls=urls)
    else:
        call = fetcher
    locks = _plugin_locks.setdefault(asyncio.get_running_loop(), {})
    lock = locks.setdefault(_plugin_key(fetcher), asyncio.Lock())
    global _custom_fetches_in_flight
    _custom_fetches_in_flight += 1
    try:
        async with lock:
            return await asyncio.to_thread(call)
    finally:
        _custom_fetches_in_flight -= 1


# --- small but trusted plugin captures (BL91) ----------------------------------
#
# extractor.MIN_CONTENT_SIZE (500 chars) exists for browser pages that failed
# to render. A custom fetcher reports `(markdown, n_events)` itself, and one
# real event can fit in fewer bytes: astoria_masons (w583) returned a single
# event in < 500 bytes on 2026-11-08, the result was stored as failed and
# main.py exited 1 for the whole run. The whole-website custom path therefore
# appends this marker line when a fetcher that reported >= 1 event returned a
# capture under the floor; the extractor skips its size guard only for a
# marked capture of a website whose URLs resolve to a custom fetcher.
# Captures at or above the floor are stored byte-for-byte as before, so no
# content fingerprint changes. Appended, not prepended: the processor reads a
# capture's source URL from its leading line.
PLUGIN_CAPTURE_MARKER = 'FOMO-PLUGIN-CAPTURE'
SMALL_PLUGIN_CAPTURE_CHARS = 500  # = extractor.MIN_CONTENT_SIZE
_PLUGIN_CAPTURE_RE = re.compile(
    r'\n*<!-- ' + PLUGIN_CAPTURE_MARKER + r' events=(\d+) -->\s*\Z')


def mark_small_plugin_capture(markdown, n_events):
    """Append the trusted-plugin marker to a small capture that reported events."""
    try:
        count = int(n_events or 0)
    except (TypeError, ValueError):
        count = 0
    if not markdown or count < 1 or len(markdown) >= SMALL_PLUGIN_CAPTURE_CHARS:
        return markdown
    return f"{markdown.rstrip()}\n\n<!-- {PLUGIN_CAPTURE_MARKER} events={count} -->\n"


def split_plugin_capture_marker(content):
    """`(content without the marker, reported events)`; events is 0 when unmarked."""
    match = _PLUGIN_CAPTURE_RE.search(content or '')
    if not match:
        return content, 0
    return content[:match.start()], int(match.group(1))


CRAWL_CANCELLED_MESSAGE = (
    'Crawl cancelled before completion (batch aborted by the stall watchdog or '
    'run shutdown); partial capture discarded')


def _mark_crawl_cancelled(cursor, connection, crawl_result_id, name):
    """Fail a crawl_result whose crawl was cancelled mid-flight.

    CancelledError is a BaseException, so crawl_website's `except Exception`
    never saw it: a watchdog abort left the row 'pending' forever, and
    get_incomplete_crawl_results never retries 'pending' (AMC w4112-4118,
    2026-10-08). The caller re-raises, so cancellation still propagates. A
    failure to record must not replace the cancellation either.
    """
    print(f"    - {name}: crawl cancelled; marking crawl result {crawl_result_id} failed")
    try:
        db.update_crawl_result_failed(cursor, connection, crawl_result_id,
                                      CRAWL_CANCELLED_MESSAGE)
    except Exception as exc:
        print(f"    - Could not mark cancelled crawl result {crawl_result_id} failed: {exc}")


def create_safe_filename(name, extension=None):
    """Generate a safe filesystem name from a string."""
    safe = "".join(c for c in name if c.isalnum() or c in (' ', '_')).rstrip()
    safe = safe.replace(' ', '_').lower()
    if extension:
        safe += extension
    return safe


# One browser context per website (BL121 / BL119 Regal residual).
#
# A browser group (get_browser_key) shares one AsyncWebCrawler, and crawl4ai's
# dedicated-browser path keeps ONE BrowserContext per "config signature"
# (BrowserManager._make_config_signature: proxy/locale/timezone/geolocation/
# navigator overrides). Every site in the group has the same signature, so
# they all shared one context: cookies, localStorage and per-session rate
# budgets leaked between sites crawled in the same run. hk-cinemas keeps the
# chosen theatre in localStorage('location'), so two of its theatre pages
# re-pointed each other; Regal's Cloudflare 429s after ~25 /api calls per
# browser session, so only the first Regal theatre of a run got later-day
# showtimes.
#
# crawl4ai 0.9.3 has no supported per-crawl isolation for this path:
# `create_isolated_context` only applies to managed/CDP browsers and still
# caches by the same signature, and `session_id` pins ONE page, which
# arun_many (deep crawl / pagination) would then drive concurrently. So the
# shim below is the one place we reach into BrowserManager: it wraps the
# signature function of this crawler instance so the signature also carries
# the current task's site key (a ContextVar, inherited by the tasks arun_many
# spawns). crawl4ai then allocates, caches and reuses a context per site by
# itself. With no site key set the signature is unchanged, so callers that
# never enter site_browser_context behave exactly as before.
_site_context_key = contextvars.ContextVar('fomo_site_context_key', default=None)
_site_context_serial = itertools.count(1)
_SITE_SIGNATURE_MARK = ':site:'
SITE_CONTEXT_CLOSE_TIMEOUT = 15


def _site_context_manager_for(web_crawler):
    """Return the crawler's BrowserManager with site-keyed signatures installed.

    None when the crawler has no signature-keyed context cache (a test double,
    or a managed/CDP browser, whose pages all live in one default context).
    """
    manager = getattr(getattr(web_crawler, 'crawler_strategy', None), 'browser_manager', None)
    if manager is None or not hasattr(manager, 'contexts_by_config'):
        return None
    if getattr(getattr(manager, 'config', None), 'use_managed_browser', False):
        return None
    if not getattr(manager, '_fomo_site_signature', False):
        original = manager._make_config_signature

        def signature(run_config):
            base = original(run_config)
            key = _site_context_key.get()
            return base if key is None else f'{base}{_SITE_SIGNATURE_MARK}{key}'

        manager._make_config_signature = signature
        manager._fomo_site_signature = True
    return manager


async def _close_site_contexts(manager, key):
    """Forget and close every context crawl4ai created under this site key."""
    suffix = f'{_SITE_SIGNATURE_MARK}{key}'
    async with manager._contexts_lock:
        signatures = [sig for sig in manager.contexts_by_config if sig.endswith(suffix)]
        contexts = [manager.contexts_by_config.pop(sig) for sig in signatures]
        for sig in signatures:
            manager._context_refcounts.pop(sig, None)
            manager._context_last_used.pop(sig, None)
        for page in [p for p, sig in manager._page_to_sig.items() if sig in signatures]:
            del manager._page_to_sig[page]
    for context in contexts:
        try:
            # Bounded: after a watchdog SIGKILL the browser is gone and close()
            # would otherwise wait on a dead connection.
            await asyncio.wait_for(context.close(), timeout=SITE_CONTEXT_CLOSE_TIMEOUT)
        except Exception:
            pass  # A dead/closed browser already dropped the context.
    return len(contexts)


@contextlib.asynccontextmanager
async def site_browser_context(web_crawler, site_key):
    """Run the enclosed arun calls in a browser context private to one site.

    Everything awaited inside (all of a site's URLs, its pagination, deep
    crawl and in-browser retries) shares one fresh context, so cookies and
    storage persist WITHIN the site as before and never reach another site.
    The context is closed on exit, which keeps a 300-site run at no more than
    one live context per worker.
    """
    manager = _site_context_manager_for(web_crawler)
    if manager is None:
        yield None
        return
    # Serial suffix: the same website crawled twice gets two fresh contexts.
    key = f'{site_key}-{next(_site_context_serial)}'
    token = _site_context_key.set(key)
    try:
        yield key
    finally:
        _site_context_key.reset(token)
        await _close_site_contexts(manager, key)


async def crawl_website(crawler, website, cursor, connection, crawl_run_id):
    """Crawl one website inside its own browser context (site_browser_context)."""
    async with site_browser_context(crawler, f"w{website.get('id')}"):
        return await _crawl_website_in_context(
            crawler, website, cursor, connection, crawl_run_id)


async def _crawl_website_in_context(crawler, website, cursor, connection, crawl_run_id):
    """
    Crawl a website and store the content in the database.

    Args:
        crawler: AsyncWebCrawler instance
        website: Website dict with urls, name, selector, etc.
        cursor: Database cursor
        connection: Database connection
        crawl_run_id: ID of the current crawl run

    Returns:
        crawl_result_id if successful, None otherwise
    """
    install_safe_iframe_processing(crawler)
    name = website['name']
    urls = website['urls']

    if not urls:
        print(f"  Skipping {name}: no URLs configured")
        return None

    def _url_of(u):
        return u['url'] if isinstance(u, dict) else u

    # Drop URLs handled out-of-band.
    crawlable = [u for u in urls if not site_profiles.is_skip_url(_url_of(u))]
    if not crawlable:
        reason = site_profiles.all_skip([_url_of(u) for u in urls]) or "all URLs skipped"
        print(f"  Skipping {name}: {reason}")
        return None
    urls = _order_crawl_urls(crawlable)

    # Some platforms short-circuit crawl4ai entirely and fetch via a custom Python path.
    # If every URL resolves to one such fetcher, run it instead of the browser crawl.
    custom_profile = site_profiles.custom_fetch_profile([_url_of(u) for u in urls])
    has_custom_urls = any(site_profiles.custom_fetch_profile([_url_of(u)]) for u in urls)
    if custom_profile is not None:
        label = custom_profile.display_label
        crawl_result_id = db.create_crawl_result(
            cursor, connection, crawl_run_id, website['id'], create_safe_filename(name, '.md')
        )
        try:
            # A fetcher may opt into receiving the website's URL list by naming
            # a `urls` parameter — generic multi-host plugins (libcal/libnet)
            # need to know which instance to fetch. Zero-arg fetchers (pools,
            # resy, ...) are called as before. Runs in a thread: see
            # run_custom_fetcher for why it must not block the event loop.
            md, n_events = await run_custom_fetcher(custom_profile, [_url_of(u) for u in urls])
        except asyncio.CancelledError:
            _mark_crawl_cancelled(cursor, connection, crawl_result_id, name)
            raise
        except Exception as exc:
            print(f"  ! {name}: {label} fetch failed: {exc}")
            db.update_crawl_result_failed(cursor, connection, crawl_result_id, f"{label}: {exc}")
            return None
        if not md:
            print(f"  ! {name}: {label} returned 0 events")
            db.update_crawl_result_failed(cursor, connection, crawl_result_id, f"{label} returned 0 events")
            return None
        md = mark_small_plugin_capture(md, n_events)
        db.update_crawl_result_crawled(cursor, connection, crawl_result_id, md)
        db.update_website_last_crawled(cursor, connection, website['id'])
        print(f"  + {name}: {label} → {n_events} events, {len(md)} bytes")
        return crawl_result_id

    # Create safe filename from website name
    safe_filename = create_safe_filename(name, '.md')

    # Create crawl result record
    crawl_result_id = db.create_crawl_result(
        cursor, connection, crawl_run_id, website['id'], safe_filename
    )

    try:
        # Site-wide fallback script: only the selector/num_clicks click loop.
        # Custom scripts live on `website_urls.js_code` (per URL, below). The
        # old site-level `websites.js_code` fallback was never selected by
        # db._WEBSITES_DUE_SELECT, so it never ran; it was removed on
        # 2026-11-20 (BL10), the column was dropped the same day, and a
        # `js_code` key on a caller's website dict is ignored.
        js_code = ""
        selector = website.get('selector')
        # No fallback on purpose: `websites.num_clicks` has no column
        # default, so NULL is the stored state of every site whose selector
        # was configured without a click count (w729, w947 as of
        # 2026-09-21), and those sites crawl on the no-click path today.
        # Clicking a selector that isn't a control throws inside the page
        # script, so the count stays explicit — set the column to opt in.
        num_clicks = website.get('num_clicks')
        if selector and num_clicks:
            js_code = f"for (let i = 0; i < {num_clicks}; i++) {{await new Promise(resolve => setTimeout(resolve, 1000)); document.querySelector('{selector}').click();}}"

        # Configure deep crawling strategy based on keywords
        keywords = website.get('keywords')
        if keywords:
            filters = [f"*{k.strip()}*" for k in keywords.split(', ')]
            max_pages = website.get('max_pages', MAX_PAGES_DEFAULT)
            url_filter = URLPatternFilter(patterns=filters)
            deep_crawl_strategy = BestFirstCrawlingStrategy(
                max_depth=1,
                include_external=True,
                filter_chain=FilterChain([url_filter]),
                max_pages=max_pages
            )
        else:
            deep_crawl_strategy = BestFirstCrawlingStrategy(max_depth=0)

        # Get per-website crawl settings (with defaults)
        delay_seconds = website.get('delay_before_return_html') or 5
        filter_threshold = website.get('content_filter_threshold')
        scan_full_page = website.get('scan_full_page')
        if scan_full_page is None:
            scan_full_page = True
        remove_overlays = website.get('remove_overlay_elements', False)
        # MySQL DECIMAL arrives as decimal.Decimal; crawl4ai serializes the scan
        # config to JSON for the page script, so a Decimal breaks scan_full_page
        # ('Object of type Decimal is not JSON serializable', seen on w4/w386/w389).
        scroll_delay = float(website.get('scroll_delay') or 0.2)
        crawl_timeout = website.get('crawl_timeout') or DEFAULT_CRAWL_TIMEOUT
        page_timeout_ms = max(60000, crawl_timeout * 1000)  # At least 60s, scale with crawl_timeout

        # Configure markdown generator with optional content filter
        md_generator = _build_md_generator(filter_threshold, ignore_links=False)

        # Configure crawler
        # Note: Don't exclude 'form' as some sites wrap content in forms (e.g., Park Slope Parents calendar)
        # Note: Don't exclude 'header' as some sites use <header> inside articles for event titles (e.g., Prospect Park)
        def _make_config(js):
            return CrawlerRunConfig(
                word_count_threshold=5,
                excluded_tags=[],
                process_iframes=True,
                cache_mode=CacheMode.BYPASS,  # Don't use cache for fresh content
                js_code=js,
                remove_overlay_elements=remove_overlays,
                delay_before_return_html=delay_seconds,
                scan_full_page=scan_full_page,
                scroll_delay=scroll_delay,
                page_timeout=page_timeout_ms,
                wait_until='domcontentloaded',  # Use domcontentloaded instead of networkidle for faster/more reliable JS navigation
                ignore_body_visibility=True,  # Don't skip invisible body elements
                deep_crawl_strategy=deep_crawl_strategy,
                markdown_generator=md_generator,
            )

        print(f"  Crawling {name} (timeout: {crawl_timeout}s)...")
        combined_markdown = ""
        # URLs that came back as a bot-challenge interstitial, retried after the
        # timed crawl loop so the backoff doesn't count against crawl_timeout.
        challenged_urls = []
        # URLs whose page is permanently gone (soft 404 served as HTTP 200).
        # Never retried — they are dropped and reported in the failure message.
        soft_404_urls = []
        empty_origin_urls = []
        # URL -> reason, for URLs whose js_code reported an incomplete capture
        # (JSCODE_INCOMPLETE_SENTINEL). Retried like a challenge; cleared on recovery.
        incomplete_reasons = {}
        # How many URLs we actually tried, and how many came back as a real
        # fetch. A crawl where every URL failed must not be storable as healthy.
        attempted_urls = 0
        succeeded_urls = 0
        last_url_error = None
        # URLs skipped unfetched because their host's block circuit is open.
        # Hosts this website has already spent its one probe fetch on.
        circuit_skipped_urls = []
        probed_hosts = set()
        # Every resolved URL of this crawl, the ones that fetched, and the ones
        # that came back as a clear not-found (HTTP 404/410 or soft 404). Used
        # to tell a paginated listing that shrank from a failed page (BL75).
        crawl_url_list = []
        succeeded_url_set = set()
        not_found_urls = []
        # Resolved URLs of rows whose template looks ahead a month (BL117).
        future_month_urls = set()

        async def crawl_urls():
            """Inner function to crawl all URLs, can be wrapped with timeout."""
            nonlocal combined_markdown, attempted_urls, succeeded_urls, last_url_error
            for url_data in urls:
                # Handle both dict format (with js_code) and string format (legacy)
                if isinstance(url_data, dict):
                    url = resolve_url_templates(url_data['url'])
                    url_js_code = url_data.get('js_code')
                else:
                    url = resolve_url_templates(url_data)
                    url_js_code = None
                crawl_url_list.append(url)
                raw_url = url_data['url'] if isinstance(url_data, dict) else url_data
                if _is_future_month_template(raw_url):
                    future_month_urls.add(url)

                # Mixed websites may combine an API calendar with ordinary
                # browser pages. Honor the custom path per URL as well as the
                # whole-website shortcut above. A custom fetch failure aborts
                # the capture instead of publishing an incomplete inventory.
                custom = site_profiles.custom_fetch_profile([url])
                if custom is not None:
                    attempted_urls += 1
                    content, count = await run_custom_fetcher(custom, [url])
                    if not content:
                        raise ValueError(f'{custom.display_label} returned no capture for {url}')
                    combined_markdown += url + '\n' + content + '\n\n'
                    succeeded_urls += 1
                    succeeded_url_set.add(url)
                    print(f'    - {custom.display_label}: {count} records from {url}')
                    continue

                # Append platform-specific in-page js (e.g. Meetup listing URL
                # disambiguation) to whatever js_code is already configured for this
                # URL/website. See site_profiles.
                host_js = site_profiles.inject_js_for(url)
                effective_js = _combine_js(url_js_code or js_code, host_js)

                # One config per request: crawl4ai mutates it during navigation.
                url_config = _make_config(effective_js)

                host = _host_of(url)
                if _host_circuit_open(url):
                    if host in probed_hosts:
                        print(f"    - Skipping {url}: {host} circuit open "
                              f"({_host_block_strikes.get(host, 0)} consecutive blocks this run)")
                        circuit_skipped_urls.append(url)
                        continue
                    print(f"    - {host} circuit open - probing with one fetch")
                probed_hosts.add(host)

                print(f"    - Processing {url}")
                url_content = ""
                # First page's raw document, kept only to tell a JSON API
                # response apart from an HTML shell when crawl4ai's structural
                # detector cries block (see _is_structural_json_false_positive).
                url_html = ""
                url_content_type = None
                page_count = 0
                empty_origin_pages = 0
                # Did ANY page of this URL come back as a real fetch? A WAF block
                # still yields a result object with a renderable body, so content
                # length alone cannot answer this (see _is_blocked_error).
                url_succeeded = False
                failed_pages = 0
                http_failed = False
                # HTTP error codes this URL's results carried, one per result.
                error_statuses = []
                url_error = None
                attempted_urls += 1

                url_results = await crawler.arun(url=url, config=url_config)
                note_crawl_progress()
                for result in url_results:
                    page_count += 1
                    if _is_empty_origin_response(result):
                        empty_origin_pages += 1
                        failed_pages += 1
                        print(f"      Page {page_count}: origin served an empty HTTP 200 response")
                        continue
                    status = _http_error_status(result)
                    http_failed = http_failed or bool(status)
                    if status:
                        error_statuses.append(status)
                    if result and result.success and not status:
                        url_succeeded = True
                    else:
                        failed_pages += 1
                        url_error = (getattr(result, 'error_message', None)
                                     or (f'HTTP {status}' if status else 'No successful result'))
                    # Debug: show what we received
                    html_len = len(result.html) if result and result.html else 0
                    if html_len and not url_html:
                        url_html = result.html
                        url_content_type = _response_content_type(result)
                    has_error = bool(result.error_message) if result else False
                    print(f"      Page {page_count}: html={html_len}, success={result.success if result else False}, error={result.error_message if has_error else 'none'}")

                    # Debug: warn if HTML has no body (crawl4ai bug on some sites)
                    if result and result.html and html_len > 1000:
                        raw_len = len(result.markdown.raw_markdown) if result.markdown and result.markdown.raw_markdown else 0
                        has_body = '<body' in result.html.lower()
                        if not has_body:
                            print(f"      WARNING: HTML missing body tag (html={html_len}, raw_md={raw_len}) - possible crawl4ai bug")

                    if result and result.markdown:
                        # Use fit_markdown if available, otherwise fall back to raw_markdown
                        fit_len = len(result.markdown.fit_markdown) if result.markdown.fit_markdown else 0
                        raw_len = len(result.markdown.raw_markdown) if result.markdown.raw_markdown else 0
                        content = result.markdown.fit_markdown
                        if not content or len(content) < 500:
                            # fit_markdown too small, use raw_markdown
                            content = result.markdown.raw_markdown
                        if content:
                            url_content += content + "\n\n"
                        if not content or _is_bot_challenge(content) or _is_soft_404(content):
                            failed_pages += 1
                        print(f"      Page {page_count}: fit={fit_len}, raw={raw_len}, using={len(content) if content else 0}")
                    else:
                        failed_pages += 1

                print(f"    - Crawled {page_count} page(s), {len(url_content)} chars total")
                if page_count and empty_origin_pages == page_count:
                    empty_origin_urls.append(url)
                    if has_custom_urls:
                        raise ValueError(f'Origin served empty page in mixed calendar: {url}')
                    continue
                if (not url_succeeded and not http_failed and page_count == 1
                        and _is_structural_json_false_positive(
                        url_error, url_html, url_content_type, url_content)):
                    # An empty (or otherwise element-free) JSON feed, not a WAF.
                    print(f"    - JSON API response flagged structurally by crawl4ai "
                          f"({len(url_html)} bytes) - accepting the fetch")
                    url_succeeded = True
                    failed_pages = 0
                    url_error = None
                if failed_pages:
                    url_succeeded = False
                if not url_succeeded and _is_blocked_error(url_error):
                    # Discard the block page's markdown: appending it is what let
                    # a fully-blocked crawl look healthy. Retry with backoff below
                    # - unless the host's circuit is (now) open. Then probe ONCE,
                    # right here: a transient challenge clears and closes the
                    # breaker; a hot block fails and the URL counts as skipped.
                    _record_host_block(url)
                    if _host_circuit_open(url):
                        print(f"    - Fetch blocked by origin ({str(url_error)[:70]}) - circuit open, probing once")
                        recovered = await _refetch_past_challenge(
                            url, url_config, website.get('user_agent'),
                            attempts=PROBE_RETRY_ATTEMPTS, backoff=PROBE_RETRY_BACKOFF,
                            headed=bool(website.get('headed')),
                            use_stealth=bool(website.get('use_stealth')),
                        )
                        if recovered:
                            _record_host_success(url)
                            print(f"    - Probe cleared: {host} circuit closed")
                            succeeded_urls += 1
                            succeeded_url_set.add(url)
                            combined_markdown += url + "\n" + recovered
                            continue
                        _record_host_block(url)
                        print(f"    - Probe still blocked: skipping the rest of {host} for this site")
                        circuit_skipped_urls.append(url)
                        continue
                    print(f"    - Fetch blocked by origin ({str(url_error)[:70]}) - queued for retry")
                    challenged_urls.append((url, url_config))
                    continue
                if url_succeeded:
                    _record_host_success(url)
                if _is_bot_challenge(url_content):
                    print(f"    - Challenge/error interstitial ({len(url_content)} chars) - queued for retry")
                    challenged_urls.append((url, url_config))
                    continue
                incomplete = _jscode_incomplete_reason(url_content)
                if incomplete:
                    print(f"    - js_code reported an incomplete capture ({incomplete[:100]}) - queued for retry")
                    incomplete_reasons[url] = incomplete
                    challenged_urls.append((url, url_config))
                    continue
                if _is_soft_404(url_content):
                    # Permanent, so no retry: storing it would look like a
                    # healthy 0-event crawl and let the merger archive on it.
                    print(f"    - Soft 404 ({len(url_content)} chars) - page no longer exists, discarding")
                    soft_404_urls.append(url)
                    if all(code in END_OF_LISTING_STATUSES for code in error_statuses):
                        not_found_urls.append(url)
                    continue
                if has_custom_urls and not url_content.strip():
                    raise ValueError(f'Empty browser capture in mixed calendar: {url}')
                if url_succeeded:
                    succeeded_urls += 1
                    succeeded_url_set.add(url)
                elif url_error:
                    last_url_error = url_error
                    if (page_count and len(error_statuses) == page_count
                            and all(code in END_OF_LISTING_STATUSES for code in error_statuses)):
                        not_found_urls.append(url)
                if url_succeeded and url_content:
                    combined_markdown += url + "\n" + url_content

        # Execute crawl with timeout
        try:
            await asyncio.wait_for(crawl_urls(), timeout=crawl_timeout)
        except asyncio.TimeoutError:
            error_msg = f"Crawl timed out after {crawl_timeout} seconds"
            print(f"    - {error_msg}")
            # A fragment is not a complete inventory, even when it is large.
            error_msg += (f'; incomplete crawl: fetched {succeeded_urls} of {len(urls)} URLs'
                          f' ({attempted_urls} attempted, {len(circuit_skipped_urls)} circuit-skipped)')
            db.update_crawl_result_failed(cursor, connection, crawl_result_id, error_msg)
            db.update_website_last_crawled(cursor, connection, website['id'])
            return None

        # Retry any URL that hit a bot challenge. Runs outside the crawl_timeout
        # window above so the backoff sleeps don't truncate the crawl.
        unresolved_challenges = 0
        for challenged_url, challenged_config in challenged_urls:
            if _host_circuit_open(challenged_url):
                # The host tripped after this URL was queued; a retry is the
                # same refused fetch twice more.
                print(f"    - Not retrying {challenged_url}: host circuit open")
                circuit_skipped_urls.append(challenged_url)
                continue
            print(f"    - Retrying challenged URL: {challenged_url}")
            recovered = await _refetch_past_challenge(
                challenged_url, challenged_config, website.get('user_agent'),
                headed=bool(website.get('headed')),
                use_stealth=bool(website.get('use_stealth')),
            )
            if recovered:
                combined_markdown += challenged_url + "\n" + recovered
                succeeded_urls += 1
                succeeded_url_set.add(challenged_url)
                incomplete_reasons.pop(challenged_url, None)
            else:
                unresolved_challenges += 1
        incomplete_note = ''
        if incomplete_reasons:
            first_url, first_reason = next(iter(incomplete_reasons.items()))
            incomplete_note = (f"js_code capture incomplete after retries ({len(incomplete_reasons)} URL(s)): "
                               f"{first_reason} [{first_url}]")

        if not combined_markdown.strip():
            # Distinguish a genuine empty crawl from an unbeaten bot challenge:
            # storing the challenge page as content would look like a successful
            # crawl with 0 events and feed the merger's archival logic.
            if soft_404_urls:
                # The most actionable diagnosis wins: this one is permanent and
                # means the source needs a new URL or needs disabling.
                error_msg = (
                    f"Soft 404 - page no longer exists ({len(soft_404_urls)} URL(s)): "
                    + ", ".join(soft_404_urls[:3])
                )
            elif empty_origin_urls:
                error_msg = (f"Origin served empty page (HTTP 200, Content-Length: 0; "
                             f"{len(empty_origin_urls)} URL(s)): " + ', '.join(empty_origin_urls[:3]))
            elif circuit_skipped_urls:
                skipped_host = _host_of(circuit_skipped_urls[0])
                error_msg = (
                    f"Blocked by origin: {skipped_host} circuit open "
                    f"({_host_block_strikes.get(skipped_host, 0)} consecutive blocks this run); "
                    f"{len(circuit_skipped_urls)} URL(s) skipped unfetched"
                )
            elif incomplete_note:
                error_msg = incomplete_note
                other_challenges = unresolved_challenges - len(incomplete_reasons)
                if other_challenges > 0:
                    error_msg += f"; {other_challenges} other URL(s) still bot-challenged"
            elif unresolved_challenges:
                error_msg = (
                    f"Bot challenge / origin error page not cleared after retries ({unresolved_challenges} URL(s))"
                )
            elif attempted_urls and not succeeded_urls:
                # Same diagnosis as the all-failed backstop below, reached here
                # because the failed fetches rendered to nothing at all: name
                # the failure rather than the symptom.
                error_msg = f"All {attempted_urls} URL(s) failed to fetch"
                if last_url_error:
                    error_msg += f" (last error: {str(last_url_error)[:120]})"
            else:
                error_msg = "No content retrieved"
            db.update_crawl_result_failed(
                cursor, connection, crawl_result_id, error_msg
            )
            # Still update last_crawled_at to prevent immediate retry
            db.update_website_last_crawled(cursor, connection, website['id'])
            return None

        # Every URL failed, yet something accumulated in combined_markdown. That
        # something is not content: it is the per-URL header lines (and whatever
        # a block/error page rendered to), and at ~100 chars per URL a site with
        # enough URLs clears MIN_CRAWL_CONTENT_SIZE and lands as `processed` with
        # 0 events — indistinguishable from a healthy site with nothing on. The
        # merger then has a 0-event "successful" crawl to archive against.
        # Observed on AMC Empire 25 (w4110) 2026-09-05: 23/23 URLs 403, stored as
        # processed with 2,300 chars. The blocked-URL branch above now discards
        # those bodies, so this is the backstop for every other all-fail shape.
        if attempted_urls and not succeeded_urls:
            error_msg = f"All {attempted_urls} URL(s) failed to fetch"
            if last_url_error:
                error_msg += f" (last error: {str(last_url_error)[:120]})"
            print(f"    - {error_msg}")
            db.update_crawl_result_failed(cursor, connection, crawl_result_id, error_msg)
            db.update_website_last_crawled(cursor, connection, website['id'])
            return None

        # A trailing pagination row that 404s after its earlier pages fetched
        # is the end of a listing that shrank, not a missing page (BL75).
        end_of_listing = _end_of_listing_urls(crawl_url_list, succeeded_url_set, not_found_urls)
        for skipped in sorted(end_of_listing):
            print(f"    - End of listing: {skipped} is not found after its earlier "
                  f"pages fetched - skipped, not counted as a failure")
        unpublished = _unpublished_month_urls(future_month_urls, succeeded_url_set,
                                              not_found_urls) - end_of_listing
        for skipped in sorted(unpublished):
            print(f"    - Not published yet: {skipped} (future-month template) is not "
                  f"found - skipped, not counted as a failure")
        end_of_listing = end_of_listing | unpublished
        if succeeded_urls + len(end_of_listing) != len(urls):
            db.update_crawl_result_failed(
                cursor, connection, crawl_result_id,
                f'Incomplete crawl: fetched {succeeded_urls} of {len(urls)} URLs; '
                f'{len(urls) - succeeded_urls - len(end_of_listing)} failed or skipped '
                f'({len(circuit_skipped_urls)} circuit-skipped, '
                f'{unresolved_challenges} unresolved challenges'
                + (f', {len(end_of_listing)} past the end of a paginated listing'
                   if end_of_listing else '')
                + ')'
                + (f'; {incomplete_note}' if incomplete_note else ''))
            db.update_website_last_crawled(cursor, connection, website['id'])
            return None

        # Check for minimum content size to catch failed crawls early
        # (e.g., JS-rendered pages that only returned the URL)
        content_size = len(combined_markdown)
        if content_size < MIN_CRAWL_CONTENT_SIZE:
            # A JSON feed that legitimately returned no events is short but not
            # broken — store it as the successful 0-event crawl it is.
            if _is_json_api_payload(combined_markdown):
                print(f"    - Small ({content_size} bytes) but a well-formed JSON API response - accepting as an empty feed")
            else:
                error_msg = f"Crawled content too small ({content_size} bytes < {MIN_CRAWL_CONTENT_SIZE} minimum) - likely failed to load page content"
                print(f"    - {error_msg}")
                db.update_crawl_result_failed(cursor, connection, crawl_result_id, error_msg)
                db.update_website_last_crawled(cursor, connection, website['id'])
                return None

        # Let platform plugins inspect the stored payload (e.g. a capped feed).
        site_profiles.check_crawl_payload(combined_markdown, name)

        # Store crawled content in database
        db.update_crawl_result_crawled(cursor, connection, crawl_result_id, combined_markdown)
        db.update_website_last_crawled(cursor, connection, website['id'])

        print(f"    - Stored {len(combined_markdown)} characters of content")
        return crawl_result_id

    except asyncio.CancelledError:
        _mark_crawl_cancelled(cursor, connection, crawl_result_id, name)
        raise
    except Exception as e:
        error_msg = str(e)
        print(f"    - Error crawling {name}: {error_msg}")
        db.update_crawl_result_failed(cursor, connection, crawl_result_id, error_msg)
        # Still update last_crawled_at to prevent immediate retry
        db.update_website_last_crawled(cursor, connection, website['id'])
        return None


def get_browser_config(javascript_enabled=True, text_mode=True, light_mode=True, use_stealth=False, headed=False, user_agent=None):
    """
    Get the browser configuration for crawling.

    Args:
        javascript_enabled: Whether to enable JavaScript execution (default: True).
                           Set to False for sites that freeze during JS execution.
        text_mode: If True, disables images for faster text-only crawls (default: True).
        light_mode: If True, uses minimal browser features for speed (default: True).
        use_stealth: If True, uses undetected browser mode to bypass bot detection (default: False).
        headed: If True, run browser with a visible window (default: False, i.e. headless).
                Use this for sites that need a real window to render correctly.
        user_agent: Custom User-Agent string. If set, overrides the default browser UA.
                   Use this for sites that block the default headless Chrome UA with 403.

    Note: These are browser-level settings. All websites crawled with this
          config will share the same settings.
    """
    # Crawl4AI's default UA is Chrome/116 on Linux, which creates a UA/TLS fingerprint
    # mismatch that some CDNs (e.g. Fastly) detect and reject with 403. Always set a
    # realistic UA matching the actual browser to avoid this (see constants.get_user_agent).
    DEFAULT_USER_AGENT = get_user_agent()

    if use_stealth:
        # Keep stealth and headed rendering, but use a dedicated Playwright
        # browser. ManagedBrowser starts by killing whatever owns port 9222:
        # a challenge retry could kill the live batch, then reuse its pages.
        # Dedicated browsers also create a fresh page for every arun instead
        # of the managed default-context page-reuse path.
        return BrowserConfig(
            headless=False,
            java_script_enabled=javascript_enabled,
            text_mode=text_mode,
            light_mode=light_mode,
            browser_mode='dedicated',
            use_managed_browser=False,
            enable_stealth=True,
            user_agent=user_agent or DEFAULT_USER_AGENT,
            extra_args=['--disable-blink-features=AutomationControlled']
        )
    else:
        config_kwargs = {
            'headless': not headed,
            'java_script_enabled': javascript_enabled,
            'text_mode': text_mode,
            'light_mode': light_mode,
            'user_agent': user_agent or DEFAULT_USER_AGENT,
        }
        return BrowserConfig(**config_kwargs)


def get_browser_key(settings):
    """Return a hashable key for grouping websites by browser settings.

    Websites with the same browser key can share a single AsyncWebCrawler
    instance (same text_mode, light_mode, stealth, headed, user_agent).
    Stealth implies headed, so `headed` is OR'd with `use_stealth` here to
    keep stealth sites from splitting into a redundant headless batch.
    """
    use_stealth = settings.get('use_stealth') if settings.get('use_stealth') is not None else False
    headed_setting = settings.get('headed') if settings.get('headed') is not None else False
    return (
        settings.get('text_mode') if settings.get('text_mode') is not None else True,
        settings.get('light_mode') if settings.get('light_mode') is not None else True,
        bool(use_stealth),
        bool(use_stealth) or bool(headed_setting),
        settings.get('user_agent'),
    )


# Site chrome stripped from DETAIL pages before the markdown is built (and so
# before the complete source is saved for extraction). A detail page is one event, and the
# body we want sits between a site-wide menu and a site-wide footer; on a
# nav-heavy theme that chrome can be most of the page. China Institute
# (Jupiter X + Elementor) rendered a 7.6K mega-menu ahead of a 3.2K event body,
# so every packet arrived nav-only under the cap. The detail path has no
# js_code lever (this config deliberately drops it), which makes the scraper's
# own excluded_selector the only place to do this.
#
# The selectors are ARIA landmark roles, not tag names, ON PURPOSE:
#   - `banner` / `contentinfo` are defined as page-level landmarks. A <header>
#     or <footer> nested in an <article>/<section> does not carry them, so an
#     in-article <header class="entry-header"> holding the event title (the
#     case the LISTING config's excluded_tags comment warns about) survives.
#   - bare <header>/<footer> are deliberately NOT listed: they are page chrome
#     on some themes and real content on others (librarycalendar.com puts the
#     library's name, address and hours in the page <header>).
# <nav> is safe by tag: navigation is never the event body.
#
# This is detail-only. The listing crawl still keeps everything, because a
# listing's event rows genuinely do live inside <nav>-ish widgets on some sites.
DETAIL_CHROME_SELECTOR = 'nav, [role="navigation"], [role="banner"], [role="contentinfo"]'

# Elements the page itself has switched OFF with an inline `display: none`,
# stripped from DETAIL pages for the same reason as the chrome above.
#
# crawl4ai's markdown generator serializes hidden text (the same trap the
# js_code rules warn about), so a tabbed theme that keeps every OTHER tab in
# the DOM hands the detail path the whole site ahead of the one visible tab.
# lincolncenter.org is the canonical case: /series/<series>/<event-slug> ships
# `#landing-page-container` (the series' entire calendar), `#about-wrapper`,
# `#calendar-wrapper` and five more `.vs-tab` divs — all `display: none` — in
# front of the only visible tab, `#show-wrapper`, which holds the event. The
# markdown came to 161K chars with the event body starting at ~153K, so all
# ~66 detail fetches truncated to a byte-identical site shell (2026-09-17).
# With these stripped the same page is 9.7K and leads with the event.
#
# Inline styles, deliberately: this must not depend on arbitrary stylesheet
# cascade, and an element a stylesheet hides is far more often a
# progressive-enhancement wrapper that a script un-hides than a whole
# duplicate copy of the site. Both spellings are listed because `style` is
# matched as a substring and authors write it either way.
#
# DETAIL-ONLY, like the chrome selector. The listing crawl must keep hidden
# content: several sites' js_code injects into a hidden container, and a
# month grid's off-screen weeks are legitimately `display: none`.
# Webflow's explicit conditional-visibility marker is also authoritative:
# its CMS emits inactive sold-out/cancelled branches with this class.
# Inline off-screen positioning (`left: -9999px`) is the injected-SEO-spam
# shape: New Plaza Cinema (w2255, 2026-10-07) carries a site-wide
# `<div class="ranksat" style="position:absolute;left:-9999px">` of slot /
# togel gambling links before </body> on every page, detail pages included.
DETAIL_HIDDEN_SELECTOR = ('[style*="display:none"], [style*="display: none"], .w-condition-invisible, '
                          '[style*="left:-9999px"], [style*="left: -9999px"]')

# Consent widgets, translate bars, skip links, newsletter forms and the page's
# top-level footer. Measured on the 2026-09-18 run's 2,278 detail packets: 65%
# carried newsletter sign-up copy, 63% a "Skip to content" link, 30% cookie
# text and 35% a copyright footer — none of it event evidence, all of it read by
# a reviewer. `body > footer` is the one bare-tag entry: a footer that is a
# direct child of <body> is page chrome on every theme met so far, while the
# in-article footers the DETAIL_CHROME_SELECTOR comment protects are nested.
# Selectors are id/class prefixes of the common vendors (OneTrust, Osano,
# Cookiebot, CookieYes, Google Translate) plus generic cookie/consent classes.
DETAIL_WIDGET_SELECTOR = (
    'body > footer, '
    '#onetrust-consent-sdk, #onetrust-banner-sdk, .osano-cm-window, #CybotCookiebotDialog, '
    '.cky-consent-container, #cookie-law-info-bar, .cc-window, .cookie-banner, .cookie-consent, '
    '.cookie-notice, #cookie-notice, [class*="cookie-consent"], [id*="cookie-banner"], '
    '#google_translate_element, .goog-te-banner-frame, .skiptranslate, '
    '.skip-link, .skip-to-content, a[href="#main-content"], a[href="#main"], a[href="#content"], '
    'form[class*="newsletter"], form[id*="newsletter"], [class*="newsletter-signup"], '
    '[id*="newsletter-signup"], .mc4wp-form, form[action*="list-manage.com"]'
)

DETAIL_EXCLUDED_SELECTOR = f'{DETAIL_CHROME_SELECTOR}, {DETAIL_HIDDEN_SELECTOR}, {DETAIL_WIDGET_SELECTOR}'


def build_event_crawl_config(website_settings):
    """
    Build a CrawlerRunConfig for crawling an individual event URL.

    Uses the same per-website settings as the main crawl, but without
    js_code, deep crawling, or click-based pagination (those are for
    listing pages, not individual event pages). Site chrome and
    inline-hidden elements (DETAIL_EXCLUDED_SELECTOR) are removed from the
    DOM before markdown generation so extraction receives the event body
    without irrelevant navigation.

    Args:
        website_settings: Dict with keys like delay_before_return_html,
            content_filter_threshold, scan_full_page, remove_overlay_elements,
            scroll_delay.
    """
    ws = website_settings
    delay = min(ws.get('delay_before_return_html') or 5, 10)  # Cap at 10s for individual event pages
    filter_threshold = ws.get('content_filter_threshold')
    scan = False  # Don't scroll full page for individual event pages
    overlays = ws.get('remove_overlay_elements', False)
    sd = float(ws.get('scroll_delay') or 0.2)  # Decimal from MySQL is not JSON-serializable

    md_generator = _build_md_generator(filter_threshold, ignore_links=True)

    return CrawlerRunConfig(
        word_count_threshold=5,
        excluded_tags=[],
        excluded_selector=DETAIL_EXCLUDED_SELECTOR,
        process_iframes=True,
        cache_mode=CacheMode.BYPASS,
        remove_overlay_elements=overlays,
        delay_before_return_html=delay,
        scan_full_page=scan,
        scroll_delay=sd,
        page_timeout=60000,
        wait_until='domcontentloaded',
        ignore_body_visibility=True,
        markdown_generator=md_generator,
    )


# Minimum body length for a detail page to count as real content. Detail pages
# are legitimately short (a title, a date, two sentences), so this floor is much
# lower than MIN_CRAWL_CONTENT_SIZE — which is exactly why a 505-870 byte
# Cloudflare interstitial sailed through it and got stored as the event page.
MIN_EVENT_PAGE_SIZE = 50

# Retry budget for a challenged detail page, spent *inside* one detail-crawl
# attempt. Step 5 increments `crawl_events.detail_crawl_attempts` once per
# candidate regardless of outcome, and `db.get_detail_crawl_candidates` caps at
# `detail_crawl_attempts < 2` — so a challenge that returns None with no retry
# permanently burns 1 of only 2 chances on a page that was never actually read.
# Retrying in-call makes the attempt count for a real fetch instead.
#
# Bound (no infinite loop): at most 1 initial fetch + DETAIL_CHALLENGE_RETRIES
# re-fetches per attempt, and Step 5 still allows only 2 attempts per event, so
# a genuinely blocked site costs at most 6 fetches ever, then stops.
#
# Sizing: Step 5's watchdog aborts a batch after 300s with no progress, so the
# worst case here must stay under that — 120s initial + (5s + 60s) +
# (10s + 60s) = 255s. Hence the short backoff and the reduced per-retry timeout.
DETAIL_CHALLENGE_RETRIES = 2
DETAIL_CHALLENGE_BACKOFF = 5
DETAIL_CHALLENGE_TIMEOUT = 60


async def crawl_event_url(web_crawler, url, crawl_config, timeout=120, user_agent=None,
                          *, headed=False, use_stealth=False, expected_session=None):
    """
    Crawl a single event URL and return its markdown content.

    Wraps the crawl in a hard ``asyncio.wait_for`` ceiling so a single hung
    page (e.g. a broken/slow iframe under ``process_iframes=True``) cannot
    block forever and starve the shared worker semaphore in Step 5. The
    page-level ``page_timeout`` is 60s; this outer ceiling (default 120s)
    covers iframe processing and any browser-level wedge crawl4ai's own
    timeout fails to interrupt.

    A bot-challenge / Cloudflare-error interstitial is *not* content: storing it
    would hand Gemini an interstitial to "enrich" from and would burn one of the
    two detail-crawl attempts an event ever gets. Challenges are transient and
    IP-reputation scored, so they route through the same
    ``_refetch_past_challenge`` recovery the main crawl loop uses (fresh browser,
    ``text_mode``/``light_mode`` off) before giving up.

    Some platforms serve a usable rendering of the same page only under a query
    flag, so a source plugin may rewrite the URL we FETCH
    (``site_profiles.detail_fetch_url``). ``url`` itself is untouched: it stays
    the URL we log, and the URL stored in ``crawl_events`` / published in
    ``event_urls`` is never derived from anything this function fetched.

    Returns the complete page content or None on failure. The extraction layer
    rejects oversized work packets explicitly; never hand it a silent prefix.
    """
    install_safe_iframe_processing(web_crawler)
    if site_profiles.skip_detail_url(url):
        print(f"    Skipping non-detail URL identified by source profile: {url}")
        return None
    fetch_url = site_profiles.detail_fetch_url(url)
    if fetch_url != url:
        print(f"    Fetching {fetch_url} (stored URL unchanged)")
    blocked = False
    try:
        content = await _fetch_event_page(
            web_crawler, fetch_url, crawl_config, timeout, identity_url=url,
            expected_session=expected_session)
    except _DetailPageBlocked:
        content = ''
        blocked = True
    if not content and not blocked:
        return None

    if _is_soft_404(content):
        # A dead permalink served as 200. Permanent, so unlike a challenge there
        # is nothing to retry, and it must never be handed to the enricher.
        print(f"    Soft 404 ({len(content)} chars) for {url} - page no longer exists")
        return None

    if not blocked and not _is_bot_challenge(content):
        return content

    # Spend the retry budget here rather than losing the whole attempt.
    print(f"    Challenge/error interstitial ({len(content)} chars) for {url} - retrying")
    recovered = await _refetch_past_challenge(
        fetch_url, crawl_config, user_agent,
        attempts=DETAIL_CHALLENGE_RETRIES,
        backoff=DETAIL_CHALLENGE_BACKOFF,
        timeout=DETAIL_CHALLENGE_TIMEOUT,
        headed=headed,
        use_stealth=use_stealth,
        detail_identity_url=url,
        expected_session=expected_session,
    )
    if (recovered and len(recovered) > MIN_EVENT_PAGE_SIZE
            and not _is_soft_404(recovered) and not _is_bot_challenge(recovered)):
        return recovered
    print(f"    Still challenged after retries - discarding interstitial for {url}")
    return None


def _http_error_status(result):
    """Return a response's HTTP error code; absent/non-HTTP statuses are allowed."""
    status = getattr(result, 'status_code', None)
    return status if isinstance(status, int) and status >= 400 else None


class _DetailPageBlocked(Exception):
    """A detail fetch hit a retryable HTTP/WAF block, even without a body."""


async def _fetch_event_page(web_crawler, url, crawl_config, timeout, *, identity_url=None,
                            expected_session=None):
    """One detail-page fetch. Returns raw content, or None if it failed/was empty."""
    try:
        result = await asyncio.wait_for(
            web_crawler.arun(url=url, config=_fresh_run_config(crawl_config)),
            timeout=timeout,
        )
        identity_error = detail_identity.detail_rejection_reason(
            identity_url or url, result, expected_session)
        if identity_error:
            print(f"    Rejected detail ({identity_error}): {identity_url or url}")
            return None
        status = _http_error_status(result)
        if _is_empty_origin_response(result):
            print(f"    Origin served empty page (HTTP 200, Content-Length: 0) for {url}")
            return None
        if status in (403, 429) or (not result.success and
                _is_blocked_error(getattr(result, 'error_message', None))):
            raise _DetailPageBlocked()
        if status:
            print(f"    HTTP {status} for {url} - discarding error page")
            return None
        if result.success and result.markdown:
            content = result.markdown.fit_markdown or result.markdown.raw_markdown
            if content and len(content) > MIN_EVENT_PAGE_SIZE:
                return content
    except _DetailPageBlocked:
        raise
    except asyncio.TimeoutError:
        print(f"    Crawl timed out after {timeout}s for {url}")
    except Exception as e:
        print(f"    Crawl error for {url}: {e}")
    return None
