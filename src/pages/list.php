<?php
/**
 * Events by area, price, topic and time: /events/brooklyn/free/music/this-weekend, any part left out.
 * Works without JavaScript, for people and for the assistants and search engines that only read text.
 * index.php sets $parts (the words between the slashes) and $isJson.
 */
declare(strict_types=1);
if (!isset($parts)) { http_response_code(404); exit; }
require_once __DIR__ . '/frame.php';
require_once __DIR__ . '/lists.php';

const WHENS = ['today', 'tonight', 'tomorrow', 'this-weekend', ''];
const RUNS_SHOWN = 8;       // exhibitions and other runs below the list

$areas = lists()['areas'] ?? [];
$topics = lists()['topics'] ?? [];
$chosen = ['area' => null, 'free' => null, 'topic' => null, 'when' => null];
$window = time_window('');
foreach ($parts as $part) {
    $key = isset($areas[$part]) ? 'area' : ($part === 'free' ? 'free' : (isset($topics[$part]) ? 'topic' : 'when'));
    $found = $key === 'when' ? time_window($part) : true;
    if (!$found || $chosen[$key] !== null) $isUnknown = true;
    else $chosen[$key] = $part;
    if ($key === 'when' && $found) $window = $found;
}
if (isset($isUnknown) || !$areas) {
    if ($isJson) {
        http_response_code(404);
        header('Content-Type: application/json; charset=UTF-8');
        echo json_encode(['error' => 'No such list. Addresses are /events[/area][/free][/topic][/when].json', 'areas' => array_keys($areas),
            'topics' => array_keys($topics), 'when' => ['today', 'tonight', 'tomorrow', 'this-weekend', 'YYYY-MM-DD']], JSON_UNESCAPED_SLASHES);
        exit;
    }
    $kind = 'page';
    $id = 0;
    require __DIR__ . '/page.php';
    exit;
}

/** The address of this list with some parts changed. */
$address = fn(array $change = []): string => '/events' . implode('', array_map(fn($part) => "/$part", array_filter(array_merge($chosen, $change)))); // no part is "0"
$clock = isset($_GET['now']) && PHP_SAPI === 'cli-server' ? 'now=' . rawurlencode($_GET['now']) : ''; // stays in the links on the local server
$link = fn(string $path, string $query = ''): string => $path . (($query = implode('&', array_filter([$query, $clock]))) !== '' ? "?$query" : '');
$path = $address();
$number = max(1, min(500, (int) (is_string($_GET['page'] ?? null) ? $_GET['page'] : 1)));
if (parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH) !== $path . ($isJson ? '.json' : '')) { // parts in another order, or a slash at the end
    header('Location: ' . $link($path . ($isJson ? '.json' : ''), $number > 1 ? "page=$number" : ''), true, 301);
    exit;
}

$filters = array_filter(['area' => $chosen['area'], 'topic' => $chosen['topic'], 'free' => $chosen['free'] !== null]);
['from' => $from, 'to' => $to] = $window;
$rows = mixed(choose_events($from, $to, $filters));
$total = count($rows);
$pages = max(1, (int) ceil($total / SHOWN));
$shown = array_slice($rows, ($number - 1) * SHOWN, SHOWN);
$order = fn(array $row): array => [$row['left'][0]['day'], !$row['left'][0]['isTimed'], $row['left'][0]['start'], $row['id']]; // within a day, last what has no listed time, as in the app
usort($shown, fn($a, $b) => $order($a) <=> $order($b));
$runs = $number === 1 ? array_slice(choose_runs($from, $to, $filters), 0, RUNS_SHOWN) : [];

$in = $chosen['area'] !== null ? $areas[$chosen['area']]['name'] : lists()['region'];
$what = ($chosen['free'] !== null ? 'free ' : '') . ($chosen['topic'] !== null ? $topics[$chosen['topic']]['phrase'] : 'events');
$heading = ucfirst("$what in $in {$window['words']}");
$lastDay = $to->modify('-1 second');
$days = $from->format('Y-m-d') === $lastDay->format('Y-m-d') || $chosen['when'] === 'tonight' ? $from->format('l, F j')
    : $from->format('l, F j') . ' to ' . $lastDay->format('l, F j');
$read = lists()['checked'] ? at(lists()['checked'], 0)->format('F j') : null;
$url = site_url() . $path;

if ($isJson) {
    header('Content-Type: application/json; charset=UTF-8');
    header('Cache-Control: public, max-age=300');
    header('Expires: ' . gmdate('D, d M Y H:i:s', time() + 300) . ' GMT'); // or .htaccess adds the hour that it gives JSON files
    header('Access-Control-Allow-Origin: *');
    echo json_encode(array_filter(['title' => $heading, 'url' => $url, 'from' => $from->format('c'), 'to' => $to->format('c'), 'timezone' => city('timezone'),
        'total' => $total, 'page' => $number, 'pages' => $pages, 'next' => $number < $pages ? "$url.json?page=" . ($number + 1) : null,
        'sites_last_read' => lists()['checked'],
        'note' => 'Collected automatically from the source sites. Check source_url before going. No "free" means the price is not stated here. Times without an offset are days.',
        'events' => listing_json($shown), 'ongoing' => listing_json($runs) ?: null], fn($value) => $value !== null),
        JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

$records = find_events(array_column([...$shown, ...$runs], 'id'));
[$shown, $runs] = array_map(fn($rows) => array_values(array_filter($rows, fn($row) => isset($records[$row['id']]))), [$shown, $runs]); // while an upload replaces the files one by one
$summary = ($total === 1 ? '1 event' : number_format($total) . ' events') . ", $days." . ($shown ? ' ' . implode(', ', array_slice(array_map(fn($row) => plain($row['name']), $rows), 0, 4)) . ($total > 4 ? ' and more.' : '.') : '');
frame_top(['title' => "$heading | " . city('name'), 'summary' => shorten($summary, 200), 'heading' => $heading, 'picture' => site_url() . '/images/share-card.png',
    'alt' => city('name'), 'canonical' => $url, 'json' => "$url.json" . ($number > 1 ? "?page=$number" : ''),
    'noindex' => $number > 1 || !str_contains(read_text('sitemap-lists.xml'), "$path</loc>"), // the same answer all week, however few events are left tonight
    'data' => $shown ? ['@context' => 'https://schema.org', '@type' => 'ItemList', 'name' => $heading, 'url' => $url, 'numberOfItems' => count($shown),
        'itemListElement' => array_map(fn($i, $row) => ['@type' => 'ListItem', 'position' => $i + 1, 'url' => site_url() . page_path('event', $records[$row['id']])],
            array_keys($shown), $shown)] : null,
    'map' => '/' . ($chosen['topic'] === null && $chosen['free'] !== null ? '?tags=Free' : ''), 'mapText' => 'Open the map']);

/** One event: what, when, where, a line about it, and where that is from. */
$entry = function (array $row) use ($records, $link): string {
    $event = $records[$row['id']];
    $o = $row['left'][0];
    $venue = find_venue($row['at']);
    $more = count($row['left']) - 1;
    $when = $o['isRun'] ? date_line($o) : (is_live($o) ? live_text($o) : (hours($o) ?: 'No time listed'));
    $source = web_links($event)[0] ?? null;
    $place = array_filter(is_online_only($event) ? ['Online', online_host($venue)] : [$venue ? plain($venue['name']) : null, local_area($venue)]);
    return '<li><a href="' . h($link(page_path('event', $event))) . '">' . row_icon($event)
        . '<span><b>' . h(plain($event['name'])) . '</b><small' . (is_live($o) ? ' class="live"' : '') . '>' . h($when . ($more ? " and $more more" . ($more > 1 ? ' times' : ' time') : '')) . '</small>'
        . ($place ? '<small> · ' . h(implode(', ', $place)) . '</small>' : '') . ($event['free'] ? '<small> · <strong>Free</strong></small>' : '') . '</span></a>'
        . ($event['text'] !== '' ? '<p>' . h(shorten(plain($event['text']), 180)) . '</p>' : '')
        . ($source || $event['checked'] ? '<p class="from">' . implode(', ', array_filter([$source ? '<a href="' . h($source) . '" rel="noopener nofollow">' . h(host_of($source)) . '</a>' : null,
            $event['checked'] ? 'last checked ' . h(past_day($event['checked'])) : null])) . '</p>' : '') . '</li>';
};
$pills = function (string $label, string $filter, array $items) use ($link): string { // [text, address, is this one]
    return '<nav data-kind="' . $filter . '" aria-label="' . h($label) . '"><h3>' . h($label) . '</h3><ul class="tags">' . implode('', array_map(fn($item) => '<li><a href="' . h($link($item[1])) . '"'
        . ($item[2] ? ' aria-current="page"' : '') . '>' . h($item[0]) . '</a></li>', $items)) . '</ul></nav>';
};
$near = array_filter($areas, fn($area) => !$area['main'] && $area['week'] >= 40);
uasort($near, fn($a, $b) => $b['week'] <=> $a['week']);
?>
<section class="card">
<h1><?= h($heading) ?></h1>
<p class="intro"><?= h($days) ?>. <?= $total > SHOWN ? 'Showing ' . (($number - 1) * SHOWN + 1) . '–' . (($number - 1) * SHOWN + count($shown)) . ' of ' . number_format($total) . ' events, one-off events before regular ones.' : ($total === 1 ? '1 event.' : "$total events.") ?><?= $read ? ' The sites they come from were last read on ' . h($read) . '.' : '' ?></p>
<?= $pills('When', 'date', array_map(fn($when) => [time_window($when)['label'], $address(['when' => $when]), (string) $chosen['when'] === $when], WHENS)) ?>
</section>
<?php if (!$shown): ?>
<section class="card"><p><?= $number > 1 ? 'There are no more events in this list.' : 'Nothing is listed for this. Try another day or a larger area.' ?></p></section>
<?php else: ?>
<section class="card">
<?php
$group = null;
foreach ($shown as $row) {
    $day = $row['left'][0]['day'];
    if ($day !== $group) echo ($group === null ? '' : '</ul>') . '<h2>' . h(at($day, 0)->format('l, F j')) . '</h2><ul class="rows about">';
    $group = $day;
    echo $entry($row), "\n";
}
?></ul>
<?php if ($pages > 1): ?><p class="actions"><?php if ($number > 1): ?><a class="action" rel="prev" href="<?= h($link($path, $number > 2 ? 'page=' . ($number - 1) : '')) ?>">Previous</a><?php endif; if ($number < $pages): ?><a class="action" rel="next" href="<?= h($link($path, 'page=' . ($number + 1))) ?>">More events</a><?php endif; ?></p><?php endif; ?>
</section>
<?php endif; if ($runs): ?>
<section class="card"><h2>Open for longer</h2><ul class="rows about"><?php foreach ($runs as $row) echo $entry($row), "\n"; ?></ul></section>
<?php endif; ?>
<section class="card">
<h2>Other lists</h2>
<?= $pills('Price', 'tag', [['Any price', $address(['free' => null]), $chosen['free'] === null], ['Free', $address(['free' => 'free']), $chosen['free'] !== null]]) ?>
<?= $pills('Topic', 'tag', [['All topics', $address(['topic' => null]), $chosen['topic'] === null], ...array_map(fn($key) => [$topics[$key]['name'], $address(['topic' => $key]), $chosen['topic'] === $key], array_keys($topics))]) ?>
<?= $pills('Area', 'neighborhood', [['Everywhere', $address(['area' => null]), $chosen['area'] === null], ...array_map(fn($key) => [ucfirst($areas[$key]['name']), $address(['area' => $key]), $chosen['area'] === $key], array_keys(array_filter($areas, fn($area) => $area['main'])))]) ?>
<?= $pills('Neighborhoods and towns', 'neighborhood', array_map(fn($key) => [$areas[$key]['name'], $address(['area' => $key]), $chosen['area'] === $key], array_keys($near))) ?>
<?= $pills('Days', 'date', array_map(fn($i) => (fn($day) => [$day->format('D, M j'), $address(['when' => $day->format('Y-m-d')]), $chosen['when'] === $day->format('Y-m-d')])(now()->modify("+$i days")), range(2, 15))) ?>
<p class="from">The same list <a href="<?= h($link("$path.json", $number > 1 ? "page=$number" : '')) ?>">as JSON</a> · <a href="/about.html#assistants">For AI assistants</a></p>
</section>
<?php frame_end();
