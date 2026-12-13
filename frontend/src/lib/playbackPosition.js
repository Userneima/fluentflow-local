// The list and player must agree on which saved times can be resumed.
export const playbackPositionKey = (taskId) => `fluentflow_playback_position_${taskId}`;

export function readPlaybackPosition(key, mediaDuration = 0, fallbackDuration = 0) {
    try {
        const saved = JSON.parse(localStorage.getItem(key) || '{}');
        const time = Number(saved?.time);
        const duration = Number(mediaDuration) || Number(saved?.duration) || Number(fallbackDuration) || 0;
        return Number.isFinite(time) && time > 1 && (!duration || time < duration - 1) ? time : 0;
    } catch (_) {
        return 0;
    }
}
