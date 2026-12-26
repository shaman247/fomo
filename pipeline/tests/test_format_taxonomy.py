import re
import sys
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts'))
import event_types as et
from event_types import separate_format_topics

class FormatTaxonomyTests(unittest.TestCase):
    def test_root_sports_topic_survives_separation_while_game_format_does_not(self):
        rows=[{'name':'Format'}, {'name':'Performance','parents':['Format']},
              {'name':'Sports','parents':['Performance']},
              {'name':'Soccer','parents':['Sports']},
              {'name':'Game','parents':['Participatory']}, {'name':'Games','parents':[]},
              {'name':'Reading','parents':['Performance','Literature']}]
        topics, hidden=separate_format_topics(rows)
        graph={t['name']:t.get('parents',[]) for t in topics}
        self.assertEqual(graph,{'Sports':[],'Soccer':['Sports'],'Games':[],'Reading':['Literature']})
        self.assertIn('Game',hidden)
        self.assertNotIn('Sports',hidden)
        self.assertEqual(rows[2]['parents'],['Performance'])

    def test_storytime_is_a_performance_format_and_stays_a_family_topic(self):
        performance=et.EVENT_TYPES_BY_CATEGORY['Performance']
        self.assertEqual(performance[performance.index('Reading')+1],'Storytime')
        self.assertEqual(list(et.TYPE_EMOJI.values()).count(et.TYPE_EMOJI['Storytime']),1)
        rows=[{'name':'Family'},{'name':'Storytime','parents':['Family','Performance']},
              {'name':'Baby Storytime','parents':['Storytime']}]
        topics,hidden=separate_format_topics(rows)
        self.assertEqual({t['name']:t.get('parents',[]) for t in topics},
                         {'Family':[],'Storytime':['Family'],'Baby Storytime':['Storytime']})
        self.assertNotIn('Storytime',hidden)

    def test_labels_rename_stored_types_without_naming_another_one(self):
        self.assertEqual(et.TYPE_LABELS,{'Open Practice':'Drop-In Activity','Service':'Worship Service',
                                         'Drop-In Service':'Walk-In Help'})
        self.assertLessEqual(set(et.TYPE_LABELS),set(et.EVENT_TYPES))
        self.assertFalse(set(et.TYPE_LABELS.values()) & et.VALID_EVENT_TYPES)

    def test_export_publishes_labels_beside_the_stored_names(self):
        import exporter
        cursor=MagicMock()
        cursor.fetchall.return_value=[]
        with patch('db.get_tag_hierarchy_for_export',return_value=[]), \
                patch('tag_hierarchy_policy.validate_hierarchy'), \
                patch('db.get_tag_aliases_for_export',return_value={}), \
                patch('db.get_tag_aliases',return_value={}), \
                patch('db.get_tag_disambiguations',return_value={}), \
                patch('exporter.write_json') as write:
            exporter.export_tag_hierarchy(cursor)
        files={Path(call.args[0]).name:call.args[1] for call in write.call_args_list}
        output=files['tag_hierarchy.json']
        self.assertEqual(files['retired_tags.json'],{})
        self.assertEqual(output['format_labels'],et.TYPE_LABELS)
        self.assertIn('Service',output['formats']['Gathering'])
        self.assertIn('Storytime',output['formats']['Performance'])
        self.assertNotIn('Storytime',output['format_only_tags'])


class RetiredTagTests(unittest.TestCase):
    def test_former_filters_keep_an_id_for_old_links(self):
        from exporter import retired_tag_names
        row=lambda i,name,type_='keyword',emoji='x',scope='event': dict(id=i,name=name,type=type_,emoji=emoji,scope=scope)
        rows=[row(1,'Podcast'),row(2,'Argentine Tango'),row(3,'Jazz','tag'),row(4,'random word',emoji=None),row(5,'Bar',scope='venue')]
        self.assertEqual(retired_tag_names(rows,{'Argentine Tango':'Tango'}),{1:'Podcast',2:'Tango'})


class StorytimeDriftTests(unittest.TestCase):
    """scripts/audit_event_types.py; MariaDB reads the same patterns, ignoring case."""

    def flagged(self,name,event_type):
        import audit_event_types as audit
        return [label for label,regex,allowed in audit.DRIFT_RULES
                if 'Storytime' in allowed and re.search(regex,name,re.I) and event_type not in allowed]

    def test_read_aloud_titles_with_another_type_are_drift(self):
        for name in ('Bilingual Storytime','Story Time','Cello Story-Time for Little Ones','Drag Story Hour',
                     'Baby Lapsit','Toddler Time','Babies & Books','Mother Goose'):
            with self.subTest(name=name):
                self.assertTrue(self.flagged(name,'Reading'))
                self.assertFalse(self.flagged(name,'Storytime'))
        self.assertTrue(self.flagged('PreSchool Storytime Ages 3.5- 5 yrs','Class'))

    def test_neighbouring_formats_are_not(self):
        for name,event_type in (('Storytime Yoga','Fitness'),('Lapsit Playdate','Open Practice'),
                                ('Fall Toddler Time Thursdays','Class'),('Short Story Hour','Discussion Group'),
                                ('Visual Storytelling','Class'),('Poetry Reading','Reading')):
            with self.subTest(name=name):
                self.assertFalse(self.flagged(name,event_type))
