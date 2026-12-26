#!/usr/bin/env php
<?php
/**
 * Add new locations to the local database
 *
 * Usage:
 *   php scripts/add_locations.php                    # Add to local database
 *   php scripts/add_locations.php --dry-run         # Show what would be added
 *
 * Edit the $new_locations array below to specify locations to add.
 *
 * CLEANUP: After a successful run, REMOVE the entries you just added from
 * $new_locations so the array stays empty between sessions. Stale entries
 * clutter dry-runs (everything reports "already exists") and obscure the
 * next addition. Re-running with the same entries is a no-op, but they
 * should still be deleted as part of finishing the task.
 *
 * Each location is saved whole or not at all. The exit status is 1 if any entry was
 * refused or failed. Coordinates are not looked up here: get them with /geocode.
 */

require_once __DIR__ . '/city_box.php';


// ============================================================================
// EDIT THIS ARRAY TO ADD NEW LOCATIONS
// ============================================================================
$new_locations = [
];


// Load .env file
function load_env($path) {
    if (!file_exists($path)) return;
    $lines = file($path, FILE_IGNORE_NEW_LINES | FILE_SKIP_EMPTY_LINES);
    foreach ($lines as $line) {
        if (strpos(trim($line), '#') === 0) continue;
        if (strpos($line, '=') === false) continue;
        list($name, $value) = explode('=', $line, 2);
        $name = trim($name);
        $value = trim($value, " \t\n\r\0\x0B\"'");
        if (!getenv($name)) putenv("$name=$value");
    }
}
load_env(__DIR__ . '/../.env');

/**
 * True if $emoji is a country-flag emoji (a pair of Unicode regional-indicator
 * symbols, U+1F1E6–U+1F1FF). These have no glyphs in Windows' system emoji
 * font, so a non-flag 'alt_emoji' fallback is required — see schema.sql and
 * Utils.resolveDisplayEmoji in the frontend.
 */
function is_country_flag_emoji($emoji) {
    if ($emoji === null || $emoji === '') return false;
    $chars = preg_split('//u', $emoji, -1, PREG_SPLIT_NO_EMPTY);
    if (count($chars) < 2) return false;
    foreach ($chars as $ch) {
        $cp = mb_ord($ch, 'UTF-8');
        if ($cp === false || $cp < 0x1F1E6 || $cp > 0x1F1FF) return false;
    }
    return true;
}

$config = [
    'local' => [
        'host' => 'localhost',
        'port' => 3306,
        'dbname' => 'fomo',
        'user' => 'root',
        'password' => '',
    ],
];

// ============================================================================
// SCRIPT LOGIC (no need to edit below)
// ============================================================================

// Parse command line arguments
$is_dry_run = in_array('--dry-run', $argv) || in_array('-n', $argv);
$show_help = in_array('--help', $argv) || in_array('-h', $argv);

if ($show_help) {
    echo <<<HELP
Add new locations to the database

Usage:
  php scripts/add_locations.php [options]

Options:
  --dry-run, -n       Show what would be added without making changes
  --help, -h          Show this help message

Instructions:
  1. Edit the \$new_locations array at the top of this script
  2. Run with --dry-run first to verify
  3. Run without --dry-run to actually add the locations

Example location entry:
  [
      'name' => 'The Blue Note',
      'short_name' => 'Blue Note',        // Optional: shorter display name
      'very_short_name' => 'Blue Note',   // Optional: for the tightest labels
      'description' => 'Legendary jazz club...',  // Required
      'address' => '131 W 3rd St, New York, NY 10012',
      'lat' => 40.7308,
      'lng' => -74.0005,
      'outside_region' => true,           // Optional: a reviewed place outside the city config's bbox,
                                          // which is refused otherwise
      'emoji' => '🎷',
      'alt_emoji' => '🎵',                // Optional, but REQUIRED if 'emoji' is a country flag
                                          //   (flags don't render on Windows — see schema.sql)
      'generic_location' => 1,            // Optional, default 0. 1 = a neighborhood /
                                          //   borough / park fallback pin, not a venue.
      'distinct_from_location_ids' => [], // Reviewed separate businesses at the same address.
                                          // Name/alias duplicate checks still apply.
      'tags' => ['Jazz Club', 'Jazz', 'Greenwich Village'],  // Required: the venue type first. Parent
                                          // tags (Music Venue, Manhattan) are added for you.
      'alternate_names' => [              // Extra names the matcher resolves to this location.
                                          // [] if it has none; leaving the key out prints a warning.
          'Blue Note Jazz Club',                          // global alternate (website_id = NULL)
          ['name' => 'The Blue Note', 'website_id' => 42],  // scoped to one website
      ],
  ]

Note: Instagram handles are stored separately in the instagram_accounts table.
Use location_instagram junction table to link locations to Instagram accounts.

HELP;
    exit(0);
}

$env = 'local';
$db_config = $config[$env];

echo "=== Add Locations Script ===\n";
echo "Target: " . strtoupper($env) . " database\n";
echo "Mode: " . ($is_dry_run ? "DRY RUN (no changes will be made)" : "LIVE") . "\n";
echo "\n";

if (empty($new_locations)) {
    echo "No locations to add. Edit the \$new_locations array in this script.\n";
    exit(0);
}

echo "Locations to add: " . count($new_locations) . "\n\n";

// Every key an entry may have. Anything else is refused: a typo, or a column this script
// doesn't set, would otherwise be dropped without a word.
const LOCATION_KEYS = ['name', 'short_name', 'very_short_name', 'description', 'address', 'lat', 'lng', 'outside_region',
                       'emoji', 'alt_emoji', 'generic_location', 'distinct_from_location_ids', 'tags', 'alternate_names'];

// Validate locations before connecting
$errors = [];
$warnings = [];
$box = city_box('bbox');
foreach ($new_locations as $i => $loc) {
    $idx = $i + 1;
    $label = "Location #$idx (" . ($loc['name'] ?? '') . ")";
    if ($unknown = array_diff(array_keys($loc), LOCATION_KEYS)) {
        $errors[] = "$label: unknown key(s): " . implode(', ', $unknown);
    }
    foreach (['description', 'tags'] as $key) {
        if (empty($loc[$key])) $errors[] = "$label: '$key' is required";
    }
    if (empty($loc['address'])) $warnings[] = "$label: no 'address'";
    if (!isset($loc['alternate_names'])) $warnings[] = "$label: no 'alternate_names' (use [] if it has none)";
    if ($box && empty($loc['outside_region']) && is_numeric($loc['lat'] ?? null) && is_numeric($loc['lng'] ?? null)
            && !in_city_box($box, $loc['lat'], $loc['lng'])) {
        $errors[] = "$label: {$loc['lat']}, {$loc['lng']} is outside the region. " . (in_city_box($box, $loc['lng'], $loc['lat'])
            ? "'lat' and 'lng' look swapped." : "Check it, or add 'outside_region' => true if the place really is there.");
    }
    if (empty($loc['name'])) {
        $errors[] = "Location #$idx: 'name' is required";
    }
    if (!isset($loc['lat']) || !is_numeric($loc['lat'])) {
        $errors[] = "$label: 'lat' must be a number";
    }
    if (!isset($loc['lng']) || !is_numeric($loc['lng'])) {
        $errors[] = "$label: 'lng' must be a number";
    }
    if (empty($loc['emoji'])) {
        $errors[] = "$label: 'emoji' is required";
    } elseif (is_country_flag_emoji($loc['emoji']) && empty($loc['alt_emoji'])) {
        // Country-flag emoji have no glyphs in Windows' system emoji font, so
        // they render as two letter boxes. Require a non-flag 'alt_emoji' the
        // frontend swaps in on Windows (see Utils.resolveDisplayEmoji).
        $errors[] = "$label: 'emoji' is a country flag ({$loc['emoji']}), which doesn't render on Windows. Add an 'alt_emoji' fallback (e.g. a venue-type emoji like 🍽️ or 🏛️).";
    }
}

foreach ($warnings as $warning) {
    echo "  WARNING: $warning\n";
}

if (!empty($errors)) {
    echo "Validation errors:\n";
    foreach ($errors as $error) {
        echo "  - $error\n";
    }
    exit(1);
}

// Connect to database directly (local)
$port = $db_config['port'] ?? 3306;
try {
    $dsn = "mysql:host={$db_config['host']};port={$port};dbname={$db_config['dbname']};charset=utf8mb4";
    $pdo = new PDO($dsn, $db_config['user'], $db_config['password'], [
        PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
        PDO::MYSQL_ATTR_INIT_COMMAND => "SET NAMES utf8mb4"
    ]);
    echo "Connected to $env database\n\n";
} catch (PDOException $e) {
    echo "Connection failed: " . $e->getMessage() . "\n";
    exit(1);
}

// Helper functions for database operations

// Collapse a name to lowercase alphanumerics so punctuation/spacing differences
// don't hide a duplicate (e.g. "Q.E.D." == "QED", "QED Astoria" == "qed astoria").
function normalize_loc_name($s) {
    return preg_replace('/[^a-z0-9]/', '', strtolower((string)($s ?? '')));
}

// Detect whether a location entry duplicates an existing one. Matches on, in order:
//   1. normalized name vs every existing location name,
//   2. normalized name (or any of the entry's alternate names) vs every existing
//      GLOBAL (website_id IS NULL) alternate name AND existing location name,
//   3. identical street address.
// Returns ['id' => int, 'reason' => string] or null. Exact-name-only matching used
// to miss real dupes (a new "QED Astoria" sailed past the existing "Q.E.D." at the
// same address that even carried "QED Astoria" as an alternate name).
//
// Website-SCOPED alternate names (website_id IS NOT NULL) are deliberately ignored
// here. A scoped alternate only claims that name for one website's extractions —
// it says nothing about the name globally — so it must not block creating a new,
// globally-named location. This blocked the "Far Rockaway" and "Broad Channel"
// neighborhood generics (2026-08-19): both names were scoped alternates of website
// 172's library branches, and 5 events fell back to the generic Queens location.
function check_exists_pdo($pdo, $loc) {
    // Backward-compat: allow being called with a bare name string.
    if (!is_array($loc)) {
        $loc = ['name' => $loc];
    }

    // Every name this entry could be known by.
    $candidates = [$loc['name'] ?? ''];
    foreach (($loc['alternate_names'] ?? []) as $alt) {
        $candidates[] = is_array($alt) ? ($alt['name'] ?? '') : $alt;
    }
    $norm_candidates = array_values(array_filter(array_map('normalize_loc_name', $candidates)));

    // 1 + 2a. Against existing location names.
    foreach ($pdo->query("SELECT id, name FROM locations")->fetchAll(PDO::FETCH_ASSOC) as $r) {
        if (in_array(normalize_loc_name($r['name']), $norm_candidates, true)) {
            return ['id' => $r['id'], 'reason' => "name matches existing location \"{$r['name']}\""];
        }
    }

    // 2b. Against existing GLOBAL alternate names only — see the note above on
    //     why website-scoped alternates don't count as duplicates.
    foreach ($pdo->query("SELECT location_id, alternate_name FROM location_alternate_names WHERE website_id IS NULL")->fetchAll(PDO::FETCH_ASSOC) as $r) {
        if (in_array(normalize_loc_name($r['alternate_name']), $norm_candidates, true)) {
            return ['id' => $r['location_id'], 'reason' => "name matches alternate \"{$r['alternate_name']}\" of location {$r['location_id']}"];
        }
    }

    // 3. Identical address.
    if (!empty($loc['address'])) {
        $stmt = $pdo->prepare("SELECT id, name FROM locations WHERE address = ?");
        $stmt->execute([$loc['address']]);
        $distinct_ids = $loc['distinct_from_location_ids'] ?? [];
        if (!is_array($distinct_ids)) {
            throw new InvalidArgumentException('distinct_from_location_ids must be an array of reviewed location IDs');
        }
        foreach ($stmt->fetchAll(PDO::FETCH_ASSOC) as $row) {
            if (in_array((int)$row['id'], $distinct_ids, true)) continue;
            return ['id' => $row['id'], 'reason' => "address matches existing location \"{$row['name']}\" (ID {$row['id']})"];
        }
    }

    return null;
}

function insert_location_pdo($pdo, $loc) {
    $sql = "INSERT INTO locations (name, short_name, very_short_name, description, address, lat, lng, emoji, alt_emoji, generic_location)
            VALUES (:name, :short_name, :very_short_name, :description, :address, :lat, :lng, :emoji, :alt_emoji, :generic_location)";
    $stmt = $pdo->prepare($sql);
    $stmt->execute([
        ':name' => $loc['name'],
        ':short_name' => $loc['short_name'] ?? null,
        ':very_short_name' => $loc['very_short_name'] ?? null,
        ':description' => $loc['description'] ?? null,
        ':address' => $loc['address'] ?? null,
        ':lat' => $loc['lat'],
        ':lng' => $loc['lng'],
        ':emoji' => $loc['emoji'],
        ':alt_emoji' => $loc['alt_emoji'] ?? null,
        // NOT NULL DEFAULT 0 in the schema: omitting the key keeps a location
        // specific, so existing callers are unaffected. Set 1 for a
        // neighborhood / borough / park row that is a fallback pin rather than
        // a venue — previously this needed a manual follow-up UPDATE.
        ':generic_location' => empty($loc['generic_location']) ? 0 : 1,
    ]);
    return $pdo->lastInsertId();
}

function add_tags_pdo($pdo, $location_id, $tags, $loc) {
    $new_tags = [];
    $existing_tags = [];

    foreach ($tags as $tag_name) {
        // Check if tag exists
        $stmt = $pdo->prepare("SELECT id FROM tags WHERE name = ? AND scope = 'venue'");
        $stmt->execute([$tag_name]);
        $row = $stmt->fetch(PDO::FETCH_ASSOC);

        if ($row) {
            $tag_id = $row['id'];
            $existing_tags[] = $tag_name;
        } else {
            $stmt = $pdo->prepare("INSERT INTO tags (name, type, scope) VALUES (?, 'keyword', 'venue')");
            $stmt->execute([$tag_name]);
            $tag_id = $pdo->lastInsertId();
            $new_tags[] = $tag_name;
        }

        // Link tag to location
        $stmt = $pdo->prepare("INSERT INTO location_tags (location_id, tag_id) VALUES (?, ?)");
        $stmt->execute([$location_id, $tag_id]);
    }

    return ['existing' => $existing_tags, 'new' => $new_tags, 'parents' => add_parent_tags_pdo($pdo, $location_id, $loc)];
}

/**
 * Add every curated ancestor of the location's tags (Jazz Club -> Music Venue -> Performance Space).
 * The site matches a location's stored tags exactly, so a parent that isn't stored is a filter that
 * misses the place. Returns the names added and what to check: towns share names across regions
 * (Hawthorne), so an area tag never brings in a region that contradicts the caller's own region tag
 * or the state in the address.
 */
function add_parent_tags_pdo($pdo, $location_id, $loc) {
    $names = [];
    foreach ($pdo->query("SELECT id, name FROM tags WHERE scope = 'venue' AND type = 'tag'") as $row) $names[$row['id']] = $row['name'];
    $parents = [];
    foreach ($pdo->query("SELECT parent_tag_id p, child_tag_id c FROM tag_hierarchy")->fetchAll(PDO::FETCH_ASSOC) as $edge) {
        if (isset($names[$edge['p']], $names[$edge['c']])) $parents[$edge['c']][] = $edge['p'];
    }
    $ancestors = function ($id) use ($parents) {
        $found = [];
        for ($stack = [$id]; $stack;) {
            foreach ($parents[array_pop($stack)] ?? [] as $p) {
                if (!isset($found[$p])) { $found[$p] = true; $stack[] = $p; }
            }
        }
        return $found;
    };
    $stmt = $pdo->prepare("SELECT tag_id FROM location_tags WHERE location_id = ?");
    $stmt->execute([$location_id]);
    $have = array_fill_keys(array_filter($stmt->fetchAll(PDO::FETCH_COLUMN), fn($id) => isset($names[$id])), true);

    $root = array_search('Neighborhood', $names, true);
    $is_region = fn($id) => $root !== false && in_array($root, $parents[$id] ?? [], false);
    $is_area = fn($id) => $root !== false && ($id == $root || isset($ancestors($id)[$root]));
    $own_regions = array_filter(array_keys($have), $is_region);
    $add = [];
    $warnings = [];
    foreach (array_keys($have) as $id) {
        $up = array_diff_key($ancestors($id), $have, $root === false ? [] : [$root => true]);
        $regions = array_filter(array_keys($up), $is_region);
        if ($regions) {
            $region_names = implode(', ', array_map(fn($r) => $names[$r], $regions));
            if ($own_regions || array_filter($regions, fn($r) => !region_fits_address($pdo, $r, $location_id, $loc['address'] ?? ''))) {
                $warnings[] = "'{$names[$id]}' is a tag in $region_names, which contradicts "
                            . ($own_regions ? 'the region you gave' : "the address {$loc['address']}") . '; its parents were left out';
                continue;
            }
        }
        $add += $up;
    }
    $link = $pdo->prepare("INSERT INTO location_tags (location_id, tag_id) VALUES (?, ?)");
    foreach (array_keys($add) as $id) $link->execute([$location_id, $id]);
    if (empty($loc['generic_location']) && !array_filter(array_keys($have + $add), fn($id) => !$is_area($id))) {
        $warnings[] = 'no venue type: none of its tags is a curated one, so no venue filter shows it (check the spelling)';
    }
    return ['added' => array_map(fn($id) => $names[$id], array_keys($add)), 'warnings' => $warnings];
}

/** False when the address names a state that hardly any other place in the region has. */
function region_fits_address($pdo, $region_id, $location_id, $address) {
    $state = fn($text) => preg_match('/\b([A-Z]{2})\s+\d{5}\b/', $text ?? '', $m) ? $m[1] : null;
    $own = $state($address);
    if ($own === null) return true;
    $stmt = $pdo->prepare("SELECT l.address FROM location_tags lt JOIN locations l ON l.id = lt.location_id
                           WHERE lt.tag_id = ? AND l.id <> ? AND l.address IS NOT NULL");
    $stmt->execute([$region_id, $location_id]);
    $states = array_filter(array_map($state, $stmt->fetchAll(PDO::FETCH_COLUMN)));
    return !$states || count(array_keys($states, $own, true)) >= 0.05 * count($states);
}

function add_alternate_names_pdo($pdo, $location_id, $alt_names) {
    $added = [];

    foreach ($alt_names as $entry) {
        // Each entry is either a plain string (global alternate) or
        // ['name' => '...', 'website_id' => 123] (scoped to one website).
        if (is_array($entry)) {
            $name = $entry['name'] ?? null;
            $website_id = $entry['website_id'] ?? null;
        } else {
            $name = $entry;
            $website_id = null;
        }
        if (empty($name)) continue;

        // Skip if this exact (location, name, scope) alternate already exists.
        // <=> is MySQL's NULL-safe equality so global (NULL) rows match correctly.
        $stmt = $pdo->prepare(
            "SELECT id FROM location_alternate_names
             WHERE location_id = ? AND alternate_name = ? AND website_id <=> ?"
        );
        $stmt->execute([$location_id, $name, $website_id]);
        if ($stmt->fetch(PDO::FETCH_ASSOC)) continue;

        $stmt = $pdo->prepare(
            "INSERT INTO location_alternate_names (location_id, alternate_name, website_id)
             VALUES (?, ?, ?)"
        );
        $stmt->execute([$location_id, $name, $website_id]);
        $added[] = $website_id === null ? $name : "$name (website $website_id)";
    }

    return $added;
}

function get_stats_pdo($pdo) {
    $result = $pdo->query("SELECT COUNT(*) as total, MAX(id) as max_id FROM locations");
    return $result->fetch(PDO::FETCH_ASSOC);
}

// Check for duplicates
$duplicates = [];
foreach ($new_locations as $loc) {
    $match = check_exists_pdo($pdo, $loc);
    if ($match) {
        $duplicates[] = "'{$loc['name']}' — {$match['reason']} (ID: {$match['id']})";
    }
}

if (!empty($duplicates)) {
    echo "Warning - these locations already exist:\n";
    foreach ($duplicates as $dup) {
        echo "  - $dup\n";
    }
    echo "\n";
}

// Process each location
$added = 0;
$skipped = 0;
$failed = 0;

foreach ($new_locations as $loc) {
    // Check if already exists
    $match = check_exists_pdo($pdo, $loc);

    if ($match) {
        echo "  SKIP: {$loc['name']} (already exists — {$match['reason']}, ID: {$match['id']})\n";
        $skipped++;
        continue;
    }

    $tags = $loc['tags'] ?? [];
    $alt_names = $loc['alternate_names'] ?? [];

    if ($is_dry_run) {
        echo "  [DRY RUN] Would add: {$loc['name']} {$loc['emoji']}\n";
        echo "            Address: " . ($loc['address'] ?? 'N/A') . "\n";
        echo "            Coords: {$loc['lat']}, {$loc['lng']}\n";
        if (!empty($loc['generic_location'])) {
            echo "            Generic location: yes\n";
        }
        if (!empty($tags)) {
            echo "            Tags: " . implode(', ', $tags) . "\n";
        }
        if (!empty($alt_names)) {
            $alt_labels = array_map(function ($e) {
                if (is_array($e)) {
                    return ($e['name'] ?? '') . ' (website ' . ($e['website_id'] ?? 'global') . ')';
                }
                return $e;
            }, $alt_names);
            echo "            Alt names: " . implode(', ', $alt_labels) . "\n";
        }
        $added++;
    } else {
        // One transaction per location, and its lines are printed only once it is saved.
        ob_start();
        $pdo->beginTransaction();
        try {
            $new_id = insert_location_pdo($pdo, $loc);

            echo "  ADD: {$loc['name']} {$loc['emoji']} (ID: $new_id)"
                 . (empty($loc['generic_location']) ? '' : ' [generic location]') . "\n";

            // Add tags
            if (!empty($tags)) {
                $tag_result = add_tags_pdo($pdo, $new_id, $tags, $loc);

                if (!empty($tag_result['existing'])) {
                    echo "       Tags (existing): " . implode(', ', $tag_result['existing']) . "\n";
                }
                if (!empty($tag_result['new'])) {
                    echo "       Tags (NEW): " . implode(', ', $tag_result['new']) . "\n";
                }
                if (!empty($tag_result['parents']['added'])) {
                    echo "       Tags (parents added): " . implode(', ', $tag_result['parents']['added']) . "\n";
                }
                foreach ($tag_result['parents']['warnings'] as $warning) echo "       WARNING: $warning\n";
            }

            // Add alternate names
            if (!empty($alt_names)) {
                $alt_result = add_alternate_names_pdo($pdo, $new_id, $alt_names);
                if (!empty($alt_result)) {
                    echo "       Alt names: " . implode(', ', $alt_result) . "\n";
                }
            }

            $pdo->commit();
            ob_end_flush();
            $added++;
        } catch (Exception $e) {
            $pdo->rollBack();
            ob_end_clean();
            echo "  ERROR: {$loc['name']} not added: " . $e->getMessage() . "\n";
            $failed++;
        }
    }
}

echo "\n";
echo "=== Summary ===\n";
echo "Added: $added\n";
echo "Skipped: $skipped\n";
echo "Failed: $failed\n";

if ($is_dry_run && $added > 0) {
    echo "\nRun without --dry-run to actually add these locations.\n";
}

// Show current totals
$stats = get_stats_pdo($pdo);
echo "\nDatabase now has {$stats['total']} locations (max ID: {$stats['max_id']})\n";

exit($failed > 0 ? 1 : 0);
