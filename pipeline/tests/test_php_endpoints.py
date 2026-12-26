"""The PHP that answers requests: src/api (public beacons and feedback) and src/admin (local only).

Runs the real files under PHP's built-in server, on a temporary copy that points at a
temporary database. The X-Test-Client header stands in for the client address.
"""
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'pipeline'))
sys.path.insert(0, str(ROOT / 'scripts'))

PHP = shutil.which('php') or next((p for p in ('/Applications/XAMPP/bin/php',) if os.path.exists(p)), None)
TEMP_DB = os.environ.get('FOMO_TEST_TEMP_DB') == '1'
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 Version/18.0 Safari/605.1.15'


class PhpServer(unittest.TestCase):
    """Serves `folder` (a path under src/) from a temporary web root."""
    folder = ''

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.web = cls.root / 'web'
        shutil.copytree(ROOT / 'src' / cls.folder, cls.web / cls.folder)
        cls.prepare()
        (cls.root / 'client.php').write_text(
            "<?php if (isset($_SERVER['HTTP_X_TEST_CLIENT'])) $_SERVER['REMOTE_ADDR'] = $_SERVER['HTTP_X_TEST_CLIENT'];")
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            cls.port = probe.getsockname()[1]
        cls.log = open(cls.root / 'server.log', 'wb')
        cls.addClassCleanup(cls.log.close)
        environment = os.environ | {'FOMO_ANALYTICS_DIR': str(cls.root / 'analytics'),
                                    'FOMO_CLIENT_ERROR_DIR': str(cls.root / 'client_errors'),
                                    'FOMO_FEEDBACK_DIR': str(cls.root / 'feedback'),
                                    'FOMO_WEATHER_DIR': str(cls.root / 'weather')} | cls.environment()
        cls.server = subprocess.Popen(
            [PHP, '-d', f'auto_prepend_file={cls.root}/client.php', '-d', 'log_errors=1', '-d', 'display_errors=0',
             '-S', f'127.0.0.1:{cls.port}', '-t', str(cls.web)], stdout=cls.log, stderr=cls.log, env=environment)
        cls.addClassCleanup(cls.stop)
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', cls.port), 0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError('php -S did not start')

    @classmethod
    def prepare(cls):
        """Edit the copied files before the server starts."""

    @classmethod
    def environment(cls):
        """More environment variables for the server."""
        return {}

    @classmethod
    def stop(cls):
        cls.server.terminate()
        cls.server.wait()

    def request(self, method, path, body=None, client='127.0.0.1', **headers):
        headers = {'User-Agent': UA, 'X-Test-Client': client, 'Host': 'localhost'} | {
            name.replace('_', '-'): value for name, value in headers.items()}
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        connection.request(method, path, body if isinstance(body, (str, bytes, type(None))) else json.dumps(body), headers)
        response = connection.getresponse()
        text = response.read().decode()
        connection.close()
        return response.status, text

    def state(self, name, file='ratelimit.json'):
        return json.loads((self.root / name / file).read_text())


@unittest.skipUnless(PHP, 'PHP is not installed')
class BeaconTests(PhpServer):
    folder = 'api'

    def setUp(self):
        for name in ('analytics', 'client_errors'):
            shutil.rmtree(self.root / name, ignore_errors=True)

    def analytics(self, body=None, client='198.51.100.1', **headers):
        return self.request('POST', '/api/analytics.php', body or {'type': 'view', 'page': 'home'}, client, **headers)[0]

    def views(self):
        file = next(path for path in (self.root / 'analytics').glob('20*.json'))
        return json.loads(file.read_text())['views']

    def test_one_client_cannot_fill_the_hour_by_changing_its_user_agent(self):
        for n in range(130):
            self.assertEqual(self.analytics(User_Agent=f'{UA} n{n}'), 204)
        self.assertEqual(self.views(), 120)
        self.analytics(client='198.51.100.2')
        self.assertEqual(self.views(), 121)

    def test_an_ipv6_client_is_its_64_bit_network(self):
        for n in range(130):
            self.analytics(client=f'2001:db8:0:1::{n:x}')
        self.assertEqual(self.views(), 120)
        self.analytics(client='2001:db8:0:2::1')
        self.assertEqual(self.views(), 121)

    def test_the_stored_counter_holds_no_address_and_starts_over_each_hour(self):
        self.analytics()
        state = self.state('analytics')
        self.assertNotIn('198.51.100.1', json.dumps(state))
        self.assertEqual(list(state['clients'].values()), [1])
        state.update(hour='2000010100', totals={'all': 99999})
        (self.root / 'analytics' / 'ratelimit.json').write_text(json.dumps(state))
        self.analytics()
        fresh = self.state('analytics')
        self.assertEqual(fresh['totals'], {'all': 1})
        self.assertNotEqual(fresh['salt'], state['salt'])
        self.assertNotEqual(list(fresh['clients']), list(state['clients']))
        self.assertEqual(self.views(), 2)

    def test_the_counter_file_of_the_previous_version_is_accepted(self):
        import datetime
        hour = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H')
        (self.root / 'analytics').mkdir()
        (self.root / 'analytics' / 'ratelimit.json').write_text(json.dumps({'hour': hour, 'total': 5}))
        self.assertEqual(self.analytics(), 204)
        self.assertEqual(self.views(), 1)

    def test_fields_of_the_wrong_type_do_not_crash(self):
        wrong = {key: ['x'] for key in ('page', 'viewport', 'screen', 'tz', 'lang', 'ref', 'utm', 'bundle', 'platform',
                                        'dpr', 'ready', 'actions', 'seconds')}
        self.assertLess(self.analytics(wrong | {'type': 'view'}), 500)
        self.assertLess(self.analytics(wrong | {'type': 'engage'}), 500)
        status, _ = self.request('POST', '/api/client_errors.php', wrong | {'kind': 'error', 'message': 'boom'})
        self.assertEqual(status, 204)
        entry = json.loads((self.root / 'client_errors' / 'client_errors.log').read_text())
        self.assertEqual((entry['message'], entry['bundle'], entry['tz'], entry['viewport']), ('boom', '', '', ''))

    def test_error_reports_are_capped_per_client_and_per_class(self):
        def report(client, **fields):
            return self.request('POST', '/api/client_errors.php',
                                {'kind': 'error', 'message': 'boom'} | fields, client)[0]
        for n in range(25):
            self.assertEqual(report('198.51.100.1'), 204)
        log = self.root / 'client_errors' / 'client_errors.log'
        self.assertEqual(len(log.read_text().splitlines()), 20)
        for n in range(60):
            report(f'203.0.113.{n}', wd=True)
        self.assertEqual(self.state('client_errors')['totals'], {'real': 20, 'automated': 50})
        self.assertEqual(report('203.0.113.99'), 204)
        self.assertEqual(len(log.read_text().splitlines()), 71)

    def test_the_tablet_app_counts_as_a_real_visitor_in_php_and_python(self):
        import client_errors
        app = 'Version/27.0 Mobile/15E148 Safari/604.1 FomoApp/1.0'
        tablet = f'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) {app}'
        renderer = f'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) {app}'
        for ua, expected in ((tablet, 'real'), (renderer, 'automated')):
            self.request('POST', '/api/client_errors.php',
                         {'kind': 'error', 'message': 'boom', 'viewport': '1032x1324', 'screen': '1032x1376'}, User_Agent=ua)
            entry = json.loads((self.root / 'client_errors' / 'client_errors.log').read_text().splitlines()[-1])
            self.assertEqual(entry['traffic'], expected)
            del entry['traffic']
            self.assertEqual(client_errors.traffic_of(entry)[0], expected)


@unittest.skipUnless(PHP, 'PHP is not installed')
class WeatherTests(PhpServer):
    """weather.php, asking a stand-in for Open-Meteo."""
    folder = 'api'
    GOOD = {'current': {'time': '2026-12-25T18:00', 'interval': 900, 'temperature_2m': 38.2, 'weather_code': 3, 'is_day': 1}}

    @classmethod
    def environment(cls):
        class Service(BaseHTTPRequestHandler):
            def do_GET(self):
                cls.asked.append((self.path, dict(self.headers)))
                time.sleep(cls.delay)
                body = json.dumps(cls.answer).encode()
                self.send_response(cls.status)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        service = ThreadingHTTPServer(('127.0.0.1', 0), Service)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        cls.addClassCleanup(service.server_close)
        cls.addClassCleanup(service.shutdown)
        # Several workers, or php -S answers one request at a time
        return {'FOMO_WEATHER_URL': f'http://127.0.0.1:{service.server_port}/v1/forecast', 'PHP_CLI_SERVER_WORKERS': '4'}

    def setUp(self):
        type(self).asked, type(self).delay, type(self).status, type(self).answer = [], 0, 200, self.GOOD
        shutil.rmtree(self.root / 'weather', ignore_errors=True)
        self.configure({'latitude': 40.7, 'longitude': -73.97, 'unit': 'fahrenheit'})

    def configure(self, place):
        (self.web / 'api' / 'weather_config.json').write_text(json.dumps(place))

    def get(self, path='/api/weather.php', **headers):
        status, text = self.request('GET', path, None, '198.51.100.7', **headers)
        return status, json.loads(text) if text else None

    def age(self, seconds, **more):
        """Make what is stored older."""
        file = self.root / 'weather' / 'now.json'
        state = json.loads(file.read_text())
        state['weather']['at'] -= seconds
        file.write_text(json.dumps(state | more))

    def test_it_answers_from_the_store_and_asks_again_after_ten_minutes(self):
        status, now = self.get()
        self.assertEqual((status, now['temperature'], now['unit'], now['code'], now['day']), (200, 38.2, 'F', 3, True))
        for _ in range(5):
            self.assertEqual(self.get()[1], now)
        self.assertEqual(len(self.asked), 1)
        self.age(601)
        type(self).answer = {'current': self.GOOD['current'] | {'temperature_2m': 41}}
        self.assertEqual(self.get()[1]['temperature'], 41)
        self.assertEqual(len(self.asked), 2)

    def test_the_service_learns_the_place_and_nothing_about_the_visitor(self):
        self.get('/api/weather.php?latitude=1&longitude=2', Cookie='a=b', Referer='https://example.com/private')
        path, headers = self.asked[0]
        self.assertEqual(urllib.parse.parse_qs(path.split('?')[1]), {
            'latitude': ['40.7'], 'longitude': ['-73.97'], 'current': ['temperature_2m,weather_code,is_day'],
            'temperature_unit': ['fahrenheit']})
        sent = json.dumps(headers)
        for private in ('198.51.100.7', 'Safari', 'a=b', 'example.com'):
            self.assertNotIn(private, sent)
        self.assertNotIn('198.51.100.7', (self.root / 'weather' / 'now.json').read_text())

    def test_a_failing_service_is_left_alone_for_two_minutes(self):
        type(self).status = 500
        for _ in range(4):
            self.assertEqual(self.get(), (204, None))
        self.assertEqual(len(self.asked), 1)
        file = self.root / 'weather' / 'now.json'
        file.write_text(json.dumps({'failed': int(time.time()) - 121}))
        type(self).status = 200
        self.assertEqual(self.get()[0], 200)

    def test_the_last_weather_stands_in_for_two_hours(self):
        self.get()
        for broken in ({}, {'current': {'temperature_2m': None, 'weather_code': 3}}, 'text', None):
            type(self).answer = broken
            self.age(700, failed=0)
            self.assertEqual(self.get()[1]['temperature'], 38.2)
        self.age(7200, failed=0)
        self.assertEqual(self.get(), (204, None))

    def test_visitors_who_come_together_cause_one_request_and_do_not_wait_for_it(self):
        self.get()
        self.age(601)
        type(self).delay = 1.0
        answers = []

        def visit():
            started = time.time()
            answers.append((self.get()[0], time.time() - started))
        visitors = [threading.Thread(target=visit) for _ in range(4)]
        for visitor in visitors:
            visitor.start()
        for visitor in visitors:
            visitor.join()
        self.assertEqual([status for status, _ in answers], [200] * 4)
        self.assertEqual(len(self.asked), 2)
        self.assertGreaterEqual(sum(seconds < 0.8 for _, seconds in answers), 2)

    def test_a_city_without_weather_has_none(self):
        (self.web / 'api' / 'weather_config.json').unlink()
        self.assertEqual(self.get(), (204, None))
        self.assertEqual(self.asked, [])

    def test_it_only_answers_get(self):
        self.assertEqual(self.request('POST', '/api/weather.php', {})[0], 405)

    def test_celsius(self):
        self.configure({'latitude': 52.5, 'longitude': 13.4, 'unit': 'celsius'})
        self.assertEqual(self.get()[1]['unit'], 'C')
        self.assertIn('temperature_unit=celsius', self.asked[0][0])


@unittest.skipUnless(PHP and TEMP_DB, 'set FOMO_TEST_TEMP_DB=1 to use a temporary database')
class DatabaseServer(PhpServer):
    @classmethod
    def setUpClass(cls):
        if cls is DatabaseServer:
            raise unittest.SkipTest('shared by the classes below')
        import mysql.connector
        cls.name = f'fomo_test_php_{uuid.uuid4().hex[:10]}'
        cls.connection = mysql.connector.connect(host='localhost', user='root', password='', autocommit=True)
        cls.addClassCleanup(cls.connection.close)
        cls.sql(f'CREATE DATABASE {cls.name} CHARACTER SET utf8mb4')
        cls.addClassCleanup(cls.sql, f'DROP DATABASE {cls.name}')
        cls.sql(f'USE {cls.name}')
        super().setUpClass()

    @classmethod
    def sql(cls, statement, values=()):
        cursor = cls.connection.cursor()
        cursor.execute(statement, values)
        return cursor.fetchall() if cursor.with_rows else None

    @classmethod
    def create_tables(cls, *names):
        schema = (ROOT / 'database' / 'schema.sql').read_text()
        cls.sql('SET FOREIGN_KEY_CHECKS = 0')
        for name in names:
            cls.sql(re.search(rf'CREATE TABLE IF NOT EXISTS {name} \(.*?\n\) ENGINE[^;]*', schema, re.S).group(0))


class FeedbackTests(DatabaseServer):
    folder = 'api'

    @classmethod
    def prepare(cls):
        cls.create_tables('feedback')
        example = (cls.web / 'api' / 'config.example.php').read_text()
        (cls.web / 'api' / 'config.php').write_text(example.replace("'DB_NAME', 'fomo'", f"'DB_NAME', '{cls.name}'"))

    def setUp(self):
        shutil.rmtree(self.root / 'feedback', ignore_errors=True)
        self.sql('DELETE FROM feedback')

    def send(self, body, client='198.51.100.1', **headers):
        status, text = self.request('POST', '/api/feedback.php', body, client, **headers)
        return status, json.loads(text) if text else None

    def rows(self):
        return self.sql('SELECT message, user_agent, page_url FROM feedback ORDER BY id')

    def test_stores_a_message(self):
        self.assertEqual(self.send({'message': ' Café 🎷 ', 'page_url': 'https://example.test/?q=1'}), (200, {'success': True}))
        self.assertEqual(self.rows(), [('Café 🎷', UA, 'https://example.test/?q=1')])

    def test_the_limit_counts_characters_like_the_form_does(self):
        self.assertEqual(self.send({'message': 'é' * 10000})[0], 200)
        self.assertEqual(self.send({'message': 'é' * 10001})[0], 400)
        self.assertEqual(len(self.rows()[0][0]), 10000)

    def test_a_long_address_is_cut_between_characters(self):
        self.assertEqual(self.send({'message': 'hi', 'page_url': 'x' + 'é' * 600})[0], 200)
        self.assertEqual(self.rows()[0][2], 'x' + 'é' * 499)

    def test_bad_bodies_are_refused(self):
        for body in ({'message': ['a']}, {'message': 5}, {'message': '  '}, {}, 'not json', '[]'):
            self.assertEqual(self.send(body)[0], 400, body)
        self.assertEqual(self.request('POST', '/api/feedback.php', {'message': 'x' * 70000})[0], 413)
        self.assertEqual(self.rows(), [])

    def test_other_sites_and_other_methods_are_refused(self):
        self.assertEqual(self.request('POST', '/api/feedback.php', {'message': 'x'}, Origin='https://other.test')[0], 403)
        self.assertEqual(self.request('OPTIONS', '/api/feedback.php', Origin='https://other.test')[0], 405)
        self.assertEqual(self.request('GET', '/api/feedback.php')[0], 405)
        self.assertEqual(self.send({'message': 'mine'}, Origin='http://localhost')[0], 200)
        self.assertEqual(self.rows(), [('mine', UA, None)])

    def test_one_sender_gets_ten_messages_an_hour(self):
        statuses = [self.send({'message': f'm{n}'})[0] for n in range(12)]
        self.assertEqual(statuses, [200] * 10 + [429] * 2)
        self.assertIn('Too many', self.send({'message': 'again'})[1]['error'])
        self.assertEqual(self.send({'message': 'someone else'}, '198.51.100.2')[0], 200)

    def test_a_message_is_kept_when_the_counter_cannot_be(self):
        (self.root / 'feedback').write_text('a file where the folder should be')
        self.addCleanup((self.root / 'feedback').unlink)
        self.assertEqual(self.send({'message': 'still here'})[0], 200)
        self.assertEqual(len(self.rows()), 1)

    def test_the_health_check_reads_the_table_and_writes_nothing(self):
        self.assertEqual(self.request('GET', '/api/feedback.php?check=1'), (200, '{"success":true}'))
        self.assertEqual(self.rows(), [])
        self.sql('RENAME TABLE feedback TO moved')
        try:
            status, text = self.request('GET', '/api/feedback.php?check=1')
        finally:
            self.sql('RENAME TABLE moved TO feedback')
        self.assertEqual((status, json.loads(text)), (500, {'success': False, 'error': 'Database error'}))


class AdminTests(DatabaseServer):
    folder = 'admin'

    @classmethod
    def prepare(cls):
        cls.create_tables('events', 'edits', 'websites', 'locations', 'tags', 'event_tags')
        config = cls.web / 'admin' / 'db_config.php'
        config.write_text(config.read_text().replace("'database' => 'fomo'", f"'database' => '{cls.name}'"))

    def setUp(self):
        self.sql('DELETE FROM events')
        self.sql('DELETE FROM edits')
        self.sql("INSERT INTO events (id, name, suppressed, reviewed) VALUES (7, 'Jazz', 0, 0)")

    def toggle(self, event_id=7, suppressed=True, **headers):
        status, text = self.request('POST', '/admin/api.php',
                                    {'action': 'toggle_suppressed', 'event_id': event_id, 'suppressed': suppressed}, **headers)
        return status, json.loads(text)

    def test_hiding_an_event_marks_it_reviewed_and_is_logged(self):
        self.assertEqual(self.toggle(X_Fomo_Admin='1'), (200, {'success': True, 'event_id': 7, 'suppressed': 1}))
        self.assertEqual(self.sql('SELECT suppressed, reviewed FROM events'), [(1, 1)])
        log = 'SELECT table_name, record_id, field_name, action, old_value, new_value, source, editor_info FROM edits ORDER BY id'
        self.assertEqual(self.sql(log), [('events', 7, 'suppressed', 'UPDATE', '0', '1', 'local', 'admin'),
                                         ('events', 7, 'reviewed', 'UPDATE', '0', '1', 'local', 'admin')])
        self.toggle(suppressed=False, X_Fomo_Admin='1')
        self.assertEqual(self.sql('SELECT suppressed, reviewed FROM events'), [(0, 1)])
        self.assertEqual(len(self.sql(log)), 3)

    def test_an_unknown_event_is_an_error(self):
        self.assertEqual(self.toggle(8, X_Fomo_Admin='1')[1], {'success': False, 'error': 'Event not found'})
        self.assertEqual(self.sql('SELECT COUNT(*) FROM edits'), [(0,)])

    def test_a_post_from_another_site_changes_nothing(self):
        self.assertEqual(self.toggle(Origin='https://other.test', Content_Type='text/plain')[0], 403)
        self.assertEqual(self.sql('SELECT suppressed, reviewed FROM events'), [(0, 0)])

    def test_only_this_machine_under_a_local_name_is_answered(self):
        self.assertEqual(self.request('GET', '/admin/index.php')[0], 200)
        self.assertEqual(self.request('GET', '/admin/index.php', Host='127.0.0.1:8080')[0], 200)
        self.assertEqual(self.request('GET', '/admin/index.php', Host='[::1]:8080', client='::1')[0], 200)
        for client, host in (('192.168.1.50', 'localhost'), ('127.0.0.1', 'rebound.test')):
            for page in ('index.php', 'api.php', 'events_detail.php'):
                self.assertEqual(self.request('GET', f'/admin/{page}', client=client, Host=host)[0], 403)


if __name__ == '__main__':
    unittest.main()
