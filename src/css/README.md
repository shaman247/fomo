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
- Phones: logo, search and one Filters button in the bar, the headline as its last line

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
- Notes, footer, search results sections and messages with buttons in them

### [tags.css](./tags.css)
Tag button component in all its states.

- Base tag button styles
- State classes (unselected, selected, required, forbidden)
- Non-visible result styling
- Section headings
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
- Larger touch targets

### [sheet.css](./sheet.css)
Mobile bottom sheet and desktop side panel, and the grip that says how many events the list holds.

### [motion.css](./motion.css)
Press feedback for buttons and rows, and the ring `Motion.ping` spreads from a marker. The rest of the motion is in `js/ui/motion.js`. Both leave out visitors who prefer reduced motion.

### [modals.css](./modals.css)
Modal dialogs, settings, and notifications.

- Native `<dialog>` surface (`.modal-content`) and backdrop, shared with Favorites
- Modal header and close button
- Settings groups and options
- Welcome modal content
- Toast notification system

**Mobile Overrides:**
- Toast notification sizing
