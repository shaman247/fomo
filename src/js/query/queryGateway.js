/* Assistant-facing data API. No language interpretation and no device sensors. */
const FomoQueries = (() => {
    const C = FomoQueryCore;
    let app, snapshot, catalog, loading, current = null, result = null, viewEvents = null;
    let revision = crypto.getRandomValues(new Uint32Array(1))[0], contextRevision = 0, generation = 0, rendering = false;
    const requests = new Map();
    const initialUrl = typeof location !== 'undefined' ? location.href : '';
    let initialQuery, initialError, lastContextSignature, initialRequestId;
    try { initialQuery = initialUrl ? C.decode(initialUrl) : null; } catch (e) { initialError = e.code; }
    const clone = C.copy;
    const sha = async bytes => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2, '0')).join('');
    async function load() {
        if (snapshot?.coverage.complete || (snapshot && current)) return snapshot;
        if (loading) return loading;
        loading = (async () => {
            const response = await fetch('data/query-manifest.json', { cache: 'no-cache' });
            if (!response.ok) C.fail('data_incomplete');
            const manifest = await response.json();
            if (manifest.version !== 1 || manifest.cityId !== window.__CITY__.cityId || !manifest.files) C.fail('snapshot_mismatch');
            const files = {}, missing = [];
            const queue = Object.entries(manifest.files);
            await Promise.all(Array.from({ length: 4 }, async () => {
                while (queue.length) {
                    const [name, hash] = queue.shift();
                    if (!/^(manifest|tag_hierarchy|organizers|events\.(day\d+|remainder\d*)|events\.(day\d+|remainder\d*)\.desc|locations\.(day\d+|remainder))\.json$/.test(name)) C.fail('snapshot_mismatch');
                    try {
                        // Most files are already here, from loading the map.
                        let { bytes } = await DataCache.get('data/' + name) || {};
                        if (!bytes || await sha(bytes) !== hash) {
                            const r = await fetch(`data/${name}?schema=${DataCache.schemaVersion}`, { cache: 'no-cache' }); if (!r.ok) throw Error();
                            bytes = await r.arrayBuffer();
                            if (await sha(bytes) !== hash) throw Error('hash');
                        }
                        files[name] = JSON.parse(new TextDecoder().decode(bytes));
                    } catch (_) { missing.push(name); }
                }
            }));
            // Never declare a legacy/mixed/unverified snapshot complete.
            const required = ['manifest.json', 'tag_hierarchy.json', 'organizers.json'];
            if (required.some(n => !files[n])) C.fail('data_incomplete', '', { missing });
            const expected = files['manifest.json'];
            const chunks = [...(expected.days || []).map((_, i) => `day${i}`), ...(expected.remainderChunks || ['remainder'])];
            for (const chunk of chunks) for (const name of [`events.${chunk}.json`, `events.${chunk}.desc.json`, `locations.${chunk.startsWith('remainder') ? 'remainder' : chunk}.json`]) {
                if (!Object.hasOwn(manifest.files, name)) C.fail('snapshot_mismatch');
            }
            const events = new Map(), locations = new Map(), descriptions = {};
            for (const [name, records] of Object.entries(files)) {
                if (/^events\..+\.desc\.json$/.test(name)) Object.assign(descriptions, records);
                else if (name.startsWith('events.')) for (const e of records) events.set(String(e.id), e);
                else if (name.startsWith('locations.')) for (const l of records) locations.set(l.id || `${l.lat},${l.lng}|${l.name}`, l);
            }
            const catalogRevision = await sha(new TextEncoder().encode(JSON.stringify([manifest.revision, window.__CITY__.cityId, window.__CITY__.timezone, window.__CITY__.areaIds, window.__CITY__.neighborhoodSelector])));
            // Only old links need these names, so a missing file is not missing data.
            const retiredTags = await fetch('data/retired_tags.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : {}).catch(() => ({}));
            const loaded = { retiredTags, events: [...events.values()], locations: [...locations.values()], descriptions,
                descriptionsComplete: !missing.some(n => n.includes('.desc.')), hierarchy: files['tag_hierarchy.json'],
                organizers: files['organizers.json'], coverage: { complete: !missing.length, missing,
                    generatedAt: manifest.generatedAt, sourceExportedAt: manifest.sourceExportedAt || null, revision: catalogRevision, sourceRevision: manifest.revision, dates: expected.days },
                preferenceScore: (e, place) => DiscoveryRanking.score({ ...e, description: descriptions[e.id] }, place) };
            const loadedCatalog = C.catalog(loaded, window.__CITY__);
            snapshot = loaded; catalog = loadedCatalog;
            return snapshot;
        })().finally(() => { loading = null; });
        return loading;
    }
    function getContext() {
        const b = app?.state.map?.getBounds();
        const selectedKey = app?.state.selectedLocationKey;
        const selectedPlace = selectedKey && app.state.locationsByLatLng[selectedKey];
        const manualFilters = {
            dates: (app?.state.datePickerInstance?.selectedDates || []).map(d => URLParams.formatDate(d)),
            tags: Object.fromEntries(Object.entries(FilterPanelUI.getTagStates()).filter(([, s]) => s !== 'unselected')),
            interests: Interests.selection()?.map(id => Interests.nameOf(Interests.get(id))) ?? null,
            times: TimeSelector.selection(), formats: FormatSelector.selection(), regions: NeighborhoodSelector.selection(), text: app?.state.searchTerm || ''
        };
        const signature = JSON.stringify([selectedKey, DiscoveryRanking.revision(), manualFilters]);
        if (lastContextSignature !== undefined && signature !== lastContextSignature) contextRevision++;
        lastContextSignature = signature;
        return { schemaVersion: 1, cityId: window.__CITY__.cityId, eventTimezone: window.__CITY__.timezone,
            stateRevision: revision, contextRevision, catalogRevision: snapshot?.coverage.revision || null,
            query: current ? clone(current) : null,
            selectedPlace: selectedPlace ? { name: selectedPlace.name, id: selectedPlace.id ? String(selectedPlace.id).startsWith('place:') ? selectedPlace.id : `place:${selectedPlace.id}` : null } : null,
            manualFilters: current ? null : manualFilters,
            mapBounds: b ? { south: b.getSouth(), west: b.getWest(), north: b.getNorth(), east: b.getEast() } : null,
            capabilities: { structuredSearch: true, nativeAssistantUI: !!window.webkit?.messageHandlers?.fomoAssistant,
                numericPrice: false, accessibilityEvidence: false, ticketInventory: false, transitRouting: false },
            limits: { pageSize: 50, catalogPageSize: 50, queryBytes: 32768 },
            coverage: snapshot?.coverage || { complete: false, status: 'not_loaded' } };
    }
    function page(items, input = {}, key = '') {
        const limit = input.limit ?? 25;
        if (!Number.isInteger(limit) || limit < 1 || limit > 50) C.fail('query_limit_exceeded');
        let offset = 0;
        if (input.cursor) {
            const [cursorKey, n] = input.cursor.split('~');
            if (cursorKey !== key || !/^\d+$/.test(n || '')) C.fail('stale_cursor');
            offset = Number(n);
        }
        return { items: items.slice(offset, offset + limit), total: items.length,
            cursor: offset + limit < items.length ? `${key}~${offset + limit}` : null };
    }
    function selectFields(record, fields) {
        if (fields === undefined) return record;
        if (!Array.isArray(fields) || fields.length > 20 || fields.some(f => !['id', 'kind', 'name', 'aliases', 'lat', 'lng', 'parents', 'members', 'tags', 'description', 'address', 'url'].includes(f))) C.fail('invalid_schema');
        return Object.fromEntries(Object.entries(record).filter(([k]) => ['id', 'error'].includes(k) || fields.includes(k)));
    }
    function evidence(item) {
        return { id: `event:${item.event.id}`, name: item.event.name, urls: item.event.urls,
            placeId: item.place?.id || null,
            occurrences: item.occurrences.map(o => ({ key: o.key, source: o.raw, start: o.start, end: o.end })),
            possibleOccurrences: item.possibleOccurrences.map(o => ({ key: o.key, source: o.raw, reason: o.invalid ? 'invalid_source_time' : 'missing_evidence' })) };
    }
    function publicResult(r, query, input = {}) {
        return { query: clone(query), ...page(r.definite.map(evidence), input, C.namedId('page', JSON.stringify(query) + snapshot.coverage.revision + r.preferenceRevision)),
            possible: page(r.possible.map(evidence), { limit: 50 }, C.namedId('possible', JSON.stringify(query))).items,
            possibleCount: r.possible.length, unknownCount: r.unknownCount,
            occurrenceCount: r.definite.reduce((n, e) => n + e.occurrences.length, 0), coverage: snapshot.coverage,
            preferenceRevision: r.preferenceRevision ?? DiscoveryRanking.revision(), stateRevision: revision, contextRevision };
    }
    async function evaluate(query, policy) {
        const errors = C.validate(query); if (errors.length) C.fail('invalid_schema', '', { errors });
        if (!['require_complete', 'allow_partial'].includes(policy)) C.fail('invalid_schema', '/coveragePolicy');
        await load();
        if (policy === 'require_complete' && !snapshot.coverage.complete) C.fail('data_incomplete', '', snapshot.coverage);
        const r = C.evaluate(query, snapshot, catalog);
        if (r.errors.length) C.fail('invalid_query', '', { errors: r.errors });
        r.preferenceRevision = DiscoveryRanking.revision();
        return r;
    }
    function currentViewEvents() {
        if (!current || !result) return null;
        if (viewEvents) return viewEvents;
        return viewEvents = result.definite.map((item, rank) => {
            const raw = item.event;
            const existing = app.state.eventsById[raw.id];
            const original = DataManager.transformRawEvent(raw, app.state, {
                ...app.config, START_DATE: new Date('1900-01-01'), END_DATE: new Date('2200-01-01') });
            if (!original) return null;
            if (existing && existing.origLat === raw.lat && existing.origLng === raw.lng) {
                original.latitude = existing.latitude; original.longitude = existing.longitude; original.locationKey = existing.locationKey;
            }
            return { ...original, description: snapshot.descriptions[raw.id] || '',
                matching_occurrences: DataManager.parseOccurrences(item.occurrences.map(o => o.raw)), queryRank: rank };
        }).filter(Boolean);
    }
    // ---- The search in words, beside the logo (css/structured-search.css) ----

    const dayText = (date, timeZone, options = {}) => date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', timeZone, ...options });
    function windowText(w) {
        if (w.kind === 'date_range') {
            const from = new Date(`${w.startDate}T12:00:00Z`), to = new Date(Date.parse(`${w.endDateExclusive}T12:00:00Z`) - 864e5);
            if (+from === +to) return dayText(from, 'UTC', { weekday: 'short' });
            return from.getUTCMonth() === to.getUTCMonth() && to - from < 31 * 864e5 ? `${dayText(from, 'UTC')}–${to.getUTCDate()}` : `${dayText(from, 'UTC')} – ${dayText(to, 'UTC')}`;
        }
        const from = new Date(w.start), to = new Date(w.endExclusive);
        const time = date => date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', timeZone: w.timezone }).replace(':00', '').replace(/\s/g, '').toLowerCase();
        const zone = w.timezone === window.__CITY__.timezone ? '' : ` ${new Intl.DateTimeFormat('en-US', { timeZoneName: 'short', timeZone: w.timezone }).formatToParts(from).find(part => part.type === 'timeZoneName').value}`;
        // "8pm to 4am" is one night; over more than a day, the end needs its date
        const end = to - from < 864e5 ? time(to) : `${dayText(to, w.timezone)}, ${time(to)}`;
        return `${{ starts: 'Starting ', overlaps: '', contained: 'All between ' }[w.relation]}${dayText(from, w.timezone)}, ${time(from)} to ${end}${zone}`;
    }
    function label(p) {
        const record = p.id && catalog?.record(p.id);
        if (p.id) return record?.displayName || record?.name || p.id;
        if (p.kind === 'circle') {
            const isMetric = !/-(US|GB|LR|MM)$/i.test(globalThis.navigator?.language || 'en-US');
            const distance = Math.max(0.1, Math.round(p.radiusMeters / (isMetric ? 1000 : 1609.344) * 10) / 10);
            return `Within ${distance} ${isMetric ? 'km' : distance === 1 ? 'mile' : 'miles'} of a point`;
        }
        if (p.kind === 'bounds') return 'One part of the map';
        return `“${p.value}”`;
    }
    /** The filter that a part stands for, whose color it gets; '' for none, or several. */
    function filterOf(parts) {
        const kinds = new Set(parts.map(p => ({ format: 'format', region: 'neighborhood', circle: 'neighborhood', bounds: 'neighborhood', place: 'venue' })[p.kind]
            || (p.kind === 'tag' && (p.scope === 'place' ? 'venue' : 'tag')) || ''));
        return kinds.size === 1 ? [...kinds][0] : '';
    }
    function render() {
        let panel = document.getElementById('structured-search');
        if (!panel) {
            panel = document.createElement('section'); panel.id = 'structured-search'; panel.setAttribute('aria-label', 'Search from a link');
            document.getElementById('filter-container').after(panel);
        }
        const hadFocus = panel.contains?.(document.activeElement);
        document.documentElement.classList.toggle('structured-query-active', !!current);
        panel.hidden = !current; panel.replaceChildren();
        if (current) fill(panel);
        // The title and the list are below the bar, which may have another row now
        if (typeof Sheet !== 'undefined') Sheet.measureTopOffset();
        if (current && hadFocus) panel.querySelector('button')?.focus({ preventScroll: true });
    }
    function fill(panel) {
        const status = document.createElement('p'); status.className = 'visually-hidden'; status.setAttribute('role', 'status');
        const count = result?.definite.length || 0;
        status.textContent = `${count} ${count === 1 ? 'event matches' : 'events match'} this search`;
        panel.append(status);
        const button = (className, text, action) => {
            const b = document.createElement('button'), span = document.createElement('span');
            b.type = 'button'; b.className = className; span.textContent = text; b.append(span); b.onclick = action; panel.append(b); return b;
        };
        const part = (text, filter, fn) => {
            const b = button('query-part', text, () => { const q = clone(current); fn(q); applyFromUI(q); });
            b.title = text; b.setAttribute('aria-label', `Remove ${text}`);
            if (filter) b.setAttribute('data-kind', filter);
        };
        const words = parts => [...new Set(parts.map(label))].join(' or ');
        if (current.time.kind === 'windows') part(current.time.windows.map(windowText).join(' or '), 'date', q => { q.time = { kind: 'all_published' }; });
        current.groups.forEach((g, i) => part(words(g.anyOf), filterOf(g.anyOf), q => q.groups.splice(i, 1)));
        current.exclude.forEach((p, i) => part(`Without ${label(p)}`, '', q => q.exclude.splice(i, 1)));
        if (result?.possible.length) panel.append(possibleMatches(result.possible));
        button('query-clear', 'Clear', () => {
            clear(); HistoryManager.push();
            // The button is gone; stay in the same row
            ['filters-button', 'time-selector-button'].map(id => document.getElementById(id)).find(el => el?.offsetParent)?.focus({ preventScroll: true });
        });
    }
    /** Events whose sites leave out something that the search asks for. */
    function possibleMatches(items) {
        const details = document.createElement('details'), summary = document.createElement('summary'), menu = document.createElement('div'), note = document.createElement('p');
        details.className = 'query-possible';
        summary.textContent = `${items.length} more may match`;
        note.textContent = 'Their sites leave out something that this search asks for.';
        menu.append(note);
        for (const { event } of items.slice(0, 50)) {
            const url = (event.urls || []).find(url => /^https?:\/\//i.test(url));
            const a = document.createElement(url ? 'a' : 'p'); a.textContent = event.name;
            if (url) { a.href = url; a.target = '_blank'; a.rel = 'noopener noreferrer'; }
            menu.append(a);
        }
        details.append(summary, menu);
        // Closes as the other menus do
        const onPress = event => { if (!details.isConnected) document.removeEventListener('pointerdown', onPress); else if (!details.contains(event.target)) details.open = false; };
        document.addEventListener?.('pointerdown', onPress);
        details.onkeydown = event => { if (event.key === 'Escape' && details.open) { details.open = false; summary.focus(); } };
        return details;
    }
    /** A link whose search cannot be shown: the map stays as it is without one. */
    function showLinkError(error) {
        console.warn('Search link not applied:', error);
        const isNotLoaded = !error?.code || ['data_incomplete', 'snapshot_mismatch', 'unavailable'].includes(error.code);
        const show = () => ToastNotifier.showToast(isNotLoaded ? 'Could not load the search from this link. Reload the page to try again.'
            : 'The search in this link does not work, so the map shows all events.', 'error', 10000);
        if (!isNotLoaded) {
            const url = new URL(location.href); url.searchParams.delete('q'); url.searchParams.delete('qv'); history.replaceState(history.state, '', url);
        }
        // On a first visit the welcome would hide it
        const dialog = document.querySelector('dialog[open]');
        if (dialog) dialog.addEventListener('close', show, { once: true }); else show();
    }
    function showError(error) {
        console.warn('Search not applied:', error);
        ToastNotifier.showToast('Could not change this search. Please try again.', 'error', 6000);
    }
    function commit(query, r, history = true) {
        const before = { current, result, viewEvents, revision, searchTerm: app.state.searchTerm, input: app.elements.omniSearchInput.value };
        current = clone(query); result = r; viewEvents = null; revision++; rendering = true;
        try {
            app.state.searchTerm = ''; app.elements.omniSearchInput.value = '';
            // Include venues outside the app's initial date horizon in its map index.
            for (const item of r.definite) {
                if (!app.state.locationsByLatLng[`${item.event.lat},${item.event.lng}`] && item.place) app.state.locationsByLatLng[`${item.event.lat},${item.event.lng}`] = item.place;
            }
            render(); app.updateFilteredEventList();
            if (query.view === 'fit_matches' && r.definite.length) {
                const coords = r.definite.map(x => [x.event.lng, x.event.lat]).filter(c => c.every(Number.isFinite));
                if (coords.length) {
                    const bounds = new maplibregl.LngLatBounds(coords[0], coords[0]); coords.forEach(c => bounds.extend(c));
                    app.state.map.fitBounds(bounds, { padding: 70, maxZoom: 15, duration: 0 });
                }
            }
            if (history) { if (history === 'replace') HistoryManager.replace(); else HistoryManager.push(); }
            document.dispatchEvent(new CustomEvent('fomo:query-applied', { detail: getContext() }));
        } catch (error) {
            current = before.current; result = before.result; viewEvents = before.viewEvents; revision = before.revision;
            app.state.searchTerm = before.searchTerm; app.elements.omniSearchInput.value = before.input;
            render(); app.updateFilteredEventList();
            throw error;
        } finally { rendering = false; }
    }
    async function applyFromUI(query) {
        try {
            const ctx = getContext();
            await dispatch('apply_query', { query, requestId: crypto.randomUUID(), expectedStateRevision: ctx.stateRevision,
                expectedContextRevision: ctx.contextRevision, catalogRevision: ctx.catalogRevision, coveragePolicy: 'require_complete' });
        } catch (e) { showError(e); }
    }
    function clear() { current = null; result = null; viewEvents = null; revision++; generation++; render(); app.updateFilteredEventList(); }
    async function dispatch(method, input = {}, signal) {
        if (method === 'get_context') return getContext();
        if (method === 'get_current_results') return current ? publicResult(result, current, input) : { items: [], total: 0 };
        if (method === 'get_schema') return clone(FomoQuerySchema);
        if (method === 'get_generation_contract') return clone(FomoGenerationContract);
        if (method === 'validate_query') { await load(); return { errors: C.validate(input.query, catalog) }; }
        if (method === 'lookup_catalog' || method === 'get_catalog_records') {
            await load();
            if (method === 'get_catalog_records') {
                if (!Array.isArray(input.ids) || input.ids.length > 50) C.fail('query_limit_exceeded');
                return { records: input.ids.map(id => selectFields(catalog.record(id) || { id, error: 'unknown_reference' }, input.fields)) };
            }
            if (!['exact', 'prefix', 'tokens'].includes(input.match) || typeof input.text !== 'string' || input.text.length > 200
                || !Array.isArray(input.kinds) || !input.kinds.length || input.kinds.some(k => !['tag', 'region', 'place', 'organizer', 'event', 'format'].includes(k))) C.fail('invalid_schema');
            const term = C.normalize(input.text);
            const list = [...catalog.records.values()].filter(r => input.kinds.includes(r.kind)).filter(r => [r.name, ...(r.aliases || [])].some(name => {
                const n = C.normalize(name);
                return input.match === 'exact' ? n === term : input.match === 'prefix' ? n.startsWith(term) : term.split(' ').every(t => n.split(' ').includes(t));
            })).sort((a, b) => a.name.localeCompare(b.name) || a.id.localeCompare(b.id));
            return { ...page(list.map(r => selectFields(r, input.fields)), input, C.namedId('catalog', JSON.stringify([input.kinds, input.text, input.match, snapshot.coverage.revision]))), catalogRevision: snapshot.coverage.revision };
        }
        if (method === 'get_events') {
            await load(); if (!Array.isArray(input.ids) || input.ids.length > 50) C.fail('query_limit_exceeded');
            return { events: input.ids.map(id => { const e = snapshot.events.find(e => `event:${e.id}` === id); return e ? { ...e, description: snapshot.descriptions[e.id] ?? null } : { id, error: 'unknown_reference' }; }) };
        }
        if (method === 'search_events') return publicResult(await evaluate(input.query, input.coveragePolicy), input.query, input);
        if (method === 'apply_query') {
            if (typeof input.requestId !== 'string' || !input.requestId.length || input.requestId.length > 100 || !Number.isInteger(input.expectedStateRevision)
                || !Number.isInteger(input.expectedContextRevision)) C.fail('invalid_schema');
            const payload = JSON.stringify(input), previous = requests.get(input.requestId);
            if (previous) { if (previous.payload !== payload) C.fail('request_id_conflict'); return previous.promise; }
            const token = ++generation;
            const check = () => {
                getContext();
                if (signal?.aborted) C.fail('cancelled');
                if (input.expectedStateRevision !== revision || token !== generation) C.fail('stale_state');
                if (input.expectedContextRevision !== contextRevision) C.fail('stale_context');
                if (input.catalogRevision !== snapshot?.coverage.revision) C.fail('stale_catalog');
            };
            const promise = (async () => { await load(); check(); const r = await evaluate(input.query, input.coveragePolicy); check(); commit(input.query, r, input.requestId === initialRequestId ? 'replace' : true); return publicResult(r, input.query); })();
            requests.set(input.requestId, { payload, promise });
            if (requests.size > 128) requests.delete(requests.keys().next().value);
            return promise;
        }
        if (method === 'make_link') {
            await load(); const errors = C.validate(input.query, catalog);
            if (errors.length) C.fail('invalid_query', '', { errors });
            return { url: C.encode(input.query, location.href) };
        }
        C.fail('unsupported_capability');
    }
    async function receive(message, signal) {
        try { return { ok: true, result: await dispatch(message.method, message.input, signal) }; }
        catch (e) { return { ok: false, error: { code: e.code || 'unavailable', path: e.path || '', details: e.details || {} } }; }
    }
    function init(application) {
        app = application;
        window.fomo = Object.freeze({ call: receive, schemaVersion: 1 });
        app.state.map.on('moveend', () => { if (!rendering) contextRevision++; });
        document.dispatchEvent(new CustomEvent('fomo:query-ready', { detail: getContext() }));
        FomoWebMCP.register(window.fomo).catch(() => {}); // Optional browser capability.
        // Optional native search entry; a webpage cannot invoke the model itself.
        const host = window.webkit?.messageHandlers?.fomoAssistant;
        if (host) {
            const b = document.createElement('button'); b.type = 'button'; b.textContent = 'Search & saved events';
            b.onclick = () => host.postMessage({ action: 'open' }); document.getElementById('logo-menu').append(b);
        }
        if (initialError) showLinkError({ code: initialError });
        if (initialQuery) load().then(async () => {
            const ctx = getContext();
            const response = await receive({ method: 'apply_query', input: { query: initialQuery, requestId: initialRequestId = crypto.randomUUID(),
                expectedStateRevision: ctx.stateRevision, expectedContextRevision: ctx.contextRevision, catalogRevision: ctx.catalogRevision, coveragePolicy: 'require_complete' } });
            if (!response.ok) showLinkError(response.error);
        }).catch(showLinkError);
    }
    return { init, dispatch, receive, getContext, load, currentViewEvents, active: () => !!current,
        query: () => current ? clone(current) : null, shareUrl: () => current ? C.encode(current, location.href) : null,
        invalidate: () => { if (!rendering) { revision++; generation++; } },
        restore: query => { if (!query) { if (current) clear(); return; } if (snapshot) { const r = C.evaluate(query, snapshot, catalog); if (!r.errors.length) commit(query, r, false); } },
        clear };
})();
