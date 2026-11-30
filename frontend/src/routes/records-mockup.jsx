// The records page as the task card proposes it, drawn from five fixtures so
// the shape can be judged before anything on the real page changes
// (docs/任务卡/2026-11-30-处理记录样机.md).
//
// It is a page of its own, served only by the dev server
// (http://127.0.0.1:5186/records-mockup.html): it is not in the route
// registry, not in the app shell, and not in the build, so /agent/ behaves
// exactly as it does today. It calls no service.
//
// What it shows, and what to look at: see the note at the top of the page.
import {useEffect, useState} from 'react';
import {jobDisplayTitle} from '../lib/jobMappers.js';
import {chip} from '../lib/ui.js';
import {RECORD_FILTERS} from './agent-tasks-list.js';
import RecordsMockupCard from './records-mockup-card.jsx';
import {MOCKUP_RECORDS} from './records-mockup-fixtures.js';

// The filter bar keeps the page's own chips, wording, counts and matching rule
// (agent-tasks-list.js); the only change is a line between the three views
// that are kept in this browser and the two that look at something now.
const FIRST_GROUP = new Set(['all', 'notes', 'studied']);

const THEME_CHOICES = [
    {id: 'light', zh: '明亮', en: 'Light'},
    {id: 'dark', zh: '暗色', en: 'Dark'},
];

const ACTION_WORDS = {
    judge: {zh: '会进入剪辑判断', en: 'would open the cut judgement'},
    recut: {zh: '会重新剪一次', en: 'would cut again'},
    settings: {zh: '会去设置里填模型 Key', en: 'would open the model key in Settings'},
    folder: {zh: '会打开产出文件夹', en: 'would open the output folder'},
    menu: {zh: '会打开「更多」', en: 'would open More'},
    open: {zh: '会打开这条记录', en: 'would open the record'},
};

const RecordsMockup = () => {
    const lang = 'zh';
    const zh = lang === 'zh';
    const [theme, setTheme] = useState('light');
    const [sideBySide, setSideBySide] = useState(true);
    const [width, setWidth] = useState(() => (typeof window === 'undefined' ? 1440 : window.innerWidth));
    const [filter, setFilter] = useState('all');
    const [query, setQuery] = useState('');
    const [lastAction, setLastAction] = useState('');

    useEffect(() => {
        document.documentElement.classList.toggle('dark', theme === 'dark');
        document.documentElement.classList.toggle('light', theme === 'light');
    }, [theme]);

    useEffect(() => {
        const update = () => setWidth(window.innerWidth);
        window.addEventListener('resize', update);
        return () => window.removeEventListener('resize', update);
    }, []);

    const needle = query.trim().toLowerCase();
    const rule = RECORD_FILTERS.find((item) => item.id === filter) || RECORD_FILTERS[0];
    const shown = MOCKUP_RECORDS.filter((job) => rule.match(job)
        && (!needle || jobDisplayTitle(job, lang).toLowerCase().includes(needle)));
    const counts = Object.fromEntries(RECORD_FILTERS.map((item) => [
        item.id,
        item.id === 'all' ? MOCKUP_RECORDS.length : MOCKUP_RECORDS.filter((job) => item.match(job)).length,
    ]));
    // The chips the page hides today (a filter with no record), by the same
    // rule as RecordsToolbar: kept when it is the one in use.
    const chips = RECORD_FILTERS.filter((item) => item.id === 'all' || counts[item.id] || filter === item.id);
    const chipFor = (item) => (
        <button key={item.id} type="button" aria-pressed={filter === item.id} onClick={() => setFilter(item.id)} className={chip(filter === item.id)}>
            {zh ? item.zh : item.en}
            <span className="tabular-nums opacity-70">{counts[item.id]}</span>
        </button>
    );

    return (
        <main className="min-h-dvh bg-[#f8f7fb] px-4 py-5 text-[#111111] dark:bg-[#101010] dark:text-white/[0.92] md:px-6 lg:px-10">
            <div className="mx-auto max-w-7xl space-y-5">

                <section className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 dark:border-white/[0.10] dark:bg-white/[0.055]">
                    <h1 className="font-headline text-[18px] font-extrabold text-[#111111] dark:text-white">
                        处理记录样机 · 结果在前，下一步在行尾
                    </h1>
                    <p className="mt-2 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                        这是静态样机：五条记录来自前端 fixture，状态由现有的 taskOutcome 算出，页面不连服务、也不替换线上的记录页。按钮点下去只在这里说一句它会去哪里。
                    </p>
                    <ul className="mt-2 list-disc space-y-1 pl-5 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                        <li>每条标题都从最左边开始；置顶和学完在右边，不把标题往右推。</li>
                        <li>第二行只有一行普通文字，时间 · 时长和大小 · 剪掉 · 笔记，不再是灰块。</li>
                        <li>只有异常记录多第三行：剪辑失败和笔记跳过各一行加一个动作；正常和「20 处待你判断」没有第三行，判断本身就在行尾的状态里。</li>
                        <li>剪辑失败的卡片第二行不再写「剪掉 没成功」，同一个问题只说一次。</li>
                    </ul>
                </section>

                <section className="flex flex-wrap items-center gap-x-3 gap-y-2">
                    <div className="flex items-center gap-1.5" role="group" aria-label="配色">
                        {THEME_CHOICES.map((choice) => (
                            <button key={choice.id} type="button" aria-pressed={theme === choice.id} onClick={() => setTheme(choice.id)} className={chip(theme === choice.id)}>
                                {zh ? choice.zh : choice.en}
                            </button>
                        ))}
                    </div>
                    <div className="flex items-center gap-1.5" role="group" aria-label="列数">
                        <button type="button" aria-pressed={sideBySide} onClick={() => setSideBySide(true)} className={chip(sideBySide)}>并排</button>
                        <button type="button" aria-pressed={!sideBySide} onClick={() => setSideBySide(false)} className={chip(!sideBySide)}>单列</button>
                    </div>
                    <p data-testid="mockup-width" className="text-[12px] font-semibold text-[#85868c] dark:text-white/50">
                        窗口 {width}px · {width >= 1280 && sideBySide ? '两列并排' : '单列（并排要窗口 ≥ 1280）'} · 请分别在 1440 / 1024 / 768 三个宽度看一次
                    </p>
                    {lastAction ? (
                        <p data-testid="mockup-action" className="text-[12px] font-semibold text-[#111111] dark:text-white/70">
                            样机：{zh ? ACTION_WORDS[lastAction]?.zh : ACTION_WORDS[lastAction]?.en}
                        </p>
                    ) : null}
                </section>

                <section className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                    <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="筛选">
                        {chips.filter((item) => FIRST_GROUP.has(item.id)).map(chipFor)}
                        <span aria-hidden="true" className="mx-1 h-4 w-px bg-[#dedada] dark:bg-white/[0.14]"/>
                        {chips.filter((item) => !FIRST_GROUP.has(item.id)).map(chipFor)}
                    </div>
                    <label className="relative block sm:w-64">
                        <input
                            type="search"
                            value={query}
                            onChange={(event) => setQuery(event.target.value)}
                            placeholder={zh ? '搜索标题' : 'Search titles'}
                            className="h-8 w-full rounded-[10px] border border-[#dedada] bg-white px-3 text-[13px] font-semibold text-[#111111] outline-none placeholder:text-[#a2a3a8] focus:border-[#111111] dark:border-white/[0.12] dark:bg-white/[0.06] dark:text-white dark:focus:border-white/40"
                        />
                    </label>
                </section>

                {shown.length === 0 ? (
                    <p className="rounded-[16px] border border-dashed border-[#dedada] bg-white px-4 py-8 text-center text-[13px] font-semibold text-[#85868c] dark:border-white/[0.12] dark:bg-white/[0.04] dark:text-white/50">
                        没有符合的记录。
                    </p>
                ) : (
                    <section className={`grid gap-3 ${sideBySide ? 'xl:grid-cols-2' : ''}`}>
                        {shown.map((job) => (
                            <RecordsMockupCard key={job.task_id} job={job} lang={lang} onAction={(kind) => setLastAction(kind)}/>
                        ))}
                    </section>
                )}

                <section className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 text-[12px] font-semibold leading-5 text-[#57585d] dark:border-white/[0.10] dark:bg-white/[0.055] dark:text-white/60">
                    <h2 className="font-headline text-[13px] font-extrabold text-[#111111] dark:text-white">这一页没有画的东西</h2>
                    <p className="mt-1">
                        「现在正在等 agent 判断剪哪里」的那一条没有放进这五条里；它用的也是第三种行：一句话加一个「让 FluentFlow 自己判断」，和 AgentCutWait.jsx 今天的文案一致。
                    </p>
                    <p className="mt-1">
                        待拍板：剪辑失败和笔记跳过的第三行我给了一个动作（重新剪、去设置填 Key）。按任务卡「只有正在等 agent 且用户能操作才保留第三行和动作」，也可以只留这句话、不放动作。两种都在这里改一行。
                    </p>
                    <p className="mt-1">
                        样机地址：<span className="font-mono text-[12px]">/records-mockup.html</span>（dev server，5186 端口）。fixture 在{' '}
                        <span className="font-mono text-[12px]">records-mockup-fixtures.js</span> 同目录。
                    </p>
                </section>
            </div>
        </main>
    );
};

export default RecordsMockup;
