import {isStudiedJob, isPinnedJob, jobDisplayTitle} from '../app/shared.jsx';
import {normalizeTaskState, noteCharsOf, TASK_STATE_COMPLETED, TASK_STATE_CACHED_ONLY} from '../lib/taskState.js';
import {durationSecondsOf, SHORT_MAX_SECONDS, groupStudied, matchesSearch, SOURCE_FILTERS} from './agent-tasks-list.js';
import {taskIdForJob} from './agent-tasks-jobs.js';
import {recordDuration} from './agent-tasks-labels.js';
import {playbackMediaChoice} from './editor-helpers.js';

export const titleOf = (job, lang) => job.metadata?.record_name || job.result?.note_title || jobDisplayTitle(job, lang);
export const playLength = (job) => (playbackMediaChoice(job.result)?.isCut && Number(job.result?.debreath?.plan?.kept_seconds)) || recordDuration(job);
export const courseOf = (job, zh) => job.study_course || job.metadata?.studied?.course
    || job.metadata?.folder_intake?.original_path?.split(/[\\/]/).at(-2)
    || (zh ? '其他视频' : 'Other videos');

export function learningLists(jobs, lang, query = '', source = 'all') {
    const zh = lang === 'zh';
    const courses = new Map();
    const lists = {long: [], short: [], studied: [], pinned: [], skipped: [], courses};
    const needle = query.trim().toLowerCase();
    for (const job of jobs) {
        if (![TASK_STATE_COMPLETED, TASK_STATE_CACHED_ONLY].includes(normalizeTaskState(job))) continue;
        const seconds = durationSecondsOf(job);
        const course = courseOf(job, zh);
        const matches = (!needle || matchesSearch(job, lang, needle) || course.toLowerCase().includes(needle)
            || (seconds > 0 && seconds <= SHORT_MAX_SECONDS && job.study_topic?.title?.toLowerCase().includes(needle)))
            && (SOURCE_FILTERS.find((item) => item.id === source) || SOURCE_FILTERS[0]).match(job);
        const done = isStudiedJob(job);
        if (done && matches) lists.studied.push(job);
        if (!seconds || !noteCharsOf(job)) continue;
        if (seconds <= SHORT_MAX_SECONDS) {
            if (matches && !done) lists[job.metadata?.study_skipped ? 'skipped' : 'short'].push(job);
            continue;
        }
        if (!courses.has(course)) courses.set(course, {total: 0, done: 0, jobs: []});
        const group = courses.get(course);
        group.total++;
        if (done) group.done++;
        else if (matches) {
            lists.long.push(job);
            if (isPinnedJob(job)) lists.pinned.push(job);
            else group.jobs.push(job);
        }
    }
    lists.studied = groupStudied(lists.studied);
    for (const group of courses.values()) {
        group.jobs.sort((a, b) => jobDisplayTitle(a, lang).localeCompare(jobDisplayTitle(b, lang), undefined, {numeric: true}));
    }
    return lists;
}

export function adjacentId(jobs, current, step) {
    const index = jobs.findIndex((job) => taskIdForJob(job) === current);
    return index < 0 ? '' : taskIdForJob(jobs[index + step]);
}

// Only group the visible queue. The source list of a published note can
// include clips already studied or skipped, which must not reappear here.
export function topicGroups(queue) {
    const topics = new Map();
    const singles = [];
    for (const job of queue) {
        const topic = job.study_topic;
        if (!topic?.title) {
            singles.push(job);
            continue;
        }
        if (!topics.has(topic.title)) topics.set(topic.title, {...topic, jobs: []});
        topics.get(topic.title).jobs.push(job);
    }
    const groups = [...topics.values()].sort((a,b) => Number(!!b.url) - Number(!!a.url));
    return {groups, singles, topics};
}
