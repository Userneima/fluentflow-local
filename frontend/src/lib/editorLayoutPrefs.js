// Editor workspace layout preferences: how wide the note pane is in each
// reading scene, and whether the page header stays pinned open during playback.
// Both are per-browser reading comfort settings, not result data, so they live
// in localStorage and never travel with the job.
//
// The note width is kept in pixels, not as a share of the window: the note is
// read at one width whatever the browser window does, and the transcript pane
// takes the rest, so widening the window widens the video and the sentence list.
// Each review scene keeps its own width, because watching the video wants the
// note narrow and listening to the audio wants it wide; switching scenes must
// not need another drag.

export const NOTE_WIDTH_STORAGE_KEY = 'fluentflow_editor_note_width';

// The split used to be stored as a share of the window; it is dropped the first
// time the per-scene widths are read, since a share cannot be turned into pixels
// before the page has been measured.
const LEGACY_SPLIT_RATIO_KEY = 'fluentflow_editor_split_ratio';

// The editor's review modes; each keeps a width of its own.
export const NOTE_WIDTH_SCENES = ['text', 'video'];

// Neither pane may be dragged down to a sliver where its toolbar wraps into an
// unreadable column.
export const MIN_NOTE_WIDTH = 360;
export const MIN_TRANSCRIPT_WIDTH = 320;
export const NOTE_WIDTH_KEYBOARD_STEP = 24;
// The divider itself sits between the two panes; the transcript's floor is a
// floor on its room, not on the space left once the divider took its own.
export const SPLIT_HANDLE_WIDTH = 16;

const storage = () => {
    try {
        return globalThis.localStorage || null;
    } catch {
        // Private mode and blocked third-party storage both throw on access.
        return null;
    }
};

/**
 * A usable note width in pixels, or `null` when there is none. `containerWidth`
 * is the space both panes share; without it only the note's own floor applies.
 */
export const clampNoteWidth = (value, containerWidth) => {
    // Number(null) and Number('') are both 0, which would silently clamp a
    // missing preference to the minimum and shrink the note pane.
    if (value === null || value === undefined || value === '') return null;
    const width = Number(value);
    if (!Number.isFinite(width)) return null;
    const room = Number(containerWidth);
    const widest = Number.isFinite(room) && room > 0
        ? Math.max(MIN_NOTE_WIDTH, room - MIN_TRANSCRIPT_WIDTH - SPLIT_HANDLE_WIDTH)
        : Number.POSITIVE_INFINITY;
    return Math.round(Math.min(widest, Math.max(MIN_NOTE_WIDTH, width)));
};

export const noteWidthFromPointer = (clientX, rect) => {
    if (!rect || !(rect.width > 0)) return null;
    return clampNoteWidth(rect.left + rect.width - clientX, rect.width);
};

/** `direction` is +1 for a wider note (the divider moves left). */
export const nudgeNoteWidth = (width, direction, containerWidth) => {
    const base = clampNoteWidth(width, containerWidth);
    if (base === null) return null;
    return clampNoteWidth(base + direction * NOTE_WIDTH_KEYBOARD_STEP, containerWidth);
};

/** Widths kept so far, by scene: `{text: 420, video: 680}`. */
export const loadNoteWidths = () => {
    const store = storage();
    if (!store) return {};
    let stored;
    try {
        stored = JSON.parse(store.getItem(NOTE_WIDTH_STORAGE_KEY) || '{}');
        store.removeItem(LEGACY_SPLIT_RATIO_KEY);
    } catch (_) {
        return {};
    }
    if (!stored || typeof stored !== 'object') return {};
    return Object.fromEntries(NOTE_WIDTH_SCENES
        .map((scene) => [scene, clampNoteWidth(stored[scene])])
        .filter(([, width]) => width !== null));
};

/** Saves one scene's width; `null` forgets it, so that scene follows the window again. */
export const saveNoteWidth = (scene, width) => {
    if (!NOTE_WIDTH_SCENES.includes(scene)) return;
    const store = storage();
    if (!store) return;
    try {
        const widths = loadNoteWidths();
        const clamped = clampNoteWidth(width);
        if (clamped === null) delete widths[scene];
        else widths[scene] = clamped;
        if (Object.keys(widths).length) store.setItem(NOTE_WIDTH_STORAGE_KEY, JSON.stringify(widths));
        else store.removeItem(NOTE_WIDTH_STORAGE_KEY);
    } catch (_) {
        // A full or blocked quota must not break the drag interaction.
    }
};

/**
 * Inline styles that turn a stored width into pane widths. Returns empty styles
 * while the scene has no width of its own, so the responsive Tailwind classes
 * stay in charge of the default layout.
 */
export const splitPaneStyles = (noteWidth) => {
    const clamped = clampNoteWidth(noteWidth);
    if (clamped === null) return {left: undefined, right: undefined};
    return {
        left: {flex: '1 1 0%'},
        // `width: auto` is required: the note pane pins itself to a fixed width
        // at xl and above, and a class width would win over flex-basis alone.
        // The max width is what gives way when the window is narrower than the
        // two panes: the note shrinks so the transcript keeps room to read.
        right: {width: 'auto', flex: `0 1 ${clamped}px`, maxWidth: `calc(100% - ${MIN_TRANSCRIPT_WIDTH + SPLIT_HANDLE_WIDTH}px)`},
    };
};
