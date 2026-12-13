import {ArrowUpRight, ChevronDown} from 'lucide-react';
import {button, surfaceCard} from '../lib/ui.js';
import {taskIdForJob as idOf} from './agent-tasks-jobs.js';

export default function TopicCards({groups, lesson, zh, selected, setSelected, busy, searching}) {
    return groups.map(({title, guide, url, jobs}) => {
        const ids = jobs.map(idOf);
        const checked = ids.filter((id) => selected.includes(id)).length;
        const uncovered = url ? jobs.filter((job) => !job.study_topic?.covered).length : 0;
        return <section key={title} className={surfaceCard}>
            <div className="flex flex-wrap items-center gap-3 px-4 pt-4">
                <input type="checkbox" className="size-4" disabled={busy} checked={checked === ids.length}
                    ref={(el) => { if (el) el.indeterminate = checked > 0 && checked < ids.length; }}
                    aria-label={zh ? `全选 ${title}` : `Select all in ${title}`}
                    onChange={(e) => setSelected(e.target.checked ? [...new Set([...selected,...ids])] : selected.filter((id) => !ids.includes(id)))}/>
                <h2 className="min-w-0 flex-1 break-words text-[16px] font-semibold">{title}</h2>
                {url && <a className={`${button('primary','sm')} max-[599px]:ml-7 max-[599px]:basis-[calc(100%-28px)]`} href={url} target="_blank" rel="noopener noreferrer">
                    {zh ? '看总笔记' : 'Topic note'}<ArrowUpRight className="size-4"/>
                </a>}
            </div>
            {guide && <p className="mt-2 max-w-4xl pl-11 pr-4 text-[14px] leading-6 text-[#595960] dark:text-white/75">{guide}</p>}
            <details open={searching} className="group">
                <summary className="flex cursor-pointer list-none items-center gap-2 py-3 pl-11 pr-4 text-[13px] font-medium [&::-webkit-details-marker]:hidden">
                    <ChevronDown className="size-4 transition-transform group-open:rotate-180"/>
                    {zh ? `回看单条 · ${jobs.length}` : `Clips · ${jobs.length}`}
                    {!!uncovered && <span className="text-[#676970] dark:text-white/65">{zh ? `${uncovered} 条未纳入总笔记` : `${uncovered} not yet included`}</span>}
                </summary>
                <div className="divide-y divide-[#efeeee] border-t border-[#efeeee] dark:divide-white/10 dark:border-white/10">{jobs.map((job) => lesson(job))}</div>
            </details>
        </section>;
    });
}
