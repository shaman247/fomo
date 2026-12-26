"""
Report how AI assistants and search engines use the site, month by month.

An assistant that answers from the site fetches a page or /mcp and rarely runs the
page's scripts, so analytics_report.py doesn't see it. This streams the month's HTTPS
access log over SSH (.env SSH_HOST/SSH_USER/SSH_PORT/SSH_KEY), or reads a local copy
with --file, and counts requests per bot, day and kind of page. The counts are saved
in logs/bot_traffic/<month>.json, because the host deletes old logs. The raw log is
never written to disk, and no IP address is saved or printed.

A month's file covers the log up to the last run, so run it late in the month. A run
never replaces a saved month with one that covers fewer requests.

A user agent is a claim: anyone can send a bot's name.

Usage:
    ./venv/bin/python scripts/bot_report.py                    # this month
    ./venv/bin/python scripts/bot_report.py --month 2026-12
    ./venv/bin/python scripts/bot_report.py --month 2026-12 --file path/to/log.gz

Exit status: 0 on success, 2 when the log can't be read.
"""

import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import zlib
from collections import Counter
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

from dotenv import load_dotenv

from client_errors import BOT_UA, site_domain

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SAVE_DIR = os.path.join(PROJECT_ROOT, 'logs', 'bot_traffic')

# What each company says its bot is for (checked 2026-12-25): developers.openai.com/api/docs/bots,
# support.claude.com article 8896518, docs.perplexity.ai/guides/bots, developer.amazon.com/amazonbot,
# docs.mistral.ai/robots, DuckDuckGo's DuckAssistBot page, Meta's web crawlers page and Google's
# user-triggered fetchers page. No vendor page confirms Gemini-Deep-Research; the search engines not named
# above are here by reputation.
GROUPS = {
    # Fetching live because a person asked
    'assistant': ['ChatGPT-User', 'Claude-User', 'Claude-Agent', 'Perplexity-User', 'DuckAssistBot', 'MistralAI-User',
                  'Gemini-Deep-Research', 'Google-Agent', 'Google-GeminiNotebook', 'Google-NotebookLM', 'Amzn-User',
                  'meta-externalfetcher'],
    # Building an index that answers are looked up in
    'search': ['OAI-SearchBot', 'Claude-SearchBot', 'PerplexityBot', 'Googlebot', 'bingbot', 'Applebot', 'DuckDuckBot',
               'Amzn-SearchBot', 'MistralAI-Index', 'meta-webindexer', 'Bravebot', 'YouBot', 'YandexBot', 'Baiduspider'],
    # Collecting text to train models
    'training': ['GPTBot', 'ClaudeBot', 'CCBot', 'Amazonbot', 'meta-externalagent', 'Bytespider', 'MistralAI-Training'],
    # The owner's own coding tool, mostly: "Claude-User (claude-code/2.1; ...)"
    'claude-code': ['claude-code'],
}
BOTS = {name.lower(): (name, group) for group, names in GROUPS.items() for name in names}
BOT = re.compile(r'(?<![\w-])(' + '|'.join(map(re.escape, BOTS)) + r')(?!\w)', re.I)
# What any other program calls itself: "compatible; Name", a leading "Name/1.0", or a word like HeadlessChrome
UNLISTED = re.compile(r'(?:compatible; |^(?!Mozilla/))([a-z][a-z_-]*)|([a-z_-]*(?:bot|headless|crawl|spider)[a-z_-]*)', re.I)

LINE = re.compile(r'\S+ \S+ .*?\[(\d\d)/([A-Z][a-z]{2})/(\d{4}):(\d\d:\d\d:\d\d) [+-]\d{4}\] '
                  r'"((?:[^"\\]|\\.)*)" (\d{3}) \S+ "((?:[^"\\]|\\.)*)" "((?:[^"\\]|\\.)*)"\s*$')
MONTHS = {name: f'{i:02}' for i, name in enumerate('Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(), 1)}
IP = re.compile(r'\d{1,3}(?:\.\d{1,3}){3}|(?:[0-9a-f]{1,4}:){2,}[0-9a-f:]*', re.I)

PATHS = ['home', 'list', 'list.json', 'event', 'venue', 'mcp', 'data', 'robots', 'other']
REFERRERS = ['chatgpt.com', 'claude.ai', 'perplexity.ai', 'gemini.google.com', 'copilot.microsoft.com',
             'bing.com', 'duckduckgo.com']


def bot_of(ua):
    """(name, group) of a listed bot, or None. A name the user agent repeats counts once."""
    if 'claude-code/' in ua:
        return BOTS['claude-code']
    match = BOT.search(ua)
    return match and BOTS[match.group(1).lower()]


def split_request(request):
    """(path, query) of a request line; ('', '') when it isn't one."""
    parts = request.split(' ')
    if len(parts) < 2:
        return '', ''
    path, _, query = re.sub(r'^https?://[^/]*', '', parts[1]).partition('?')
    return path.partition('#')[0], query


def path_class(path):
    if path in ('/', '/index.html'):
        return 'home'
    if re.match(r'/events(?:[/.]|$)', path):
        return 'list.json' if path.endswith('.json') else 'list'
    if re.match(r'/(?:robots\.txt|sitemap[^/]*\.xml)$', path):
        return 'robots'
    match = re.match(r'/(?:(event|venue)/\d|(mcp)(?:/|$)|(data)/)', path)
    return next(filter(None, match.groups())) if match else 'other'


def known_referrer(host):
    if re.fullmatch(r'(?:www\.)?google\.[a-z]{2,3}(?:\.[a-z]{2})?|com\.google\.android\.googlequicksearchbox', host):
        return 'google'
    return next((name for name in REFERRERS if host == name or host.endswith('.' + name)), None)


def referral(referer, query):
    """(source, 'referer' or 'utm') for a visit sent by an assistant or search engine, or None.
    ChatGPT hides the Referer of most links but adds utm_source=chatgpt.com."""
    try:
        url = urlsplit(referer)
        host = url.hostname if url.scheme in ('http', 'https', 'android-app') else None
    except ValueError:
        host = None
    if source := known_referrer(host or ''):
        return source, 'referer'
    source = known_referrer(parse_qs(query).get('utm_source', [''])[0].lower())
    return source and (source, 'utm')


def client_label(ua):
    """The program that sent a request, without version or platform."""
    if bot := bot_of(ua):
        return bot[0]
    token = re.match(r'[A-Za-z][A-Za-z_-]*', ua)
    return 'unnamed' if not token else 'browser' if token.group() == 'Mozilla' else token.group()[:40]


def read_log(lines):
    """Counts from combined-format log lines. Nothing here keeps the client address."""
    bots, referrals, mcp = {}, {}, {}
    errors, unlisted = Counter(), Counter()
    requests = malformed = 0
    first = last = None
    for line in lines:
        match = LINE.match(line)
        if not match or match.group(2) not in MONTHS:
            malformed += 1
            continue
        day, month, year, clock, request, status, referer, ua = match.groups()
        day = f'{year}-{MONTHS[month]}-{day}'
        at = f'{day}T{clock}'
        first, last = min(first or at, at), max(last or at, at)
        requests += 1
        path, query = split_request(request)
        kind, failed = path_class(path), status >= '400'

        if kind == 'mcp':
            mcp.setdefault(day, Counter())[client_label(ua)] += 1
        if bot := bot_of(ua):
            name, group = bot
            entry = bots.setdefault(name, {'group': group, 'days': {}})
            counts = entry['days'].setdefault(day, {'requests': 0, 'errors': 0, 'paths': Counter()})
            counts['requests'] += 1
            counts['errors'] += failed
            counts['paths'][kind] += 1
            if failed:
                errors[f'{status} {IP.sub("[ip]", path)[:100]}'] += 1
        elif BOT_UA.search(ua) or not ua.startswith('Mozilla/'):  # every browser says Mozilla/
            token = UNLISTED.search(ua)
            unlisted[(token.group(1) or token.group(2))[:40] if token else 'unnamed'] += 1
        elif not failed and re.search(r'(?:^|/)(?:[^./]*|[^/]*\.html)$', path):  # a page, not a file it loads
            if found := referral(referer, query):
                referrals.setdefault(found[0], Counter())[found[1]] += 1
    return {'requests': requests, 'malformed': malformed, 'first': first, 'last': last, 'bots': bots,
            'error_paths': dict(errors.most_common(50)), 'referrals': referrals, 'mcp': mcp,
            'unlisted_bots': dict(unlisted.most_common(30))}


def remote_lines(month):
    """The month's log, streamed: it holds visitor addresses, so it is never written to disk."""
    load_dotenv(os.path.join(PROJECT_ROOT, '.env'))
    host, user = os.getenv('SSH_HOST'), os.getenv('SSH_USER')
    if not host or not user:
        raise OSError('SSH_HOST/SSH_USER missing from .env (or pass --file)')
    command = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20', '-o', 'ServerAliveInterval=15',
               '-p', os.getenv('SSH_PORT', '22')]
    if os.getenv('SSH_KEY'):
        command += ['-i', os.path.join(PROJECT_ROOT, os.getenv('SSH_KEY'))]
    log = f'~/logs/{site_domain()}-ssl_log-{datetime.strptime(month, "%Y-%m"):%b-%Y}.gz'
    with subprocess.Popen(command + [f'{user}@{host}', f'cat {log}'], stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as ssh:
        with gzip.open(ssh.stdout, 'rt', encoding='utf-8', errors='replace') as lines:
            yield from lines
    if ssh.returncode:
        raise OSError('ssh failed' if ssh.returncode == 255 else f'the server has no {log}')


def local_lines(path):
    with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as lines:
        yield from lines


def load(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return None


def save(report, directory):
    """Write the month's file, unless the saved one covers more requests. Returns the fuller report."""
    path = os.path.join(directory, f'{report["month"]}.json')
    saved = load(path)
    if saved and saved['requests'] > report['requests']:
        print(f'Kept the saved {report["month"]}: it covers {saved["requests"]:,} requests, '
              f'this log only {report["requests"]:,}. The report below is the saved one.\n')
        return saved
    os.makedirs(directory, exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=1, sort_keys=True)
    os.replace(path + '.tmp', path)
    return report


def previous(directory, month):
    names = sorted(n for n in os.listdir(directory) if re.fullmatch(r'\d{4}-\d\d\.json', n) and n[:7] < month)
    return load(os.path.join(directory, names[-1])) if names else None


def days_covered(report):
    seconds = (datetime.fromisoformat(report['last']) - datetime.fromisoformat(report['first'])).total_seconds()
    return max(seconds / 86400, 1)


def totals(report, name):
    """(requests, errors, Counter of path classes) of one bot over the whole report."""
    days = report['bots'].get(name, {'days': {}})['days'].values()
    paths = Counter()
    for day in days:
        paths.update(day['paths'])
    return sum(d['requests'] for d in days), sum(d['errors'] for d in days), paths


def print_report(report, before=None):
    days = days_covered(report)
    print(f'Bots and assistants, {report["month"]}: {report["first"][:16]} to {report["last"][:16]}, '
          f'{report["requests"]:,} requests, {report["malformed"]} unreadable lines')
    if before:
        print(f'Compared with {before["month"]}, which covers {days_covered(before):.0f} days')
    was = f'{"before":>7}' if before else ''
    print(f'\n{"":24}{"total":>7}{"/day":>7}{was}{"4xx/5xx":>9}  ' + ''.join(f'{p:>10}' for p in PATHS))

    def row(label, names):
        found = [totals(report, name) for name in names]
        requests, errors = sum(f[0] for f in found), sum(f[1] for f in found)
        paths = sum((f[2] for f in found), Counter())
        old = f'{sum(totals(before, n)[0] for n in names) / days_covered(before):>7.1f}' if before else ''
        print(f'{label:24}{requests:>7,}{requests / days:>7.1f}{old}{errors:>9,}  '
              + ''.join(f'{paths[p] or "-":>10}' for p in PATHS))

    for group, names in GROUPS.items():
        seen = [n for n in names if n in report['bots'] or before and n in before['bots']]
        row(group.upper(), seen)
        if group != 'claude-code':
            for name in sorted(seen, key=lambda n: -totals(report, n)[0]):
                row(f'  {name}', [name])

    print('\nPaths where these bots got an error most often')
    for path, count in sorted(report['error_paths'].items(), key=lambda item: -item[1])[:10]:
        print(f'{count:>7,}  {path}')
    if not report['error_paths']:
        print('  none')

    print('\nVisits by people, sent by an assistant or search engine (Referer, or utm_source without one)')
    old = before['referrals'] if before else {}
    sources = {name: sum(counts.values()) for name, counts in report['referrals'].items()}
    for name in sorted({*sources, *old}, key=lambda n: -sources.get(n, 0)):
        counts = report['referrals'].get(name, {})
        print(f'{sources.get(name, 0):>7,}  {name} (Referer {counts.get("referer", 0)}, utm {counts.get("utm", 0)})'
              + (f', before {sum(old.get(name, {}).values())}' if before else ''))
    if not sources and not old:
        print('  none')

    print('\n/mcp requests by day, any client')
    for day, clients in sorted(report['mcp'].items()):
        names = ', '.join(f'{n} {c}' for n, c in sorted(clients.items(), key=lambda item: -item[1]))
        print(f'{sum(clients.values()):>7,}  {day}  {names}')
    if not report['mcp']:
        print('  none')

    unlisted = sorted(report['unlisted_bots'].items(), key=lambda item: -item[1])[:20]
    print('\nOther clients that do not say they are a browser (a new assistant belongs in GROUPS): '
          + (', '.join(f'{n} {c}' for n, c in unlisted) or 'none'))
    print('\nA user agent is a claim and can be faked: these are requests that say they come from each bot.\n'
          'Claude-Agent is a whole browser, so one visit of it is many requests.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--month', default=f'{datetime.now():%Y-%m}', help='YYYY-MM (default: this month)')
    parser.add_argument('--file', help='read this gzipped log instead of the server')
    parser.add_argument('--save-dir', default=SAVE_DIR, help='where the monthly counts are kept')
    args = parser.parse_args()
    if not re.fullmatch(r'\d{4}-(?:0[1-9]|1[0-2])', args.month):
        parser.error('--month has to look like 2026-12')

    try:
        report = read_log(local_lines(args.file) if args.file else remote_lines(args.month))
    except (OSError, EOFError, zlib.error) as error:
        print(f'Could not read the log: {error}', file=sys.stderr)
        sys.exit(2)
    # The host starts a month's log on the last morning of the month before.
    if (report['last'] or '') < args.month:
        print(f'The log has no requests from {args.month}', file=sys.stderr)
        sys.exit(2)
    report = save({'month': args.month, **report}, args.save_dir)
    print_report(report, previous(args.save_dir, args.month))


if __name__ == '__main__':
    main()
