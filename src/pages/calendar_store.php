<?php
/**
 * Where the calendars of saved events are kept: one small file each in <parent of DOCUMENT_ROOT>/calendars
 * (FOMO_CALENDAR_DIR overrides). A file holds ids of events and places and two settings, nothing about
 * the person. It is named by a hash of the token in the feed's address, and changing it takes a second
 * key that only the browser that made it has, so the address can be shared without that right.
 * Defines functions only. Used by feed.php here and by api/calendar.php.
 */
declare(strict_types=1);
require_once __DIR__ . '/lib.php';
require_once __DIR__ . '/../api/beacon_lib.php';

const MOST_SAVED = 200;                 // events, and places; the app keeps 200 of each
const ALERTS = [30, 60, 180, 1440];     // minutes before an event
const PLACE_DAYS = 30;                  // how far ahead everything at a followed place is listed
const MOST_DATES = 1000;                // in one calendar, the next ones
const UNUSED_DAYS = 180;                // a calendar nobody fetched or changed for so long is deleted

function calendar_dir(): string { return beacon_data_dir('FOMO_CALENDAR_DIR', 'calendars'); }

function calendar_path(string $token): ?string
{
    $dir = calendar_dir();
    return $dir !== '' && preg_match('~^[0-9a-f]{32}$~D', $token) ? "$dir/" . hash('sha256', $token) . '.json' : null;
}

function load_calendar(string $token): ?array
{
    $path = calendar_path($token);
    return $path ? (beacon_read_state($path, []) ?: null) : null;
}

/** Note that the calendar is in use, at most once a day. */
function keep_calendar(string $token): void
{
    $path = calendar_path($token);
    if ($path && @filemtime($path) < time() - 86400) @touch($path);
}

/** Positive ids, each once, in a stable order. */
function clean_ids($ids): array
{
    $ids = array_filter(is_array($ids) ? $ids : [], fn($id) => is_int($id) && $id > 0);
    sort($ids);
    return array_slice(array_values(array_unique($ids)), 0, MOST_SAVED);
}

/** What a request asks to keep, and nothing else of it. */
function clean_calendar(array $wanted): array
{
    return ['events' => clean_ids($wanted['events'] ?? []), 'places' => clean_ids($wanted['places'] ?? []),
        'withPlaces' => ($wanted['withPlaces'] ?? false) === true,
        'alert' => in_array($wanted['alert'] ?? null, ALERTS, true) ? $wanted['alert'] : null];
}

function save_calendar(string $token, string $key, array $calendar): bool
{
    $path = calendar_path($token);
    if (!$path) return false;
    $temporary = "$path." . bin2hex(random_bytes(4));
    if (@file_put_contents($temporary, json_encode(['key' => hash('sha256', $key)] + $calendar)) === false) return false;
    @chmod($temporary, 0600);
    return @rename($temporary, $path);
}

function delete_unused_calendars(): void
{
    foreach (glob(calendar_dir() . '/*.json*') ?: [] as $path) {
        if (preg_match('~/[0-9a-f]{64}\.json(\.[0-9a-f]{8})?$~D', $path) && @filemtime($path) < time() - UNUSED_DAYS * 86400) @unlink($path);
    }
}

/**
 * The dates in a calendar: ['dates' => [[start, event, occurrence], ...] in order, 'total', and
 * 'atPlaces': how many come only from followed places, counted whether they are in it or not].
 */
function calendar_dates(array $calendar): array
{
    $saved = $places = []; // "event id-start" => [start, event, occurrence]; a date is listed once
    $ids = array_values(array_unique(array_map(fn($id) => redirects()[$id] ?? $id, $calendar['events'])));
    foreach (find_events($ids) as $id => $event) {
        foreach (upcoming($event['dates']) as $o) $saved["$id-{$o['start']->format('c')}"] = [$o['start'], $event, $o];
    }
    $until = now()->modify('+' . PLACE_DAYS . ' days');
    $soon = fn(array $dates): array => array_filter(upcoming($dates), fn($o) => $o['start'] < $until && !$o['isRun']);
    $there = [];
    foreach (find_venues($calendar['places']) as $venue) {
        foreach ($venue['events'] as $row) if (!in_array($row['id'], $ids, true) && $soon($row['dates'])) $there[] = $row['id'];
    }
    foreach (find_events($there) as $id => $event) {
        foreach ($soon($event['dates']) as $o) $places["$id-{$o['start']->format('c')}"] = [$o['start'], $event, $o];
    }
    $dates = array_values($calendar['withPlaces'] ? $saved + $places : $saved);
    usort($dates, fn($a, $b) => $a[0] <=> $b[0]);
    return ['dates' => array_slice($dates, 0, MOST_DATES), 'total' => count($dates), 'atPlaces' => count($places)];
}
