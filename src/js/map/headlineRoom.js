/**
 * Room for the headline on the map, which it lies straight on: the names of streets and
 * areas give way to an empty picture of its size. (Events there stay dots:
 * MapManager.refreshPromotedMarkers.)
 */
const HeadlineRoom = (() => {
    const ID = 'headline-room';
    const GRAIN = 8;        // px: the picture is made in steps of this, and only a few pixels large
    const MOVE_MS = 200;    // between updates while the map moves

    let map = null, element = null;
    let kept = '', lastMove = 0;

    function keep() {
        const box = element.getBoundingClientRect(), canvas = map.getContainer().getBoundingClientRect();
        const width = Math.ceil(box.width / GRAIN), height = Math.ceil(box.height / GRAIN);
        const hasLayer = map.style && map.getLayer(ID);
        if (!width || !height || !(hasLayer || map.isStyleLoaded())) return;
        const { lng, lat } = map.unproject([box.left + box.width / 2 - canvas.left, box.top + box.height / 2 - canvas.top]);
        const image = `${ID}-${width}-${height}`, at = [image, lng.toFixed(6), lat.toFixed(6)].join();
        if (hasLayer && at === kept) return;
        kept = at;
        const point = { type: 'Feature', properties: { image }, geometry: { type: 'Point', coordinates: [lng, lat] } };
        if (!map.hasImage(image)) map.addImage(image, { width, height, data: new Uint8Array(width * height * 4) }, { pixelRatio: 1 / GRAIN });
        if (map.getSource(ID)) map.getSource(ID).setData(point);
        else map.addSource(ID, { type: 'geojson', data: point });
        if (!hasLayer) {
            map.addLayer({ id: ID, type: 'symbol', source: ID,
                layout: { 'icon-image': ['get', 'image'], 'icon-allow-overlap': true, 'icon-padding': 2 } });
        }
    }

    function init(mapInstance) {
        map = mapInstance;
        element = document.getElementById('headline');
        map.on('move', () => {
            if (performance.now() - lastMove < MOVE_MS) return;
            lastMove = performance.now();
            keep();
        });
        // A change of theme drops every layer
        for (const type of ['moveend', 'idle', 'style.load']) map.on(type, () => queueMicrotask(keep));
    }

    return { init, keep: () => { if (map) keep(); } };
})();
