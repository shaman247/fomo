<?php
/** The page of one event or venue; works without JavaScript. index.php sets $kind, $id and $path. */
declare(strict_types=1);
if (!isset($kind)) { http_response_code(404); exit; }
require_once __DIR__ . '/frame.php';
require_once __DIR__ . '/lists.php';

const ROWS = 40;            // events listed on a venue page before "Show all"
const DATES = 6;            // lines of dates on an event page that are open from the start

$item = ['event' => 'find_event', 'venue' => 'find_venue'][$kind] ?? null;
$item = $item ? $item($id) : null;
$asked = $path;
$path = $item ? page_path($kind, $item) : null;
if ($path && $asked !== $path) { // an older name in the link
    $query = parse_url($_SERVER['REQUEST_URI'], PHP_URL_QUERY);
    header('Location: ' . $path . ($query ? "?$query" : ''), true, 301);
    exit;
}

$site = site_url();
$name = city('name');
$venue = $kind === 'event' ? ($item ? find_venue((int) $item['venue']) : null) : $item;
$dates = $kind === 'event' && $item ? upcoming($item['dates']) : [];
$next = next_date($dates);
$map = function (array $place, ?int $event = null): string {
    return '/?' . http_build_query(['lat' => sprintf('%.5f', $place['lat']), 'lng' => sprintf('%.5f', $place['lng']), 'zoom' => '16.00'] + ($event ? ['event' => $event] : []));
};
$host = fn(string $url): string => host_of($url) ?: 'site';
$isWeb = fn(?string $url): bool => (bool) preg_match('~^https?://~i', $url ?? '');
$directions = fn(array $v): string => 'https://www.google.com/maps/dir/?' . http_build_query(['api' => 1, 'destination' => full_address($v)]);
$withNow = isset($_GET['now']) && PHP_SAPI === 'cli-server' ? '?now=' . rawurlencode($_GET['now']) : '';

if (!$item) {
    http_response_code(404);
    $title = ($kind === 'page' ? 'No such page' : 'No longer listed') . " | $name";
    $summary = city('about');
} elseif ($kind === 'event') {
    $heading = plain($item['name']);
    $isOnline = is_online_only($item);
    $at = $isOnline ? 'Online' : ($venue ? plain($venue['name']) : '');
    $title = $heading . ($isOnline ? (preg_match('~\b(online|virtual|zoom)\b~i', $heading) ? '' : ' (online)') : ($at !== '' ? " at $at" : '')) . ($next ? ' · ' . date_line($next) : '') . " | $name";
    $summary = shorten(implode('. ', array_filter([$next ? date_line($next) : 'This event is over', $at, plain($item['text'])])), 200);
} else {
    $heading = plain($item['name']);
    $rows = [];
    foreach ($item['events'] as $e) if ($o = next_date(upcoming($e['dates']))) $rows[] = $e + ['next' => $o];
    // Sessions by time, then what runs for weeks, the first to end first
    usort($rows, fn($a, $b) => [$a['next']['isRun'], $a['next']['isRun'] ? $a['next']['lastDay'] : $a['next']['start'], $a['name']]
        <=> [$b['next']['isRun'], $b['next']['isRun'] ? $b['next']['lastDay'] : $b['next']['start'], $b['name']]);
    $title = "Upcoming events at $heading | $name";
    $summary = shorten(implode('. ', array_filter([count($rows) === 1 ? '1 upcoming event' : count($rows) . ' upcoming events', $item['address'], plain($item['text'])])), 200);
}
$canonical = $site . ($path ?? '/');
$picture = $path ? "$canonical.png" : "$site/images/share-card.png";

/** Where the page's facts come from and when they were last read there, in schema.org's words. */
function about_page(array $event, string $url): array
{
    return array_filter(['@context' => 'https://schema.org', '@type' => 'WebPage', 'url' => $url, 'name' => plain($event['name']),
        'lastReviewed' => $event['checked'], 'isBasedOn' => web_links($event)]);
}

/** Where the page is, for the line above it and for search engines, which want the page itself at the end. */
function trail_data(array $trail, string $heading): array
{
    return ['@context' => 'https://schema.org', '@type' => 'BreadcrumbList', 'itemListElement' => [
        ...array_map(fn($i, $step) => ['@type' => 'ListItem', 'position' => $i + 1, 'name' => $step[0], 'item' => site_url() . $step[1]], array_keys($trail), $trail),
        ['@type' => 'ListItem', 'position' => count($trail) + 1, 'name' => $heading]]];
}

/** What search engines read: schema.org, one entry per date. */
function structured(array $event, ?array $venue, array $dates, string $url, string $picture): array
{
    $place = $venue ? ['@type' => 'Place', 'name' => plain($venue['name']), 'address' => $venue['address'] === '' ? null : postal_address($venue['address']),
        'geo' => ['@type' => 'GeoCoordinates', 'latitude' => $venue['lat'], 'longitude' => $venue['lng']]] : null;
    if ($place) $place = array_filter($place);
    // An online event is not at its organizer's address, where the map shows it
    $online = empty($event['online']) ? null : array_filter(['@type' => 'VirtualLocation', 'url' => web_links($event)[0] ?? $url]);
    $isOnline = is_online_only($event);
    $free = $event['free'] ? array_filter(['@type' => 'Offer', 'price' => '0', 'priceCurrency' => city()['currency'] ?? null], fn($value) => $value !== null) : null;
    $stamp = fn($o, $time, $day) => $time ? $time->format('c') : $day;
    return array_map(fn($o) => array_filter(['@context' => 'https://schema.org', '@type' => 'Event', 'name' => plain($event['name']),
        'startDate' => $stamp($o, $o['isTimed'] ? $o['start'] : null, $o['day']),
        'endDate' => $o['end'] ? $o['end']->format('c') : ($o['isRun'] && ($o['precision']['end'] ?? '') !== 'open' ? $o['lastDay'] : null),
        'location' => $isOnline ? $online : ($online && $place ? [$place, $online] : $place), 'description' => plain($event['text']), 'image' => $picture, 'url' => $url,
        'eventStatus' => 'https://schema.org/EventScheduled',
        'eventAttendanceMode' => $online ? 'https://schema.org/' . ($isOnline ? 'Online' : 'Mixed') . 'EventAttendanceMode' : null,
        'offers' => $free, 'isAccessibleForFree' => $event['free'] ?: null]), array_slice($dates, 0, 10));
}

$row = function (array $e, array $o, bool $isUnderDay = false) use ($withNow): string {
    $line = $o['isOn'] && !$o['isRun'] && $o['isTimed'] ? 'On now' . ($o['end'] ? ', til ' . clock($o['end']) : '')
        : ($isUnderDay && !$o['isRun'] ? (hours($o) ?: 'No time listed') : date_line($o, true));
    return '<li><a href="' . h(page_path('event', $e) . $withNow) . '"><img src="/images/event-icons/' . h($e['icon']) . '" alt="" width="26" height="26" loading="lazy">'
        . '<span><b>' . h(plain($e['name'])) . '</b><small' . ($o['isOn'] && !$o['isRun'] && $o['isTimed'] ? ' class="live"' : '') . '>' . h($line) . '</small></span></a></li>';
};
$isOver = $kind === 'event' && !$next;
$trail = $item ? area_trail($kind === 'venue' ? $item : ($isOnline ? null : $venue)) : [];
frame_top(['title' => $title, 'summary' => $summary, 'heading' => $item ? ($kind === 'event' ? $heading : "Events at $heading") : $title,
    'picture' => $picture, 'alt' => $item ? $heading : $name, 'canonical' => $item ? $canonical : null, 'noindex' => !$item || $isOver,
    'data' => !$item || $isOver ? null : [...($kind === 'event' ? structured($item, $venue, $dates, $canonical, $picture) : []), trail_data($trail, $heading), ...($kind === 'event' ? [about_page($item, $canonical)] : [])],
    'style' => $kind === 'event' && $item ? '--type-dark: ' . city('colors')[$item['category']][0] . '; --type-light: ' . city('colors')[$item['category']][1] : null,
    'map' => $item ? $map($venue ?? $item, $kind === 'event' && $next ? $item['id'] : null) : '/', 'mapText' => $item ? 'See on the map' : 'Open the map']);
if ($trail): ?>
<nav class="trail" aria-label="Breadcrumb"><ol><?php foreach ($trail as [$step, $address]): ?><li><a href="<?= h($address . $withNow) ?>"><?= h($step) ?></a></li><?php endforeach; ?></ol></nav>
<?php endif; if (!$item): ?>
<section class="card">
<h1><?= $kind === 'page' ? 'There is no such page' : "This $kind is no longer listed" ?></h1>
<p><?= $kind === 'page' ? 'The link may be incomplete.' : ($kind === 'event' ? 'It may be over, or taken down by its organizer.' : 'It has no upcoming events, or has closed.') ?></p>
<p class="actions"><a class="action main" href="/">See what’s on now</a></p>
</section>
<?php elseif ($kind === 'event'): ?>
<article class="card">
<div class="title"><img class="icon" src="/images/event-icons/<?= h($item['icon']) ?>" alt="" width="56" height="56"><div><p class="type"><?= h($item['type'] === 'Other' ? 'Event' : $item['type']) ?></p><h1><?= h($heading) ?></h1></div></div>
<dl>
<div><dt>When</dt><dd>
<?php if (!$next): ?><p class="when">This event is over</p>
<?php else: $isLive = $next['isOn'] && !$next['isRun'] && $next['isTimed']; ?>
<p class="when<?= $isLive ? ' live' : '' ?>"><?= h($isLive ? 'On now' . ($next['end'] ? ', til ' . clock($next['end']) : '') : date_line($next, true)) ?></p>
<?php if (!$next['isRun'] && in_array(day_name($next), ['Today', 'Tonight', 'Tomorrow'], true)): ?><p><?= h(at($next['day'], 0)->format('l, F j')) ?></p><?php endif; ?>
<?php if (!$next['isTimed'] && !$next['isRun']): ?><p>No time is listed. Check the event’s site.</p><?php endif; ?>
<?php $list = date_list($dates); if (count($dates) > 1): ?>
<details<?= count($list) <= DATES ? ' open' : '' ?>><summary><?= count($dates) ?> dates</summary><ul><?php foreach ($list as $line): ?><li><?= h($line) ?></li><?php endforeach; ?></ul></details>
<?php endif; endif; ?>
</dd></div>
<?php if ($isOnline): $host_name = online_host($venue); ?>
<div><dt>Where</dt><dd><p><b>Online</b></p><?php if ($host_name): ?><p>Hosted by <a href="<?= h(page_path('venue', $venue) . $withNow) ?>"><?= h($host_name) ?></a></p><?php endif; ?></dd></div>
<?php elseif ($venue): ?>
<div><dt>Where</dt><dd><p><a href="<?= h(page_path('venue', $venue) . $withNow) ?>"><b><?= h(plain($venue['name'])) ?></b></a><?= $item['room'] !== '' ? ' · ' . h(plain($item['room'])) : '' ?></p><?php if ($venue['address'] !== ''): ?><p><?= h($venue['address']) ?></p><?php endif; if (!empty($item['online'])): ?><p>Also listed as online. Check its site for how to attend.</p><?php endif; ?></dd></div>
<?php endif; if ($item['by']): ?>
<div><dt>Via</dt><dd><p><?= h(implode(', ', $item['by'])) ?></p></dd></div>
<?php endif; ?>
</dl>
<div class="actions">
<?php $links = web_links($item); if ($links): ?><a class="action main" href="<?= h($links[0]) ?>" rel="noopener nofollow"><?= svg('out') ?><span><?= h($host($links[0])) ?></span></a><?php endif; ?>
<?php if ($next): ?><a class="action" href="<?= h("$path.ics") ?>"><?= svg('calendar') ?>Add to calendar</a><?php endif; ?>
<?php if ($venue && !$isOnline): ?><a class="action" href="<?= h($directions($venue)) ?>" rel="noopener"><?= svg('pin') ?>Directions</a><?php endif; ?>
<button class="action" type="button" data-share hidden><?= svg('share') ?>Share</button>
</div>
<?php if ($item['text'] !== ''): foreach (preg_split('~\n{2,}~', plain($item['text'])) as $paragraph): ?><p class="text"><?= nl2br(h($paragraph)) ?></p>
<?php endforeach; endif; ?>
<?php if ($item['tags']): ?><ul class="tags" aria-label="Tags"><?php foreach (array_slice($item['tags'], 0, 12) as $tag): ?><li><a href="/?<?= h(http_build_query(['tags' => $tag])) ?>"><?= h($tag) ?></a></li><?php endforeach; ?></ul><?php endif; ?>
<?php if (count($links) > 1):
    $label = fn(string $url): string => $host($url) . (($p = rtrim(parse_url($url, PHP_URL_PATH) ?? '', '/')) !== '' ? shorten($p, 60) : ''); ?>
<details class="sources"><summary>Listed on <?= count($links) ?> pages</summary><ul><?php foreach ($links as $url): ?><li><a href="<?= h($url) ?>" rel="noopener nofollow"><?= h($label($url)) ?></a></li><?php endforeach; ?></ul></details><?php endif; ?>
<?php if ($item['checked']): $isStale = at($item['checked'], 0)->modify('+30 days')->format('Y-m-d') < lists()['checked']; ?>
<p class="from"><?= $isStale ? 'Not seen on its site since ' . h(past_day($item['checked'])) . ', so it may have changed.' : 'Last checked ' . h(past_day($item['checked'])) . ', listed on ' . ($item['sites'] === 1 ? 'one site' : "{$item['sites']} sites") . '.' ?></p>
<?php endif; ?>
</article>
<?php
$more = [];
foreach ($venue['events'] ?? [] as $e) if ($e['id'] !== $item['id'] && ($o = next_date(upcoming($e['dates'])))) $more[] = [$e, $o];
usort($more, fn($a, $b) => [$a[1]['isRun'], $a[1]['start']] <=> [$b[1]['isRun'], $b[1]['start']]);
if ($more): ?>
<section class="card"><h2>More at <?= h(plain($venue['name'])) ?></h2><ul class="rows"><?php foreach (array_slice($more, 0, 5) as [$e, $o]) echo $row($e, $o); ?></ul>
<?php if (count($more) > 5): ?><p class="actions"><a class="action" href="<?= h(page_path('venue', $venue) . $withNow) ?>">All <?= count($more) + 1 ?> events here</a></p><?php endif; ?></section>
<?php endif; else: ?>
<section class="card">
<div class="title"><img class="icon" src="/images/event-icons/<?= h($item['icon']) ?>" alt="" width="56" height="56"><div><h1><?= h($heading) ?></h1><p><?= h($item['address']) ?></p></div></div>
<?php if ($item['text'] !== ''): ?><p class="text"><?= h(plain($item['text'])) ?></p><?php endif; ?>
<div class="actions">
<?php if ($isWeb($item['url'])): ?><a class="action main" href="<?= h($item['url']) ?>" rel="noopener nofollow"><?= svg('out') ?><span><?= h($host($item['url'])) ?></span></a><?php endif; ?>
<a class="action" href="<?= h($directions($item)) ?>" rel="noopener"><?= svg('pin') ?>Directions</a>
<button class="action" type="button" data-share hidden><?= svg('share') ?>Share</button>
</div>
</section>
<section class="card"><h2><?= count($rows) === 1 ? '1 upcoming event' : ($rows ? count($rows) . ' upcoming events' : 'No upcoming events') ?></h2>
<?php
$shown = isset($_GET['all']) ? $rows : array_slice($rows, 0, ROWS);
$group = null;
foreach ($shown as $e) {
    $o = $e['next'];
    $label = $o['isRun'] ? 'Multi-day' : ($o['day'] <= now()->format('Y-m-d') ? 'Today' : ($o['day'] === now()->modify('+1 day')->format('Y-m-d') ? 'Tomorrow' : at($o['day'], 0)->format('l, F j')));
    if ($label !== $group) echo ($group === null ? '' : '</ul>') . '<h3>' . h($label) . '</h3><ul class="rows">';
    $group = $label;
    echo $row($e, $o, true);
}
if ($group !== null) echo '</ul>';
if (count($shown) < count($rows)): ?><p class="actions"><a class="action" href="<?= h($path) ?>?all">Show all <?= count($rows) ?></a></p><?php endif; ?>
</section>
<?php endif; if ($item && ($near = array_intersect_key(lists()['areas'] ?? [], array_flip(($venue ?? $item)['areas'] ?? [])))): ?>
<section class="card"><h2>More events nearby</h2><ul class="tags"><?php foreach ($near as $key => $area): ?><li><a href="/events/<?= h($key . $withNow) ?>"><?= h(ucfirst($area['name'])) ?></a></li><?php endforeach; ?></ul></section>
<?php endif; ?>
<?php frame_end();
