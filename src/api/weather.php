<?php
/**
 * The weather in the city now, for src/js/ui/weather.js.
 *
 * GET /api/weather.php → { "temperature": 38.2, "unit": "F", "code": 3, "day": true, "at": 1798225200 }
 * `code` is a WMO weather code. 204 when there is nothing recent to tell.
 *
 * The place comes from weather_config.json, which build.js writes from the city config, never
 * from the request. This server asks Open-Meteo at most once every FRESH_SECONDS, whoever is
 * looking, so visitors' browsers never contact it and nothing about them is passed on.
 * The answer is kept in <parent of DOCUMENT_ROOT>/weather (FOMO_WEATHER_DIR overrides).
 */

require __DIR__ . '/beacon_lib.php';

const FRESH_SECONDS = 600;       // Open-Meteo updates every 15 minutes
const USABLE_SECONDS = 7200;     // older than this, no weather is better than wrong weather
const RETRY_SECONDS = 120;       // after a failure
const TIMEOUT_SECONDS = 4;

/** Ask Open-Meteo. Null for anything but a complete answer. */
function weather_fetch($place) {
    $base = getenv('FOMO_WEATHER_URL') ?: 'https://api.open-meteo.com/v1/forecast';
    $url = $base . '?' . http_build_query([
        'latitude' => $place['latitude'],
        'longitude' => $place['longitude'],
        'current' => 'temperature_2m,weather_code,is_day',
        'temperature_unit' => $place['unit'],
    ]);
    $curl = curl_init($url);
    curl_setopt_array($curl, [
        CURLOPT_RETURNTRANSFER => true,
        CURLOPT_CONNECTTIMEOUT => TIMEOUT_SECONDS,
        CURLOPT_TIMEOUT => TIMEOUT_SECONDS,
        CURLOPT_USERAGENT => 'events-map-weather/1.0',
    ]);
    $body = curl_exec($curl);
    $status = curl_getinfo($curl, CURLINFO_RESPONSE_CODE);
    $now = $status === 200 ? (json_decode((string)$body, true)['current'] ?? null) : null;
    if (!is_array($now) || !is_numeric($now['temperature_2m'] ?? null) || !is_int($now['weather_code'] ?? null)) return null;
    return [
        'temperature' => (float)$now['temperature_2m'],
        'unit' => $place['unit'] === 'celsius' ? 'C' : 'F',
        'code' => $now['weather_code'],
        'day' => (bool)($now['is_day'] ?? 1),
        'at' => time(),
    ];
}

function weather_age($state) {
    return time() - ($state['weather']['at'] ?? 0);
}

if (!in_array($_SERVER['REQUEST_METHOD'], ['GET', 'HEAD'], true)) {
    http_response_code(405);
    exit;
}

ini_set('serialize_precision', '-1'); // 37.8, not 37.7999999999999971578, whatever the host's php.ini says
$place = beacon_read_state(__DIR__ . '/weather_config.json', []);
$dir = $place ? beacon_data_dir('FOMO_WEATHER_DIR', 'weather') : '';
$state = $dir !== '' ? beacon_read_state("$dir/now.json", []) : [];

if ($dir !== '' && weather_age($state) >= FRESH_SECONDS && time() - ($state['failed'] ?? 0) >= RETRY_SECONDS) {
    // One request asks; the others answer at once with what there is.
    $lock = @fopen("$dir/.lock", 'c');
    if ($lock && flock($lock, LOCK_EX | LOCK_NB)) {
        $state = beacon_read_state("$dir/now.json", []); // another request may just have finished
        if (weather_age($state) >= FRESH_SECONDS) {
            $weather = weather_fetch($place);
            $state = $weather ? ['weather' => $weather] : ['failed' => time()] + $state;
            beacon_write_state("$dir/now.json", $state);
        }
        beacon_unlock($lock);
    }
}

if (weather_age($state) >= USABLE_SECONDS) {
    header('Cache-Control: no-store');
    http_response_code(204);
    exit;
}
header('Content-Type: application/json');
header('Cache-Control: public, max-age=300');
echo json_encode($state['weather']);
