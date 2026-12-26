<?php
/**
 * Makes, changes and deletes the calendar of a visitor's Favorites (js/ui/favoritesCalendar.js).
 *
 * POST {"action": "save", "token"?, "key"?, "events": [ids], "places": [ids], "withPlaces": bool, "alert": minutes|null}
 *   -> {"token", "key", "dates", "total", "atPlaces"}: makes a calendar, or replaces what an existing one
 *      holds, and says how many dates that is. The calendar is at /calendar/<token>.ics.
 * POST {"action": "delete", "token", "key"} -> {}: its address answers 404 from then on.
 *
 * 403 wrong key, 404 no such calendar, 429 too many requests this hour.
 */
declare(strict_types=1);
require __DIR__ . '/../pages/calendar_store.php';

const MAX_BODY = 20000;
// Per hour: everything, one client, and new calendars from everyone
const CALENDAR_CAP = 5000, CALENDAR_CLIENT_CAP = 200, NEW_CALENDAR_CAP = 300;

function answer(int $status, array $data): never
{
    http_response_code($status);
    header('Content-Type: application/json');
    exit(json_encode((object) $data));
}

beacon_require_same_origin_post();
if (!str_starts_with($_SERVER['CONTENT_TYPE'] ?? '', 'application/json')) answer(415, ['error' => 'JSON only']);
$request = beacon_read_json(MAX_BODY);
$token = is_string($request['token'] ?? null) ? $request['token'] : '';
$key = is_string($request['key'] ?? null) ? $request['key'] : '';
$action = $request['action'] ?? '';
if (!in_array($action, ['save', 'delete'], true)) answer(400, ['error' => 'Bad request']);

$dir = calendar_dir();
$lock = $dir !== '' ? beacon_lock($dir) : null;
if (!$lock) answer(503, ['error' => 'Not available right now']);
$isNew = $action === 'save' && $token === '';
$isAllowed = beacon_within_limits($dir, 'calendar', CALENDAR_CAP, CALENDAR_CLIENT_CAP)
    && (!$isNew || beacon_within_limits($dir, 'new', NEW_CALENDAR_CAP, CALENDAR_CLIENT_CAP));
beacon_unlock($lock);
if (!$isAllowed) answer(429, ['error' => 'Too many requests']);

if (!$isNew) {
    $saved = load_calendar($token);
    if (!$saved) answer(404, ['error' => 'No such calendar']);
    if (!hash_equals($saved['key'], hash('sha256', $key))) answer(403, ['error' => 'Not allowed']);
}
if ($action === 'delete') {
    if (!@unlink(calendar_path($token))) answer(503, ['error' => 'Not available right now']);
    answer(200, []);
}
if ($isNew) {
    $token = bin2hex(random_bytes(16));
    $key = bin2hex(random_bytes(16));
    if (random_int(1, 20) === 1) delete_unused_calendars();
}
$calendar = clean_calendar($request);
if (!save_calendar($token, $key, $calendar)) answer(503, ['error' => 'Not available right now']);
$dates = calendar_dates($calendar);
answer(200, ['token' => $token, 'key' => $key, 'dates' => count($dates['dates']), 'total' => $dates['total'], 'atPlaces' => $dates['atPlaces']]);
