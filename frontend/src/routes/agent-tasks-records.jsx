// The records page's filter bar (filters, live counts, title search) and the
// list under it (loading, empty and no-match states, the cards).
import {isOpenProblemRecord, normalizeTaskState, TASK_STATE_FAILED, TASK_STATE_CANCELLED, markBackendJob} from '../lib/taskState.js';
import {useApi} from '../app/shared.jsx';
import {useApp} from '../app/AppContext.jsx';
import {taskStateRow} from '../lib/jobMappers.js';
import {Fragment, useState} from 'react';
import {Link} from 'react-router-dom';
import {ChevronDown, ChevronRight, History, LoaderCircle, Plus, Search} from 'lucide-react';
import {button, chip, linkButton} from '../lib/ui.js';
import SelectField from '../components/SelectField.jsx';
import AgentTaskCard from './agent-tasks-card.jsx';
import {taskIdForJob} from './agent-tasks-jobs.js';
import {RECORD_FILTERS} from './agent-tasks-list.js';

const choiceOptions = (choices, lang) => choices.map((item) => ({value: item.id, label: lang === 'zh' ? item.zh : item.en}));

export const RecordsToolbar = ({lang, loading, filter, setFilter, filterCounts, runningCount, queuedCount, query, setQuery,
    source, setSource, length, setLength, sourceChoices = [], lengthChoices = []}) => (
    <section className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-center sm:justify-between">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={lang === 'zh' ? '筛选' : 'Filter'}>
            {RECORD_FILTERS.map((item) => {
                const count = filterCounts[item.id];
                if (item.id !== 'all' && !count && filter !== item.id && !(item.id === 'notes' && filter === 'unread')) return null;
                if (item.id === 'unread') {
                    if (filter !== 'notes' && filter !== 'unread') return null;
                    return (
                        <label key={item.id} className="mx-1 flex cursor-pointer items-center gap-1 text-[12px]">
                            <input type="checkbox" checked={filter === 'unread'} onChange={(event) => setFilter(event.target.checked ? 'unread' : 'notes')}/>
                            {lang === 'zh' ? item.zh : item.en}
                        </label>
                    );
                }
                const active = filter === item.id || (item.id === 'notes' && filter === 'unread');
                return (
                    <button
                        key={item.id}
                        type="button"
                        aria-pressed={active}
                        onClick={() => setFilter(item.id)}
                        className={chip(active)}
                    >
                        {lang === 'zh' ? item.zh : item.en}
                        {loading && item.id === 'all' ? null : <span className="tabular-nums opacity-70">{count}</span>}
                    </button>
                );
            })}
            {runningCount + queuedCount > 0 ? (
                <span data-testid="live-summary" className="ml-1 inline-flex items-center gap-1.5 text-[12px] font-extrabold text-blue-700 dark:text-blue-200">
                    <LoaderCircle className="size-3.5 animate-spin" strokeWidth={2.15}/>
                    {lang === 'zh'
                        ? [runningCount ? `${runningCount} 个在处理` : '', queuedCount ? `${queuedCount} 个排队` : ''].filter(Boolean).join(' · ')
                        : [runningCount ? `${runningCount} running` : '', queuedCount ? `${queuedCount} queued` : ''].filter(Boolean).join(' · ')}
                </span>
            ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
            {sourceChoices.length > 2 || source !== 'all' ? (
                <SelectField
                    id="records-source"
                    label={lang === 'zh' ? '来源' : 'Source'}
                    size="sm"
                    value={source}
                    options={choiceOptions(sourceChoices, lang)}
                    onChange={setSource}
                />
            ) : null}
            {lengthChoices.length > 2 || length !== 'all' ? (
                <SelectField
                    id="records-length"
                    label={lang === 'zh' ? '时长' : 'Length'}
                    size="sm"
                    value={length}
                    options={choiceOptions(lengthChoices, lang)}
                    onChange={setLength}
                />
            ) : null}
            <label className="relative block min-w-0 max-w-full sm:w-64">
                <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-[#9a9ba0]" strokeWidth={2.15}/>
                <input
                    type="search"
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder={lang === 'zh' ? '搜标题、文件名或笔记开头' : 'Title, file or note opening'}
                    className="h-8 w-full rounded-[10px] border border-[#dedada] bg-white pl-9 pr-3 text-[13px] font-semibold text-[#111111] outline-none placeholder:text-[#a2a3a8] focus:border-[#111111] dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-white dark:focus:border-white/40"
                />
            </label>
        </div>
    </section>
);

const QuietGroup = ({testId, label, hint, open, setOpen, jobs, lang, queueAheadName, retryError, highlightTaskId, busy, cardHandlers}) => (
    <div data-testid={testId}>
        <p className="mt-3 flex flex-wrap items-center gap-x-2 px-1 pt-2 text-[12px] font-bold text-[#85868c] dark:text-white/50">
            <button
                type="button"
                aria-expanded={open}
                onClick={() => setOpen(!open)}
                className={linkButton('muted', 'sm')}
            >
                {open ? <ChevronDown className="mr-0.5 inline size-3.5" strokeWidth={2.15}/> : <ChevronRight className="mr-0.5 inline size-3.5" strokeWidth={2.15}/>}
                {label}
            </button>
            <span className="font-semibold">{hint}</span>
        </p>
        {open ? jobs.map((job) => (
            <Fragment key={taskIdForJob(job)}>
                <AgentTaskCard
                    job={job}
                    lang={lang}
                    aheadName={queueAheadName(job)}
                    retryError={retryError?.taskId === taskIdForJob(job) ? retryError.message : ''}
                    highlighted={!!highlightTaskId && highlightTaskId === taskIdForJob(job)}
                    {...busy}
                    {...cardHandlers}
                />
            </Fragment>
        )) : null}
    </div>
);

const failed = (job) => [TASK_STATE_FAILED, TASK_STATE_CANCELLED].includes(normalizeTaskState(job));

function FailureGroup({jobs, lang, confirm, render}) {
    const zh = lang === 'zh';
    const {markProblemDismissed} = useApi();
    const {ingestJobs} = useApp();
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const open = jobs.filter(isOpenProblemRecord);
    const dismiss = async () => {
        if (!await confirm({title: zh ? `忽略这 ${open.length} 条失败或取消的任务？` : `Dismiss ${open.length} tasks?`, message: zh ? '保留记录和文件，可从更多菜单放回「有问题」。' : 'Records and files are kept.', confirmLabel: zh ? '忽略' : 'Dismiss', tone: 'primary'})) return;
        setBusy(true); setError('');
        try {
            for (const job of open) {
                const updated = await markProblemDismissed(taskIdForJob(job), true);
                ingestJobs([taskStateRow(markBackendJob(updated))]);
            }
        } catch (err) { setError(err.message); }
        finally { setBusy(false); }
    };
    return <details className="space-y-2">
        <summary className="cursor-pointer py-3 text-[13px] font-semibold">{zh ? '失败或取消' : 'Failed or cancelled'} {jobs.length}</summary>
        {!!open.length && <button type="button" className={button('secondary','sm')} disabled={busy} onClick={dismiss}>{zh ? '批量忽略' : 'Dismiss all'} {open.length}</button>}
        {error && <p role="alert">{error}</p>}
        {jobs.map(render)}
    </details>;
}

export const RecordsList = ({confirm, foldFailures, lang, loading, displayJobs, visibleJobs, queueUploadJob, pinnedStartTaskId, restStartTaskId, courseStarts, queueAheadName, retryError, highlightTaskId, busy, cardHandlers, chatUseJobs = [], chatUseOpen = false, setChatUseOpen = () => {}, quietJobs = [], quietOpen = false, setQuietOpen = () => {}}) => {
    const hidden = foldFailures ? visibleJobs.filter(failed) : [];
    const render = (job) => (
            <Fragment key={taskIdForJob(job)}>
            {pinnedStartTaskId && pinnedStartTaskId === taskIdForJob(job) ? (
                <h2 className="px-1 text-[16px] font-bold text-[#111111] dark:text-white">{lang === 'zh' ? '正在学' : 'Learning'}</h2>
            ) : null}
            {restStartTaskId && restStartTaskId === taskIdForJob(job) ? (
                <p data-testid="records-after-pinned" className="px-1 pt-3 text-[15px] font-bold text-[#57585d] dark:text-white/80">
                    {lang === 'zh' ? '其余记录' : 'Other records'}
                </p>
            ) : null}
            {courseStarts?.has(taskIdForJob(job)) ? (
                <p data-testid="records-course" className="px-1 pt-3 text-[15px] font-bold text-[#57585d] dark:text-white/80">
                    {courseStarts.get(taskIdForJob(job))}
                </p>
            ) : null}
            <AgentTaskCard
                job={job}
                lang={lang}
                aheadName={queueAheadName(job)}
                retryError={retryError?.taskId === taskIdForJob(job) ? retryError.message : ''}
                highlighted={!!highlightTaskId && highlightTaskId === taskIdForJob(job)}
                {...busy}
                {...cardHandlers}
            />
            </Fragment>
    );
    return (
    <section className="space-y-2">
        {loading && !displayJobs.length && !queueUploadJob && (
            <div className="flex h-48 items-center justify-center rounded-[16px] border border-[#e4e0e0] bg-white text-sm font-semibold text-[#676970] dark:border-white/[0.10] dark:bg-white/[0.055] dark:text-white/60">
                <LoaderCircle className="mr-2 size-4 animate-spin" strokeWidth={2.15}/>
                {lang === 'zh' ? '正在读取处理记录…' : 'Loading records…'}
            </div>
        )}
        {!loading && displayJobs.length === 0 && !queueUploadJob && (
            <div className="rounded-[16px] border border-[#e4e0e0] bg-white p-8 text-center dark:border-white/[0.10] dark:bg-white/[0.055]">
                <History className="mx-auto size-9 text-[#85868c] dark:text-white/45" strokeWidth={2.15}/>
                <h2 className="mt-3 font-headline text-[18px] font-extrabold text-[#111111] dark:text-white">
                    {lang === 'zh' ? '当前没有处理记录' : 'No processing records'}
                </h2>
                <p className="mx-auto mt-2 max-w-[54ch] text-[13px] font-semibold leading-5 text-[#676970] dark:text-white/60">
                    {lang === 'zh' ? '开始一个新任务后，处理进度会直接作为记录显示在这里。' : 'Start a task and its processing record will appear here.'}
                </p>
                <div className="mt-5 flex flex-wrap justify-center gap-2">
                    <Link to="/media-text?mode=media" className={button('primary', 'lg')}>
                        <Plus className="size-4" strokeWidth={2.15}/>
                        {lang === 'zh' ? '开始处理' : 'Start'}
                    </Link>
                </div>
            </div>
        )}
        {displayJobs.length > 0 && visibleJobs.length === 0 && !chatUseJobs.length && !quietJobs.length && (
            <p className="rounded-[16px] border border-dashed border-[#dedada] bg-white px-4 py-8 text-center text-[13px] font-semibold text-[#85868c] dark:border-white/[0.12] dark:bg-white/[0.04] dark:text-white/50">
                {lang === 'zh' ? '没有符合的记录。' : 'No matching records.'}
            </p>
        )}
        {(hidden.length ? visibleJobs.filter((job) => !failed(job)) : visibleJobs).map(render)}
        {!!hidden.length && <FailureGroup jobs={hidden} lang={lang} confirm={confirm} render={render}/>}
        {/* Clips the user only wanted read in the conversation, and tasks that
            only produce a transcript or a download: out of every filter and
            count above, kept here so nothing is lost. */}
        {chatUseJobs.length ? (
            <QuietGroup
                testId="records-chat-use"
                label={lang === 'zh' ? `对话里用的 ${chatUseJobs.length} 条` : `${chatUseJobs.length} used in a conversation`}
                hint={lang === 'zh' ? '只在对话里用，不占处理记录' : 'Kept out of the records above'}
                open={chatUseOpen}
                setOpen={setChatUseOpen}
                jobs={chatUseJobs}
                lang={lang}
                queueAheadName={queueAheadName}
                retryError={retryError}
                highlightTaskId={highlightTaskId}
                busy={busy}
                cardHandlers={cardHandlers}
            />
        ) : null}
        {quietJobs.length ? (
            <QuietGroup
                testId="records-quiet"
                label={lang === 'zh' ? `只转录或下载的 ${quietJobs.length} 条` : `${quietJobs.length} transcript or download only`}
                hint={lang === 'zh' ? '没让这里写笔记，不占处理记录' : 'No note was asked for here'}
                open={quietOpen}
                setOpen={setQuietOpen}
                jobs={quietJobs}
                lang={lang}
                queueAheadName={queueAheadName}
                retryError={retryError}
                highlightTaskId={highlightTaskId}
                busy={busy}
                cardHandlers={cardHandlers}
            />
        ) : null}
    </section>
);
};
