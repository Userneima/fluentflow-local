import { displayTitleForUser } from './format.js';
import {
    normalizeJobPayload,
    normalizeResultPayload,
    noteStatusOf,
} from './resultSchema.js';
import {
    cutItemsToJudge,
    normalizeTaskState,
    TASK_STATE_UPLOADING,
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED,
    TASK_STATE_QUEUED,
    TASK_STATE_RUNNING,
    TASK_STATE_CANCELLED,
    TASK_STATE_CACHED_ONLY,
} from './taskState.js';

export const accountJobsCacheKey = (accountId) => `fluentflow_account_jobs_cache_${accountId || 'local'}`;

const compactTextForCache = (value, maxChars=240) => (
    value ? String(value).slice(0, maxChars) : ''
);

const asObject = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : {});

export const taskSnapshotForJob = (job={}) => asObject(job?.task_snapshot);

export const currentStepFromTaskSnapshot = (snapshot={}) => {
    const steps = Array.isArray(snapshot.steps) ? snapshot.steps : [];
    const currentStepId = String(snapshot.current_step || '').trim();
    return steps.find((step) => String(step?.id || '').trim() === currentStepId)
        || steps.find((step) => ['failed', 'cancelled', 'running'].includes(String(step?.status || '').trim()))
        || null;
};

const snapshotCurrentStage = (snapshot={}) => {
    const step = String(snapshot.current_step || '').trim();
    const map = {
        source_fetch: 'downloading',
        subtitle_parse: 'transcript_parse',
        audio_prepare: 'audio',
        transcription: 'stt',
        subtitle_prepare: 'transcript_ready',
        note_generation: 'summary',
        result_save: 'done',
        feishu_export: 'export',
    };
    return map[step] || '';
};

// The cut as a list row has it (backend job_store._debreath_summary): its
// counts, not the survey's thousands of ranges. A task's own read carries the
// report and its answers instead of the count, which is worked out from them
// before they go; none wait once the user closed the judge's reminders
// (cut_standing.released, on GET /jobs/{id}).
const compactCutForCache = (debreath, cutStanding) => {
    if (!debreath || typeof debreath !== 'object') return debreath;
    const survey = asObject(debreath.survey);
    const toJudge = survey.to_judge !== undefined ? survey.to_judge
        : (cutStanding?.released ? 0 : cutItemsToJudge({debreath}));
    return {
        ...debreath,
        survey: debreath.survey ? {
            has_report: Boolean(survey.has_report || survey.report),
            to_judge: toJudge,
            rerendering: survey.rerendering,
        } : debreath.survey,
    };
};

// The browser keeps a copy of the list, not of each task: a task the editor
// read whole carries megabytes of segments (5.5 MB for one long recording,
// 2026-11-26), past what the browser stores, and a write that fails leaves
// the copy at an old version. Every *segments field goes, whatever its
// prefix (raw_, display_, stt_raw_, source_*); the editor reads them again.
const minimizeJobForCache = (job) => {
    if (!job || typeof job !== 'object') return null;
    const {__cacheOnly, __marksOnly, ...persistedJob} = job;
    const result = job.result && typeof job.result === 'object' ? job.result : null;
    const withoutSegments = result ? Object.fromEntries(
        Object.entries(result).map(([key, value]) => [key, key.endsWith('segments') ? null : value]),
    ) : result;
    const visualNote = asObject(result?.visual_note);
    return {
        ...persistedJob,
        result: result ? {
            ...withoutSegments,
            debreath: compactCutForCache(result.debreath, job.cut_standing),
            visual_note: result.visual_note && typeof result.visual_note === 'object'
                ? {...visualNote, markdown: compactTextForCache(visualNote.markdown)}
                : result.visual_note,
            transcript_text_preview: result.transcript_text_preview || compactTextForCache(result.transcript_text),
            transcript_text: compactTextForCache(result.transcript_text),
            summary_markdown: compactTextForCache(result.summary_markdown),
            segments: [],
            cleaned_segments: null,
            raw_segments: null,
            translated_segments_zh: null,
            raw_transcript_text: null,
            cleaned_transcript_text: null,
        } : result,
    };
};

export const readCachedAccountJobs = (accountId) => {
    try {
        const parsed = JSON.parse(localStorage.getItem(accountJobsCacheKey(accountId)) || '{}');
        const jobs = Array.isArray(parsed?.jobs) ? parsed.jobs : [];
        return jobs.filter((job) => job && typeof job === 'object');
    } catch(_) {
        return [];
    }
};

export const writeCachedAccountJobs = (accountId, jobs) => {
    try {
        const compactJobs = (Array.isArray(jobs) ? jobs : [])
            .map(minimizeJobForCache)
            .filter(Boolean)
            .slice(0, 100);
        localStorage.setItem(accountJobsCacheKey(accountId), JSON.stringify({
            updatedAt: Date.now(),
            jobs: compactJobs,
        }));
    } catch(_) {}
};

// The user's marks on a task (置顶, 学完了) and when they last changed
// (metadata.marks_changed_at, written with them by the service). Marking
// leaves updated_at alone on purpose, so the row with the later change time
// decides them, whichever row wins otherwise: a reply read before the click
// and arriving after it must not put the old mark back. The stamp is a time,
// so it is compared as one: older rows carry it in other timezones (+08:00
// beside UTC), and text order puts those hours ahead.
const MARK_KEYS = ['pinned_at', 'studied', 'chat_use_at', 'problem_dismissed_at', 'study_skipped', 'record_name', 'marks_changed_at'];
const marksChangedAt = (job) => Date.parse(String(job?.metadata?.marks_changed_at || '')) || 0;
const withMarksOf = (job, from) => {
    const metadata = {...asObject(job.metadata)};
    const source = asObject(from.metadata);
    MARK_KEYS.forEach((key) => {
        if (key in source) metadata[key] = source[key];
        else delete metadata[key];
    });
    return {...job, metadata};
};

// A row that brings only a task's state and marks (``taskStateRow``) onto the
// list's own row, which keeps its trimmed result. The activity and the step
// snapshot go with the status: the card reads its live line from them, and a
// status of one read beside the activity of another says 已完成 and 正在写笔记
// at once. updated_at moves too; the records page's poll keeps its own cursor
// from the rows it fetched, so a row stamped here is still sent to it and
// replaces this one at the same time (``>=``).
const STATE_KEYS = ['status', 'task_state', 'stage', 'summary_status', 'updated_at', 'activity', 'task_snapshot', 'problem'];
const withStateOf = (job, from) => {
    const next = {...job, metadata: {...asObject(job.metadata), ...asObject(from.metadata)}};
    STATE_KEYS.forEach((key) => { if (key in from) next[key] = from[key]; });
    return next;
};

export const mergeCachedJobs = (...groups) => {
    const byKey = new Map();
    const order = [];
    const timestampForJob = (job) => Date.parse(job?.updated_at || job?.created_at || '') || 0;
    groups.flat().forEach((job) => {
        if (!job || typeof job !== 'object') return;
        const key = String(job.task_id || job.result?.task_id || '').trim();
        if (!key) return;
        const existing = byKey.get(key);
        if (!existing) {
            order.push(key);
            const {__marksOnly, ...row} = job;
            byKey.set(key, row);
            return;
        }
        const newer = timestampForJob(job) >= timestampForJob(existing);
        let next = existing;
        if (newer) next = job.__marksOnly ? withStateOf(existing, job) : job;
        if (marksChangedAt(job) > marksChangedAt(existing)) next = withMarksOf(next, job);
        else if (marksChangedAt(existing) > marksChangedAt(job)) next = withMarksOf(next, existing);
        if (next.__marksOnly) {
            const {__marksOnly, ...row} = next;
            next = row;
        }
        byKey.set(key, next);
    });
    return order.map((key) => byKey.get(key)).filter(Boolean);
};

// What the editor's own read of a task (GET /jobs/{id}, the whole result)
// puts into the shared list: its state and marks onto the list's row, so the
// header's 置顶 and 学完了 are right before the whole list arrives, without
// the megabytes of transcript the list and its browser copy have no use for.
// With no row yet, the list's shape of it: the result as minimizeJobForCache
// keeps it, until the whole list replaces it.
export const taskStateRow = (job) => {
    const row = minimizeJobForCache(job);
    if (!row) return row;
    // The snapshot as the list carries it (backend local_jobs._list_snapshot).
    const {artifacts: _a, actions: _b, step_statuses: _c, data_quality: _d, ...snapshot} = asObject(row.task_snapshot);
    return {...row, ...(row.task_snapshot ? {task_snapshot: snapshot} : {}), __marksOnly: true};
};

export const taskKeyForJob = (job) => String(job?.task_id || job?.result?.task_id || '').trim();

const toIdSet = (ids) => new Set(
    (Array.isArray(ids) ? ids : Array.from(ids || []))
        .map((id) => String(id || '').trim())
        .filter(Boolean),
);

// Single reconciliation path for the task list. Every source (backend /jobs,
// the account cache, and optimistic uploading/queued records) flows through
// here so that ordering, owner scoping, freshness, deletion, and locally-pinned
// cancellation behave the same everywhere instead of being re-derived per page.
// See docs/task_list_reconciliation_plan.md.
export const reconcileTaskList = ({
    fetched = [],
    cached = [],
    optimistic = [],
    tombstones = [],
    cancelled = [],
    // True when ``fetched`` is the backend's whole list (``/jobs`` returns every
    // task). A cached task missing from it was deleted, from another browser or
    // by clearing the data folder, and must not come back as a finished ghost.
    fetchedIsComplete = false,
} = {}) => {
    const dropped = toIdSet(tombstones);
    const cancelledIds = toIdSet(cancelled);
    if (fetchedIsComplete) {
        const known = toIdSet(fetched.map(taskKeyForJob));
        cached = cached.filter((job) => known.has(taskKeyForJob(job)));
    }
    // Optimistic records go first so a local record the backend has not
    // persisted yet is retained at equal freshness; mergeCachedJobs still lets a
    // fresher backend row (newer updated_at) win over a stale optimistic one.
    const merged = mergeCachedJobs(optimistic, cached, fetched);
    const alive = merged.filter((job) => !dropped.has(taskKeyForJob(job)));
    // A locally-cancelled task stays cancelled even if a slow backend poll still
    // reports it as running, until the backend catches up (bridges the gap the
    // per-page locallyCancelled set used to cover).
    const pinned = cancelledIds.size
        ? alive.map((job) => (cancelledIds.has(taskKeyForJob(job)) ? {
            ...job,
            status: TASK_STATE_CANCELLED,
            task_state: TASK_STATE_CANCELLED,
            error_reason: job.error_reason || 'user_cancelled',
        } : job))
        : alive;
    return sortJobsForHistoryView(pinned);
};

// When the user pinned this record to the top of the list (metadata.pinned_at,
// set by POST /jobs/{id}/pin), or '' when it is not pinned.
export const pinnedAtOf = (job) => String(job?.metadata?.pinned_at || '').trim();
export const isPinnedJob = (job) => Boolean(pinnedAtOf(job));

// The user's 学完了 mark (metadata.studied, set by POST /jobs/{id}/studied):
// {at, verdict, course, record_id, edits}, or null when not studied. course is
// the folder the recording came from, decided by backend/core/study_record.py.
export const studiedOf = (job) => {
    const mark = job?.metadata?.studied;
    return mark && typeof mark === 'object' && mark.at ? mark : null;
};
export const isStudiedJob = (job) => Boolean(studiedOf(job));

// A task the user only wanted read in the conversation (metadata.chat_use_at,
// set by POST /jobs/{id}/chat-use or by an agent that submitted it): the
// records page keeps it in its own group at the bottom, and its cut places are
// not counted as waiting. The reading lives in taskState.js, which the outcome
// badges use too.
export {chatUseAtOf, isChatUseJob} from './taskState.js';

// Live tasks first; then the records the user pinned, the latest pinned first;
// everything else — failed or not — by time. Ranking failures above completions
// buried today's results under month-old failures once the list stopped being
// cut at thirty. Pinned ones sit under live tasks, not above them: a task just
// submitted has to show up where the user looks for it, and it leaves the top
// as soon as it finishes (2026-11-19, the pinning proposal in docs/方案).
export const sortJobsForHistoryView = (jobs=[]) => {
    const priority = {
        [TASK_STATE_UPLOADING]: 0,
        [TASK_STATE_RUNNING]: 1,
        [TASK_STATE_QUEUED]: 2,
        [TASK_STATE_FAILED]: 3,
        [TASK_STATE_CANCELLED]: 3,
        [TASK_STATE_COMPLETED]: 3,
        [TASK_STATE_CACHED_ONLY]: 3,
    };
    return (Array.isArray(jobs) ? jobs : [])
        .slice()
        .sort((a, b) => {
            const priorityDiff = (priority[normalizeTaskState(a)] ?? 9) - (priority[normalizeTaskState(b)] ?? 9);
            if (priorityDiff !== 0) return priorityDiff;
            const pinA = pinnedAtOf(a);
            const pinB = pinnedAtOf(b);
            if (Boolean(pinA) !== Boolean(pinB)) return pinA ? -1 : 1;
            if (pinA && pinB && pinA !== pinB) return (Date.parse(pinB) || 0) - (Date.parse(pinA) || 0);
            return (Date.parse(b?.updated_at || b?.created_at || '') || 0) - (Date.parse(a?.updated_at || a?.created_at || '') || 0);
        });
};

export const hasTranscriptResult = (result={}) => {
    const normalized = normalizeResultPayload(result);
    return !!(
        String(normalized.transcript_text || '').trim()
        || String(normalized.transcript_text_preview || '').trim()
        || (Array.isArray(normalized.raw_segments) && normalized.raw_segments.length > 0)
        || (Array.isArray(normalized.display_segments) && normalized.display_segments.length > 0)
    );
};

export const historyStatusFromJob = (job={}) => {
    const normalizedJob = normalizeJobPayload(job);
    const result = normalizedJob.result || {};
    const taskState = normalizedJob.task_state || normalizeTaskState(normalizedJob);
    if (taskState === TASK_STATE_FAILED || taskState === TASK_STATE_CANCELLED) return taskState;
    if (taskState === TASK_STATE_QUEUED || taskState === TASK_STATE_RUNNING) return 'processing';
    if (hasTranscriptResult(result)) return TASK_STATE_COMPLETED;
    return taskState === TASK_STATE_COMPLETED ? TASK_STATE_COMPLETED : (normalizedJob.status || taskState || TASK_STATE_FAILED);
};

export const jobVisibleInHistory = (job={}) => !!(job?.task_id || job?.result);

export const resultDisplayTitle = (result={}, fallback={}) => {
    const normalized = normalizeResultPayload(result);
    return displayTitleForUser(
        normalized.display_title || fallback.displayTitle || normalized.raw_title || fallback.rawTitle || normalized.filename || fallback.name,
        normalized.filename || fallback.rawFilename || fallback.name,
    );
};

export const jobDisplayTitle = (job={}, lang='zh') => {
    const normalizedJob = normalizeJobPayload(job);
    const result = normalizedJob.result || {};
    const metadata = normalizedJob.metadata || {};
    const videoSource = metadata.video_source || {};
    const title = displayTitleForUser(
        metadata.display_title
            || videoSource.display_title
            || result.display_title
            || metadata.raw_title
            || videoSource.raw_title
            || videoSource.title
            || result.raw_title
            || normalizedJob.source_filename
            || result.filename,
        normalizedJob.source_filename || result.filename,
    );
    return title || (lang === 'zh' ? '未命名任务' : 'Untitled task');
};

export const resultToHistoryEntry = (sourceResult, fallback={}) => {
    const result = normalizeResultPayload(sourceResult);
    const durSec = result.audio_duration_seconds || 0;
    const hasTranscript = hasTranscriptResult(result);
    const displayTitle = resultDisplayTitle(result, fallback);
    const rawTitle = result.raw_title || fallback.rawTitle || result.filename || fallback.name || '未命名任务';
    const rawFilename = result.filename || fallback.rawFilename || fallback.name || '';
    const segments = result.raw_segments || [];
    return {
        id: fallback.id || Date.now(),
        taskId: result.task_id || fallback.taskId,
        name: displayTitle || rawTitle,
        displayTitle: displayTitle || rawTitle,
        rawTitle,
        rawFilename,
        timestamp: fallback.timestamp || Date.now(),
        durationMin: Math.round(durSec/60*10)/10,
        status: hasTranscript ? 'completed' : (fallback.status || (result.status === 'completed' ? 'completed' : (result.status || 'failed'))),
        transcriptText: result.transcript_text||result.transcript_text_preview||'',
        segments,
        displaySegments: result.display_segments || [],
        summary: result.summary_markdown||'',
        summarySkipped: !!result.summary_skipped,
        summaryStatus: noteStatusOf(result.summary_status),
        summaryError: result.summary_error||null,
        errorReason: result.error_reason||fallback.errorReason||null,
        larkUrl: result.lark_response?.url || null,
        larkError: result.lark_error||null,
        audioDurationSec: durSec,
        sttElapsedSec: result.stt_elapsed_seconds||0,
        sttRealtimeFactor: result.stt_realtime_factor||null,
        sttProvider: result.stt_provider||null,
        sttProviderLabel: result.stt_provider_label||null,
        sttModel: result.stt_model_used||result.stt_model||null,
        sttSpeed: result.stt_speed||null,
        sttLanguage: result.stt_language||null,
        detectedLanguage: result.detected_language||null,
        sourceLanguage: result.source_language||null,
        subtitleMode: result.subtitle_mode||null,
        bilingualSegments: Array.isArray(result.bilingual_segments) ? result.bilingual_segments : [],
        translatedSegmentsZh: Array.isArray(result.translated_segments_zh) ? result.translated_segments_zh : [],
        translationStatus: result.translation_status||null,
        translationError: result.translation_error||null,
        sourceFingerprint: result.source_fingerprint||null,
        originalTaskId: result.original_task_id||fallback.originalTaskId||null,
        rawTranscriptText: result.raw_transcript_text||null,
        cleanedTranscriptText: result.cleaned_transcript_text||null,
        cleanedSegments: result.cleaned_segments||null,
        rawSegments: result.raw_segments||null,
        transcriptCleanup: result.transcript_cleanup||null,
        transcriptEdited: !!result.transcript_edited,
        transcriptEditedAt: result.transcript_edited_at||null,
        editedTranscriptPath: result.edited_transcript_path||null,
        editedTranscriptSavedAt: result.edited_transcript_saved_at||null,
        transcriptEditRecords: result.transcript_edit_records||[],
        transcriptEditRecordsPath: result.transcript_edit_records_path||null,
        artifacts: result.artifacts||null,
        playbackAudioAvailable: !!result.playback_audio_available,
        playbackAudioStorage: result.playback_audio_storage||null,
        requestedNoteMode: result.requested_note_mode||fallback.requestedNoteMode||null,
        resolvedNoteMode: result.resolved_note_mode||null,
        noteModeChunkCount: result.note_mode_chunk_count||null,
        noteModeSegmentCount: result.note_mode_segment_count||null,
        noteModeEvidenceCount: result.note_mode_evidence_count||null,
        noteModeChapterCount: result.note_mode_chapter_count||null,
        noteModeImportantEvidenceCount: result.note_mode_important_evidence_count||null,
        noteModeCoveredImportantEvidenceCount: result.note_mode_covered_important_evidence_count||null,
        noteModeCoverageMissingCount: result.note_mode_coverage_missing_count||null,
        noteModePlanReason: result.note_mode_plan_reason||null,
        noteModePlanConfidence: result.note_mode_plan_confidence||null,
        noteModePlanWarnings: Array.isArray(result.note_mode_plan_warnings) ? result.note_mode_plan_warnings : [],
        noteModePlanProvider: result.note_mode_plan_provider||null,
        noteModePlanModel: result.note_mode_plan_model||null,
        noteModePlanFallback: result.note_mode_plan_fallback ?? null,
        noteModePlanError: result.note_mode_plan_error||null,
        noteModePlanSelectedMode: result.note_mode_plan_selected_mode||null,
        chapterCoverage: result.chapter_coverage||null,
        processingPlan: result.processing_plan||null,
        toolTrace: result.tool_trace||null,
        promptPreset: result.prompt_preset||fallback.promptPreset||null,
        promptPresetLabel: result.prompt_preset_label||fallback.promptPresetLabel||null,
        source: result.source||fallback.source||null,
        sourceFileAvailable: !!result.source_file_available,
    };
};

export const jobToHistoryEntry = (sourceJob) => {
    const job = normalizeJobPayload(sourceJob);
    const snapshot = taskSnapshotForJob(job);
    const result = job.result || {};
    const entry = resultToHistoryEntry(result, {
        // The task id, not the default Date.now(): every entry built in the
        // same millisecond got the same id, and lists keyed on it duplicated
        // and dropped cards when the cached list was replaced by the fetched one.
        id: job.task_id || undefined,
        taskId: job.task_id,
        name: jobDisplayTitle(job),
        displayTitle: jobDisplayTitle(job),
        rawTitle: job.metadata?.raw_title || job.metadata?.video_source?.raw_title || job.source_filename,
        rawFilename: job.source_filename,
        timestamp: Date.parse(job.updated_at || job.created_at || '') || Date.now(),
        status: historyStatusFromJob(job),
        source: job.source_type,
    });
    return {
        ...entry,
        status: historyStatusFromJob(job),
        taskState: job.task_state,
        pinned: isPinnedJob(job),
        taskSnapshot: Object.keys(snapshot).length ? snapshot : null,
        summaryStatus: noteStatusOf(result.summary_status) || noteStatusOf(job.summary_status) || entry.summaryStatus,
        summaryError: result.summary_error || snapshot.failure_reason || job.error_reason || entry.summaryError,
        errorReason: snapshot.failure_reason || job.error_reason || result.error_reason || entry.errorReason,
        nextAction: snapshot.next_action || entry.nextAction || null,
    };
};

export const jobToCurrentJob = (sourceJob) => {
    const job = normalizeJobPayload(sourceJob);
    const snapshot = taskSnapshotForJob(job);
    const currentStep = currentStepFromTaskSnapshot(snapshot);
    const route = asObject(snapshot.route);
    const snapshotStage = snapshotCurrentStage(snapshot);
    const legacyStage = String(job.stage || '').trim();
    const effectiveStage = legacyStage && !['queued', 'idle'].includes(legacyStage)
        ? legacyStage
        : snapshotStage || legacyStage || 'upload';
    return {
        taskId: job.task_id,
        fileName: jobDisplayTitle(job),
        stage: effectiveStage,
        taskState: job.task_state,
        progress: snapshot.progress ?? job.progress ?? 0,
        startedAt: Date.parse(job.created_at || '') || Date.now(),
        sourceType: job.source_type || null,
        fileSizeMb: job.source_file_size_mb || null,
        resume: true,
        taskSnapshot: Object.keys(snapshot).length ? snapshot : null,
        currentStepId: snapshot.current_step || currentStep?.id || null,
        currentStepTitle: currentStep?.title || null,
        currentStepDetail: currentStep?.detail || null,
        sttProvider: route.stt_provider || job.metadata?.stt_provider || job.result?.stt_provider || null,
        sttModel: job.result?.stt_model_used || route.stt_model || job.result?.stt_model || job.metadata?.queue_options?.stt_model || null,
        sttProgress: job.metadata?.stt_progress,
        transcribedSeconds: job.metadata?.transcribed_seconds,
        durationSeconds: job.metadata?.duration_seconds,
        sttElapsedSeconds: job.metadata?.stt_elapsed_seconds,
        sttStatus: job.metadata?.stt_status,
        summaryError: job.result?.summary_error || snapshot.failure_reason || job.error_reason || null,
        errorReason: snapshot.failure_reason || job.error_reason || job.result?.error_reason || null,
        nextAction: snapshot.next_action || null,
    };
};

// Inverse of jobToHistoryEntry: rebuild a canonical raw job from a history
// entry so it can re-enter the single task list (see
// docs/task_list_reconciliation_plan.md). Stamps client_id so account owner
// filtering in reconcileTaskList keeps the record.
export const entryToJob = (entry = {}, { clientId = null } = {}) => {
    if (!entry || typeof entry !== 'object') return null;
    const taskId = entry.taskId || entry.task_id || null;
    if (!taskId) return null;
    const ms = typeof entry.timestamp === 'number'
        ? entry.timestamp
        : (Date.parse(entry.timestamp) || 0);
    const iso = ms ? new Date(ms).toISOString() : null;
    const status = String(entry.status || '').trim();
    const taskState = String(entry.taskState || '').trim()
        || (status === 'processing' ? TASK_STATE_RUNNING : status)
        || null;
    return {
        task_id: taskId,
        client_id: clientId,
        status: status || null,
        task_state: taskState,
        source_type: entry.source || null,
        created_at: iso,
        updated_at: iso,
        result: historyEntryToResult(entry),
    };
};

export const historyEntryToResult = (h) => h ? normalizeResultPayload({
    task_id: h.taskId,
    source: h.source||null,
    transcript_text: h.transcriptText,
    segments: h.segments,
    summary_markdown: h.summary,
    summary_skipped: !!h.summarySkipped,
    summary_status: h.summaryStatus||null,
    summary_error: h.summaryError||null,
    filename: h.rawFilename || h.name,
    raw_title: h.rawTitle || h.rawFilename || h.name,
    display_title: h.displayTitle || displayTitleForUser(h.name, h.rawFilename),
    audio_duration_seconds: h.audioDurationSec,
    stt_elapsed_seconds: h.sttElapsedSec||0,
    stt_realtime_factor: h.sttRealtimeFactor||null,
    stt_provider: h.sttProvider||null,
    stt_provider_label: h.sttProviderLabel||null,
    stt_model: h.sttModel||null,
    stt_speed: h.sttSpeed||null,
    stt_language: h.sttLanguage||null,
    detected_language: h.detectedLanguage||null,
    source_language: h.sourceLanguage||null,
    subtitle_mode: h.subtitleMode||null,
    display_segments: h.displaySegments||[],
    bilingual_segments: h.bilingualSegments||[],
    translated_segments_zh: h.translatedSegmentsZh||[],
    translation_status: h.translationStatus||null,
    translation_error: h.translationError||null,
    source_fingerprint: h.sourceFingerprint||null,
    raw_transcript_text: h.rawTranscriptText||null,
    cleaned_transcript_text: h.cleanedTranscriptText||null,
    cleaned_segments: h.cleanedSegments||null,
    raw_segments: h.rawSegments||null,
    transcript_cleanup: h.transcriptCleanup||null,
    transcript_edited: !!h.transcriptEdited,
    transcript_edited_at: h.transcriptEditedAt||null,
    edited_transcript_path: h.editedTranscriptPath||null,
    edited_transcript_saved_at: h.editedTranscriptSavedAt||null,
    transcript_edit_records: h.transcriptEditRecords||[],
    transcript_edit_records_path: h.transcriptEditRecordsPath||null,
    artifacts: h.artifacts||null,
    playback_audio_available: !!h.playbackAudioAvailable,
    playback_audio_storage: h.playbackAudioStorage||null,
    requested_note_mode: h.requestedNoteMode||null,
    resolved_note_mode: h.resolvedNoteMode||null,
    note_mode_chunk_count: h.noteModeChunkCount||null,
    note_mode_segment_count: h.noteModeSegmentCount||null,
    note_mode_evidence_count: h.noteModeEvidenceCount||null,
    note_mode_chapter_count: h.noteModeChapterCount||null,
    note_mode_important_evidence_count: h.noteModeImportantEvidenceCount||null,
    note_mode_covered_important_evidence_count: h.noteModeCoveredImportantEvidenceCount||null,
    note_mode_coverage_missing_count: h.noteModeCoverageMissingCount||null,
    note_mode_plan_reason: h.noteModePlanReason||null,
    note_mode_plan_confidence: h.noteModePlanConfidence||null,
    note_mode_plan_warnings: h.noteModePlanWarnings||[],
    note_mode_plan_provider: h.noteModePlanProvider||null,
    note_mode_plan_model: h.noteModePlanModel||null,
    note_mode_plan_fallback: h.noteModePlanFallback ?? null,
    note_mode_plan_error: h.noteModePlanError||null,
    note_mode_plan_selected_mode: h.noteModePlanSelectedMode||null,
    chapter_coverage: h.chapterCoverage||null,
    processing_plan: h.processingPlan||null,
    tool_trace: h.toolTrace||null,
    prompt_preset: h.promptPreset||null,
    prompt_preset_label: h.promptPresetLabel||null,
    source_file_available: !!h.sourceFileAvailable,
    imported_from_local_history: h.source === 'imported_local_history' || h.source === 'browser_local_history' || String(h.taskId || '').startsWith('imported_'),
}) : null;

// The Feishu documents this app has made: every task whose result carries an
// exported document (automatic exports included), plus the exports made by
// hand from this browser. One entry per document, newest first.
export const larkExportsFromJobs = (jobs = [], manual = []) => {
    const byUrl = new Map();
    const add = (entry) => {
        const url = String(entry?.url || '').trim();
        if (!url) return;
        const existing = byUrl.get(url);
        // A title typed at export time (manual entries come first) beats the
        // task's display title; the later of the two times is kept.
        byUrl.set(url, {
            ...entry,
            ...existing,
            url,
            title: existing?.title || entry.title || url,
            timestamp: Math.max(Number(existing?.timestamp) || 0, Number(entry.timestamp) || 0),
        });
    };
    (Array.isArray(manual) ? manual : []).forEach(add);
    (Array.isArray(jobs) ? jobs : []).forEach((sourceJob) => {
        const job = normalizeJobPayload(sourceJob);
        const result = job.result || {};
        const url = result.lark_response?.url || result.feishu_doc_url;
        if (!url) return;
        add({
            url,
            title: result.lark_doc_title || jobDisplayTitle(job),
            // When the task was made: it does not move when the note is edited
            // or synced later, as the task's last change does. Not the moment of
            // the export, which no task records, so the list does not show it.
            timestamp: Date.parse(job.created_at || job.updated_at || '') || 0,
            taskId: job.task_id || null,
        });
    });
    return [...byUrl.values()].sort((a, b) => (Number(b.timestamp) || 0) - (Number(a.timestamp) || 0));
};
