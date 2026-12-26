<?php
// For PHP's built-in server: applies the RewriteRules of the site's own .htaccess that serve or refuse
// a file (no conditions, no redirects), so that tests and local runs go through the real rules.
//   php -S localhost:8000 -t dist pipeline/tests/pages_router.php
$root = $_SERVER['DOCUMENT_ROOT'];
$path = ltrim(rawurldecode(parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH) ?: ''), '/');
$hasCondition = false;
foreach (file("$root/.htaccess", FILE_IGNORE_NEW_LINES) as $line) {
    if (preg_match('~^\s*RewriteCond\s~', $line)) $hasCondition = true;
    if (!preg_match('~^\s*RewriteRule\s+(\S+)\s+(\S+)\s+\[([^\]]*)\]~', $line, $m)) continue;
    [, $pattern, $target, $flags] = $m;
    $applies = !$hasCondition && !str_contains($flags, 'R=') && preg_match('~' . str_replace('~', '\~', $pattern) . '~', $path);
    $hasCondition = false;
    if (!$applies) continue;
    if ($target === '-') { http_response_code(403); return true; }
    require "$root/$target";
    return true;
}
return false;
