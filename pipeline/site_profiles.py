"""
Generic registry of per-platform crawl/extract behaviors.

This module defines the SiteProfile data shape and the helper API the pipeline
consults to apply per-platform behavior generically — but it contains NO
references to any specific site. The actual profiles are auto-discovered from
the `sources/` plugin package (one module per platform, each exporting a
`PROFILE`/`PROFILES`). Plugins deployment-specific; the repo ships example
templates. A fresh clone with no plugins yields an empty registry, so every
URL crawls via the generic crawl4ai path.

To add a platform: drop a `<platform>.py` into pipeline/sources/ (copy an
`*.example.py` to start).
"""

import importlib
import os
import pkgutil
import sys
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Optional, Tuple
from urllib.parse import urlparse


class CrawlMode(Enum):
    STANDARD = "standard"   # normal crawl4ai path
    SKIP = "skip"           # don't crawl (ingested out-of-band)
    CUSTOM = "custom"       # bypass crawl4ai, call fetcher() -> (markdown, n_events)


@dataclass(frozen=True)
class SiteProfile:
    name: str

    # --- URL matching ---
    host_re: "re.Pattern"               # matched against the URL hostname (lowercased)
    path_substr: Optional[str] = None   # if set, the URL must also contain this substring

    # --- crawl behavior (crawler.py) ---
    crawl_mode: CrawlMode = CrawlMode.STANDARD
    label: Optional[str] = None         # log label (defaults to name)
    skip_reason: Optional[str] = None   # message logged when SKIP
    fetcher: Optional[Callable[[], Tuple[str, int]]] = None  # (markdown, n_events) when CUSTOM
    inject_js: Optional[str] = None     # additive in-page JS appended to the url/website js_code
    # Rewrite the URL the DETAIL crawl fetches, without touching the URL we
    # store or publish. Some platforms serve a richer/plainer rendering of the
    # same page under a query flag, and the detail path (unlike the listing
    # path) has no js_code lever - build_event_crawl_config deliberately drops
    # it - so a fetch-time URL rewrite is the only way to reach that rendering.
    # Must be idempotent and must preserve any existing query string.
    detail_fetch_url: Optional[Callable[[str], str]] = None
    # A published URL may open a composite listing rather than the named event.
    # Skip enrichment only; preserve listing extraction and the public link.
    skip_detail_url: Optional[Callable[[str], bool]] = None

    # --- extraction behavior (extractor.py) ---
    extraction_notes: Optional[str] = None                   # prepended to the website notes
    # Overrides extractor.MAX_CONTENT_CHARS for this source. That guard exists to
    # stop runaway extraction on HTML pages carrying years of archives; a
    # structured API source builds its own payload and has no archive to run
    # away with, so truncating it just silently drops real events. Extraction
    # cost stays bounded by websites.max_batches either way.
    max_content_chars: Optional[int] = None
    # Platform defaults for the other two per-site extraction knobs; the
    # `websites` columns of the same name win (see extractor.resolve_extraction_settings).
    force_chunked: bool = False
    max_records_per_chunk: Optional[int] = None
    image_fetch_headers: dict = field(default_factory=dict)  # extra HTTP headers downloading images
    image_host_substrs: tuple = ()      # full-URL substrings selecting image_fetch_headers
    # A `websites.process_images=1` site whose capture can legitimately carry no
    # image at all (SAGE w4103: the monthly PDF previews are its only images and
    # each month's PDFs are uploaded a few days late). With this set, a capture
    # naming ZERO image URLs is extracted as text instead of failing closed with
    # "No usable images"; images that are named but fail to download still fail.
    images_optional: bool = False

    # --- platform-wide URL hooks (processor.py / merger.py) ---
    # Unlike the fields above, these are NOT gated by `matches()`: every hook
    # sees every URL and must return it unchanged / answer False when the URL
    # is not this platform's. They exist because a platform can serve one page
    # under several spellings, or list events from an endpoint that a record
    # can end up pointing back at.
    canonicalize_url: Optional[Callable[[str], str]] = None       # fold alias hosts to one spelling
    absolutize_relative: Optional[Callable[[str, str], Optional[str]]] = None  # (rel, source_url) -> abs or None
    is_listing_url: Optional[Callable[[str, str], bool]] = None    # (url, source_url): url IS the listing crawled
    # --- crawl payload check (crawler.py): (content, website_name) -> fired? ---
    # Called on every stored crawl body; must be silent on other platforms' content.
    check_crawl_payload: Optional[Callable[[str, str], bool]] = None

    def matches(self, url) -> bool:
        if not url:
            return False
        try:
            host = (urlparse(url).hostname or "").lower()
        except Exception:
            return False
        if not self.host_re.match(host):
            return False
        if self.path_substr is not None and self.path_substr not in url:
            return False
        return True

    @property
    def display_label(self) -> str:
        return self.label or self.name


# =============================================================================
# Registry — auto-discovered from the sources/ plugin package
# =============================================================================

_SOURCES_DIRNAME = "sources"


def _discover_profiles(sources_dir=None):
    """Build the registry by importing every plugin in pipeline/sources/.

    Each `sources/<platform>.py` (NOT `*.example.py`, NOT a leading-underscore
    module) may expose a module-level `PROFILE` (a SiteProfile) and/or `PROFILES`
    (an iterable of SiteProfile). A plugin needing a custom fetcher defines that
    callable IN the module and passes it as `SiteProfile(fetcher=...)`.

    Absent/empty dir => [] => every URL crawls via the generic crawl4ai path.
    A plugin that fails to import or exports a non-SiteProfile is logged and
    skipped, never crashing the registry build.
    """
    if sources_dir is None:
        sources_dir = os.path.join(os.path.dirname(__file__), _SOURCES_DIRNAME)
    if not os.path.isdir(sources_dir):
        return []

    # Ensure pipeline/ is importable so `sources` resolves as a package.
    pkg_parent = os.path.dirname(os.path.abspath(sources_dir))
    if pkg_parent not in sys.path:
        sys.path.insert(0, pkg_parent)

    profiles = []
    for mod_info in pkgutil.iter_modules([sources_dir]):
        name = mod_info.name
        if name.startswith("_") or "example" in name:
            continue
        try:
            mod = importlib.import_module(f"{_SOURCES_DIRNAME}.{name}")
        except Exception as e:
            print(f"  ! site_profiles: failed to load source plugin '{name}': {e}")
            continue
        items = getattr(mod, "PROFILES", None)
        if items is None:
            one = getattr(mod, "PROFILE", None)
            items = [one] if one is not None else []
        for p in items:
            if isinstance(p, SiteProfile):
                profiles.append(p)
            else:
                print(f"  ! site_profiles: '{name}' exported a non-SiteProfile, skipped")
    return profiles


PROFILES = _discover_profiles()


def resolve_profile(url) -> Optional[SiteProfile]:
    """Return the first profile matching this URL, or None (=> default crawl)."""
    for p in PROFILES:
        if p.matches(url):
            return p
    return None


# --- crawl-level helpers (crawler.py) ---

def inject_js_for(url) -> str:
    """Extra in-page JS to append for this URL, or '' if none (meetup)."""
    p = resolve_profile(url)
    return p.inject_js if (p and p.inject_js) else ""


def detail_fetch_url(url) -> str:
    """The URL the detail crawl should FETCH for this event page.

    Crawl-time only. `crawl_events.url` and `event_urls` are never written from
    this value - `crawler.crawl_event_url` returns content, not a URL, and the
    only writes to `crawl_events` in the detail path are the field UPDATE in
    `processor.apply_crawled_details` and the attempt counter - so whatever a
    plugin appends here can never reach a public link.

    Gated by `matches()` (host + optional path_substr) like `inject_js_for`,
    and fails soft: a raising or empty-returning plugin leaves the URL alone
    rather than losing the crawl.
    """
    p = resolve_profile(url)
    if not (p and p.detail_fetch_url):
        return url
    try:
        rewritten = p.detail_fetch_url(url)
    except Exception as e:
        print(f"  ! site_profiles: {p.name}.detail_fetch_url failed on {url}: {e}")
        return url
    return rewritten or url


def is_skip_url(url) -> bool:
    """True if this URL is handled out-of-band and should not be crawled."""
    p = resolve_profile(url)
    return bool(p and p.crawl_mode is CrawlMode.SKIP)


def skip_detail_url(url) -> bool:
    """Whether a matching plugin identifies an unsuitable enrichment URL.

    An absent or failing hook preserves the normal detail-crawl behavior.
    """
    for p in PROFILES:
        if p.matches(url) and p.skip_detail_url:
            try:
                if p.skip_detail_url(url):
                    return True
            except Exception as e:
                print(f'  ! site_profiles: {p.name}.skip_detail_url failed on {url}: {e}')
    return False


def all_skip(urls) -> Optional[str]:
    """If EVERY url resolves to a SKIP profile, return a skip_reason; else None."""
    if not urls:
        return None
    reason = None
    for u in urls:
        p = resolve_profile(u)
        if not (p and p.crawl_mode is CrawlMode.SKIP):
            return None
        reason = reason or p.skip_reason
    return reason


def custom_fetch_profile(urls) -> Optional[SiteProfile]:
    """If EVERY url resolves to the SAME custom fetcher, return its profile; else None."""
    if not urls:
        return None
    profile = None
    for u in urls:
        p = resolve_profile(u)
        if not (p and p.crawl_mode is CrawlMode.CUSTOM and p.fetcher):
            return None
        if profile is None:
            profile = p
        elif p.fetcher is not profile.fetcher:
            return None  # mixed custom fetchers -> not a clean short-circuit
    return profile


# --- extract-level helpers (extractor.py) ---

def resolve_notes(urls, notes) -> str:
    """Prepend a profile's extraction_notes to the per-site notes.

    `urls` is a single URL or an iterable of candidate URLs; the first one that
    matches a profile wins.

    Passing more than the bare `websites.base_url` matters. A plugin is selected
    at CRAWL time from `website_urls.url`, but base_url is usually the site root,
    so any profile carrying a `path_substr` silently failed to match here: all
    117 meetup sites (`/events/`) and all 76 eventbrite `/o/` sites have a
    base_url without that segment, so their extraction_notes — including
    "use the EVENT DETAIL URL as the event URL" — never reached the prompt.
    Measured 2026-08-26: 227 websites across 9 profiles were affected.
    """
    if isinstance(urls, str) or urls is None:
        urls = [urls]
    prefix = None
    for u in urls:
        p = resolve_profile(u)
        if p and p.extraction_notes:
            prefix = p.extraction_notes
            break
    if prefix:
        return f"{prefix}\n\n{notes}".rstrip() if notes else prefix
    return notes or ""


def extraction_defaults(urls) -> dict:
    """The first matching profile's per-platform extraction defaults.

    Returns {'max_content_chars', 'force_chunked', 'max_records_per_chunk'};
    values are None/False when no profile matches or the profile is silent, so
    the caller (extractor.resolve_extraction_settings) falls through to the
    global default. `urls` is a single URL or an iterable, most specific first.
    """
    if isinstance(urls, str) or urls is None:
        urls = [urls]
    for u in urls:
        p = resolve_profile(u)
        if p:
            return {
                'max_content_chars': p.max_content_chars,
                'force_chunked': p.force_chunked,
                'max_records_per_chunk': p.max_records_per_chunk,
            }
    return {'max_content_chars': None, 'force_chunked': False, 'max_records_per_chunk': None}


def images_optional_for(urls) -> bool:
    """True when the first matching profile sets `images_optional`."""
    if isinstance(urls, str) or urls is None:
        urls = [urls]
    for u in urls:
        p = resolve_profile(u)
        if p:
            return bool(p.images_optional)
    return False


def max_content_chars_for(base_url, default: int, website_override=None) -> int:
    """Per-site override for the pre-extraction content truncation limit.

    Precedence, most specific first:
      1. `websites.max_content_chars` (an explicit per-website decision, made
         after inspecting what actually sits past the cut — it can also be set
         BELOW the default to stop paying for a payload that duplicates itself);
      2. the source plugin's `SiteProfile.max_content_chars`;
      3. the global `extractor.MAX_CONTENT_CHARS` default.
    """
    if website_override:
        return int(website_override)
    p = resolve_profile(base_url)
    if p and p.max_content_chars:
        return p.max_content_chars
    return default


def image_headers_for(image_url) -> dict:
    """Extra HTTP headers to merge when downloading this image URL (IG CDN)."""
    if not image_url:
        return {}
    for p in PROFILES:
        if p.image_fetch_headers and any(s in image_url for s in p.image_host_substrs):
            return dict(p.image_fetch_headers)
    return {}


# --- platform-wide URL hooks (processor.py / merger.py / crawler.py) ---

def canonicalize_url(url):
    """Fold platform alias hosts to their canonical spelling (lu.ma -> luma.com).

    Applied by every plugin that declares a canonicalizer, in registry order;
    non-matching URLs pass through unchanged, so this is safe on any URL.
    """
    for p in PROFILES:
        if p.canonicalize_url:
            url = p.canonicalize_url(url)
    return url


def absolutize_relative(url, source_url):
    """A plugin's own resolution of a relative URL against its listing page, or
    None to fall back to urljoin (e.g. bare event slugs that are site-global)."""
    for p in PROFILES:
        if p.absolutize_relative:
            resolved = p.absolutize_relative(url, source_url)
            if resolved:
                return resolved
    return None


def is_listing_url(url, source_url):
    """True when `url` addresses the very listing endpoint `source_url` was
    crawled from — the shape a listing's own metadata takes when it is
    misread as an event and falls back to the source URL."""
    return any(p.is_listing_url and p.is_listing_url(url, source_url) for p in PROFILES)


def check_crawl_payload(content, website_name):
    """Give every plugin a look at a stored crawl body (to warn about a capped
    or truncated feed, say). Returns True if any plugin fired."""
    fired = False
    for p in PROFILES:
        if p.check_crawl_payload and p.check_crawl_payload(content, website_name):
            fired = True
    return fired
