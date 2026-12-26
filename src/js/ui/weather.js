/**
 * The weather in the city now: an icon, the temperature and a word for it, under the
 * headline (on phones: beside it, without the word). api/weather.php asks the weather service.
 *
 * It is an extra. It starts after the events are up, and shows nothing when the city config
 * has no weather block, the visitor is offline or the last answer is too old.
 */
const Weather = (() => {
    const REFRESH_MS = 15 * 60 * 1000;
    const USABLE_MS = 2 * 60 * 60 * 1000;
    const KINDS = Object.freeze({
        clear: { name: 'Clear', icon: '☀️', night: '🌙' },
        partly: { name: 'Partly cloudy', icon: '⛅' },
        cloudy: { name: 'Cloudy', icon: '☁️' },
        fog: { name: 'Fog', icon: '🌫️' },
        rain: { name: 'Rain', icon: '🌧️' },
        storm: { name: 'Thunderstorm', icon: '⛈️' },
        snow: { name: 'Snow', icon: '🌨️' }
    });

    let element = null, latest = null, asked = 0;

    /** The kind of weather a WMO code stands for: https://open-meteo.com/en/docs#weather_variable_documentation */
    function kindOf(code) {
        if (code >= 95) return 'storm';
        if (code >= 85 || (code >= 71 && code <= 77)) return 'snow';
        if (code >= 51) return 'rain';
        if (code >= 45) return 'fog';
        if (code === 3) return 'cloudy';
        return code >= 1 ? 'partly' : 'clear';
    }

    /** { kind, name, icon, degrees }, or null while there is nothing recent to show. */
    function current() {
        if (!latest || Date.now() - latest.at * 1000 > USABLE_MS) return null;
        const kind = kindOf(latest.code), { name, icon, night } = KINDS[kind];
        // Math.round gives -0 just below zero
        return { kind, name, icon: (!latest.day && night) || icon, degrees: `${Math.round(latest.temperature) || 0}°` };
    }

    function _render() {
        const now = current(), shown = now ? `${now.icon} ${now.degrees} ${now.name}` : '';
        if (element.dataset.shown === shown) return; // the icon is an image that loads
        element.dataset.shown = shown;
        element.hidden = !now;
        const part = (className, text) => {
            const span = document.createElement('span');
            span.className = className;
            span.textContent = text;
            return span;
        };
        element.replaceChildren(...(now ? [
            part('visually-hidden', 'Weather now: '),
            part('weather-icon', now.icon), part('weather-degrees', now.degrees), part('weather-name', now.name)
        ] : []));
    }

    async function refresh() {
        asked = Date.now();
        try {
            const response = await fetch('api/weather.php');
            const answer = response.status === 200 ? await response.json() : null;
            if (Number.isFinite(answer?.temperature) && Number.isFinite(answer.code) && Number.isFinite(answer.at)) latest = answer;
        } catch (e) { /* offline, or no PHP here: what is known stays until it is too old */ }
        _render();
    }

    function init() {
        if (element || !globalThis.__CITY__?.weather) return;
        element = document.getElementById('weather');
        const refreshIfDue = () => { if (!document.hidden && Date.now() - asked >= REFRESH_MS) refresh(); };
        setInterval(refreshIfDue, 60 * 1000);
        document.addEventListener('visibilitychange', refreshIfDue);
        return refresh();
    }

    return { init, refresh, current, kindOf, KINDS };
})();
