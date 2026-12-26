"""Rail and ferry lines and stations of New York City for the map -> config/transit/nyc.json.

    ./venv/bin/python config/transit/build_nyc.py             # from the raw files in .scratch/transit/
    ./venv/bin/python config/transit/build_nyc.py --download  # get them anew first

Lines that share a corridor get a slot each ("o"), so the map can draw them side by side.
Sources: data.ny.gov (subway lines and stations, railroad stations, official colors) and
OpenStreetMap (all other tracks and stops, the ferries; ODbL, credited in src/about.html).
Needs numpy, scipy and shapely. js/map/transitLines.js describes the format.
"""
import collections, json, math, pathlib, re, subprocess, sys, time
import numpy as np
from scipy.spatial import cKDTree
from shapely.geometry import LineString, MultiLineString
from shapely.ops import linemerge

OUT = pathlib.Path(__file__).with_name('nyc.json')
RAW = OUT.parents[2] / '.scratch' / 'transit'

BOX = '(40.2,-74.95,41.9,-72.3)'
OVERPASS = {
    'rail.json': 'relation(id:1255264,1308975,1468831,1468832,1468847,1468867,1834644,3917588,4501572,4509484,4600806,8314690,21158270,8712202,8712204,21156455,11100811,14264133,14460239)',
    'more_rail.json': f'relation["route"="train"]["network"~"^(Metro-North Railroad|NJ Transit)"]{BOX}',
    'more_other.json': f'(relation["route"="light_rail"]["network"~"Hudson|Newark Light"]{BOX};relation["route"="ferry"]["network"~"NYC Ferry|Staten Island Ferry"]{BOX};)',
}
OPEN_DATA = {
    'service_lines.geojson': 's692-irgq.geojson?$limit=200',
    'stations.json': '39hk-dx4f.json?$limit=1000',
    'rail_stations.json': 'wxmd-5cpm.json?$limit=400',
}


def download():
    RAW.mkdir(parents=True, exist_ok=True)
    for name, resource in OPEN_DATA.items():
        subprocess.run(['curl', '-sf', '-m', '60', f'https://data.ny.gov/resource/{resource}', '-o', RAW / name], check=True)
    for name, query in OVERPASS.items():
        text = f'[out:json][timeout:90];{query}->.r;.r out geom;node(r.r);out;'
        for wait in (0, 8, 20, 40, None):
            if wait is None: sys.exit(f'{name}: the Overpass API is busy, try again later')
            time.sleep(wait)
            subprocess.run(['curl', '-s', '-m', '100', '-A', 'transit-map-builder', '--data-urlencode', f'data={text}',
                            'https://overpass-api.de/api/interpreter', '-o', RAW / name], check=True)
            if (RAW / name).read_bytes()[:1] == b'{': break


def raw(name):
    return json.loads((RAW / name).read_text())


if '--download' in sys.argv: download()

T = time.time()
LAT0, LNG0 = 40.72, -73.95
KX, KY = 111320 * math.cos(math.radians(LAT0)), 110950
xy = lambda c: np.column_stack([(np.asarray(c)[:, 0] - LNG0) * KX, (np.asarray(c)[:, 1] - LAT0) * KY])
ll = lambda p: [round(p[0] / KX + LNG0, 5), round(p[1] / KY + LAT0, 5)]
STEP = 25

# Official MTA colors (data.ny.gov 3uhz-sej2); PATH from OpenStreetMap
SUBWAY = [('#D82233', '1 2 3'), ('#009952', '4 5 6'), ('#9A38A1', '7'), ('#0062CF', 'A C E'), ('#EB6800', 'B D F M'),
          ('#F6BC26', 'N Q R W'), ('#799534', 'G'), ('#8E5C33', 'J Z'), ('#7C858C', 'L'), ('#7C858C', 'S SF ST SR'), ('#08179C', 'SIR')]
PATH = {'NWK–WTC': '#ef3941', 'HOB–WTC': '#009e58', 'JSQ–33': '#fdb827', 'HOB–33': '#0082c6'}
LIRR = {'Babylon': '#00985F', 'Far Rockaway': '#6E3219', 'Hempstead': '#CE8E00', 'Long Beach': '#FF6319', 'Montauk': '#00B2A9',
        'Oyster Bay': '#00AF3F', 'Port Jefferson': '#006EC7', 'Port Washington': '#C60C30', 'Ronkonkoma': '#A626AA', 'West Hempstead': '#00A1DE'}
LIRR_TRUNK = '#4D5357'

def polylines(geom):
    if isinstance(geom, LineString): return [np.asarray(geom.coords)]
    return [np.asarray(g.coords) for g in geom.geoms]

def resample(p):
    line = LineString(p)
    n = max(1, round(line.length / STEP))
    return np.array([line.interpolate(i / n, normalized=True).coords[0] for i in range(n + 1)])

def bearings(p):
    d = np.gradient(p, axis=0)
    return np.degrees(np.arctan2(d[:, 0], d[:, 1])) % 180

def apart(a, b):
    d = np.abs(a - b) % 180
    return np.minimum(d, 180 - d)

def runs(mask):
    """[start, end) of each stretch where mask holds."""
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(int), [0]])))
    return list(zip(edges[::2], edges[1::2]))

def smooth_votes(flags):
    total = np.concatenate([[0], np.cumsum(flags)])
    i = np.arange(len(flags))
    lo, hi = np.maximum(0, i - 6), np.minimum(len(flags), i + 7)
    return (total[hi] - total[lo]) / (hi - lo)

EASTISH = [math.sin(math.radians(75)), math.cos(math.radians(75))]
def tangents(p):
    t = np.gradient(p, axis=0)
    return t / np.maximum(np.linalg.norm(t, axis=1), 1e-9)[:, None]
def layout(groups, near=42, trunk=None):
    """groups: [(key, [polylines])] in slot order -> [(key or trunk, slot, bundle size, points)]"""
    kept = {}
    for key, lines in groups:
        tree, points, bearing, out = None, np.empty((0, 2)), np.empty(0), []
        for line in sorted(lines, key=lambda l: -LineString(l).length):
            p = resample(line)
            if len(p) < 3: continue
            b = bearings(p)
            fresh = np.ones(len(p), bool)
            if tree is not None:
                for i, hits in enumerate(tree.query_ball_point(p, 45)):
                    fresh[i] = not any(apart(bearing[h], b[i]) < 35 for h in hits)
            for s, e in runs(fresh):
                if e - s < 5: continue               # platform tracks and crossovers
                s, e = max(0, s - 2), min(len(p), e + 2)  # meets the line it leaves
                out.append(p[s:e])
            points, bearing = np.vstack([points, p]), np.concatenate([bearing, b])
            tree = cKDTree(points)
        # Every line runs the same way across the map, so its sides are the same everywhere
        kept[key] = [q[::-1] if np.dot(q[-1] - q[0], EASTISH) < 0 else q for q in out]
    trees = {k: cKDTree(np.vstack(v)) for k, v in kept.items() if v}
    stacked = {k: np.vstack(v) for k, v in kept.items() if v}
    angle = {k: np.concatenate([bearings(p) for p in v]) for k, v in kept.items() if v}
    heading = {k: np.vstack([tangents(p) for p in v]) for k, v in kept.items() if v}
    order = {k: i for i, (k, _) in enumerate(groups)}
    result = []
    for key, lines in kept.items():
        for p in lines:
            b, n = bearings(p), len(p)
            beside = np.zeros((n, len(groups)), bool)
            nearest, along, mine = {}, {}, tangents(p)
            for other, tree in trees.items():
                d, idx = tree.query(p)
                near_by = (d < near) & (apart(angle[other][idx], b) < 28)
                # Hold for a while: lines that only cross are not neighbours
                beside[:, order[other]] = smooth_votes(near_by) > 0.5 if other != key else True
                nearest[other] = stacked[other][idx]
                along[other] = (heading[other][idx] * mine).sum(axis=1)
            signature = [tuple(np.flatnonzero(row)) for row in beside]
            s = 0
            pieces = []
            while s < n:
                e = s
                while e < n and signature[e] == signature[s]: e += 1
                pieces.append([s, e]); s = e
            # A stretch too short to read joins the one before it
            merged = []
            for s, e in pieces:
                if merged and e - s < 8: merged[-1][1] = e
                else: merged.append([s, e])
            for s, e in merged:
                members = signature[(s + e) // 2] if signature[s] != signature[min(e, n) - 1] else signature[s]
                size, slot = len(members), members.index(order[key]) if order[key] in members else 0
                own = p[max(0, s - 1):e + 1 if e < n else n].copy()
                if size > 1:
                    # One middle line for the whole bundle
                    sel = slice(max(0, s - 1), e + 1 if e < n else n)
                    mids = [nearest[groups[m][0]][sel] for m in members if groups[m][0] != key]
                    ok = [np.linalg.norm(m - own, axis=1) < near * 1.6 for m in mids]
                    total, weight = own.copy(), np.ones(len(own))
                    for m, good in zip(mids, ok): total[good] += m[good]; weight[good] += 1
                    own = total / weight[:, None]
                if len(own) < 2: continue
                # A bundle's slots count from the side its first line sees them on
                if size > 1 and along[groups[members[0]][0]][s:e].sum() < 0: own = own[::-1]
                if trunk and size >= 3:
                    if slot: continue
                    result.append((trunk, 0, 1, own))
                else: result.append((key, slot, size, own))
    return result

def features(laid, system):
    out = []
    joined = collections.defaultdict(list)
    for key, slot, size, p in laid: joined[(key, slot, size)].append(p)
    for (key, slot, size), parts in joined.items():
        smooth = [LineString(np.vstack([p[:1], (p[:-2] + p[1:-1] * 2 + p[2:]) / 4, p[-1:]]) if len(p) > 4 else p).simplify(5 if system in ('subway', 'path', 'light') else 14) for p in parts]
        for line in smooth:
            out.append({'type': 'Feature', 'properties': {'c': key, 'o': slot - (size - 1) / 2, 's': system},
                        'geometry': {'type': 'LineString', 'coordinates': [ll(c) for c in line.coords]}})
    return out

lines = raw('service_lines.geojson')['features']
groups = []
for color, routes in SUBWAY:
    routes = routes.split()
    parts = [xy(c)[:, :2] for f in lines if f['properties']['service'].split()[0] in routes
             for c in f['geometry']['coordinates'] if len(c) > 1]
    parts = [np.asarray(LineString(p).simplify(3).coords) for p in parts]
    key = color if color not in [g[0] for g in groups] else color.lower()
    groups.append((key, parts))
subway = layout(groups)
print('subway', len(subway), f'{time.time() - T:.1f}s')

rail = raw('rail.json')['elements']
nodes = {e['id']: e for e in rail if e['type'] == 'node'}
def tracks(names):
    ways = {}
    for r in rail:
        if r['type'] == 'relation' and r['tags'].get('ref') in names:
            for m in r['members']:
                if m['type'] == 'way' and m['role'] == '' and 'geometry' in m and len(m['geometry']) > 1:
                    ways[m['ref']] = LineString(xy([[g['lon'], g['lat']] for g in m['geometry'] if g]))
    return [l for l in polylines(linemerge(MultiLineString(list(ways.values()))))]
path = layout([(c, tracks({name, name + ' via HOB'} if name == 'none' else {name})) for name, c in PATH.items()])
print('path', len(path), f'{time.time() - T:.1f}s')
lirr = layout([(c, tracks({name})) for name, c in LIRR.items()], near=70, trunk=LIRR_TRUNK)
print('lirr', len(lirr), f'{time.time() - T:.1f}s')

# ---- the other agencies that reach events (see reach.py), all from OpenStreetMap
def osm(name):
    elements = raw(name)['elements']
    return [e for e in elements if e['type'] == 'relation'], {e['id']: e for e in elements if e['type'] == 'node'}
trains, train_nodes = osm('more_rail.json')
others, other_nodes = osm('more_other.json')
def corridors(relations, network, key, **options):
    groups = {}
    for r in relations:
        t = r['tags']
        color = key(t) if t.get('network', '').startswith(network) else None
        if not color: continue
        ways = groups.setdefault(color.upper(), {})
        for m in r['members']:
            if m['type'] == 'way' and m['role'] == '' and len(m.get('geometry') or []) > 1:
                points = [[g['lon'], g['lat']] for g in m['geometry'] if g]
                if len(points) > 1: ways[m['ref']] = LineString(xy(points))
    return layout([(c, polylines(linemerge(MultiLineString(list(w.values()))))) for c, w in groups.items() if w], **options)
colour = lambda t: t.get('colour')
mnr = corridors(trains, 'Metro-North', colour, near=70, trunk=LIRR_TRUNK)
njt = corridors(trains, 'NJ Transit', lambda t: None if t.get('ref') in (None, 'Meadowlands') else {'Bergen County': '#8FA8C8', 'Gladstone': '#7FBF93'}.get(t['ref'], t.get('colour')), near=70, trunk=LIRR_TRUNK)
light = corridors(others, 'Hudson', colour) + corridors(others, 'Newark Light', colour)
ferry = corridors(others, 'NYC Ferry', colour, near=30) + corridors(others, 'Staten Island Ferry', lambda t: '#E8772E')
print('others', len(mnr), len(njt), len(light), len(ferry), f'{time.time() - T:.1f}s')
tidy = lambda n: re.sub(r'^NYC Ferry - | - NYC Ferry Landing$| Ferry (Landing|Terminal)$| \((Arrival|Departure)\)$| Terminal$(?<!Hoboken Terminal)', '', n).replace('Broad Street Station', 'Newark Broad St')
def stops_of(relations, nodes, network, system):
    found = collections.defaultdict(lambda: [[], {}])
    for r in relations:
        t = r['tags']
        if not t.get('network', '').startswith(network) or (network == 'NJ Transit' and not t.get('ref')): continue
        for m in r['members']:
            name = nodes.get(m['ref'], {}).get('tags', {}).get('name') if m['type'] == 'node' and m['role'].startswith(('stop', 'platform')) else None
            if name: found[tidy(name)][0].append((m['lon'], m['lat'])); found[tidy(name)][1][(t.get('colour') or '#3096C2').upper()] = 1
    return [[name, round(float(np.mean([q[0] for q in pts])), 5), round(float(np.mean([q[1] for q in pts])), 5), system, list(colors)[:4]] for name, (pts, colors) in found.items()]

# ---- stations
ORDER = '1 2 3 4 5 6 7 A C E B D F M N Q R W G J Z L S SIR'.split()
stations = []
complexes = collections.defaultdict(list)
for s in raw('stations.json'): complexes[s['complex_id']].append(s)
for group in complexes.values():
    routes = sorted({r for s in group for r in s['daytime_routes'].split()}, key=ORDER.index)
    names = collections.Counter()
    for s in group: names[s['stop_name']] += len(s['daytime_routes'].split())
    lng, lat = (sum(float(s[k]) for s in group) / len(group) for k in ('gtfs_longitude', 'gtfs_latitude'))
    stations.append([names.most_common(1)[0][0], round(lng, 5), round(lat, 5), 'subway', routes])
stops = collections.defaultdict(lambda: [[], set()])
for r in rail:
    if r['type'] == 'relation' and r['tags'].get('ref') in PATH:
        for m in r['members']:
            if m['type'] == 'node' and m['role'].startswith('stop') and m['ref'] in nodes:
                name = nodes[m['ref']]['tags']['name'].replace(' Transportation Center', '')
                stops[name][0].append((m['lon'], m['lat'])); stops[name][1].add(r['tags']['ref'])
for name, (points, refs) in stops.items():
    lng, lat = np.mean(points, axis=0)
    stations.append([name, round(lng, 5), round(lat, 5), 'path', [r for r in PATH if r in refs]])
for s in raw('rail_stations.json'):
    if s['railroad'] == 'LIRR': stations.append([s['station_name'], round(float(s['longitude']), 5), round(float(s['latitude']), 5), 'lirr', [s['branch']]])

stations += [[s['station_name'], round(float(s['longitude']), 5), round(float(s['latitude']), 5), 'mnr', [s['branch']]] for s in raw('rail_stations.json') if s['railroad'] == 'MNR']
stations += stops_of(trains, train_nodes, 'NJ Transit', 'njt') + stops_of(others, other_nodes, 'Hudson', 'light') + stops_of(others, other_nodes, 'Newark Light', 'light') + stops_of(others, other_nodes, 'NYC Ferry', 'ferry')
stations += [[n, x, y, 'ferry', ['#E8772E']] for n, x, y, *_ in stops_of(others, other_nodes, 'Staten Island Ferry', 'ferry')]

# ---- what the app needs to know about each, see js/map/transitLines.js
ROUTE_COLORS = {route: color for color, routes in SUBWAY for route in routes.split()}
MNR = {'Hudson': '#00843D', 'Harlem': '#0039A6', 'New Haven': '#C8102E', 'New Canaan': '#C8102E', 'Danbury': '#C8102E', 'Waterbury': '#C8102E'}
SYSTEMS = {
    'subway': {'name': 'Subway', 'kind': 'metro', 'badge': 'routes', 'routes': {route: ROUTE_COLORS[route] for route in ORDER}},
    'path': {'name': 'PATH', 'kind': 'metro', 'badge': 'dots', 'color': '#00559E', 'routes': PATH},
    'lirr': {'name': 'LIRR', 'kind': 'rail', 'color': '#4D5357', 'routes': {**LIRR, 'Greenport': '#A626AA', 'Belmont': '#60269E', 'City Terminal Zone': '#4D5357'}},
    'mnr': {'name': 'Metro-North', 'short': 'MNR', 'kind': 'rail', 'color': '#0039A6', 'routes': MNR},
    'njt': {'name': 'NJ Transit', 'short': 'NJT', 'kind': 'rail', 'color': '#1B4F8F'},
    'light': {'name': 'Light rail', 'kind': 'metro', 'color': '#2A7F9E'},
    'ferry': {'name': 'Ferry', 'kind': 'ferry', 'color': '#0E6E80'},
}
laid = {'subway': subway, 'path': path, 'lirr': lirr, 'mnr': mnr, 'njt': njt, 'light': light, 'ferry': ferry}
data = {'systems': SYSTEMS,
        'lines': {'type': 'FeatureCollection', 'features': [f for system, lines in laid.items() for f in features(lines, system)]},
        'stations': stations}
text = json.dumps(data, separators=(',', ':'), ensure_ascii=False)
OUT.write_text(text + '\n')
print(len(data['lines']['features']), 'line pieces,', len(stations), 'stations,', len(text) // 1024, 'KB,', f'{time.time() - T:.1f}s')
print(collections.Counter(s[3] for s in stations))
