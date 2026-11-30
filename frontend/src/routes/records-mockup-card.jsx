// One record card in the proposed shape (docs/任务卡/2026-11-30-处理记录样机.md):
//
//   line 1  the title from the far left, and on the right only what is a
//           place or a state: pin, studied, the status, the folder, 更多
//   line 2  plain text, one sentence of facts joined by "·": time, length,
//           size, what the cut did, what the note is
//   line 3  only for a record that needs a decision now: one line and the
//           action. Nothing historical goes here (that stays on the
//           processing steps), and a problem already named by the status is
//           not said a second time in line 2.
//
// It is a mockup: the status is read through the page's own taskOutcome, but
// nothing here is wired into agent-tasks-card.jsx, which still serves the page.
import {CheckCheck, FolderOpen, MoreHorizontal, Pin} from 'lucide-react';
import {fmtCharCount} from '../lib/format.js';
import {isPinnedJob, isStudiedJob} from '../lib/jobMappers.js';
import {noteCharsOf, taskOutcome} from '../lib/taskState.js';
import {iconButton, linkButton, statusButton, textButton} from '../lib/ui.js';
import {debreathTile, formatTaskDateTime, sizeAndLengthLabel} from './agent-tasks-labels.js';

// The status's colour, from the outcome's tone (lib/taskState.js). A finished
// record with nothing wrong has none.
const STATUS_TONE = {warn: 'warning', failed: 'error', live: 'busy'};
// A status that is only news (a record still working, one the user stopped):
// its colour, and nothing that looks clickable.
const STATUS_TEXT = {
    warn: 'text-[#8a5a00] dark:text-[#fdb022]',
    failed: 'text-red-700 dark:text-red-300',
    live: 'text-blue-700 dark:text-blue-200',
};

// What the note is, in the three states the contract names: its length, 已跳过
// or 未生成. Never 等处理 for a record that is finished.
const noteFact = (job, lang) => {
    const zh = lang === 'zh';
    const chars = noteCharsOf(job);
    const label = zh ? '笔记' : 'Note';
    if (chars) return `${label} ${fmtCharCount(chars, lang)}`;
    const result = job?.result || {};
    if (result.summary_skipped || result.summary_skipped_reason) {
        return `${label} ${zh ? '已跳过' : 'skipped'}`;
    }
    return `${label} ${zh ? '未生成' : 'not written'}`;
};

// Line 2's facts, in one sentence. A cut that failed is left out: the status
// already says 没去成气口, and saying 剪掉 没成功 here would be the same
// problem twice. debreathTile already says 剪掉 … or 未剪 …, so its value goes
// in as it is.
const factLine = (job, lang, outcome) => {
    const parts = [formatTaskDateTime(job?.updated_at || job?.created_at, lang)];
    const sizeAndLength = sizeAndLengthLabel(job, lang);
    if (sizeAndLength) parts.push(sizeAndLength);
    if (outcome.kind !== 'cut_failed') {
        const cut = debreathTile(job, lang);
        parts.push(cut.hint ? `${cut.value}（${cut.hint}）` : cut.value);
    }
    parts.push(noteFact(job, lang));
    return parts.join(' · ');
};

// Line 3: what the person can do now, for the two records that need it. The
// cut that asked about places (kind 'judge') is not here: its status is the
// next step and opens them.
const NEXT_STEP = {
    cut_failed: {
        sentence: {zh: '剪后视频没导出成功，原片和转录稿都还在。', en: 'The cut video did not render; the original and its transcript are intact.'},
        action: {zh: '重新剪', en: 'Cut again'},
    },
    transcript_only: {
        sentence: {zh: '这次没有填模型 Key，笔记没写。', en: 'No model key was set, so the note was skipped.'},
        action: {zh: '去设置填 Key', en: 'Add a key in Settings'},
    },
};

const RecordsMockupCard = ({job, lang = 'zh', onAction}) => {
    const zh = lang === 'zh';
    const outcome = taskOutcome(job, lang);
    const pinned = isPinnedJob(job);
    const studied = isStudiedJob(job);
    const title = job?.metadata?.display_title || job?.result?.filename || job?.source_filename || '';
    const next = NEXT_STEP[outcome.kind] || null;
    // The status is the next step, so it is a button where there is one; a
    // record still working says so and is not clickable.
    const statusIsAction = ['judge', 'cut_failed', 'transcript_only', 'step_failed', 'no_note'].includes(outcome.kind);
    const statusLabel = outcome.label;
    const statusToneName = STATUS_TONE[outcome.tone] || 'warning';
    return (
        <article
            data-testid="mockup-card"
            data-outcome={outcome.kind}
            className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 dark:border-white/[0.10] dark:bg-white/[0.055]"
        >
            <div className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-4 gap-y-1.5">
                <h2 className="col-start-1 row-start-1 min-w-0 font-headline text-[15px] font-extrabold leading-[22px] text-[#111111] dark:text-white" title={title}>
                    <button type="button" onClick={() => onAction?.('open', job)} className={`${textButton} line-clamp-2 break-words`}>
                        {title}
                    </button>
                </h2>
                <div className="col-start-2 row-start-1 flex items-center gap-1.5">
                    {pinned ? (
                        <span data-testid="mockup-pinned" title={zh ? '已置顶' : 'Pinned'} className="inline-flex shrink-0 text-[#85868c] dark:text-white/50">
                            <Pin className="size-4" strokeWidth={2.15} aria-label={zh ? '已置顶' : 'Pinned'}/>
                        </span>
                    ) : null}
                    {studied ? (
                        <span data-testid="mockup-studied" title={zh ? '已学完' : 'Studied'} className="inline-flex shrink-0 text-[#85868c] dark:text-white/50">
                            <CheckCheck className="size-4" strokeWidth={2.15} aria-label={zh ? '已学完' : 'Studied'}/>
                        </span>
                    ) : null}
                    {outcome.kind === 'done' || outcome.kind === 'downloaded' ? null : statusIsAction ? (
                        <button
                            type="button"
                            data-testid="mockup-status"
                            onClick={() => onAction?.(outcome.kind === 'judge' ? 'judge' : outcome.kind, job)}
                            className={statusButton(statusToneName)}
                        >
                            {statusLabel}
                        </button>
                    ) : (
                        // Not an action: no border and no fill, only the colour
                        // of the state. Only what can be clicked is drawn as one.
                        <span data-testid="mockup-status" className={`whitespace-nowrap text-[12px] font-bold ${STATUS_TEXT[outcome.tone] || STATUS_TEXT.warn}`}>
                            {statusLabel}
                        </span>
                    )}
                    <button
                        type="button"
                        aria-label={zh ? '打开文件夹' : 'Open folder'}
                        title={zh ? '打开文件夹' : 'Open folder'}
                        onClick={() => onAction?.('folder', job)}
                        className={iconButton()}
                    >
                        <FolderOpen className="size-4" strokeWidth={2.15}/>
                    </button>
                    <button
                        type="button"
                        aria-label={zh ? '更多' : 'More'}
                        title={zh ? '更多' : 'More'}
                        onClick={() => onAction?.('menu', job)}
                        className={iconButton()}
                    >
                        <MoreHorizontal className="size-4" strokeWidth={2.15}/>
                    </button>
                </div>
                <p data-testid="mockup-facts" className="col-start-1 row-start-2 min-w-0 text-[12px] font-semibold leading-5 text-[#85868c] dark:text-white/50">
                    {factLine(job, lang, outcome)}
                </p>
            </div>
            {next ? (
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                    <span className="min-w-0 break-words">{zh ? next.sentence.zh : next.sentence.en}</span>
                    <button
                        type="button"
                        data-testid="mockup-next-action"
                        onClick={() => onAction?.(outcome.kind === 'cut_failed' ? 'recut' : 'settings', job)}
                        className={`shrink-0 ${linkButton('blue', 'sm')}`}
                    >
                        {zh ? next.action.zh : next.action.en}
                    </button>
                </div>
            ) : null}
        </article>
    );
};

export default RecordsMockupCard;
