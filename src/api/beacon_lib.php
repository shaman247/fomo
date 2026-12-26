<?php
/**
 * Shared helpers for the public POST endpoints (client_errors.php, analytics.php,
 * feedback.php): same-origin POST checks, bounded JSON bodies, URL scrubbing,
 * the private data directory outside the web root, an exclusive lock, and hourly caps.
 * Defines functions only; requesting it directly returns 404.
 */

if (realpath($_SERVER['SCRIPT_FILENAME'] ?? '') === __FILE__) {
    http_response_code(404);
    exit;
}

/** Allow only same-origin POSTs; exits with 405/403 otherwise. */
function beacon_require_same_origin_post() {
    header('Cache-Control: no-store');
    if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
        http_response_code(405);
        exit;
    }
    // Beacons are same-origin; refuse cross-site posts when the browser says so.
    $origin = $_SERVER['HTTP_ORIGIN'] ?? '';
    $host = strtolower(preg_replace('/:\d+$/', '', $_SERVER['HTTP_HOST'] ?? ''));
    if ($origin !== '' && $origin !== 'null' && strtolower((string)parse_url($origin, PHP_URL_HOST)) !== $host) {
        http_response_code(403);
        exit;
    }
}

/** Decode a JSON object body of at most $maxBytes; exits with 413/400 otherwise. */
function beacon_read_json($maxBytes) {
    $raw = file_get_contents('php://input', false, null, 0, $maxBytes + 1);
    if ($raw === false || strlen($raw) > $maxBytes) {
        http_response_code(413);
        exit;
    }
    $data = json_decode($raw, true);
    if (!is_array($data)) {
        http_response_code(400);
        exit;
    }
    return $data;
}

/** Cut any URL to its file name (keeping :line:col), strip control chars, truncate. */
function beacon_clean_text($value, $max, $multiline = false) {
    if (!is_string($value)) return '';
    $value = preg_replace_callback('~\b(?:https?|file|blob|webpack|[a-z]+-extension)://[^\s()\'"<>]*~i', function ($m) {
        $url = $m[0];
        $suffix = preg_match('/[?#].*?((?::\d+){1,2})$/', $url, $pos) ? $pos[1] : '';
        $url = preg_replace('/[?#].*$/', '', $url) . $suffix;
        return substr($url, strrpos($url, '/') + 1);
    }, $value);
    $value = preg_replace($multiline ? '/[^\P{C}\n]+/u' : '/\p{C}+/u', ' ', $value) ?? '';
    return mb_substr($value, 0, $max);
}

/**
 * The beacon's private directory: $envVar if set, else <parent of DOCUMENT_ROOT>/$name.
 * Returns '' when it can't be created (callers then drop the beacon silently).
 */
function beacon_data_dir($envVar, $name) {
    $docRoot = rtrim($_SERVER['DOCUMENT_ROOT'] ?? '', '/');
    $dir = getenv($envVar) ?: ($docRoot !== '' ? dirname($docRoot) . '/' . $name : '');
    if ($dir === '' || (!is_dir($dir) && !@mkdir($dir, 0700, true))) {
        error_log("beacon: data directory for $name unavailable");
        return '';
    }
    return $dir;
}

/** Take the directory's exclusive lock; returns the handle, or null. Release with beacon_unlock(). */
function beacon_lock($dir) {
    $lock = @fopen("$dir/.lock", 'c');
    if (!$lock || !flock($lock, LOCK_EX)) return null;
    return $lock;
}

function beacon_unlock($lock) {
    flock($lock, LOCK_UN);
    fclose($lock);
}

/** Read a JSON state file, or $default when missing/corrupt. */
function beacon_read_state($path, $default) {
    $state = json_decode((string)@file_get_contents($path), true);
    return is_array($state) ? $state : $default;
}

/** Write a JSON state file atomically (temp file + rename). */
function beacon_write_state($path, $state) {
    $tmp = $path . '.tmp';
    if (@file_put_contents($tmp, json_encode($state, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE)) !== false) {
        @rename($tmp, $path);
    }
}

/**
 * Count this request against hourly caps in $dir/ratelimit.json. Call while holding
 * beacon_lock(). False (and nothing counted) once $class has $classCap requests this
 * hour or this client has $clientCap.
 *
 * A client is a hash of the address with a random salt, and an IPv6 client is its /64,
 * which one device can walk through freely. The salt and the hashes are replaced every
 * hour. The user agent is left out: a script can send a new one with every request.
 */
function beacon_within_limits($dir, $class, $classCap, $clientCap) {
    $path = "$dir/ratelimit.json";
    $hour = gmdate('YmdH');
    $state = beacon_read_state($path, []);
    if (($state['hour'] ?? '') !== $hour || !is_string($state['salt'] ?? null)
            || !is_array($state['totals'] ?? null) || !is_array($state['clients'] ?? null)) {
        $state = ['hour' => $hour, 'salt' => bin2hex(random_bytes(16)), 'totals' => [], 'clients' => []];
    }
    $address = (string)@inet_pton($_SERVER['REMOTE_ADDR'] ?? '');
    if (strlen($address) === 16) $address = substr($address, 0, 8);
    $client = substr(hash('sha256', $state['salt'] . $address), 0, 16);
    $total = $state['totals'][$class] ?? 0;
    $count = $state['clients'][$client] ?? 0;
    if ($total >= $classCap || $count >= $clientCap) return false;
    $state['totals'][$class] = $total + 1;
    $state['clients'][$client] = $count + 1;
    beacon_write_state($path, $state);
    return true;
}

/** $value when it is a string matching $pattern, else $fallback. */
function beacon_pick($value, $pattern, $fallback = '') {
    return is_string($value) && preg_match($pattern, $value) ? $value : $fallback;
}

/** Width of a "WxH" string, or 0. */
function beacon_width($size) {
    return is_string($size) && preg_match('/^(\d{1,5})x\d{1,5}$/', $size, $m) ? (int)$m[1] : 0;
}

/**
 * Classify a beacon's sender as real or automated traffic. Both are kept;
 * callers store automated traffic separately so it can't skew real numbers.
 *
 * Automated means: no user agent; a crawler/headless/tool user agent; a browser
 * under automation (navigator.webdriver); or a phone user agent with a viewport
 * or screen wider than any phone, which is what link-preview and screenshot
 * renderers that borrow an iPhone UA look like (1920x1080 at DPR 3).
 * scripts/client_errors.py mirrors this to classify older log lines; keep the
 * two in step.
 *
 * @return array [$class ('real'|'automated'), $reason ('' for real)]
 */
function beacon_traffic($ua, $data) {
    if ($ua === '') return ['automated', 'no-ua'];
    if (preg_match('/(?<!cu)bot\b|bot\/|crawl|spider|slurp|headless|lighthouse|phantomjs|puppeteer|playwright|selenium|python|curl|wget|httpclient|preview|facebookexternalhit|bytespider/i', $ua)) {
        return ['automated', 'bot-ua'];
    }
    if (($data['wd'] ?? false) === true) return ['automated', 'webdriver'];
    $phone = preg_match('/iPhone|iPod/', $ua) || preg_match('/Android.*Mobile/', $ua);
    $widest = max(beacon_width($data['viewport'] ?? ''), beacon_width($data['screen'] ?? ''));
    if ($phone && $widest >= 1024) return ['automated', 'phone-ua-desktop-size'];
    return ['real', ''];
}
