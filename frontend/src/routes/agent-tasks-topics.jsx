import {TopicDialog} from './agent-tasks-topic-dialog.jsx';
import {ArrowUpRight, ChevronDown, LoaderCircle, BookOpen} from 'lucide-react';
import {useTopicNotes} from './agent-tasks-topic-notes.js';
import {button, surfaceCard} from '../lib/ui.js';
import {taskIdForJob as idOf} from './agent-tasks-jobs.js';

export default function TopicCards({confirm, groups, allJobs, filtered, lesson, zh, selected, setSelected, busy, searching}) {
    const {states, error, starting, running, refresh, dialog, setDialog, submit, copy, copied, manual} = useTopicNotes(groups, confirm, zh, allJobs);
    const visible = new Set(groups.map((group) => group.title));
    const finished = filtered ? [] : [...states.values()].filter((item) =>
        !visible.has(item.title) && (item.remind || item.waiting || item.stage))
        .map(({title}) => ({title, jobs: []}));
    return <>
        {dialog && <TopicDialog item={dialog} zh={zh} close={() => setDialog(null)} submit={submit}/>}
        {error && <div role="alert" className="flex items-center gap-2 text-[13px]">{error}
            <button type="button" className={button('quiet','sm')} onClick={refresh}>{zh ? '刷新' : 'Refresh'}</button>
        </div>}
        {[...finished, ...groups].map(({title, guide, url: existing, jobs}) => {
        const item = states.get(title);
        const url = item?.url || existing;
        const stage = item?.stage || (starting === title ? (zh ? '正在启动' : 'Starting') : '');
        const update = zh ? `更新总笔记 · ${item?.count} 条新增` : `Update · ${item?.count} new`;
        const ids = jobs.map(idOf);
        const checked = ids.filter((id) => selected.includes(id)).length;
        const uncovered = !item && url ? jobs.filter((job) => !job.study_topic?.covered).length : 0;
        return <section key={title} className={surfaceCard}>
            <div className="flex flex-wrap items-center gap-3 px-4 pt-4">
                {!!ids.length && <input type="checkbox" className="size-4" disabled={busy} checked={checked === ids.length}
                    ref={(el) => { if (el) el.indeterminate = checked > 0 && checked < ids.length; }}
                    aria-label={zh ? `全选 ${title}` : `Select all in ${title}`}
                    onChange={(e) => setSelected(e.target.checked ? [...new Set([...selected,...ids])] : selected.filter((id) => !ids.includes(id)))}/>}
                <h2 className="min-w-0 flex-1 break-words text-[16px] font-semibold">{title}</h2>
                <div className="flex flex-wrap items-center gap-2 max-[599px]:ml-7 max-[599px]:basis-[calc(100%-28px)]">
                    {url && <a className={button(item?.count ? 'quiet' : 'primary','sm')} href={url} target="_blank" rel="noopener noreferrer">
                        {zh ? '看总笔记' : 'Topic note'}<ArrowUpRight className="size-4"/>
                    </a>}
                    {stage ? <span role="status" className="flex items-center gap-2 text-[13px]"><LoaderCircle className="size-4 animate-spin"/>{stage}</span>
                        : item?.waiting ? <>
                            <span role="status" className="text-[13px]">{zh ? '等待 Agent · ' : 'Waiting for agent · '}{item.waiting}</span>
                            <button type="button" className={button('secondary','sm')} onClick={() => copy(item)}>
                                {copied === item.run ? (zh ? '已复制，粘贴到对话' : 'Copied, paste in chat') : (zh ? '复制任务' : 'Copy task')}
                            </button>
                            <button type="button" className={button('quiet','sm')} onClick={() => submit(item,'cancel')}>{zh ? '取消任务' : 'Cancel task'}</button>
                        </> : !!item?.count && <button type="button" disabled={busy || !!starting || running}
                            onClick={() => setDialog(item)} className={button(url ? 'primary' : 'secondary','sm')}>
                            <BookOpen className="size-4"/>{item.error ? (zh ? '重试' : 'Retry') : url ? update : (zh ? '生成总笔记' : 'Generate note')}
                        </button>}
                </div>
            </div>
            {manual && manual === item?.run && item.waiting && <textarea className="mx-4 mt-2 w-[calc(100%-32px)] text-[13px]" readOnly
                aria-label={zh ? '手动复制任务' : 'Copy manually'} onFocus={(e) => e.target.select()} value={item.instruction}/>}
            {item?.error && !stage && <p role="alert" className="mt-2 pl-11 pr-4 text-[13px] text-red-600">{item.error}</p>}
            {guide && <p className="mt-2 max-w-4xl pl-11 pr-4 text-[14px] leading-6 text-[#595960] dark:text-white/75">{guide}</p>}
            {item?.remind && !stage && !item.waiting && <p role="status" className="mx-4 my-3 text-[14px] font-semibold">
                {zh ? `已学完 ${item.studied_count} 条新笔记，可以整理到总笔记了。`
                    : `${item.studied_count} newly studied notes are ready to collect.`}
            </p>}
            {!!jobs.length && <details open={searching} className="group">
                <summary className="flex cursor-pointer list-none items-center gap-2 py-3 pl-11 pr-4 text-[13px] font-medium [&::-webkit-details-marker]:hidden">
                    <ChevronDown className="size-4 transition-transform group-open:rotate-180"/>
                    {zh ? `回看单条 · ${jobs.length}` : `Clips · ${jobs.length}`}
                    {!!uncovered && <span className="text-[#676970] dark:text-white/65">{zh ? `${uncovered} 条未纳入总笔记` : `${uncovered} not yet included`}</span>}
                </summary>
                <div className="divide-y divide-[#efeeee] border-t border-[#efeeee] dark:divide-white/10 dark:border-white/10">{jobs.map((job) => lesson(job))}</div>
            </details>}
        </section>;
        })}
    </>;
}
