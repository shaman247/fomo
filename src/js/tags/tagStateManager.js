/**
 * TagStateManager Module
 *
 * Manages tag filter states and visual representation for tag buttons.
 * Handles state transitions, color assignments, and tag button creation.
 *
 * Features:
 * - Tag state management (unselected, selected, required, forbidden)
 * - State cycling for left-click and right-click
 * - Visual updates based on tag state
 * - Color assignment coordination
 * - Interactive tag button creation
 *
 * @module TagStateManager
 */
const TagStateManager = (() => {
    // ========================================
    // CONSTANTS
    // ========================================

    /**
     * Available states for tag filters
     * @enum {string}
     */
    const TAG_STATE = {
        UNSELECTED: 'unselected',
        SELECTED: 'selected',
        REQUIRED: 'required',
        FORBIDDEN: 'forbidden'
    };

    /** What a dimmed search result means: other dates, filtered out, or elsewhere on the map. */
    const NOT_IN_VIEW = 'Not in the current view';

    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     */
    const state = {
        // Tag states tracking
        tagStates: {},

        // Provider objects
        colorProvider: null,    // { getTagColor, assignColorToTag, unassignColorFromTag }

        // Callbacks
        onFilterChangeCallback: null,

        // Emoji lookup (tagName -> emoji)
        tagEmojiMap: {}
    };

    // ========================================
    // STATE TRANSITIONS
    // ========================================

    /**
     * Gets the next tag state for left-click cycling
     * @param {string} currentState - Current tag state
     * @returns {string} Next state in the cycle
     */
    function getNextState(currentState) {
        switch (currentState) {
            case TAG_STATE.SELECTED:
            case TAG_STATE.REQUIRED:
            case TAG_STATE.FORBIDDEN:
                return TAG_STATE.UNSELECTED;
            case TAG_STATE.UNSELECTED:
                return TAG_STATE.SELECTED;
            default:
                return TAG_STATE.SELECTED;
        }
    }

    /**
     * Gets the next tag state for right-click cycling
     * @param {string} currentState - Current tag state
     * @returns {string} Next state in the cycle
     */
    function getRightClickNextState(currentState) {
        switch (currentState) {
            case TAG_STATE.UNSELECTED:
                return TAG_STATE.SELECTED;
            case TAG_STATE.SELECTED:
                return TAG_STATE.REQUIRED;
            case TAG_STATE.REQUIRED:
                return TAG_STATE.FORBIDDEN;
            case TAG_STATE.FORBIDDEN:
            default:
                return TAG_STATE.UNSELECTED;
        }
    }

    /**
     * Handles color assignment when tag state changes
     * @param {string} oldState - Previous tag state
     * @param {string} newState - New tag state
     * @param {string} tag - Tag name
     */
    function handleColorAssignment(oldState, newState, tag) {
        const wasUnselected = oldState === TAG_STATE.UNSELECTED;
        const isNowActive = newState === TAG_STATE.SELECTED || newState === TAG_STATE.REQUIRED;
        const wasActive = oldState === TAG_STATE.SELECTED || oldState === TAG_STATE.REQUIRED || oldState === TAG_STATE.FORBIDDEN;
        const isNowUnselected = newState === TAG_STATE.UNSELECTED;

        if (wasUnselected && isNowActive) {
            if (state.colorProvider && state.colorProvider.assignColorToTag) {
                state.colorProvider.assignColorToTag(tag);
            }
        } else if (wasActive && isNowUnselected) {
            if (state.colorProvider && state.colorProvider.unassignColorFromTag) {
                state.colorProvider.unassignColorFromTag(tag);
            }
        }
    }

    // ========================================
    // TAG VISUAL UPDATES
    // ========================================

    /**
     * Updates the visual appearance of a tag button based on its state
     * @param {HTMLElement} buttonElement - The button element to update
     * @param {string} tagValue - The tag value/name
     */
    function updateTagVisuals(buttonElement, tagValue) {
        const tagState = state.tagStates[tagValue] || TAG_STATE.UNSELECTED;
        const tagColor = state.colorProvider && state.colorProvider.getTagColor ? state.colorProvider.getTagColor(tagValue) : null;
        const colorToUse = tagColor;

        buttonElement.className = 'tag-button';
        buttonElement.style.removeProperty('--chip-color');
        buttonElement.style.removeProperty('background');
        buttonElement.style.removeProperty('background-color');

        const applyColor = () => {
            const color = Array.isArray(colorToUse) ? colorToUse[0] : colorToUse;
            buttonElement.style.setProperty('--chip-color', color);
        };

        // The accessible name is the visible one plus what color alone shows.
        const { detail } = buttonElement.dataset;
        const label = [Utils.getTagDisplayName(tagValue), detail].filter(Boolean).join(' ');
        switch (tagState) {
            case TAG_STATE.SELECTED:
                buttonElement.classList.add('state-selected');
                buttonElement.setAttribute('aria-pressed', 'true');
                buttonElement.setAttribute('aria-label', label);
                applyColor();
                break;

            case TAG_STATE.REQUIRED:
                buttonElement.classList.add('state-required');
                buttonElement.setAttribute('aria-pressed', 'true');
                buttonElement.setAttribute('aria-label', `${label}, required`);
                applyColor();
                break;

            case TAG_STATE.FORBIDDEN:
                buttonElement.classList.add('state-forbidden');
                buttonElement.setAttribute('aria-pressed', 'true');
                buttonElement.setAttribute('aria-label', `${label}, excluded`);
                break;

            case TAG_STATE.UNSELECTED:
            default:
                buttonElement.classList.add('state-unselected');
                buttonElement.setAttribute('aria-pressed', 'false');
                buttonElement.setAttribute('aria-label', label);
                break;
        }

        buttonElement.textContent = '';
        Utils.appendChipContent(buttonElement, state.tagEmojiMap[tagValue], tagValue);
        appendDetail(buttonElement, detail);
    }

    /** What tells a chip from others of the same name. */
    function appendDetail(button, detail) {
        if (!detail) return;
        const detailSpan = document.createElement('span');
        detailSpan.className = 'chip-detail';
        detailSpan.textContent = detail;
        button.appendChild(detailSpan);
    }

    // ========================================
    // TAG BUTTON CREATION
    // ========================================

    /**
     * Creates a tag button with click handlers for state cycling
     * @param {string} tag - Tag name
     * @param {Function} onClick - Click handler
     * @param {Function} onRightClick - Right-click handler
     * @returns {HTMLElement} Button element
     */
    function createTagButtonWithHandlers(tag, onClick, onRightClick) {
        const button = document.createElement('button');
        button.dataset.tag = tag;
        updateTagVisuals(button, tag);

        button.addEventListener('click', (e) => {
            const oldState = state.tagStates[tag] || TAG_STATE.UNSELECTED;
            state.tagStates[tag] = getNextState(oldState);
            const newState = state.tagStates[tag];

            handleColorAssignment(oldState, newState, tag);
            updateTagVisuals(button, tag);

            if (onClick) onClick(e);
        });

        button.addEventListener('contextmenu', (e) => {
            e.preventDefault();
            const oldState = state.tagStates[tag] || TAG_STATE.UNSELECTED;
            state.tagStates[tag] = getRightClickNextState(oldState);
            const newState = state.tagStates[tag];

            handleColorAssignment(oldState, newState, tag);
            updateTagVisuals(button, tag);

            if (onRightClick) onRightClick(e);
        });

        return button;
    }

    /**
     * Notifies filter change if callback is set
     */
    function notifyFilterChange() {
        if (state.onFilterChangeCallback) {
            state.onFilterChangeCallback();
        }
    }

    /**
     * Creates a tag button element with click handlers that notify on filter changes
     * Used both in tag clouds and search results
     * @param {string} tag - Tag name
     * @returns {HTMLElement} Tag button element
     */
    function createInteractiveTagButton(tag) {
        return createTagButtonWithHandlers(tag, notifyFilterChange, notifyFilterChange);
    }

    function appendDebugScore(button, result) {
        if (result.score === undefined) return;
        const scoreSpan = document.createElement('span');
        scoreSpan.className = 'debug-score';
        scoreSpan.textContent = ` [${result.score.toFixed(1)}]`;
        scoreSpan.style.opacity = '0.6';
        scoreSpan.style.fontSize = '0.85em';
        button.appendChild(scoreSpan);
    }

    /**
     * Creates a button for a search result (location, event, or tag)
     * @param {Object} result - Search result object
     * @param {string} result.type - Type (location, event, or tag)
     * @param {string} result.ref - Reference (tag name or item ID)
     * @param {boolean} [result.isVisible] - Visibility flag
     * @param {string} [result.emoji] - Emoji for display
     * @param {string} [result.displayName] - Display name
     * @param {number} [result.score] - Search score for debug display
     * @param {Function} onSearchResultClick - Callback for non-tag results
     * @param {boolean} [debugMode=false] - Whether to show scores in debug mode
     * @param {string} [detail] - Text that tells the result from others of the same name
     * @returns {HTMLElement} Button element
     */
    function createSearchResultButton(result, onSearchResultClick, debugMode = false, detail = '') {
        // Tags and organizers both render as interactive filter chips. Organizers
        // are toggled via their pseudo-tag, so they filter exactly like a tag.
        if (result.type === 'tag' || result.type === 'organizer') {
            const tagKey = result.type === 'organizer'
                ? Utils.makeOrganizerTag(result.ref)
                : result.ref;
            const button = createInteractiveTagButton(tagKey);
            if (detail) {
                button.dataset.detail = detail;
                updateTagVisuals(button, tagKey);
            }
            if (result.isVisible === false) {
                button.classList.add('non-visible-tag');
                button.title = NOT_IN_VIEW;
            }
            if (debugMode) appendDebugScore(button, result);
            return button;
        }

        // For locations and events
        const button = document.createElement('button');
        button.className = 'tag-button state-unselected';

        // Add non-visible class based on result type
        if (result.isVisible === false) {
            button.title = NOT_IN_VIEW;
            if (result.type === 'location') {
                button.classList.add('non-visible-location');
            } else if (result.type === 'event') {
                button.classList.add('non-visible-event');
            }
        }

        button.dataset.resultType = result.type;
        button.dataset.resultRef = result.ref;

        // Names come from crawled pages: text only, never markup.
        const displayName = result.displayName || result.ref;
        button.append(IconManager.createElement(result, { className: 'chip-emoji event-icon' }), displayName);
        appendDetail(button, detail);
        if (debugMode) appendDebugScore(button, result);
        button.setAttribute('aria-label', [`${result.type}: ${displayName}`, detail].filter(Boolean).join(', '));

        button.addEventListener('click', () => {
            if (onSearchResultClick && result.type) {
                onSearchResultClick(result);
            }
        });

        return button;
    }

    // ========================================
    // STATE MANAGEMENT
    // ========================================

    /**
     * Sets the state for a tag
     * @param {string} tag - Tag name
     * @param {string} newState - New state value
     */
    function setTagState(tag, newState) {
        const oldState = state.tagStates[tag] || TAG_STATE.UNSELECTED;
        state.tagStates[tag] = newState;
        handleColorAssignment(oldState, newState, tag);
    }

    /**
     * Gets the state for a tag
     * @param {string} tag - Tag name
     * @returns {string} Tag state
     */
    function getTagState(tag) {
        return state.tagStates[tag] || TAG_STATE.UNSELECTED;
    }

    /**
     * Gets all tag states
     * @returns {Object} Map of tag to state
     */
    function getTagStates() {
        return state.tagStates;
    }

    /**
     * Updates all tag button visuals
     * Used when colors are reassigned (e.g., theme change)
     */
    function updateAllTagVisuals() {
        const tagButtons = document.querySelectorAll('[data-tag]');
        tagButtons.forEach(button => {
            const tag = button.dataset.tag;
            if (tag) {
                updateTagVisuals(button, tag);
            }
        });
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Initializes the TagStateManager module
     * @param {Object} config - Configuration object
     * @param {Object} config.tagStates - Reference to tag states object
     * @param {Object} config.colorProvider - Provider for tag color operations
     * @param {Function} config.colorProvider.getTagColor - Get tag color
     * @param {Function} config.colorProvider.assignColorToTag - Assign color to tag
     * @param {Function} config.colorProvider.unassignColorFromTag - Unassign color from tag
     * @param {Function} config.onFilterChangeCallback - Callback when filters change
     */
    function init(config) {
        state.tagStates = config.tagStates;
        state.colorProvider = config.colorProvider || null;
        state.onFilterChangeCallback = config.onFilterChangeCallback;
        state.tagEmojiMap = config.tagEmojiMap || {};
    }

    /**
     * Gets the TAG_STATE constants
     * @returns {Object} Tag state constants
     */
    function getTagStateConstants() {
        return TAG_STATE;
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        // Initialization
        init,

        // Button creation
        createInteractiveTagButton,
        createSearchResultButton,

        // State management
        setTagState,
        getTagState,
        getTagStates,
        updateAllTagVisuals,
        updateTagVisuals,

        // Constants
        getTagStateConstants
    };
})();
