import {isBackendUnreachableError} from './backendHealth.js';

// Only real media/subtitle/document extensions are removed. Recordings are often
// named "5.投资人视角下的AI浪潮", and treating whatever follows the last dot as an
// extension cut such titles down to "5". Keep in step with KNOWN_SUFFIXES in
// backend/core/title_display.py.
const KNOWN_SUFFIX_RE = /\.(?:mp4|mov|m4v|mkv|webm|avi|flv|wmv|mpg|mpeg|ts|mp3|wav|flac|aac|ogg|m4a|wma|opus|aiff|aif|srt|vtt|ass|txt|md|docx|pdf)$/i;
export const fileNameStem = (name) => String(name || "").replace(KNOWN_SUFFIX_RE, "") || "";
export const stripGeneratedFilenamePrefix = (name) => String(name || '').replace(/^(?:[0-9]{10,24}|BV[a-zA-Z0-9]{8,})[-_]+/, '');
export const displayTitleForUser = (value, fallback='') => {
    const clean = stripGeneratedFilenamePrefix(fileNameStem(value)).trim();
    if (clean) return clean;
    return stripGeneratedFilenamePrefix(fileNameStem(fallback)).trim();
};

export const fmtTime = (sec) => { const m=Math.floor(sec/60); const s=Math.floor(sec%60); return `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`; };
export const autoSizeTextarea = (node) => {
    if (!node) return;
    node.style.height = 'auto';
    node.style.height = `${node.scrollHeight}px`;
};
export const composeTranscriptText = (segments, fallback='') => (
    Array.isArray(segments) && segments.length > 0
        ? segments.map((seg) => (seg?.text || '').trim()).filter(Boolean).join('\n')
        : (fallback || '')
);
// A sentence emptied by an edit stays in the list: the service keeps it, and
// each sentence is edited and saved by its position, so dropping it would
// shift every later sentence onto its neighbour's position.
export const normalizeTranscriptSegments = (value) => (
    Array.isArray(value)
        ? value
            .filter((seg) => seg && typeof seg === 'object')
            .map((seg) => ({...seg, text: String(seg.text || '')}))
        : []
);
export const normalizeDisplaySegments = (value) => (
    Array.isArray(value)
        ? value
            .filter((seg) => seg && typeof seg === 'object' && (String(seg.text || '').trim() || String(seg.text_zh || seg.zh || '').trim()))
            .map((seg) => ({
                ...seg,
                text: String(seg.text || seg.text_en || ''),
                ...(String(seg.text_zh || seg.zh || '').trim() ? {text_zh: String(seg.text_zh || seg.zh || '')} : {}),
            }))
        : []
);
export const pickTranscriptSegments = (source={}) => {
    for (const key of ['raw_segments', 'segments', 'cleaned_segments']) {
        const segments = normalizeTranscriptSegments(source?.[key]);
        if (segments.some((seg) => seg.text.trim())) return segments;
    }
    return [];
};
// The baseline for edit records is the same pick: the raw segments when the
// result still has them, else whatever segments it carries.
export const pickTranscriptBaselineSegments = pickTranscriptSegments;
export const pickDisplayTranscriptSegments = (source={}, rawSegments=[]) => {
    for (const key of ['display_segments', 'bilingual_segments']) {
        const segments = normalizeDisplaySegments(source?.[key]);
        if (segments.length > 0) return segments;
    }
    const translated = normalizeDisplaySegments(source?.translated_segments_zh);
    const raw = Array.isArray(rawSegments) && rawSegments.length > 0 ? rawSegments : pickTranscriptSegments(source);
    if (raw.length > 0 && translated.length > 0) {
        return raw.map((segment, index) => {
            const textZh = String(translated[index]?.text_zh || translated[index]?.text || '').trim();
            return textZh ? {...segment, text_zh: textZh} : {...segment};
        }).filter((segment) => String(segment.text || '').trim() || String(segment.text_zh || '').trim());
    }
    return normalizeDisplaySegments(raw);
};
export const buildTranscriptEditRecords = (beforeSegments=[], afterSegments=[], source={}) => {
    if (!Array.isArray(beforeSegments) || !Array.isArray(afterSegments) || beforeSegments.length === 0) return source?.transcript_edit_records || [];
    const now = new Date().toISOString();
    const limit = Math.max(beforeSegments.length, afterSegments.length);
    const records = [];
    for (let i = 0; i < limit; i += 1) {
        const before = beforeSegments[i] || {};
        const after = afterSegments[i] || {};
        const beforeText = String(before.text || '').trim();
        const afterText = String(after.text || '').trim();
        if (!beforeText && !afterText) continue;
        if (beforeText === afterText) continue;
        records.push({
            index: i,
            start: Number(before.start ?? after.start ?? 0) || 0,
            end: Number(before.end ?? after.end ?? before.start ?? after.start ?? 0) || 0,
            before: beforeText,
            after: afterText,
            previous_before: String(beforeSegments[i - 1]?.text || '').trim(),
            next_before: String(beforeSegments[i + 1]?.text || '').trim(),
            previous_after: String(afterSegments[i - 1]?.text || '').trim(),
            next_after: String(afterSegments[i + 1]?.text || '').trim(),
            created_at: now,
        });
    }
    return records;
};
export const fmtElapsed = (sec) => {
    const n = Math.max(0, Number(sec) || 0);
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const s = Math.floor(n % 60);
    return h > 0
        ? `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`
        : `${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
};
// How long something lasts or took: a recording, a cut, a transcription. One
// wording on every page (owner's walkthrough, 2026-10-22, found "12min43s",
// "11m 24s", "3:34:38" and "02m28s" side by side). Clock form (fmtElapsed) is
// for positions in a recording, not for lengths. Seconds stop mattering past
// an hour. `tenths` keeps one decimal under ten seconds, where "0 秒" would
// hide a short cut.
export const fmtDuration = (sec, lang = 'zh', {tenths = false} = {}) => {
    const raw = Math.max(0, Number(sec) || 0);
    if (tenths && raw < 10) return lang === 'zh' ? `${raw.toFixed(1)} 秒` : `${raw.toFixed(1)}s`;
    const n = Math.round(raw);
    const h = Math.floor(n / 3600);
    const m = Math.floor((n % 3600) / 60);
    const s = n % 60;
    const zh = lang === 'zh';
    if (h > 0) {
        if (!m) return zh ? `${h} 小时` : `${h}h`;
        return zh ? `${h} 小时 ${m} 分` : `${h}h ${m}m`;
    }
    if (m > 0) {
        if (!s) return zh ? `${m} 分钟` : `${m}m`;
        return zh ? `${m} 分 ${s} 秒` : `${m}m ${s}s`;
    }
    return zh ? `${s} 秒` : `${s}s`;
};
// The first sentences of a reason from the service, for a status line on the
// page: what went wrong and what to do, never a paragraph (docs/06-界面规矩.md).
const SENTENCE_RE = /[^。！？!?]+(?:[。！？!?]+|$)/g;
export const shortReason = (text, count = 2) => (String(text || '').match(SENTENCE_RE) || [])
    .map((part) => part.trim()).filter(Boolean).slice(0, count).join(' ').replace(/(?<=[。！？]) (?=\S)/g, '');

// How long a note is: "1734 字". One wording on every page (the task page
// wrote "1,734 字" while the records page wrote "1734 字").
export const fmtCharCount = (chars, lang = 'zh') => {
    const n = Math.max(0, Math.round(Number(chars) || 0));
    return lang === 'zh' ? `${n} 字` : `${n} chars`;
};
// Model tokens: whole numbers up to ten thousand, then 万 (zh) or K/M (en).
export const fmtTokens = (tokens, lang = 'zh') => {
    const n = Math.max(0, Math.round(Number(tokens) || 0));
    if (lang === 'zh') {
        if (n < 10000) return `${n} token`;
        return `${(n / 10000).toFixed(n < 1000000 ? 1 : 0)} 万 token`;
    }
    if (n < 10000) return `${n} tokens`;
    return n < 1000000 ? `${(n / 1000).toFixed(1)}K tokens` : `${(n / 1000000).toFixed(1)}M tokens`;
};
// Money spent on a model, in the currency the provider bills (DeepSeek's
// Chinese platform in yuan, Anthropic in dollars). Calls are often fractions
// of a cent, so small amounts keep two significant figures.
const CURRENCY_SIGNS = {CNY: '¥', USD: '$'};
export const fmtMoney = (amount, currency = 'USD') => {
    const n = Number(amount);
    const sign = CURRENCY_SIGNS[currency] || `${currency} `;
    if (!Number.isFinite(n) || n < 0) return '-';
    if (n === 0) return `${sign}0`;
    if (n >= 0.1) return `${sign}${n.toFixed(2)}`;
    if (n >= 0.01) return `${sign}${n.toFixed(3)}`;
    if (n < 0.0001) return `< ${sign}0.0001`;
    return `${sign}${Number(n.toPrecision(2))}`;
};
// Several currencies side by side, yuan first: "¥0.021 + $0.40".
export const fmtCosts = (costs) => Object.entries(costs || {})
    .sort(([a], [b]) => (a === 'CNY' ? -1 : b === 'CNY' ? 1 : a.localeCompare(b)))
    .map(([currency, amount]) => fmtMoney(amount, currency))
    .join(' + ');
export const fmtFileSize = (mb) => {
    const n = Number(mb);
    if(!Number.isFinite(n) || n <= 0) return '-';
    if(n >= 1024) return `${(n/1024).toFixed(n >= 10240 ? 0 : 1)} GB`;
    return `${n.toFixed(n >= 10 ? 1 : 2)} MB`;
};
export const totalFileSizeMb = (files=[]) => (
    Math.round(Array.from(files || []).reduce((sum, file) => sum + (Number(file?.size) || 0), 0) / 1024 / 1024 * 1000) / 1000
);
export const fmtBytes = (bytes) => {
    const n = Number(bytes);
    if(!Number.isFinite(n) || n <= 0) return '';
    return fmtFileSize(n / 1024 / 1024);
};
// What a failure means is decided by the service
// (backend/core/local_error_diagnostics.py), which sends its diagnosis with the
// failure: a job's `error_diagnosis`, a result's `summary_error_diagnosis`, an
// error response's `diagnosis` (kept on the thrown error by `apiError`). The
// page only picks the language. It judges a failure itself only when the
// service did not answer at all or sent no diagnosis.
//
// `settingsTarget`: where in Settings the fix is ('/settings#<row id>').
// `pictureNote`: the page offers 「照画面写笔记」, a retry that writes the note
// from the on-screen text and picture of a video no one speaks in.
const pickDiagnosis = (diagnosis, lang, raw) => {
    const words = lang === 'zh' ? diagnosis : (diagnosis.en || diagnosis);
    return {
        code: diagnosis.code || 'unknown_error',
        severity: diagnosis.severity || 'error',
        title: words.title || '',
        detail: words.detail || raw,
        nextAction: words.next_action || '',
        retryable: diagnosis.retryable !== false,
        settingsTarget: diagnosis.settings_target || '',
        pictureNote: diagnosis.picture_note === true,
        raw,
    };
};
const LOCAL_DIAGNOSES = {
    backend_unreachable: {
        retryable: true,
        zh: ['本机服务没有响应', '本机服务没有响应，请重新打开 FluentFlow Local；任务和记录都还在。', '重新打开 FluentFlow Local 后再试一次。'],
        en: ['The local service is not responding', 'The local service is not responding. Reopen FluentFlow Local; your tasks and records are still there.', 'Reopen FluentFlow Local and try again.'],
    },
    no_reason: {
        retryable: true,
        zh: ['任务处理失败', '处理失败，但没有返回具体原因。请重试一次。', '重新提交任务；如果连续失败，请把任务详情发给维护者排查。'],
        en: ['Task failed', 'The task failed without a specific reason. Try again.', 'Submit again; if it keeps failing, send the task detail to the maintainer.'],
    },
    unknown_error: {
        retryable: true,
        zh: ['任务处理失败', null, '重试一次；如果连续失败，请把任务详情发给维护者排查。'],
        en: ['Task failed', null, 'Retry once; if it keeps failing, send the task detail to the maintainer.'],
    },
};
const localDiagnosis = (raw, lang) => {
    const key = !raw ? 'no_reason' : (isBackendUnreachableError({message: raw}) ? 'backend_unreachable' : 'unknown_error');
    const {retryable, ...words} = LOCAL_DIAGNOSES[key];
    const [title, detail, next_action] = words[lang === 'zh' ? 'zh' : 'en'];
    const diagnosis = {code: key === 'no_reason' ? 'unknown_error' : key, retryable, title, detail: detail || raw, next_action};
    return pickDiagnosis({...diagnosis, en: diagnosis}, lang, raw);
};

export const diagnoseTaskError = (message, lang='zh', diagnosis=null) => {
    const raw = String(message || '').trim();
    return diagnosis && typeof diagnosis === 'object' ? pickDiagnosis(diagnosis, lang, raw) : localDiagnosis(raw, lang);
};

// A failed request in the person's words: `error` is what the request threw
// (its `diagnosis` came from the service) or a message; `fallback` stands in
// for an error with no message.
export const friendlyTaskError = (error, lang='zh', fallback='') => {
    const message = typeof error === 'string' ? error : (error?.message || fallback || String(error || ''));
    return diagnoseTaskError(message, lang, typeof error === 'object' ? error?.diagnosis : null).detail;
};

const PROVIDER_NAMES = {
    deepseek: {zh: 'DeepSeek', en: 'DeepSeek'},
    openai: {zh: 'OpenAI', en: 'OpenAI'},
    qwen: {zh: '通义千问（阿里云百炼）', en: 'Qwen (Alibaba Cloud Bailian)'},
    dashscope: {zh: '通义千问（阿里云百炼）', en: 'Qwen (Alibaba Cloud Bailian)'},
    kimi: {zh: 'Kimi（月之暗面）', en: 'Kimi (Moonshot AI)'},
    moonshot: {zh: 'Kimi（月之暗面）', en: 'Kimi (Moonshot AI)'},
    mimo: {zh: '小米 MiMo', en: 'Xiaomi MiMo'},
    anthropic: {zh: 'Anthropic', en: 'Anthropic'},
    claude: {zh: 'Anthropic', en: 'Anthropic'},
};
const normalizeProviderKey = (value) => {
    const key = String(value || '').trim().toLowerCase();
    return PROVIDER_NAMES[key] ? key : '';
};
export const providerDisplayName = (provider, lang='zh') => {
    const key = normalizeProviderKey(provider);
    if (!key) return lang === 'zh' ? 'AI 服务' : 'the AI service';
    return lang === 'zh' ? PROVIDER_NAMES[key].zh : PROVIDER_NAMES[key].en;
};

export const noteGenerationDiagnosis = (result={}, lang='zh') => {
    const summary = String(result?.summary_markdown || '').trim();
    const status = String(result?.summary_status || '').trim().toLowerCase();
    const stage = String(result?.stage || '').trim().toLowerCase();
    const rawError = String(result?.summary_error || result?.error_reason || '').trim();
    const hasTranscript = !!String(result?.transcript_text || result?.transcript_text_preview || '').trim()
        || (Array.isArray(result?.raw_segments) && result.raw_segments.length > 0)
        || (Array.isArray(result?.display_segments) && result.display_segments.length > 0);
    const zh = lang === 'zh';
    const base = {
        status: 'pending',
        code: 'note_pending',
        severity: 'info',
        title: zh ? '笔记还在生成' : 'Note is still generating',
        detail: zh ? '转录已进入摘要阶段，等待 AI 返回笔记。' : 'The transcript has entered the summary stage and is waiting for the AI note.',
        nextAction: zh ? '稍等片刻；如果长时间没有变化，再刷新任务状态。' : 'Wait a moment; refresh the task status if it does not change.',
        canRegenerate: false,
    };

    if(summary) {
        return {
            ...base,
            status: 'completed',
            code: 'note_completed',
            severity: 'success',
            title: zh ? '笔记已生成' : 'Note generated',
            detail: zh ? '当前结果包含可用的 AI 笔记。' : 'This result contains an AI-generated note.',
            nextAction: '',
            canRegenerate: true,
        };
    }
    if(!hasTranscript) {
        return {
            ...base,
            status: 'unavailable',
            code: 'transcript_missing',
            severity: 'warning',
            title: zh ? '还没有可用于生成笔记的转录' : 'No transcript available for note generation',
            detail: zh ? '需要先完成转录，AI 才能生成笔记。' : 'Transcription must finish before the AI can generate a note.',
            nextAction: zh ? '先等待或重新提交转录任务。' : 'Wait for transcription or submit the task again.',
        };
    }
    if(result?.summary_skipped_reason === 'no_model_key') {
        return {
            ...base,
            status: 'skipped',
            code: 'no_model_key',
            severity: 'neutral',
            title: zh ? '还没有填写模型 Key，这次只出了转录稿' : 'No model key yet, so this is a transcript without a note',
            detail: zh ? '转录和字幕都已保留。' : 'The transcript and subtitles are kept.',
            nextAction: zh ? '在「设置」里填好 Key 后点「写笔记」，或者把笔记交给你的 agent 来写。' : 'Add a key in Settings and click Write the note, or have your agent write the note.',
            canRegenerate: true,
        };
    }
    if(result?.summary_skipped || status === 'skipped') {
        return {
            ...base,
            status: 'skipped',
            code: 'transcript_only_mode',
            severity: 'neutral',
            title: zh ? '本次开启了仅转录模式' : 'Transcript-only mode was used',
            detail: zh ? '系统按设置跳过了 AI 笔记，转录和字幕已保留。' : 'The system skipped AI note generation by setting; transcript and subtitles are preserved.',
            nextAction: zh ? '需要笔记时，打开结果点「写笔记」。' : 'Open the result and click Write the note when you need one.',
            canRegenerate: true,
        };
    }
    if(status === 'failed' || rawError) {
        const diag = diagnoseTaskError(rawError, lang, result?.summary_error_diagnosis);
        const code = diag.code === 'unknown_error' ? 'ai_note_failed' : diag.code;
        const title = diag.code === 'unknown_error' ? (zh ? 'AI 笔记生成失败' : 'AI note generation failed') : diag.title;
        const nextAction = diag.code === 'unknown_error'
            ? (zh ? '打开结果后点「写笔记」；如果仍失败，在设置页换一个写笔记的模型，或交给你的 agent 写。' : 'Open the result and click Write the note; if it still fails, pick another note model in Settings or hand it to your agent.')
            : diag.nextAction;
        return {
            ...base,
            status: 'failed',
            code,
            severity: 'error',
            title,
            detail: diag.detail,
            nextAction,
            canRegenerate: true,
        };
    }
    if(status === 'pending' || stage === 'summary') return base;
    return {
        ...base,
        code: 'note_missing_unknown',
        severity: 'warning',
        title: zh ? '暂时没有可见笔记' : 'No visible note yet',
        detail: zh ? '转录已存在，但结果里没有记录明确的笔记状态。' : 'A transcript exists, but the result does not record a clear note status.',
        nextAction: zh ? '打开结果点「写笔记」；如果失败，再查看任务详情。' : 'Open the result and click Write the note; check task details if it fails.',
        canRegenerate: true,
    };
};

export const sttStatusLabel = (status, t) => {
    const key = {
        starting: 'dash.sttStarting',
        downloading_model: 'dash.sttDownloadingModel',
        loading_model: 'dash.sttLoadingModel',
        chunking_audio: 'dash.sttChunking',
        preparing_audio: 'dash.sttPreparingAudio',
        waiting_first_segment: 'dash.sttWaitingFirst',
        transcribing_chunks: 'dash.sttChunks',
        transcribing_segments: 'dash.sttSegments',
    }[status || ''];
    return key ? t(key) : t('dash.waitingSegment');
};
export const sttProgressFraction = (job) => Math.max(0, Math.min(1, Number(job?.sttProgress) || 0));
export const isSttProgressUnmeasured = (job) => (
    job?.stage === 'stt'
    && sttProgressFraction(job) <= 0
    && job?.sttStatus !== 'transcribing_segments'
);
// Whether the link download's report in metadata belongs to the stage the task
// is at. Metadata keeps what every stage wrote, so the download's last line
// ("正在保存视频信息") stays there for the rest of the task; read without this,
// it was shown through transcription and correction (2026-11-21).
const downloadReportIsCurrent = (job) => {
    const stage = String(job?.stage || '');
    return Boolean(stage) && job?.metadata?.progress_message_stage === stage;
};
// The download report a link task carries, wherever this job shape keeps it,
// while the stage that wrote it lasts.
export const videoSourceProgressOf = (job) => {
    if (job?.metadata?.video_source_progress) {
        return downloadReportIsCurrent(job) ? job.metadata.video_source_progress : null;
    }
    return job?.video_source_progress || job?.videoSourceProgress || null;
};
// The live progress line of a link task ("正在下载视频…"), only while the stage
// that wrote it lasts: the service sends it as the job's own progress_message
// then; a copy inside metadata counts only when it names the current stage.
// It is never the note's status.
export const progressMessageOf = (job) => {
    const top = typeof job?.progress_message === 'string' ? job.progress_message.trim() : '';
    if (top) return top;
    if (!downloadReportIsCurrent(job)) return '';
    return typeof job?.metadata?.progress_message === 'string' ? job.metadata.progress_message.trim() : '';
};
// A download's pace: 「3.20 MB/s」, '' when it was not reported (never 0).
export const fmtByteRate = (bytesPerSecond) => {
    const size = fmtBytes(bytesPerSecond);
    return size ? `${size}/s` : '';
};
// How far a link download has got: 「40.0 MB / 100.0 MB · 3.20 MB/s · 剩余约
// 1 分 20 秒」. Pace and time left only when the downloader reported them:
// none is said as nothing, never as 0, so slow and stalled stay apart.
export const fmtDownloadProgress = (report, lang = 'zh') => {
    if (!report || typeof report !== 'object') return '';
    const loaded = report.loaded_bytes ? fmtBytes(report.loaded_bytes) : '';
    const total = report.total_bytes ? fmtBytes(report.total_bytes) : '';
    const parts = [loaded && total ? `${loaded} / ${total}` : loaded];
    if (Number(report.speed_bps) > 0) parts.push(fmtByteRate(report.speed_bps));
    if (Number(report.eta_seconds) > 0) {
        parts.push(lang === 'zh' ? `剩余约 ${fmtDuration(report.eta_seconds, lang)}` : `about ${fmtDuration(report.eta_seconds, lang)} left`);
    }
    return parts.filter(Boolean).join(' · ');
};
// A link download whose size the platform did not say (yt-dlp, a stream without
// a length) has no percentage. The job's own number then stays at the stage's
// starting value, 10%, until the download ends, which reads as a hung task. Only
// a reported percent or a known total makes the number mean something. With no
// report at all there is nothing to judge by, and the job's number stands.
export const isDownloadProgressUnmeasured = (job) => {
    if (String(job?.stage || '') !== 'downloading') return false;
    const report = videoSourceProgressOf(job);
    if (!report || typeof report !== 'object') return false;
    if (report.percent !== null && report.percent !== undefined && report.percent !== '' && Number.isFinite(Number(report.percent))) return false;
    return !(Number(report.total_bytes) > 0);
};
// Removing the breath gaps reports its render as a share of the media it has
// written (metadata.prepare_fraction). Its analysis, and services from before
// that report, have no share to give: the job's number then stays where the
// stage started, and no number is the honest answer.
export const isPrepareProgressUnmeasured = (job) => (
    job?.stage === 'prepare_media' && !Number.isFinite(Number(job?.metadata?.prepare_fraction ?? NaN))
);
export const isProgressUnmeasured = (job) => (
    isPrepareProgressUnmeasured(job) || isSttProgressUnmeasured(job) || isDownloadProgressUnmeasured(job)
);
export const jobProgressLabel = (job, t) => isProgressUnmeasured(job)
    ? t('dash.progressUnknown')
    : `${Math.round(Math.max(0, Math.min(100, Number(job?.progress) || 0)))}%`;

export const timeAgo = (ts, t) => {
    const d = Date.now()-ts, m=Math.floor(d/60000), h=Math.floor(d/3600000), dy=Math.floor(d/86400000);
    if(m<1) return t('dash.justNow');
    if(m<60) return `${m} ${t('dash.mAgo')}`;
    if(h<24) return `${h} ${t('dash.hAgo')}`;
    return `${dy} ${t('dash.dAgo')}`;
};
