const esbuild = require('esbuild');
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const yaml = require('yaml');

const SRC = path.join(__dirname, 'src');
// FOMO_DIST builds into a private folder (tests, side-by-side checks). The build empties
// its output folder first, so only a folder under .scratch/ is accepted.
const DIST = path.resolve(__dirname, process.env.FOMO_DIST || 'dist');
if (process.env.FOMO_DIST && !DIST.startsWith(path.join(__dirname, '.scratch') + path.sep)) {
    throw new Error('FOMO_DIST must be a folder under .scratch/');
}
const FLATPICKR_JS = path.join(__dirname, 'node_modules', 'flatpickr', 'dist', 'flatpickr.js');
const FLATPICKR_CSS = path.join(__dirname, 'node_modules', 'flatpickr', 'dist', 'flatpickr.css');

// City/region config (config/<FOMO_CITY>.yaml, default "nyc") — the single source of
// truth shared with the backend. Its `frontend` block is injected into the build.
const FOMO_CITY = process.env.FOMO_CITY || 'nyc';
const CITY_CONFIG_PATH = path.join(__dirname, 'config', `${FOMO_CITY}.yaml`);

// Directories to include in dist/ (everything the server needs). src/admin is not one: it
// works on the local database and is opened from src/admin/.
const ASSET_DIRS = ['data', 'images', 'fonts', 'api', 'vendor', '.well-known'];

// Everything the finished pages load, as a policy that only reports: nothing is blocked, and
// anything outside it shows in the browser console. Inline scripts are listed by hash.
function reportOnlyCsp() {
    const hashes = new Set();
    for (const page of ['index.html', 'about.html', 'privacy.html']) {
        const html = fs.readFileSync(path.join(DIST, page), 'utf8');
        for (const [, body] of html.matchAll(/<script(?![^>]*\ssrc=)[^>]*>([\s\S]*?)<\/script>/g)) {
            // Browsers hash the script after turning CRLF into LF.
            hashes.add(`'sha256-${crypto.createHash('sha256').update(body.replace(/\r\n?/g, '\n')).digest('base64')}'`);
        }
    }
    return [
        "default-src 'self'",
        `script-src 'self' ${[...hashes].join(' ')}`,
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "connect-src 'self' https://api.protomaps.com",
        "worker-src 'self' blob:",
        "form-action 'self'",
    ].join('; ');
}

// Assistant queries must not silently combine files from different exports.
function emitQueryManifest() {
    const dir = path.join(SRC, 'data');
    const manifestPath = path.join(dir, 'manifest.json');
    if (!fs.existsSync(manifestPath)) return;
    const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'));
    const chunks = [...(manifest.days || []).map((_, i) => `day${i}`), ...(manifest.remainderChunks || ['remainder'])];
    const names = new Set(['manifest.json', 'tag_hierarchy.json', 'organizers.json']);
    for (const chunk of chunks) {
        names.add(`events.${chunk}.json`);
        names.add(`events.${chunk}.desc.json`);
        names.add(`locations.${chunk.startsWith('remainder') ? 'remainder' : chunk}.json`);
    }
    const files = {};
    for (const name of [...names].sort()) {
        const file = path.join(dir, name);
        if (fs.existsSync(file)) files[name] = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
    }
    const revision = crypto.createHash('sha256').update(JSON.stringify(files)).digest('hex');
    fs.writeFileSync(path.join(dir, 'query-manifest.json'), JSON.stringify({ version: 1, cityId: FOMO_CITY,
        generatedAt: new Date().toISOString(), sourceExportedAt: manifest.exportedAt || null, revision, files }));
    fs.copyFileSync(path.join(SRC, 'js/query/query.schema.json'), path.join(dir, 'query.schema.json'));
}

// Generated data files are gitignored (the pipeline rewrites them every run). Each has a
// committed `<name>.example.json` fallback so a fresh checkout — with no pipeline export yet —
// still builds a functioning app. Map: live filename -> example filename (both under src/data/).
const EXAMPLE_DATA_FILES = { 'tag_hierarchy.json': 'tag_hierarchy.example.json' };

// Load and validate the full city config (frontend block + shared data like geotags).
function loadCityConfig() {
    const cfg = yaml.parse(fs.readFileSync(CITY_CONFIG_PATH, 'utf8')) || {};
    const fe = cfg.frontend || {};
    if (!fe.map || !fe.map.center) {
        throw new Error(`config/${FOMO_CITY}.yaml is missing a frontend.map.center`);
    }
    if (!fe.filter_roots?.tag?.length || !fe.filter_roots?.venue?.length) {
        throw new Error(`config/${FOMO_CITY}.yaml needs explicit frontend.filter_roots.tag and .venue`);
    }
    if (!fe.theme_color) {
        throw new Error(`config/${FOMO_CITY}.yaml is missing a frontend.theme_color`);
    }
    return cfg;
}

// The frontend fetches data/tags.json at runtime for the geotag picker and to hide
// neighborhood names from event tag displays. Its `geotags` are city data, so they
// live in config/<FOMO_CITY>.yaml (the single source of truth, shared with the
// backend via city_config.py) and are written here at build time rather than
// committed. `bgcolors` is a frontend runtime cache, always emitted empty.
function writeGeneratedTagsJson(cfg) {
    const geotags = cfg.geotags || [];
    const out = path.join(SRC, 'data', 'tags.json');
    fs.writeFileSync(out, JSON.stringify({ geotags, bgcolors: {} }, null, 2) + '\n');
}

// Where api/weather.php asks for the weather: the map's center. A generated file, because PHP
// does not read the YAML. No frontend.weather block, no file, and the endpoint answers 204.
function writeWeatherConfig(fe) {
    const out = path.join(SRC, 'api', 'weather_config.json');
    if (!fe.weather) { fs.rmSync(out, { force: true }); return; }
    const [latitude, longitude] = fe.map.center;
    const unit = fe.weather.unit === 'celsius' ? 'celsius' : 'fahrenheit';
    fs.writeFileSync(out, JSON.stringify({ latitude, longitude, unit }) + '\n');
}

// The city's rail and ferry lines (js/map/transitLines.js), a file of its own beside the
// bundles, named by its content. Returns that name, or '' for a city without the file.
function writeTransitLines(fe) {
    if (!fe.transit) return '';
    const content = fs.readFileSync(path.join(__dirname, 'config', fe.transit));
    const name = `transit.${crypto.createHash('md5').update(content).digest('hex').slice(0, 12)}.json`;
    fs.writeFileSync(path.join(DIST, name), content);
    return name;
}

// Runtime values injected as a window.__CITY__ global at the head of the JS bundle,
// so they're available before any IIFE module evaluates.
function cityPrelude(fe, isDev, transit) {
    const jsSubset = {
        map: {
            center: fe.map.center,
            zoom: fe.map.zoom,
            dot_color: fe.map.dot_color,
        },
        timezone: fe.timezone,
        cityId: FOMO_CITY,
        areaIds: fe.area_ids || {},
        neighborhoodSelector: fe.neighborhood_selector || {},
        venueSelector: fe.venue_selector || {},
        filterRoots: fe.filter_roots || {},
        conditionTags: fe.condition_tags || [],
        domain: fe.domain,
        nativeAppUa: fe.native_app_ua || '',
        weather: Boolean(fe.weather),
        headline: fe.headline || {},
        transit,
        // <meta theme-color> per in-app theme (themeManager.js keeps it in sync).
        themeColors: { dark: fe.theme_color, light: fe.theme_color_light || fe.theme_color },
        // Service worker opt-out: config frontend.sw_enabled: false, or any dev
        // build (dev also emits the self-unregistering sw.js — see emitServiceWorker).
        swEnabled: !isDev && fe.sw_enabled !== false,
    };
    return `;window.__CITY__ = ${JSON.stringify(jsSubset)};\n`;
}

// Version a font or icon URL by content hash. These files keep stable names
// but fonts are served with a 1-year cache (.htaccess) and precached as
// immutable by the SW, and icons land in the SW's cache-first runtime cache,
// so changed bytes (e.g. re-frozen OpenType features) would otherwise never
// reach returning visitors. Used by both the CSS rewrite and the SW manifest
// so the two always agree.
function versionedAssetUrl(relUrl) {
    const p = path.join(SRC, relUrl);
    if (!fs.existsSync(p)) return relUrl;
    const h = crypto.createHash('md5').update(fs.readFileSync(p)).digest('hex').slice(0, 8);
    return `${relUrl}?v=${h}`;
}

// index.html loads MapLibre as several URLs (module, worker, CSS, preload) that
// each carry ?v=<version> to bust the 1-year cache. A partial bump would fetch
// the module twice or pair a new main thread with a cached old worker, so fail
// the build unless every one names the version vendored in src/vendor/.
function checkMaplibreVersion(htmlSource) {
    const banner = fs.readFileSync(path.join(SRC, 'vendor', 'maplibre-gl.mjs'), 'utf8').slice(0, 400);
    const vendored = banner.match(/maplibre-gl-js\/blob\/v([\w.-]+)\//)?.[1];
    const tagged = [...htmlSource.matchAll(/vendor\/maplibre-gl[\w.-]*\?v=([\w.-]+)/g)].map(m => m[1]);
    const stale = tagged.filter(v => v !== vendored);
    if (!vendored || tagged.length === 0 || stale.length) {
        throw new Error(`index.html MapLibre ?v= tags (${tagged.join(', ')}) must all equal the vendored version ${vendored}`);
    }
}

// Home-screen icons, generated by scripts/generate_app_icons.py. index.html
// links the apple-touch-icon; the rest are listed in manifest.webmanifest.
const APPLE_TOUCH_ICON = { src: 'images/apple-touch-icon.png', size: 180 };
const MANIFEST_ICONS = [
    { src: 'images/app-icon-192.png', size: 192, purpose: 'any' },
    { src: 'images/app-icon-512.png', size: 512, purpose: 'any' },
    { src: 'images/app-icon-maskable-512.png', size: 512, purpose: 'maskable' },
];

// Fail the build on a missing icon or one whose PNG header has the wrong size,
// since browsers silently skip a mis-sized icon and fall back to a screenshot.
function checkIconSize({ src, size }) {
    const p = path.join(SRC, src);
    const header = fs.existsSync(p) ? fs.readFileSync(p).subarray(0, 24) : Buffer.alloc(0);
    const isPng = header.length === 24 && header.toString('latin1', 12, 16) === 'IHDR';
    if (!isPng || header.readUInt32BE(16) !== size || header.readUInt32BE(20) !== size) {
        throw new Error(`${src} must be a ${size}x${size} PNG (run scripts/generate_app_icons.py)`);
    }
}

// The web app manifest that makes the site installable. URLs are relative to
// the manifest, so the same file works at the domain root and under XAMPP.
function webManifest(fe) {
    [APPLE_TOUCH_ICON, ...MANIFEST_ICONS].forEach(checkIconSize);
    return JSON.stringify({
        id: './',
        name: fe.site_name,
        short_name: fe.short_name || fe.site_name,
        description: fe.description,
        start_url: './',
        scope: './',
        display: 'standalone',
        background_color: fe.theme_color,
        theme_color: fe.theme_color,
        icons: MANIFEST_ICONS.map(icon => ({
            src: versionedAssetUrl(icon.src),
            sizes: `${icon.size}x${icon.size}`,
            type: 'image/png',
            purpose: icon.purpose,
        })),
    }, null, 2) + '\n';
}

// The logos keep their file names when they are redrawn, so the worker fetches them anew at each install.
const LOGOS = ['images/torch.svg', 'images/logo.svg'];

// Emit dist/sw.js from the src/sw.js template: inject the precache manifest
// (split into immutable hashed/versioned URLs vs unversioned ones the SW must
// revalidate at install) and a version hash so any shell change produces a
// byte-different sw.js → the browser reinstalls the precache. Disabled builds
// (dev, or frontend.sw_enabled: false) emit the same file as a "killer" that
// wipes all SW caches and unregisters itself — the rescue path for a bad SW.
function emitServiceWorker({ htmlSource, manifest, frontend, jsBundleName, cssBundleName, isDev }) {
    const disabled = isDev || frontend.sw_enabled === false;

    // Versioned vendor URLs exactly as index.html references them (?v=…). The
    // MapLibre worker is listed through its setWorkerUrl("vendor/…") argument.
    const vendorUrls = [...new Set(
        [...htmlSource.matchAll(/"(vendor\/[^"]+)"/g)].map(m => m[1])
    )];

    const immutable = [
        jsBundleName,
        cssBundleName,
        ...vendorUrls,
        versionedAssetUrl('fonts/inter/InterVariable.woff2'),
        versionedAssetUrl('fonts/inter/InterVariable-Italic.woff2'),
        'images/trumpet.svg',
    ];
    const revalidate = [
        'index.html',
        'about.html',
        'privacy.html',
        // Unversioned, and browsers re-read it to update an installed app,
        // which would otherwise hit the cache-first runtime cache forever.
        'manifest.webmanifest',
        ...LOGOS,
        'data/map-style-light.json',
        'data/map-style-dark.json',
    ];

    // Version over everything precache-relevant: bundle names cover JS/CSS
    // content; style and logo bytes are hashed directly (they're revalidate-class,
    // so their content doesn't change the manifest itself).
    const versionHash = crypto.createHash('md5');
    versionHash.update(JSON.stringify({ immutable, revalidate, disabled }));
    versionHash.update(htmlSource);
    versionHash.update(manifest);
    for (const file of ['data/map-style-light.json', 'data/map-style-dark.json', ...LOGOS]) {
        const filePath = path.join(SRC, file);
        if (fs.existsSync(filePath)) versionHash.update(fs.readFileSync(filePath));
    }

    const sw = fs.readFileSync(path.join(SRC, 'sw.js'), 'utf8')
        .replace('__SW_VERSION__', versionHash.digest('hex').slice(0, 8))
        .replace('__SW_DISABLED__', String(disabled))
        .replace('__PRECACHE_IMMUTABLE__', JSON.stringify(immutable))
        .replace('__PRECACHE_REVALIDATE__', JSON.stringify(revalidate));
    fs.writeFileSync(path.join(DIST, 'sw.js'), sw);
    return disabled;
}

// Replace {{TOKEN}} branding placeholders, then fail the build on any leftover token.
// DESCRIPTION, SHARE_IMAGE, SHORT_NAME and THEME_COLOR land in <meta> attributes, so they are escaped.
function applyBranding(html, fe) {
    const attr = value => String(value ?? '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
    const tokens = {
        '{{SITE_NAME}}': fe.site_name,
        '{{DOMAIN}}': fe.domain,
        '{{EMOJI}}': fe.emoji,
        '{{WELCOME_MODAL}}': fe.welcome_modal,
        '{{DESCRIPTION}}': attr(fe.description),
        '{{SHARE_IMAGE}}': attr(fe.share_image),
        '{{SHORT_NAME}}': attr(fe.short_name || fe.site_name),
        '{{THEME_COLOR}}': attr(fe.theme_color),
    };
    for (const [token, value] of Object.entries(tokens)) {
        html = html.split(token).join(value);
    }
    const leftover = html.match(/\{\{[A-Z_]+\}\}/);
    if (leftover) {
        throw new Error(`Unreplaced branding token ${leftover[0]} — add it to config/${FOMO_CITY}.yaml frontend block`);
    }
    return html;
}

// The similarity generations a production build ships: the one manifest.json names, and
// the two of the last publication (served now, and the one a rollback returns to).
// The rest stay in src/, 30-50 MB each. See pipeline/similarity.md.
function shippedSimilarityGenerations(similarityDir, publicationsFile) {
    const read = file => (fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {});
    const last = (read(publicationsFile).publications || []).at(-1) || {};
    return new Set([read(path.join(similarityDir, 'manifest.json')).generation, last.generation, last.previous].filter(Boolean));
}

function copyDirSync(src, dest, skip = () => false) {
    fs.mkdirSync(dest, { recursive: true });
    for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
        // Example files are a build-time fallback, not a shipped asset — keep them out of dist/.
        if (entry.name.endsWith('.example.json')) continue;
        // Agent notes (CLAUDE.md), READMEs and Finder metadata are local-only; dist/ is published as-is.
        if (entry.name.endsWith('.md') || entry.name === '.DS_Store') continue;
        const srcPath = path.join(src, entry.name);
        if (skip(srcPath)) continue;
        const destPath = path.join(dest, entry.name);
        if (entry.isDirectory()) {
            copyDirSync(srcPath, destPath, skip);
        } else {
            fs.copyFileSync(srcPath, destPath);
        }
    }
}

// Ensure each generated data file exists, falling back to its committed example when the
// pipeline hasn't produced one yet (fresh checkout / fork). The live file, once present,
// is never overwritten — a real export always wins.
function ensureSeededData() {
    for (const [live, example] of Object.entries(EXAMPLE_DATA_FILES)) {
        const livePath = path.join(SRC, 'data', live);
        const examplePath = path.join(SRC, 'data', example);
        if (!fs.existsSync(livePath) && fs.existsSync(examplePath)) {
            fs.copyFileSync(examplePath, livePath);
            console.log(`  Seeded src/data/${live} from ${example} (no pipeline export found)`);
        }
    }
}

// Event and venue pages (src/pages, PHP). Copied in dev too: page.css is put together here, with
// the app's variables and the font address the app uses, so a browser has the font already.
async function buildPages(isDev) {
    const target = path.join(DIST, 'pages');
    copyDirSync(path.join(SRC, 'pages'), target);
    const css = await esbuild.build({
        entryPoints: [path.join(SRC, 'pages', 'page.css')],
        bundle: true,
        minify: !isDev,
        write: false,
        external: ['*.woff2'],
    });
    fs.writeFileSync(path.join(target, 'page.css'),
        css.outputFiles[0].text.replace(/fonts\/[\w./-]+\.woff2/g, versionedAssetUrl));
}

async function build(isDev) {
    require('./config/event-icons/build.cjs').buildIcons();
    const startTime = Date.now();

    // Load city/region config (map, timezone, branding, shared geotags).
    const cfg = loadCityConfig();
    const frontend = cfg.frontend;

    // Clean dist/
    if (fs.existsSync(DIST)) {
        fs.rmSync(DIST, { recursive: true });
    }
    fs.mkdirSync(DIST, { recursive: true });

    // Parse index.html to extract JS file list in load order
    const htmlSource = fs.readFileSync(path.join(SRC, 'index.html'), 'utf8');
    checkMaplibreVersion(htmlSource);
    const jsFileRegex = /<script\s+src="(js\/[^"?]+)/g;
    const jsFiles = [];
    let match;
    while ((match = jsFileRegex.exec(htmlSource)) !== null) {
        jsFiles.push(match[1]);
    }

    if (jsFiles.length === 0) {
        throw new Error('No JS files found in index.html');
    }

    // Concatenate JS: flatpickr first, then app modules in order
    const flatpickrJs = fs.readFileSync(FLATPICKR_JS, 'utf8');
    let originalJsSize = 0;
    const appJs = jsFiles.map(f => {
        const filePath = path.join(SRC, f);
        const content = fs.readFileSync(filePath, 'utf8');
        originalJsSize += Buffer.byteLength(content, 'utf8');
        return content;
    }).join('\n;\n');
    // Prepend the city config global so it exists before any module evaluates.
    const concatenated = cityPrelude(frontend, isDev, writeTransitLines(frontend)) + flatpickrJs + '\n;\n' + appJs;

    // Minify JS in prod, pass through in dev
    let jsContent;
    if (isDev) {
        // Dev-only: expose the App orchestrator (and via it state.map,
        // datePickerInstance, filtered-event arrays) on window for Playwright
        // UX verification. App is scoped inside the DOMContentLoaded closure,
        // so inject the handle there where it's in scope. Never in prod.
        jsContent = concatenated.replace(
            'App.init();',
            'App.init();\n    if (typeof window !== "undefined") window.__fomo = App;'
        );
    } else {
        const jsResult = await esbuild.transform(concatenated, {
            minify: true,
            target: ['es2020'],
        });
        jsContent = jsResult.code;
    }

    // Bundle CSS (esbuild resolves @import natively)
    const cssResult = await esbuild.build({
        entryPoints: [path.join(SRC, 'css', 'index.css')],
        bundle: true,
        minify: !isDev,
        write: false,
        external: ['*.ttf', '*.woff2'],
    });

    // Prepend flatpickr CSS
    const flatpickrCss = fs.readFileSync(FLATPICKR_CSS, 'utf8');
    let flatpickrCssOut;
    if (isDev) {
        flatpickrCssOut = flatpickrCss;
    } else {
        flatpickrCssOut = (await esbuild.transform(flatpickrCss, { loader: 'css', minify: true })).code;
    }
    let cssContent = flatpickrCssOut + cssResult.outputFiles[0].text;

    // Fix font path: source uses ../fonts/ (relative to css/), but bundled CSS is at root level
    cssContent = cssContent.replace(/\.\.\/fonts\//g, 'fonts/');
    // Version font URLs by content hash (see versionedAssetUrl)
    cssContent = cssContent.replace(/fonts\/[\w./-]+\.(?:woff2|ttf)/g, versionedAssetUrl);

    // Generate filenames (content-hashed for prod, stable for dev)
    let jsBundleName, cssBundleName;
    if (isDev) {
        jsBundleName = 'app.js';
        cssBundleName = 'app.css';
    } else {
        const jsHash = crypto.createHash('md5').update(jsContent).digest('hex').slice(0, 8);
        const cssHash = crypto.createHash('md5').update(cssContent).digest('hex').slice(0, 8);
        jsBundleName = `app.${jsHash}.js`;
        cssBundleName = `app.${cssHash}.css`;
    }

    // Write bundles
    fs.writeFileSync(path.join(DIST, jsBundleName), jsContent);
    fs.writeFileSync(path.join(DIST, cssBundleName), cssContent);

    emitQueryManifest();

    // Transform index.html
    let html = htmlSource;

    // Remove flatpickr CDN references (now bundled)
    html = html.replace(/\s*<link\s+rel="stylesheet"\s+href="https:\/\/cdn\.jsdelivr\.net\/npm\/flatpickr[^>]*>\s*\n?/, '\n');
    html = html.replace(/\s*<script\s+src="https:\/\/cdn\.jsdelivr\.net\/npm\/flatpickr[^>]*><\/script>\s*\n?/, '\n');

    // Replace CSS link with bundle
    html = html.replace(
        /<link\s+rel="stylesheet"\s+href="css\/index\.css">/,
        `<link rel="stylesheet" href="${cssBundleName}">`
    );

    // Replace all individual JS script tags with single bundle
    html = html.replace(
        /\n\s*<!-- Core -->[\s\S]*<script src="js\/[^"]*"><\/script>\s*/,
        `\n\n    <script src="${jsBundleName}"></script>\n`
    );

    // The touch icon's filename is stable, so version it like the fonts.
    html = html.split(`href="${APPLE_TOUCH_ICON.src}"`).join(`href="${versionedAssetUrl(APPLE_TOUCH_ICON.src)}"`);

    // Inject city branding (must run last; fails the build on any leftover token).
    html = applyBranding(html, frontend);

    fs.writeFileSync(path.join(DIST, 'index.html'), html);
    const manifest = webManifest(frontend);
    fs.writeFileSync(path.join(DIST, 'manifest.webmanifest'), manifest);

    // Copy about.html, privacy.html, robots.txt and .htaccess
    fs.copyFileSync(path.join(SRC, 'about.html'), path.join(DIST, 'about.html'));
    fs.copyFileSync(path.join(SRC, 'privacy.html'), path.join(DIST, 'privacy.html'));
    const robots = fs.readFileSync(path.join(SRC, 'robots.txt'), 'utf8');
    fs.writeFileSync(path.join(DIST, 'robots.txt'), applyBranding(robots, frontend));
    fs.copyFileSync(path.join(SRC, '.htaccess'), path.join(DIST, '.htaccess'));
    fs.appendFileSync(path.join(DIST, '.htaccess'), `
<IfModule mod_headers.c>
    Header set Content-Security-Policy-Report-Only "${reportOnlyCsp()}"
</IfModule>
`);
    if (isDev) {
        // Dev bundles use STABLE filenames (app.js/app.css), so the 1-year
        // ExpiresByType cache above would pin a stale bundle in the browser
        // for anyone serving dist/ through Apache/XAMPP — rebuilds would
        // appear to do nothing. Force revalidation on everything in dev.
        // (Prod is safe: bundle filenames are content-hashed.)
        fs.appendFileSync(path.join(DIST, '.htaccess'), `
# --- DEV BUILD ONLY (appended by build.js --dev) ---
# Stable dev filenames + long-lived caches pin stale bundles; disable caching.
<IfModule mod_headers.c>
    Header set Cache-Control "no-cache, must-revalidate"
</IfModule>
<IfModule mod_expires.c>
    ExpiresActive Off
</IfModule>
`);
    }

    // Emit the service worker (or its self-unregistering "killer" variant).
    const swDisabled = emitServiceWorker({ htmlSource, manifest, frontend, jsBundleName, cssBundleName, isDev });

    // Seed any missing generated data files before they get symlinked/copied below.
    ensureSeededData();

    // Generate src/data/tags.json from the city config (geotags live in config, not git).
    writeGeneratedTagsJson(cfg);
    writeWeatherConfig(frontend);

    // Copy asset directories into dist/
    // Dev: symlinks (fast, live updates); Prod: full copies (self-contained)
    const similarityDir = path.join(SRC, 'data', 'similarity');
    const generations = shippedSimilarityGenerations(similarityDir, path.join(__dirname, 'scripts', 'similarity_publications.json'));
    const oldGeneration = file => path.dirname(file) === similarityDir && /^[0-9a-f]{16}$/.test(path.basename(file)) && !generations.has(path.basename(file));
    for (const dir of ASSET_DIRS) {
        const target = path.join(SRC, dir);
        const link = path.join(DIST, dir);
        if (!fs.existsSync(target)) continue;
        if (isDev) {
            fs.symlinkSync(target, link);
        } else {
            copyDirSync(target, link, oldGeneration);
        }
    }

    await buildPages(isDev);

    // Print summary
    const jsBundleSize = Buffer.byteLength(jsContent, 'utf8');
    const cssBundleSize = Buffer.byteLength(cssContent, 'utf8');
    const elapsed = Date.now() - startTime;
    const mode = isDev ? 'dev' : 'prod';

    console.log(`\n[${mode}] Build complete in ${elapsed}ms\n`);
    if (isDev) {
        console.log(`  JS:  ${jsFiles.length} files → ${(jsBundleSize / 1024).toFixed(1)} KB (${jsBundleName})`);
    } else {
        console.log(`  JS:  ${jsFiles.length} files, ${(originalJsSize / 1024).toFixed(1)} KB → ${(jsBundleSize / 1024).toFixed(1)} KB (${Math.round((1 - jsBundleSize / originalJsSize) * 100)}% smaller)`);
    }
    console.log(`  CSS: ${(cssBundleSize / 1024).toFixed(1)} KB (${cssBundleName})`);
    console.log(`  SW:  sw.js (${swDisabled ? 'DISABLED — self-unregistering' : 'enabled'})`);
    console.log(`  Output: ${path.relative(__dirname, DIST)}/\n`);
}

// Watch mode: rebuild on file changes in src/js/ and src/css/
function watch() {
    let buildTimeout = null;
    const rebuild = () => {
        if (buildTimeout) clearTimeout(buildTimeout);
        buildTimeout = setTimeout(async () => {
            try {
                await build(true);
            } catch (err) {
                console.error('Build error:', err.message);
            }
        }, 50);
    };

    const watchDirs = [
        path.join(SRC, 'js'),
        path.join(SRC, 'css'),
    ];

    for (const dir of watchDirs) {
        fs.watch(dir, { recursive: true }, (event, filename) => {
            if (filename && /\.(js|css)$/.test(filename)) {
                console.log(`  Changed: ${filename}`);
                rebuild();
            }
        });
    }

    // Also watch index.html for structural changes
    fs.watch(path.join(SRC, 'index.html'), () => {
        console.log('  Changed: index.html');
        rebuild();
    });

    // Watch the city config so branding / map / timezone changes rebuild in dev.
    if (fs.existsSync(CITY_CONFIG_PATH)) {
        fs.watch(CITY_CONFIG_PATH, () => {
            console.log(`  Changed: config/${FOMO_CITY}.yaml`);
            rebuild();
        });
    }

    console.log('Watching for changes... (Ctrl+C to stop)\n');
}

module.exports = { copyDirSync, shippedSimilarityGenerations };

// CLI
if (require.main === module) {
    const args = process.argv.slice(2);
    const isDev = args.includes('--dev');
    const isWatch = args.includes('--watch');

    build(isDev)
        .then(() => {
            if (isWatch) watch();
        })
        .catch(err => {
            console.error('Build failed:', err);
            process.exit(1);
        });
}
