import {describe, expect, it} from 'vitest';
import {isDownloadProgressUnmeasured, isProgressUnmeasured, jobProgressLabel} from './format.js';

describe('download progress', () => {
    const t = (key) => ({'dash.progressUnknown': '处理中'}[key] || key);

    it('has no number when neither a percent nor a total size was reported', () => {
        const job = {stage: 'downloading', progress: 10, metadata: {progress_message_stage: 'downloading', video_source_progress: {message: '正在下载视频', loaded_bytes: 5_000_000}}};
        expect(isDownloadProgressUnmeasured(job)).toBe(true);
        expect(isProgressUnmeasured(job)).toBe(true);
        expect(jobProgressLabel(job, t)).toBe('处理中');
    });

    it('keeps the number when the service sent a percent or a total size', () => {
        expect(isDownloadProgressUnmeasured({stage: 'downloading', metadata: {video_source_progress: {percent: 40}}})).toBe(false);
        expect(isDownloadProgressUnmeasured({stage: 'downloading', metadata: {video_source_progress: {loaded_bytes: 10, total_bytes: 100}}})).toBe(false);
        expect(isDownloadProgressUnmeasured({stage: 'downloading', video_source_progress: {percent: 0}})).toBe(false);
    });

    it('trusts the job number when no download report came with it', () => {
        expect(isDownloadProgressUnmeasured({stage: 'downloading', progress: 35})).toBe(false);
    });

    it('only concerns the download stage', () => {
        expect(isDownloadProgressUnmeasured({stage: 'resolving', metadata: {}})).toBe(false);
        expect(isDownloadProgressUnmeasured({stage: 'summary', metadata: {}})).toBe(false);
    });
});
