<?php
/**
 * Lists of events by area, topic, price and day, for list.php (/events) and mcp.php (/mcp).
 * They choose from data/pages/days/: rows with what a filter needs, best first (page_data.py _score).
 * Defines functions only; needs lib.php.
 */
declare(strict_types=1);

const DAY_FILES = 128;          // as in pipeline/page_data.py
const EVENING = 17;             // "tonight" starts at this hour ...
const NIGHT_ENDS = 5;           // ... and lasts until this one of the next day, as in the app (EARLY_MORNING_CUTOFF_HOUR)
const SHOWN = 40;               // events on a page
const PER_VENUE = 2, PER_TYPE = 7;  // among those, before the rest fill up

function lists(): array { static $lists; return $lists ??= read_data('lists'); }

/** Monday is 1. The day a night belongs to: 1am on Saturday is still Friday night. */
function night_day(): DateTimeImmutable { return now()->modify('-' . NIGHT_ENDS . ' hours')->setTime(0, 0); }

/**
 * The time a word stands for: ['from', 'to', 'words' (in a title), 'label' (on a button)], or null.
 * '' is the next seven days. A day is written 2027-01-31.
 */
function time_window(string $when): ?array
{
    $today = now()->setTime(0, 0);
    $day = fn(DateTimeImmutable $d, string $words, string $label): array => ['from' => $d, 'to' => $d->modify('+1 day'), 'words' => $words, 'label' => $label];
    switch ($when) {
        case '': return ['from' => $today, 'to' => $today->modify('+7 days'), 'words' => 'this week', 'label' => 'Next 7 days'];
        case 'today': return $day($today, 'today', 'Today');
        case 'tomorrow': return $day($today->modify('+1 day'), 'tomorrow', 'Tomorrow');
        case 'tonight':
            $night = night_day();
            return ['from' => $night->setTime(EVENING, 0), 'to' => $night->modify('+1 day')->setTime(NIGHT_ENDS, 0), 'words' => 'tonight', 'label' => 'Tonight'];
        case 'this-weekend':
            $friday = $today->modify((5 - (int) $today->format('N')) . ' days'); // on a weekend, the Friday it began with
            return ['from' => $friday->setTime(EVENING, 0), 'to' => $friday->modify('+3 days'), 'words' => 'this weekend', 'label' => 'This weekend'];
    }
    if (!preg_match('~^(\d{4})-(\d\d)-(\d\d)$~D', $when, $m) || !checkdate((int) $m[2], (int) $m[3], (int) $m[1])) return null;
    $date = at($when, 0);
    return $date < $today || $when > (lists()['lastDay'] ?? '') ? null : $day($date, 'on ' . $date->format('F j, Y'), $date->format('D, M j'));
}

/**
 * Events with a session that starts in the window and is not over, best first. Filters, all optional:
 *   area, topic, type   as in lists() and the event formats       free    true: only those marked free
 *   words               each has to be in the name, venue, format or tags
 *   near                [lat, lng, km]                             online  false: leaves those out
 * Each row gets 'left' (its sessions in the window) and, with near, 'km'.
 */
function choose_events(DateTimeImmutable $from, DateTimeImmutable $to, array $filters = []): array
{
    $found = [];
    for ($day = $from->setTime(0, 0); $day < $to; $day = $day->modify('+1 day')) {
        $file = read_data('days/' . day_number($day) % DAY_FILES);
        if (($file['day'] ?? null) !== $day->format('Y-m-d')) continue; // not exported, or a file of another day
        foreach ($file['rows'] as $row) {
            if (!passes($row, $filters)) continue;
            // Without a time an event counts only where its whole day does: it can't be called "tonight"
            $left = array_values(array_filter(upcoming($row['dates']), fn($o) => $o['start'] >= $from
                && ($o['isTimed'] ? $o['start'] < $to : $o['start']->modify('+1 day') <= $to)));
            if (!$left) continue;
            if (isset($found[$row['id']])) array_push($found[$row['id']]['left'], ...$left);
            else $found[$row['id']] = $row + ['left' => $left];
        }
    }
    return by_score($found);
}

/** Exhibitions and other events that last for days and are open at some point of the window. */
function choose_runs(DateTimeImmutable $from, DateTimeImmutable $to, array $filters = []): array
{
    $found = [];
    foreach (read_data('runs')['rows'] ?? [] as $row) {
        if (!passes($row, $filters)) continue;
        $left = array_values(array_filter(upcoming($row['dates']), fn($o) => $o['day'] < $to->format('Y-m-d') && $o['lastDay'] >= $from->format('Y-m-d')));
        if ($left) $found[$row['id']] = $row + ['left' => $left];
    }
    return by_score($found);
}

/** Days since year 1, as Python's date.toordinal(). */
function day_number(DateTimeImmutable $day): int { return intdiv(gmmktime(0, 0, 0, (int) $day->format('n'), (int) $day->format('j'), (int) $day->format('Y')), 86400) + 719163; }

function passes(array &$row, array $filters): bool
{
    if (isset($filters['area']) && !in_array($filters['area'], $row['areas'], true)) return false;
    if (isset($filters['topic']) && !in_array($filters['topic'], $row['topics'], true)) return false;
    if (isset($filters['type']) && $filters['type'] !== $row['type']) return false;
    if (!empty($filters['free']) && !$row['free']) return false;
    if (($filters['online'] ?? true) === false && $row['online']) return false;
    if (!empty($filters['words'])) {
        $text = mb_strtolower(implode(' ', [plain($row['name']), plain($row['venue']), $row['type'], ...$row['tags']]));
        foreach ($filters['words'] as $word) if (!str_contains($text, $word)) return false;
    }
    if (isset($filters['near'])) {
        $row['km'] = distance_km($row['lat'], $row['lng'], $filters['near'][0], $filters['near'][1]);
        if ($row['km'] > $filters['near'][2]) return false;
    }
    return true;
}

function by_score(array $rows): array
{
    usort($rows, fn($a, $b) => [$b['score'], $a['left'][0]['start'], $a['id']] <=> [$a['score'], $b['left'][0]['start'], $b['id']]);
    return $rows;
}

function distance_km(float $lat, float $lng, float $toLat, float $toLng): float
{
    $a = sin(deg2rad($toLat - $lat) / 2) ** 2 + cos(deg2rad($lat)) * cos(deg2rad($toLat)) * sin(deg2rad($toLng - $lng) / 2) ** 2;
    return 12742 * asin(min(1, sqrt($a)));
}

/** The rows in an order that keeps one venue or one kind of event from filling the first page. */
function mixed(array $rows, int $page = SHOWN): array
{
    $first = $rest = $venues = $types = [];
    foreach ($rows as $row) {
        $venue = $row['at'] ?: 'none' . $row['id'];
        if (count($first) < $page && ($venues[$venue] ?? 0) < PER_VENUE && ($types[$row['type']] ?? 0) < PER_TYPE) {
            $first[] = $row;
            $venues[$venue] = ($venues[$venue] ?? 0) + 1;
            $types[$row['type']] = ($types[$row['type']] ?? 0) + 1;
        } else $rest[] = $row;
    }
    return [...$first, ...$rest];
}

/** The smallest area a venue is in, as people say it: "Bushwick", else "Brooklyn". */
function local_area(?array $venue): ?string
{
    $areas = array_intersect_key(lists()['areas'] ?? [], array_flip($venue['areas'] ?? []));
    $small = array_filter($areas, fn($area) => !$area['main']) ?: $areas;
    uasort($small, fn($a, $b) => $a['week'] <=> $b['week']);
    return array_values($small)[0]['name'] ?? null;
}

/** The lists around a venue, large to small: [["Events", "/events"], ["Brooklyn", "/events/brooklyn"], ["Bushwick", ...]]. Only those with enough in them. */
function area_trail(?array $venue): array
{
    $areas = array_filter(array_intersect_key(lists()['areas'] ?? [], array_flip($venue['areas'] ?? [])), fn($area) => $area['week'] >= 40);
    uasort($areas, fn($a, $b) => $a['week'] <=> $b['week']);
    $trail = [['Events', '/events']];
    foreach ([true, false] as $isMain) // of each kind the smallest one: "Brooklyn", not "New York City"
        if ($key = array_key_first(array_filter($areas, fn($area) => $area['main'] === $isMain))) $trail[] = [ucfirst($areas[$key]['name']), "/events/$key"];
    return $trail;
}

/** A day that is over: "Dec 14", with the year when that would be unclear. */
function past_day(string $day): string { $d = at($day, 0); return $d->format($d < now()->modify('-6 months') ? 'M j, Y' : 'M j'); }

/** "caveat.nyc": the site an event was read from. */
function host_of(string $url): string { return preg_replace('~^www\.~', '', parse_url($url, PHP_URL_HOST) ?: ''); }

/**
 * What /events/....json and /mcp say about each of these rows: facts, where they are from and how old they are.
 * free is true or null, never false: many sites don't say.
 */
function listing_json(array $rows): array
{
    $events = find_events(array_column($rows, 'id'));
    $venues = find_venues(array_values(array_filter(array_column($rows, 'at'))));
    $result = [];
    foreach ($rows as $row) if ($event = $events[$row['id']] ?? null) {
        $venue = $venues[$row['at']] ?? null;
        $o = $row['left'][0];
        $links = web_links($event);
        $result[] = array_filter([
            'id' => $row['id'], 'name' => plain($event['name']), 'type' => $event['type'] === 'Other' ? null : $event['type'],
        ] + occurrence_json($o) + [
            'more_times' => array_map('occurrence_json', array_slice($row['left'], 1, 5)) ?: null,
            'venue' => $venue ? plain($venue['name']) : null, 'room' => plain($event['room']) ?: null, 'address' => ($venue['address'] ?? '') ?: null,
            'latitude' => $event['lat'], 'longitude' => $event['lng'], 'distance_km' => isset($row['km']) ? round($row['km'], 1) : null,
            'online' => !empty($event['online']) ?: null, 'free' => $event['free'] ?: null, 'tags' => $event['tags'] ?: null,
            'description' => shorten(plain($event['text']), 240) ?: null,
            'url' => site_url() . page_path('event', $event), 'source_url' => $links[0] ?? null, 'last_checked' => $event['checked'] ?? null,
        ], fn($value) => $value !== null);
    }
    return $result;
}

/** One date with its offset from UTC; a day alone when no time is known. No start where only the day it was first seen is known. */
function occurrence_json(array $o): array
{
    $open = ($o['precision']['end'] ?? '') === 'open';
    $isSince = $o['isRun'] && ($o['precision']['start'] ?? '') === 'as_of';
    return array_filter(['when' => date_line($o), 'start' => $isSince ? null : ($o['isTimed'] && !$o['isRun'] ? $o['start']->format('c') : $o['day']),
        'end' => $o['isRun'] ? ($open ? null : $o['lastDay']) : ($o['end'] ? $o['end']->format('c') : null)]);
}

/** The pages an event is listed on. A picture of its flyer is none, unless there is nothing else (as in the app's card). */
function web_links(array $event): array
{
    $links = array_values(array_filter($event['urls'], fn($url) => (bool) preg_match('~^https?://~i', $url)));
    return array_values(array_filter($links, fn($url) => !preg_match('~\.(?:jpe?g|png|gif|webp|avif)$~i', parse_url($url, PHP_URL_PATH) ?: ''))) ?: $links;
}
