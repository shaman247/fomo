---
paths:
  - "pipeline/processor.py"
  - "pipeline/db.py"
  - "pipeline/merger.py"
  - "pipeline/exporter.py"
  - "pipeline/extractor.py"
  - "pipeline/session_details.py"
  - "pipeline/medium_variants.py"
  - "pipeline/occasion_tags.py"
  - "pipeline/event_types.py"
  - "pipeline/geographic_hierarchy.py"
  - "pipeline/tag_*.py"
  - "scripts/populate_tag_hierarchy.py"
  - "scripts/backfill_category_tags.py"
  - "scripts/export_tag_hierarchy_html.py"
  - "scripts/apply_keyword_mappings.py"
  - "src/js/tags/**"
  - "src/data/tag_hierarchy.json"
  - "src/data/tags.json"
---

# Tag System

## Owner scopes (2026-09-09)

`tags.scope` is `event` or `venue`, independent of `type`. Names are unique
**within a scope**; event Ballroom and venue Ballroom have separate IDs. All
name-based queries must include scope. `event_tags` and `event_tag_blocks`
accept event IDs only, `location_tags` accepts venue IDs only. Hierarchy edges
and aliases stay within scope; database triggers enforce these boundaries.

Location topic associations (Jazz, Music, etc.) are venue **keywords**. They are
searchable but excluded from filter membership, counts, and topic inheritance.
Venue-only names stored on events are event keywords. Geographic tags belong
to venues. The frontend export publishes curated event names as `tags`, event
keywords as `keywords`, venue filter keys as `venue:<name>`, and plain location
keywords separately. Display labels omit the namespace. Same-name filters remain
independent in Tags and Venues, including required/excluded states. Selected
filters OR within a selector and AND across Tags and Venues (Film + Outdoor =
outdoor film events; `Utils.tagFilterFacet`). Conditions narrow the topics as
well (Free + Food = free food): `frontend.condition_tags` names their roots
(Accessibility, Age, Free, Virtual), and a tag whose parents all lead to one of
them is a condition of that kind (`Utils.tagGroup`). Legacy
unambiguous venue links redirect to scoped keys; ambiguous names keep the event
meaning. Area URLs keep their plain names.

Migration and backup: `scripts/separate_tag_scopes.py`; detailed record in
[the scope migration note](../../database/migrations/20260909_tag_scopes.md). Consolidation and
icon assignment CLIs accept `--scope event|venue` (default event). Geographic and
venue audits use venue scope; event ingestion, Format sync, keyword repair and
ancestor backfill use event scope. The historical `populate_tag_hierarchy.py`
mixed-scope seed refuses to run on the migrated schema.

## Two Tag Types

- **Curated tags** (~2,000: 1,160 event, 860 venue): in the hierarchy, shown in filter UI, `type = 'tag'`. Always have an emoji.
- **Keywords** (~81,500): search-only, `type = 'keyword'`. No emoji, not in hierarchy.
- Both stored in `tags` table, distinguished by the `type` column.

Curated tags must reach an explicitly reviewed root in `frontend.filter_roots`
(or `tag_hierarchy.structural_roots` for Format/Neighborhood). Parentlessness
never grants root status, regardless of frequency or emoji. Hotel is a reviewed
standalone root. Keywords may have inference edges to curated ancestors without
becoming browse nodes; never promote them merely because an edge exists.

**Promotion:** use `scripts/promote_tag.py --scope event|venue --name NAME
--parent PARENT --emoji EMOJI` (repeat `--parent` for a DAG). Default mode validates
and rolls back; `--apply` commits under the shared write lock. Missing parents,
cycles, and orphaned results roll back the entire promotion. Do not use raw
`UPDATE tags SET type='tag'` for ad hoc promotions. Deliberate new roots require
reviewing the city config first. Automated ingestion must continue creating
keywords. Format/geographic maintenance retains its explicitly configured roots.

**Audit/publication:** `scripts/audit_tag_hierarchy.py --output <new-report.json>`
checks stored and Format-stripped graphs. Both event and hierarchy exports refuse
invalid graphs before writing. Frontend selectors use only the explicit roots,
keep unassigned parents in navigation, and never promote disconnected components.
Read the [maintenance runbook](../../pipeline/tag_hierarchy.md).

## DAG Structure

Curated tags are organized into a DAG (directed acyclic graph) via the `tag_hierarchy` table. There are 6 independent root families representing orthogonal filtering concerns. Some tags have multiple parents (DAG, not tree). Example: "Live Jazz" is a child of both Jazz and Music.

### Event Topics (23 roots)
The "what is the event *about*?" (content/genre) axis. Each root has 2-4 levels of specificity beneath it. Roots, roughly largest-subtree first (exact descendant counts drift constantly — don't treat these as authoritative):
- **Music**, **Community**, **Art**, **Education**, **Wellness**, **Nightlife**, **Theater**, **Film**, **Literature**, **Sports**, **Outdoor**, **Comedy**, **Dance**, **Family**, **Games**, **Food**, **Nature**, **Science**
- Facets that are not topics but browse the same way: **Accessibility**, **Age**, **Free**, **Occasion**, **Virtual**

**A parent must be true of every child (2026-12-25, user-approved; decisions.md).** Picking a tag shows everything below it, and the writer adds every ancestor to the event, so a loose parent link mislabels events. Before that audit 47% of Community was there only through Food, Holiday, Nature, Seniors or Accessibility. Those became roots or moved to a true parent; Bingo, BYOB and Celebration left Nightlife, Adventure left Family, Recital left Education, Scavenger Hunt left Outdoor. Community now means civic, neighborhood, volunteer, fundraising, networking and heritage events. Food, Nature and Accessibility are the reviewed exceptions to "no new roots": they are neither genres nor covered by an existing root.

**The type gives a topic only when nothing else does (user-approved 2026-12-26).** `tag_facets.TYPE_TOPIC`: Concert → Music, Comedy Show → Comedy, Theater Show → Theater, Screening → Film, Reading → Literature, Club Night → Nightlife, Tasting → Food; Discussion Group, Civic Meeting and Community Celebration → Community. It is a fallback: an event with any topic keeps what its sources say, so a concert tagged Family does not gain Music. A tag block wins over it, and `Other` goes once a real topic is there. Enforced by the tag writer (`db._with_format_tags`), at the end of each merge (`merger._sweep_type_topics`), and by `scripts/sync_format_tags.py` after classification (`/run-pipeline` Step 4); `audit_tag_facets.py` fails when it is not met. Types without an entry (Class, Workshop, Talk, Party, Service …) do not say a topic, so those events keep `Other`.

**Loose links cut on 2026-12-26** (decisions.md "Loose topic links"): Festival is an Occasion, not Community; Q&A is a Film tag (alias `qa` elsewhere stays the keyword QA); Puppetry, Magic and Circus are Theater and no longer Family (burlesque and 21+ shows were filed as Family); Discussion, Competition and Podcast are search-only. Party with Family is **Party / Family** (under Family, not Nightlife) and **Block Party** is its own tag under Community; both used to land in Nightlife through Party. Cooking sits under Food, and Cooking Class under Education and Cooking. Tennis is a chip under Sports.

**Audience and occasion facets (BL23 ruling, 2026-10-12).** **Age** 🪪 is eligibility — who may attend: All Ages, Young Adults, 18+, 21+. **Family** is intent — programming designed for children/families (Kids, Storytime, Family Program …). Eligibility never derives Family; Beginner Friendly sits under Education. A reviewed Family removal is an `event_tag_blocks` row, because crawl history (the extractor often emits "Family" next to "All Ages") would re-add it on the next merge. **Occasion** 🗓️ holds Halloween 🎃 and, since 2026-12-25, **Holiday** (it was under Community) with every holiday that has 50+ events all-time: Christmas, Hanukkah, Kwanzaa, Thanksgiving, Pride, Juneteenth, Diwali, Easter and so on. Halloween stays beside Holiday, not under it. **Occasion tags expire with their season (2026-11-18, `pipeline/occasion_tags.py`):** tags are event-level, so a recurring series that absorbed one themed edition (Baby + Me: Costume Storytime, Candela Fridays' costume party) wore Halloween on every later date. On 11-18, 37 events still had it, mid-November through February. A tag in `tag_hierarchy.occasion_seasons` (city config, MM-DD window; Halloween 09-01..11-02) stays only while a remaining date is in season, the event's own title names it, or the event has no remaining date. Otherwise it is dropped with its descendants and orphaned ancestors (Occasion), and an event left rootless gets Other. Enforced where the merge writes tags (`gate_event_tags`, matched and new events) and by a global sweep at the end of every merge (log `OCCASION-EXPIRED`). Preview/repair by hand: `./venv/bin/python pipeline/occasion_tags.py [--apply]`. The holidays promoted on 2026-12-25 have windows wide enough for every year's date; Pride has none (parades run May to October), nor do Valentines Day, St. Patricks Day and New Years Eve. LEGO stays a search keyword: 137 of 143 members already carry Family, and Creative Play would add Family to the adult/teen/robotics rest. Movies was consolidated into Film (redirect kept); "Womens History" was renamed "Women's History" by consolidation, so the old name redirects.

**Instance tags do not define a series (2026-11-18, decisions.md).** Tags are stored per event, so three layers keep one date's theme off the whole event: the processor gives a record fused from several sessions the tags most sessions share (`session_details.shared_session_tags`); the merge vote ignores instance records, i.e. a record listing a strict minority of the days its own capture gives the event, beside a series record, under a title that adds a word to the series title ("… (Open Cap/Eng Sub)", "…: Holiday Concert", "Opening Reception: …"; `merger.instance_records`, log `INSTANCE-RECORD`); and the extraction prompts require each tag to hold for every listed date. Occasion seasons are the net for whatever still gets through. Narrowing the vote by time (live-only, windowed, page-anchored, firmer keep threshold) was measured and rejected: it mostly strips Free / Community / Education.

### Format (1 root → 40 types; 11 groups that are not tags)
The "what is the attendee *doing*?" (structural) axis — mirrors `events.event_type` (see `.claude/rules/database-schema.md` and `pipeline/event_types.py`). One `Format` 🎫 root → the 40 type leaves (Concert, Workshop, Tour, …).

- **Groups (user ruling 2026-12-29, decisions.md "Event categories"):** the menu shows the types in eleven groups, `event_types.EVENT_TYPES_BY_CATEGORY`: Shows, Classes, Activities, Exhibits, Markets, Festivals, Parties, Talks, Meetings, Tours, Sports (Other is its own). One plain plural each; a group that would need an "A & B" name is two groups. Each has its own color. **They are not tags:** nearly every name is already a topic or a keyword (Sports, Tours, Markets …), so an event never gets a tag for its group, and moving a type to another group is an edit of that dict plus an export.
- **The six former groups** (Performance, Participatory, Browsable, Social, Gathering, Outing/"Outings") are keywords now. `FORMER_CATEGORIES` keeps them for old links (`?tags=Browsable`) and for apps from before the change; `FORMER_CATEGORY_TAGS` stays in `FORMAT_EXCLUSIVE`, so the names that old crawls stored never come back onto an event.

- Membership is driven from `event_type`, not content keywords. 30 leaves are Format-only and **authoritative** (membership == `event_type` exactly). 10 leaves (**Concert, Sports, Conference, Storytime, Reading, Workshop, Fitness, Volunteer, Party, Festival**) also exist as content-genre nodes with their own subtrees, so they are **multi-parented** (under their genre root AND Format). **BL23 ruling (2026-10-12):** Concert and Sports keep the **union** of content + `event_type` (`tag_facets.UNION_LEAVES`; Conference joined them 2026-10-22 because it was an Education topic tag before it became a type, so its topic members and Education parent are kept; Storytime joined 2026-12-25 for the same reason, with Family as its topic parent); the other six topic chips are **content-only** (`CONTENT_ONLY_LEAVES`): `event_type` adds only the Format root, never the leaf, so the Workshop/Reading/Party/Festival/Fitness/Volunteer chips hold source-evidenced events only (the Format selector covers formats). 4,293 format-only memberships were removed that day.
- **Facet rules (BL15, 2026-10-07, `pipeline/tag_facets.py`):** topic ancestry and keyword inference never reach Format-exclusive nodes (root, the former groups, 30 exclusive leaves): `db.build_tag_ancestor_map` skips those edges, so Running → Sports but not → Format, and Sports is a computed topic root. `db.upsert_event_tags` ends with `sync_event_format_tags`, which makes the event's Format-exclusive rows exactly what `event_type` implies (minus blocks) and adds a union leaf (Concert/Sports/Conference/Storytime); a merge (`replace=True`) can therefore neither drop the mirror nor revive topic-derived Format rows from crawl history. `scripts/sync_format_tags.py` (full rebuild, `/run-pipeline` Step 4) honours blocks the same way. **A union leaf (Concert, Sports, Conference, Storytime) present only because of `event_type` does not imply its topic parents**: backfill and the facet audit skip that derivation when `event_type == leaf`. A content-only leaf is never format-implied, so it always derives its parents, at extraction and in backfill/audit.
- **Facet health check:** `./venv/bin/python scripts/audit_tag_facets.py --output <new.json>` (exit 0 = converged) fails on Format drift, missing topic ancestors / `Other` fallback, cross-scope rows, present blocked pairs and aliases that rewrite a topic into a format. `--apply --backup <new.json>` repairs only the first two through the writer, under the lock, committing only on convergence. It also reports (never fails) Family-only-via-eligibility, delivery tags under a blocked Virtual and other shadowing aliases.
- Search aliases (`tag_aliases`) map natural terms to the leaves (gig→Concert, standup→Comedy Show, career fair→Fair, …). They help search/classification only: the writer strips a Format-exclusive tag that `event_type` does not imply.
- **Public UI separation (2026-09-08):** the date row has a dedicated FormatSelector, default **All Events** (only that box ticked; choosing a type selects it). Its 40 type checkboxes plus Other match exported `event_type` directly, OR within formats and AND with dates/topics. `export_tag_hierarchy` publishes `format_groups` (the eleven), `formats` (the former six, for older apps and links), `format_only_tags`, and a topic graph with all format-only nodes/parent links removed. The 10 shared topic identities above remain in the topic graph with content parents only (Sports remains a root). `event_types.FORMAT_TOPIC_NAMES` is shared by the exporter and legacy sync; do not infer this set from non-Format parents, because Sports has none. Popups label the format separately. **Display labels (2026-12-25):** `event_types.TYPE_LABELS` renames three formats for readers only (Open Practice → Drop-In Activity, Service → Worship Service, Drop-In Service → Walk-In Help); it is exported as `format_labels`, while the database, links and saved filters keep the stored names. The DB mirror remains for pipeline compatibility; browser filtering no longer relies on that mirror.

### Venue Types (parallel hierarchy)
The "what kind of place is the event at?" axis. These are deliberately separate from event types — a jazz show at a museum is `Jazz` (event) + `Museum` (venue), not nested.

**User ruling (2026-09-09): categories must reflect how people browse.** The user rejected "Beverage Venue" and chose familiar groups: **Food & Drink**, **Arts & Culture**, and **Outdoor**. Reducing root count alone is not a reason to invent a category. Public labels live in `frontend.venue_selector.labels`; the older database names remain stable identifiers only.

Use specific venue identities beneath those browsing groups: Food & Drink → Bar → Cocktail Bar / Dive Bar / Sports Bar; Arts & Culture → Performance Space → Theater / Comedy Club / Music Venue → Concert Hall / Jazz Club; School → Music School / Art School. Food & Drink also groups Restaurant (including Cafe and Bakery), Brewery, Winery, Distillery, and Lounge. Outdoor groups Park, Garden, Farm, Plaza, Rooftop, and Observation Deck. Arts & Culture also groups Museum, Library, Cultural Center, Historic Site, Arts Venue, Cinema 🍿 (reviewed venue type, BL23 2026-10-12: 98 locations) and Microcinema. Multi-parenting is appropriate for venue identities such as Community Garden (Garden + Park) and Fitness Studio (Gym + Studio). A venue type must not imply an event topic: Music School does not make every event Music, and Sports Bar does not make every event Sports. Independent roots such as Hotel remain valid when no useful broader category exists. Avoid collecting every venue below the generic Venue tag: that would add a click without improving navigation.

**Other venue policy (user ruling, 2026-09-09):** the former Attraction category
is labeled **Other** (stable key `attraction`). It is a catch-all only for reviewed
rare venue types that fit no existing category. Indoor Skydiving and Skatepark
now belong under Fitness & Recreation.
Prefer a suitable existing parent; rarity alone is not grounds to move an
established category. Use `scripts/promote_tag.py --scope venue --parent attraction`
for reviewed additions. Unreviewed terms stay keywords; never automatically put
all untagged venues into Other. Observation Deck is under Outdoor, and its three
venues must not retain the former Other membership solely from that old parent.

**Theater and Arena (user-approved 2026-12-25).** Theater 🎭 is a house for staged work, including the auditorium of an arts center; a mixed dance/music/performance room stays Performance Space, a company's office is Office, and Music Venue is added only when concerts are at least about half of the program. Campus halls carry their own use, not School/University. Arena 🏟️ (label "Arena & Stadium") is its own group, not part of Fitness & Recreation: people go there to watch. It covers stadiums, ballparks and field houses with seating; add Fitness & Recreation, Pool / Swimming or Music Venue only where the public also trains or swims there, or concerts are regular. **Farmers Market** 🌽 (2026-12-26, under Shop, whose label is "Shops & Markets", beside Flea Market) is the market or farm stand itself, Greenmarket included; the park, plaza or hall that hosts one keeps its own type. There is no type for shelters or roving companies: leave those untyped. `scripts/add_locations.php` adds every parent of the types it is given, warns when none of the tags is a real type, and leaves out area parents that contradict the region given or the state in the address.

**Fitness & Recreation** groups Gym, Pool / Swimming, Recreation Center, Skatepark, and Indoor Skydiving. Recreation Center also remains under Community Center. Outdoor skatepark locations retain their own Park/Outdoor memberships; Skatepark itself must not imply Outdoor because it includes indoor facilities. Backfill the new parent for every existing descendant location, not just locations in the original venue review.

**Event Hall** is the user's chosen category for dedicated rental venues for receptions, galas, conferences, and private parties, with Ballroom and Convention Center beneath it. Occasional private bookings do not make a gallery, bar, or hotel an Event Hall. Nightclub is an independent root. Venue, Event Space, Warehouse, and Nightlife Venue are search-only keywords; retain their IDs and memberships, but never promote them or blanket-map them to Event Hall. Classify a warehouse by its actual use. Choose a specific venue type for new locations; Other requires individual review.

The public venue selector uses venue-scoped curated identities and the explicit `frontend.filter_roots.venue` allowlist. Do not automatically classify mixed topic/activity subtrees as venues. Reviewed canonicalization and parent corrections live in the city config's `venue_taxonomy` policy. `scripts/audit_venue_taxonomy.py --output <new-report-path>` previews drift; applying requires `--apply --expect-config <reviewed-hash>`, creates a backup, takes the shared write lock, and validates convergence. It remaps synonym references and adds missing ancestors while respecting event tag blocks. Venue membership backfill is location-only; event topics never inherit venue parents. `scripts/audit_venue_memberships.py` separately audits `venue_taxonomy.membership_review`, including generic-only locations needing review and sourced description/name corrections. See [the hierarchy runbook](../../pipeline/tag_hierarchy.md) and [the September 9 audit](../notes/venue-taxonomy-2026-09-09.md).

### Virtual
Delivery method filter. Children: Online, Live Stream, Online Learning, Webinar, Zoom; Online Talk, Virtual Tour and Virtual Yoga are search keywords that still imply Virtual.

**Product policy (user ruling, 2026-08-16) — virtual events are mapped, not hidden:**

> "If a virtual event is associated with an organizer with a physical location, it should be mapped to that location. It is common for organizations to do a mix of in-person and virtual events; these should all be listed together, with a 'Virtual' tag on the virtual events for easy filtering if needed."

Consequences:
- A Zoom/online event pinned to its organizer's venue is **correct and intended**, not a geography bug. Do **not** suppress virtual events, and do **not** invent a shared "Virtual" location row — organizations' online and in-person programming belongs on the same pin.
- Every virtual-only event must carry the `Virtual` root (plus the most specific fitting child), because that tag is the *only* thing that lets a user filter them out.
- **`events.location_name` is the ground truth** for delivery method — it is the raw string from the source page. `locations.name` says where the organizer is, not how you attend. Never infer "in person" from a physical `location_id`; see the matching warning in `.claude/commands/audit-event-tags.md`.
- Genuine **hybrid** rows ("Online & In-Person", "Mary Chapel (IN PERSON) / Zoom") happen in person *and* stream — they are not virtual-only and must not be swept up by virtual-only passes.
- For wording, `delivery.is_online_only(name, [label, room], description)` tells virtual-only events apart (about 1,000 of 1,330 tagged ones, 2026-12-26). It says no when anything hints at a place, so its "no" is not proof of an in-person event.

### Free
Pricing filter, no curated children. (Most free-event signal lives in the `Free` keyword/alias layer.)

### Neighborhood (geographic)
Location filter (📍 emoji used uniformly across all descendants — borough, city, neighborhood). Structure: Borough/Region → Neighborhood names.
- **Manhattan**, **Brooklyn**, **Queens**, **Bronx**, **Staten Island**
- **Long Island**, **Westchester**, **Hudson Valley**, **Upstate**, **New Jersey**, **Connecticut**

The geographic place names live in `config/<FOMO_CITY>.yaml` under `geotags` (the single, city-agnostic source of truth, also read by the backend via `city_config.geotags()`). `build.js` writes them into the generated `src/data/tags.json` (gitignored), which the frontend fetches to hide neighborhood names from event tag displays (popups show event types, not locations).

## Tag Disambiguation (homonyms)

Some tag names have genuinely distinct meanings depending on context (e.g. "Pool" = swimming or billiards; "Drama" = stage or film). Rather than forcing one meaning or multi-parenting (which causes filter pollution since events get *all* parent ancestors), these are split into named variants like `Drama / Theater` and `Drama / Film`. The pipeline picks the right variant by inspecting an event's other tags.

- **Storage**: variants are sibling rows in `tags` with names of the form `Foo / Bar`. The frontend strips the ` / Bar` suffix for display via `Utils.getTagDisplayName()` (chips, popups, quick filters, the venue selector). The topic selector (`src/js/ui/tagSelector.js`) has its own contextual rule: in the tree a variant drops the half its parent row already says (Film › "Horror", but Opera › "Film"), and where there is no parent row (button, active list, aria labels) it reads "Horror (Film)".
- **Disambiguation rules** live in the `tag_disambiguations` table:
  - `ambiguous_alias` — normalized form of the AI-emitted tag (e.g. `drama`)
  - `context_tag_id` — the rule fires if this tag (or any of its descendants) is among the event's co-tags. NULL means unconditional fallback.
  - `target_tag_id` — which variant to use
  - `priority` — the variant with the most matching co-tags wins; priority breaks ties
- **Pipeline integration**: `process_tags()` in `pipeline/processor.py` defers ambiguous aliases during the main loop and resolves them in a second pass once co-tags are known. Rules are loaded via `db.get_tag_disambiguations()`. A name that can be another's context is resolved first (`_ambiguous_order`: Comedy before Solo Show); names that wait for each other keep their listed order.
- **Default fallback**: every alias should have one rule with `context_tag_id=NULL` and `priority=0` — this is the variant chosen when no co-tag matches.

Currently split: Avant Garde (Art / Music), Pool (Swimming / Billiards), Open Mic (Music / Comedy / Poetry), Storytelling (Theater / Literature / Community), and the medium splits below. Context-only rules (2026-10-07): `qa` → Q&A with Film, `rb` → R&B with Music, `indianclassical` → Indian Dance keyword with Dance; each falls back to the plain name. Party (2026-12-26): `party` → Party / Family with Family, else Party. `q&a` and `qanda` follow the `qa` rule.

**Words with an everyday second meaning (2026-12-26; decisions.md "Tag pictures and eight ambiguous words").** The curated tag keeps its one meaning; the other meaning is a search-only keyword without a topic of its own: `openplay` → Open Play with Family, Drop in with Sports or Games; `soloshow` → Solo Exhibition with Art, else Solo Performance; `retrospective` → Retrospective with Film, else Artist Retrospective; `residency` / `artistresidency` / `artistinresidence` → Artist Residency with Art, Residency with Music, Comedy, Theater or Nightlife; `newrelease` → New Music with Music, else New Release; `youngartist` → Youth Art with Art, else Young Artists; `repertory` → Repertory with Film, Repertory Dance with Dance; `matinee` → Matinee with Film, Matinee Show with a live topic. Do not add these words back as plain aliases.

### Medium variants (user ruling 2026-11-20; `pipeline/medium_variants.py`)

The user rejected genre roots (Horror and Mystery as top-level topics) and asked for one consistent rule.

- **R1. Media roots.** Film, Theater and Literature are *media roots*: Film = screenings, Theater = live stage
  performance, Literature = books and reading. A tag may imply a media root only when its members are events in that
  medium, or practice of that craft (classes and workshops). Every other topic root is content and is not governed by
  this rule.
- **R2. An event's medium**, in order:
  1. `event_type`: Screening → Film, Theater Show → Theater, Reading → Literature.
  2. Practice types (Class, Workshop, Camp, Open Practice): never a mislabel, never a reason to split.
  3. Otherwise a medium-marker co-tag (Cinema, Movie Night … / Live Theater, New Play … / Book Club, Author Talk …).
  4. Otherwise none.
- **R3. Split, re-home or leave.** Count a tag's live upcoming members per medium.
  - **Split** when two or more media each have ≥ 5 members and ≥ 5 % of the medium-known members.
  - **Re-home** to the one qualifying medium when it differs from the current parent.
  - **Leave** the tag otherwise.
  - The 2026-11-20 measurement was bimodal: ≥ 9 % or ≤ 3 events. Strays below the floor stay with the weekly
    audit's blocks. Re-measure at the 90-day hierarchy check.
- **R4. Naming.** Variants are `<Tag> / <Media root>` and display as the bare word under their medium. A curated tag
  that already names the concept in one medium is consolidated into the variant (Horror Cinema → Horror / Film, Film
  Premiere → Premiere / Film). Medium-named keyword children become aliases of their variant.
- **R5. Parents.**
  - A variant's parent is its media root.
  - The bare tag stays curated only when it has a non-media parent (Opera → Music, Disney → Family); its variants
    then also sit under it.
  - Otherwise the bare tag is demoted to a keyword: id, aliases and search are kept.
- **R6. Selection.**
  1. The event's own `event_type` wins. A media type whose medium has no variant gets the bare tag, never another
     medium's variant.
  2. Otherwise exactly one co-tag implying one of the family's roots. The roots themselves and family members are
     not evidence.
  3. Otherwise the **bare tag**: a search keyword, with no chip and no media root (user ruling F1). The older
     Drama, Musical and Biography splits follow the same rule, including the keyword fallback (F2).
  4. Old links and interests with a bare split name are not redirected (F3).
- **R7. Children of a split tag.**
  - A curated child with < 5 live members is demoted to a keyword (2026-11-20: Body Horror, Supernatural, Vampire,
    Crime Thriller, Psychological Thriller).
  - A child that has another parent keeps that parent (Espionage → Film).
  - Keyword children lose their inference edge.
- **R8. Never:**
  - new top-level roots for genres or attributes (Food, Nature and Accessibility were approved one by one on 2026-12-25);
  - one tag under several media roots (the old Sci-fi → Film + Literature);
  - a media root implied for members that are not in that medium.

**Mechanism.** `event_type` is assigned after the merge, by `/classify-event-types`, so extraction cannot see it.
- **Extraction.** `tag_disambiguations` holds only co-tag rules (the media root or any descendant, priority 100)
  and the bare fallback (NULL context, priority 0). Families are listed in the city config
  `tag_hierarchy.medium_splits`.
- **Event level.** `medium_variants.resolve` applies R6.
  - The merge calls `gate_event_tags` for a matched typed event, beside the occasion gate. It also rewrites that
    source's `crawl_event_tags` to the same name, so the tag vote never splits one genre across bare and variant
    spellings.
  - The end-of-merge occasion sweep also runs `medium_variants.sweep`.
  - `/classify-event-types` step 5 runs `pipeline/medium_variants.py --apply` once new types are written.
  - Untyped events (between their first merge and classification) keep what extraction chose.
  - A replaced tag's ancestors that no remaining tag implies are dropped. The event's own medium root is never
    dropped. Blocks are honoured, and a second run changes nothing.
- **Audit.** `audit_tag_facets.py` reports, without failing, `medium_variant_contradicts_event_type` and
  `medium_split_bare_on_typed_media_event`.

**Split 2026-11-20:**

| Family | Variants | Bare tag after the split |
|---|---|---|
| Horror | Film, Literature, Theater | keyword |
| Mystery, Sci-fi, Fantasy, Thriller, Romance, Anime | Film, Literature | keyword |
| Premiere | Film, Theater | keyword |
| Opera | Film, Theater | curated under Music |
| Disney | Film, Theater | curated under Family |
| Drama, Musical | Film, Theater | keyword |
| Biography | Film, Literature | keyword |

Re-homed: Repertory, Matinee and Crime → Film; Spoken Word → Literature only. Broadway sits under Theater only.

**Comedy (2026-11-27):** bare **Comedy** stays the curated live-comedy root. Screenings carry **Comedy / Film**, which
sits under Film only, so the Comedy chip holds no films. Theater Shows and Readings keep bare Comedy.
- Theater was not split, although it cleared the floor (203 of 443 medium-known members). Most of those Theater
  Shows are drag, cabaret, variety or solo comic acts, not plays.
- Two extensions:
  - A family may list a single media root when its bare tag keeps a curated non-media home (a filter root, or a
    non-media parent).
  - `tag_hierarchy.medium_split_home_types` (`Comedy: [Comedy Show]`) lists event types that are the bare tag's own
    home. They keep the bare tag and ignore film co-tags.
- Rom Com is re-homed under Comedy / Film.
- Numbers and the blocks: decisions.md, "Cross-medium genre tags".
- **Child conflicts (2026-12-04).** A screening resolved to Comedy / Film that keeps a curated Comedy child (Dark
  Comedy, Slapstick, Physical Comedy) still implies bare Comedy, so the facet audit's ancestor repair would re-add it
  and the next sweep remove it. `medium_variants.sweep` now blocks the bare base on such an event (reason
  `medium_variant_child_conflict`, `child_conflicts()`), as the 11-27 ruling did by hand for its four screenings.

**Visual-art subjects (2026-12-04).** Painting, Photography, Drawing, Sculpture, Printmaking, Ceramics … are visual
media under Visual Arts. A tag under one visual medium must be that medium's own technique, material, movement or
medium-named form (Watercolor, Oil Painting, Landscape Painting, Handbuilding, Letterpress, Nature Photography). A
subject any medium can depict sits under **Visual Arts**, like Landscape Art and Botanical Art: Still Life,
Portraiture, Cityscape and Sunset Art moved off Painting (config `tag_hierarchy.parents.event`). This is the R3 "leave
under a neutral home" outcome, not a split: no second medium reached the 5-member floor (Still Life: Painting 8,
Drawing 2, Photography 2; Portraiture: Painting 8, Drawing 3, Photography 2, Collage 2, plus 10 past film-portrait
screenings). Re-measure at the 90-day hierarchy check (`.scratch/fix1204/taxonomy/measure_visual.py`).
Evidence and the inventory are in `.scratch/backlog-1120/taxonomy/POLICY.md` and `RESULT-phase2.md`.

## Tag Aliases

The `tag_aliases` table maps variant keyword names to canonical curated tags. Unlike `tag_rules` rewrites (which handle formatting like `18plus` → `18+`), aliases handle semantic equivalence (different names for the same concept).

- **Database**: `tag_aliases(tag_id, alias)` — alias is PK, tag_id FK to `tags.id`
- **Site default tags** (`website_tags`): added by website id to every record of a crawl and of its detail pages. A default `Free` is withheld when the event's own text has price wording (`processor._PRICE_WORDING_RE`); one the extractor read from the page stays. Give a site a default `Free` only when it says that all its programs are free: NYPL, Brooklyn, Queens, Somerset and Monmouth libraries have it (evidence `.scratch/free-1225/report.md`), Long Island libraries charge for driving courses and must not. Free with paid admission or a compulsory minimum is not free: add an `event_tag_blocks` row.
- **Pipeline**: `tag_canonicalization.py` resolves alias chains to their terminal target and rejects cycles or conflicting normalized destinations. `process_tags()` resolves rewrite chains, canonicalizes known spellings after CamelCase/region formatting, and defers context-dependent homonyms. Website default tags use the same resolution.
- **Export**: aliases are included in `tag_hierarchy.json` as an `aliases` field on each tag entry
- **Frontend**: aliases are indexed for search — typing "bingo night" surfaces the "Bingo" filter

**Alias writes**: use `db.upsert_tag_alias(cursor, alias, tag_id)` under the shared
`write_lock`. It refuses an alias whose key names a *different* curated topic (aliases
resolve before curated names at ingestion, so `musical theater → Theater Show` erased the
Musical Theater genre into a format; 13 such rows were removed 2026-10-07). Format-only
names may still redirect to their topic (Game → Games). It validates normalized destinations and cycles before writing while
preserving human-readable alias spelling for phrase search. Do not recreate the
retired `Benefit → Fundraiser` back-edge or the removed `fundraiser`/`gala → Benefit`
aliases: Fundraiser and Gala are curated topics; the Benefit format comes from
`event_type`. Existing curated tag identities remain distinct.

**Historical repairs**: `scripts/reconcile_tag_aliases.py` previews alias flattening
and keyword spelling/alias repairs. Application requires a reviewed config hash,
new backup/output paths, and the write lock. It reconciles active event tags and
all crawl history, honors/copies tag blocks, and verifies convergence before
commit. Curated source tags and contextual homonyms are protected; this is not
a hierarchy or Format migration. Keep old tag rows so existing names/references
are not silently deleted.

**Reviewed curated consolidation** (the surviving tag keeps its own parents; it takes over the retired name's only when it has none): `scripts/consolidate_tag_aliases.py` accepts an
explicit source→canonical JSON map and requires a preview config hash plus new backup
for `--apply`. Under `write_lock`, it migrates all event memberships (including archived),
venue memberships, crawl/website names, incoming aliases, rewrite destinations,
disambiguation references, and DAG edges. Source IDs remain as keyword rows; blocks
are retained/copied. Format identities and alias chains in the supplied mapping are
rejected. The public export includes `tag_redirects` for retired name compatibility;
Interests and old tag links migrate to canonical names. See
[the format/alias implementation](../notes/format-selector-2026-09-08.md).

**Search/filter contract** (2026-09-08): event text search includes event tags,
including keywords; aliases match canonical tag suggestions and the chip bar.
Keywords remain excluded from the browsable chip list. Exact event names rank
ahead of incidental text matches. Inclusion/exclusion share the scoped event + venue +
organizer curated tag index; dynamic/viewport counts use the same membership. Preference
ranking's deliberate avoidance of inherited venue audience tags is separate.

Examples of alias types:
- Overly specific: "Bingo Night" → Bingo, "DJ Set" → DJ, "Open Mic Night" → Open Mic
- Synonyms: "Live Music" → Music, "RnB" → R&B, "Mahjongg" → Mahjong
- Borough prefixes: "Brooklyn Comedy" → Comedy, "Queens Nightlife" → Nightlife
- Plurals: "Musicals" → Musical, "Paintings" → Painting

## How Tags Flow

1. **Pipeline extracts keywords** — AI assigns raw keyword tags to crawled events
2. **`tag_rules` rewrites + `tag_aliases`** — normalizes keywords and maps aliases to canonical tags during processing
3. **`event_tags` stores direct tags** — both curated and keyword types
4. **Backfill propagates topic ancestors** — `scripts/backfill_category_tags.py` adds topic ancestor tags to `event_tags` so an event tagged "Latin Jazz" also gets "Jazz", "Music" (never Format nodes; blocks bind; see the facet rules above). Format membership comes from `event_type` via the writer/sync
5. **Export** — `pipeline/exporter.py` exports `src/data/tag_hierarchy.json` (with aliases) for the frontend filter panel
6. **Frontend filters** — flat set intersection on `event_tags`, no tree traversal needed

## Key Functions

- `scripts/backfill_category_tags.py` — propagates ancestor tags to `event_tags`; run after hierarchy changes
