// @vitest-environment jsdom
import {afterEach, expect, it} from 'vitest';
import {playbackPositionKey, readPlaybackPosition} from './playbackPosition.js';

const key = playbackPositionKey('demo');
afterEach(() => localStorage.removeItem(key));

it('uses the editor storage key and skips invalid, start and end positions', () => {
    expect(key).toBe('fluentflow_playback_position_demo');
    localStorage.setItem(key, '{');
    expect(readPlaybackPosition(key)).toBe(0);
    for (const time of [1, 99, 100, 'oops']) {
        localStorage.setItem(key, JSON.stringify({time, duration: 100}));
        expect(readPlaybackPosition(key)).toBe(0);
    }
    localStorage.setItem(key, JSON.stringify({time: 60, duration: 100}));
    expect(readPlaybackPosition(key)).toBe(60);
    expect(readPlaybackPosition(key, 50)).toBe(0);
});
