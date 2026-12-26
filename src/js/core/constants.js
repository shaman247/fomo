/**
 * Application Constants
 *
 * Centralized constants for the entire application.
 * Eliminates magic numbers and improves maintainability.
 *
 * @module Constants
 */
const Constants = (() => {
    // ========================================
    // TIME CONSTANTS
    // ========================================

    const TIME = {
        ONE_DAY_MS: 24 * 60 * 60 * 1000,
        FIVE_DAYS_MS: 5 * 24 * 60 * 60 * 1000,

        // When a night is over (hour in 24h format). What starts earlier belongs to
        // the day before, see Utils.daysOf
        EARLY_MORNING_CUTOFF_HOUR: 5,

        // How long an event without a listed end counts as still on
        ASSUMED_LENGTH_MS: 3 * 60 * 60 * 1000,

        // Debounce delay (in milliseconds)
        SEARCH_DEBOUNCE_MS: 100
    };

    // ========================================
    // DISTANCE CONSTANTS
    // ========================================

    const DISTANCE = {
        // Distance threshold in meters for proximity calculations
        MAX_PROXIMITY_METERS: 20000
    };

    // ========================================
    // UI CONSTANTS
    // ========================================

    const UI = {
        // Responsive breakpoints (in pixels)
        MOBILE_BREAKPOINT: 768,

        // Toast notification duration (in milliseconds)
        TOAST_DURATION_LONG: 7000,

        // Filter panel dimensions (in pixels)
        FILTER_PANEL_MOBILE_HEIGHT: 90,
        FILTER_PANEL_DESKTOP_HEIGHT: 44,

        // Gesture thresholds (in pixels)
        SWIPE_THRESHOLD_PX: 50,
        SWIPE_MAX_DISPLACEMENT_PX: 100
    };

    // ========================================
    // EXPORTS
    // ========================================

    return {
        TIME,
        DISTANCE,
        UI
    };
})();
