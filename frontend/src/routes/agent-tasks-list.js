// Which records the page lists and how many: the merged list, the filters and
// the title search over it, the live counts, where the pinned ones end, and
// the 学完的 list's course groups.
import {useEffect, useMemo, useState} from 'react';
import {jobDisplayTitle, isPinnedJob, isStudiedJob, studiedOf} from '../app/shared.jsx';
import {isLiveTask, isOpenProblemRecord, normalizeTaskState, TASK_STATE_QUEUED, taskOutcome, noteCharsOf, isChatUseJob, isTranscriptOnlyJob} from '../lib/taskState.js';
import {jobsFromCurrentJob, mergeJobs, sourceKindOf, taskIdForJob} from './agent-tasks-jobs.js';

export const matchesSearch = (job, lang, needle) => [
    jobDisplayTitle(job, lang), job.metadata?.record_name, job.source_filename, job.result?.note_title,
    (job.result?.summary_preview || job.result?.summary_markdown || '').slice(0, 240),
].some((part) => String(part || '').toLowerCase().includes(needle));

export const RECORD_FILTERS = [
    {id: 'all', zh: '全部', en: 'All', match: () => true},
    // Records with a note in FluentFlow. Most records are an agent's batch of
    // short clips it only wanted the transcript of (the note it wrote lives
    // elsewhere); this view keeps the ones read here (2026-11-19, decision 6.77).
    {id: 'notes', zh: '有笔记', en: 'With notes', match: (job) => noteCharsOf(job) > 0},
    {id: 'unread', zh: '只看未学完', en: 'Unfinished only', match: (job) => noteCharsOf(job) > 0 && !isStudiedJob(job)},
    // Notes he clicked 学完了 on, grouped by the folder of the recording
    // (2026-11-25; it stands in for a favourites list, decision 6.76).
    {id: 'studied', zh: '学完的', en: 'Studied', match: isStudiedJob},
    // Anything still producing a result: queued or running, and a finished
    // task whose note is being written or whose cut is being redone.
    {id: 'live', zh: '进行中', en: 'In progress', match: (job) => taskOutcome(job).kind === 'live'},
    {id: 'judge', zh: '待你判断', en: 'To review', match: (job) => taskOutcome(job).kind === 'judge'},
    // Failed, cancelled, or finished without the note or the cut (a
    // download-only task has no note by request, so it is not a problem).
    // Solved by a later run of the same recording or dismissed with 不管了,
    // it stops counting (2026-12-03).
    {id: 'problem', zh: '有问题', en: 'Problems', match: isOpenProblemRecord},
];

// The 全部 / 有笔记 / 学完的 choice is kept in this browser, so the page opens the
// way it was left; the other filters are a look at something now and are not kept.
const KEPT_FILTERS = new Set(['all', 'notes', 'studied']);

// Where a record came from, and how long the recording is, as their own two
// choices beside the filters above (owner, 2026-12-03: short Douyin clips are
// read once and never exported to Feishu, so they need finding apart from
// meetings). Each is ANDed with the filter above it; a choice with no record is
// not offered, so the toolbar stays as short as the data allows.
export const SOURCE_FILTERS = [
    {id: 'all', zh: '全部来源', en: 'Any source', match: () => true},
    {id: 'douyin', zh: '抖音', en: 'Douyin', match: (job) => sourceKindOf(job) === 'douyin'},
    {id: 'bilibili', zh: 'Bilibili', en: 'Bilibili', match: (job) => sourceKindOf(job) === 'bilibili'},
    {id: 'youtube', zh: 'YouTube', en: 'YouTube', match: (job) => sourceKindOf(job) === 'youtube'},
    {id: 'link', zh: '其他链接', en: 'Other links', match: (job) => sourceKindOf(job) === 'link'},
    {id: 'file', zh: '本机视频或录音', en: 'This machine', match: (job) => ['video_file', 'audio_file', 'local_file'].includes(sourceKindOf(job))},
    {id: 'subtitle', zh: '本机字幕', en: 'Local subtitles', match: (job) => sourceKindOf(job) === 'subtitle'},
];

// The recording's own length, not the note's: 「15 分钟内 / 15 分钟到 1 小时 /
// 1 小时以上」 splits this machine's records about 102 / 94 / 45.
export const SHORT_MAX_SECONDS = 15 * 60;
export const LONG_MIN_SECONDS = 60 * 60;

// A recording cut before it was transcribed stores the cut file's length as
// audio_duration_seconds; the cut plan keeps the original's (2026-12-04, B6).
export const durationSecondsOf = (job) => (
    Number(job?.result?.debreath?.plan?.source_duration_seconds || job?.result?.audio_duration_seconds
        || job?.source_duration_seconds || job?.metadata?.duration_seconds || 0) || 0
);

export const LENGTH_FILTERS = [
    {id: 'all', zh: '全部时长', en: 'Any length', match: () => true},
    {id: 'short', zh: '15 分钟内', en: 'Under 15 min', match: (job) => {
        const seconds = durationSecondsOf(job);
        return seconds > 0 && seconds <= SHORT_MAX_SECONDS;
    }},
    {id: 'medium', zh: '15 分钟到 1 小时', en: '15 min – 1 hour', match: (job) => {
        const seconds = durationSecondsOf(job);
        return seconds > SHORT_MAX_SECONDS && seconds <= LONG_MIN_SECONDS;
    }},
    {id: 'long', zh: '1 小时以上', en: 'Over an hour', match: (job) => durationSecondsOf(job) > LONG_MIN_SECONDS},
];

const offered = (filters, jobs, chosen = 'all') => (
    filters.filter((item) => (
        item.id === 'all'
        || item.id === chosen
        || jobs.some((job) => item.match(job))
    ))
);

// 学完的, one group per course: the course studied last first, and in each the
// last studied first. Answers the jobs in that order and, for the first job
// of each group, its course.
export const groupStudied = (jobs) => {
    const latest = new Map();
    jobs.forEach((job) => {
        const {course = '', at = ''} = studiedOf(job) || {};
        if (!latest.has(course) || latest.get(course) < at) latest.set(course, at);
    });
    const ordered = [...jobs].sort((a, b) => {
        const left = studiedOf(a) || {};
        const right = studiedOf(b) || {};
        const byCourse = String(latest.get(right.course || '')).localeCompare(String(latest.get(left.course || '')))
            || String(left.course || '').localeCompare(String(right.course || ''));
        return byCourse || String(right.at || '').localeCompare(String(left.at || ''));
    });
    const courseStarts = new Map();
    ordered.forEach((job, index) => {
        const course = studiedOf(job)?.course || '';
        if (index === 0 || (studiedOf(ordered[index - 1])?.course || '') !== course) courseStarts.set(taskIdForJob(job), course);
    });
    return {ordered, courseStarts};
};
const FILTER_STORAGE_KEY = 'fluentflow_records_filter';
const readKeptFilter = () => {
    try {
        const value = window.localStorage.getItem(FILTER_STORAGE_KEY);
        return KEPT_FILTERS.has(value) ? value : 'all';
    } catch {
        return 'all';
    }
};
const keepFilter = (value) => {
    if (!KEPT_FILTERS.has(value)) return;
    try { window.localStorage.setItem(FILTER_STORAGE_KEY, value); } catch { /* not kept; the page still works */ }
};

export const useRecordList = ({currentJob, jobs, lang, location, highlightTaskId}) => {
    const queueUploadJob = currentJob?.queueUpload ? currentJob : null;
    const currentJobRecords = useMemo(() => jobsFromCurrentJob(currentJob), [currentJob]);
    // The shared list already reflects history + cache; merge in the live
    // currentJob record for immediate progress display.
    // Every task is listed and counted; there is no display window.
    const displayJobs = useMemo(() => (
        mergeJobs(currentJobRecords, jobs)
    ), [currentJobRecords, jobs]);
    // Same rule as the 进行中 filter, so the count, the filter and the polling agree.
    const liveJobs = useMemo(() => displayJobs.filter((job) => taskOutcome(job).kind === 'live'), [displayJobs]);
    // Clips the user only wanted read in the conversation (metadata.chat_use_at):
    // their own group at the bottom, out of every filter and count above it.
    // They still poll while they run: the list says something is processing.
    // The same goes for tasks that were never meant to produce a note here (the
    // agent asked for the transcript or the video only).
    const chatUseTasks = useMemo(() => displayJobs.filter(isChatUseJob), [displayJobs]);
    const quietTasks = useMemo(
        () => displayJobs.filter((job) => !isChatUseJob(job) && isTranscriptOnlyJob(job)),
        [displayJobs],
    );
    const mainJobs = useMemo(
        () => displayJobs.filter((job) => !isChatUseJob(job) && !isTranscriptOnlyJob(job)),
        [displayJobs],
    );
    // The name of whichever task a waiting one is behind. Looked up here because
    // only the list knows both rows; the waiting job's own record carries the id
    // and nothing a reader would recognise.
    const titleByTaskId = useMemo(() => {
        const byId = new Map();
        displayJobs.forEach((job) => {
            const id = taskIdForJob(job);
            if (id) byId.set(id, jobDisplayTitle(job, lang));
        });
        return byId;
    }, [displayJobs, lang]);
    const queueAheadName = (job) => (
        titleByTaskId.get(String(job?.metadata?.queue_wait?.waiting_for || '').trim()) || ''
    );
    const hasLiveOrUploadingJobs = Boolean(queueUploadJob) || liveJobs.length > 0;
    // Search by title and a few filters over the whole list; which filter a
    // record falls under comes from the same outcome its badge shows.
    const [query, setQuery] = useState('');
    // Sent here to look at one task (a link already submitted): show every
    // record, or the filter could hide the very task pointed at.
    const [filter, setFilterState] = useState(() => (location.state?.highlightTaskId ? 'all' : readKeptFilter()));
    const setFilter = (value) => {
        setFilterState(value);
        keepFilter(value === 'unread' ? 'notes' : value);
    };
    useEffect(() => {
        if (highlightTaskId) setFilterState('all');
    }, [highlightTaskId]);
    // Where a record came from and how long it is: a look at something now, so
    // not kept between visits. A choice with no record is not offered; the one
    // already chosen stays (its last record may have been deleted or moved to a
    // group), so the page can always be switched back (review, 2026-12-03).
    const [source, setSource] = useState('all');
    const [length, setLength] = useState('all');
    const sourceChoices = useMemo(
        () => offered(SOURCE_FILTERS, mainJobs, source),
        [mainJobs, source],
    );
    const lengthChoices = useMemo(
        () => offered(LENGTH_FILTERS, mainJobs, length),
        [mainJobs, length],
    );
    const filterCounts = useMemo(() => {
        const counts = {all: mainJobs.length};
        RECORD_FILTERS.forEach((item) => {
            if (item.id !== 'all') counts[item.id] = mainJobs.filter((job) => item.match(job)).length;
        });
        return counts;
    }, [mainJobs]);
    const listed = useMemo(() => {
        const needle = query.trim().toLowerCase();
        const rule = RECORD_FILTERS.find((item) => item.id === filter) || RECORD_FILTERS[0];
        const sourceRule = SOURCE_FILTERS.find((item) => item.id === source) || SOURCE_FILTERS[0];
        const lengthRule = LENGTH_FILTERS.find((item) => item.id === length) || LENGTH_FILTERS[0];
        const matched = mainJobs.filter((job) => (
            rule.match(job)
            && sourceRule.match(job)
            && lengthRule.match(job)
            && (!needle || matchesSearch(job, lang, needle))
        ));
        return filter === 'studied' ? groupStudied(matched) : {ordered: matched, courseStarts: new Map()};
    }, [mainJobs, filter, query, lang, source, length]);
    const {ordered: visibleJobs, courseStarts} = listed;
    // Live records precede the pinned group. Studied records have their own course headings.
    const {pinnedStartTaskId, restStartTaskId} = useMemo(() => {
        if (filter === 'studied') return {};
        const first = visibleJobs.findIndex((job) => !isLiveTask(job));
        if (first < 0 || !isPinnedJob(visibleJobs[first])) return {};
        const rest = visibleJobs.find((job, index) => index > first && !isPinnedJob(job));
        return {pinnedStartTaskId: taskIdForJob(visibleJobs[first]), restStartTaskId: taskIdForJob(rest)};
    }, [visibleJobs, filter]);
    // Counted over the records above only: a clip used in the conversation stays
    // out of the toolbar's numbers too (decision 6.116), or the page would say
    // something is processing that the list does not show. It still polls.
    const liveMainJobs = liveJobs.filter((job) => !isChatUseJob(job) && !isTranscriptOnlyJob(job));
    const queuedCount = liveMainJobs.filter((job) => normalizeTaskState(job) === TASK_STATE_QUEUED).length;
    const runningCount = liveMainJobs.length - queuedCount;
    // The chat-use group: only under 全部, and it opens itself while searching,
    // because a search is looking for one task and it may well be one of these.
    const [chatUseOpen, setChatUseOpen] = useState(false);
    useEffect(() => {
        if (query.trim()) setChatUseOpen(true);
    }, [query]);
    const chatUseJobs = useMemo(() => {
        const needle = query.trim().toLowerCase();
        if (!needle) return chatUseTasks;
        return chatUseTasks.filter((job) => matchesSearch(job, lang, needle));
    }, [chatUseTasks, query, lang]);
    // 只转录或下载的: its own group, same rules as the conversation clips.
    const [quietOpen, setQuietOpen] = useState(false);
    useEffect(() => {
        if (query.trim()) setQuietOpen(true);
    }, [query]);
    const quietJobs = useMemo(() => {
        const needle = query.trim().toLowerCase();
        if (!needle) return quietTasks;
        return quietTasks.filter((job) => matchesSearch(job, lang, needle));
    }, [quietTasks, query, lang]);
    return {
        mainJobs, queueUploadJob, displayJobs, queueAheadName, hasLiveOrUploadingJobs,
        query, setQuery, filter, setFilter, filterCounts, visibleJobs, pinnedStartTaskId, restStartTaskId, courseStarts,
        queuedCount, runningCount,
        source, setSource, length, setLength, sourceChoices, lengthChoices,
        chatUseJobs: filter === 'all' ? chatUseJobs : [],
        chatUseOpen, setChatUseOpen,
        quietJobs: filter === 'all' ? quietJobs : [],
        quietOpen, setQuietOpen,
    };
};
