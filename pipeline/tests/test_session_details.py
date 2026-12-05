import sys,json,sqlite3,unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from processor import group_event_occurrences
from session_details import refresh_source_session_details
class DetailsTests(unittest.TestCase):
 def row(self,day='2026-10-01',room='Heron Room',desc='Practice tai chi.',url='1'):
  return dict(name='Tai Chi',location='Library',location_id=1,sublocation=room,description=desc,start_date=day,start_time='10am',end_time='11am',url='https://example.org/event/'+url)
 def test_rooms_remain_tied_to_their_own_dates(self):
  e,=group_event_occurrences([self.row(),self.row('2026-10-14','Leroy Room',url='2')])
  self.assertEqual(e['description'],'Practice tai chi.');self.assertEqual(e['sublocation'],'Heron Room / Leroy Room')
  self.assertEqual(len(e['occurrences']),2);self.assertEqual({v['sublocation'] for v in e['session_details']},{'Heron Room','Leroy Room'})
 def test_same_time_roles_keep_both_eligibility_descriptions_and_links(self):
  e,=group_event_occurrences([self.row(desc='Grades K–2: make slime.'),self.row(desc='Teen volunteers earn service credit.',url='2')])
  self.assertIn(e['description'],('Grades K–2: make slime.','Teen volunteers earn service credit.'));self.assertNotIn('2026',e['description'])
  self.assertEqual({v['description'] for v in e['session_details']},{'Grades K–2: make slime.','Teen volunteers earn service credit.'});self.assertEqual(len(e['urls']),2)
 def test_later_restriction_and_monthly_topic_survive(self):
  e,=group_event_occurrences([self.row(desc='Book discussion: Title A.'),self.row('2026-12-12',desc='Title B. Not open to patrons registered for Baby & Me.',url='2')])
  self.assertNotIn('2026-',e['description']);self.assertTrue(any('Not open' in v['description'] for v in e['session_details']))
  self.assertTrue(any('Title A' in v['description'] for v in e['session_details']))
 def test_identical_program_keeps_simple_description(self):
  e,=group_event_occurrences([self.row(),self.row('2026-10-02',url='2')]);self.assertEqual(e['description'],'Practice tai chi.');self.assertNotIn('session_details',e)
 def test_unknown_room_does_not_assign_another_dates_room(self):
  e,=group_event_occurrences([self.row(room=''),self.row('2026-10-02',room='Outside Gregorys Coffee',url='2')]);self.assertFalse(e.get('sublocation'));self.assertNotIn('Gregorys',e['description'])
  self.assertIn('Outside Gregorys Coffee',{v['sublocation'] for v in e['session_details']})
class Cursor:
 def __init__(self,c):self.c=c.cursor()
 def execute(self,q,p=()):return self.c.execute(q.replace('%s','?'),p)
 def fetchone(self):return self.c.fetchone()
class RefreshTests(unittest.TestCase):
 def test_source_provenance_refreshes_but_manual_and_other_publisher_are_preserved(self):
  db=sqlite3.connect(':memory:');self.addCleanup(db.close);c=Cursor(db)
  for sql in ['CREATE TABLE events(id INT,description TEXT,sublocation TEXT)','CREATE TABLE crawl_results(id INT,website_id INT)','CREATE TABLE crawl_events(id INT,crawl_result_id INT,description TEXT)','CREATE TABLE event_sources(event_id INT,crawl_event_id INT)']:c.execute(sql)
  c.execute("INSERT INTO events VALUES(1,'Old source text','Room A'),(2,'Manual edit','Room A'),(3,'Other source text','Room A')")
  c.execute('INSERT INTO crawl_results VALUES(1,10),(2,10),(3,20)');c.execute("INSERT INTO crawl_events VALUES(1,1,'Old source text'),(2,2,'New details'),(3,3,'Other source text')")
  c.execute('INSERT INTO event_sources VALUES(1,1),(2,1),(3,3)')
  raw=json.dumps(dict(session_details=[{},{}],description='New details',sublocation='Varies by session; see description'))
  self.assertTrue(refresh_source_session_details(c,1,2,raw));self.assertFalse(refresh_source_session_details(c,2,2,raw));self.assertFalse(refresh_source_session_details(c,3,2,raw))
  c.execute('SELECT description FROM events WHERE id=2');self.assertEqual(c.fetchone()[0],'Manual edit')
 def test_unmarked_or_invalid_raw_data_cannot_trigger_update(self):
  from unittest.mock import Mock
  c=Mock()
  for raw in ['bad','null','{}',json.dumps({'session_details':[],'description':'text'})]:self.assertFalse(refresh_source_session_details(c,1,2,raw))
  c.execute.assert_not_called()
class SublocationOverflowTests(unittest.TestCase):
 """2026-11-25: two Pace sessions with long room lists joined past VARCHAR(255) and aborted the merge (MySQL 1406)."""
 def test_joined_room_label_over_255_chars_reads_varies_by_session(self):
  from session_details import MANY_ROOMS
  long_a='Environmental Classroom, Kessel Gottesman Room, Kessel Butcher Suite, Room 204, Kessel Gottesman Patio, Kessel Multipurpose Room, Kessel Student Center Lobby, Kessel Ballroom A, Kessel Ballroom B, Kessel Ballroom C'
  long_b=long_a.replace('Ballroom','Hall')
  self.assertGreater(len(long_a+' / '+long_b),255)
  row=lambda day,room,url:dict(name='SBCC Day',location='Pace',location_id=1,sublocation=room,description='Educators day.',start_date=day,start_time='9am',end_time='3pm',url='https://example.org/e/'+url)
  e,=group_event_occurrences([row('2027-01-15',long_a,'1'),row('2027-01-29',long_b,'2')])
  self.assertEqual(e['sublocation'],MANY_ROOMS)
 def test_refresh_writes_varies_by_session_for_an_already_stored_overlong_label(self):
  from unittest.mock import MagicMock
  from session_details import MANY_ROOMS
  c=MagicMock();c.fetchone.return_value=('old',)
  raw=json.dumps({'session_details':[{},{}],'description':'Educators day.','sublocation':'x'*300})
  self.assertTrue(refresh_source_session_details(c,1,2,raw))
  self.assertEqual(c.execute.call_args_list[-1][0][1][1],MANY_ROOMS)
 def test_short_joined_label_unchanged(self):
  e,=group_event_occurrences([DetailsTests.row(None),DetailsTests.row(None,'2026-10-14','Leroy Room',url='2')])
  self.assertEqual(e['sublocation'],'Heron Room / Leroy Room')
