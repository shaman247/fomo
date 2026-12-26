<?php
/**
 * A lat/lng box from the city config, for the PHP command-line helpers (PHP has no YAML parser here).
 *
 * city_box('bbox') reads the block under that key in config/<FOMO_CITY>.yaml:
 *   bbox:
 *     min_lat: 39.50
 *     max_lat: 42.30
 *     min_lng: -74.90
 *     max_lng: -71.75
 * Returns those four numbers by name, or null when the city defines no such box.
 */
function city_box($key) {
    $path = __DIR__ . '/../config/' . (getenv('FOMO_CITY') ?: 'nyc') . '.yaml';
    $yaml = file_get_contents($path);
    if ($yaml === false || !preg_match("/^( *)$key:[^\n]*\n((?:\\1 +[^\n]*\n| *\r?\n)+)/m", $yaml, $block)) return null;
    $box = [];
    foreach (['min_lat', 'max_lat', 'min_lng', 'max_lng'] as $edge) {
        if (!preg_match("/^ *$edge: *(-?[\d.]+)/m", $block[2], $number)) return null;
        $box[$edge] = (float)$number[1];
    }
    return $box;
}

function in_city_box($box, $lat, $lng) {
    return $lat >= $box['min_lat'] && $lat <= $box['max_lat'] && $lng >= $box['min_lng'] && $lng <= $box['max_lng'];
}
