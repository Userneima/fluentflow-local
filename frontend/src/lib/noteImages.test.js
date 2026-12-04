// The pictures the enlarged view walks through (decision 5.67) are the ones
// the note shows: an image written inside a code block is an example, not a
// picture (2026-12-04 review, A8).
import {describe, expect, it} from 'vitest';
import {noteImages} from './noteLivePreview.js';

describe('noteImages', () => {
    it('skips images written inside a fenced code block', () => {
        const text = [
            '![一](a.jpg)',
            '```markdown',
            '![示例](example.jpg)',
            '```',
            '![二](a.jpg)',
        ].join('\n');
        expect(noteImages(text).map((image) => image.alt)).toEqual(['一', '二']);
    });

    it('keeps where each picture is in the note', () => {
        const text = '前言\n![一](a.jpg)';
        expect(noteImages(text)[0].from).toBe(text.indexOf('!['));
    });
});
