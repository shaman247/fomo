<?php
/** What the event pages, their preview pictures and the calendar feed share. Defines functions only. */
declare(strict_types=1);

const EVENT_FILES = 256, VENUE_FILES = 64;  // as in pipeline/page_data.py
const ASSUMED_LENGTH = 3 * 3600;    // an event without an end counts as over after this, as in the app
const DATA = __DIR__ . '/../data/pages';

function read_text(string $path): string
{
    $packed = @file_get_contents(DATA . "/$path.gz");
    return $packed === false ? '' : (string) @gzdecode($packed);
}

function read_data(string $path): array { return json_decode(read_text("$path.json"), true) ?: []; }

function city(?string $key = null)
{
    static $city;
    $city ??= read_data('city');
    return $key === null ? $city : $city[$key];
}

/** Events that were merged into another: [id => the id that stayed]. */
function redirects(): array
{
    static $redirects;
    return $redirects ??= read_data('redirects');
}

/**
 * The records with these ids, by id. They are read one file at a time and only the wanted
 * ones are kept: a calendar can ask for hundreds, spread over all files.
 */
function find_all(string $folder, int $files, array $ids): array
{
    static $known = [];
    $wanted = [];
    foreach ($ids as $id) if (!isset($known[$folder][$id])) $wanted[$id % $files][] = $id;
    foreach ($wanted as $n => $inFile) {
        $records = read_data("$folder/$n");
        foreach ($inFile as $id) $known[$folder][$id] = isset($records[$id]) ? ['id' => $id] + $records[$id] : false;
    }
    return array_filter(array_intersect_key($known[$folder] ?? [], array_flip($ids)));
}

function find_events(array $ids): array { return find_all('events', EVENT_FILES, $ids); }
function find_venues(array $ids): array { return find_all('venues', VENUE_FILES, $ids); }
function find_event(int $id): ?array { return find_events([$id])[$id] ?? null; }
function find_venue(int $id): ?array { return find_venues([$id])[$id] ?? null; }

function h(?string $text): string { return htmlspecialchars($text ?? '', ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'); }

function site_url(): string
{
    $host = $_SERVER['HTTP_HOST'] ?? '';
    // The Host header is the visitor's to choose, so only a local one is taken from it
    return preg_match('~^(localhost|127\.0\.0\.1)(:\d+)?$~D', $host) ? "http://$host" : 'https://' . city('domain');
}

function page_path(string $kind, array $item): string { return "/$kind/{$item['id']}" . ($item['slug'] !== '' ? "-{$item['slug']}" : ''); }

/** Descriptions and names hold light Markdown and entities; this is the text without them. */
function plain(string $text): string
{
    $text = html_entity_decode($text, ENT_QUOTES | ENT_HTML5, 'UTF-8');
    $text = preg_replace('~(?<![\w*])(\*{1,2})(?=[^\s*])(.*?[^\s*])\1(?![\w*])~u', '$2', $text) ?? $text;
    return trim(preg_replace('~(?<!\w)(_{1,2})(?=\S)(.*?\S)\1(?!\w)~u', '$2', $text) ?? $text);
}

/** "Blue Note Jazz Club, 131 W 3rd St, ...": the name once, also when the address begins with it. */
function full_address(array $venue): string
{
    $name = plain($venue['name']);
    return $venue['address'] === '' || stripos($venue['address'], $name) === 0 ? ($venue['address'] ?: $name) : "$name, {$venue['address']}";
}

/** An address without the country, and a tag without what tells it from its namesakes ("Storytelling / Theater"), as in the app. */
function short_address(string $address): string { return preg_replace('~, (?:USA|United States)$~D', '', $address) ?? $address; }
function tag_name(string $tag): string { return explode(' / ', $tag, 2)[0]; }
/** The picture in a row of a list, on the paper of its format. A venue's events have none in exports from before 2026-12-29. */
function row_icon(array $event): string
{
    $paper = isset($event['category']) ? city('colors')[$event['category']][0] : 'var(--tertiary-bg)';
    return '<img src="/images/event-icons/' . h($event['icon']) . '" alt="" width="46" height="46" loading="lazy" style="--paper: ' . $paper . '">';
}

/** Whether there is no place to go to: the venue is then only who holds it. Hybrid and unclear events are not. */
function is_online_only(array $event): bool { return !empty($event['onlineOnly']); }

/** Who holds an online event. A place without a street address ("Upper West Side") is only where the map puts it. */
function online_host(?array $venue): ?string { return $venue && preg_match('~\d~', $venue['address']) ? plain($venue['name']) : null; }

/**
 * An address in the parts search engines ask for. "33 E 17th St, New York, NY 10003, USA" can be taken apart;
 * any other way of writing one stays whole.
 */
function postal_address(string $address): array
{
    if (!preg_match('~^(?:(.+), )?([^,\d]+), ([A-Z]{2})(?: (\d{5}(?:-\d{4})?))?(, USA)?$~D', trim($address), $m)) return ['@type' => 'PostalAddress', 'streetAddress' => trim($address)];
    [, $street, $city, $state, $zip, $country] = $m + array_fill(0, 6, '');
    return array_filter(['@type' => 'PostalAddress', 'streetAddress' => $street, 'addressLocality' => $city, 'addressRegion' => $state,
        'postalCode' => $zip, 'addressCountry' => $zip !== '' || $country !== '' ? 'US' : '']);
}

/** Shortened at a word, with an ellipsis. */
function shorten(string $text, int $length): string
{
    $text = trim(preg_replace('~\s+~u', ' ', $text));
    if (mb_strlen($text) <= $length) return $text;
    $cut = mb_substr($text, 0, $length - 1);
    return rtrim(mb_substr($cut, 0, mb_strrpos($cut, ' ') ?: $length - 1), " ,.;:-–") . '…';
}

// ---- Dates ----

function zone(): DateTimeZone { static $zone; return $zone ??= new DateTimeZone(city('timezone')); }
function now(): DateTimeImmutable
{
    static $now;
    // ?now=2026-12-26T20:30 is for trying other times on the local server
    $wanted = PHP_SAPI === 'cli-server' ? ($_GET['now'] ?? '') : '';
    return $now ??= new DateTimeImmutable(preg_match('~^\d{4}-\d\d-\d\dT\d\d:\d\d$~', $wanted) ? $wanted : 'now', zone());
}

/** "7:30pm" as minutes after midnight, or null. */
function minutes(?string $time): ?int
{
    if (!preg_match('~^\s*(\d{1,2})(?::(\d\d))?\s*([ap])\.?m~i', $time ?? '', $m)) return null;
    return ((int) $m[1] % 12 + (strtolower($m[3]) === 'p' ? 12 : 0)) * 60 + (int) ($m[2] ?: 0);
}

function at(string $day, ?int $minutes): DateTimeImmutable
{
    return (new DateTimeImmutable($day, zone()))->setTime(intdiv($minutes ?? 0, 60), ($minutes ?? 0) % 60);
}

/**
 * An exported date [day, time, last day, end time, precision?] as instants.
 * isRun: several days (an exhibition). end is null when none is listed.
 */
function occurrence(array $row): array
{
    [$day, $time, $lastDay, $endTime] = $row;
    $from = minutes($time);
    $to = minutes($endTime);
    $lastDay = $lastDay ?: $day;
    $start = at($day, $from);
    $end = $to === null ? null : at($lastDay, $to);
    if ($end && $from !== null && $end <= $start) $end = $end->modify('+1 day'); // "10pm – 4am" without a date for its end
    $isOvernight = $end && $from !== null && $end->getTimestamp() - $start->getTimestamp() < 86400;
    $o = ['day' => $day, 'lastDay' => $lastDay, 'start' => $start, 'end' => $end, 'isTimed' => $from !== null,
        'isRun' => $lastDay > $day && !$isOvernight, 'precision' => $row[4] ?? []];
    $today = now()->format('Y-m-d');
    $o['isOver'] = $end ? $end <= now()
        : ($o['isTimed'] && !$o['isRun'] ? $start->getTimestamp() + ASSUMED_LENGTH <= now()->getTimestamp() : $lastDay < $today);
    $o['isOn'] = !$o['isOver'] && ($o['isTimed'] ? $start <= now() : $day <= $today);
    return $o;
}

/** Dates not over yet, in order. */
function upcoming(array $rows): array
{
    $left = array_values(array_filter(array_map('occurrence', $rows), fn($o) => !$o['isOver']));
    usort($left, fn($a, $b) => $a['start'] <=> $b['start']);
    return $left;
}

/** The date to show first: a session of the coming week is more use than the run it belongs to. */
function next_date(array $upcoming): ?array
{
    $sessions = array_values(array_filter($upcoming, fn($o) => !$o['isRun']));
    $run = array_values(array_filter($upcoming, fn($o) => $o['isRun'] && $o['isOn']))[0] ?? null;
    if ($sessions && (!$run || $sessions[0]['start'] < now()->modify('+7 days'))) {
        // Of a film's many times, the next one to start: when the one that has begun ends is not known
        foreach ($sessions as $o) if ($o['day'] === $sessions[0]['day'] && ($o['end'] || !$o['isOn'])) return $o;
        return $sessions[0];
    }
    return $run ?? $upcoming[0] ?? null;
}

function clock(DateTimeInterface $time): string { return str_replace(':00', '', $time->format('g:ia')); }
function hours(array $o): string { return !$o['isTimed'] ? '' : clock($o['start']) . ($o['end'] ? ' to ' . clock($o['end']) : ''); }
function is_live(array $o): bool { return $o['isOn'] && !$o['isRun'] && $o['isTimed']; }
function live_text(array $o): string { return $o['end'] ? 'Now until ' . clock($o['end']) : 'Now since ' . clock($o['start']); } // as in the app (eventTimes.js)
function short_day(string $day): string { $d = at($day, 0); return $d->format($d->format('Y') === now()->format('Y') || $d < now()->modify('+6 months') ? 'M j' : 'M j, Y'); }

/** "Tonight", "Today", "Tomorrow" or "Sat, Jan 9". */
function day_name(array $o): string
{
    $day = $o['day'];
    if ($day === now()->format('Y-m-d')) return $o['isTimed'] && $o['start']->format('G') >= 17 ? 'Tonight' : 'Today';
    if ($day === now()->modify('+1 day')->format('Y-m-d')) return 'Tomorrow';
    return at($day, 0)->format('D') . ', ' . short_day($day);
}

function run_text(array $o): string
{
    $isOpen = ($o['precision']['end'] ?? '') === 'open';
    if ($o['day'] > now()->format('Y-m-d')) return short_day($o['day']) . ($isOpen ? ', no end date listed' : ' to ' . short_day($o['lastDay']));
    return $isOpen ? 'Ongoing' : 'Through ' . short_day($o['lastDay']);
}

/** One line for previews and lists: "Sat, Dec 26, 8pm to 10pm". $isRelative: "Tonight" instead of the date. */
function date_line(array $o, bool $isRelative = false): string
{
    if ($o['isRun']) return run_text($o) . (hours($o) !== '' ? ', ' . hours($o) : '');
    $day = $isRelative ? day_name($o) : at($o['day'], 0)->format('D') . ', ' . short_day($o['day']);
    return $day . ($o['isTimed'] ? ', ' . hours($o) : '');
}

/** All dates, with consecutive days at the same hours as one range. */
function date_list(array $upcoming): array
{
    $lines = $days = [];
    foreach ($upcoming as $o) {
        if ($o['isRun']) $lines[] = [$o['day'], date_line($o)];
        else $days[$o['day']][] = hours($o);
    }
    $ranges = [];
    foreach ($days as $day => $times) {
        $text = implode(', ', array_unique(array_filter($times)));
        $last = array_key_last($ranges);
        if ($last !== null && $ranges[$last][2] === $text && at($ranges[$last][1], 0)->modify('+1 day')->format('Y-m-d') === $day) $ranges[$last][1] = $day;
        else $ranges[] = [$day, $day, $text];
    }
    foreach ($ranges as [$from, $to, $text]) {
        $name = fn($day) => at($day, 0)->format('D') . ', ' . short_day($day);
        $lines[] = [$from, $name($from) . ($to > $from ? ' to ' . $name($to) : '') . ($text !== '' ? ": $text" : '')];
    }
    usort($lines, fn($a, $b) => $a[0] <=> $b[0]);
    return array_column($lines, 1);
}
