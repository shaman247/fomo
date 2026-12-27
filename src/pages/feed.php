<?php
/**
 * Calendar files. An event's next date ($id set by index.php), or the subscription of someone's
 * saved events ($token), which calendar apps fetch again by themselves.
 */
declare(strict_types=1);
if (!isset($id) && !isset($token)) { http_response_code(404); exit; }
require __DIR__ . '/calendar_store.php';

const DEFAULT_HOURS = 2;     // length of an entry whose end is not listed; the entry says so

function ics_text(string $text): string
{
    $text = preg_replace('~[\x00-\x08\x0B-\x1F\x7F]~', '', str_replace(["\r\n", "\r"], "\n", $text));
    return str_replace("\n", '\n', preg_replace('~[\\\\;,]~', '\\\\$0', $text));
}

/** A line folded at 75 bytes, never inside a character. */
function ics_line(string $line): string
{
    $folded = '';
    for ($limit = 75; strlen($line) > $limit; $limit = 74) {
        $part = mb_strcut($line, 0, $limit, 'UTF-8');
        $folded .= $part . "\r\n ";
        $line = substr($line, strlen($part));
    }
    return "$folded$line\r\n";
}

/** The city's clock changes around the dates in the feed. */
function ics_zone(): array
{
    $zone = zone();
    $lines = ['BEGIN:VTIMEZONE', 'TZID:' . $zone->getName()];
    $changes = $zone->getTransitions(now()->modify('-1 year')->setTime(0, 0)->getTimestamp(), now()->modify('+2 years')->getTimestamp());
    $before = $changes[0]['offset'];
    $offset = fn(int $s): string => sprintf('%s%02d%02d', $s < 0 ? '-' : '+', intdiv(abs($s), 3600), intdiv(abs($s) % 3600, 60));
    foreach ($changes as $change) {
        $kind = $change['isdst'] ? 'DAYLIGHT' : 'STANDARD';
        array_push($lines, "BEGIN:$kind", 'DTSTART:' . gmdate('Ymd\THis', $change['ts'] + $before), "TZOFFSETFROM:{$offset($before)}",
            "TZOFFSETTO:{$offset($change['offset'])}", "TZNAME:{$change['abbr']}", "END:$kind");
        $before = $change['offset'];
    }
    return [...$lines, 'END:VTIMEZONE'];
}

/** One date of an event as a calendar entry. $alert: minutes before it, or null. */
function ics_entry(array $event, array $o, ?int $alert): array
{
    $venue = find_venue((int) $event['venue']);
    $url = site_url() . page_path('event', $event);
    $notes = [plain($event['text'])];
    $zone = zone()->getName();
    if ($o['isTimed'] && !$o['isRun']) {
        $end = $o['end'] ?? $o['start']->modify('+' . DEFAULT_HOURS . ' hours');
        if (!$o['end']) $notes[] = 'No end time is listed: this entry is set to ' . DEFAULT_HOURS . ' hours.';
        $times = ["DTSTART;TZID=$zone:" . $o['start']->format('Ymd\THis'), "DTEND;TZID=$zone:" . $end->format('Ymd\THis')];
        $id = $o['start']->format('Ymd\THi');
    } else {
        $last = ($o['precision']['end'] ?? '') === 'open' ? $o['day'] : $o['lastDay'];
        $first = $o['isRun'] ? max($o['day'], min($last, now()->format('Y-m-d'))) : $o['day'];
        // A run that is on gets one day, its last: a bar over weeks of calendar helps nobody
        if ($o['isRun'] && $last > at($first, 0)->modify('+6 days')->format('Y-m-d')) { $first = $o['isOn'] ? $last : $o['day']; $last = $first; }
        if ($o['isRun']) $notes[] = 'Listed as: ' . date_line($o);
        else $notes[] = 'No time is listed.';
        $times = ['DTSTART;VALUE=DATE:' . str_replace('-', '', $first), 'DTEND;VALUE=DATE:' . at($last, 0)->modify('+1 day')->format('Ymd'), 'TRANSP:TRANSPARENT'];
        $id = str_replace('-', '', $o['day']);
    }
    $title = plain($event['name']);
    // All-day entries start at midnight: remind at 9 in the morning, of that day or the day before
    if ($alert !== null) $trigger = isset($end) ? "-PT{$alert}M" : ($alert >= 1440 ? '-PT15H' : 'PT9H');
    if ($o['isRun'] && $o['isOn'] && ($o['precision']['end'] ?? '') !== 'open') $title .= ' (last day)';
    if ($event['urls']) $notes[] = 'Event page: ' . $event['urls'][0];
    $notes[] = 'More: ' . $url;
    return ['BEGIN:VEVENT', "UID:{$event['id']}-$id@" . city('domain'), 'DTSTAMP:' . gmdate('Ymd\THis\Z', now()->getTimestamp()), ...$times,
        'SUMMARY:' . ics_text($title), ...(is_online_only($event) ? ['LOCATION:Online'] : ($venue ? ['LOCATION:' . ics_text(full_address($venue))] : [])),
        'DESCRIPTION:' . ics_text(implode("\n\n", array_filter($notes))), "URL:$url",
        ...($alert === null ? [] : ['BEGIN:VALARM', 'ACTION:DISPLAY', 'DESCRIPTION:' . ics_text($title), "TRIGGER:$trigger", 'END:VALARM']), 'END:VEVENT'];
}

function send_calendar(string $name, array $entries, string $file, bool $isFeed): never
{
    header('Content-Type: text/calendar; charset=UTF-8');
    header('Content-Disposition: ' . ($isFeed ? 'inline' : 'attachment') . "; filename=\"$file\"");
    header('Cache-Control: ' . ($isFeed ? 'private, no-cache' : 'public, max-age=300'));
    if ($isFeed) header('X-Robots-Tag: noindex');
    $lines = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//' . city('domain') . '//Events//EN', 'CALSCALE:GREGORIAN', 'METHOD:PUBLISH',
        ...($isFeed ? ['X-WR-CALNAME:' . ics_text($name), 'NAME:' . ics_text($name), 'X-WR-TIMEZONE:' . zone()->getName(), 'REFRESH-INTERVAL;VALUE=DURATION:PT6H', 'X-PUBLISHED-TTL:PT6H'] : []),
        ...ics_zone(), ...$entries, 'END:VCALENDAR'];
    echo implode('', array_map('ics_line', $lines));
    exit;
}

if (isset($id)) {
    $event = $kind === 'event' ? find_event($id) : null;
    $next = $event ? next_date(upcoming($event['dates'])) : null;
    if (!$next) {
        http_response_code(404);
        exit('This event is over or no longer listed.');
    }
    send_calendar('', ics_entry($event, $next, null), ($event['slug'] ?: 'event') . '-' . str_replace('-', '', $next['day']) . '.ics', false);
}

$saved = load_calendar($token);
if (!$saved) {
    http_response_code(404);
    exit('This calendar was turned off.');
}
keep_calendar($token);
$entries = [];
$dates = calendar_dates($saved)['dates'];
find_venues(array_map(fn($date) => $date[1]['venue'], $dates)); // read together, not one by one
foreach ($dates as [, $event, $o]) array_push($entries, ...ics_entry($event, $o, $saved['alert']));
send_calendar(city('name') . ' saved events', $entries, 'saved-events.ics', true);
