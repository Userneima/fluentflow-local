// Where the reader left the note, kept per task (decision 5.63). Written from
// the requirements:
//   - The place is the line at the top of the pane and the gap from the pane's
//     top edge to that line's top, kept per task; another task's place is not
//     returned, and a broken record is ignored rather than restored.
//   - Putting the place back needs no knowledge of the layout it was saved
//     in: the same line ends up the same distance from the top edge after the
//     window is resized or the lines above are laid out differently.
//   - Whether the note was following the playback is kept with the place; a
//     record without it counts as following.

import {describe, expect, it} from 'vitest';
import {Text} from '@codemirror/state';
import {noteReadingStorage, readReadingPlace, readingPlaceOf, scrollTopForPlace, writeReadingPlace} from './noteReadingPlace.js';

const mapStorage = () => {
    const values = new Map();
    return {
        values,
        getItem: (key) => (values.has(key) ? values.get(key) : null),
        setItem: (key, value) => values.set(key, String(value)),
    };
};

// A view as CodeMirror exposes it: line blocks measured from the top of the
// document, which sits at `documentTop` on screen.
const viewOf = ({lines, topOf = {}, scrollTop = 0, documentTop = 0, scrollerTop = 0, viewportHeight = 700}) => {
    const doc = Text.of(lines);
    const blockAt = (number) => ({from: doc.line(number).from, to: doc.line(number).to, top: topOf[number] ?? 0});
    const all = lines.map((_, index) => blockAt(index + 1));
    return {
        state: {doc},
        documentTop,
        scrollDOM: {scrollTop, clientHeight: viewportHeight, getBoundingClientRect: () => ({top: scrollerTop})},
        lineBlockAt: (pos) => ({top: topOf[doc.lineAt(pos).number] ?? 0}),
        lineBlockAtHeight: (height) => all.filter((block) => block.top <= height).pop() || all[0],
        viewportLineBlocks: all,
    };
};

describe('the place the note was left at', () => {
    it('reads the first line starting inside the pane and its gap from the top edge', () => {
        // The pane's top edge is at 100 on screen, its first line starts 20
        // below it, and the pane is scrolled 200 down: the first line is now
        // at -80, the line starting 160 into the text is above the top edge,
        // and the one starting 220 is 40 below it.
        const view = viewOf({lines: ['a', 'b', 'c', 'd', 'e'], topOf: {1: 0, 2: 40, 3: 80, 4: 160, 5: 220}, scrollTop: 200, documentTop: -80, scrollerTop: 100});
        expect(readingPlaceOf(view)).toEqual({line: 5, offset: 40});
    });

    it('anchors the line under a screenshot running over the top edge', () => {
        // Line 2 is a screenshot from 40 to 1000: its top is above the edge,
        // so the place is the line starting 320 below the edge at 1000.
        const view = viewOf({lines: ['a', 'screenshot', 'c'], topOf: {1: 0, 2: 40, 3: 1000}, scrollTop: 600, documentTop: -580, scrollerTop: 100});
        expect(readingPlaceOf(view)).toEqual({line: 3, offset: 320});
    });

    it('anchors the screenshot itself when it fills the whole pane', () => {
        // The screenshot runs from 40 to 3040, past the bottom of the pane:
        // there is no line starting inside it, so the place is the screenshot
        // and how far into it the pane is scrolled.
        const view = viewOf({lines: ['a', 'screenshot', 'c'], topOf: {1: 0, 2: 40, 3: 3040}, scrollTop: 1600, documentTop: -1580, scrollerTop: 100});
        expect(readingPlaceOf(view)).toEqual({line: 2, offset: -1640});
    });

    it('puts the line back at the same height after the lines above got taller', () => {
        const saved = {line: 5, offset: 40};
        // Same note after a narrower window: line 5 now starts at 300, and
        // the editor is scrolled to the top.
        const view = viewOf({lines: ['a', 'b', 'c', 'd', 'e', 'f'], topOf: {1: 0, 2: 60, 3: 120, 4: 200, 5: 300}, scrollTop: 0, documentTop: 120, scrollerTop: 100});
        const top = scrollTopForPlace(view, saved);
        // Line 5 was at 320 on screen and has to be 40 below the top edge.
        expect(top).toBe(280);
        // Scrolled there, the place reads back as it was.
        view.scrollDOM.scrollTop = top;
        view.documentTop = 120 - top;
        expect(readingPlaceOf(view)).toEqual({line: 5, offset: 40});
        // Asking again from there changes nothing.
        expect(scrollTopForPlace(view, saved)).toBe(top);
    });

    it('never scrolls above the top of the note', () => {
        const view = viewOf({lines: ['a', 'b'], topOf: {1: 0, 2: 40}, firstVisibleLine: 1, documentTop: -200, scrollerTop: 100});
        expect(scrollTopForPlace(view, {line: 1, offset: 0})).toBe(0);
    });

    it('clamps a line the note no longer has', () => {
        const view = viewOf({lines: ['a', 'b', 'c'], topOf: {1: 0, 2: 40, 3: 80}, documentTop: 20, scrollerTop: 0});
        expect(scrollTopForPlace(view, {line: 90, offset: 0})).toBe(100);
    });

    it('has nothing to read or put back without a drawn line', () => {
        const view = viewOf({lines: ['a'], topOf: {1: 0}});
        view.viewportLineBlocks = [];
        expect(readingPlaceOf(view)).toBeNull();
        expect(scrollTopForPlace({scrollDOM: null, state: {doc: Text.of(['a'])}}, {line: 1, offset: 0})).toBeNull();
        expect(scrollTopForPlace(view, {line: 0, offset: 0})).toBeNull();
        expect(readingPlaceOf(null)).toBeNull();
    });
});

describe('the place kept between visits', () => {
    it('keeps each task apart and survives a write and a read', () => {
        const storage = mapStorage();
        writeReadingPlace(storage, 't1', {line: 12, offset: -8.6, following: false});
        expect(readReadingPlace(storage, 't1')).toEqual({line: 12, offset: -9, following: false});
        expect(readReadingPlace(storage, 't2')).toBeNull();
    });

    it('counts a record without the follow switch as following', () => {
        const storage = mapStorage();
        storage.setItem('fluentflow_note_reading_place_t1', JSON.stringify({line: 3, offset: 4}));
        expect(readReadingPlace(storage, 't1')).toEqual({line: 3, offset: 4, following: true});
    });

    it('ignores a record it cannot trust instead of jumping somewhere', () => {
        const storage = mapStorage();
        for (const broken of ['not json', '{}', '{"line": 0, "offset": 0}', '{"line": 2}', '{"line": 2, "offset": "here"}', '{"line": 2.5, "offset": 0}', 'null']) {
            storage.setItem('fluentflow_note_reading_place_t1', broken);
            expect(readReadingPlace(storage, 't1')).toBeNull();
        }
        writeReadingPlace(storage, 't1', {line: 0, offset: 0});
        expect(storage.values.size).toBe(1);
    });

    it('has nowhere to keep a place without a task or a storage', () => {
        const storage = mapStorage();
        writeReadingPlace(storage, '', {line: 1, offset: 0});
        expect(storage.values.size).toBe(0);
        expect(readReadingPlace(storage, '')).toBeNull();
        expect(readReadingPlace(null, 't1')).toBeNull();
        // No page here: nothing to read from or write to.
        expect(noteReadingStorage()).toBeNull();
    });
});
