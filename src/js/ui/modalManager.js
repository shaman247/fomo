/**
 * ModalManager Module
 *
 * Manages the welcome and settings dialogs, and what every dialog shares.
 *
 * All dialogs are native <dialog>s opened with showModal(), which keeps focus
 * inside them, closes them on Escape and returns focus to what opened them.
 *
 * Features:
 * - Welcome dialog for first-time visitors
 * - Settings dialog (theme)
 * - Click-outside-to-close behavior
 *
 * @module ModalManager
 */
const ModalManager = (() => {
    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     */
    const state = {
        // Callbacks
        onThemeChange: null
    };

    // ========================================
    // SHARED
    // ========================================

    /** Opens a dialog as a modal. Showing one that is already open throws. */
    function show(dialog) {
        if (!dialog.open) dialog.showModal();
    }

    /**
     * Closes a dialog on a click outside it. The backdrop belongs to the dialog,
     * so only the position tells it from the dialog's own padding.
     * @param {HTMLDialogElement} dialog
     */
    function closeOnBackdropClick(dialog) {
        dialog.addEventListener('click', (e) => {
            if (e.target !== dialog) return;
            const r = dialog.getBoundingClientRect();
            if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) dialog.close();
        });
    }

    // ========================================
    // SETTINGS MODAL
    // ========================================

    /** Reflects the active theme onto the theme radios (modal open, changes). */
    function _syncThemeRadios() {
        const current = Utils.getCurrentTheme();
        document.querySelectorAll('input[name="theme"]').forEach(radio => {
            radio.checked = radio.value === current;
        });
    }

    /**
     * Initializes the settings modal
     * @param {Object} callbacks - Callback functions
     * @param {Function} callbacks.onThemeChange - Called when theme changes
     */
    function initSettingsModal(callbacks = {}) {
        state.onThemeChange = callbacks.onThemeChange;

        const dialog = document.getElementById('settings-modal');
        const closeBtn = document.getElementById('settings-close-btn');
        const themeOptions = document.getElementById('theme-options');

        _syncThemeRadios();

        if (!dialog || !closeBtn || !themeOptions) return;

        closeBtn.addEventListener('click', () => dialog.close());
        closeOnBackdropClick(dialog);

        // Handle changes to the Dark and Light options.
        themeOptions.addEventListener('change', (e) => {
            if (e.target.name === 'theme' && state.onThemeChange) {
                state.onThemeChange(e.target.value);
            }
        });
    }

    /**
     * Opens the settings modal
     */
    function openSettingsModal() {
        _syncThemeRadios();
        show(document.getElementById('settings-modal'));
    }

    // ========================================
    // WELCOME MODAL
    // ========================================

    /**
     * Initializes the welcome modal
     */
    function initWelcomeModal() {
        const dialog = document.getElementById('welcome-modal');

        // Closes on a click anywhere, inside it or out, so its button needs nothing of its own
        dialog?.addEventListener('click', () => dialog.close());
    }

    /**
     * Shows the welcome modal if this is the user's first visit
     */
    function showWelcomeModalIfFirstVisit() {
        // Check if user has visited before with safe storage
        const hasVisitedBefore = Utils.SafeStorage.getItem('hasVisitedBefore');

        if (!hasVisitedBefore) {
            // Mark that user has now visited
            Utils.SafeStorage.setItem('hasVisitedBefore', 'true');

            // Show the welcome modal after a short delay to let the page load
            setTimeout(() => {
                show(document.getElementById('welcome-modal'));
            }, 50);
        }
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        // Shared
        show,
        closeOnBackdropClick,

        // Settings modal
        initSettingsModal,
        openSettingsModal,

        // Welcome modal
        initWelcomeModal,
        showWelcomeModalIfFirstVisit
    };
})();
