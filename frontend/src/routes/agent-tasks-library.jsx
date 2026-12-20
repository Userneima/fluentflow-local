import {lazy, Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {BookOpen, Check, MoreHorizontal, Pin, Search, SlidersHorizontal} from 'lucide-react';
import {API_BASE, apiFetch, isPinnedJob, isStudiedJob, useApi} from '../app/shared.jsx';
import {DropdownMenu} from '../app/DropdownMenu.jsx';
import {useApp} from '../app/AppContext.jsx';
import SelectField from '../components/SelectField.jsx';
import OutputFolderLine from '../components/OutputFolderLine.jsx';
import {button, iconButton, surfaceCard, textButton} from '../lib/ui.js';
import {fmtDuration, fmtTime} from '../lib/format.js';
import {markBackendJob} from '../lib/taskState.js';
import {askReviewNotes} from '../lib/askReviewNotes.js';
import {taskStateRow} from '../lib/jobMappers.js';
import {normalizeRows, sectionAt} from '../lib/noteFollow.js';
import {playbackPositionKey, readPlaybackPosition} from '../lib/playbackPosition.js';
import {taskIdForJob as idOf} from './agent-tasks-jobs.js';
import TopicCards from './agent-tasks-topics.jsx';
import {adjacentId, topicGroups, learningLists, playLength, titleOf, courseOf} from './agent-tasks-learning.js';
import {playbackMediaChoice} from './editor-helpers.js';
import {FolderDialog, folderItems} from './agent-tasks-folder.jsx';

const ShortReader = lazy(() => import('./agent-tasks-reader.jsx'));
const tabs = [['long', '长视频', 'Long videos'], ['short', '短视频', 'Short videos'], ['studied', '学完的', 'Studied'], ['records', '全部记录', 'All records']];
const viewKey = 'fluentflow_learning_view';
function initialTab() {
    try {
        const saved = localStorage.getItem(viewKey);
        if (tabs.some(([key]) => key === saved)) return saved;
    } catch { /* storage is optional */ }
    return 'long';
}

function LastChapter({id, position, cut}) {
    const [chapter, setChapter] = useState('');
    useEffect(() => {
        let stale = false;
        setChapter('');
        apiFetch(`${API_BASE}/jobs/${encodeURIComponent(id)}/note/section-times`).then((r) => r.ok ? r.json() : null).then((table) => {
            if (stale || !table?.timeline || table.wanted === false || (table.timeline === 'debreath_media') !== cut) return;
            const rows = normalizeRows(table.sections);
            const active = sectionAt(position, rows);
            setChapter(rows.find((row) => row.id === active)?.heading || '');
        }).catch(() => {});
        return () => { stale = true; };
    }, [id, position, cut]);
    return chapter && <span className="truncate" title={chapter}>{chapter}</span>;
}

function Lesson({job, lang, actions, open, manage, mark, busy, short, selected, select, skipped}) {
    const zh = lang === 'zh';
    const id = idOf(job);
    const name = titleOf(job, lang);
    const pinned = !short && isPinnedJob(job) && !isStudiedJob(job);
    const course = courseOf(job, zh);
    const duration = playLength(job);
    const position = pinned ? readPlaybackPosition(playbackPositionKey(id), duration) : 0;
    const more = [
        ...folderItems(job, lang, manage),
        {label: zh ? '打开编辑器' : 'Open editor', onClick: () => actions.onOpenResult(job, {readNote: true})},
        {label: zh ? '处理过程' : 'Processing steps', onClick: () => actions.onOpenSteps(job)},
        ...(!short && !job.activity?.busy && id ? [{icon: 'delete', danger: true, label: zh ? '删除记录' : 'Delete record', onClick: () => actions.onDelete(job)}] : []),
        ...(short && !skipped ? [{label: zh ? '跳过' : 'Skip', onClick: () => mark([job], 'skip')}] : []),
        ...(isStudiedJob(job) ? [{label: zh ? '取消学完' : 'Mark unfinished', onClick: () => mark([job], 'undo')}] : []),
    ];
    return (
        <article id={`lesson-${id}`} className={`flex flex-wrap items-center gap-x-3 gap-y-2 px-4 ${pinned ? 'py-4' : 'py-3'}`}>
            {short && !skipped && <input type="checkbox" disabled={busy} checked={selected} onChange={select} aria-label={zh ? `选择 ${name}` : `Select ${name}`} className="size-4"/>}
            <div className="min-w-0 flex-1 max-[699px]:basis-4/5">
                <h3 className="text-[15px] font-semibold leading-6"><button type="button" onClick={open} title={name} className={`${textButton} line-clamp-2 break-words`}>{name}</button></h3>
                {pinned && (position > 0 || course !== name) && <div className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1 text-[12px] text-[#676970] dark:text-white/65">
                    {course !== name && <span className="truncate">{course}</span>}
                    {position > 0 && <>
                        <span>{zh ? '上次看到' : 'Last at'} {fmtTime(position)}</span>
                        <LastChapter id={id} position={position} cut={!!playbackMediaChoice(job.result)?.isCut}/>
                    </>}
                </div>}
            </div>
            <div className={`shrink-0 text-[12px] tabular-nums text-[#676970] dark:text-white/65 ${pinned ? 'w-36' : 'w-24'} max-[699px]:mr-auto max-[699px]:w-auto`}>
                {position > 0 && duration > position ? <>{zh ? '剩余' : 'Left'} {fmtDuration(duration - position, lang)}</> : duration > 0 ? fmtDuration(duration, lang) : null}
                {pinned && position > 0 && duration > 0 && <progress className="mt-1 block h-1 w-full overflow-hidden rounded-full appearance-none [&::-webkit-progress-bar]:bg-black/10 dark:[&::-webkit-progress-bar]:bg-white/20 [&::-webkit-progress-value]:bg-current" max={duration} value={position} aria-label={zh ? '播放进度' : 'Playback progress'}/>}
            </div>
            <div className="flex items-center gap-1">
                {short ? <button type="button" disabled={busy} onClick={() => mark([job], skipped ? 'restore' : 'done')} className={button('quiet','sm')}><Check className="size-4"/>{skipped ? (zh ? '放回待学' : 'Restore') : (zh ? '学完了' : 'Finish')}</button>
                    : <button type="button" onClick={open} className={button(pinned ? 'primary' : 'quiet','sm')}><BookOpen className="size-4"/>{pinned ? (zh ? '继续学习' : 'Continue') : (zh ? '看笔记' : 'Read')}</button>}
                {!short && <button type="button" aria-pressed={isPinnedJob(job)} aria-label={isPinnedJob(job) ? (zh ? '取消置顶' : 'Unpin') : (zh ? '置顶' : 'Pin')} title={isPinnedJob(job) ? (zh ? '取消置顶' : 'Unpin') : (zh ? '置顶' : 'Pin')} onClick={() => actions.onPin(job)} className={iconButton('quiet')}><Pin className="size-4" fill={isPinnedJob(job) ? 'currentColor' : 'none'}/></button>}
                {job.result?.output_folder?.path ? <OutputFolderLine taskId={id} result={job.result} lang={lang} compact/> : <span aria-hidden="true" className="w-7"/>}
                <DropdownMenu items={more} trigger={<button type="button" disabled={busy} aria-label={zh ? '更多' : 'More'} title={zh ? '更多' : 'More'} className={iconButton('quiet')}><MoreHorizontal className="size-4"/></button>}/>
            </div>
        </article>
    );
}

const rowsStyle = `${surfaceCard} divide-y divide-[#efeeee] dark:divide-white/10`;
export default function Library({jobs, lang, actions, live, loading, forceRecords, sources, loadJobs, onRecords, confirm, children}) {
    const zh = lang === 'zh';
    const {markStudied, updateRecord, writeReviewNote} = useApi();
    const {ingestJobs} = useApp();
    const [tab, setTab] = useState(() => forceRecords ? 'records' : initialTab());
    const [search, setSearch] = useState('');
    const [filters, setFilters] = useState(false);
    const [source, setSource] = useState('all');
    const [selected, setSelected] = useState([]);
    const [current, setCurrent] = useState('');
    const [continuous, setContinuous] = useState(false);
    const returnTo = useRef('');
    useLayoutEffect(() => {
        if (current || !returnTo.current) return;
        const row = document.getElementById(`lesson-${returnTo.current}`);
        returnTo.current = '';
        if (!row) return;
        const group = row.closest('details');
        if (group) group.open = true;
        row.scrollIntoView?.({block: 'center'});
    }, [current]);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [folder, manage] = useState(null);
    const marking = useRef(false);
    useEffect(() => { if (forceRecords) { setTab('records'); setCurrent(''); } }, [forceRecords]);
    const lists = useMemo(() => learningLists(jobs, lang, search, source), [jobs, lang, search, source]);
    const queue = lists.short;
    const picked = queue.filter((job) => selected.includes(idOf(job)));
    const active = queue.find((job) => idOf(job) === current);
    const {groups, singles, topics} = topicGroups(queue);
    const reading = continuous ? queue : topics.get(active?.study_topic?.title)?.jobs || singles;
    const next = adjacentId(reading, current, 1);
    const previous = adjacentId(reading, current, -1);
    const switchTab = (value) => {
        setTab(value); setSearch(''); setSource('all'); setFilters(false); setSelected([]); setError(''); setCurrent('');
        if (value === 'records') onRecords('all');
        try { localStorage.setItem(viewKey, value); } catch { /* optional */ }
    };
    const mark = async (items, action) => {
        if (marking.current) return;
        if (items.length > 1 && !await confirm({title: zh ? `将这 ${items.length} 条标为学完？` : `Finish ${items.length} clips?`, message: zh ? '可以在「学完的」里撤销。' : 'Undo in Studied.', confirmLabel: zh ? '学完了' : 'Finish'})) return;
        marking.current = true;
        setBusy(true); setError('');
        try {
            const offers = [];
            for (const job of items) {
                const updated = ['skip','restore'].includes(action)
                    ? await updateRecord(idOf(job), 'study-skip', {skip: action === 'skip'})
                    : await markStudied(idOf(job), action === 'done');
                if (!updated?.task_id) throw new Error(zh ? '更新失败' : 'Update failed');
                ingestJobs([taskStateRow(markBackendJob(updated))]);
                if (action === 'done' && updated.review_note_offer) offers.push(idOf(job));
            }
            setSelected([]);
            if (current) {
                if (!next && !previous) returnTo.current = current;
                setCurrent(next || previous);
            }
            await askReviewNotes(offers, {lang, confirm, writeReviewNote, ingestJobs});
        } catch (err) {
            setError(err.message);
        } finally { marking.current = false; setBusy(false); }
    };
    if (active && tab === 'short') return <Suspense fallback={null}><ShortReader key={current} job={active} lang={lang} count={queue.length} previous={previous} next={next} onSelect={(id) => { if (!id) returnTo.current = current; setCurrent(id); }} busy={busy} error={error} onMark={(action) => mark([active], action)}/></Suspense>;
    const lesson = (job, skipped = false) => <Lesson key={idOf(job)} job={job} lang={lang} busy={busy} actions={actions} manage={manage} mark={mark}
        short={tab === 'short'} skipped={skipped} selected={selected.includes(idOf(job))}
        select={() => setSelected((ids) => ids.includes(idOf(job)) ? ids.filter((id) => id !== idOf(job)) : [...ids, idOf(job)])}
        open={() => {if (tab === 'short' && !skipped) {setContinuous(false); setCurrent(idOf(job)); setError('');} else actions.onOpenResult(job, {readNote: true});}}/>;
    const counts = [lists.long.length, queue.length, lists.studied.ordered.length, jobs.length];
    const empty = !counts[tabs.findIndex(([key]) => key === tab)];
    return <>
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#dedada] pb-3 dark:border-white/15">
            <nav className="flex flex-wrap items-center gap-2">
                {tabs.map(([key, cn, en], i) => <button type="button" key={key} disabled={busy} aria-pressed={tab === key} className={button(tab === key ? 'primary' : 'quiet')} onClick={() => switchTab(key)}>{zh ? cn : en}<span className="tabular-nums opacity-70">{counts[i]}</span></button>)}
            </nav>
            {tab !== 'records' && <div className="flex min-w-0 flex-wrap items-center gap-2">
                {live > 0 && <button type="button" className={button('quiet','sm')} onClick={() => {switchTab('records'); onRecords('live');}}>{live} {zh ? '进行中' : 'active'}</button>}
                <label className="relative min-w-0"><Search className="absolute left-3 top-2 size-4 text-[#85868c]"/><input type="search" value={search} onChange={(e) => {setSearch(e.target.value); setSelected([]);}} placeholder={zh ? '搜课程、标题或笔记开头' : 'Course, title or note opening'} className="h-8 w-56 max-w-full rounded-[10px] border border-[#dedada] bg-white pl-9 pr-2 text-[13px] dark:border-white/15 dark:bg-white/5"/></label>
                <button type="button" aria-expanded={filters} className={button(source === 'all' ? 'quiet' : 'secondary','sm')} onClick={() => setFilters(!filters)}><SlidersHorizontal className="size-4"/>{zh ? '筛选' : 'Filters'}</button>
            </div>}
        </div>
        {filters && <div className="flex flex-wrap items-center justify-end gap-2"><SelectField id="learning-source" label={zh ? '来源' : 'Source'} size="sm" options={sources.map((item) => ({value:item.id,label:zh ? item.zh : item.en}))} value={source} onChange={(value) => {setSource(value); setSelected([]);}}/></div>}
        {error && <p role="alert" className="text-[13px] text-red-600">{error}</p>}
        {tab === 'records' ? children : <>
            {empty && <p className="py-8 text-center text-[14px] text-[#676970] dark:text-white/60">{loading ? (zh ? '正在加载…' : 'Loading…') : search || source !== 'all' ? (zh ? '没有符合的记录' : 'No matches') : tab === 'short' ? (zh ? '短视频都看完了' : 'Queue cleared') : (zh ? '这里暂时没有笔记' : 'No notes here yet')}</p>}
            {tab === 'long' && <>
                {!!lists.pinned.length && <section><h2 className="mb-3 text-[16px] font-bold">{zh ? '正在学' : 'Learning'}</h2><div className={rowsStyle}>{lists.pinned.map((job) => lesson(job))}</div></section>}
                {[...lists.courses].some(([,g]) => g.jobs.length) && <h2 className="pt-2 text-[16px] font-bold">{zh ? '还没学' : 'Up next'}</h2>}
                {[...lists.courses].map(([name, group]) => !!group.jobs.length && <details key={name} open className={rowsStyle}>
                    <summary className="cursor-pointer px-4 py-3 text-[14px] font-semibold">{name}<span className="ml-3 text-[12px] font-normal text-[#676970] dark:text-white/65">{zh ? '已学完' : 'Studied'} {group.done} / {group.total}</span></summary>
                    {group.jobs.map((job) => lesson(job))}
                </details>)}
            </>}
            {tab === 'short' && <>
                {!!queue.length && <div className="flex flex-wrap items-center justify-between gap-2">
                    <label className="flex items-center gap-2 px-4 text-[13px]"><input type="checkbox" className="size-4" disabled={busy} checked={picked.length === queue.length} onChange={(e) => setSelected(e.target.checked ? queue.map(idOf) : [])}/>{zh ? '全选' : 'All'} · {zh ? '待学' : 'Queue'} {queue.length}</label>
                    {picked.length ? <button type="button" className={button('primary')} disabled={busy} onClick={() => mark(picked,'done')}>{zh ? '标为学完' : 'Finish'} {picked.length}</button> : <button type="button" className={button(groups.length ? 'quiet' : 'primary')} onClick={() => {setContinuous(true); setCurrent(idOf(queue[0]));}}>{groups.length ? (zh ? '逐条学习' : 'Play queue') : (zh ? '开始学习' : 'Start learning')}</button>}
                </div>}
                <TopicCards confirm={confirm} groups={groups} allJobs={jobs} filtered={!!search.trim() || source !== 'all'} lesson={lesson} zh={zh} selected={selected} setSelected={setSelected} busy={busy} searching={!!search.trim()}/>
                {!!singles.length && <section>
                    {!!groups.length && <h2 className="mb-3 text-[16px] font-semibold">{zh ? '独立短视频' : 'Individual clips'} · {singles.length}</h2>}
                    <div className={rowsStyle}>{singles.map((job) => lesson(job))}</div>
                </section>}
                {!!lists.skipped.length && <details className={rowsStyle}><summary className="cursor-pointer px-4 py-3 text-[13px]">{zh ? '已跳过' : 'Skipped'} {lists.skipped.length}</summary>{lists.skipped.map((job) => lesson(job,true))}</details>}
            </>}
            {tab === 'studied' && lists.studied.ordered.map((job) => <div key={idOf(job)}>{lists.studied.courseStarts.has(idOf(job)) && <h2 className="mb-2 text-[15px] font-bold">{lists.studied.courseStarts.get(idOf(job))}</h2>}<div className={surfaceCard}>{lesson(job)}</div></div>)}
        </>}
        {folder && <FolderDialog {...folder} lang={lang} onClose={() => manage(null)} reload={loadJobs}/>}
    </>;
}
