/**
 * ViewportManager Module
 *
 * Manages viewport calculations for the map including visible center,
 * filter panel dimensions, and viewport bounds adjustments.
 *
 * Features:
 * - Calculate visible center accounting for filter panel overlay
 * - Compute filter panel dimensions (responsive: desktop/mobile)
 * - Calculate viewport bounds for event visibility
 * - Update location distances from visible center
 * - Manage debug rectangle bounds for popup positioning
 *
 * @module ViewportManager
 */
const ViewportManager = (() => {
    // ========================================
    // STATE
    // ========================================

    /**
     * Module state
     */
    const state = {
        // Cached calculations
        visibleCenter: null,
        debugRectBounds: null
    };

    // ========================================
    // TILE BUFFER CONFIGURATION
    // ========================================

    /**
     * The map renders at an enlarged size with offset to buffer tiles beyond the viewport.
     * This ratio represents how much larger the map container is relative to the viewport.
     * A ratio of 1.4 means 140% size (20% buffer on each side).
     * Must match the CSS values in layout.css (#map-wrapper).
     */
    const TILE_BUFFER_RATIO = 1.4;

    /**
     * Gets the offset in pixels caused by the tile buffer
     * The map container is centered by offsetting it by 20% of viewport in each direction
     * @returns {Object} Object with offsetX and offsetY in pixels
     */
    function getTileBufferOffset() {
        const viewportWidth = window.innerWidth;
        const viewportHeight = window.innerHeight;
        const bufferOffset = (TILE_BUFFER_RATIO - 1) / 2; // 0.2 for ratio of 1.4
        return {
            offsetX: viewportWidth * bufferOffset,
            offsetY: viewportHeight * bufferOffset
        };
    }

    // ========================================
    // FILTER PANEL DIMENSIONS
    // ========================================

    /**
     * Gets the dimensions of the overlays covering the map: the top filter
     * band. The filter panel covers no horizontal strip of the map.
     * Uses hardcoded sizes during initial load to avoid measurement issues.
     *
     * @param {boolean} isInitialLoad - Whether this is during initial app load
     * @returns {Object} Object with filterPanelWidth and filterPanelHeight
     */
    function getFilterPanelDimensions(isInitialLoad = false) {
        let filterPanelHeight = 0;

        const filterPanel = document.getElementById('filter-panel');
        if (filterPanel) {
            if (isInitialLoad) {
                // Use constant height during initial load to avoid incorrect measurements
                filterPanelHeight = Utils.isMobileLayout()
                    ? Constants.UI.FILTER_PANEL_MOBILE_HEIGHT
                    : Constants.UI.FILTER_PANEL_DESKTOP_HEIGHT;
            } else {
                filterPanelHeight = filterPanel.offsetHeight;
            }
        }

        return { filterPanelWidth: 0, filterPanelHeight };
    }

    // ========================================
    // VISIBLE CENTER CALCULATION
    // ========================================

    /**
     * Calculates the visible center of the map accounting for filter panel overlay
     * The visible center is the midpoint of the viewport area not covered by the panel
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {boolean} [isInitialLoad=false] - Whether this is during initial load
     * @returns {Object|null} Visible center coordinates {lat, lng} or null if map not ready
     */
    function calculateVisibleCenter(map, isInitialLoad = false) {
        if (!map) return null;

        // Get the tile buffer offset to convert viewport coords to map container coords
        const { offsetX, offsetY } = getTileBufferOffset();

        // Get filter panel dimensions
        const { filterPanelWidth, filterPanelHeight } = getFilterPanelDimensions(isInitialLoad);

        // Get actual viewport dimensions
        const viewportWidth = window.innerWidth;
        const viewportHeight = window.innerHeight;

        const visibleCenter = map.unproject([
            offsetX + filterPanelWidth + (viewportWidth - filterPanelWidth) / 2,
            offsetY + filterPanelHeight + (viewportHeight - filterPanelHeight) / 2
        ]);
        state.visibleCenter = { lat: visibleCenter.lat, lng: visibleCenter.lng };

        return state.visibleCenter;
    }

    /**
     * Gets the currently cached visible center
     * @returns {Object|null} Cached visible center {lat, lng} or null
     */
    function getVisibleCenter() {
        return state.visibleCenter;
    }

    /**
     * Whether all of these places are in the part of the map that nothing covers.
     * @param {maplibregl.Map} map
     * @param {string[]} locationKeys
     * @param {{ left?: number, bottom?: number }} covered - Pixels the open list covers
     */
    function areInView(map, locationKeys, { left = 0, bottom = 0 } = {}) {
        const { offsetX, offsetY } = getTileBufferOffset(), { filterPanelHeight } = getFilterPanelDimensions();
        const EDGE = 16; // half of a marker
        return locationKeys.map(Utils.parseLocationKey).filter(Boolean).every(({ lat, lng }) => {
            const { x, y } = map.project([lng, lat]), atX = x - offsetX, atY = y - offsetY;
            return atX >= left + EDGE && atX <= window.innerWidth - EDGE
                && atY >= filterPanelHeight + EDGE && atY <= window.innerHeight - bottom - EDGE;
        });
    }

    /**
     * Moves the map so these places are in the part nothing covers.
     * @param {maplibregl.Map} map
     * @param {string[]} locationKeys
     * @param {{ left?: number, bottom?: number }} covered - Pixels the open list covers
     */
    function fitToLocations(map, locationKeys, { left = 0, bottom = 0 } = {}) {
        const points = locationKeys.map(Utils.parseLocationKey).filter(Boolean);
        if (!points.length) return;
        const lats = points.map(p => p.lat), lngs = points.map(p => p.lng);
        const { offsetX, offsetY } = getTileBufferOffset();
        const { filterPanelHeight } = getFilterPanelDimensions();
        const MARGIN = 40, NAME_ROOM = Utils.isMobileLayout() ? MARGIN : 160; // a name goes to the right of its picture
        map.fitBounds([[Math.min(...lngs), Math.min(...lats)], [Math.max(...lngs), Math.max(...lats)]], {
            padding: { top: offsetY + filterPanelHeight + MARGIN, right: offsetX + NAME_ROOM,
                bottom: offsetY + bottom + MARGIN, left: offsetX + left + MARGIN },
            maxZoom: 14,
            duration: 800 // longer than other moves (Motion.MAP_MS): it zooms, often across the city
        });
    }

    // ========================================
    // VIEWPORT BOUNDS CALCULATION
    // ========================================

    /**
     * Check if a point is inside a quadrilateral using ray casting algorithm
     * @param {Object} point - Point to check {lat, lng}
     * @param {Array} quad - Array of 4 corner points [{lat, lng}, ...]
     * @returns {boolean} True if point is inside the quadrilateral
     */
    function isPointInQuadrilateral(point, quad) {
        const x = point.lng;
        const y = point.lat;
        let inside = false;

        for (let i = 0, j = quad.length - 1; i < quad.length; j = i++) {
            const xi = quad[i].lng, yi = quad[i].lat;
            const xj = quad[j].lng, yj = quad[j].lat;

            if (((yi > y) !== (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi)) {
                inside = !inside;
            }
        }

        return inside;
    }

    /**
     * Calculates viewport bounds and debug rectangle for popup positioning
     * For rotated/pitched maps, uses a quadrilateral for accurate visibility checks
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {boolean} [isInitialLoad=false] - Whether this is during initial load
     * @returns {Object} Object with bounds, debugRectBounds, visibleCenter
     */
    function calculateViewportBounds(map, isInitialLoad = false) {
        if (!map) return null;

        // Get actual viewport dimensions (not the enlarged map container)
        const viewportWidth = window.innerWidth;
        const viewportHeight = window.innerHeight;

        // Get the tile buffer offset to convert viewport coords to map container coords
        const { offsetX, offsetY } = getTileBufferOffset();

        // Get filter panel dimensions
        const { filterPanelWidth, filterPanelHeight } = getFilterPanelDimensions(isInitialLoad);

        // Calculate the corners of the actual visible viewport in map container pixel coordinates
        // Add buffer offset because the map container is shifted by -50vw, -50vh.
        const topLeftPx = { x: offsetX + filterPanelWidth, y: filterPanelHeight + offsetY };
        const topRightPx = { x: viewportWidth + offsetX, y: filterPanelHeight + offsetY };
        const bottomRightPx = { x: viewportWidth + offsetX, y: viewportHeight + offsetY };
        const bottomLeftPx = { x: offsetX + filterPanelWidth, y: viewportHeight + offsetY };

        // Calculate visible center as the midpoint of the visible viewport corners
        // (same result as calculateVisibleCenter, without re-reading layout)
        const centerLngLat = map.unproject([
            (topLeftPx.x + bottomRightPx.x) / 2,
            (topLeftPx.y + bottomRightPx.y) / 2
        ]);
        const visibleCenter = { lat: centerLngLat.lat, lng: centerLngLat.lng };
        state.visibleCenter = visibleCenter;

        // Get lat/lng for all four corners (handles rotation and pitch)
        const topLeft = map.unproject([topLeftPx.x, topLeftPx.y]);
        const topRight = map.unproject([topRightPx.x, topRightPx.y]);
        const bottomRight = map.unproject([bottomRightPx.x, bottomRightPx.y]);
        const bottomLeft = map.unproject([bottomLeftPx.x, bottomLeftPx.y]);

        // Create quadrilateral array for point-in-polygon check
        const quadrilateral = [
            { lat: topLeft.lat, lng: topLeft.lng },
            { lat: topRight.lat, lng: topRight.lng },
            { lat: bottomRight.lat, lng: bottomRight.lng },
            { lat: bottomLeft.lat, lng: bottomLeft.lng }
        ];

        // Create bounds object with quadrilateral-based contains check
        const bounds = {
            // These are approximate for compatibility - use the actual corners for precision
            getSouthWest: () => ({
                lat: Math.min(topLeft.lat, topRight.lat, bottomRight.lat, bottomLeft.lat),
                lng: Math.min(topLeft.lng, topRight.lng, bottomRight.lng, bottomLeft.lng)
            }),
            getNorthEast: () => ({
                lat: Math.max(topLeft.lat, topRight.lat, bottomRight.lat, bottomLeft.lat),
                lng: Math.max(topLeft.lng, topRight.lng, bottomRight.lng, bottomLeft.lng)
            }),
            // Use quadrilateral check for accurate visibility with rotation/pitch
            contains: (point) => {
                const lat = Array.isArray(point) ? point[0] : point.lat;
                const lng = Array.isArray(point) ? point[1] : point.lng;
                return isPointInQuadrilateral({ lat, lng }, quadrilateral);
            }
        };

        // Calculate 90% inset bounds for popup positioning (in screen pixels - still a rectangle)
        const inset = 0.05; // 5% inset on each side = 90% of bounds
        const effectiveWidth = viewportWidth - filterPanelWidth;
        const effectiveHeight = viewportHeight - filterPanelHeight;

        const insetTopLeft = {
            x: topLeftPx.x + effectiveWidth * inset,
            y: topLeftPx.y + effectiveHeight * inset
        };
        const insetBottomRight = {
            x: bottomRightPx.x - effectiveWidth * inset,
            y: bottomRightPx.y - effectiveHeight * inset
        };

        // Store debug rectangle bounds (in pixel coordinates)
        const debugRectBounds = {
            top: insetTopLeft.y,
            bottom: insetBottomRight.y,
            left: insetTopLeft.x,
            right: insetBottomRight.x
        };

        state.debugRectBounds = debugRectBounds;

        return {
            bounds,
            debugRectBounds,
            visibleCenter
        };
    }

    // ========================================
    // DISTANCE CALCULATIONS
    // ========================================

    /**
     * Calculates and caches distances from visible center to all locations
     * Precomputed distances are used for efficient proximity-based search scoring
     *
     * @param {Object} visibleCenter - The visible center point {lat, lng}
     * @param {Object} locationsByLatLng - Map of locationKey to location info
     * @returns {Object} Map of locationKey to distance in meters
     */
    function calculateLocationDistances(visibleCenter, locationsByLatLng) {
        if (!visibleCenter || !locationsByLatLng) return {};

        const distances = {};

        for (const locationKey in locationsByLatLng) {
            const ll = Utils.parseLocationKey(locationKey);
            if (!ll) continue;
            distances[locationKey] = Utils.calculateHaversineDistance(visibleCenter, ll);
        }

        return distances;
    }

    // ========================================
    // MAP ADJUSTMENT
    // ========================================

    /**
     * Adjusts the map view so the visible center (accounting for filter panel)
     * ends up at the desired target coordinates
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {Object} desiredVisibleCenter - Desired visible center {lat, lng}
     * @param {boolean} [animate=false] - Whether to animate the pan
     */
    function adjustMapToVisibleCenter(map, desiredVisibleCenter, animate = false) {
        if (!map || !desiredVisibleCenter) return;

        const currentVisibleCenter = calculateVisibleCenter(map);
        if (!currentVisibleCenter) return;

        // Calculate the offset needed to move visible center to desired position
        const currentCenter = map.getCenter();
        const offsetLat = desiredVisibleCenter.lat - currentVisibleCenter.lat;
        const offsetLng = desiredVisibleCenter.lng - currentVisibleCenter.lng;

        // Apply the offset to the map center
        const adjustedMapCenter = {
            lat: currentCenter.lat + offsetLat,
            lng: currentCenter.lng + offsetLng
        };

        if (animate) {
            map.panTo([adjustedMapCenter.lng, adjustedMapCenter.lat]);
        } else {
            map.jumpTo({ center: [adjustedMapCenter.lng, adjustedMapCenter.lat] });
        }
    }

    // ========================================
    // PUBLIC API
    // ========================================

    /**
     * Updates all viewport-related calculations
     * Call this after map moves or filter panel size changes
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {Object} locationsByLatLng - Map of locationKey to location info
     * @param {boolean} [isInitialLoad=false] - Whether this is during initial load
     * @returns {Object} Object with bounds, debugRectBounds, visibleCenter, locationDistances
     */
    function updateViewportCalculations(map, locationsByLatLng, isInitialLoad = false) {
        const viewportData = calculateViewportBounds(map, isInitialLoad);
        if (!viewportData) return null;

        const locationDistances = calculateLocationDistances(
            viewportData.visibleCenter,
            locationsByLatLng
        );

        return {
            ...viewportData,
            locationDistances
        };
    }

    // ========================================
    // POPUP POSITIONING
    // ========================================

    /**
     * Calculates the pan offset needed to fit a popup within the visible bounds
     * Returns the X and Y pixel offsets to pan the map by
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {Object} popupLngLat - The lng/lat position of the popup anchor (marker position)
     * @param {number} popupHeight - Height of the popup element in pixels
     * @param {number} popupWidth - Width of the popup element in pixels
     * @returns {Object|null} Object with panX and panY offsets, or null if no pan needed
     */
    function calculatePopupPanOffset(map, popupLngLat, popupHeight, popupWidth) {
        const debugRectBounds = state.debugRectBounds;
        if (!debugRectBounds) return null;

        // Get marker position in map container pixel coordinates
        const markerPoint = map.project(popupLngLat);

        // Get tile buffer offset
        const { offsetX, offsetY } = getTileBufferOffset();

        // Check if we're in mobile layout (filter panel on top, not left)
        const isMobileLayout = Utils.isMobileLayout();

        // Add some padding for visual comfort
        const padding = 10;

        // Calculate if we need to pan (vertical and horizontal)
        let panX = 0;
        let panY = 0;

        if (isMobileLayout) {
            // On mobile, popup is centered on the marker (anchor: 'center')
            // Pan so the marker is at the center of the visible area
            const { filterPanelHeight } = getFilterPanelDimensions();
            const viewportHeight = window.innerHeight;
            const viewportWidth = window.innerWidth;

            // Calculate the center of the visible area in map container coordinates
            // Add buffer offset since markerPoint is in map container space
            const visibleAreaCenterX = offsetX + viewportWidth / 2;
            const visibleAreaCenterY = offsetY + filterPanelHeight + (viewportHeight - filterPanelHeight) / 2;

            // Pan to center the marker in the visible area
            // Note: panBy in script.js negates these values, so we use (center - marker)
            // to get the correct direction
            panX = visibleAreaCenterX - markerPoint.x;
            panY = visibleAreaCenterY - markerPoint.y;
        } else {
            // On desktop, popup appears above the marker (anchor: 'bottom')
            // The popup has an offset of [0, -26] from the marker
            const popupOffset = 26;
            const popupBottom = markerPoint.y - popupOffset;
            const popupTop = popupBottom - popupHeight;
            const popupLeft = markerPoint.x - popupWidth / 2;
            const popupRight = markerPoint.x + popupWidth / 2;

            // Check vertical bounds
            // Use the more restrictive bound: either debugRectBounds.top or absolute screen top (0)
            // This handles pitched maps where markers near horizon could cause popup to go off-screen
            const effectiveTop = Math.max(debugRectBounds.top, 0);
            if (popupTop < effectiveTop + padding) {
                panY = (effectiveTop + padding) - popupTop;
            } else if (popupBottom > debugRectBounds.bottom - padding) {
                panY = (debugRectBounds.bottom - padding) - popupBottom;
            }

            // Check horizontal bounds - ensure popup is within bounds
            if (popupLeft < debugRectBounds.left + padding) {
                panX = (debugRectBounds.left + padding) - popupLeft;
            } else if (popupRight > debugRectBounds.right - padding) {
                panX = (debugRectBounds.right - padding) - popupRight;
            }

            // Check if popup overlaps with the search results panel (visible when searching)
            const tagsWrapper = document.getElementById('tags-wrapper');
            if (tagsWrapper) {
                const panelRect = tagsWrapper.getBoundingClientRect();
                if (panelRect.width > 0 && panelRect.height > 0) {
                    const panelRight = panelRect.right + offsetX;
                    const panelBottom = panelRect.bottom + offsetY;
                    const panelTop = panelRect.top + offsetY;

                    // Check if popup (after existing adjustments) still overlaps the panel
                    const adjLeft = popupLeft + panX;
                    const adjTop = popupTop + panY;
                    const adjBottom = popupBottom + panY;

                    if (adjLeft < panelRight + padding &&
                        adjBottom > panelTop &&
                        adjTop < panelBottom) {
                        const neededPanX = (panelRight + padding) - popupLeft;
                        if (neededPanX > panX) {
                            panX = neededPanX;
                        }
                    }
                }
            }
        }

        if (panX === 0 && panY === 0) {
            return null;
        }

        return { panX, panY };
    }

    /**
     * Moves the map so that all of a popup is in view: when it opens, and when it grows. It
     * stands on its marker, so a description that loads later, or a part that is unfolded,
     * pushes its top up and out of the window. Ends when the popup closes, or as soon as
     * anything else moves the map: from then on it is where the visitor wants it.
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {maplibregl.Popup} popup - The popup, on the map
     * @param {Object} lngLat - The lng/lat position of its marker
     * @param {number} duration - How long the map takes when the popup opens (ms), 0 for at once.
     *   When it grows later the map moves at once, so what one reads stays where it is.
     */
    function keepPopupInView(map, popup, lngLat, duration) {
        let isPlaced = false;
        const sizes = new ResizeObserver(() => {
            const card = popup.getElement()?.querySelector('.maplibre-popup-content');
            if (!card) return;
            const pan = calculatePopupPanOffset(map, lngLat, card.offsetHeight, card.offsetWidth);
            // It may grow while the map is still on its way: then that goes on to the new place
            const animate = duration > 0 && (!isPlaced || map.isMoving());
            isPlaced = true;
            if (pan) map.panBy([-pan.panX, -pan.panY], { animate, duration }, { isPopupFit: true });
        });
        const onMove = event => { if (isPlaced && !event.isPopupFit) stop(); };
        const stop = () => {
            sizes.disconnect();
            map.off('movestart', onMove);
        };
        map.on('movestart', onMove);
        popup.once('close', stop);
        sizes.observe(popup.getElement()); // calls back for the size it has now, too
    }

    // ========================================
    // DEBUG OVERLAY
    // ========================================

    /**
     * Updates the debug visualization overlay on the map
     * Shows viewport bounds rectangle and visible center marker
     * Note: For MapLibre, we use DOM elements for debug visualization
     *
     * @param {maplibregl.Map} map - MapLibre map instance
     * @param {HTMLElement} debugContainer - Container element for debug visualization
     * @param {boolean} debugMode - Whether debug mode is enabled
     */
    function updateDebugOverlay(map, debugContainer, debugMode) {
        // Clear existing debug overlays
        if (debugContainer) {
            debugContainer.innerHTML = '';
        }

        if (!debugMode || !state.debugRectBounds || !state.visibleCenter || !debugContainer) {
            return;
        }

        const bounds = state.debugRectBounds;

        // Create debug rectangle using CSS
        const rect = document.createElement('div');
        rect.style.position = 'absolute';
        rect.style.left = `${bounds.left}px`;
        rect.style.top = `${bounds.top}px`;
        rect.style.width = `${bounds.right - bounds.left}px`;
        rect.style.height = `${bounds.bottom - bounds.top}px`;
        rect.style.border = '2px dashed #ff0000';
        rect.style.pointerEvents = 'none';
        rect.style.zIndex = '1000';
        debugContainer.appendChild(rect);

        // Create visible center marker
        const centerPoint = map.project([state.visibleCenter.lng, state.visibleCenter.lat]);
        const centerMarker = document.createElement('div');
        centerMarker.style.position = 'absolute';
        centerMarker.style.left = `${centerPoint.x - 8}px`;
        centerMarker.style.top = `${centerPoint.y - 8}px`;
        centerMarker.style.width = '16px';
        centerMarker.style.height = '16px';
        centerMarker.style.backgroundColor = '#00ff00';
        centerMarker.style.borderRadius = '50%';
        centerMarker.style.pointerEvents = 'none';
        centerMarker.style.zIndex = '1000';
        debugContainer.appendChild(centerMarker);

        // Create crosshair
        const crosshairH = document.createElement('div');
        crosshairH.style.position = 'absolute';
        crosshairH.style.left = `${centerPoint.x - 20}px`;
        crosshairH.style.top = `${centerPoint.y - 1}px`;
        crosshairH.style.width = '40px';
        crosshairH.style.height = '2px';
        crosshairH.style.backgroundColor = '#00ff00';
        crosshairH.style.pointerEvents = 'none';
        crosshairH.style.zIndex = '1000';
        debugContainer.appendChild(crosshairH);

        const crosshairV = document.createElement('div');
        crosshairV.style.position = 'absolute';
        crosshairV.style.left = `${centerPoint.x - 1}px`;
        crosshairV.style.top = `${centerPoint.y - 20}px`;
        crosshairV.style.width = '2px';
        crosshairV.style.height = '40px';
        crosshairV.style.backgroundColor = '#00ff00';
        crosshairV.style.pointerEvents = 'none';
        crosshairV.style.zIndex = '1000';
        debugContainer.appendChild(crosshairV);
    }

    // ========================================
    // EXPORTS
    // ========================================

    return {
        // Filter panel dimensions
        getFilterPanelDimensions,

        // Visible center
        calculateVisibleCenter,
        getVisibleCenter,

        // Map adjustments
        adjustMapToVisibleCenter,

        // Combined update
        updateViewportCalculations,

        fitToLocations,
        areInView,

        // Popup positioning
        calculatePopupPanOffset,
        keepPopupInView,

        // Debug
        updateDebugOverlay
    };
})();
