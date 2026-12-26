<?php
/** The 1200x630 picture a shared link shows: name, date and place. index.php sets $kind and $id. */
declare(strict_types=1);
if (!isset($kind)) { http_response_code(404); exit; }

const WIDTH = 1200, HEIGHT = 630, LEFT = 72;
const FONTS = __DIR__ . '/fonts';

$event = $kind === 'event' ? find_event($id) : null;
$venue = $event ? find_venue($event['venue']) : ($kind === 'venue' ? find_venue($id) : null);
if (!$event && !$venue) { header('Location: /images/share-card.png', true, 302); exit; }

$image = imagecreatetruecolor(WIDTH, HEIGHT);
$color = function (string $hex, float $strength = 1) use ($image): int { // mixed into the background, which is #171717
    [$r, $g, $b] = array_map(fn($part) => (int) round(hexdec($part) * $strength + 0x17 * (1 - $strength)), str_split(ltrim($hex, '#'), 2));
    return imagecolorallocate($image, $r, $g, $b);
};
$accent = city('colors')[$event['category'] ?? 'Other'][0];
imagefill($image, 0, 0, $color('#171717'));
imagefilledrectangle($image, 0, 0, 13, HEIGHT, $color($accent));

// The icon on its disc, as on the map. Circles are drawn large and scaled down: GD has no smooth ones.
$disc = 236; $x = WIDTH - LEFT - $disc; $y = 72;
$big = imagecreatetruecolor($disc * 4, $disc * 4);
imagefill($big, 0, 0, imagecolorallocate($big, 0x17, 0x17, 0x17));
[$r, $g, $b] = array_map('hexdec', str_split(ltrim($accent, '#'), 2));
imagefilledellipse($big, $disc * 2, $disc * 2, $disc * 4 - 4, $disc * 4 - 4, imagecolorallocate($big, $r, $g, $b));
imagefilledellipse($big, $disc * 2, $disc * 2, $disc * 4 - 44, $disc * 4 - 44, imagecolorallocate($big, 0x22, 0x22, 0x22));
imagecopyresampled($image, $big, $x, $y, 0, 0, $disc, $disc, $disc * 4, $disc * 4);
$icon = @imagecreatefrompng(DATA . '/icons/' . pathinfo($event['icon'] ?? $venue['icon'], PATHINFO_FILENAME) . '.png');
if ($icon) imagecopyresampled($image, $icon, $x + 48, $y + 48, 0, 0, $disc - 96, $disc - 96, imagesx($icon), imagesy($icon));

$width = fn(string $text, string $font, float $size): float => abs(imagettfbbox($size, 0, FONTS . "/$font.ttf", $text)[2]);
/** Text broken into lines that fit; null when it needs more than $most. */
$wrap = function (string $text, string $font, float $size, int $limit, int $most) use ($width): ?array {
    $lines = [''];
    foreach (preg_split('~\s+~u', $text) as $word) {
        $longer = trim(end($lines) . ' ' . $word);
        if ($width($longer, $font, $size) <= $limit) $lines[array_key_last($lines)] = $longer;
        elseif (count($lines) === $most || $width($word, $font, $size) > $limit) return null;
        else $lines[] = $word;
    }
    return $lines;
};
$write = fn(string $text, string $font, float $size, float $y, int $ink) => imagettftext($image, $size, 0, LEFT, (int) $y, $ink, FONTS . "/$font.ttf", $text);
// Inter has no emoji or CJK: what it can't draw is left out instead of shown as boxes
$drawable = fn(string $text) => trim(preg_replace('/[^\p{Latin}\p{Greek}\p{Cyrillic}\p{N}\p{P}\p{Z}$+<=>^`|~°©®™]/u', '', plain($text)) ?? '');

$title = $drawable($event['name'] ?? $venue['name']) ?: city('name');
$limit = WIDTH - 2 * LEFT - $disc - 48;
foreach ([76, 66, 58, 50, 43, 36] as $size) if ($lines = $wrap($title, 'bold', $size, $limit, $size > 50 ? 3 : 4)) break;
$lines ??= $wrap(shorten($title, 70), 'bold', 36, $limit, 4) ?? [mb_substr($title, 0, 24) . '…'];
$y = 72 + $size;
foreach ($lines as $line) { $write($line, 'bold', $size, $y, $color('#eeeeee')); $y += $size * 1.42; }

// Dates are absolute: previews are cached by the apps that show them
$next = $event ? next_date(upcoming($event['dates'])) : null;
$count = $venue && !$event ? count(array_filter($venue['events'], fn($e) => upcoming($e['dates']))) : 0;
$when = $event ? ($next ? date_line($next) : 'This event is over') : ($count === 1 ? '1 upcoming event' : "$count upcoming events");
$where = $event && is_online_only($event) ? 'Online' : ($venue ? $drawable($event ? $venue['name'] : $venue['address']) : '');
$fit = function (string $text, string $font, float $size) use ($width): string {
    for ($length = 70; $length > 10 && $width($text, $font, $size) > WIDTH - 2 * LEFT; $length -= 4) $text = shorten($text, $length);
    return $text;
};
$write($fit($when, 'bold', 34), 'bold', 34, 462, $color($accent));
if ($where !== '') $write($fit($where, 'medium', 28), 'medium', 28, 514, $color('#dddddd'));
$write(city('domain'), 'medium', 22, HEIGHT - 44, $color('#9a9a9a'));

header('Content-Type: image/png');
header('Cache-Control: public, max-age=3600');
imagepng($image, null, 9);
