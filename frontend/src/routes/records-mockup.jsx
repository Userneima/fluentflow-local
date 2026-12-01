// The records page as the task card proposes it, drawn from fixtures so the
// shape can be judged before anything on the real page changes
// (docs/任务卡/2026-11-30-处理记录样机.md).
//
// It is a page of its own, served only by the dev server
// (http://127.0.0.1:5186/records-mockup.html): it is not in the route
// registry, not in the app shell, and not in the build, so /agent/ behaves
// exactly as it does today. It calls no service.
//
// The left strip is the app's sidebar, empty: a card's width on the real page
// is the window minus that column and the page's own padding, and the point of
// the single-column view is that it is that width (ShellLayout's
// --sidebar-offset: 14rem, or 4.5rem under 1000px). Side by side is a second,
// auxiliary view for seeing all of them at once, not a width the page has.
import {useEffect, useState} from 'react';
import {jobDisplayTitle} from '../lib/jobMappers.js';
import {chip} from '../lib/ui.js';
import {RECORD_FILTERS, groupStudied} from './agent-tasks-list.js';
import RecordsMockupCard from './records-mockup-card.jsx';
import {MOCKUP_RECORDS} from './records-mockup-fixtures.js';

// The filter bar keeps the page's own chips, wording, counts and matching rule
// (agent-tasks-list.js); the only change is a line between the three views
// that are kept in this browser and the two that look at something now.
const FIRST_GROUP = new Set(['all', 'notes', 'studied']);

// ShellLayout folds the sidebar to icons under this width; narrow.test.jsx and
// the layout itself use the same number.
const NARROW_SIDEBAR_WIDTH = 1000;
const SIDEBAR_REM = {expanded: 224, folded: 72};

const THEME_CHOICES = [
    {id: 'light', zh: '明亮', en: 'Light'},
    {id: 'dark', zh: '暗色', en: 'Dark'},
];

// Every clickable status and icon says where it would go; a page that answered
// 「样机：」 with nothing told the reader the click was dead.
const ACTION_WORDS = {
    open: {zh: '会打开这条记录', en: 'would open the record'},
    judge: {zh: '会进入剪辑判断', en: 'would open the cut judgement'},
    steps: {zh: '会打开处理过程', en: 'would open the processing steps'},
    settings: {zh: '会去设置里填模型 Key', en: 'would open the model key in Settings'},
    takeover: {zh: '会通知 FluentFlow 自己判断剪哪里', en: 'would ask FluentFlow to judge the cut'},
    pin: {zh: '会置顶或取消置顶', en: 'would pin or unpin'},
    folder: {zh: '会打开产出文件夹', en: 'would open the output folder'},
    menu: {zh: '会打开「更多」', en: 'would open More'},
};

// What a card's width is on the page the service serves: the window, less the
// sidebar column, less the page's own padding (px-6, px-10 from lg), capped by
// the page's max-w-7xl.
const contentWidthOf = (width) => {
    const sidebar = width < NARROW_SIDEBAR_WIDTH ? SIDEBAR_REM.folded : SIDEBAR_REM.expanded;
    const padding = width >= 1024 ? 80 : 48;
    return Math.min(1280, Math.max(0, width - sidebar - padding));
};

const RecordsMockup = () => {
    const lang = 'zh';
    const zh = lang === 'zh';
    const [theme, setTheme] = useState('light');
    // Single column is the page's own layout; side by side is the comparison.
    const [sideBySide, setSideBySide] = useState(false);
    const [width, setWidth] = useState(() => (typeof window === 'undefined' ? 1440 : window.innerWidth));
    const [filter, setFilter] = useState('all');
    const [query, setQuery] = useState('');
    const [lastAction, setLastAction] = useState(null);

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
    // 学完的 is grouped by course on the page; the same function does it here
    // rather than a second ordering written for the picture.
    const listed = filter === 'studied' ? groupStudied(shown) : {ordered: shown, courseStarts: new Map()};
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
    const onAction = (kind, _job, detail = '') => setLastAction({kind, detail});
    const contentWidth = contentWidthOf(width);

    return (
        <div className="min-h-dvh bg-[#f8f7fb] text-[#111111] dark:bg-[#101010] dark:text-white/[0.92]">
            {/* The sidebar's place on the real page, empty and not to be read:
                it only makes the content column the width the page has. */}
            <div aria-hidden="true" className="fixed inset-y-0 left-0 w-[4.5rem] border-r border-[#e4e1e1] bg-[#f1f0f0] dark:border-white/[0.10] dark:bg-[#15171b] min-[1000px]:w-[14rem]"/>
            <main className="relative ml-[4.5rem] min-h-dvh px-6 py-5 lg:px-10 min-[1000px]:ml-[14rem]">
                <div className="mx-auto max-w-7xl space-y-5">

                    <section className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 dark:border-white/[0.10] dark:bg-white/[0.055]">
                        <h1 className="font-headline text-[18px] font-extrabold text-[#111111] dark:text-white">
                            处理记录样机 · 结果在前，下一步在行尾
                        </h1>
                        <p className="mt-2 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                            这是静态样机：六条记录来自前端 fixture，状态由现有的 taskOutcome 算出，标题用线上的 jobDisplayTitle，页面不连服务、也不替换线上的记录页。每个能点的状态和动作都在这里说清它去哪一个地方。
                        </p>
                        <ul className="mt-2 list-disc space-y-1 pl-5 text-[12px] font-semibold leading-5 text-[#57585d] dark:text-white/60">
                            <li>每条标题都从最左边开始；置顶和学完在右边，不把标题往右推。</li>
                            <li>第二行只有一行普通文字，时间 · 时长和大小 · 剪掉 · 笔记，不再是灰块。</li>
                            <li>剪辑失败、笔记跳过这类终态异常只留两行加行尾状态；原因（原片还在 / 没填模型 Key）写在点开的状态去向里，不占第三行。</li>
                            <li>第三行和动作只有一条：「正在等 agent 判断剪哪里」，因为只有那里现在需要人动手。</li>
                            <li>单列就是线上的卡片宽度（左边那条空白是侧栏占位）；并排只是把六种放在一起对照的辅助视图。</li>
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
                            <button type="button" aria-pressed={!sideBySide} onClick={() => setSideBySide(false)} className={chip(!sideBySide)}>单列（线上）</button>
                            <button type="button" aria-pressed={sideBySide} onClick={() => setSideBySide(true)} className={chip(sideBySide)}>并排（辅助）</button>
                        </div>
                        <p data-testid="mockup-width" className="text-[12px] font-semibold text-[#85868c] dark:text-white/50">
                            窗口 {width}px · 内容宽 {contentWidth}px（已扣侧栏和左右留白）· {width >= 1280 && sideBySide ? '两列并排，不是线上宽度' : '单列，线上宽度'}
                        </p>
                        {lastAction ? (
                            <p data-testid="mockup-action" className="text-[12px] font-semibold text-[#111111] dark:text-white/70">
                                样机：{zh ? ACTION_WORDS[lastAction.kind]?.zh : ACTION_WORDS[lastAction.kind]?.en}
                                {lastAction.detail ? `（${lastAction.detail}）` : ''}
                            </p>
                        ) : null}
                    </section>

                    <section className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                        {/* Two groups, so a narrow window wraps them as two
                            groups: a chip that fits beside the wrong ones
                            would draw the divider through the middle of a
                            group (2026-11-30, at 768). */}
                        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="筛选">
                            <div className="flex flex-wrap items-center gap-1.5">
                                {chips.filter((item) => FIRST_GROUP.has(item.id)).map(chipFor)}
                                {/* At the end of the first group, not the start of
                                    the second: wrapped, the second group begins a
                                    line and a line may not begin with the rule. */}
                                <span aria-hidden="true" className="ml-1 h-4 w-px bg-[#dedada] dark:bg-white/[0.14]"/>
                            </div>
                            <div className="flex flex-wrap items-center gap-1.5">
                                {chips.filter((item) => !FIRST_GROUP.has(item.id)).map(chipFor)}
                            </div>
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

                    {listed.ordered.length === 0 ? (
                        <p className="rounded-[16px] border border-dashed border-[#dedada] bg-white px-4 py-8 text-center text-[13px] font-semibold text-[#85868c] dark:border-white/[0.12] dark:bg-white/[0.04] dark:text-white/50">
                            没有符合的记录。
                        </p>
                    ) : (
                        <section className={`grid gap-3 ${sideBySide ? 'xl:grid-cols-2' : ''}`}>
                            {listed.ordered.map((job) => (
                                <div key={job.task_id} className="min-w-0 space-y-2">
                                    {listed.courseStarts.has(job.task_id) ? (
                                        <p data-testid="mockup-course" className="px-1 pt-2 text-[12px] font-bold text-[#85868c] dark:text-white/50">
                                            {listed.courseStarts.get(job.task_id)}
                                        </p>
                                    ) : null}
                                    <RecordsMockupCard job={job} lang={lang} onAction={onAction}/>
                                </div>
                            ))}
                        </section>
                    )}

                    <section className="rounded-[16px] border border-[#e4e1e1] bg-white px-4 py-3 text-[12px] font-semibold leading-5 text-[#57585d] dark:border-white/[0.10] dark:bg-white/[0.055] dark:text-white/60">
                        <h2 className="font-headline text-[13px] font-extrabold text-[#111111] dark:text-white">这一页怎么读</h2>
                        <p className="mt-1">
                            状态去向：「20 处待你判断」进剪辑判断，「没去成气口」开处理过程，「只有转录稿」去设置填模型 Key；点完这里会写出它去了哪里、那里会说什么。等 agent 的那一条只有一个动作，就是把它交给 FluentFlow。
                        </p>
                        <p className="mt-1">
                            学完的：「讲故事的分镜怎么排」带一份真实形状的 studied（课程是「剪辑课」），所以「学完的 1」会出现在筛选里、卡片标题右边有学完标记；点「学完的」时按课程分组，用的是线上同一个 groupStudied。
                        </p>
                        <p className="mt-1">
                            第六张「工作室的一天」是现在正在等 agent 判断剪哪里：它的 activity 是 /jobs 真实返回的形状（busy=false、waiting_for_agent=true）。它只归入「全部 6」，不属于「进行中」——那里的计数是 0，chip 照线上规则隐藏；状态写的是「等你的 agent 判断」，样机没有把它说成已完成。
                        </p>
                        <p className="mt-1">
                            并排是辅助视图：两列时卡片只有一半宽，第二行会折行，那不代表线上宽度；线上是单列，宽度就是上面写的「内容宽」。
                        </p>
                        <p className="mt-1">
                            样机地址：<span className="font-mono text-[12px]">/records-mockup.html</span>（dev server，5186 端口）。fixture 在{' '}
                            <span className="font-mono text-[12px]">records-mockup-fixtures.js</span> 同目录。
                        </p>
                    </section>
                </div>
            </main>
        </div>
    );
};

export default RecordsMockup;
