<?php
/** What every page starts and ends with (page.php, list.php). Defines functions only; needs lib.php. */
declare(strict_types=1);

function versioned(string $file): string { return "/pages/$file?v=" . substr(md5_file(__DIR__ . "/$file"), 0, 8); } // cached for a year

function svg(string $name): string
{
    $paths = ['out' => '<path d="M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
        'pin' => '<path d="M20 10c0 6-8 12-8 12s-8-6-8-12a8 8 0 0 1 16 0Z"/><circle cx="12" cy="10" r="3"/>',
        'calendar' => '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
        'share' => '<path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13"/>'];
    return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' . $paths[$name] . '</svg>';
}

/**
 * Up to and with <main>. $page: title, summary, heading (in link previews), picture, alt, map (address), mapText;
 * optional: canonical, noindex, json (the same as data), data (schema.org), style (of the body).
 */
function frame_top(array $page): void
{
    $name = city('name');
    header('Content-Type: text/html; charset=UTF-8');
    header('Cache-Control: public, max-age=300');
?>
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title><?= h($page['title']) ?></title>
<meta name="description" content="<?= h($page['summary']) ?>">
<?php if (isset($page['canonical'])): ?>
<link rel="canonical" href="<?= h($page['canonical']) ?>">
<?php endif; if (!empty($page['noindex'])): ?>
<meta name="robots" content="noindex">
<?php endif; if (isset($page['json'])): ?>
<link rel="alternate" type="application/json" href="<?= h($page['json']) ?>">
<?php endif; ?>
<meta property="og:type" content="website">
<meta property="og:site_name" content="<?= h($name) ?>">
<meta property="og:title" content="<?= h($page['heading']) ?>">
<meta property="og:description" content="<?= h($page['summary']) ?>">
<meta property="og:url" content="<?= h($page['canonical'] ?? site_url() . '/') ?>">
<meta property="og:image" content="<?= h($page['picture']) ?>">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="<?= h($page['alt']) ?>">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" href="/images/torch.svg" type="image/svg+xml">
<link rel="stylesheet" href="<?= h(versioned('page.css')) ?>">
<script>document.documentElement.dataset.theme = (() => { try { return localStorage.getItem('theme'); } catch { return null; } })() || 'dark';</script>
<?php if (!empty($page['data'])): ?>
<script type="application/ld+json"><?= json_encode($page['data'], JSON_HEX_TAG | JSON_HEX_AMP | JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE) ?></script>
<?php endif; ?>
</head>
<body<?= isset($page['style']) ? ' style="' . h($page['style']) . '"' : '' ?>>
<header><a class="home" href="/"><img src="/images/torch.svg" alt="" width="24" height="24"><?= h($name) ?></a><a class="action" href="<?= h($page['map']) ?>"><?= svg('pin') ?><?= h($page['mapText']) ?></a></header>
<main>
<?php
}

function frame_end(): void
{
?>
</main>
<footer><p><?= h(city('name')) ?> collects events automatically from many websites. Check the event’s own site before you go.</p><p><a href="/events">Browse events</a> · <a href="/about.html">About</a> · <a href="/privacy.html">Privacy</a> · <a href="/feedback">Report a problem</a></p></footer>
<script src="<?= h(versioned('page.js')) ?>" defer></script>
</body>
</html>
<?php
}
