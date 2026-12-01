// One record card in the proposed shape (docs/任务卡/2026-11-30-处理记录样机.md):
//
//   line 1  the title from the far left, and on the right only what is a
//           place or a state: pin, studied, the status, the folder, 更多
//   line 2  plain text, one sentence of facts joined by "·": time, length,
//           size, what the cut did, what the note is
//   line 3  only while the task waits for the user's agent to judge the cut,
//           where the person can end the wait themselves. A finished record
//           that failed (no cut, no note) stays two lines: the status says
//           what is wrong, and what can be done about it lives where the
//           status leads — the processing steps or the settings.
//
// It is a mockup: the title and the status come from the page's own
// jobDisplayTitle and taskOutcome, but nothing here is wired into
// agent-tasks-card.jsx, which still serves the page.
import {CheckCheck, FolderOpen, MoreHorizontal, Pin} from 'lucide-react';
import {AGENT_CUT_TAKE_OVER, AGENT_CUT_WAIT_SENTENCE} from '../components/AgentCutWait.jsx';
import {fmtCharCount} from '../lib/format.js';
import {isPinnedJob, isStudiedJob, jobDisplayTitle} from '../lib/jobMappers.js';
import {noteCharsOf, taskOutcome} from '../lib/taskState.js';
import {iconButton, linkButton, statusButton, textButton} from '../lib/ui.js';
import {debreathTile, formatTaskDateTime, sizeAndLengthLabel} from './agent-tasks-labels.js';

// The status's colour, from the outcome's tone (lib/taskState.js). A finished
// record with nothing wrong has none.
const STATUS_TONE = {warn: 'warning', failed: 'error', live: 'busy'};

// Where a clickable status leads, and what the person finds there. The reason
// a finished task lost its cut or its note belongs there, not on a third line
// of the list: it answers "what do I do now", so the step that does it says it.
const STATUS_DESTINATION = {
    judge: {action: 'judge'},
    cut_failed: {
        action: 'steps',
        detail: {zh: '剪后视频没导出成功，原片和转录稿都还在。', en: 'The cut video did not render; the original and its transcript are intact.'},
    },
    transcript_only: {
        action: 'settings',
        detail: {zh: '这次没有填模型 Key，笔记没写。', en: 'No model key was set, so the note was skipped.'},
    },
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

// Line 2's facts, as parts of one sentence. A cut that failed is left out: the status
// already says 没去成气口, and saying 剪掉 没成功 here would be the same
// problem twice. A cut still waiting for the agent is left out for the same
// reason (debreathTile's words for it are the status). Otherwise the tile's
// own words go in as they are (剪掉 6 分 12 秒).
const factLine = (job, lang, {cutFailed = false, agentWaiting = false} = {}) => {
    const parts = [formatTaskDateTime(job?.updated_at || job?.created_at, lang)];
    const sizeAndLength = sizeAndLengthLabel(job, lang);
    if (sizeAndLength) parts.push(sizeAndLength);
    if (!cutFailed && !agentWaiting) {
        const cut = debreathTile(job, lang);
        parts.push(cut.hint ? `${cut.value}（${cut.hint}）` : cut.value);
    }
    parts.push(noteFact(job, lang));
    return parts;
};

const RecordsMockupCard = ({job, lang = 'zh', onAction}) => {
    const zh = lang === 'zh';
    const outcome = taskOutcome(job, lang);
    // The one state the list keeps a line and a button for: the task stopped
    // for the user's own agent to judge the cut (components/AgentCutWait.jsx).
    const agentWaiting = job?.result?.agent_cut?.status === 'waiting';
    const pinned = isPinnedJob(job);
    const studied = isStudiedJob(job);
    const title = jobDisplayTitle(job, lang);
    const destination = STATUS_DESTINATION[outcome.kind] || null;
    // 等你的 agent 判断 is news, not a next step — the step is the button on
    // line 3 — so this status is drawn without a border and cannot be clicked.
    // A finished record with nothing wrong has no status at all, the same rule
    // as the page's card.
    const quiet = outcome.kind === 'done' || outcome.kind === 'downloaded';
    const status = agentWaiting
        ? {label: zh ? '等你的 agent 判断' : 'Waiting for your agent', tone: 'warn', destination: null}
        : {label: quiet ? '' : outcome.label, tone: outcome.tone, destination};
    const factParts = factLine(job, lang, {cutFailed: outcome.kind === 'cut_failed', agentWaiting});
    const finish = (action, detail = '') => onAction?.(action, job, detail);
    return (
        <article
            data-testid="mockup-card"
            data-outcome={agentWaiting ? 'agent_wait' : outcome.kind}
            className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 dark:border-white/[0.10] dark:bg-white/[0.055]"
        >
            <div className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-x-4 gap-y-1.5">
                <h2 className="col-start-1 row-start-1 min-w-0 font-headline text-[15px] font-extrabold leading-[22px] text-[#111111] dark:text-white" title={title}>
                    <button type="button" onClick={() => finish('open')} className={`${textButton} line-clamp-2 break-words`}>
                        {title}
                    </button>
                </h2>
                <div className="col-start-2 row-start-1 flex items-center gap-1.5">
                    {/* The pin is a button that also carries the state: dark and
                        filled when pinned, an outline when not. */}
                    <button
                        type="button"
                        data-testid="mockup-pin"
                        aria-pressed={pinned}
                        aria-label={pinned ? (zh ? '取消置顶' : 'Unpin') : (zh ? '置顶' : 'Pin to top')}
                        title={pinned ? (zh ? '取消置顶' : 'Unpin') : (zh ? '置顶' : 'Pin to top')}
                        onClick={() => finish('pin')}
                        className={iconButton()}
                    >
                        <Pin className="size-4" strokeWidth={2.15} fill={pinned ? 'currentColor' : 'none'}/>
                    </button>
                    {studied ? (
                        <span data-testid="mockup-studied" title={zh ? '已学完' : 'Studied'} className="inline-flex shrink-0 text-[#85868c] dark:text-white/50">
                            <CheckCheck className="size-4" strokeWidth={2.15} aria-label={zh ? '已学完' : 'Studied'}/>
                        </span>
                    ) : null}
                    {!status.label ? null : status.destination ? (
                        <button
                            type="button"
                            data-testid="mockup-status"
                            onClick={() => finish(status.destination.action, zh ? status.destination.detail?.zh : status.destination.detail?.en)}
                            className={statusButton(STATUS_TONE[status.tone] || 'warning')}
                        >
                            {status.label}
                        </button>
                    ) : (
                        // Not an action: no border and no fill, only the colour
                        // of the state. Only what can be clicked is drawn as one.
                        <span data-testid="mockup-status" className="whitespace-nowrap text-[12px] font-bold text-[#8a5a00] dark:text-[#fdb022]">
                            {status.label}
                        </span>
                    )}
                    <button
                        type="button"
                        aria-label={zh ? '打开文件夹' : 'Open folder'}
                        title={zh ? '打开文件夹' : 'Open folder'}
                        onClick={() => finish('folder')}
                        className={iconButton()}
                    >
                        <FolderOpen className="size-4" strokeWidth={2.15}/>
                    </button>
                    <button
                        type="button"
                        aria-label={zh ? '更多' : 'More'}
                        title={zh ? '更多' : 'More'}
                        onClick={() => finish('menu')}
                        className={iconButton()}
                    >
                        <MoreHorizontal className="size-4" strokeWidth={2.15}/>
                    </button>
                </div>
                {/* One sentence, broken only between facts: each fact keeps
                    its own words together, or 笔记 15460 字 split at 字. */}
                <p data-testid="mockup-facts" className="col-start-1 row-start-2 min-w-0 text-[12px] font-semibold leading-5 text-[#85868c] dark:text-white/50">
                    {factParts.map((part, index) => (
                        <span key={part} className="whitespace-nowrap">
                            {part}{index < factParts.length - 1 ? ' · ' : ''}
                        </span>
                    ))}
                </p>
            </div>
            {agentWaiting ? (
                <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                    <span className="min-w-0 break-words">{AGENT_CUT_WAIT_SENTENCE}</span>
                    <button
                        type="button"
                        data-testid="mockup-next-action"
                        onClick={() => finish('takeover')}
                        className={`shrink-0 ${linkButton('blue', 'sm')}`}
                    >
                        {AGENT_CUT_TAKE_OVER}
                    </button>
                </div>
            ) : null}
        </article>
    );
};

export default RecordsMockupCard;
