"""The monthly bot report: what it counts, what it leaves out, and what it must never save."""
import contextlib
import gzip
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import bot_report

CHROME = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36'
CLAUDEBOT = 'Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; ClaudeBot/1.0; +claudebot@anthropic.com)'
CLAUDE_USER = 'Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; Claude-User/1.0; +claude-user@anthropic.com)'
CLAUDE_CODE = 'Claude-User (claude-code/2.1.335; +https://support.anthropic.com/)'
CHATGPT = 'Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko); compatible; ChatGPT-User/1.0; +https://openai.com/bot'
IPS = '203.0.113.77', '2001:db8:85a3::8a2e:370:7334', '198.51.100.9'


def line(path, ua=CHROME, *, day='02/Dec/2026', status=200, referer='-', ip=IPS[0], method='GET'):
    return f'{ip} - - [{day}:10:00:00 -0500] "{method} {path} HTTP/1.1" {status} 512 "{referer}" "{ua}"\n'


class ReadLogTests(unittest.TestCase):
    def totals(self, lines, name):
        return bot_report.totals(bot_report.read_log(lines), name)

    def test_a_name_said_twice_is_one_request(self):
        self.assertEqual(self.totals([line('/', CLAUDEBOT)], 'ClaudeBot')[0], 1)

    def test_claude_code_is_apart_from_claude_user(self):
        bots = bot_report.read_log([line('/', CLAUDE_CODE), line('/', CLAUDE_USER)])['bots']
        self.assertEqual({name: bot['group'] for name, bot in bots.items()},
                         {'claude-code': 'claude-code', 'Claude-User': 'assistant'})

    def test_counts_are_kept_by_day_with_errors(self):
        report = bot_report.read_log([line('/', CHATGPT), line('/gone?q=1', CHATGPT, status=404),
                                      line('/', CHATGPT, day='03/Dec/2026')])
        days = report['bots']['ChatGPT-User']['days']
        self.assertEqual(days['2026-12-02'], {'requests': 2, 'errors': 1, 'paths': {'home': 1, 'other': 1}})
        self.assertEqual(days['2026-12-03']['requests'], 1)
        self.assertEqual(report['error_paths'], {'404 /gone': 1})
        self.assertEqual((report['first'], report['last']), ('2026-12-02T10:00:00', '2026-12-03T10:00:00'))

    def test_path_classes(self):
        for path, kind in {
            '/': 'home', '/?view=list': 'home', 'https://fomo.nyc/': 'home',
            '/events': 'list', '/events/brooklyn/free/this-weekend': 'list', '/events.json': 'list.json',
            '/events/today.json?limit=5': 'list.json', '/eventsmob': 'other',
            '/event/123-a-show': 'event', '/event/123.ics': 'event', '/event/': 'other', '/venue/9-the-stone': 'venue',
            '/mcp': 'mcp', '/mcp?x=1': 'mcp', '/mcpx': 'other', '/data/manifest.json': 'data',
            '/robots.txt': 'robots', '/sitemap.xml': 'robots', '/sitemap-events.xml': 'robots', '/about.html': 'other',
        }.items():
            with self.subTest(path):
                self.assertEqual(self.totals([line(path, CHATGPT)], 'ChatGPT-User')[2], {kind: 1})

    def test_malformed_lines_are_skipped_and_counted(self):
        report = bot_report.read_log(['\n', 'not a log line\n', line('/', CHATGPT)[:60],
                                      line('/', CHATGPT, day='02/Foo/2026'), line('/', CHATGPT)])
        self.assertEqual((report['requests'], report['malformed']), (1, 4))

    def test_a_quote_in_a_field_does_not_break_the_line(self):
        report = bot_report.read_log([line('/', CHATGPT + r' \"x\"'), line(r'/\"', CHATGPT), line(r'\x16\x03', CHROME)])
        self.assertEqual((report['requests'], report['malformed']), (3, 0))
        self.assertEqual(bot_report.totals(report, 'ChatGPT-User')[0], 2)

    def test_referrals_are_page_visits_by_people(self):
        google = 'https://www.google.com/'
        report = bot_report.read_log([
            line('/', referer=google), line('/event/5-x', referer='https://www.google.co.uk/url?q=fomo'),
            line('/?utm_source=chatgpt.com'), line('/', referer='https://chatgpt.com/'),
            line('/events/today', referer='https://www.perplexity.ai/search/x'),
            # None of these: a bot, an error, a file, no scheme, a look-alike, mail, the page's own files
            line('/', CHATGPT, referer='https://chatgpt.com/'), line('/', 'python-requests/2.32', referer=google),
            line('/admin', referer=google, status=404), line('/favicon.ico', referer=google),
            line('/', referer='www.google.com'), line('/', referer='https://www.bing.nyc/'),
            line('/', referer='https://mail.google.com/'), line('/', referer='https://notclaude.ai/'),
            line('/data/a.json', referer='https://fomo.nyc/?utm_source=chatgpt.com'), line('/', referer='https://[x'),
        ])
        self.assertEqual(report['referrals'], {'google': {'referer': 2}, 'chatgpt.com': {'utm': 1, 'referer': 1},
                                               'perplexity.ai': {'referer': 1}})

    def test_mcp_counts_any_client_by_its_product_name(self):
        report = bot_report.read_log([
            line('/mcp', CLAUDE_USER, method='POST'), line('/mcp', 'python-httpx/0.28.1', method='POST'),
            line('/mcp', 'node', method='POST', day='03/Dec/2026'), line('/mcp', '-'), line('/mcp'),
            line('/mcp', '203.0.113.77/1.0')])
        self.assertEqual(report['mcp'], {
            '2026-12-02': {'Claude-User': 1, 'python-httpx': 1, 'unnamed': 2, 'browser': 1}, '2026-12-03': {'node': 1}})

    def test_automated_clients_outside_the_table_are_named(self):
        report = bot_report.read_log([line('/', 'Muse-PersonalAgent/0.3'), line('/', 'curl/8.5.0'), line('/'), line('/', '-'),
                                      line('/', 'Mozilla/5.0 (compatible; Kaupr/1.0; +https://kaupr.com/about/crawler)')])
        self.assertEqual(report['unlisted_bots'], {'Muse-PersonalAgent': 1, 'curl': 1, 'Kaupr': 1, 'unnamed': 1})


class RunTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)

    def run_report(self, lines, month='2026-12'):
        log = self.dir / 'log.gz'
        log.write_bytes(gzip.compress(''.join(lines).encode()))
        out = io.StringIO()
        with patch.object(sys, 'argv', ['bot_report.py', '--month', month, '--file', str(log),
                                        '--save-dir', str(self.dir / 'saved')]), contextlib.redirect_stdout(out):
            bot_report.main()
        return out.getvalue()

    def saved(self, month='2026-12'):
        return (self.dir / 'saved' / f'{month}.json').read_text()

    def test_no_address_is_saved_or_printed(self):
        lines = [line('/', CHATGPT, ip=ip) for ip in IPS] + [line('/mcp', ip=IPS[1])] + [
            line(f'/proxy/{ip}/x', CHATGPT, status=404) for ip in IPS] + [
            line('/mcp', f'{IPS[0]} bot'), line('/', f'crawler-{IPS[0]}'), line('/', referer=f'https://{IPS[2]}/')]
        text = self.run_report(lines) + self.saved()
        for ip in IPS:
            self.assertNotIn(ip, text)
        self.assertIn('/proxy/[ip]/x', text)

    def test_a_log_with_fewer_requests_never_replaces_a_saved_month(self):
        self.run_report([line('/', CHATGPT)] * 3)
        full = self.saved()
        out = self.run_report([line('/', CHATGPT)])
        self.assertEqual(self.saved(), full)
        self.assertIn('Kept the saved 2026-12', out)
        self.assertRegex(out, r'ChatGPT-User +3 ')
        self.run_report([line('/', CHATGPT)] * 4)
        self.assertEqual(json.loads(self.saved())['requests'], 4)

    def test_the_month_before_is_compared_by_day(self):
        self.run_report([line('/', CHATGPT, day='01/Nov/2026'), line('/', CLAUDEBOT, day='03/Nov/2026')], '2026-11')
        out = self.run_report([line('/', CHATGPT)] * 4)
        self.assertIn('Compared with 2026-11, which covers 2 days', out)
        self.assertRegex(out, r'ChatGPT-User +4 +4\.0 +0\.5 ')
        self.assertRegex(out, r'ClaudeBot +0 +0\.0 +0\.5 ')  # gone this month
        self.assertIn('can be faked', out)

    def test_an_unreadable_log_or_another_month_saves_nothing(self):
        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as stopped:
                self.run_report([line('/', day='30/Nov/2026')])
            self.assertEqual(stopped.exception.code, 2)
            with patch.object(gzip, 'compress', lambda data: b'\x1f\x8b\x08\x00cut'), self.assertRaises(SystemExit) as stopped:
                self.run_report([])
            self.assertEqual(stopped.exception.code, 2)
        self.assertFalse((self.dir / 'saved').exists())


if __name__ == '__main__':
    unittest.main()
