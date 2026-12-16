import {folderItems} from './agent-tasks-folder.jsx';
// One record on the records page: its title, facts, progress, failure and
// resume lines, cut-file notice and processing report. Memoised on what it
// shows, so a 5-second poll that did not change a row does not render it.
import {memo, useEffect, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import {AlertCircle, BookOpen, CheckCheck, ChevronDown, ExternalLink, LoaderCircle, MoreHorizontal, Pin, Trash2} from 'lucide-react';
import {CutReport, hasReport} from '../components/CutReport.jsx';
import AgentCutWait from '../components/AgentCutWait.jsx';
import OutputFolderLine from '../components/OutputFolderLine.jsx';
import {DropdownMenu} from '../app/DropdownMenu.jsx';
import {playbackMediaChoice} from './editor-helpers.js';
import {fmtDuration, fmtTime} from '../lib/format.js';
import {playbackPositionKey, readPlaybackPosition} from '../lib/playbackPosition.js';
import {noteFallbackSentence} from '../lib/noteWriter.js';
import {
    fmtBytes,
    diagnoseTaskError,
    isSttProgressUnmeasured,
    isDownloadProgressUnmeasured,
    jobDisplayTitle,
    jobToCurrentJob,
    isPinnedJob,
    isStudiedJob,
} from '../app/shared.jsx';
import {
    isLiveTask,
    isChatUseJob,
    isOpenProblemRecord,
    problemDismissedAtOf,
    normalizeTaskState,
    TASK_STATE_QUEUED,
    TASK_STATE_COMPLETED,
    TASK_STATE_FAILED,
    TASK_STATE_CANCELLED,
    TASK_STATE_CACHED_ONLY,
    taskOutcome,
    noteCharsOf,
    resumeOffer,
    noteWritingLabel,
} from '../lib/taskState.js';
import {factBlock, factToggle, button, iconButton, linkButton, textButton} from '../lib/ui.js';
import {mediaSourceForJob, openableLinkOf, taskIdForJob} from './agent-tasks-jobs.js';
import {
    cutFileDelivery,
    debreathTile,
    formatTaskDateTime,
    liveStageDetail,
    noteTileValue,
    recordDuration,
    sizeAndLengthLabel,
    stageLabel,
} from './agent-tasks-labels.js';

const OUTCOME_PILL_CLASS = {
    done: 'border-emerald-200 bg-emerald-50 text-emerald-800 dark:border-emerald-400/20 dark:bg-emerald-400/10 dark:text-emerald-100',
    warn: 'border-[#f5c86b] bg-[#fffaf0] text-[#8a5a00] dark:border-[#fdb022]/30 dark:bg-[#fdb022]/[0.10] dark:text-[#fdb022]',
    failed: 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-300',
    live: 'border-blue-200 bg-blue-50 text-blue-700 dark:border-blue-400/20 dark:bg-blue-400/10 dark:text-blue-200',
};

// Keep actionable states visible. Only finished notes get a compact reading row.
const AgentTaskCardView = ({job, lang, aheadName = '', retryError = '', highlighted = false, cancellingTaskId, deletingTaskId, openingTaskId, retryingTaskId, downloadingTaskId, resumingTaskId, stoppingTaskId, pinningTaskId, chatUseTaskId, problemTaskId, onCancel, onChatUse, onManage, onDelete, onDownloadCut, onOpenResult, onOpenSteps, onPin, onProblemDismiss, onRetry, onResume, onStop}) => {
    const zh = lang === 'zh';
    const taskId = taskIdForJob(job);
    const highlightRef = useRef(null);
    useEffect(() => {
        if (highlighted) highlightRef.current?.scrollIntoView?.({block: 'center', behavior: 'smooth'});
    }, [highlighted]);
    const [reportOpen, setReportOpen] = useState(false);
    const state = normalizeTaskState(job);
    const live = isLiveTask(job);
    const completed = state === TASK_STATE_COMPLETED || state === TASK_STATE_CACHED_ONLY;
    const failedTerminal = state === TASK_STATE_FAILED;
    const failed = failedTerminal || state === TASK_STATE_CANCELLED;
    const terminal = completed || failed;
    const cancellableLive = live && taskId && !job?.metadata?.queue_provisional;
    const progress = completed ? 100 : Math.max(0, Math.min(100, Number(job?.progress) || (state === TASK_STATE_QUEUED ? 0 : 2)));
    const current = jobToCurrentJob(job);
    const downloadUnknown = isDownloadProgressUnmeasured(job);
    const progressUnknown = isSttProgressUnmeasured(current) || downloadUnknown;
    const downloadedBytes = Number(job?.metadata?.video_source_progress?.loaded_bytes) || 0;
    const displayTitle = jobDisplayTitle(job, lang);
    const diagnosis = failed
        ? diagnoseTaskError(job?.error_reason || job?.result?.summary_error || '', lang, job?.error_diagnosis)
        : null;
    // A transcript file has no recording to run again: its retry always answered 404 (10-18 review, item 16).
    const retryUseless = failedTerminal && (mediaSourceForJob(job) === 'transcript_file'
        || (mediaSourceForJob(job) === 'video_link' && diagnosis && !diagnosis.retryable));
    const outcome = taskOutcome(job, lang);
    const cutTile = debreathTile(job, lang);
    const reportAvailable = hasReport(job);

    const noteHint = noteFallbackSentence(job?.result, lang);
    const delivery = cutFileDelivery(job, lang);
    const opening = openingTaskId === taskId;
    const progressLabel = progressUnknown && live
        ? (downloadUnknown && downloadedBytes > 0
            ? (zh ? `已下载 ${fmtBytes(downloadedBytes)}` : `${fmtBytes(downloadedBytes)} downloaded`)
            : (zh ? '处理中' : 'Working'))
        : `${progress}%`;
    const resume = resumeOffer(job, lang);
    const noteWriting = completed && Boolean(noteWritingLabel(job, lang));
    // A finished transcript whose later steps still run: the step it is on can
    // be stopped and carried on later (a task still transcribing is cancelled).
    const stoppable = completed && taskId && Boolean(job?.activity?.busy);
    // Deleting waits until nothing runs (decision 6.13: a note, cut render or
    // export writing into the task would put it back after the delete, so the
    // service refuses). The menu must not offer it beside a card saying 写笔记中.
    const deletable = terminal && taskId && !job?.activity?.busy;
    const pinned = isPinnedJob(job);
    // A failed or cancelled record has nothing to come back to: no 置顶
    // (2026-12-11). One still pinned from before keeps the button to unpin it.
    const pinnable = taskId && !job?.metadata?.queue_provisional && (!failed || pinned);
    // 置顶 has its own button on the card's right (2026-12-01), so the menu no
    // longer repeats it: one place per action.
    const pinLabel = pinned ? (zh ? '取消置顶' : 'Unpin') : (zh ? '置顶' : 'Pin to top');
    // 有问题 (2026-12-03): only a card that counts offers 不管了; one the user
    // said 不管了 about offers putting it back. A problem a later run already
    // solved is not counted, so it offers neither.
    const problemOpen = isOpenProblemRecord(job);
    const problemDismissed = Boolean(problemDismissedAtOf(job)) && !job?.problem?.resolved_by;
    // A failed or problem record made from a link names where it came from, so
    // the owner can open the video or 图文 and see for themselves (2026-12-11).
    const sourceHref = (failed || problemOpen) ? openableLinkOf(job) : '';
    // 有问题 piles up when a record is hard to fix, so its card deletes in one
    // click from the right side, in the slot 置顶 has elsewhere (2026-12-11).
    const quickDelete = problemOpen && deletable && !pinned;
    const menuItems = [
        ...folderItems(job, lang, onManage),
        cancellableLive ? {label: zh ? '取消任务' : 'Cancel task', disabled: cancellingTaskId === taskId, onClick: () => onCancel(job)} : null,
        stoppable ? {label: zh ? '停下这一步' : 'Stop this step', disabled: stoppingTaskId === taskId, onClick: () => onStop(job)} : null,
        // Step-by-step state and the failure diagnosis of this one task.
        taskId ? {label: zh ? '处理过程' : 'Processing steps', onClick: () => onOpenSteps(job)} : null,
        // A clip only used in the conversation lives in its own group below.
        taskId ? {
            label: isChatUseJob(job)
                ? (zh ? '移回处理记录' : 'Back to the records')
                : (zh ? '移到对话里用的' : 'Only used in a conversation'),
            disabled: chatUseTaskId === taskId,
            onClick: () => onChatUse(job),
        } : null,
        problemOpen ? {
            label: zh ? '不管了' : 'Not a problem',
            disabled: problemTaskId === taskId,
            onClick: () => onProblemDismiss(job, true),
        } : null,
        problemDismissed ? {
            label: zh ? '放回有问题' : 'Count it again',
            disabled: problemTaskId === taskId,
            onClick: () => onProblemDismiss(job, false),
        } : null,
        deletable && !quickDelete ? {icon: 'delete', danger: true, label: zh ? '删除记录' : 'Delete record', onClick: () => onDelete(job)} : null,
    ].filter(Boolean);
    const menuBusy = deletingTaskId === taskId || cancellingTaskId === taskId || stoppingTaskId === taskId || problemTaskId === taskId;
    const cutText = `${zh ? '去气口' : 'Cut'} ${cutTile.value}${cutTile.hint ? `（${cutTile.hint}）` : ''}`;
    // A failed or cancelled task shows only the steps it got to: its cut and
    // note blocks otherwise read "未剪（旧任务）" and "等处理", which say it is
    // an old task and still waiting when it is neither (review 2026-10-23).
    const result = job?.result || {};
    const noteChars = noteCharsOf(job);
    // A download-only task (已下载) has no cut or note by request: neither block shows.
    const showCut = !result.download_only && (!failed || (result.debreath && typeof result.debreath === 'object') || reportAvailable);
    const showNote = !result.download_only && (!failed || noteChars > 0);
    const canRead = completed && noteChars > 0 && showNote;
    const reading = canRead && outcome.kind === 'done' && !problemOpen;
    const plan = result.debreath?.plan;
    const cutDuration = playbackMediaChoice(result)?.isCut ? Number(plan?.kept_seconds) : 0;
    const duration = cutDuration || recordDuration(job);
    const position = pinned && canRead
        ? readPlaybackPosition(playbackPositionKey(taskId), cutDuration || result.audio_duration_seconds, duration)
        : 0;
    const noteTitle = canRead && String(result.note_title || '').trim();
    const heading = job.metadata?.record_name || noteTitle || displayTitle;
    const readButton = canRead ? (
        <button type="button" disabled={opening} onClick={() => onOpenResult(job, {readNote: true})} className={`${button(pinned ? 'primary' : 'quiet', 'sm')} min-w-24`}>
            <BookOpen className="size-4"/>
            {pinned ? (zh ? '继续学习' : 'Continue') : (zh ? '看笔记' : 'Read note')}
        </button>
    ) : null;
    const date = formatTaskDateTime(job?.updated_at || job?.created_at, lang);
    const sizeAndLength = sizeAndLengthLabel(job, lang, !reading);
    return (
        <article
            ref={highlightRef}
            data-highlighted={highlighted ? 'true' : undefined}
            className={`rounded-[16px] border bg-white px-3 dark:bg-white/[0.055] ${pinned ? 'py-3' : 'py-2'} ${highlighted ? 'border-primary ring-2 ring-primary/30' : 'border-[#e4e1e1] dark:border-white/[0.10]'}`}
        >
            <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1">
                <div className="col-start-1 row-start-1 flex min-w-0 items-start gap-2 max-[899px]:col-span-2">
                    {isStudiedJob(job) ? (
                        <span data-testid="task-studied" title={zh ? '已学完' : 'Studied'} className="mt-[3px] inline-flex shrink-0 text-[#85868c] dark:text-white/50">
                            <CheckCheck className="size-4" strokeWidth={2.15} aria-label={zh ? '已学完' : 'Studied'}/>
                        </span>
                    ) : null}
                    {/* A plain 已完成 needs no badge; 已下载 says the task stopped at the video on purpose. */}
                    {outcome.kind !== 'done' ? (
                        <span data-testid="task-outcome" className={`mt-[1px] shrink-0 whitespace-nowrap rounded-full border px-2 py-0.5 text-[11px] font-extrabold ${OUTCOME_PILL_CLASS[outcome.tone]}`}>
                            {outcome.label}
                        </span>
                    ) : null}
                    <div className="min-w-0">
                        <h2 className="min-w-0 font-headline text-[15px] font-semibold leading-[22px] text-[#111111] dark:text-white" title={heading}>
                            {completed ? (
                                <button
                                    type="button"
                                    disabled={opening}
                                    onClick={() => onOpenResult(job)}
                                    className={`${textButton} line-clamp-2 break-words`}
                                >
                                    {heading}
                                </button>
                            ) : (
                                <span className="line-clamp-2 break-words">{heading}</span>
                            )}
                        </h2>
                        {canRead ? (
                            <div className="flex min-w-0 items-center gap-2 text-[12px] leading-5 text-[#676970] dark:text-white/60">
                                {position ? <span className="shrink-0 tabular-nums text-primary dark:text-blue-300">{zh ? '上次看到' : 'Last at'} {fmtTime(position)}</span> : null}
                                {noteTitle && noteTitle !== displayTitle ? <span className="truncate" title={displayTitle}>{displayTitle}</span> : null}
                                {reading && !position ? <span className="shrink-0">{date}</span> : null}
                            </div>
                        ) : null}
                    </div>
                    {opening ? <LoaderCircle className="mt-1 size-4 shrink-0 animate-spin text-[#85868c]" strokeWidth={2.15}/> : null}
                </div>
                {reading ? (
                    <div data-testid="task-facts" className="col-start-2 row-start-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12px] text-[#57585d] dark:text-white/70 max-[539px]:justify-between max-[539px]:gap-x-0 max-[899px]:col-start-1 max-[899px]:row-start-2 max-[539px]:col-span-2">
                        <span className="w-24 tabular-nums max-[539px]:w-auto">{duration ? fmtDuration(duration, lang) : ''}</span>
                        {readButton}
                        <button type="button" aria-expanded={reportOpen} onClick={() => setReportOpen((value) => !value)} className={button('quiet', 'sm')}>
                            {zh ? '详情' : 'Details'}
                            <ChevronDown className={`size-3.5 transition-transform ${reportOpen ? 'rotate-180' : ''}`}/>
                        </button>
                    </div>
                ) : (
                    <div data-testid="task-facts" className="col-start-1 row-start-2 flex min-w-0 flex-wrap items-center gap-1.5 max-[539px]:col-span-2">
                        {readButton}
                        <span className="mr-0.5 whitespace-nowrap text-[12px] font-semibold text-[#85868c] dark:text-white/50">
                            {date}
                        </span>
                        {terminal ? (
                            <>
                                {sizeAndLength ? <span className={factBlock}>{sizeAndLength}</span> : null}
                                {!showCut ? null : reportAvailable ? (
                                    <button
                                        type="button"
                                        aria-expanded={reportOpen}
                                        onClick={() => setReportOpen((value) => !value)}
                                        title={zh ? (reportOpen ? '收起处理说明' : '看处理说明') : (reportOpen ? 'Hide processing report' : 'Processing report')}
                                        className={factToggle(reportOpen)}
                                    >
                                        {cutText}
                                        <ChevronDown className={`size-3.5 transition-transform ${reportOpen ? 'rotate-180' : ''}`} strokeWidth={2.4}/>
                                    </button>
                                ) : (
                                    <span className={factBlock}>{cutText}</span>
                                )}
                                {showNote ? <span className={factBlock}>{zh ? '笔记' : 'Note'} {noteTileValue(job, lang)}</span> : null}
                                {sourceHref ? (
                                    <a
                                        href={sourceHref}
                                        target="_blank"
                                        rel="noopener noreferrer"
                                        data-testid="task-source-link"
                                        title={sourceHref}
                                        className={`inline-flex items-center gap-1 whitespace-nowrap ${linkButton('blue', 'sm')}`}
                                    >
                                        {diagnosis?.code === 'youtube_bot_check' ? (zh ? '打开原视频验证' : 'Open video to verify') : (zh ? '打开原链接' : 'Open the original')}
                                        <ExternalLink className="size-3.5" strokeWidth={2.15}/>
                                    </a>
                                ) : null}
                            </>
                        ) : (
                            <span className={factBlock}>{stageLabel(job, lang)}{noteWritingLabel(job, lang) ? '' : ` · ${progressLabel}`}</span>
                        )}
                    </div>
                )}
                <div className={`flex items-center gap-1 ${reading ? 'col-start-3 row-start-1' : 'col-start-2 row-start-1 row-span-2'} max-[899px]:col-start-2 max-[899px]:row-start-2 max-[899px]:row-span-1 max-[539px]:col-start-1 max-[539px]:col-span-2 max-[539px]:row-start-3 max-[539px]:justify-end`}>
                    {/* Fixed slots: a record without an output folder keeps the
                        space, so the menu button lines up down the list.
                        置顶 is its own button and carries the state too (dark
                        and filled when pinned), so the title stays at the left
                        edge and the point of view is one place only. */}
                    <span className="inline-flex size-7">
                        {quickDelete ? (
                            <button
                                type="button"
                                data-testid="task-quick-delete"
                                aria-label={zh ? '删除记录' : 'Delete record'}
                                title={zh ? '删除记录' : 'Delete record'}
                                disabled={deletingTaskId === taskId}
                                onClick={() => onDelete(job)}
                                className={iconButton('quiet')}
                            >
                                <Trash2 className="size-4" strokeWidth={2.15}/>
                            </button>
                        ) : pinnable ? (
                            <button
                                type="button"
                                data-testid="task-pin"
                                aria-pressed={pinned}
                                aria-label={pinLabel}
                                title={pinLabel}
                                disabled={pinningTaskId === taskId}
                                onClick={() => onPin(job)}
                                className={iconButton('quiet')}
                            >
                                <Pin className="size-4" strokeWidth={2.15} fill={pinned ? 'currentColor' : 'none'}/>
                            </button>
                        ) : null}
                    </span>
                    <span className="inline-flex size-7">
                        <OutputFolderLine taskId={taskId} result={job?.result} lang={lang} compact/>
                    </span>
                    <span className="inline-flex size-7">
                        {menuItems.length ? (
                            <DropdownMenu
                                trigger={(
                                    <button type="button" disabled={menuBusy} aria-label={zh ? '更多' : 'More'} title={zh ? '更多' : 'More'} className={iconButton('quiet')}>
                                        {menuBusy ? <LoaderCircle className="size-4 animate-spin" strokeWidth={2.15}/> : <MoreHorizontal className="size-4" strokeWidth={2.15}/>}
                                    </button>
                                )}
                                items={menuItems}
                            />
                        ) : null}
                    </span>
                </div>
            </div>
            {!completed && !failed ? (
                <div className="mt-3">
                    <div className={`h-2 overflow-hidden rounded-full bg-[#efeeee] dark:bg-white/[0.12] ${progressUnknown && live ? 'progress-indeterminate' : ''}`}>
                        {!progressUnknown && <div className="h-full rounded-full bg-[#111111] transition-all duration-500 dark:bg-white" style={{width: `${progress}%`}}/>}
                    </div>
                    <p className="mt-2 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                        {liveStageDetail(job, lang, aheadName)}
                    </p>
                </div>
            ) : noteWriting ? (
                // The transcript is stored (completed), the note is not: said
                // as both, with how far the writer has got.
                <p data-testid="note-writing-detail" className="mt-2 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                    {liveStageDetail(job, lang, aheadName)}
                </p>
            ) : null}
            {failedTerminal && diagnosis?.detail ? (
                <div className="mt-2 flex max-w-full flex-wrap items-start gap-x-3 gap-y-1.5 rounded-[12px] border border-red-200 bg-red-50 px-3 py-2 text-[12px] font-semibold leading-5 text-red-700 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-200">
                    <AlertCircle className="mt-0.5 size-4 shrink-0" strokeWidth={2.15}/>
                    <span className="min-w-0 flex-1 break-words">{diagnosis.detail}</span>
                    {diagnosis.settingsTarget ? (
                        <Link to={diagnosis.settingsTarget} className={`shrink-0 ${linkButton()}`}>
                            {zh ? '去设置修改' : 'Change it in Settings'}
                        </Link>
                    ) : null}
                    {diagnosis.pictureNote ? (
                        <button type="button" disabled={retryingTaskId === taskId} onClick={() => onRetry(job, {pictureNote: true})} className={`shrink-0 ${linkButton()}`}>
                            {retryingTaskId === taskId ? (zh ? '正在入队…' : 'Queuing…') : (zh ? '照画面写笔记' : 'Write from the picture')}
                        </button>
                    ) : !retryUseless ? (
                        <button type="button" disabled={retryingTaskId === taskId} onClick={() => onRetry(job)} className={`shrink-0 ${linkButton()}`}>
                            {retryingTaskId === taskId ? (zh ? '正在入队…' : 'Queuing…') : (zh ? '重新提交' : 'Submit again')}
                        </button>
                    ) : null}
                </div>
            ) : null}
            {resume ? (
                <div data-testid="resume-offer" className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                    <span className="min-w-0 break-words">{resume.sentence}</span>
                    <button type="button" disabled={resumingTaskId === taskId} onClick={() => onResume(job)} className={`shrink-0 ${button('secondary', 'sm')}`}>
                        {resumingTaskId === taskId ? (zh ? '正在入队…' : 'Queuing…') : resume.label}
                    </button>
                </div>
            ) : null}
            {retryError ? (
                <p data-testid="retry-error" className="mt-2 inline-flex max-w-full items-start gap-2 rounded-[12px] border border-red-200 bg-red-50 px-3 py-2 text-[12px] font-semibold leading-5 text-red-700 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-200">
                    <AlertCircle className="mt-0.5 size-4 shrink-0" strokeWidth={2.15}/>
                    <span className="min-w-0 break-words">{retryError}</span>
                </p>
            ) : null}
            {noteHint ? (
                <p className="mt-1.5 text-[12px] font-semibold leading-5 text-[#85868c] dark:text-white/45">{noteHint}</p>
            ) : null}
            {delivery ? (
                <div className={`mt-2 flex flex-wrap items-start gap-2 rounded-[12px] border px-3 py-2 text-[12px] font-semibold leading-5 ${
                    delivery.tone === 'error'
                        ? 'border-red-200 bg-red-50 text-red-700 dark:border-red-500/20 dark:bg-red-500/10 dark:text-red-200'
                        : 'border-[#f5c86b] bg-[#fffaf0] text-[#8a5a00] dark:border-[#fdb022]/30 dark:bg-[#fdb022]/[0.10] dark:text-[#fdb022]'
                }`}>
                    <AlertCircle className="mt-0.5 size-4 shrink-0" strokeWidth={2.15}/>
                    <span className="min-w-0 flex-1 break-words">{delivery.text}</span>
                    {job?.result?.artifacts?.debreath_media && (
                        <button
                            type="button"
                            disabled={downloadingTaskId === taskId}
                            onClick={() => onDownloadCut?.(job)}
                            className={`ml-auto ${button('secondary', 'sm')}`}
                        >
                            {zh ? '下载剪后文件' : 'Download the cut file'}
                        </button>
                    )}
                </div>
            ) : null}
            {reading && reportOpen ? (
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 border-t border-[#e4e1e1] pt-2 text-[12px] text-[#57585d] dark:border-white/10 dark:text-white/70">
                    {position ? <span>{date}</span> : null}
                    {cutDuration > 0 && plan.source_duration_seconds > 0 ? <span>{zh ? '原片' : 'Original'} {fmtDuration(plan.source_duration_seconds, lang)}</span> : null}
                    {sizeAndLength ? <span>{sizeAndLength}</span> : null}
                    <span>{cutText}</span>
                    <span>{zh ? '笔记' : 'Note'} {noteTileValue(job, lang)}</span>
                </div>
            ) : null}
            {!reading || reportOpen || result.agent_cut?.status === 'waiting' ? <AgentCutWait job={job}/> : null}
            {reportOpen && reportAvailable ? (
                <div data-testid="cut-report-panel" className="mt-3 rounded-[12px] border border-[#dedada] bg-[#fbfbfb] px-3 py-3 dark:border-white/[0.10] dark:bg-white/[0.04]">
                    <CutReport job={job} embedded/>
                </div>
            ) : null}
        </article>
    );
};

// What the card shows, as one string. Every 5-second poll rebuilds the list
// with fresh objects; a card whose row did not change must not render again.
const cardRenderKey = (job) => {
    const result = job?.result || {};
    const debreath = result.debreath || {};
    const meta = job?.metadata || {};
    return [
        taskIdForJob(job),
        job?.updated_at, job?.created_at, job?.status, job?.task_state, job?.stage, job?.progress,
        job?.error_reason, job?.source_filename, job?.source_file_size_mb, job?.source_duration_seconds,
        !!job?.result, result.note_title, result.audio_duration_seconds, result.summary_chars, result.summary_status, result.summary_error, result.summary_skipped,
        result.summary_written_from, String(result.summary_markdown || '').length,
        result.note_written_by, result.note_fallback_reason, result.agent_cut?.status, result.agent_cut?.fallback_reason,
        !!result.artifacts?.debreath_media,
        debreath.status, debreath.delivered, debreath.delivery_error, debreath.used_for_transcription,
        debreath.already_cut, debreath.not_worth_rendering, debreath.render_verified, debreath.rendered,
        debreath.plan?.cut_count, debreath.plan?.removed_seconds, debreath.plan?.kept_seconds,
        debreath.plan?.source_duration_seconds, result.transcript_media, result.playback_media_kind,
        // The 待判断 count and whether there is a report: turning reminders
        // off changes them without moving the row's time (2026-12-04, B1).
        debreath.survey?.to_judge, debreath.survey?.has_report, !!debreath.survey?.report,
        meta.video_source_url, meta.video_source_input_preview,
        meta.record_name, result.output_folder?.path, meta.display_title, meta.pinned_at, meta.studied?.at, meta.chat_use_at, meta.problem_dismissed_at, meta.queue_position, meta.queue_total, meta.queue_provisional,
        meta.queue_wait?.waiting_for, meta.queue_wait?.since,
        meta.video_source_progress?.message, meta.video_source_progress?.loaded_bytes,
        meta.video_source_progress?.total_bytes, meta.video_source_progress?.percent,
        // The live line itself: it carries waits counted from the clock
        // (已等 2 分 10 秒), which change while the row does not.
        liveStageDetail(job, 'zh'),
        job?.task_snapshot?.current_step,
        job?.activity?.busy, job?.activity?.label, job?.activity?.stopped, job?.activity?.resume_from?.step,
        (job?.activity?.failed_steps || []).map((step) => step?.step).join(','),
        job?.sttStatus, job?.stt_status, meta.stt_status,
        // Whether it counts as 有问题, and why: the service decides it from the
        // whole list, so the card must redraw when its answer changes.
        job?.problem?.open, job?.problem?.dismissed_at, job?.problem?.resolved_by, job?.problem?.reason,
    ].join('\u0001');
};
// The busy ids are page-wide; a card only cares whether they name it.
const BUSY_KEYS = ['pinningTaskId', 'chatUseTaskId', 'cancellingTaskId', 'deletingTaskId', 'openingTaskId', 'retryingTaskId', 'downloadingTaskId', 'resumingTaskId', 'stoppingTaskId', 'problemTaskId'];
const areCardPropsEqual = (prev, next) => {
    if (prev.lang !== next.lang || prev.aheadName !== next.aheadName || prev.retryError !== next.retryError || prev.highlighted !== next.highlighted) return false;
    const taskId = taskIdForJob(next.job);
    for (const key of BUSY_KEYS) {
        if ((prev[key] === taskId) !== (next[key] === taskId)) return false;
    }
    // Handlers are stable (see the ref in useTaskActions), so they are not compared.
    return cardRenderKey(prev.job) === cardRenderKey(next.job);
};
export default memo(AgentTaskCardView, areCardPropsEqual);
