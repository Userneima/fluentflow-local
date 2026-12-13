// @vitest-environment jsdom

// The 有笔记 filter (2026-11-19, decision 6.77). Requirements:
// - 有笔记 shows only records with a note in FluentFlow, and counts them;
//   transcript-only records (an agent's batch of clips) and failed ones are left out;
// - the 全部 / 有笔记 choice is kept: the page opens the way it was left;
//   the other filters are not kept;
// - sent here to look at one task, the page shows every record.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

let tasks = [];
const deleteJob = vi.fn(async () => ({}));
const ingestJobs = vi.fn();
const writeReviewNote = vi.fn();
const markStudied = vi.fn(async (id) => ({task_id: id, status: 'completed', review_note_offer: true}));
const pinJob = vi.fn(async (taskId, pinned) => ({
    task_id: taskId, status: 'completed', updated_at: '2026-10-20T10:00:00Z',
    metadata: {pinned_at: pinned ? '2026-11-19T06:00:00Z' : null},
}));

vi.mock('../app/AppContext.jsx', () => ({
    useApp: () => ({
        tasks,
        currentJob: null,
        setCurrentJob: () => {},
        setLastResult: () => {},
        addToHistory: () => {},
        removeFromHistory: () => {},
        restoreTask: () => {},
        ingestJobs,
        markCancelled: () => {},
        revertCancelled: () => {},
        abortPendingUpload: () => {},
        runtimeConfig: {},
    }),
}));

vi.mock('../app/shared.jsx', async () => {
    const actual = await vi.importActual('../app/shared.jsx');
    return {
        ...actual,
        useI18n: () => ({t: (key) => key, lang: 'zh'}),
        useApi: () => ({
            getJob: async () => ({}),
            getJobs: async () => [],
            cancelJob: async () => ({}),
            deleteJob,
            pinJob, markStudied, writeReviewNote,
            retryJob: async () => ({}),
            createVideoSourceJob: async () => ({}),
            downloadJobMedia: async () => ({}),
            openOutputFolder: async () => ({}),
        }),
    };
});

const {default: AgentTasks} = await import('./agent-tasks.jsx');

const withNote = (id, updatedAt) => ({
    task_id: id, status: 'completed', source_type: 'video_file', source_filename: `${id}.mp4`,
    created_at: updatedAt, updated_at: updatedAt,
    metadata: {display_title: `录像 ${id}`},
    result: {task_id: id, summary_status: 'completed', summary_chars: 1200, transcript_text: '有转录'},
});
const transcriptOnly = (id, updatedAt) => ({
    task_id: id, status: 'completed', source_type: 'video_link', source_filename: `${id}.mp4`,
    created_at: updatedAt, updated_at: updatedAt,
    metadata: {display_title: `短片 ${id}`, cut: false},
    result: {task_id: id, summary_status: 'skipped', summary_skipped: true, summary_chars: 0, transcript_text: '有转录'},
});
const failedClip = (id, updatedAt) => ({
    task_id: id, status: 'failed', source_type: 'video_link', created_at: updatedAt, updated_at: updatedAt,
    metadata: {display_title: `失败 ${id}`}, error_reason: 'no speech', result: {},
});

const mount = (state) => render(
    <MemoryRouter initialEntries={[state ? {pathname: '/agent', state} : '/agent']}><AgentTasks/></MemoryRouter>,
);
const titles = () => screen.queryAllByRole('article').map((card) => within(card).getByRole('heading').textContent);

afterEach(() => {
    cleanup();
    window.localStorage.clear();
});

describe('the 有笔记 filter', () => {
    const list = () => [
        transcriptOnly('clip1', '2026-11-19T10:00:00Z'),
        failedClip('clip2', '2026-11-19T09:00:00Z'),
        withNote('course', '2026-11-03T10:00:00Z'),
        transcriptOnly('clip3', '2026-11-02T10:00:00Z'),
    ];

    it('shows only records with a note, and counts them', () => {
        tasks = list();
        mount();
        const notes = screen.getByRole('button', {name: /有笔记/});
        expect(notes.textContent).toContain('1');
        fireEvent.click(notes);
        expect(titles()).toEqual(['录像 course']);
    });

    it('opens the way it was left', () => {
        tasks = list();
        mount();
        fireEvent.click(screen.getByRole('button', {name: /有笔记/}));
        cleanup();
        mount();
        expect(screen.getByRole('button', {name: /有笔记/}).getAttribute('aria-pressed')).toBe('true');
        expect(titles()).toEqual(['录像 course']);
        fireEvent.click(screen.getByRole('button', {name: /全部/}));
        cleanup();
        mount();
        expect(titles()).toHaveLength(4);
    });

    it('does not keep the other filters', () => {
        tasks = list();
        mount();
        fireEvent.click(screen.getByRole('button', {name: /有问题/}));
        cleanup();
        mount();
        expect(screen.getByRole('button', {name: /全部/}).getAttribute('aria-pressed')).toBe('true');
    });

    it('shows every record when sent to look at one task', () => {
        window.localStorage.setItem('fluentflow_records_filter', 'notes');
        tasks = list();
        mount({highlightTaskId: 'clip1'});
        expect(titles()).toContain('短片 clip1');
    });
});

it('finds a pinned note by title, file and opening, and combines notes with unfinished', () => {
    const stamp = '2026-11-25T01:00:00Z';
    const lesson = withNote('001', stamp);
    lesson.metadata.pinned_at = stamp;
    lesson.result.note_title = '网络课程';
    lesson.result.summary_markdown = '开头有 TCP' + '示'.repeat(240) + '尾部';
    const done = withNote('002', stamp);
    done.metadata.studied = {at: stamp, course: '课程'};
    tasks = [lesson, done, failedClip('003', stamp)];
    localStorage.setItem('fluentflow_playback_position_001', JSON.stringify({time: 125, duration: 360}));
    mount();
    expect(screen.getByText('正在学')).toBeTruthy();
    expect(screen.getByText('上次看到 02:05')).toBeTruthy();
    expect(screen.getByRole('button', {name: '继续学习'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button', {name: /有笔记/}));
    fireEvent.click(screen.getByRole('checkbox', {name: '只看未学完'}));
    expect(titles()).toEqual(['网络课程']);
    fireEvent.click(screen.getByRole('checkbox', {name: '只看未学完'}));
    expect(titles()).toHaveLength(2);
    for (const value of ['网络', 'tcp', '001.mp4', '录像 001', '尾部']) {
        fireEvent.change(screen.getByRole('searchbox'), {target: {value}});
        expect(titles()).toEqual(value === '尾部' ? [] : ['网络课程']);
    }
});

describe('learning library', () => {
    const lesson = (id, seconds, metadata = {}) => {
        const job = withNote(id, '2026-11-03T10:00:00Z');
        return {...job, study_course: 'Course', metadata: {...job.metadata, ...metadata},
            result: {...job.result, audio_duration_seconds: 100, debreath: {plan: {source_duration_seconds: seconds}}}};
    };
    it('confirms deletion from long lessons and protects busy records', async () => {
        tasks = [lesson('long', 901), {...lesson('busy', 901), activity: {busy: true}}];
        render(<MemoryRouter><AgentTasks learning/></MemoryRouter>);
        const more = (name) => fireEvent.click(within(screen.getByText(name).closest('article')).getByRole('button', {name: '更多'}));
        more('录像 busy');
        expect(screen.queryByText('删除记录')).toBeNull();
        fireEvent.keyDown(document, {key: 'Escape'});
        more('录像 long');
        fireEvent.click(await screen.findByText('删除记录'));
        expect(deleteJob).not.toHaveBeenCalled();
        fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));
        await vi.waitFor(() => expect(deleteJob).toHaveBeenCalledWith('long', {}));
    });
    it('offers one topic note, limits selection to visible clips and searches by topic', async () => {
        const topic = {title:'模型评测', guide:'比较两个结果', url:'https://my.feishu.cn/docx/sample', covered:true};
        tasks = [{...lesson('one', 900), study_topic:topic}, {...lesson('two', 300), study_topic:{...topic,covered:false}},
            {...lesson('skip', 300, {study_skipped:true}), study_topic:topic}, lesson('other', 100)];
        render(<MemoryRouter><AgentTasks learning/></MemoryRouter>);
        fireEvent.click(screen.getByRole('button', {name: /短视频/}));
        expect(screen.getByRole('link', {name:'看总笔记'}).getAttribute('href')).toBe(topic.url);
        expect(screen.getByText('1 条未纳入总笔记')).toBeTruthy();
        expect(screen.getByText('录像 one').closest('details').open).toBe(false);
        fireEvent.click(screen.getByLabelText('全选 模型评测'));
        expect(screen.getByRole('button', {name:'标为学完 2'})).toBeTruthy();
        fireEvent.change(screen.getByRole('searchbox'), {target:{value:'模型评测'}});
        expect(screen.getByText('录像 one').closest('details').open).toBe(true);
        expect(screen.queryByText('录像 other')).toBeNull();
        expect(screen.queryByRole('button', {name:/标为学完/})).toBeNull();
    });
    it('opens long lessons first, uses the original duration and remembers the short queue', () => {
        tasks = [lesson('long', 901), lesson('clip', 900), failedClip('failed', '2026-11-03T10:00:00Z')];
        const show = () => render(<MemoryRouter><AgentTasks learning/></MemoryRouter>);
        show();
        expect(titles()).toEqual(['录像 long']);
        fireEvent.click(screen.getByRole('button', {name: /短视频/}));
        expect(titles()).toEqual(['录像 clip']);
        cleanup();
        show();
        expect(titles()).toEqual(['录像 clip']);
        fireEvent.click(screen.getByRole('button', {name: /全部记录/}));
        expect(screen.getByText(/失败或取消/)).toBeTruthy();
    });
    it('asks separately about sending single and batch reviews to Feishu', async () => {
        tasks = [lesson('one', 300), lesson('two', 400)];
        render(<MemoryRouter><AgentTasks learning/></MemoryRouter>);
        fireEvent.click(screen.getByRole('button', {name: /短视频/}));
        fireEvent.click(screen.getAllByRole('button', {name: '学完了'})[0]);
        await screen.findByText('给这篇写复习笔记吗？');
        fireEvent.click(screen.getByText('先不写'));
        await vi.waitFor(() => expect(screen.getAllByRole('checkbox')[0].disabled).toBe(false));
        expect(writeReviewNote).not.toHaveBeenCalled();
        fireEvent.click(screen.getAllByRole('checkbox')[0]);
        fireEvent.click(screen.getByRole('button', {name: /标为学完/}));
        fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));
        await screen.findByText('为其中 2 篇写复习笔记吗？');
        expect(writeReviewNote).not.toHaveBeenCalled();
        fireEvent.click(screen.getByText('写 2 篇复习笔记'));
        await vi.waitFor(() => expect(writeReviewNote).toHaveBeenCalledTimes(2));
    });
    it('counts pinned lessons once and excludes skipped or studied clips from navigation', async () => {
        const {learningLists, adjacentId} = await import('./agent-tasks-learning.js');
        const jobs = [lesson('first', 900), lesson('skipped', 300, {study_skipped: true}),
            lesson('second', 10), lesson('pin', 901, {pinned_at: '2026-11-03T10:00:00Z'}),
            lesson('done', 902, {studied: {at: '2026-11-03T10:00:00Z', course: 'Course'}})];
        const lists = learningLists(jobs, 'zh', 'course');
        expect(lists.courses.get('Course')).toMatchObject({total: 2, done: 1, jobs: []});
        expect(lists.pinned).toEqual([jobs[3]]);
        expect(lists.skipped).toEqual([jobs[1]]);
        expect(lists.studied.ordered).toEqual([jobs[4]]);
        expect(adjacentId(lists.short, 'first', 1)).toBe('second');
        expect(adjacentId(lists.short, 'first', -1)).toBe('');
        expect(adjacentId(lists.short, 'second', -1)).toBe('first');
    });
});
