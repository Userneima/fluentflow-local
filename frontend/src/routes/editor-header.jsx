// The editor's header bar, moved out of editor.jsx: where the page is
// (处理记录 / title), the one thing that needs the user if anything
// (headerStatus), the Feishu document, pinning the task and its output
// folder. useTaskPin is the pin's state, kept by the page; useTaskStudied the
// 学完了 mark's.
import {useEffect, useMemo, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import {AlertCircle, CheckCheck, Pin} from 'lucide-react';
import {markBackendJob} from '../lib/taskState.js';
import {taskStateRow} from '../lib/jobMappers.js';
import SvgIcon from '../components/SvgIcon.jsx';
import OutputFolderLine from '../components/OutputFolderLine.jsx';
import {isChatUseJob, isPinnedJob, studiedOf} from '../app/shared.jsx';
import {DropdownMenu} from '../app/DropdownMenu.jsx';
import {button, statusButton} from '../lib/ui.js';
import {useConfirm} from '../components/ConfirmDialog.jsx';

export const useTaskPin = ({activeTaskId, tasks, pinJob, ingestJobs}) => {
    // Pinned or not comes from the shared task list, which the records page
    // reads too, so both show the same state.
    const activeTaskPinned = useMemo(
        () => isPinnedJob((tasks || []).find((job) => String(job?.task_id || '') === String(activeTaskId || ''))),
        [tasks, activeTaskId],
    );
    const [pinBusy, setPinBusy] = useState(false);
    const [pinError, setPinError] = useState('');
    const togglePin = async () => {
        if (!activeTaskId || pinBusy) return;
        setPinBusy(true);
        setPinError('');
        try {
            const updated = await pinJob(activeTaskId, !activeTaskPinned);
            if (updated?.task_id) ingestJobs([taskStateRow(markBackendJob(updated))]);
        } catch (err) {
            setPinError(err?.message || String(err));
        } finally {
            setPinBusy(false);
        }
    };
    return {activeTaskPinned, pinBusy, pinError, togglePin};
};

// The short label beside an icon in the header. Below 1100px the bar has no
// room for words, so only the icon stays (it keeps its hover title).
const labelWidth = 'hidden min-[1100px]:inline';

// Copy a link the way this page can: navigator.clipboard needs a secure
// context, which http:// on another machine's address is not; there the old
// textarea selection still works.
const copyToClipboard = async (text) => {
    if (navigator.clipboard?.writeText) {
        try {
            await navigator.clipboard.writeText(text);
            return true;
        } catch (_) {
            // Fall through to the textarea.
        }
    }
    let area = null;
    try {
        area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        return document.execCommand('copy');
    } catch (_) {
        return false;
    } finally {
        area?.remove();
    }
};

// A clip the user only wanted read in the conversation never asks about its
// cut, so the header has no 「剪辑有 N 处需要你判断」 for it (the service still
// keeps the places; opening the report shows them).
export const useTaskChatUse = ({activeTaskId, tasks}) => useMemo(
    () => isChatUseJob((tasks || []).find((job) => String(job?.task_id || '') === String(activeTaskId || ''))),
    [tasks, activeTaskId],
);

const REVIEW_NOTE_POLL_MS = 60_000;

// 学完了 on a note kept in Feishu offers its review note (backend
// review_note.offer_after_studied answers review_note_offer); a yes starts
// FluentFlow's model writing it, and it goes to Feishu when written. How that
// write is going is metadata.review_note_auto: {state: writing|written|failed, reason}.
export const useTaskStudied = ({activeTaskId, tasks, markStudied, writeReviewNote, getJob, ingestJobs, saving = false, lang = 'zh'}) => {
    // From the shared task list, like the pin, so the records page agrees.
    const job = useMemo(
        () => (tasks || []).find((item) => String(item?.task_id || '') === String(activeTaskId || '')),
        [tasks, activeTaskId],
    );
    const studied = studiedOf(job);
    const reviewNote = job?.metadata?.review_note_auto || null;
    const [studyBusy, setStudyBusy] = useState(false);
    const [studyError, setStudyError] = useState('');
    const [confirm, confirmDialog] = useConfirm();
    // Nothing tells the page when the write ends; while it runs, read the
    // task again each minute so 写着 turns into done or 没写成.
    const writing = reviewNote?.state === 'writing';
    useEffect(() => {
        if (!writing || !activeTaskId || !getJob) return undefined;
        const timer = setInterval(async () => {
            try {
                const fresh = await getJob(activeTaskId);
                if (fresh?.task_id) ingestJobs([taskStateRow(markBackendJob(fresh))]);
            } catch (_) { /* the next minute tries again */ }
        }, REVIEW_NOTE_POLL_MS);
        return () => clearInterval(timer);
    }, [writing, activeTaskId, getJob, ingestJobs]);
    const zh = lang === 'zh';
    const askReviewNote = async () => {
        const yes = await confirm({
            title: zh ? '给这篇写复习笔记吗？' : 'Write the review note?',
            message: zh
                ? '按主线把随看笔记重新整理成一篇，写好自动发到飞书，挂在这篇笔记上面。最多要 45 分钟，用一次模型额度。'
                : 'The note reorganised by topic, sent to Feishu above this one when written. Up to 45 minutes, one model run.',
            confirmLabel: zh ? '写复习笔记' : 'Write it',
            cancelLabel: zh ? '先不写' : 'Not now',
            tone: 'primary',
        });
        if (!yes) return;
        const updated = await writeReviewNote(activeTaskId);
        if (updated?.task_id) ingestJobs([taskStateRow(markBackendJob(updated))]);
    };
    const setStudied = async (value) => {
        if (!activeTaskId || studyBusy || saving) return;
        setStudyBusy(true);
        setStudyError('');
        try {
            const updated = await markStudied(activeTaskId, value);
            if (updated?.task_id) ingestJobs([taskStateRow(markBackendJob(updated))]);
            if (updated?.review_note_offer) await askReviewNote();
        } catch (err) {
            setStudyError(err?.message || String(err));
        } finally {
            setStudyBusy(false);
        }
    };
    const retryReviewNote = async () => {
        setStudyError('');
        try {
            await askReviewNote();
        } catch (err) {
            setStudyError(err?.message || String(err));
        }
    };
    return {studied, studyBusy, studyError, setStudied, saving, reviewNote, retryReviewNote, confirmDialog};
};

const ReviewNoteLine = ({zh, reviewNote}) => {
    if (reviewNote?.state === 'writing') {
        return <span data-testid="editor-review-note" className="text-xs text-[#666] dark:text-white/60">{zh ? '复习笔记写着，写好发飞书' : 'Writing the review note'}</span>;
    }
    if (reviewNote?.state === 'failed') {
        return (
            <span data-testid="editor-review-note" title={reviewNote.reason || ''} className="text-xs text-[#dc2626] dark:text-red-300">
                {zh ? '复习笔记没写成' : 'Review note not written'}
            </span>
        );
    }
    return null;
};

const StudiedControl = ({lang, study}) => {
    const {studied, studyBusy, studyError, setStudied, saving, reviewNote, retryReviewNote, confirmDialog} = study;
    const zh = lang === 'zh';
    const waitTitle = saving ? (zh ? '你刚改的还在保存，存好再点' : 'Your last edit is still saving') : '';
    if (!studied) {
        return (
            <>
                <button
                    type="button"
                    data-testid="editor-studied"
                    onClick={() => setStudied(true)}
                    disabled={studyBusy || saving}
                    title={studyError || waitTitle || (zh ? '学完了：取消置顶，收进处理记录的「学完的」，你改过的地方留给 agent 改进写法；笔记在飞书上的，还会问你要不要写复习笔记' : 'Finished studying: unpin it, file it under Studied, and keep your edits for your agent')}
                    className={button('secondary', 'sm')}
                >
                    <CheckCheck className="size-4" strokeWidth={2.15}/>
                    {zh ? '学完了' : 'Studied'}
                </button>
                {confirmDialog}
            </>
        );
    }
    const failed = reviewNote?.state === 'failed';
    return (
        <>
            <ReviewNoteLine zh={zh} reviewNote={reviewNote}/>
            <DropdownMenu
                trigger={(
                    <button
                        type="button"
                        data-testid="editor-studied"
                        disabled={studyBusy || saving}
                        title={studyError || waitTitle || (zh ? '已学完：点开可以取消' : 'Studied: open to take it back')}
                        className={button('secondary', 'sm')}
                    >
                        <CheckCheck className="size-4" strokeWidth={2.15}/>
                        {zh ? '已学完' : 'Studied'}
                    </button>
                )}
                items={[
                    ...(failed ? [{label: zh ? '再写复习笔记' : 'Write the review note again', onClick: retryReviewNote}] : []),
                    {label: zh ? '取消学完' : 'Not studied yet', onClick: () => setStudied(false)},
                ]}
            />
            {confirmDialog}
        </>
    );
};

const EditorHeader = ({
    lang,
    result,
    resultTitle,
    rawEditorTitle,
    activeTaskId,
    pin,
    study,
    taskResume,
    cutFileUnavailable,
    cutJudgeCount,
    noteBeingWritten,
    hasEditableSummary,
    handleRetranscribe,
    setCutReviewOpen,
    writeNoteButtonRef,
}) => {
    const {activeTaskPinned, pinBusy, pinError, togglePin} = pin;
    // The one thing in the slim header that needs the user, if anything, and
    // where clicking it takes them.
    const larkDocUrl = result?.lark_response?.url || '';
    const larkDocTitle = result?.lark_doc_title || resultTitle || '';
    // The page holding only this note's doubtful bits (backend/core/review_page.py).
    // It is built for the phone, so the computer's button copies its link
    // instead of opening it here.
    const reviewUrl = result?.review_page?.url || '';
    // '' while idle, 'copied' or 'failed' for the two seconds after a click.
    const [reviewCopy, setReviewCopy] = useState('');
    const reviewCopyTimer = useRef(null);
    useEffect(() => () => window.clearTimeout(reviewCopyTimer.current), []);
    const copyReviewLink = async () => {
        const copied = await copyToClipboard(reviewUrl);
        setReviewCopy(copied ? 'copied' : 'failed');
        window.clearTimeout(reviewCopyTimer.current);
        // Neither copy route worked: the link stays on screen, selected, in a
        // field beside the button (a tooltip cannot be selected), until the
        // field loses focus.
        if (copied) reviewCopyTimer.current = window.setTimeout(() => setReviewCopy(''), 2000);
    };
    // Why the page is not whole (a place without audio, the last publish
    // failing); the sentence comes from the backend ready to read.
    const reviewError = result?.review_page_error ? String(result.review_page_error) : '';
    const autoExportError = !larkDocUrl && result?.lark_error ? String(result.lark_error) : '';
    // Two different things shared one pill. A note that failed is 笔记没生成; a
    // note the task was never asked to write (skipped, or no model key) is not
    // a fault, and the records card already says 只有转录稿 / 已跳过 for it
    // (2026-12-01). Both still take the reader to the 写笔记 button.
    const noteFailed = !!result && !hasEditableSummary && (result.summary_status === 'failed' || !!result.summary_error);
    const noteSkipped = !!result && !hasEditableSummary && !noteFailed && !!result.summary_skipped;
    const noteGoneLabel = lang === 'zh' ? (noteFailed ? '笔记没生成' : '还没有笔记') : 'No note yet';
    const resumeLabel = taskResume.offer
        ? `${taskResume.offer.sentence.replace(/[。.]$/, '')}${lang === 'zh' ? '，' : ': '}${taskResume.resuming ? (lang === 'zh' ? '正在入队…' : 'queuing…') : taskResume.offer.label}`
        : '';
    const headerStatus = cutFileUnavailable
        ? {tone: 'error', label: lang === 'zh' ? '剪后文件读不到了，重新处理' : 'The cut file cannot be read: process again', onClick: handleRetranscribe}
        // A stopped task, or a step that failed, comes first: the task is not
        // finished until it is carried on.
        // A failed note is the exception: its fix is the 写笔记 button below,
        // which lets the reader pick how to write it (2026-12-04 review, B3).
        : taskResume.offer && !(noteFailed && taskResume.offer.kind === 'redo' && taskResume.offer.step === 'note')
            ? {tone: 'ask', label: resumeLabel, onClick: taskResume.resuming ? null : taskResume.resume}
        : cutJudgeCount > 0
            ? {tone: 'ask', label: lang === 'zh' ? `剪辑有 ${cutJudgeCount} 处需要你判断` : `${cutJudgeCount} cut decision${cutJudgeCount === 1 ? '' : 's'} need your call`, onClick: () => setCutReviewOpen(true)}
            : noteBeingWritten
                ? {tone: 'busy', label: lang === 'zh' ? '写笔记中' : 'Writing the note', onClick: null}
                : noteFailed || noteSkipped
                    ? {tone: 'ask', label: noteGoneLabel, onClick: () => { writeNoteButtonRef.current?.scrollIntoView({block: 'center'}); writeNoteButtonRef.current?.focus(); }}
                    : autoExportError
                        // Nothing on this page redoes the export; the reason is on hover.
                        ? {tone: 'error', label: lang === 'zh' ? '自动导出到飞书没成功' : 'The automatic Feishu export failed', title: autoExportError, onClick: null}
                        : null;
    return (
        <div data-testid="editor-header" className="flex h-10 shrink-0 items-center gap-3">
            <nav className="flex min-w-0 items-center gap-1.5 text-[13px] leading-none">
                <Link to="/agent" className="shrink-0 font-semibold text-[#666] hover:text-[#111111] dark:text-white/60 dark:hover:text-white">
                    {lang === 'zh' ? '处理记录' : 'Records'}
                </Link>
                <span className="shrink-0 text-[#b4b4b4] dark:text-white/30">/</span>
                <h1 className="min-w-0 truncate text-[13px] font-extrabold text-[#111111] dark:text-white" title={rawEditorTitle}>
                    {rawEditorTitle}
                </h1>
            </nav>
            {headerStatus && (
                <button
                    type="button"
                    data-testid="editor-header-status"
                    title={headerStatus.title || undefined}
                    onClick={headerStatus.onClick}
                    disabled={!headerStatus.onClick}
                    className={statusButton(headerStatus.tone === 'error' ? 'error' : headerStatus.tone === 'busy' ? 'busy' : 'warning')}
                >
                    {headerStatus.tone === 'busy'
                        ? <SvgIcon name="sync" className="text-[13px] animate-spin"/>
                        : <AlertCircle className="size-3.5" strokeWidth={2.15}/>}
                    {headerStatus.label}
                </button>
            )}
            <div className="ml-auto flex shrink-0 items-center gap-1.5">
                {/* The Feishu document this note was exported to, when there is one. */}
                {larkDocUrl && (
                    <a
                        href={larkDocUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="lark-export-link"
                        aria-label={lang === 'zh' ? '打开飞书文档' : 'Open the Feishu document'}
                        title={`${lang === 'zh' ? '打开飞书文档' : 'Open the Feishu document'}：${larkDocTitle}`}
                        className={button('secondary', 'sm')}
                    >
                        <SvgIcon name="open_in_new" className="text-base"/>
                        <span className={labelWidth}>{lang === 'zh' ? '飞书' : 'Feishu'}</span>
                    </a>
                )}
                {reviewUrl && (
                    <button
                        type="button"
                        data-testid="review-page-link"
                        onClick={copyReviewLink}
                        aria-label={lang === 'zh' ? '复制存疑核对页的链接' : 'Copy the review page link'}
                        title={[
                            lang === 'zh'
                                ? '复制存疑核对页的链接，到手机上打开'
                                : 'Copy the review page link and open it on the phone',
                            reviewUrl,
                            reviewError,
                        ].filter(Boolean).join('\n')}
                        className={button('secondary', 'sm')}
                    >
                        <SvgIcon name="graphic_eq" className="text-base"/>
                        <span aria-live="polite" className={reviewCopy ? '' : labelWidth}>
                            {reviewCopy === 'copied'
                                ? (lang === 'zh' ? '已复制，手机上打开' : 'Copied: open on the phone')
                                : reviewCopy === 'failed'
                                    ? (lang === 'zh' ? '没复制上' : 'Copy failed')
                                    : (lang === 'zh' ? '存疑核对' : 'Review page')}
                        </span>
                    </button>
                )}
                {reviewUrl && reviewCopy === 'failed' && (
                    <input
                        readOnly
                        autoFocus
                        data-testid="review-page-link-field"
                        aria-label={lang === 'zh' ? '存疑核对页的链接，手动复制' : 'Review page link, copy it by hand'}
                        value={reviewUrl}
                        onFocus={(event) => event.target.select()}
                        onBlur={() => setReviewCopy('')}
                        className="h-7 w-56 rounded-[10px] border border-[#e5e5e5] bg-white px-2 text-[12px] text-[#111111] dark:border-white/15 dark:bg-white/5 dark:text-white"
                    />
                )}
                {activeTaskId && hasEditableSummary && study ? <StudiedControl lang={lang} study={study}/> : null}
                {activeTaskId ? (
                    <button
                        type="button"
                        data-testid="editor-pin"
                        onClick={togglePin}
                        disabled={pinBusy}
                        aria-pressed={activeTaskPinned}
                        aria-label={activeTaskPinned ? (lang === 'zh' ? '取消置顶' : 'Unpin') : (lang === 'zh' ? '置顶到处理记录最前面' : 'Pin to the top of records')}
                        title={pinError || (activeTaskPinned ? (lang === 'zh' ? '已置顶，点一下取消' : 'Pinned. Click to unpin') : (lang === 'zh' ? '置顶到处理记录最前面' : 'Pin to the top of records'))}
                        className={button('secondary', 'sm')}
                    >
                        <Pin className={`size-4 ${activeTaskPinned ? 'fill-current' : ''}`} strokeWidth={2.15}/>
                        <span className={labelWidth}>
                            {activeTaskPinned ? (lang === 'zh' ? '已置顶' : 'Pinned') : (lang === 'zh' ? '置顶' : 'Pin')}
                        </span>
                    </button>
                ) : null}
                <OutputFolderLine taskId={activeTaskId} result={result} lang={lang} compact labelled/>
            </div>
        </div>
    );
};

export default EditorHeader;
