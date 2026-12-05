"""Offline content similarity for events, places and tags; no DB mutations.

Run via scripts/build_similarity.py. See similarity.md for the artifact contract.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
from collections import Counter, defaultdict
from datetime import datetime, timezone
import gzip
import hashlib
import json
import math
from pathlib import Path
import tempfile
import time
import unicodedata

import numpy as np
from scipy import sparse
from tag_scopes import public_tag_key

ROOT = Path(__file__).resolve().parents[1]
STOP = set('a an and are as at be been but by can do for from has have in into is it its of on or our that the their this to was we were will with you your'.split())


def normalize(value):
    value = unicodedata.normalize('NFKC', str(value or '')).lower()
    return ' '.join(''.join(c if c.isalpha() or c.isnumeric() else ' ' for c in value).split())


def place_key(place):
    if place.get('id') is not None:
        return f'id:{place["id"]}'
    return normalize(place['name']) + '|' + normalize(place.get('address'))


def place_aliases(places):
    aliases = defaultdict(set)
    for place in places:
        aliases[normalize(place['name']) + '|' + normalize(place.get('address'))].add(place_key(place))
    return {key: next(iter(ids)) for key, ids in aliases.items() if len(ids) == 1}


def unit(matrix):
    norms = np.linalg.norm(matrix, axis=-1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)


class FittedModel(tuple):
    """Keep the five-value fitting API, with reusable projection and ragged parts."""


def feature_matrix(counters, vocabulary, idf):
    columns = {key: i for i, key in enumerate(vocabulary)}
    values, indices, offsets = [], [], [0]
    for counts in counters:
        channels = [[], []]
        for key, count in counts.items():
            if key in columns:
                column = columns[key]
                channels[key.startswith('w:')].append((column, (1 + math.log(count)) * idf[column]))
        for channel, weight in zip(channels, [.8, .6]):
            norm = math.sqrt(sum(value * value for _, value in channel)) or 1
            for column, value in channel:
                indices.append(column)
                values.append(weight * value / norm)
        offsets.append(len(values))
    return sparse.csr_matrix((np.asarray(values, dtype=np.float32), indices, offsets),
                             shape=(len(offsets) - 1, len(vocabulary)))


def closest_constituents(matrix, parts, query):
    """Exact maximum cosine over the retained constituents; never their mean."""
    if not len(query):
        return np.zeros(len(parts), dtype=np.float32)
    best = np.full(len(matrix), -1., dtype=np.float32)
    # Bound the temporary matrix even for a tag with thousands of descendants.
    for start in range(0, len(query), 32):
        best = np.maximum(best, (matrix @ query[start:start + 32].T).max(axis=1))
    return np.array([max(best[group], default=0.) for group in parts], dtype=np.float32)


def representatives(indices, vectors, limit, previous=()):
    """Deterministic farthest-first actual examples, with no synthetic centroids.

    limit=0 retains every constituent. Near-identical examples need one vote.
    """
    if not indices or not limit or len(indices) <= limit:
        return list(indices)
    pool = vectors[indices]
    positions = {index: i for i, index in enumerate(indices)}
    selected = list(dict.fromkeys(positions[i] for i in previous if i in positions))[:limit] or [0]
    nearest = (pool @ pool[selected].T).max(axis=1)
    for _ in range(limit - len(selected)):
        next_index = int(np.argmin(nearest))
        if nearest[next_index] >= .985:
            break
        selected.append(next_index)
        nearest = np.maximum(nearest, pool @ pool[next_index])
        nearest[selected] = 1
    # Warm starts keep the previous modes unless a swap improves worst-case
    # coverage by a meaningful cosine margin. Merely changing active dates or
    # adding another similar event must not restart the farthest-first chain.
    # The gain must also exceed the largest coverage loss the eviction causes
    # to any program (usually the evicted series itself): a swap replaces
    # redundant coverage, never a distinct mode traded for a marginally better
    # floor. Max-min alone lets an outlier newcomer evict a unique example.
    if previous and len(selected) == limit:
        for _ in range(limit):
            similarities = pool @ pool[selected].T
            nearest = similarities.max(axis=1)
            candidate = int(np.argmin(nearest))
            added = pool @ pool[candidate]
            floor = float(nearest.min())
            best, replacement = floor + .02, None
            for slot in range(len(selected)):
                others = np.delete(similarities, slot, axis=1)
                covered = np.maximum(others.max(axis=1), added) if others.shape[1] else added
                quality = float(covered.min())
                largest_loss = float(np.max(nearest - covered))
                if quality > best and quality - floor > largest_loss:
                    best, replacement = quality, slot
            if replacement is None:
                break
            selected[replacement] = candidate
    return [indices[i] for i in selected]


def saved_events(workspace, data):
    """Current events, overlaid with the saved snapshot's records (how the saved model saw them)."""
    old_events = {e['id']: e for e in data['events']}
    snapshot = Path(workspace) / 'snapshot.json.gz'
    if snapshot.exists():
        with gzip.open(snapshot, 'rt', encoding='utf-8') as stream:
            old_events.update({e['id']: e for e in json.load(stream)['events']})
    return old_events


def previous_outliers(workspace, data, old_events=None):
    """{tag id: {(location id, normalized name)}} of the saved generation's outlier examples.

    Examples are series identities, like stable constituents, so a series that moved
    to a newer record keeps its decision. Reports before tagId match on the curated
    tag name.
    """
    if workspace is None:
        return {}
    report = json.loads((Path(workspace) / 'report.json').read_text())
    if old_events is None:
        old_events = saved_events(workspace, data)
    by_name = defaultdict(list)
    for tag in data['tags']:
        if tag['type'] == 'tag':
            by_name[tag['name']].append(tag['id'])
    result = defaultdict(set)
    for example in report.get('outlierExamples', []):
        event = old_events.get(example['event'])
        if not event:
            continue
        for tid in ([example['tagId']] if 'tagId' in example else by_name.get(example['tag'], [])):
            result[tid].add(series_key(event))
    return dict(result)


def previous_constituents(workspace, data, old_events=None):
    """Read identities only; every retained example is revalidated against new membership."""
    if workspace is None:
        return {}, None
    workspace = Path(workspace)
    report = json.loads((workspace / 'report.json').read_text())
    if old_events is None:
        old_events = saved_events(workspace, data)
    with np.load(workspace / 'vectors.npz', allow_pickle=False) as saved:
        if 'part_offsets' not in saved:
            raise ValueError('Refresh requires a constituent model')
        keys = list(saved['entity_ids']) + ['tag:' + str(tid) for tid in saved['tag_ids']]
        offsets, indices = saved['part_offsets'], saved['part_indices']
        result = {}
        for key, a, b in zip(keys, offsets, offsets[1:]):
            if not str(key).startswith(('place:', 'tag:')):
                continue
            series = []
            for index in indices[a:b]:
                part = str(keys[index])
                event = old_events.get(int(part[6:])) if part.startswith('event:') else None
                if event:
                    series.append((event['location_id'], normalize(event['name'])))
            result[str(key)] = series
    return result, report.get('generation')


def read_snapshot():
    from db import create_connection
    from constants import get_active_date_window
    from publishability import PUBLISHABLE_WEBSITE_GATE as _PUBLISHABLE_WEBSITE_GATE
    conn = create_connection()
    if conn is None:
        raise RuntimeError('Database unavailable; no model was changed')
    try:
        cur = conn.cursor(dictionary=True)
        # MariaDB advertises a 5.5.5 compatibility prefix; mysql.connector's
        # start_transaction(readonly=True) rejects that version before sending SQL.
        cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ')
        cur.execute('START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY')
        def read(query, params=()):
            cur.execute(query, params)
            return cur.fetchall()
        # Canonical entities only: raw crawl rows repeat the same event many times.
        data = {name: read(query) for name, query in {
            'events': 'SELECT id,name,description,location_id,archived,suppressed FROM events ORDER BY id',
            'places': 'SELECT id,name,address,description,lat,lng FROM locations ORDER BY id',
            'tags': 'SELECT id,name,type,emoji,scope FROM tags ORDER BY id',
            'event_tags': 'SELECT event_id,tag_id FROM event_tags ORDER BY event_id,tag_id',
            'place_tags': 'SELECT location_id,tag_id FROM location_tags ORDER BY location_id,tag_id',
            'hierarchy': 'SELECT parent_tag_id,child_tag_id FROM tag_hierarchy ORDER BY parent_tag_id,child_tag_id',
        }.items()}
        today, end = get_active_date_window()
        data['active_ids'] = [r['id'] for r in read(f'''
            SELECT e.id FROM events e JOIN locations l ON l.id=e.location_id
            LEFT JOIN websites w ON w.id=e.website_id
            WHERE e.archived=FALSE AND e.suppressed=FALSE
              AND l.lat IS NOT NULL AND l.lng IS NOT NULL
              AND ({_PUBLISHABLE_WEBSITE_GATE})
              AND EXISTS (SELECT 1 FROM event_urls u WHERE u.event_id=e.id)
              AND EXISTS (SELECT 1 FROM event_occurrences o WHERE o.event_id=e.id
                          AND o.start_date<=%s AND COALESCE(o.end_date,o.start_date)>=%s)
            ORDER BY e.id''', (end, today))]
        conn.rollback()
        data['capturedAt'] = datetime.now(timezone.utc).isoformat()
        return data
    finally:
        conn.close()


def ancestors_for(hierarchy):
    parents = defaultdict(set)
    for edge in hierarchy:
        parents[edge['child_tag_id']].add(edge['parent_tag_id'])
    def ancestors(tag):
        seen, todo = set(), list(parents[tag])
        while todo:
            item = todo.pop()
            if item not in seen and item != tag:
                seen.add(item)
                todo.extend(parents[item] - seen)
        return seen
    return {tag: ancestors(tag) for tag in list(parents)}


def documents(data, geotags):
    tags = {t['id']: t for t in data['tags']}
    excluded = {t['id'] for t in data['tags'] if normalize(t['name']) in geotags}
    ancestors = ancestors_for(data['hierarchy'])
    geographic_roots = {t['id'] for t in data['tags'] if t['name'] == 'Neighborhood' or t.get('emoji') == '📍'}
    excluded |= geographic_roots
    excluded |= {tid for tid, parents in ancestors.items() if parents & geographic_roots}
    attached = {'event': defaultdict(set), 'place': defaultdict(set)}
    for r in data['event_tags']:
        attached['event'][r['event_id']].add(r['tag_id'])
    for r in data['place_tags']:
        attached['place'][r['location_id']].add(r['tag_id'])
    rows = [('event', e) for e in data['events'] if not e['suppressed']]
    rows += [('place', p) for p in data['places']]

    def features(kind, item):
        ids = attached[kind][item['id']] - excluded
        inherited = set().union(*(ancestors.get(t, set()) for t in ids)) if ids else set()
        leaves = ids - inherited
        counts = Counter()
        def words(text, weight):
            for word in normalize(text).split():
                if len(word) > 2 and not word.isnumeric() and word not in STOP:
                    counts['w:' + word] += weight
        words(item['name'], 3)
        words((item.get('description') or '')[:1600], 1)
        for tid in leaves:
            tag = tags.get(tid)
            if not tag:
                continue
            if tag['type'] == 'tag':
                counts['t:' + str(tid)] = 1
            words(tag['name'], 2)
        return counts
    return rows, attached, features, excluded


def fit(data, geotags=(), dimensions=96, min_df=5, seed=17, max_constituents=12,
        encoder='lexical', workspace=None, model_cache=None, previous=None, topic_roots=()):
    if previous is not None and encoder != 'minilm':
        raise ValueError('Stable refresh requires the semantic encoder')
    old_events = saved_events(previous, data) if previous is not None else None
    prior, previous_generation = previous_constituents(previous, data, old_events)
    prior_outliers = previous_outliers(previous, data, old_events)
    rows, attached, features, excluded = documents(data, set(map(normalize, geotags)))
    if not rows:
        raise ValueError('No training entities')
    print(f'Analyzing {len(rows):,} canonical entities', flush=True)
    df = Counter()
    for kind, item in rows:
        df.update(features(kind, item).keys())
    vocabulary = sorted(k for k, n in df.items() if k.startswith('t:') or (n >= min_df and n < len(rows) * .65))
    # Keep all curated features, and the best-supported 30k text features.
    text = sorted((k for k in vocabulary if k.startswith('w:')), key=lambda k: (-df[k], k))[:30000]
    vocabulary = sorted([k for k in vocabulary if k.startswith('t:')] + text)
    if not vocabulary:
        raise ValueError('No usable features')
    idf = np.array([math.log((1 + len(rows)) / (1 + df[k])) + 1 for k in vocabulary], dtype=np.float32)
    matrix = feature_matrix((features(kind, item) for kind, item in rows), vocabulary, idf)
    print(f'Fitting latent space: {matrix.shape}, {matrix.nnz:,} nonzero features', flush=True)
    rank = min(dimensions, min(matrix.shape))
    if encoder == 'lexical':
        # Randomized truncated SVD with deterministic seed and two power iterations.
        # Only the thin projection is dense; never form an entity x entity matrix.
        rank = min(dimensions, min(matrix.shape))
        width = min(rank + 12, min(matrix.shape))
        random = np.random.default_rng(seed).standard_normal((matrix.shape[1], width), dtype=np.float32)
        q, _ = np.linalg.qr(matrix @ random, mode='reduced')
        for _ in range(2):
            z, _ = np.linalg.qr(matrix.T @ q, mode='reduced')
            q, _ = np.linalg.qr(matrix @ z, mode='reduced')
        small = np.asarray(matrix.T @ q).T
        _, singular, basis = np.linalg.svd(small, full_matrices=False)
        basis = basis[:rank].T
        vectors = unit(np.asarray(matrix @ basis))
    semantic_tags, semantic_projection, semantic_energy = None, None, None
    if encoder == 'minilm':
        from similarity_encoder import content_vectors
        vectors, semantic_tags, semantic_projection, semantic_energy = content_vectors(
            data, rows, attached, excluded, dimensions,
            workspace or ROOT / '.scratch/similarity', model_cache or ROOT / '.scratch/similarity/encoder-cache',
            previous=previous)
        rank = vectors.shape[1]
    positions = {(kind, item['id']): i for i, (kind, item) in enumerate(rows)}

    # Each venue keeps actual programming examples. Prefer current/recent records
    # of a repeated series, and preserve distinct modes instead of averaging them.
    active = set(data['active_ids'])
    programming = defaultdict(dict)
    for i, (kind, item) in enumerate(rows):
        if kind == 'event' and item['location_id']:
            key = normalize(item['name'])
            programs = programming[item['location_id']]
            previous_index = programs.get(key)
            if previous_index is None or (item['id'] in active, item['id']) > (
                    rows[previous_index][1]['id'] in active, rows[previous_index][1]['id']):
                programs[key] = i
    entity_parts = [[i] for i in range(len(rows))]
    for pid, programs in programming.items():
        pos = positions.get(('place', pid))
        if pos is not None:
            indices = sorted(programs.values(), key=lambda i: (rows[i][1]['id'] not in active, -rows[i][1]['id']))
            retained = [programs[name] for location, name in prior.get(f'place:{pid}', [])
                        if location == pid and name in programs]
            entity_parts[pos] = representatives(indices, vectors, max_constituents, retained)

    # Tag anchors describe the tag itself in the fitted space. Associated event
    # centroids used to erase the defining meaning of heterogeneous interests.
    tag_positions = {t['id']: i for i, t in enumerate(data['tags'])}
    support = np.zeros(len(data['tags']), dtype=np.int32)
    tag_members = defaultdict(dict)
    active_members = defaultdict(set)
    ancestors = ancestors_for(data['hierarchy'])
    for i, (kind, item) in enumerate(rows):
        direct = attached[kind][item['id']] - excluded
        inherited = set().union(*(ancestors.get(t, set()) for t in direct)) if direct else set()
        for tid in (direct | inherited) - excluded:
            if tid in tag_positions:
                ti = tag_positions[tid]
                support[ti] += 1
                if kind == 'event' and item['id'] in active:
                    active_members[ti].add(i)
                if kind == 'event':
                    key = (item['location_id'], normalize(item['name']))
                    previous_index = tag_members[ti].get(key)
                    if previous_index is None or (item['id'] in active, item['id']) > (
                            rows[previous_index][1]['id'] in active, rows[previous_index][1]['id']):
                        tag_members[ti][key] = i
    def anchor(tag):
        if tag['id'] in excluded or not support[tag_positions[tag['id']]]:
            return Counter()
        result = Counter({'w:' + word: 3 for word in normalize(tag['name']).split()
                          if len(word) > 2 and word not in STOP and not word.isnumeric()})
        if tag['type'] == 'tag':
            result['t:' + str(tag['id'])] = 1
        return result
    tag_vectors = (semantic_tags if semantic_tags is not None else
                   unit(np.asarray(feature_matrix(map(anchor, data['tags']), vocabulary, idf) @ basis)))
    for i, tag in enumerate(data['tags']):
        if not support[i] or tag['id'] in excluded:
            tag_vectors[i] = 0
    tag_parts = [[len(rows) + i] if support[i] and data['tags'][i]['id'] not in excluded else []
                 for i in range(len(data['tags']))]
    for ti, members in tag_members.items():
        # An anchored topic and its actual member examples are separate ways to
        # match it. Mixed programming is never collapsed into one tag centroid.
        indices = sorted(members.values(), key=lambda i: (rows[i][1]['id'] not in active, -rows[i][1]['id']))
        retained = [members[key] for key in prior.get(f'tag:{data["tags"][ti]["id"]}', []) if key in members]
        tag_parts[ti].extend(representatives(indices, vectors, max_constituents, retained))
    for tid, parents in ancestors.items():
        ti = tag_positions.get(tid)
        if ti is None or not tag_parts[ti]:
            continue
        for parent in sorted(parents - excluded):
            pi = tag_positions.get(parent)
            if pi is not None:
                tag_parts[pi].append(len(rows) + ti)
    tag_parts = [sorted(set(group)) for group in tag_parts]
    report = {
        'databaseEvents': len(data['events']), 'trainingEvents': sum(k == 'event' for k, _ in rows),
        'suppressedExcluded': sum(bool(e['suppressed']) for e in data['events']),
        'historicalTrainingEvents': sum(bool(e['archived']) and not e['suppressed'] for e in data['events']),
        'places': len(data['places']), 'tagsAndKeywords': len(data['tags']),
        'features': len(vocabulary), 'dimensions': rank, 'seed': seed,
        'retainedEnergy': (semantic_energy if semantic_energy is not None else
                           float(np.sum(singular[:rank] ** 2) / matrix.multiply(matrix).sum())),
        'zeroEntityVectors': int(np.sum(np.linalg.norm(vectors, axis=1) < .01)),
        'zeroTagVectors': int(np.sum(np.linalg.norm(tag_vectors, axis=1) < .01)),
        'representation': 'topic-conditioned-constituent-v4', 'maxVenueConstituents': max_constituents,
        'tagAnchorWeight': .5,
        'quantization': 'dct-int8',
        'aspectSuppression': {'maxTopicCosine': .15, 'strength': .5},
        'encoder': encoder,
        'previousGeneration': previous_generation,
        'projectionMode': 'reused' if previous is not None else 'fitted',
        'affinityThresholds': {'positive': .35, 'negative': .55},
        'venueConstituents': sum(len(entity_parts[i]) for i, (k, _) in enumerate(rows) if k == 'place'),
        'tagConstituents': sum(map(len, tag_parts)),
    }
    result = FittedModel((rows, vectors, tag_vectors, support, report))
    result.parts = entity_parts + tag_parts
    result.topic_context = topic_context(data, rows, vectors, tag_vectors, tag_parts,
                                         attached, excluded, ancestors)
    if topic_roots:
        active_rows = [i for i, (kind, item) in enumerate(rows) if kind == 'event' and item['id'] in active]
        carried = {tag_positions[tid]: keys for tid, keys in prior_outliers.items() if tid in tag_positions}
        outliers = outlier_examples(rows, vectors, tag_vectors, tag_parts, result.topic_context, active_members,
                                    topic_tags(data, ancestors, excluded, topic_roots),
                                    report['tagAnchorWeight'], active_rows, previous=carried)
        result.topic_context = strengthen_outlier_context(data, rows, vectors, tag_vectors, result.topic_context,
                                                          outliers, attached, excluded, ancestors)
        report['aspectSuppression']['outliers'] = dict(
            OUTLIER_ASPECTS, topicRoots=sorted(topic_roots), tags=len(outliers),
            examples=sum(map(len, outliers.values())),
            previousExamples=sum(map(len, prior_outliers.values())) if previous is not None else None,
            carried=sum(series_key(rows[part][1]) in carried.get(ti, ())
                        for ti, found in outliers.items() for part in found))
        report['outlierExamples'] = [
            {'tag': data['tags'][ti]['name'], 'tagId': data['tags'][ti]['id'], 'event': rows[part][1]['id'],
             'name': rows[part][1]['name'], 'share': round(share, 3), 'siblingMedian': round(median, 3),
             'carried': series_key(rows[part][1]) in carried.get(ti, ())}
            for ti, found in sorted(outliers.items()) for part, (share, median) in sorted(found.items())]
    result.projection = semantic_projection or {'vocabulary': np.array(vocabulary), 'idf': idf, 'basis': basis}
    return result


def dct_rotation(dimensions):
    """Orthonormal DCT-II basis: a fixed, closed-form rotation of the vector space."""
    k = np.arange(dimensions)
    basis = np.sqrt(2 / dimensions) * np.cos(np.pi * (k[:, None] + .5) * k[None, :] / dimensions)
    basis[:, 0] /= np.sqrt(2)
    return basis


# Byte scales tried per vector by dct-int8 (fractions of the max-abs scale).
DCT_INT8_SCALES = np.linspace(.7, 1., 31)


def quantize(vectors, mode='unit-int8'):
    """Use the full signed byte range; browser normalization cancels the scale.

    dct-int8 first rotates every vector by the same orthonormal DCT basis. The
    uncentered projection puts the shared mean direction in its first axis (median
    max-abs component 0.47 versus 0.27 after rotation), so one per-vector byte
    scale wasted precision on every other axis. Cosines are rotation invariant,
    so the browser decodes and scores these bytes unchanged. Each vector then
    keeps whichever candidate byte scale rounds closest to its direction.
    """
    vectors = np.asarray(vectors)
    if mode == 'dct-int8':
        shape = vectors.shape
        flat = vectors.reshape(-1, shape[-1]).astype(np.float64) @ dct_rotation(shape[-1])
        result = np.zeros(flat.shape, dtype=np.int8)
        # Bounded row chunks keep the scale search small for large tag blocks.
        for start in range(0, len(flat), 16384):
            chunk = flat[start:start + 16384]
            top = np.max(np.abs(chunk), axis=1, keepdims=True) if chunk.size else chunk[:, :1]
            scaled = chunk * (127 / np.maximum(top, 1e-12))
            best, best_cosine = np.zeros_like(chunk), np.full(len(chunk), -np.inf)
            for fraction in DCT_INT8_SCALES:
                rounded = np.rint(scaled * fraction)
                norms = np.linalg.norm(rounded, axis=1)
                cosine = np.where(norms > 0, (rounded * chunk).sum(axis=1) / np.maximum(norms, 1e-12), -np.inf)
                better = cosine > best_cosine
                best[better], best_cosine[better] = rounded[better], cosine[better]
            result[start:start + len(chunk)] = np.clip(best, -127, 127)
        return result.reshape(shape)
    if mode == 'max-abs-int8':
        vectors = vectors / np.maximum(np.max(np.abs(vectors), axis=-1, keepdims=True), 1e-12)
    elif mode != 'unit-int8':
        raise ValueError('Unknown similarity quantization mode')
    return np.rint(np.clip(vectors, -1, 1) * 127).astype(np.int8)


def browser_vectors(vectors, mode='unit-int8'):
    return unit(quantize(vectors, mode).astype(np.float32) / 127)


def pack(ids, vectors, mode='unit-int8'):
    quantized = quantize(vectors, mode)
    return {'ids': ids, 'vectors': base64.b64encode(quantized.tobytes()).decode('ascii')}


def pack_constituents(ids, parts, matrix, counts, mode='unit-int8'):
    """Coalescing browser aliases unions their constituents, never averages them."""
    groups, support = {}, Counter()
    for key, members, count in zip(ids, parts, counts):
        groups.setdefault(key, set()).update(members)
        support[key] += int(count)
    flat, offsets = [], [0]
    for members in groups.values():
        flat.extend(sorted(members))
        offsets.append(len(flat))
    return {**pack(list(groups), matrix[flat], mode), 'offsets': offsets,
            'support': [support[key] for key in groups]}


def topic_constituents(vectors, anchor, weight):
    """Keep each example distinct while conditioning it on the selected topic.

    The same event may illustrate several interests. Its representation under
    one tag must not transfer every incidental aspect to that tag's profile.
    Event and venue preferences continue to use their unconditioned examples.
    """
    if not np.isfinite(weight) or weight < 0:
        raise ValueError('Invalid tag anchor weight')
    return unit(vectors + weight * anchor) if weight else vectors


def suppress_incidental_aspects(vector, anchor, other_topics, strength=.5, max_topic_cosine=.15):
    """Reduce only topic-orthogonal components of weakly related co-topics.

    SVD handles redundant labels without subtracting the same direction twice.
    The selected topic's component is preserved, and suppression is partial.
    """
    other_topics = np.asarray(other_topics).reshape(-1, len(anchor))
    other_topics = other_topics[other_topics @ anchor < max_topic_cosine]
    if not len(other_topics):
        return vector
    residual = other_topics - (other_topics @ anchor)[:, None] * anchor
    _, singular, basis = np.linalg.svd(residual, full_matrices=False)
    basis = basis[singular > 1e-5]
    return unit(vector - strength * ((vector @ basis.T) @ basis))


def co_topics(tid, event_id, attached, excluded, ancestors, positions):
    """Positions of an event's other tags, outside the selected tag's own hierarchy."""
    other = attached['event'][event_id] - excluded
    return [positions[t] for t in sorted(other) if t in positions and t != tid
            and t not in ancestors.get(tid, set()) and tid not in ancestors.get(t, set())]


def topic_context(data, rows, vectors, tag_vectors, tag_parts, attached, excluded, ancestors):
    """Sparse tag-specific overrides; never change an event/venue preference."""
    positions = {tag['id']: i for i, tag in enumerate(data['tags'])}
    result = {}
    for ti, tag in enumerate(data['tags']):
        if tag['type'] != 'tag':
            continue
        tid, anchor = tag['id'], tag_vectors[ti]
        for part in tag_parts[ti]:
            if part >= len(rows) or rows[part][0] != 'event':
                continue
            other = co_topics(tid, rows[part][1]['id'], attached, excluded, ancestors, positions)
            changed = suppress_incidental_aspects(vectors[part], anchor, tag_vectors[other])
            if not np.array_equal(changed, vectors[part]):
                result.setdefault(ti, {})[part] = changed
    return result


# Pricing and delivery filters are attributes, not programs (the extractor emits both in every city).
NON_TOPIC_ROOTS = ('Free', 'Virtual')
# Outlier examples: a topic's event example whose nearest active events mostly lack
# that topic, relative to the topic's other examples. Only those examples get the
# stronger suppression; every other example keeps the ordinary context above.
# A share counts a few of 50 neighbors, so one neighbor more or less must not toggle
# an example between generations (Architecture flipped 2026-11-11 and 11-18 as its
# active set shrank). Decisions are sticky: a new outlier needs its count to be
# clearly (one-sided binomial, `confidence`) below the cutoff, a previous outlier
# stays one until its count is clearly above it, and a previous outlier's topic keeps
# being judged while its median stays at or above `carryMedianShare`.
OUTLIER_ASPECTS = {'neighbors': 50, 'relativeShare': .25, 'minMedianShare': .2, 'minActiveMembers': 50,
                   'minExamples': 4, 'maxTopicCosine': .3, 'strength': 1.,
                   'confidence': .1, 'carryMedianShare': .15}


def series_key(event):
    """A program's identity across generations: venue and normalized name."""
    return event.get('location_id'), normalize(event['name'])


def binomial_tail(count, trials, rate, upper=False):
    """P(X <= count), or P(X >= count) when upper, for X ~ Binomial(trials, rate)."""
    if upper and count <= 0:
        return 1.
    rate = min(max(rate, 0.), 1.)
    terms = range(count, trials + 1) if upper else range(0, min(count, trials) + 1)
    return min(1., sum(math.comb(trials, k) * rate ** k * (1 - rate) ** (trials - k) for k in terms))


def topic_tags(data, ancestors, excluded, roots):
    """Curated event-scope tags at or below a content root (never format/pricing/delivery)."""
    roots = set(roots)
    root_ids = {t['id'] for t in data['tags'] if t['type'] == 'tag'
                and t.get('scope', 'event') == 'event' and t['name'] in roots}
    return {ti for ti, t in enumerate(data['tags'])
            if t['type'] == 'tag' and t.get('scope', 'event') == 'event' and t['id'] not in excluded
            and ({t['id']} | ancestors.get(t['id'], set())) & root_ids}


def tagged_neighbor_shares(examples, own_rows, active_rows, active_vectors, members, neighbors):
    """Share of each example's nearest active events (itself excluded) that carry the topic."""
    similarities = examples @ active_vectors.T
    shares = []
    for row, own in enumerate(own_rows):
        scores = similarities[row].copy()
        scores[active_rows == own] = -np.inf
        nearest = np.argpartition(-scores, neighbors)[:neighbors] if len(scores) > neighbors else np.arange(len(scores))
        shares.append(sum(int(active_rows[n]) in members for n in nearest) / max(1, min(neighbors, len(scores))))
    return shares


def is_outlier(share, median, trials, carried, settings=OUTLIER_ASPECTS):
    """Hysteresis around share < relativeShare x median, judged on neighbor counts.

    A new outlier needs a coherent topic (median >= minMedianShare) and a count that
    is clearly below the cutoff rate; a carried one keeps its status until its count
    is clearly above that rate or the topic's median falls below carryMedianShare.
    Counts in between keep the previous generation's decision.
    """
    cutoff = settings['relativeShare'] * median
    count = round(share * trials)
    if carried:
        return (median >= settings['carryMedianShare']
                and binomial_tail(count, trials, cutoff, upper=True) > settings['confidence'])
    return (median >= settings['minMedianShare'] and share < cutoff
            and binomial_tail(count, trials, cutoff) <= settings['confidence'])


def outlier_examples(rows, vectors, tag_vectors, tag_parts, contexts, members, topics, weight, active_rows,
                     settings=OUTLIER_ASPECTS, previous=None):
    """{tag index: {part: (share, sibling median)}} for event examples far below their siblings.

    Measured on the vector as exported (context, then anchor conditioning), against
    active events only. Outliers stay constituents; only their suppression changes.
    `previous` maps a tag index to the series keys that were outliers in the saved
    generation (see is_outlier); without it every example is judged as new.
    """
    previous = previous or {}
    active_rows = np.asarray(active_rows, dtype=np.int64)
    active_vectors = vectors[active_rows]
    result = {}
    for ti in sorted(topics):
        group = members.get(ti, set())
        if len(group) < settings['minActiveMembers']:
            continue
        parts = [p for p in tag_parts[ti] if p < len(rows) and rows[p][0] == 'event']
        if len(parts) < settings['minExamples']:
            continue
        context = contexts.get(ti, {})
        examples = topic_constituents(np.array([context.get(p, vectors[p]) for p in parts]),
                                      tag_vectors[ti], weight)
        shares = tagged_neighbor_shares(examples, parts, active_rows, active_vectors, group, settings['neighbors'])
        median = float(np.median(shares))
        carried = previous.get(ti, set())
        if median < settings['minMedianShare'] and not carried:
            continue  # siblings rarely find the topic either: no coherent norm to compare with
        trials = max(1, min(settings['neighbors'], len(active_rows)))
        found = {p: (share, median) for p, share in zip(parts, shares)
                 if is_outlier(share, median, trials, series_key(rows[p][1]) in carried, settings)}
        if found:
            result[ti] = found
    return result


def strengthen_outlier_context(data, rows, vectors, tag_vectors, contexts, outliers, attached, excluded,
                               ancestors, settings=OUTLIER_ASPECTS):
    """Recompute outlier examples' context from their raw vectors with stronger suppression."""
    positions = {tag['id']: i for i, tag in enumerate(data['tags'])}
    result = {ti: dict(group) for ti, group in contexts.items()}
    for ti, found in outliers.items():
        tid, anchor = data['tags'][ti]['id'], tag_vectors[ti]
        for part in found:
            other = co_topics(tid, rows[part][1]['id'], attached, excluded, ancestors, positions)
            changed = suppress_incidental_aspects(vectors[part], anchor, tag_vectors[other],
                                                  strength=settings['strength'],
                                                  max_topic_cosine=settings['maxTopicCosine'])
            if np.array_equal(changed, vectors[part]):
                result.get(ti, {}).pop(part, None)
            else:
                result.setdefault(ti, {})[part] = changed
        if ti in result and not result[ti]:
            del result[ti]
    return result


def contextual_vectors(matrix, members, context=None):
    vectors = matrix[members].copy()
    for row, part in enumerate(members):
        if context and part in context:
            vectors[row] = context[part]
    return vectors


def load_topic_context(saved, dimensions):
    """Read sparse overrides with strict shape/identity validation."""
    if 'context_vectors' not in saved:
        return {}
    values, tags, parts = saved['context_vectors'], saved['context_tag_ids'], saved['context_part_indices']
    if (values.shape != (len(tags), dimensions) or parts.shape != tags.shape
            or not np.isfinite(values).all() or not np.issubdtype(parts.dtype, np.integer)
            or np.any(parts < 0) or np.any(parts >= len(saved['entity_ids']))):
        raise ValueError('Invalid topic context vectors')
    known = set(saved['tag_ids'].astype(str))
    result = {}
    for tag, part, vector in zip(tags.astype(str), parts, values):
        if tag not in known or part in result.setdefault('tag:' + tag, {}):
            raise ValueError('Invalid topic context identity')
        result['tag:' + tag][int(part)] = vector
    return result


def pack_topic_constituents(ids, parts, matrix, counts, anchors, weight, contexts=None, mode='unit-int8'):
    # Distinct tags can share source examples but need different conditioned
    # vectors. Keep source indices unchanged in the private refresh workspace.
    vectors, groups, offset = [], [], 0
    for members, anchor, context in zip(parts, anchors, contexts or [{}] * len(parts)):
        vectors.append(topic_constituents(contextual_vectors(matrix, members, context), anchor, weight))
        groups.append(list(range(offset, offset + len(members))))
        offset += len(members)
    flattened = np.concatenate(vectors) if vectors else matrix[:0]
    return pack_constituents(ids, groups, flattened, counts, mode)


def split_block(block, dimensions, chunk_size):
    raw = base64.b64decode(block['vectors'])
    payloads = []
    for start in range(0, len(block['ids']), chunk_size):
        end = min(start + chunk_size, len(block['ids']))
        first, last = block['offsets'][start], block['offsets'][end]
        chunk = {'ids': block['ids'][start:end],
                 'vectors': base64.b64encode(raw[first * dimensions:last * dimensions]).decode('ascii'),
                 'offsets': [n - first for n in block['offsets'][start:end + 1]],
                 'support': block['support'][start:end]}
        payloads.append(json.dumps(chunk, ensure_ascii=False, separators=(',', ':')).encode())
    return payloads


def write_model(data, fitted, output, workspace, validate=None):
    from city_config import get_config
    rows, vectors, tag_vectors, support, report = fitted
    report = dict(report)
    if (vectors.ndim != 2 or not 2 <= vectors.shape[1] <= 256
            or vectors.shape[0] != len(rows)
            or tag_vectors.shape != (len(data['tags']), vectors.shape[1])
            or support.shape != (len(data['tags']),)
            or not np.isfinite(vectors).all() or not np.isfinite(tag_vectors).all()):
        raise ValueError('Invalid fitted model; existing generation was not changed')
    output, workspace = Path(output), Path(workspace)
    output.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    active = set(data['active_ids'])
    matrix = np.concatenate([vectors, tag_vectors])
    parts = getattr(fitted, 'parts', [[i] for i in range(len(matrix))])
    positions = {k: [] for k in ['event', 'place']}
    for i, (kind, item) in enumerate(rows):
        if kind == 'place' or item['id'] in active:
            positions[kind].append(i)
    mode = report.get('quantization', 'unit-int8')
    blocks = {}
    for kind, subset in positions.items():
        ids = [place_key(rows[i][1]) if kind == 'place' else str(rows[i][1]['id']) for i in subset]
        if kind == 'place':
            counts = Counter(e['location_id'] for e in data['events'] if e['id'] in active)
            blocks[kind] = pack_constituents(ids, [parts[i] for i in subset], matrix,
                                              [counts[rows[i][1]['id']] for i in subset], mode)
        else:
            blocks[kind] = pack([], vectors[:0], mode)
    tag_indices = [i for i, tag in enumerate(data['tags']) if tag['type'] == 'tag' and support[i] > 0]
    topic_weight = report.get('tagAnchorWeight', 0)
    contexts = getattr(fitted, 'topic_context', {})
    tag_keys = [normalize(public_tag_key(data['tags'][i]['name'], data['tags'][i].get('scope','event'))) for i in tag_indices]
    blocks['tag'] = pack_topic_constituents(tag_keys,
        [parts[len(rows) + i] for i in tag_indices], matrix, support[tag_indices],
        tag_vectors[tag_indices], topic_weight, [contexts.get(i, {}) for i in tag_indices], mode)
    # Venue programming is larger than the tag core. Load only the venue batches
    # used by preferences/suggestions, rather than downloading every program.
    place_block = blocks['place']
    place_payloads = split_block(place_block, vectors.shape[1], 128)
    blocks['place'] = {**place_block, 'vectors': '', 'offsets': [0] * (len(place_block['ids']) + 1)}
    tag_payloads = split_block(blocks['tag'], vectors.shape[1], 64)
    # Topic anchors and every branch are immediately usable. Concrete event
    # examples are fetched only for preferences or requested suggestion tags.
    blocks['tag'] = pack_topic_constituents(tag_keys,
        [[part for part in parts[len(rows) + i] if part >= len(rows)] for i in tag_indices],
        matrix, support[tag_indices], tag_vectors[tag_indices], topic_weight,
        [contexts.get(i, {}) for i in tag_indices], mode)
    body = {'schemaVersion': 2, 'dimensions': vectors.shape[1], 'quantization': mode,
            'affinityThresholds': report.get('affinityThresholds', {'positive': .35, 'negative': .55}),
            'domain': get_config().get('frontend', {}).get('domain'), 'blocks': blocks,
            'placeAliases': place_aliases(data['places'])}
    payload = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode()
    # Generation digest covers historical vectors too: no mixed-version shards.
    identity = json.dumps({'entities': [(k, item['id']) for k, item in rows],
                           'active': sorted(active)}, separators=(',', ':')).encode()
    digest = hashlib.sha256(payload + identity + b''.join(place_payloads + tag_payloads) + vectors.tobytes()).hexdigest()[:16]
    # Never rewrite files inside an immutable generation, even on a repeat build.
    # Staging also keeps interrupted builds out of the deployable directory tree.
    with tempfile.TemporaryDirectory(prefix='similarity-', dir=workspace) as staging:
        generation = Path(staging)
        (generation / 'core.json').write_bytes(payload)
        for index, encoded in enumerate(place_payloads):
            (generation / f'places-{index}.json').write_bytes(encoded)
        for index, encoded in enumerate(tag_payloads):
            (generation / f'tags-{index}.json').write_bytes(encoded)
        active_shards = defaultdict(list)
        active_bytes, active_gzip = 0, 0
        for index, i in enumerate(positions['event']):
            active_shards[index // 2048].append(i)
        for shard, subset in active_shards.items():
            block = pack([str(rows[i][1]['id']) for i in subset], vectors[subset], mode)
            encoded = json.dumps(block, separators=(',', ':')).encode()
            (generation / f'active-{shard}.json').write_bytes(encoded)
            active_bytes += len(encoded)
            active_gzip += len(gzip.compress(encoded))
        shards = defaultdict(list)
        for i, (kind, item) in enumerate(rows):
            if kind == 'event' and item['id'] not in active:
                shards[item['id'] // 2048].append(i)
        for shard, subset in shards.items():
            block = pack([str(rows[i][1]['id']) for i in subset], vectors[subset], mode)
            (generation / f'events-{shard}.json').write_text(json.dumps(block, separators=(',', ':')), encoding='utf-8')
        report.update({'activeEventVectors': len(positions['event']), 'publicTagVectors': len(blocks['tag']['ids']),
                       'coreBytes': len(payload), 'coreGzipBytes': len(gzip.compress(payload)),
                       'placeBytes': sum(map(len, place_payloads)),
                       'placeGzipBytes': sum(len(gzip.compress(p)) for p in place_payloads),
                       'tagExampleBytes': sum(map(len, tag_payloads)),
                       'tagExampleGzipBytes': sum(len(gzip.compress(p)) for p in tag_payloads),
                       'activeBytes': active_bytes, 'activeGzipBytes': active_gzip, 'generation': digest})
        # All entity/tag vectors and identifiers stay available for offline analysis.
        offsets = np.cumsum([0] + list(map(len, parts)), dtype=np.int32)
        overrides = [(str(data['tags'][ti]['id']), part, vector)
                     for ti, group in sorted(contexts.items()) for part, vector in sorted(group.items())]
        np.savez_compressed(workspace / 'vectors.npz', vectors=vectors, tag_vectors=tag_vectors,
                            part_offsets=offsets, part_indices=np.array([i for group in parts for i in group], dtype=np.int32),
                            entity_ids=np.array([f'{k}:{v["id"]}' for k, v in rows]),
                            tag_ids=np.array([str(t['id']) for t in data['tags']]),
                            context_tag_ids=np.array([t for t, _, _ in overrides], dtype='U20'),
                            context_part_indices=np.array([p for _, p, _ in overrides], dtype=np.int32),
                            context_vectors=np.array([v for _, _, v in overrides], dtype=np.float32).reshape(-1, vectors.shape[1]))
        if hasattr(fitted, 'projection'):
            np.savez_compressed(workspace / 'projection.npz', **fitted.projection)
        report['samples'] = sample_neighbors(data, rows, vectors, tag_vectors, support, parts, topic_weight, contexts)
        (workspace / 'report.json').write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        if validate is not None:
            validate(workspace)
        manifest = {'schemaVersion': 2, 'generation': digest, 'dimensions': vectors.shape[1],
                    'quantization': mode,
                    'affinityThresholds': body['affinityThresholds'],
                    'generatedAt': datetime.now(timezone.utc).isoformat(), 'domain': body['domain'],
                    'snapshotCapturedAt': data.get('capturedAt'),
                    'placeShards': list(range(len(place_payloads))),
                    'tagShards': list(range(len(tag_payloads))),
                    'historyShards': sorted(shards), 'activeShards': sorted(active_shards)}
        destination = output / digest
        if destination.exists():
            if ({p.name for p in destination.iterdir()} != {p.name for p in generation.iterdir()}
                    or any(p.read_bytes() != (destination / p.name).read_bytes() for p in generation.iterdir())):
                raise ValueError('Existing immutable generation differs; refusing to overwrite it')
        else:
            generation.rename(destination)
    # Publish the pointer last. Keep previous generations for cached clients.
    with tempfile.NamedTemporaryFile(mode='w', dir=output, suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(json.dumps(manifest, separators=(',', ':')))
    try:
        temporary.replace(output / 'manifest.json')
    finally:
        temporary.unlink(missing_ok=True)
    return report


def sample_neighbors(data, rows, vectors, tag_vectors, support, parts=None, topic_weight=0, contexts=None):
    # Deterministic support-stratified diagnostics, not a relevance benchmark.
    tags = data['tags']
    eligible = [i for i, t in enumerate(tags) if t['type'] == 'tag' and support[i] >= 20]
    eligible.sort(key=lambda i: (-support[i], tags[i]['name']))
    sample = eligible[::max(1, len(eligible) // 12)][:12]
    active = set(data['active_ids'])
    event_indices = [i for i, (k, e) in enumerate(rows) if k == 'event' and e['id'] in active]
    result = []
    matrix = np.concatenate([vectors, tag_vectors])
    for ti in sample:
        query = (contextual_vectors(matrix, parts[len(rows) + ti], (contexts or {}).get(ti))
                 if parts is not None else tag_vectors[ti:ti + 1])
        query = topic_constituents(query, tag_vectors[ti], topic_weight)
        similarities = closest_constituents(vectors[event_indices], [[i] for i in range(len(event_indices))], query)
        nearest = np.argsort(-similarities, kind='stable')[:5]
        result.append({'tag': tags[ti]['name'], 'events': [
            {'id': rows[event_indices[j]][1]['id'], 'name': rows[event_indices[j]][1]['name'],
             'similarity': round(float(similarities[j]), 3)} for j in nearest]})
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'src/data/similarity')
    parser.add_argument('--workspace', type=Path, default=ROOT / '.scratch/similarity')
    parser.add_argument('--snapshot', type=Path, help='Reuse a local snapshot for reproducible experiments')
    parser.add_argument('--dimensions', type=int, default=96)
    parser.add_argument('--max-constituents', type=int, default=12,
                        help='Actual event examples per aggregate; 0 retains all distinct series')
    parser.add_argument('--encoder', choices=['lexical', 'minilm'], default='minilm')
    parser.add_argument('--model-cache', type=Path, default=ROOT / '.scratch/similarity/encoder-cache')
    parser.add_argument('--cases', type=Path, help='Reviewed relevance cases; fail before publication if the gate regresses')
    parser.add_argument('--baseline', type=Path, help='Previous, separate workspace for the relevance gate')
    parser.add_argument('--previous-model', type=Path,
                        help='Reuse this semantic projection and stabilize its valid constituent examples')
    args = parser.parse_args()
    if not 2 <= args.dimensions <= 256:
        parser.error('--dimensions must be between 2 and 256')
    if args.max_constituents < 0:
        parser.error('--max-constituents must be nonnegative')
    if args.baseline and (not args.cases or args.baseline.resolve() == args.workspace.resolve()):
        parser.error('--baseline requires --cases and a separate workspace')
    if args.previous_model and (args.encoder != 'minilm' or args.previous_model.resolve() == args.workspace.resolve()):
        parser.error('--previous-model requires minilm and a separate workspace')
    from city_config import geotags, get_config
    roots = get_config().get('frontend', {}).get('filter_roots', {}).get('tag', [])
    start = time.monotonic()
    args.workspace.mkdir(parents=True, exist_ok=True)
    lock_stream = (args.workspace / 'build.lock').open('a')
    try:
        fcntl.flock(lock_stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.exit(2, 'Another similarity build is using this workspace\n')
    if args.snapshot:
        with gzip.open(args.snapshot, 'rt', encoding='utf-8') as f:
            data = json.load(f)
    else:
        data = read_snapshot()
    # Every candidate is reproducible, including one built from an input snapshot.
    if not args.snapshot or args.snapshot.resolve() != (args.workspace / 'snapshot.json.gz').resolve():
        with gzip.open(args.workspace / 'snapshot.json.gz', 'wt', encoding='utf-8') as f:
            json.dump(data, f, default=str, ensure_ascii=False, separators=(',', ':'))
    def validate(workspace):
        if not args.cases:
            return
        from similarity_eval import EvaluationModel, evaluate, check_gate
        cases = json.loads(args.cases.read_text())
        candidate = evaluate(EvaluationModel(workspace), cases)
        baseline = evaluate(EvaluationModel(args.baseline), cases) if args.baseline else None
        browser_candidate = evaluate(EvaluationModel(workspace), cases, browser=True)
        browser_baseline = evaluate(EvaluationModel(args.baseline), cases, browser=True) if args.baseline else None
        result = {'candidate': candidate, 'baseline': baseline,
                  'browserCandidate': browser_candidate, 'browserBaseline': browser_baseline}
        (workspace / 'evaluation.json').write_text(json.dumps(result, indent=2) + '\n')
        check_gate(candidate, baseline)
        check_gate(browser_candidate, browser_baseline)
    report = write_model(data, fit(data, geotags(), args.dimensions, max_constituents=args.max_constituents,
                                  encoder=args.encoder, workspace=args.workspace, model_cache=args.model_cache,
                                  previous=args.previous_model,
                                  topic_roots=[r for r in roots if r not in NON_TOPIC_ROOTS]),
                         args.output, args.workspace, validate=validate)
    print(json.dumps({k: v for k, v in report.items() if k != 'samples'}, indent=2), flush=True)
    print(f'Completed in {time.monotonic() - start:.1f}s; diagnostics: {args.workspace / "report.json"}')
    lock_stream.close()


if __name__ == '__main__':
    main()
