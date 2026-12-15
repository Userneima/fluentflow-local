// 「问这段」 over the transcript: after the reader selects words in the
// transcript pane (marked data-ask-from="transcript"; its rows are text boxes
// in one view and editable text in the other), a button above the selection
// hands those words to the 边看边问 box. The note has its own beside
// 「看原话」 (lib/noteFollowEditor.js).
import {useEffect, useState} from 'react';
import {button} from '../lib/ui.js';

const AREA = '[data-ask-from="transcript"]';

// The words selected inside the transcript pane, and where to show the button.
const selectionIn = (target) => {
    const area = target instanceof Element ? target.closest(AREA) : null;
    if (!area) return null;
    if (target instanceof HTMLTextAreaElement || target instanceof HTMLInputElement) {
        const {selectionStart: from, selectionEnd: to} = target;
        if (from === null || to === null || from === to) return null;
        const text = target.value.slice(from, to).trim();
        const box = target.getBoundingClientRect();
        return text ? {text, left: box.left, top: box.top} : null;
    }
    const selection = window.getSelection?.();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return null;
    const range = selection.getRangeAt(0);
    if (!area.contains(range.commonAncestorContainer)) return null;
    const text = selection.toString().trim();
    const box = range.getBoundingClientRect();
    return text ? {text, left: box.left, top: box.top} : null;
};

const AskBubble = ({lang, canAsk, onAsk}) => {
    const [shown, setShown] = useState(null);

    useEffect(() => {
        if (!canAsk) { setShown(null); return undefined; }
        // Read after the browser has settled the selection the release made.
        const look = (event) => window.setTimeout(() => setShown(selectionIn(event.target)), 0);
        const away = (event) => {
            if (event.target instanceof Element && event.target.closest('[data-ask-bubble]')) return;
            setShown(null);
        };
        const hide = () => setShown(null);
        document.addEventListener('mouseup', look);
        document.addEventListener('keyup', look);
        document.addEventListener('mousedown', away);
        window.addEventListener('scroll', hide, true);
        window.addEventListener('resize', hide);
        return () => {
            document.removeEventListener('mouseup', look);
            document.removeEventListener('keyup', look);
            document.removeEventListener('mousedown', away);
            window.removeEventListener('scroll', hide, true);
            window.removeEventListener('resize', hide);
        };
    }, [canAsk]);

    if (!shown) return null;
    const top = shown.top - 36 >= 8 ? shown.top - 36 : shown.top + 8;
    const left = Math.max(8, Math.min(shown.left, window.innerWidth - 90));
    return (
        <div data-ask-bubble="" className="fixed z-30 rounded-[10px] shadow-[0_10px_24px_-16px_rgba(17,17,17,0.55)]" style={{left, top}}>
            <button
                type="button"
                data-testid="transcript-ask"
                // Pressing it must not drop the selection before it is read.
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => { onAsk(shown.text); setShown(null); }}
                className={button('secondary', 'sm')}
            >
                {lang === 'zh' ? '问这段' : 'Ask about this'}
            </button>
        </div>
    );
};

export default AskBubble;
