"""Medium variants of cross-medium genre tags (2026-11-20, medium_variants.py)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import medium_variants as mv
from tag_canonicalization import normalize_tag_key as k

FAMS = {
    'Horror': {'Film': 'Horror / Film', 'Literature': 'Horror / Literature', 'Theater': 'Horror / Theater'},
    'Opera': {'Film': 'Opera / Film', 'Theater': 'Opera / Theater'},
    'Biography': {'Film': 'Biography / Film', 'Literature': 'Biography / Literature'},
}
PARENTS = {
    'Horror / Film': {'Film'}, 'Horror / Literature': {'Literature'}, 'Horror / Theater': {'Theater'},
    'Opera': {'Music'}, 'Opera / Film': {'Opera', 'Film'}, 'Opera / Theater': {'Opera', 'Theater'},
    'Biography / Film': {'Film'}, 'Biography / Literature': {'Literature'},
    'Cinema': {'Film'}, 'Book Club': {'Literature'}, 'Classical': {'Music'}, 'Games': set(),
}


def closure(name):
    out, queue = set(), list(PARENTS.get(name, ()))
    while queue:
        p = queue.pop()
        if p not in out:
            out.add(p)
            queue.extend(PARENTS.get(p, ()))
    return out


ANC = {k(n): closure(n) for n in PARENTS}
ROOTS = {k(r) for r in ('Film', 'Literature', 'Theater', 'Music', 'Games', 'Community')}


def resolve(tags, event_type, **kw):
    return mv.resolve(tags, event_type, FAMS, ANC, ROOTS, **kw)


class ResolveTests(unittest.TestCase):
    def test_event_type_wins_over_cotags(self):
        tags, diff = resolve(['Horror / Literature', 'Literature', 'Book Club'], 'Screening')
        self.assertIn('Horror / Film', tags)
        self.assertIn('Film', tags)
        self.assertNotIn('Horror / Literature', tags)
        # Literature is still implied by Book Club, so it stays.
        self.assertIn('Literature', tags)

    def test_orphaned_media_root_is_dropped(self):
        tags, diff = resolve(['Horror / Literature', 'Literature'], 'Screening')
        self.assertEqual(sorted(tags), ['Film', 'Horror / Film'])
        self.assertEqual(diff['removed'], ['Horror / Literature', 'Literature'])

    def test_bare_resolves_by_type(self):
        tags, _ = resolve(['Horror'], 'Theater Show')
        self.assertEqual(sorted(tags), ['Horror / Theater', 'Theater'])

    def test_storytime_counts_as_literature_like_reading(self):
        for event_type in ('Reading', 'Storytime'):
            tags, _ = resolve(['Horror / Film', 'Film'], event_type)
            self.assertEqual(sorted(tags), ['Horror / Literature', 'Literature'])

    def test_media_type_without_variant_gets_bare_keyword(self):
        tags, _ = resolve(['Biography / Literature', 'Literature'], 'Theater Show')
        self.assertEqual(tags, ['Biography', 'Other'])

    def test_non_media_type_uses_cotags(self):
        tags, _ = resolve(['Horror', 'Cinema', 'Film'], 'Talk')
        self.assertIn('Horror / Film', tags)

    def test_root_alone_is_not_evidence(self):
        tags, _ = resolve(['Horror / Film', 'Film', 'Games'], 'Game')
        self.assertEqual(sorted(tags), ['Games', 'Horror'])

    def test_untyped_left_alone(self):
        tags, diff = resolve(['Horror / Literature', 'Literature'], None)
        self.assertEqual(tags, ['Horror / Literature', 'Literature'])
        self.assertEqual(diff, {'removed': [], 'added': []})

    def test_untyped_cotags_mode(self):
        tags, _ = resolve(['Horror', 'Book Club', 'Literature'], None, untyped='cotags')
        self.assertIn('Horror / Literature', tags)

    def test_bare_curated_base_is_kept_as_ancestor(self):
        tags, _ = resolve(['Opera', 'Music', 'Classical'], 'Theater Show')
        self.assertEqual(sorted(tags), ['Classical', 'Music', 'Opera', 'Opera / Theater', 'Theater'])
        tags, _ = resolve(['Opera / Theater', 'Opera', 'Theater', 'Music'], 'Concert')
        self.assertEqual(sorted(tags), ['Music', 'Opera'])

    def test_blocked_variant_falls_back_to_bare(self):
        tags, diff = resolve(['Horror'], 'Screening', blocked=['Horror / Film'])
        self.assertEqual(tags, ['Horror'])
        tags, _ = resolve(['Horror / Literature', 'Literature'], 'Screening', blocked=['Horror / Film'])
        self.assertEqual(tags, ['Horror', 'Other'])

    def test_blocked_root_not_written(self):
        tags, _ = resolve(['Horror'], 'Screening', blocked=['Film'])
        self.assertEqual(tags, ['Horror / Film', 'Other'])

    def test_own_medium_root_is_kept(self):
        tags, _ = resolve(['Biography / Film', 'Film', 'Theater'], 'Theater Show')
        self.assertEqual(sorted(tags), ['Biography', 'Theater'])

    def test_idempotent(self):
        cases = [(['Horror / Literature', 'Literature'], 'Screening'), (['Opera'], 'Theater Show'),
                 (['Horror', 'Cinema'], 'Talk'), (['Biography / Film', 'Film'], 'Reading')]
        for tags, event_type in cases:
            once, _ = resolve(tags, event_type)
            twice, diff = resolve(once, event_type)
            self.assertEqual(sorted(once), sorted(twice))
            self.assertEqual(diff, {'removed': [], 'added': []})

    def test_unrelated_tags_untouched(self):
        tags, diff = resolve(['Jazz', 'Music'], 'Screening')
        self.assertEqual(tags, ['Jazz', 'Music'])

    def test_families_config_validation(self):
        self.assertEqual(mv.families({'tag_hierarchy': {'medium_splits': {'X': ['Film', 'Theater']}}}),
                         {'X': {'Film': 'X / Film', 'Theater': 'X / Theater'}})
        with self.assertRaises(ValueError):
            mv.families({'tag_hierarchy': {'medium_splits': {'X': ['Film', 'Music']}}})

    def test_one_root_family_needs_a_curated_bare_home(self):
        # 2026-11-27: Comedy (a filter root) splits only Comedy / Film.
        cfg = {'frontend': {'filter_roots': {'tag': ['Comedy', 'Film']}},
               'tag_hierarchy': {'medium_splits': {'Comedy': ['Film']},
                                 'medium_split_home_types': {'Comedy': ['Comedy Show']}}}
        fams = mv.families(cfg)
        self.assertEqual(fams, {'Comedy': {'Film': 'Comedy / Film'}})
        self.assertEqual(fams['Comedy'].home_types, {'Comedy Show'})
        opera = {'tag_hierarchy': {'parents': {'event': {'Opera': ['Music']}}, 'medium_splits': {'Opera': ['Film']}}}
        self.assertEqual(mv.families(opera), {'Opera': {'Film': 'Opera / Film'}})
        for bad in ({'tag_hierarchy': {'medium_splits': {'Horror': ['Film']}}},  # keyword bare: no home
                    {'tag_hierarchy': {'parents': {'event': {'X': ['Theater']}}, 'medium_splits': {'X': ['Film']}}},
                    {**cfg, 'tag_hierarchy': {'medium_splits': {'Comedy': ['Film']},
                                              'medium_split_home_types': {'Comedy': ['Screening']}}},
                    {**cfg, 'tag_hierarchy': {'medium_splits': {'Comedy': ['Film']},
                                              'medium_split_home_types': {'Other': ['Comedy Show']}}}):
            with self.assertRaises(ValueError):
                mv.families(bad)


COMEDY_CFG = {'frontend': {'filter_roots': {'tag': ['Comedy']}},
              'tag_hierarchy': {'medium_splits': {'Comedy': ['Film']},
                                'medium_split_home_types': {'Comedy': ['Comedy Show']}}}
COMEDY_PARENTS = {'Comedy / Film': {'Film'}, 'Stand-up': {'Comedy'}, 'Cinema': {'Film'}, 'Matinee': {'Film'}}
COMEDY_ANC = {k(n): set(p) | {a for q in p for a in COMEDY_PARENTS.get(q, ())} for n, p in COMEDY_PARENTS.items()}
COMEDY_ROOTS = {k(r) for r in ('Comedy', 'Film', 'Theater', 'Literature', 'Music')}


class ComedyFamilyTests(unittest.TestCase):
    """Bare Comedy is the live-comedy chip; only screenings take Comedy / Film."""

    def resolve(self, tags, event_type):
        return mv.resolve(tags, event_type, mv.families(COMEDY_CFG), COMEDY_ANC, COMEDY_ROOTS)

    def test_screening_takes_film_variant(self):
        tags, diff = self.resolve(['Comedy', 'Cinema', 'Film'], 'Screening')
        self.assertEqual(sorted(tags), ['Cinema', 'Comedy / Film', 'Film'])
        self.assertEqual(diff['removed'], ['Comedy'])

    def test_theater_show_and_reading_keep_bare(self):
        for event_type in ('Theater Show', 'Reading'):
            tags, diff = self.resolve(['Comedy'], event_type)
            self.assertEqual(tags, ['Comedy'])
        tags, _ = self.resolve(['Comedy / Film', 'Film'], 'Theater Show')
        self.assertEqual(tags, ['Comedy'])

    def test_home_type_ignores_film_cotags(self):
        # "Matinee with Ry Daddy": a stand-up matinee is not a film.
        tags, diff = self.resolve(['Comedy', 'Stand-up', 'Matinee', 'Film'], 'Comedy Show')
        self.assertEqual(diff, {'removed': [], 'added': []})
        tags, diff = self.resolve(['Comedy / Film', 'Stand-up', 'Cinema', 'Film'], 'Comedy Show')
        self.assertIn('Comedy', tags)
        self.assertNotIn('Comedy / Film', tags)

    def test_other_types_still_use_cotags(self):
        tags, _ = self.resolve(['Comedy', 'Cinema', 'Film'], 'Talk')
        self.assertIn('Comedy / Film', tags)
        tags, _ = self.resolve(['Comedy', 'Music'], 'Concert')
        self.assertEqual(tags, ['Comedy', 'Music'])

    def test_idempotent(self):
        for tags, event_type in ((['Comedy', 'Cinema'], 'Screening'), (['Comedy', 'Matinee'], 'Comedy Show'),
                                 (['Comedy / Film', 'Film'], 'Reading')):
            once, _ = self.resolve(tags, event_type)
            twice, diff = self.resolve(once, event_type)
            self.assertEqual(diff, {'removed': [], 'added': []})


CONFLICT_PARENTS = dict(COMEDY_PARENTS, **{'Dark Comedy': {'Comedy'}})
CONFLICT_ANC = {k(n): set(p) | {a for q in p for a in CONFLICT_PARENTS.get(q, ())}
                for n, p in CONFLICT_PARENTS.items()}


class ChildConflictTests(unittest.TestCase):
    """2026-12-04: a screening on Comedy / Film that keeps a curated Comedy child
    (Mixed Nuts 327538, Dark Comedy) still implies bare Comedy; it gets a block."""

    fams = mv.families(COMEDY_CFG)

    def test_resolved_screening_with_child_conflicts(self):
        tags, _ = mv.resolve(['Comedy', 'Dark Comedy', 'Cinema', 'Film'], 'Screening', self.fams,
                             CONFLICT_ANC, COMEDY_ROOTS)
        self.assertIn('Comedy / Film', tags)
        self.assertNotIn('Comedy', tags)
        self.assertEqual(mv.child_conflicts(tags, self.fams, CONFLICT_ANC), ['Comedy'])

    def test_no_conflict_without_child_or_with_base_or_block(self):
        self.assertEqual(mv.child_conflicts(['Comedy / Film', 'Film'], self.fams, CONFLICT_ANC), [])
        self.assertEqual(mv.child_conflicts(['Comedy', 'Dark Comedy'], self.fams, CONFLICT_ANC), [])
        self.assertEqual(mv.child_conflicts(['Comedy / Film', 'Dark Comedy', 'Film'], self.fams, CONFLICT_ANC,
                                            blocked=['Comedy']), [])
        # A child without the variant (a Theater Show) is not a conflict.
        self.assertEqual(mv.child_conflicts(['Dark Comedy'], self.fams, CONFLICT_ANC), [])

    def test_variant_under_its_bare_base_never_conflicts(self):
        # Opera / Film sits under Opera, so Opera stays and nothing is blocked.
        tags, _ = mv.resolve(['Opera', 'Cinema'], 'Screening', FAMS, ANC, ROOTS)
        self.assertEqual(mv.child_conflicts(tags, FAMS, ANC), [])

    def test_sweep_blocks_conflict_once(self):
        cur = SweepCursor({1: ('Mixed Nuts', 'Screening', ['Comedy / Film', 'Dark Comedy', 'Film'])})
        changes, counts = mv.sweep(cur, CONFLICT_ANC, COMEDY_ROOTS, fams=self.fams, apply=True)
        self.assertEqual(changes, [])
        self.assertEqual(counts['blocks_added'], 1)
        self.assertEqual(cur.blocks, {1: ['Comedy']})
        changes, counts = mv.sweep(cur, CONFLICT_ANC, COMEDY_ROOTS, fams=self.fams, apply=True)
        self.assertEqual(counts['blocks_added'], 0)

    def test_sweep_preview_writes_nothing(self):
        cur = SweepCursor({1: ('Mixed Nuts', 'Screening', ['Comedy / Film', 'Dark Comedy', 'Film'])})
        _, counts = mv.sweep(cur, CONFLICT_ANC, COMEDY_ROOTS, fams=self.fams, apply=False)
        self.assertEqual(counts['blocks_added'], 1)
        self.assertEqual(cur.blocks, {})


class SweepCursor:
    """Just enough SQL for sweep over already-resolved events."""

    def __init__(self, events):
        self.events, self.blocks, self._rows = events, {}, []

    def execute(self, sql, params=()):
        if sql.startswith('SELECT id FROM tags'):
            self._rows = [(i,) for i, _ in enumerate(params)]
        elif sql.startswith('SELECT DISTINCT e.id'):
            self._rows = [(e, n, t) for e, (n, t, _) in sorted(self.events.items())]
        elif sql.startswith('SELECT t.name FROM event_tags'):
            self._rows = [(n,) for n in self.events[params[0]][2]]
        elif sql.startswith('SELECT event_type'):
            self._rows = [(self.events[params[0]][1],)]
        elif 'FROM event_tag_blocks' in sql:
            self._rows = [(b,) for b in self.blocks.get(params[0], [])]
        elif sql.startswith('INSERT IGNORE INTO event_tag_blocks'):
            event_id, reason, name = params
            assert reason == mv.CHILD_CONFLICT_REASON
            if name not in self.blocks.setdefault(event_id, []):
                self.blocks[event_id].append(name)
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class FakeCursor:
    """Just enough SQL for gate_event_tags/rewrite_history."""

    def __init__(self, event_type, blocks=(), history=()):
        self.event_type, self.blocks, self.history = event_type, list(blocks), list(history)
        self._rows = []

    def execute(self, sql, params=()):
        if sql.startswith('SELECT event_type'):
            self._rows = [(self.event_type,)]
        elif 'event_tag_blocks' in sql:
            self._rows = [(b,) for b in self.blocks]
        elif sql.startswith('SELECT tag FROM crawl_event_tags'):
            self._rows = [(t,) for t in self.history]
        elif sql.startswith('DELETE FROM crawl_event_tags'):
            gone = set(params[1:])
            self.history = [t for t in self.history if t not in gone]
        elif sql.startswith('INSERT INTO crawl_event_tags'):
            self.history.append(params[1])
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows


class GateTests(unittest.TestCase):
    def test_gate_resolves_and_normalizes_history(self):
        cur = FakeCursor('Screening', history=['Horror / Literature', 'Literature'])
        tags = mv.gate_event_tags(cur, 1, ['Horror / Literature', 'Literature', 'Horror'], ANC, ROOTS,
                                  fams=FAMS, crawl_event_id=9)
        self.assertEqual(sorted(tags), ['Film', 'Horror / Film'])
        self.assertEqual(sorted(cur.history), ['Film', 'Horror / Film'])

    def test_gate_keeps_genre_the_current_source_names(self):
        # The vote dropped the genre; the current crawl tagged it bare.
        cur = FakeCursor('Screening', history=['Horror', 'Cinema'])
        tags = mv.gate_event_tags(cur, 1, ['Cinema', 'Film'], ANC, ROOTS, fams=FAMS, crawl_event_id=9)
        self.assertEqual(sorted(tags), ['Cinema', 'Film', 'Horror / Film'])
        self.assertEqual(sorted(cur.history), ['Cinema', 'Film', 'Horror / Film'])

    def test_gate_no_family_member_is_a_noop(self):
        cur = FakeCursor('Screening')
        self.assertEqual(mv.gate_event_tags(cur, 1, ['Jazz'], ANC, ROOTS, fams=FAMS), ['Jazz'])

    def test_gate_untyped_leaves_history(self):
        cur = FakeCursor(None, history=['Horror / Literature', 'Literature'])
        tags = mv.gate_event_tags(cur, 1, ['Horror / Literature', 'Literature'], ANC, ROOTS,
                                  fams=FAMS, crawl_event_id=9)
        self.assertEqual(tags, ['Horror / Literature', 'Literature'])
        self.assertEqual(cur.history, ['Horror / Literature', 'Literature'])


if __name__ == '__main__':
    unittest.main()
