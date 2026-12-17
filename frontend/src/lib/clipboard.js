// Copy a link the way this page can: navigator.clipboard needs a secure
// context, which http:// on another machine's address is not; there the old
// textarea selection still works.
export const copyToClipboard = async (text) => {
    if (navigator.clipboard?.writeText) {
        try {
            await navigator.clipboard.writeText(text);
            return true;
        } catch (_) {
            // Fall through to the textarea.
        }
    }
    let area = null;
    try {
        area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        area?.remove();
    }
};
