import {afterEach, beforeEach, describe, expect, it} from 'vitest';
import {
    MIN_NOTE_WIDTH,
    MIN_TRANSCRIPT_WIDTH,
    NOTE_WIDTH_KEYBOARD_STEP,
    SPLIT_HANDLE_WIDTH,
    NOTE_WIDTH_STORAGE_KEY,
    clampNoteWidth,
    loadNoteWidths,
    noteWidthFromPointer,
    nudgeNoteWidth,
    saveNoteWidth,
    splitPaneStyles,
} from './editorLayoutPrefs.js';

const memoryStorage = () => {
    const map = new Map();
    return {
        getItem: (key) => (map.has(key) ? map.get(key) : null),
        setItem: (key, value) => map.set(key, String(value)),
        removeItem: (key) => map.delete(key),
    };
};

describe('note width math', () => {
    it('keeps both panes usable', () => {
        expect(clampNoteWidth(600, 1400)).toBe(600);
        // Neither pane can be squeezed below its floor; the divider takes its
        // own room out of the shared width before either floor applies.
        expect(clampNoteWidth(10, 1400)).toBe(MIN_NOTE_WIDTH);
        expect(clampNoteWidth(1300, 1400)).toBe(1400 - MIN_TRANSCRIPT_WIDTH - SPLIT_HANDLE_WIDTH);
    });

    it('only applies the note floor when the window has not been measured', () => {
        expect(clampNoteWidth(10)).toBe(MIN_NOTE_WIDTH);
        expect(clampNoteWidth(900)).toBe(900);
    });

    it('treats unusable values as "no width of its own" rather than 0', () => {
        expect(clampNoteWidth('nope')).toBeNull();
        expect(clampNoteWidth(null)).toBeNull();
        expect(clampNoteWidth('')).toBeNull();
        expect(clampNoteWidth('520')).toBe(520);
    });

    it('measures the note from where the divider was dropped', () => {
        const rect = {left: 100, width: 1200};
        // Divider dropped at 500 leaves 800 pixels to the note on the right.
        expect(noteWidthFromPointer(500, rect)).toBe(800);
        // Dragging past either end stops at the limit instead of collapsing a pane.
        expect(noteWidthFromPointer(1400, rect)).toBe(MIN_NOTE_WIDTH);
        expect(noteWidthFromPointer(100, rect)).toBe(1200 - MIN_TRANSCRIPT_WIDTH - SPLIT_HANDLE_WIDTH);
    });

    it('ignores a container that has not been measured yet', () => {
        expect(noteWidthFromPointer(300, null)).toBeNull();
        expect(noteWidthFromPointer(300, {left: 0, width: 0})).toBeNull();
    });

    it('steps from the width drawn on the page', () => {
        expect(nudgeNoteWidth(600, 1, 1400)).toBe(600 + NOTE_WIDTH_KEYBOARD_STEP);
        expect(nudgeNoteWidth(600, -1, 1400)).toBe(600 - NOTE_WIDTH_KEYBOARD_STEP);
        expect(nudgeNoteWidth(MIN_NOTE_WIDTH, -1, 1400)).toBe(MIN_NOTE_WIDTH);
        expect(nudgeNoteWidth(null, 1, 1400)).toBeNull();
    });
});

describe('pane styles', () => {
    it('leaves the page default layout alone until the scene has a width', () => {
        expect(splitPaneStyles(null)).toEqual({left: undefined, right: undefined});
    });

    it('pins the note in pixels and gives the rest of the window to the transcript', () => {
        const {left, right} = splitPaneStyles(520);
        expect(left).toEqual({flex: '1 1 0%'});
        // No grow and a pixel basis: widening the window never widens the note.
        expect(right.flex).toBe('0 1 520px');
        // A narrow window shrinks the note instead of the transcript.
        expect(right.maxWidth).toBe(`calc(100% - ${MIN_TRANSCRIPT_WIDTH + SPLIT_HANDLE_WIDTH}px)`);
    });
});

describe('persistence', () => {
    let original;

    beforeEach(() => {
        original = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
        Object.defineProperty(globalThis, 'localStorage', {value: memoryStorage(), configurable: true});
    });

    afterEach(() => {
        if (original) Object.defineProperty(globalThis, 'localStorage', original);
        else delete globalThis.localStorage;
    });

    it('keeps one width per review scene', () => {
        saveNoteWidth('text', 380);
        saveNoteWidth('video', 680);
        expect(loadNoteWidths()).toEqual({text: 380, video: 680});
    });

    it('forgets one scene without touching the other', () => {
        saveNoteWidth('text', 380);
        saveNoteWidth('video', 680);
        saveNoteWidth('video', null);
        expect(loadNoteWidths()).toEqual({text: 380});
    });

    it('drops the storage key once nothing is kept', () => {
        saveNoteWidth('text', 380);
        saveNoteWidth('text', null);
        expect(globalThis.localStorage.getItem(NOTE_WIDTH_STORAGE_KEY)).toBeNull();
    });

    it('drops the old share-of-the-window setting', () => {
        globalThis.localStorage.setItem('fluentflow_editor_split_ratio', '0.62');
        expect(loadNoteWidths()).toEqual({});
        expect(globalThis.localStorage.getItem('fluentflow_editor_split_ratio')).toBeNull();
    });

    it('survives storage being unavailable', () => {
        Object.defineProperty(globalThis, 'localStorage', {
            get() { throw new Error('blocked'); },
            configurable: true,
        });

        expect(() => saveNoteWidth('text', 400)).not.toThrow();
        expect(loadNoteWidths()).toEqual({});
    });
});
