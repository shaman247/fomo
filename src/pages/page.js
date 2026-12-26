// The one thing on these pages that needs a script: the share sheet, or copying the link.
const button = document.querySelector('[data-share]');
if (button) {
    button.hidden = false;
    button.addEventListener('click', async () => {
        const url = document.querySelector('link[rel=canonical]').href;
        const label = button.lastChild, text = label.textContent;
        try {
            if (navigator.share) { await navigator.share({ url, title: document.querySelector('h1').textContent }); return; }
            await navigator.clipboard.writeText(url);
            label.textContent = 'Link copied';
        } catch (error) {
            if (error.name === 'AbortError') return;
            label.textContent = 'Could not copy';
        }
        setTimeout(() => { label.textContent = text; }, 2500);
    });
}
