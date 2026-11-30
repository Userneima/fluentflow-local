import {useRef} from 'react';
import {clampNoteWidth, noteWidthFromPointer, nudgeNoteWidth} from '../lib/editorLayoutPrefs.js';

// Vertical divider between the transcript and note panes. The width itself
// lives in the editor page because both panes read it; this component only
// turns pointer and keyboard input into a note width, and occupies exactly the
// gap the two panes used to be separated by.
const EditorSplitHandle = ({containerRef, onChange, onCommit, onReset, lang}) => {
    const draggingRef = useRef(false);

    const containerRect = () => containerRef.current?.getBoundingClientRect();

    // The default layout sizes the note by class, not by the stored width, so a
    // keypress starts from the pane as drawn rather than from the preference.
    const drawnNoteWidth = () => {
        const rect = containerRect();
        const note = containerRef.current?.lastElementChild?.getBoundingClientRect();
        if (!rect || !note) return null;
        return clampNoteWidth(note.width, rect.width);
    };

    const applyFromClientX = (clientX) => {
        const next = noteWidthFromPointer(clientX, containerRect());
        if (next !== null) onChange(next);
    };

    const label = lang === 'zh'
        ? '拖动调整左右宽度，双击恢复默认；视频复查和文本校对各记一套'
        : 'Drag to resize the panes, double-click to reset; video and text review each keep their own width';

    const handleKeyDown = (event) => {
        // Left arrow widens the note: the divider moves left.
        const direction = event.key === 'ArrowLeft' ? 1 : event.key === 'ArrowRight' ? -1 : 0;
        if (!direction) return;
        event.preventDefault();
        const rect = containerRect();
        const next = nudgeNoteWidth(drawnNoteWidth(), direction, rect?.width);
        if (next === null) return;
        onChange(next);
        onCommit(next);
    };

    return (
        <div
            role="separator"
            aria-orientation="vertical"
            aria-label={label}
            title={label}
            tabIndex={0}
            onPointerDown={(event) => {
                // Without this the browser starts a text selection drag across
                // both panes instead of resizing.
                event.preventDefault();
                draggingRef.current = true;
                event.currentTarget.setPointerCapture?.(event.pointerId);
                applyFromClientX(event.clientX);
            }}
            onPointerMove={(event) => {
                if (draggingRef.current) applyFromClientX(event.clientX);
            }}
            onPointerUp={(event) => {
                if (!draggingRef.current) return;
                draggingRef.current = false;
                event.currentTarget.releasePointerCapture?.(event.pointerId);
                onCommit();
            }}
            onPointerCancel={() => { draggingRef.current = false; }}
            onDoubleClick={onReset}
            onKeyDown={handleKeyDown}
            className="group/split flex w-4 shrink-0 cursor-col-resize touch-none select-none items-center justify-center focus-visible:outline-none"
        >
            <span className="h-16 w-1 rounded-full bg-[#e4e0e0] transition-colors group-hover/split:bg-primary/60 group-focus-visible/split:bg-primary dark:bg-white/[0.16] dark:group-hover/split:bg-primary/70"/>
        </div>
    );
};

export default EditorSplitHandle;
