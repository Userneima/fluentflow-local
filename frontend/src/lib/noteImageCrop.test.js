// The geometry behind cropping a note's screenshot, written from the
// requirements:
//   - A selection is kept as fractions of the picture, so the same numbers mean
//     the same region in the dialog and at the service's full resolution.
//   - Dragging a corner or an edge moves that side only; the opposite side
//     stays. A side never leaves the picture, and no selection is narrower or
//     shorter than 16 of the picture's own pixels (the whole edge when the
//     picture itself is smaller).
//   - Moving a selection keeps its size and stops at the picture's edges.
//   - A selection of the whole picture is recognised with a small tolerance,
//     because a drag rounds its fractions.
//   - An image citation is found by its alt text and src, with or without a
//     `#crop=` fragment; when the same citation appears twice the position the
//     editor gave picks the one under the button.

import {describe, expect, it} from 'vitest';
import {
    boxFromPoints,
    boxToPixels,
    equalBox,
    findImageRange,
    formatBox,
    isFullBox,
    minSizeFor,
    moveBox,
    pixelsToBox,
    resizeBox,
    wholeBox,
    withMinSize,
} from './noteImageCrop.js';

const box = (x0, y0, x1, y1) => ({x0, y0, x1, y1});

// Fractions come out of drag arithmetic, so compare them as numbers.
const expectBox = (actual, expected) => {
    for (const key of ['x0', 'y0', 'x1', 'y1']) expect(actual[key]).toBeCloseTo(expected[key], 10);
};

describe('a selection of the whole picture', () => {
    it('is 0..1 on both sides, and is recognised despite a drag rounding it', () => {
        expect(wholeBox()).toEqual(box(0, 0, 1, 1));
        expect(isFullBox(wholeBox())).toBe(true);
        expect(isFullBox(box(0.0004, 0, 0.9996, 1))).toBe(true);
        expect(isFullBox(box(0, 0, 0.99, 1))).toBe(false);
        expect(isFullBox(box(0.01, 0, 1, 1))).toBe(false);
    });

    it('compares and writes the same numbers the service is sent', () => {
        expect(equalBox(box(0.1, 0.2, 0.3, 0.4), box(0.1, 0.2, 0.3, 0.4))).toBe(true);
        expect(equalBox(box(0.1, 0.2, 0.3, 0.4), box(0.1, 0.2, 0.3, 0.5))).toBe(false);
        expect(formatBox(box(0.123456, 0.2, 0.987654, 1))).toBe('0.1235,0.2,0.9877,1');
        expect(formatBox(null)).toBe('');
    });
});

describe('pixels and fractions', () => {
    it('turns a dragged rectangle into fractions of the picture and back', () => {
        const rect = {left: 128, top: 72, width: 640, height: 360};
        const fractions = pixelsToBox(rect, 1280, 720);
        expect(fractions).toEqual(box(0.1, 0.1, 0.6, 0.6));
        expect(boxToPixels(fractions, 1280, 720)).toEqual(rect);
    });

    it('keeps a rectangle that runs past the picture inside it', () => {
        expect(pixelsToBox({left: -20, top: -10, width: 2000, height: 1000}, 1280, 720))
            .toEqual(box(0, 0, 1, 1));
        expect(pixelsToBox({left: 640, top: 360, width: 0, height: 0}, 1280, 720))
            .toEqual(box(0.5, 0.5, 0.5, 0.5));
    });

    it('normalises a drag in either direction', () => {
        expect(boxFromPoints({x: 0.6, y: 0.7}, {x: 0.2, y: 0.1})).toEqual(box(0.2, 0.1, 0.6, 0.7));
        expect(boxFromPoints({x: -0.5, y: 0}, {x: 1.5, y: 1})).toEqual(box(0, 0, 1, 1));
    });
});

describe('moving the box', () => {
    it('keeps its size and stops at the picture edges', () => {
        expectBox(moveBox(box(0.2, 0.2, 0.6, 0.6), 0.1, 0.1), box(0.3, 0.3, 0.7, 0.7));
        expectBox(moveBox(box(0.2, 0.2, 0.6, 0.6), 0.9, 0.9), box(0.6, 0.6, 1, 1));
        expectBox(moveBox(box(0.2, 0.2, 0.6, 0.6), -0.9, -0.9), box(0, 0, 0.4, 0.4));
    });
});

describe('dragging the eight handles', () => {
    const start = box(0.2, 0.2, 0.8, 0.8);
    const options = {width: 1280, height: 720, minPx: 16};

    it('moves only the side the handle belongs to', () => {
        expectBox(resizeBox(start, 'e', 0.1, 0.1, options), box(0.2, 0.2, 0.9, 0.8));
        expectBox(resizeBox(start, 'w', 0.1, 0.1, options), box(0.3, 0.2, 0.8, 0.8));
        expectBox(resizeBox(start, 's', 0.1, 0.1, options), box(0.2, 0.2, 0.8, 0.9));
        expectBox(resizeBox(start, 'n', 0.1, 0.1, options), box(0.2, 0.3, 0.8, 0.8));
    });

    it('moves both sides of a corner', () => {
        expectBox(resizeBox(start, 'se', 0.1, 0.1, options), box(0.2, 0.2, 0.9, 0.9));
        expectBox(resizeBox(start, 'sw', 0.1, 0.1, options), box(0.3, 0.2, 0.8, 0.9));
        expectBox(resizeBox(start, 'ne', 0.1, 0.1, options), box(0.2, 0.3, 0.9, 0.8));
        expectBox(resizeBox(start, 'nw', 0.1, 0.1, options), box(0.3, 0.3, 0.8, 0.8));
    });

    it('stops at the picture edges', () => {
        expectBox(resizeBox(start, 'e', 0.9, 0, options), box(0.2, 0.2, 1, 0.8));
        expectBox(resizeBox(start, 'w', -0.9, 0, options), box(0, 0.2, 0.8, 0.8));
        expectBox(resizeBox(start, 'n', 0, -0.9, options), box(0.2, 0, 0.8, 0.8));
        expectBox(resizeBox(start, 's', 0, 0.9, options), box(0.2, 0.2, 0.8, 1));
    });

    it('never makes a side shorter than 16 of the picture pixels', () => {
        const wide = {width: 100, height: 100, minPx: 16};
        // 16/100 = 0.16 of the picture.
        expectBox(resizeBox(box(0, 0, 1, 1), 'e', -0.99, 0, wide), box(0, 0, 0.16, 1));
        expectBox(resizeBox(box(0, 0, 1, 1), 'w', 0.99, 0, wide), box(0.84, 0, 1, 1));
        expectBox(resizeBox(box(0, 0, 1, 1), 's', 0, -0.99, wide), box(0, 0, 1, 0.16));
        expectBox(resizeBox(box(0, 0, 1, 1), 'n', 0, 0.99, wide), box(0, 0.84, 1, 1));
    });

    it('a picture smaller than 16px keeps its whole edge', () => {
        expect(minSizeFor(8, 8)).toEqual({width: 1, height: 1});
        const tiny = {width: 8, height: 8, minPx: 16};
        expectBox(resizeBox(box(0, 0, 1, 1), 'e', -0.9, 0, tiny), box(0, 0, 1, 1));
    });

    it('grows a short drag from the min size away from where it started', () => {
        const options = {width: 1000, height: 500, minPx: 16};
        expectBox(withMinSize(box(0.5, 0.5, 0.5, 0.5), {...options, anchor: {x: 0.5, y: 0.5}}),
            box(0.5, 0.5, 0.516, 0.532));
        expectBox(withMinSize(box(0.5, 0.5, 0.5, 0.5), {...options, anchor: {x: 0.6, y: 0.6}}),
            box(0.484, 0.468, 0.5, 0.5));
    });
});

describe('finding the image citation in the note', () => {
    const SRC = 'note_0001.jpg';
    const ALT = '关键画面';

    it('finds the one citation that matches alt and src', () => {
        const doc = `# 笔记\n\n![${ALT}](${SRC})\n\n结尾。`;
        expect(findImageRange(doc, SRC, ALT)).toEqual({
            from: doc.indexOf('!['),
            to: doc.indexOf(')') + 1,
        });
    });

    it('takes the whole citation when it carries a #crop fragment', () => {
        const doc = `前面的字\n![${ALT}](${SRC}#crop=0.1,0.2,0.5,0.4)\n后面的字.`;
        const range = findImageRange(doc, SRC, ALT);
        expect(doc.slice(range.from, range.to)).toBe(`![${ALT}](${SRC}#crop=0.1,0.2,0.5,0.4)`);
    });

    it('picks the copy the editor pointed at when the same citation appears twice', () => {
        const doc = `![${ALT}](${SRC})\n\n中间\n\n![${ALT}](${SRC})\n`;
        const first = doc.indexOf('![');
        const second = doc.indexOf('![', first + 1);
        expect(findImageRange(doc, SRC, ALT, first)).toEqual({from: first, to: first + `![${ALT}](${SRC})`.length});
        expect(findImageRange(doc, SRC, ALT, second)).toEqual({from: second, to: second + `![${ALT}](${SRC})`.length});
    });

    it('changes nothing when the position is outside every copy or nothing matches', () => {
        const doc = `![${ALT}](${SRC})\n\n![${ALT}](${SRC})\n`;
        expect(findImageRange(doc, SRC, ALT, 23)).toBeNull();
        expect(findImageRange(doc, SRC, ALT)).toBeNull();
        expect(findImageRange(doc, 'note_0002.jpg', ALT, 0)).toBeNull();
        expect(findImageRange(doc, SRC, '另一个说明', 0)).toBeNull();
        expect(findImageRange('', SRC, ALT)).toBeNull();
        expect(findImageRange(doc, '', ALT, 0)).toBeNull();
    });
});
