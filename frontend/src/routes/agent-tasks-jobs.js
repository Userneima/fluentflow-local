// Which task a row is and where it came from, and the one list the records
// page shows: rows from the shared task list merged with the upload or task
// this window is sending right now. Used by the page, its card and its actions.
import {sortJobsForHistoryView} from '../app/shared.jsx';
import {TASK_STATE_QUEUED, TASK_STATE_RUNNING, TASK_STATE_UPLOADING} from '../lib/taskState.js';

export const taskIdForJob = (job) => String(job?.task_id || job?.result?.task_id || '').trim();

export const isLocalJob = (job) => String(job?.client_id || '').startsWith('local-') || job?.metadata?.stt_provider === 'local';

export const mediaSourceForJob = (job) => {
    const sourceType = String(job?.source_type || job?.result?.source || '').toLowerCase();
    const filename = String(job?.source_filename || job?.result?.filename || '').toLowerCase();
    if (sourceType === 'video_link') return 'video_link';
    if (sourceType === 'transcript_file') return 'transcript_file';
    if (sourceType === 'audio_file' || /\.(mp3|wav|flac|aac|ogg|m4a|wma|opus)$/i.test(filename)) return 'media_file';
    if (sourceType === 'video_file' || sourceType === 'queue_upload' || /\.(mp4|mov|avi|mkv|webm|m4v)$/i.test(filename)) return 'media_file';
    return '';
};

// The link a record was made from. A finished download is stored as `video`
// or `transcript_file`, no longer `video_link`; the link stays in the
// metadata (2026-12-04 review, B5).
export const linkUrlOf = (job) => {
    const metadata = job?.metadata || {};
    const videoSource = metadata.video_source || {};
    return String(
        metadata.video_source_url || metadata.video_source_input_preview
        || videoSource.source_url || videoSource.url || videoSource.webpage_url || '',
    ).trim();
};

// The address to open the original video or 图文 at, from the link a record
// was made from. The input preview can be a whole share text ("6.43 复制打开抖音，
// 看看…… https://v.douyin.com/…"), so only its first web address is taken.
export const openableLinkOf = (job) => linkUrlOf(job).match(/https?:\/\/[^\s<>"'，。]+/i)?.[0] || '';

// A failed or cancelled link that never got its video down, and kept no
// transcript, note or media: deleting it loses nothing, so the card's 删除
// does not ask first. A link whose download finished is stored as a video
// (source_type is no longer video_link) and the task holds its only copy; an
// uploaded file is kept by the task too; both still ask (push review 2026-12-11).
export const keepsNothing = (job) => {
    const status = String(job?.task_state || job?.status || '').toLowerCase();
    if (status !== 'failed' && status !== 'cancelled') return false;
    if (mediaSourceForJob(job) !== 'video_link') return false;
    const result = job?.result || {};
    const videoSource = job?.metadata?.video_source || {};
    return !result.source_file_available && !videoSource.file_path && !videoSource.downloaded_at
        && !Number(result.summary_chars) && !String(result.summary_markdown || '').trim()
        && !Number(result.transcript_chars) && !String(result.transcript_text || '').trim()
        && !Object.keys(result.artifacts || {}).length;
};

// Where a record came from, as one choice a filter can name: the platform of a
// link, or the kind of file on this machine. The card's source label and the
// records page's source filter both read this, so they cannot disagree.
export const sourceKindOf = (job) => {
    const result = job?.result || {};
    const sourceType = String(job?.source_type || result.source || '').toLowerCase();
    const url = linkUrlOf(job).toLowerCase();
    if (url || sourceType === 'video_link') {
        if (url.includes('douyin.')) return 'douyin';
        if (url.includes('bilibili.com') || url.includes('b23.tv')) return 'bilibili';
        if (url.includes('youtube.com') || url.includes('youtu.be')) return 'youtube';
        return 'link';
    }
    if (sourceType === 'transcript_file') return 'subtitle';
    if (sourceType === 'queue_upload' || sourceType === 'video_file') return 'video_file';
    if (sourceType === 'audio_file') return 'audio_file';
    const filename = String(job?.source_filename || result.filename || '').toLowerCase();
    if (/\.(mp4|mov|avi|mkv|webm|m4v)$/i.test(filename)) return 'video_file';
    if (/\.(mp3|wav|m4a|aac|flac|ogg|opus)$/i.test(filename)) return 'audio_file';
    if (/\.(srt|vtt|txt|md)$/i.test(filename)) return 'subtitle';
    return 'local_file';
};

export const jobsFromCurrentJob = (currentJob) => {
    if (!currentJob) return [];
    if (currentJob.queueUpload) {
        const items = Array.isArray(currentJob.queueItems) ? currentJob.queueItems : [];
        return items.map((item, index) => {
            const taskId = item.taskId || item.task_id || item.provisionalId || `queue-upload-${index + 1}`;
            const fileName = item.fileName || item.filename || taskId;
            const hasBackendTask = !!(item.taskId || item.task_id);
            const taskState = item.taskState || item.status || (hasBackendTask ? TASK_STATE_QUEUED : TASK_STATE_UPLOADING);
            return {
                task_id: taskId,
                status: taskState,
                task_state: taskState,
                stage: item.stage || (hasBackendTask ? 'queued' : currentJob.stage || 'upload'),
                progress: item.progress ?? (hasBackendTask ? 0 : currentJob.progress ?? 2),
                source_type: item.sourceType || item.source_type || currentJob.sourceType || null,
                source_filename: fileName,
                source_file_size_mb: item.fileSizeMb ?? item.source_file_size_mb ?? null,
                created_at: currentJob.startedAt ? new Date(currentJob.startedAt).toISOString() : new Date().toISOString(),
                metadata: {
                    display_title: fileName,
                    queue_position: item.queuePosition || item.queue_position || index + 1,
                    queue_total: item.queueTotal || item.queue_total || currentJob.queueTotal || items.length,
                    queue_provisional: !hasBackendTask,
                    stt_provider: currentJob.sttProvider || null,
                },
            };
        });
    }
    if (!currentJob.taskId) return [];
    return [{
        task_id: currentJob.taskId,
        status: currentJob.taskState || (currentJob.stage === 'done' ? 'completed' : TASK_STATE_RUNNING),
        task_state: currentJob.taskState || (currentJob.stage === 'done' ? 'completed' : TASK_STATE_RUNNING),
        stage: currentJob.stage || 'queued',
        progress: currentJob.progress ?? 0,
        source_type: currentJob.sourceType || null,
        source_filename: currentJob.fileName || currentJob.taskId,
        source_file_size_mb: currentJob.fileSizeMb || null,
        created_at: currentJob.startedAt ? new Date(currentJob.startedAt).toISOString() : new Date().toISOString(),
        metadata: {
            display_title: currentJob.fileName || currentJob.taskId,
            stt_provider: currentJob.sttProvider || null,
            video_source_progress: currentJob.videoSourceProgress || null,
        },
    }];
};

export const mergeJobs = (...groups) => {
    const byId = new Map();
    groups.flat().forEach((job) => {
        const taskId = taskIdForJob(job);
        if (!taskId) return;
        const existing = byId.get(taskId);
        const nextTs = Date.parse(job?.updated_at || job?.created_at || '') || 0;
        const existingTs = Date.parse(existing?.updated_at || existing?.created_at || '') || 0;
        if (!existing || nextTs >= existingTs) byId.set(taskId, job);
    });
    return sortJobsForHistoryView(Array.from(byId.values()));
};
