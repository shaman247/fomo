# Classify Event Types Command

Populate the `events.event_type` column by classifying events against a fixed
taxonomy. The classifier runs as Claude (no Gemini call), reading event name +
description + venue + tags + occurrence shape and assigning one type per event.

## Taxonomy (40 types + Other catch-all, 11 groups)

> The exact storable label strings are also defined in `pipeline/event_types.py`
> (`VALID_EVENT_TYPES`) — the machine-readable single source of truth. When you
> add or rename a type, update **both** this doc and that module.
>
> Three types show a clearer name on the site (`TYPE_LABELS` in that module):
> `Open Practice` reads "Drop-In Activity", `Service` "Worship Service" and
> `Drop-In Service` "Walk-In Help". Always store the name used in this doc.

The organizing question is **"what is the attendee doing?"** — orthogonal to
content tags. A "Jazz Concert" is `Concert` + content tag `Jazz`;
a "Jazz Workshop" is `Workshop` + content tag `Jazz`. Same
content, different *type*. **Do not introduce types that duplicate content
tags** (e.g. no `Dance` type — a dance show is `Theater Show` + `Dance` tag).

The groups below are how the site lists the types (`EVENT_TYPES_BY_CATEGORY`,
decisions.md "Event categories"). They are never stored: choose the type by its
own description, not by the name of its group.

### Shows — an audience watches a billed showing
- **Concert** — billed musical act(s); attendee watches/listens
- **Theater Show** — any billed stage performance: scripted play, dance, opera, drag, burlesque, magic, musical theater. (Genre lives in content tags.)
- **Comedy Show** — stand-up, sketch, improv lineup billed as comedy
- **Screening** — film/video with a fixed start time

### Classes — learn, make or train with someone who leads it
- **Class** — instructor-led skill-building with a **curriculum or level**: language course, ceramics 101, dance level 2. Multi-session implied.
- **Workshop** — **single-session** hands-on making (cocktails, bookbinding, mosaic). One-off making event with an instructor.
- **Fitness** — yoga, run club, dance fitness, group exercise where the point is the body workout
- **Camp** — multi-day immersive program, usually kids/teens

### Activities — take part, on your own or with others
- **Open Practice** — **recurring drop-in participatory with no curriculum or level**: figure drawing, jam session, open mic, social dance practica, meditation sits without religious framing, affinity-group swim/climb/skate sessions
- **Game** — structured play with a win condition: trivia, MTG, bingo, scrabble, tournaments, **esports/LAN parties**
- **Storytime** — a session where a **leader reads aloud to children**, usually with songs, rhymes or movement: storytime, toddler time, baby lapsit, bilingual storytime, Drag Story Hour, books-and-babies. (Added 2026-12-25: 706 of 997 `Reading` rows were children's storytimes, which hid the author readings and poetry.)
  **Boundary rules:**
  - An **author reading or book talk** → `Reading`, also for a children's author, unless the author simply leads the library's storytime.
  - A children's **book club that discusses** the book → `Discussion Group`.
  - A course with a **curriculum**, level or enrollment for a term → `Class`. Registration or an age range alone does not make a storytime a `Class`.
  - A **craft or STEM session with a book** → `Workshop`, unless the read-aloud is the main event ("Storytime & Craft" is `Storytime`).
  - **Movement is the point** (Storytime Yoga) → `Fitness`. A billed **concert or stage show** with a story ("Symphonic Storytime") → `Concert`/`Theater Show`.
  - **Free play without a read-aloud** (Lapsit Playdate, open-play Toddler Time) → `Open Practice`. "Toddler Time" and "Baby Time" are used for both, so read the description.
  - Children **reading to someone** (Read to a Therapy Dog) → `Open Practice`/`Drop-In Service`: nobody leads a read-aloud.
  - **Storytelling for adults** → `Reading`, or `Theater Show` when it is a billed stage show.
- **Volunteer** — labor-donation event (food pantry, park cleanup, tax prep, mentoring)
- **Tasting** — a **guided sampling of food or drink is the main event**: wine/beer/whiskey/sake flights, cheese-and-wine pairings, distillery and cidery tastings, "meet the winemaker" pours, in-store bottle samplings. The attendee is actively sampling and evaluating, which is why this is not a `Market`.
  **Boundary rules** (added 2026-09-02 after ~120 events were found split four ways across `Workshop`/`Class`/`Pop-Up`/`Mixer` — the same venue's tastings were landing in different types, which made the Format facet useless for them):
  - Sampling is the **draw** → `Tasting`, whether or not instruction is explicit. Do NOT split on "was there a teacher": that was the accidental axis that produced the inconsistency.
  - You **make** something (blend your own, cook, cocktail-building class with a curriculum) → `Workshop`/`Class`.
  - The tasting is **incidental to a different billed draw** → type the draw: a wine tasting with a billed live act is `Concert`, a ticketed **fundraiser** is `Benefit`, a comedy show called "Tasting Menu" is `Comedy Show`, yoga-plus-food is `Fitness`.
  - **Not food or drink** → not a `Tasting`. Library "book tasting" programs are `Discussion Group`/`Drop-In Service`.
  - A **festival**-scale multi-vendor pour (dozens of tables, festival branding) stays `Festival`; a single-venue pour is `Tasting`.
  - **Tour + tasting** (added 2026-09-02 after the backfill hit this repeatedly): an **on-premises** tour-and-flight at the producer — distillery, winery, sake brewery — is a `Tasting`; a **neighborhood or vehicle** tour that includes tastings (food-cart tour, trolley tour, coffee walking tour, cider-tasting sail) stays `Tour`, because the itinerary is the product.
  - **Seated multi-course meals are not tastings.** A plated wine dinner, chef's table, or ticketed guest-chef dinner is `Pop-Up`/`Party`/`Class` per its own draw, even when a winemaker presents between courses. The line is **flights and pours vs. a meal**.
  - **Demonstrations and certifications are not tastings**: a cooking demo with sampling is a `Talk`/`Class`; a server certification course is a `Class`.
- **Outing** — group outdoor activity not framed as instruction or place-learning: social bike ride, group skate, casual group walk
- **Self-Paced Challenge** — a program you complete **on your own time across a published window**, with no session to attend: library reading challenges and reading logs, film challenges, "1,000 Books Before Kindergarten", Inktober drop-in prompts, decorate-at-home-and-return contests, photo challenges. The venue supplies the prompt, sheet, log or materials; the dates bound the window, not a gathering.
  - **The occurrence shape is the tell.** These rows carry a date span or bare dates with **no clock time**. A row with a start *time* is a scheduled session — type it `Workshop`/`Game`/`Class` by what happens in the room, however "Challenge" its name is ("Lego Challenge", "Engineering Challenge: Bridge Builders", "Chess Challenge").
  - **Boundary with the junk filter (they must agree):** an entry you simply *send in* — an open call with a submission deadline and nothing to do at the venue — is **not an event at all**; `processor.is_obvious_non_event`'s `open_call_contest` rule drops it upstream and it should never reach classification. The line is venue-side participation: "grab a challenge sheet at the library", "pick up your reading log", "stop by every day in October" → `Self-Paced Challenge`; "submit your ideas by December", "deadline to enter" → junk.
  - **Pick-up kits** (a craft, STEAM or "Alphabits" kit collected at a desk and done at home, no session; BL90, 315432/315478) → `Self-Paced Challenge`, never `Workshop`: nobody instructs and nothing happens in the room. A kit handed out *at* a timed, instructed session is that session's type (`Workshop`/`Class`). Most "Grab & Go" / "Take-Home Kit" titles never get here: `processor._is_take_home_kit` drops them upstream.
- **Drop-In Service** — show up to receive **individualized free service**: legal clinic, mock citizenship interview, drop-in resume help, library tech help, 1:1 consultations (career, design, HR), mobile health van, period pantry, community acupuncture by donation, free haircuts. Different from `Volunteer` (you receive, not give labor) and `Workshop` (no group instruction).
- **Exam** — a scheduled sitting where the attendee is **formally assessed**: SAT/PSAT/ACT practice exams (in person or proctored online), certification and licensing exam sessions (amateur-radio VE session, civil service, notary). Different from `Class` (instruction *about* a test — "Citizenship Exam Prep", "SAT Prep Course" — is a `Class`, not an `Exam`) and from `Drop-In Service` (you are being measured, not served). An **audition** is not an Exam: it is a selection call, and is typed by what the attendee does on the day.
- **Voting** — **in-person voting at a designated poll site**: early-voting days, Election Day poll hours. A genuine dated civic occurrence with posted hours. Different from `Civic Meeting` (a poll site has no agenda and convenes nobody), `Drop-In Service` (a civic transaction you perform, not a service delivered to you), and `Volunteer` (poll-worker *shifts* are `Volunteer`). Voter-registration drives, candidate forums and "know your ballot" sessions are **not** Voting — they are `Drop-In Service`/`Civic Meeting`/`Talk`.
  - Prefer **one event with one occurrence per voting day** over one event per day. Nine consecutive "Early Voting Oct 24th … Nov 1st" rows for a single poll site is an extraction defect, not nine events.

### Exhibits — look around at your own pace
- **Exhibition** — gallery/museum show with a defined open run. Static single-piece installations you view at your own pace live here too. (A *scripted, sensory, time-slotted* environment you move through is `Immersive Experience`, not Exhibition.)
- **Immersive Experience** — a ticketed, time-slotted, multi-sensory environment or scenario the attendee is enveloped in: museum overnights, dining-in-the-dark, scent/sensory journeys, interactive narrative installations, immersive wellness retreats. Different from `Exhibition` (self-paced viewing of works on a run), `Theater Show` (no billed stage performance), and `Tour` (not place-learning). The event is sold as an "experience."
- **Open House** — venue opens normally-gated space (museum free Fridays, school open house, open studios, artist-residency open hours)

### Markets — go from stall to stall
- **Market** — vendor-driven commerce: flea market, greenmarket, craft bazaar, vendor fair. Attendee browses to buy.
- **Fair** — booth/table-walking convening where the attendee circulates among many exhibitors to gather information, meet representatives, or sign up: career/job fair, college or grad-school fair, resource or benefits fair, volunteer fair, health fair. Different from `Market` (vendors selling goods — a fair's tables recruit and inform rather than transact), `Exhibition` (curated works on view, not staffed booths), `Open House` (one venue opening its own doors, not many organizations convening in a hall), and `Festival` (multi-act programming sprawl — a "street fair" or "renaissance faire" is `Festival`/`Community Celebration` despite the name).
- **Pop-Up** — venue hosts a one-off guest artist/vendor that doesn't fit the Market pattern: tattoo day at a bar, food pop-up at a brewery, plant giveaway, pet portrait session at a café. Different from `Market` (single guest, not vendor sprawl) and `Workshop` (no instruction).

### Festivals — a big public occasion with many parts
- **Festival** — multi-act, multi-day curated programming sprawl (film fest, multi-stage music fest, citywide arts week). NOT markets/bazaars (those are `Market`).
- **Community Celebration** — a public, festive gathering marking a civic, seasonal, or milestone occasion with light mixed programming, open to all ages: anniversary celebrations, "X Day" community/neighborhood days, park/plaza celebrations, holiday family days, seasonal kickoffs ("Summer Celebration", "School's Out"). Different from `Festival` (multi-act/multi-day sprawl — Celebration is typically single-day and occasion-anchored), `Ceremony` (formal ritual observance — Celebration is festive, not ritual), `Party` (adult mixer/nightlife — Celebration is civic/family/public-occasion), and `Benefit` (no fundraising program).

### Parties — being among others is the point
- **Party** — themed celebratory social gathering: brunch party, holiday party, birthday, dance party that isn't a Club Night. Festive framing is the tell. The default for a social gathering when nothing else fits **and the event is celebratory**.
- **Club Night** — DJ-driven late-night dancing. **Weekly recurring DJ + dancing → Club Night** regardless of "Party" in the name.
- **Mixer** — a **hosted, low-key gathering whose purpose is meeting people or being among a group**, with no celebratory or nightlife framing: coffee hours, member receptions, networking events, meet-and-greets, happy hours, speed-dating, newcomer socials, alumni/affinity socials. Typically daytime or early-evening, often organised by an institution (university office, museum membership, library, professional group). Different from `Party` (celebratory/festive — a Mixer is sociable but not a celebration), `Discussion Group` (a facilitated topic is the point — a Mixer has no agenda), `Talk` (no billed speaker), `Community Celebration` (public/civic occasion), and `Open House` (touring a space, not meeting people).
  **Gallery opening / closing / artist receptions are `Mixer`.** They are point-in-time social events where you look at work and meet people; the exhibition's own open run is a separate `Exhibition` row. Do not type a reception `Exhibition`.
  **Speed dating and singles/friend-matching events are `Mixer`** — meeting people is the entire purpose.
  **Watch the false friends.** "Happy hour" and "social" in a name are not sufficient: a happy hour with a **billed DJ or live act** is `Club Night`/`Concert`, a **bar crawl** is an `Outing`, a **paddle/hike/kayak social** is `Outing` or `Fitness`, a **co-working session** is `Open Practice`, and something like "Social Media Marketing" is a `Class`/`Talk` that merely contains the word.
- **Watch Party** — group viewing of a broadcast (World Cup, album listening)
- **Benefit** — fundraiser / gala / awards ceremony with a **mixed program** (cocktails + auction + performance + dinner). Different from `Concert` (single billed perf), `Party` (celebration, no program), and `Mixer` (no fundraising, no program).

### Talks — listen to people speak
- **Talk** — lecture, panel, single-topic informational session; audience listens. Industry panels (Tech Week) live here.
- **Reading** — single-author or panel reading, book talk, poetry reading. Read-alouds for children are `Storytime`.
- **Conference** — a **multi-speaker professional or academic convening with a programmed agenda** that attendees register for: conference, summit, symposium, convention, annual meeting with sessions. Usually half a day or longer, often multi-track or multi-day. Different from `Talk` (one lecture or one panel — a single industry panel during Tech Week is still `Talk`), `Fair` (an exhibitor/vendor floor you browse — a trade show without a session program), `Festival` (multi-act celebration), and `Civic Meeting` (governance agenda). A "summit" that is really one panel discussion is `Talk`.

### Meetings — come together around a topic, a faith or a public matter
- **Discussion Group** — discussion-based book club, support group, study circle, peer-led topical discussion. Repeating convening around shared interest, no liturgy and no governance agenda.
- **Civic Meeting** — community board hearing, town hall, advocacy group meeting, governance session
- **Service** — **religious** ritual requiring liturgy/ritual/clergy/consecrated space. Worship, Mass, vespers, sermon, zazen with a teacher, secular humanist Sunday platform.
- **Ceremony** — **secular/civic** *formal/ritual* observance: flag raising, civic memorial, dedication, naming, swearing-in, awards ceremony without performance program. The defining mark is a ritual/formal moment, not festivity. A festive public occasion (anniversary party, "X Day" celebration, holiday family day) is `Community Celebration`, not Ceremony. Different from `Service` (religious), `Festival` (multi-act).

### Tours — explore a place
- **Tour** — docent-led or self-guided exploration of place: walking tour, garden tour, birding, factory tour

### Sports — a game or match to watch
- **Sports** — physical, in-person game/match watched as spectator (esports is NOT Sports — see `Game`)

### Catch-all
- **Other** — Use ONLY when an event is genuinely a real event but none of the 40 types above describe its structure. Prefer the closest-fitting real type over `Other` whenever defensible. If `Other` accumulates a recurring pattern (3+ events of the same shape), the taxonomy probably needs a new type — flag it for review. Do NOT use `Other` for junk rows (closures, submission calls, marketing) — those go to `UNKNOWN`.

## Decision rules

1. **Type the event, not the occurrence.** A multi-week theater run is one
   `Theater Show`, not 14 of them. Span carries duration, not type.
2. **Festivals contain performances.** Type the container as `Festival`; if
   individual lineup slots are separate event rows, each gets its own
   performance type. Markets are `Market`, not `Festival`.
3. **Trivia/bingo/MTG/esports/LAN → `Game`** — structure is "show up, play,
   see who wins." Sports = physical, in-person spectator events.
4. **Outdoor movie series** → `Screening`. Outdoor concert series → `Concert`.
   The "social/picnic" framing is context, not structure.
5. **Workshop vs Class vs Open Practice triangle:**
   - **Workshop** = single-session hands-on with instructor
   - **Class** = multi-session with curriculum or level number
   - **Open Practice** = recurring drop-in, no curriculum, no level. Open mic,
     jam, figure drawing, meditation circle, climb/skate/swim affinity night.
6. **Walking tours vs walking classes vs group walks** — Tour learns about
   place; Class learns a skill; Outing is casual recurring walks/rides.
7. **Service requires liturgy or ritual.** Mass, worship, zazen-with-teacher,
   formal religious ceremony, civic memorial. Wellness meditations without
   religious framing → `Open Practice`. Religious classes (Bible/Torah/sutra
   study with curriculum) → `Class`.
8. **Open House** is for normally-gated venues throwing open the doors (museum
   free hours, school open house, artist-residency open studios). `Exhibition`
   is when there's a curated show on view. `Market` is when vendors are selling.
   `Fair` is when many organizations staff tables to recruit/inform.
   **Fair vs Market vs Festival — go by what the tables are for, not the word
   "fair" in the name.** Tables recruiting, advising, or signing people up
   (career, college, grad school, volunteer, health, benefits, resource,
   housing, camp) → `Fair`. Tables selling goods (craft fair, vendor fair,
   holiday market, book fair with a sales floor) → `Market`. Street
   fairs/festivals, renaissance faires, county fairs with rides and stages →
   `Festival` or `Community Celebration`.
9. **Benefit/Gala vs Party vs Concert:**
   - If billed as fundraiser **with mixed program** (cocktail hour + auction +
     speeches + performance) → `Benefit`
   - If single billed performance with "benefit" framing → `Concert` or `Theater Show`
   - If pure networking/mixer with no program → `Mixer`
   - If celebratory party with no program → `Party`
10. **Civic Meeting vs Discussion Group vs Talk:**
    - Governmental/advocacy agenda → `Civic Meeting`
    - Peer-led topical convening (book club, support group) → `Discussion Group`
    - Single billed speaker/panel → `Talk`

    - **Silent reading / Silent Book Club boundary:** a scheduled gathering whose
      main activity is quietly reading your own book is `Open Practice`, including
      sessions with brief introductions, optional recommendations or chat afterward.
      No assigned book does not, by itself, settle the type: a facilitated discussion
      of a shared topic remains `Discussion Group` (for example, a mortality-themed
      reading session followed by guided reflection). Classify the described activity,
      not the club name or the source calendar's broad "Book Discussion" category.
      A "reading party" is not `Party` without a celebratory program, and reading
      your own book is not a performed `Reading`. If the listing gives only a name,
      inspect the organizer's program description before changing an existing type.
11. **Theater Show is the umbrella for any billed stage performance.** Drama,
    dance, ballet, opera, drag, burlesque, magic, musical theater all live here.
    Genre lives in content tags (e.g. `Drag Show`, `Ballet`, `Musical`).
12. **Immersive Experience vs Exhibition vs Theater Show.** If the attendee
    moves through a scripted, sensory, time-slotted *environment* (museum
    overnight, dining-in-the-dark, scent journey, interactive narrative) →
    `Immersive Experience`. If they view works at their own pace on an open run
    → `Exhibition`. If they watch a billed stage performance → `Theater Show`.
13. **Community Celebration vs Festival vs Ceremony vs Party.** Festive public
    occasion (anniversary, "X Day", park/holiday/seasonal celebration, family
    fun day) → `Community Celebration`. Multi-act/multi-day curated sprawl →
    `Festival`. Formal/ritual civic observance → `Ceremony`. Adult
    celebratory/nightlife → `Party`. Low-key hosted meeting-people gathering
    (coffee hour, reception, networking) → `Mixer`.
14. **When two types are plausible**, choose the one that describes the
    *primary attendee experience*.

## Pre-classification junk filter

Reject these patterns before classifying — they're not events:
- Title is a closure / holiday observance ("Memorial Day Observation", "Closed for Holiday", "Building Closed")
- Title is a call for submissions / applications ("Submissions: …", "Open Call")
- Title is venue marketing ("Private Events", "Dinner Service", "Available for Booking")
- Title is a placeholder ("TBD", "No Name", "Untitled") with empty description
- Description equals "No description available" AND name is generic AND single occurrence at single venue

For these, output `UNKNOWN` and flag for upstream extractor cleanup.

## Workflow

### Mode A: Backfill existing events

1. Pull a batch of un-classified events (LIMIT 500-1000) with their `name`,
   `short_name`, `description`, `location_name`, `sublocation`, `tags`,
   `section`, `occ_count`, `span_days`. Write to a JSON file **inside a
   per-run directory**: `.scratch/etypes/<YYYYMMDD-HHMM>/batch<N>.json`.
   Never reuse a bare `.scratch/etypes/result<N>.json` — a 2026-09-04 run
   found stale `result1..4.json` from an earlier session there, and a naive
   "does the file exist" merge would have applied the previous run's labels
   to this run's event ids.
2. Spawn a sub-agent: hand it the JSON file path and **this entire command
   prompt**, ask for `[{"id": N, "type": "Label"}, ...]` output written to
   `result<N>.json` **in the same per-run directory**.
3. **Guard before merging:** refuse any result file whose set of ids is not
   exactly the set of ids in the batch file it was generated from (and whose
   mtime is older than the batch file). Then bulk-update:
   `UPDATE events SET event_type=%s WHERE id=%s` for each row.
4. Repeat until `event_type IS NULL` count is 0.
5. Then run `./venv/bin/python pipeline/medium_variants.py --apply`. The new types decide which medium variant a split genre carries (Horror / Film, / Literature, / Theater …; see tag-system.md "Medium variants").
6. Then run `./venv/bin/python scripts/sync_format_tags.py --sync`. It writes the format tags the types imply and gives an event without a topic the one its type names (Concert → Music, Theater Show → Theater …; `tag_facets.TYPE_TOPIC`).

### Mode B: Pipeline integration

`/run-pipeline` Step 4 runs Mode A scoped to `event_type IS NULL` active events
after each pipeline run (post dedupe/hide/merge), so new events get typed
automatically without a manual full backfill. This is the current integration.

A future tighter option: classify each event at insert time inside
`pipeline/merger.py` using a single-event prompt that embeds this taxonomy,
storing on the `events` row directly. Not yet implemented — the post-run
sweep in Mode B above is the sustaining mechanism for now.

## Valid type labels (exact strings for storage)

`Concert`, `Theater Show`, `Comedy Show`, `Screening`,
`Class`, `Workshop`, `Fitness`, `Camp`,
`Open Practice`, `Game`, `Storytime`, `Volunteer`, `Tasting`, `Outing`, `Self-Paced Challenge`, `Drop-In Service`, `Exam`, `Voting`,
`Exhibition`, `Immersive Experience`, `Open House`,
`Market`, `Fair`, `Pop-Up`,
`Festival`, `Community Celebration`,
`Party`, `Club Night`, `Mixer`, `Watch Party`, `Benefit`,
`Talk`, `Reading`, `Conference`,
`Discussion Group`, `Civic Meeting`, `Service`, `Ceremony`,
`Tour`,
`Sports`,
`Other` (genuine event, no taxonomy fit — flag for review),
`UNKNOWN` (not an event — closures, submissions, marketing).

## Validating

```sql
SELECT event_type, COUNT(*) c
FROM events WHERE archived=0 AND suppressed=0 AND event_type IS NOT NULL
GROUP BY event_type ORDER BY c DESC;
```

Spot-check 20 random rows per type. Look for cases where the type leaked from
a content tag (e.g. a `Jazz` tag forcing `Concert` when the event is actually
a `Workshop`).

## Notes on relation to `section`

`section` (Events/Ongoing) is a **duration signal, not a type signal** and
remains an independent column. Exhibitions tend to be Ongoing; one-off
screenings tend to be Events; but recurring classes and weekly trivia split
across both. Filter on type and cadence independently.
