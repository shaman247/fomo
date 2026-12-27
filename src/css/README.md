# CSS files

## 📁 File Organization

```
css/
├── index.css           # Main entry point - imports all modules
├── variables.css       # CSS custom properties and theming
├── fonts.css          # Font declarations and typography
├── layout.css         # Base layout and structure
├── filter-panel.css   # Top bar: logo, search, filter buttons; the headline and the phone's filter list
├── menus.css          # The menus of the filters, and the calendar
├── tags.css           # Tag button styles
├── map.css            # Map, markers, and MapLibre controls
├── popups.css         # The card of an event or venue, in a popup or the sheet
├── sheet.css          # Mobile bottom sheet and desktop side panel
├── event-list.css     # The event list: rows, parts, tabs
├── motion.css         # What answers a press; last, extends other transitions
└── modals.css         # Modals and toast notifications
```

## Hover colors

Put every `:hover` rule in `@media (hover: hover)`. A finger leaves the hover color on what it tapped, and on whatever takes its place. `motion.css` answers a press on phones. The exceptions override Flatpickr's own hover colors.

## 📦 Module Overview

### [index.css](./index.css)
The main CSS entry point that imports all other modules in the correct order. This is the only file referenced by the HTML.

**Import Order:**
1. Variables (theme colors and tokens)
2. Fonts (typography setup)
3. Layout (base structure)
4. Components (individual UI components)

### [variables.css](./variables.css)
Centralized theme configuration using CSS custom properties.

- Color palette (backgrounds, text, accents, borders)
- Shadow definitions
- Tag and popup color schemes
- Light theme overrides via `[data-theme="light"]`

### [fonts.css](./fonts.css)
Font loading and typography configuration.

- `@font-face` declarations for text fonts; inline artwork alignment
- Font family setup (Inter/InterVariable)
- Variable font support detection
- Emoji font handling for debug mode

### [layout.css](./layout.css)
Core application structure and positioning.

- Body and base element styles
- Focus indicators for accessibility
- App container and map container layout
- Results container
- Loading states and animations
- Reduced motion: one rule that ends every animation and transition at once
- (Mobile) app and map container positioning
- (Mobile) Toggle button for tags

### [filter-panel.css](./filter-panel.css)
What lies over the top of the map.

- Each filter's own color (`--paper`), which its button and what is chosen in its menu share
- Logo, search box, date and filter buttons, and the Clear button. A filter that is on is reversed: dark, with its color as text
- The headline (`#headline`): its words, the number of events (`#list-toggle`), the weather
- Only the filters have a color. The logo and the headline have no ground, and search has the app's own (`--menu-bg`)
- Phones: one row with the logo, the headline, a search button that grows into the field, and one Filters button

### [menus.css](./menus.css)
What drops down from the bar and the headline, all on one quiet surface (`--menu-bg`). Only what is chosen has a color.

- Logo menu
- Selector panels
- Flatpickr calendar, with the date presets above it
- The list of filters on phones (`#filter-list`)

### [event-list.css](./event-list.css)
What the sheet holds.

- Parts of the list, their headings and the row of tabs
- Rows (`.list-row`): time and icon on a block in the color of the format, title, venue
- Notes, footer, search results (tags and places as chips, events as the list's rows) and messages with buttons in them

### [tags.css](./tags.css)
Tag button component in all its states.

- Base tag button styles
- State classes (unselected, selected, required, forbidden); a chosen chip has the color of its filter (`data-kind` sets `--paper`, filter-panel.css)
- Non-visible result styling
- The detail that tells same-named results apart

### [map.css](./map.css)
MapLibre map, markers, and map controls.

- Map container with pre-loading optimization
- Custom marker icons and emoji positioning
- MapLibre attribution and tooltips
- Zoom controls
- Hardware acceleration hints
- (mobile) Hide zoom controls (use pinch gestures)

### [popups.css](./popups.css)
The card a marker opens, in a MapLibre popup on desktop and in the sheet on phones.

- The block of color: time, name with its star, emoji
- Dates, action row, "Add to calendar" menu, description, tags
- The venue: address, directions, nearest stops
- What else is on there, and the card of a venue where nothing matches

**Mobile Overrides:**
- Full width of the sheet
- Larger touch targets: pills are as high as their text needs, and a transparent border with `background-clip: padding-box` takes the presses around them. Set `background-color` on them, because `background` resets the clip

### [sheet.css](./sheet.css)
Mobile bottom sheet and desktop side panel, the grip that says how many events the list holds, and the buttons on a card (back, previous, next).

### [motion.css](./motion.css)
How menus, the calendar and dialogs arrive (`arrive`, in `--arrive`), and what answers a press on any button or row. The rule for what moves is at the top of `js/ui/motion.js`, with the popup and the cards. Both leave out visitors who prefer reduced motion.

### [structured-search.css](./structured-search.css)
A search from an assistant's link (`js/query/queryGateway.js`): its parts take the filters' place beside the logo, as blocks in the filters' colors.

### [saved.css](./saved.css)
The star of an event, the Follow button of a place, the button with the number of what is saved, and what the saved events add to the list and the headline while they are shown.

### [own-row.css](./own-row.css)
The row of what is one's own below the headline (`js/ui/ownRow.js`): Everything, the saved events, My places, each interest, and a plus. It scrolls sideways where it does not fit.

### [interests.css](./interests.css)
The page of an interest: its color and icon, the title that is the field for its name, topics to press, the field that finds what to add, what is in it and the buttons at its foot.

### [modals.css](./modals.css)
Modal dialogs, settings, and notifications.

- Native `<dialog>` surface (`.modal-content`) and backdrop, shared with Interests; on phones it ends above the keyboard (`--keyboard-inset`)
- Modal header and close button
- Settings groups and options
- Welcome modal content
- Toast notification system, on the menus' ground: accent for success, `--error-text` for a fault

**Mobile Overrides:**
- Toast notification sizing
