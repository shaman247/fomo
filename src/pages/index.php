<?php
/**
 * Pages for one event or venue, their preview pictures and calendar files, lists of events, and the sitemap.
 * .htaccess sends these addresses here; the address itself says what is wanted:
 *
 *   /event/123-any-words          page            /venue/45-any-words
 *   /event/123-any-words.png      preview picture /venue/45-any-words.png
 *   /event/123-any-words.ics      the next date as a calendar file
 *   /calendar/<32 hex>.ics        a visitor's saved events as a calendar (api/calendar.php makes them)
 *   /events/brooklyn/free/this-weekend    a list (list.php); with .json at the end, as data
 *   /mcp                            the same lists as tools for AI assistants (mcp.php)
 *   /sitemap.xml, /sitemap-lists.xml, /sitemap-events.xml, /sitemap-venues.xml
 *
 * What they show is in data/pages/, written with each export by pipeline/page_data.py. No database.
 */
declare(strict_types=1);
if (PHP_SAPI !== 'cli-server') ini_set('display_errors', '0'); // a tool's or a page's reader is not shown a path
require __DIR__ . '/lib.php';

$path = parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH) ?: '';
if ($path === '/mcp' || $path === '/mcp/') { // no redirect: clients would drop the message they POST
    require __DIR__ . '/mcp.php';
    exit;
}
if (!in_array($_SERVER['REQUEST_METHOD'], ['GET', 'HEAD'], true)) {
    http_response_code(405);
    exit;
}
if (!city()) {
    http_response_code(503);
    header('Retry-After: 600');
    exit('Not available right now.');
}

if (preg_match('~^/(event|venue)/(\d{1,9})(?:-[a-z0-9-]*)?(\.png|\.ics|/)?$~D', $path, $m)) { // page.php redirects a slash at the end
    [, $kind, $id] = $m;
    $id = (int) $id;
    $type = rtrim($m[3] ?? '', '/');
    if ($kind === 'event' && !find_event($id) && ($survivor = redirects()[$id] ?? null)) { // merged into another event
        header('Location: ' . page_path('event', find_event($survivor) ?? ['id' => $survivor, 'slug' => '']) . $type, true, 301);
        exit;
    }
    require __DIR__ . (['.png' => '/card.php', '.ics' => '/feed.php'][$type] ?? '/page.php');
} elseif (preg_match('~^/calendar/([0-9a-f]{32})\.ics$~D', $path, $m)) {
    $token = $m[1];
    require __DIR__ . '/feed.php';
} elseif (preg_match('~^/events((?:/[a-z0-9-]+)*)/?(\.json)?$~D', $path, $m)) {
    $parts = array_values(array_filter(explode('/', $m[1]), 'strlen'));
    $isJson = isset($m[2]);
    require __DIR__ . '/list.php';
} elseif (preg_match('~^/(sitemap(?:-lists|-events|-venues)?)\.xml$~D', $path, $m) && ($text = read_text("$m[1].xml")) !== '') {
    header('Content-Type: application/xml; charset=UTF-8');
    header('Cache-Control: public, max-age=3600');
    $today = now()->format('Y-m-d'); // an event leaves the day after its last one: its page then says noindex
    echo preg_replace_callback('~^(.*)<!--(\d{4}-\d\d-\d\d)-->\n~m', fn($m) => $m[2] < $today ? '' : "$m[1]\n", $text);
} else {
    $kind = 'page';
    $id = 0;
    require __DIR__ . '/page.php';
}
