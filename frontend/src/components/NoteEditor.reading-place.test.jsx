// @vitest-environment jsdom

// The note opens where the reader left it (decision 5.63), and the place is
// written down only after the reader scrolled the note themselves. Written
// from the requirements, not from the code:
//   - A place kept for this task is read when the note opens and the note is
//     scrolled to it.
//   - A note with no place kept is left where the editor put it.
//   - The reader scrolling the note (wheel, touch, keys, pressing on it) and
//     leaving writes the place, with the follow switch as it was.
//   - Scrolling nobody asked for (the note follows the playback, a newer note
//     is taken in) does not write a place: a note opened and left again keeps
//     opening at the top.
// The scroll arithmetic itself is tested in lib/noteReadingPlace.test.js; here
// the view is jsdom's, so the two line functions are replaced.

import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, waitFor} from '@testing-library/react';

vi.mock('../app/shared.jsx', () => ({apiFetch: vi.fn()}));
vi.mock('../lib/noteReadingPlace.js', () => {
    const storage = {getItem: () => null, setItem: () => {}};
    return {
        noteReadingStorage: () => storage,
        readReadingPlace: vi.fn(),
        readingPlaceOf: vi.fn(),
        scrollTopForPlace: vi.fn(),
        writeReadingPlace: vi.fn(),
    };
});

import {readReadingPlace, readingPlaceOf, scrollTopForPlace, writeReadingPlace} from '../lib/noteReadingPlace.js';
import NoteEditor from './NoteEditor.jsx';

// jsdom has no layout; CodeMirror asks for rectangles when it measures.
const noRects = () => ({length: 0, item: () => null, [Symbol.iterator]: function* () {}});
const emptyRect = () => ({x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0, toJSON: () => ({})});
Range.prototype.getClientRects = noRects;
Range.prototype.getBoundingClientRect = emptyRect;
Element.prototype.getClientRects = noRects;

const NOTE = [
    '# 对罗福莉的访谈',
    '',
    '## 一、开场片段',
    '',
    '正文里有 **加粗** 和 *斜体*。',
    '',
    '## 二、算力配比',
    '',
    '她说 3:1:1 是刻意设计的。',
    '',
    '## 三、讨论',
    '',
    '讨论的话。',
    '',
].join('\n');

const open = (props = {}) => {
    const view = render(<NoteEditor lang="zh" markdown={NOTE} taskId="task-1" {...props}/>);
    return {...view, scroller: view.container.querySelector('.cm-scroller')};
};

beforeEach(() => {
    vi.clearAllMocks();
    readReadingPlace.mockReturnValue(null);
    readingPlaceOf.mockReturnValue(null);
    scrollTopForPlace.mockReturnValue(null);
});

afterEach(() => cleanup());

describe('opening the note where it was left', () => {
    it('reads the place kept for this task and scrolls the note to it', async () => {
        const place = {line: 9, offset: -4, following: false};
        readReadingPlace.mockReturnValue(place);
        scrollTopForPlace.mockReturnValue(320);
        const {scroller} = open();
        expect(readReadingPlace).toHaveBeenCalledWith(expect.anything(), 'task-1');
        await waitFor(() => expect(scroller.scrollTop).toBe(320));
        expect(scrollTopForPlace).toHaveBeenCalledWith(expect.anything(), place);
    });

    it('stays where the editor put it without a place', async () => {
        const {scroller} = open();
        await waitFor(() => expect(readReadingPlace).toHaveBeenCalled());
        expect(scrollTopForPlace).not.toHaveBeenCalled();
        expect(scroller.scrollTop).toBe(0);
    });
});

describe('writing down where the reader got to', () => {
    it('keeps the place when the reader scrolled the note themselves and left', () => {
        readingPlaceOf.mockReturnValue({line: 9, offset: -4});
        const {scroller, unmount} = open();
        fireEvent.wheel(scroller);
        fireEvent.scroll(scroller);
        unmount();
        expect(writeReadingPlace).toHaveBeenCalledWith(expect.anything(), 'task-1', {line: 9, offset: -4, following: true});
    });

    it('keeps the follow switch as it was', () => {
        readingPlaceOf.mockReturnValue({line: 2, offset: 0});
        const follow = {rows: [], activeKey: null, alsoKeys: [], following: false, progress: 0, revealToken: 0, onSeek: () => {}};
        const {scroller, unmount} = open({follow});
        fireEvent.pointerDown(scroller);
        unmount();
        expect(writeReadingPlace).toHaveBeenCalledWith(expect.anything(), 'task-1', {line: 2, offset: 0, following: false});
    });

    it('writes nothing for a note nobody moved', () => {
        readingPlaceOf.mockReturnValue({line: 1, offset: 0});
        const {scroller, unmount} = open();
        // CodeMirror and the followed playback scroll the note by themselves.
        fireEvent.scroll(scroller);
        unmount();
        expect(writeReadingPlace).not.toHaveBeenCalled();
    });
});
