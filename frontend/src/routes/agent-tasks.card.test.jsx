// @vitest-environment jsdom

// A finished record on the records page, mounted. Written from the walkthrough
// of 2026-10-22:
// - the badge says what actually came out: a task whose note was not written
//   does not wear a green 已完成 (item 9);
// - "删除记录" sits in a "更多" menu and still asks before deleting (item 14);
// - the title opens the editor with the task in the address, and a task whose
//   cut has places left to judge says so there, so the editor can take the
//   owner to them (item 10; the editor side is the editor's own work).
// Records page redesign, 2026-10-23: a finished record with nothing wrong has
// no badge, the facts are small blocks without the processing time, the cut
// block opens the processing report in place, and the row has no "查看结果"
// button; the right side holds only the folder and "更多" icon buttons.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {MemoryRouter, Route, Routes, useLocation} from 'react-router-dom';

let tasks = [];
const deleteJob = vi.fn(async () => ({}));
const downloadJobMedia = vi.fn(async () => ({}));

vi.mock('../app/AppContext.jsx', () => ({
    useApp: () => ({
        tasks,
        currentJob: null,
        setCurrentJob: () => {},
        setLastResult: () => {},
        addToHistory: () => {},
        removeFromHistory: () => {},
        restoreTask: () => {},
        ingestJobs: () => {},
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
            retryJob: async () => ({}),
            createVideoSourceJob: async () => ({}),
            downloadJobMedia,
            openOutputFolder: async () => ({}),
        }),
    };
});

const {default: AgentTasks} = await import('./agent-tasks.jsx');

const finished = (id, result) => ({
    task_id: id,
    status: 'completed',
    source_type: 'video_file',
    source_filename: `${id}.mp4`,
    created_at: '2026-10-20T10:00:00Z',
    updated_at: '2026-10-20T10:00:00Z',
    metadata: {display_title: `录像 ${id}`},
    result: {task_id: id, summary_status: 'completed', summary_chars: 1200, transcript_text: '有转录', ...result},
});

const EditorAddress = () => {
    const location = useLocation();
    return <p data-testid="editor-address">{`${location.pathname}${location.search}`}</p>;
};

const mount = () => render(
    <MemoryRouter initialEntries={['/agent']}>
        <Routes>
            <Route path="/agent" element={<AgentTasks/>}/>
            <Route path="/editor" element={<EditorAddress/>}/>
            <Route path="/tasks/:taskId/agent" element={<EditorAddress/>}/>
        </Routes>
    </MemoryRouter>,
);

afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    deleteJob.mockClear();
});

describe('a finished record', () => {
    it('says the note was not written instead of 已完成', () => {
        tasks = [finished('a', {summary_status: 'failed', summary_chars: 0, summary_error: 'timeout'})];
        mount();
        expect(screen.getByTestId('task-outcome').textContent).toBe('笔记没生成');
    });

    it('keeps 删除记录 in the 更多 menu, and still asks before deleting', async () => {
        tasks = [finished('a', {})];
        mount();
        expect(screen.queryByRole('button', {name: '删除记录'})).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '删除记录'}));
        const dialog = await screen.findByRole('alertdialog');
        expect(dialog.textContent).toContain('confirm.deleteRecordDesc');
        expect(deleteJob).not.toHaveBeenCalled();
        fireEvent.click(within(dialog).getByTestId('confirm-dialog-confirm'));
        await waitFor(() => expect(deleteJob).toHaveBeenCalledWith('a', {}));
        expect(screen.queryByRole('alertdialog')).toBeNull();
    });

    // The transcript is stored while the note (or the cut, the export) still
    // runs: the card says 写笔记中, and the service refuses to delete that task
    // (the running step would write it back). The menu must not offer it then.
    it('does not offer 删除记录 while a later step is still running', () => {
        tasks = [{...finished('n', {summary_status: 'pending'}), activity: {busy: true, current_step: 'note', label: '写笔记中'}}];
        mount();
        expect(screen.getByTestId('task-outcome').textContent).toBe('写笔记中');
        fireEvent.click(screen.getByRole('button', {name: '更多'}));
        expect(screen.queryByRole('menuitem', {name: '删除记录'})).toBeNull();
        expect(screen.getByRole('menuitem', {name: '停下这一步'})).toBeTruthy();
    });

    // Push review 2026-11-09: a failed download used to go to the page-wide
    // error bar, which the next poll clears and which sits above a long list.
    it('says a failed cut-file download on the card whose button was pressed', async () => {
        tasks = [finished('u', {
            debreath: {status: 'completed', rendered: true},
            artifacts: {debreath_media: {filename: 'u_debreath.mp4'}},
        })];
        downloadJobMedia.mockRejectedValueOnce(new Error('剪后文件读不到了'));
        mount();
        fireEvent.click(screen.getByRole('button', {name: '下载剪后文件'}));
        expect((await screen.findByTestId('retry-error')).textContent).toContain('剪后文件读不到了');
        expect(downloadJobMedia).toHaveBeenCalledWith('u', 'debreath_media', 'u_debreath.mp4');
    });

    // 只下载视频 (2026-11-20): the task stopped at the video on purpose, so it
    // says 已下载 and shows no cut or note block that would read as missing.
    it('names a download-only task 已下载, without cut or note blocks', () => {
        tasks = [finished('d', {download_only: true, downloaded_file: '/x/d.mp4', summary_status: null, summary_chars: 0, transcript_text: ''})];
        mount();
        // 只下载的 sits in the quiet group at the bottom (decision 6.119).
        fireEvent.click(screen.getByRole('button', {name: /只转录或下载的/}));
        expect(screen.getByTestId('task-outcome').textContent).toBe('已下载');
        const card = screen.getByTestId('task-outcome').closest('article');
        expect(card.textContent).not.toContain('去气口');
        expect(card.textContent).not.toContain('笔记');
    });

    it('carries no badge when nothing is wrong, the same as the start page', () => {
        tasks = [finished('a', {})];
        mount();
        expect(screen.queryByTestId('task-outcome')).toBeNull();
        expect(screen.queryByText('已完成')).toBeNull();
    });

    it('opens the editor from the title, with no separate 查看结果 button', async () => {
        tasks = [finished('a', {debreath: {status: 'completed', survey: {has_report: true, to_judge: 0}}})];
        mount();
        expect(screen.queryByRole('button', {name: '查看结果'})).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: '录像 a'}));
        expect((await screen.findByTestId('editor-address')).textContent).toBe('/editor?task=a');
    });

    // The task's processing page (steps and the failure diagnosis) is reached
    // from the record's 更多 menu (lane-two review, 2026-10-23).
    it('opens the processing steps from the 更多 menu', async () => {
        tasks = [finished('a', {})];
        mount();
        fireEvent.click(screen.getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '处理过程'}));
        expect((await screen.findByTestId('editor-address')).textContent).toBe('/tasks/a/agent');
    });

    it('tells the editor there are places left to judge', async () => {
        tasks = [finished('b', {debreath: {status: 'completed', survey: {has_report: true, to_judge: 4}}})];
        mount();
        fireEvent.click(screen.getByRole('button', {name: '录像 b'}));
        expect((await screen.findByTestId('editor-address')).textContent).toBe('/editor?task=b&review=cut');
    });

    it('stops asking for a judgement once reminders are turned off, on a card already showing', async () => {
        // 2026-12-04 review, B1: the row came back with 0 and the same
        // timestamp, but the mounted card kept the old count and still opened
        // the report.
        tasks = [finished('b', {debreath: {status: 'completed', survey: {has_report: true, to_judge: 4}}})];
        const view = mount();
        tasks = [finished('b', {debreath: {status: 'completed', survey: {has_report: true, to_judge: 0}}})];
        view.rerender(
            <MemoryRouter initialEntries={['/agent']}>
                <Routes>
                    <Route path="/agent" element={<AgentTasks/>}/>
                    <Route path="/editor" element={<EditorAddress/>}/>
                </Routes>
            </MemoryRouter>,
        );
        fireEvent.click(screen.getByRole('button', {name: '录像 b'}));
        expect((await screen.findByTestId('editor-address')).textContent).toBe('/editor?task=b');
    });
});

// Walkthrough 2026-10-22, items 7, 8 and 13: a record is one compact row with
// its facts on one line and the output folder behind a button, the three stat
// tiles are gone, and a hundred records can be searched and filtered.
describe('the list of records', () => {
    const withFolder = (id, result) => finished(id, {output_folder: {path: `/Users/me/Movies/${id}/很长很长的产出文件夹路径`}, ...result});

    it('keeps duration visible and moves cut and note size into details', () => {
        tasks = [withFolder('a', {audio_duration_seconds: 3110, debreath: {status: 'completed', plan: {cut_count: 501, removed_seconds: 1136}}})];
        mount();
        const facts = screen.getByTestId('task-facts').textContent;
        expect(facts).toMatch(/51 分 50 秒/);
        expect(screen.queryByText(/去气口|笔记 1200 字/)).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: '详情'}));
        expect(screen.getByText('去气口 剪掉 18 分 56 秒')).toBeTruthy();
        expect(screen.getByText('笔记 1200 字')).toBeTruthy();
        // How long processing took is not on the row any more.
        expect(facts).not.toMatch(/处理|占原时长/);
        expect(screen.queryByText(/很长很长的产出文件夹路径/)).toBeNull();
        expect(screen.getByRole('button', {name: '打开文件夹'}).getAttribute('title')).toMatch(/很长很长的产出文件夹路径/);
    });

    it('has no stat tiles', () => {
        tasks = [finished('a', {})];
        mount();
        expect(screen.queryByText('历史记录')).toBeNull();
        expect(screen.queryByText('排队中')).toBeNull();
    });

    it('says what is running only while something is', () => {
        tasks = [finished('a', {})];
        const {unmount} = mount();
        expect(screen.queryByTestId('live-summary')).toBeNull();
        unmount();
        tasks = [finished('a', {}), {task_id: 'r', status: 'running', stage: 'stt', progress: 40, created_at: '2026-10-22T10:00:00Z', metadata: {display_title: '在转的'}}];
        mount();
        expect(screen.getByTestId('live-summary').textContent).toBe('1 个在处理');
    });

    // Review 2026-10-22: a finished task still writing its note, or redoing its
    // cut, is in progress for the filter and the count alike.
    it('counts a task still writing its note or redoing its cut as in progress', () => {
        tasks = [
            finished('ok', {}),
            finished('writing', {summary_status: 'pending', summary_chars: 0}),
            finished('recut', {debreath: {status: 'running'}}),
        ];
        mount();
        expect(screen.getByTestId('live-summary').textContent).toBe('2 个在处理');
        fireEvent.click(screen.getByRole('button', {name: /进行中/}));
        const titles = screen.queryAllByRole('heading', {level: 2}).map((node) => node.textContent).sort();
        expect(titles).toEqual(['录像 recut', '录像 writing']);
    });

    // 2026-11-14 (owner): the card's step line and its badge said 写笔记 and
    // 写笔记中 for the same task, each from its own check; one label now.
    it('names a note being written the same way on the step line and the badge', () => {
        const progress = {writer: 'fluentflow', stage: 'planning', started_at: 0, elapsed_seconds: 5};
        tasks = [{
            task_id: 'w', status: 'running', stage: 'summary', progress: 70,
            created_at: '2026-10-22T10:00:00Z', metadata: {display_title: '在写的'},
            activity: {busy: true, current_step: 'note', label: '正在写笔记', note_progress: progress},
        }];
        mount();
        expect(screen.getByTestId('task-outcome').textContent).toBe('写笔记中 · 定章节');
        expect(screen.getAllByText('写笔记中 · 定章节').length).toBeGreaterThan(1);
        expect(screen.queryByText(/^写笔记 ·/)).toBeNull();
    });

    it('filters to records waiting for a judgement, and to records with a problem', () => {
        tasks = [
            finished('ok', {}),
            finished('judge', {debreath: {status: 'completed', survey: {to_judge: 2}}}),
            finished('nonote', {summary_status: 'failed', summary_chars: 0}),
            {...finished('bad', {}), status: 'failed', result: null},
        ];
        mount();
        const titles = () => screen.queryAllByRole('heading', {level: 2}).map((node) => node.textContent);
        expect(titles()).toHaveLength(4);
        fireEvent.click(screen.getByRole('button', {name: /待你判断/}));
        expect(titles()).toEqual(['录像 judge']);
        fireEvent.click(screen.getByRole('button', {name: /有问题/}));
        expect(titles().sort()).toEqual(['录像 bad', '录像 nonote']);
        fireEvent.click(screen.getByRole('button', {name: /全部/}));
        expect(titles()).toHaveLength(4);
    });

    it('finds records by title', () => {
        tasks = [finished('a', {}), {...finished('b', {}), metadata: {display_title: '罗福莉访谈'}}];
        mount();
        fireEvent.change(screen.getByRole('searchbox'), {target: {value: '福莉'}});
        expect(screen.queryAllByRole('heading', {level: 2}).map((node) => node.textContent)).toEqual(['罗福莉访谈']);
        fireEvent.change(screen.getByRole('searchbox'), {target: {value: '没有这个'}});
        expect(screen.getByText('没有符合的记录。')).toBeTruthy();
    });

    it('opens the processing report in one click on details, and closes it again', () => {
        tasks = [finished('a', {debreath: {status: 'completed', survey: {has_report: true, to_judge: 0}, plan: {cut_count: 3, removed_seconds: 223}}})];
        mount();
        expect(screen.queryByTestId('cut-report-panel')).toBeNull();
        const cut = screen.getByRole('button', {name: '详情'});
        fireEvent.click(cut);
        expect(screen.getByTestId('cut-report-panel')).toBeTruthy();
        expect(cut.getAttribute('aria-expanded')).toBe('true');
        fireEvent.click(cut);
        expect(screen.queryByTestId('cut-report-panel')).toBeNull();
    });

    it('has no page header with refresh or add task', () => {
        tasks = [finished('a', {})];
        mount();
        expect(screen.queryByRole('heading', {level: 1})).toBeNull();
        expect(screen.queryByRole('button', {name: '刷新'})).toBeNull();
        expect(screen.queryByRole('link', {name: '添加任务'})).toBeNull();
    });

    it('keeps the 更多 button in the same slot whether or not a record has an output folder', () => {
        tasks = [withFolder('a', {}), finished('b', {})];
        mount();
        const slots = screen.getAllByRole('button', {name: '更多'}).map((button) => button.closest('span')?.previousElementSibling?.className || '');
        expect(slots).toHaveLength(2);
        slots.forEach((className) => expect(className).toMatch(/size-7/));
    });

    it('cancels a running task from the 更多 menu, after asking', async () => {
        tasks = [{task_id: 'r', status: 'running', stage: 'stt', progress: 40, created_at: '2026-10-22T10:00:00Z', metadata: {display_title: '在转的'}}];
        mount();
        expect(screen.queryByRole('button', {name: '取消'})).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '取消任务'}));
        const dialog = await screen.findByRole('alertdialog');
        expect(within(dialog).getByTestId('confirm-dialog-cancel').textContent).toBe('confirm.keepTask');
        fireEvent.click(within(dialog).getByTestId('confirm-dialog-cancel'));
        await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    });

    // Review 2026-10-23: the two layout promises had no test. A fact block is
    // never cut short with an ellipsis, and a long title can always be read in
    // full on hover.
    it('never truncates a fact block, and keeps the full title on hover', () => {
        const longTitle = '对罗福莉的3.5小时访谈：AI范式已然巨变！OpenClaw、智能体框架、Agent范式很吃Post-train、卡的分配比例、巨变下的组织';
        tasks = [{...withFolder('a', {audio_duration_seconds: 12840, debreath: {status: 'completed', survey: {has_report: true, to_judge: 0}, plan: {cut_count: 9, removed_seconds: 685}}}), metadata: {display_title: longTitle}}];
        mount();
        const clipping = /(^|\s)(truncate|overflow-hidden|text-ellipsis|line-clamp-\d)(\s|$)/;
        const facts = screen.getByTestId('task-facts');
        expect(facts.className).not.toMatch(clipping);
        expect(facts.parentElement.className).not.toMatch(clipping);
        Array.from(facts.children).forEach((block) => {
            expect(block.className).not.toMatch(clipping);
        });
        expect(screen.getByRole('heading', {level: 2}).getAttribute('title')).toBe(longTitle);
    });

    it('shows the cut summary without opening a missing report', () => {
        tasks = [
            finished('a', {debreath: {status: 'completed', survey: {has_report: true}, plan: {cut_count: 3, removed_seconds: 223}}}),
            finished('b', {debreath: {status: 'completed', plan: {cut_count: 3, removed_seconds: 46}}}),
        ];
        mount();
        fireEvent.click(screen.getAllByRole('button', {name: '详情'})[1]);
        expect(screen.getByText(/去气口 剪掉 46 秒/)).toBeTruthy();
        expect(screen.queryByTestId('cut-report-panel')).toBeNull();
    });
});

// Review 2026-10-23: a failed or cancelled task shows only the steps it got to.
// Its cut and note blocks used to read "未剪（旧任务）" and "等处理": it is not
// an old task, and it is not waiting for anything.
describe('a failed or cancelled record', () => {
    const failedLink = (id, status, result = null) => ({
        task_id: id,
        status,
        source_type: 'video_link',
        created_at: '2026-10-23T10:00:00Z',
        updated_at: '2026-10-23T10:00:00Z',
        error_reason: 'download failed',
        metadata: {display_title: `抖音视频链接 ${id}`},
        result,
    });

    it('does not claim the cut or the note is pending', () => {
        tasks = [failedLink('f', 'failed'), failedLink('c', 'cancelled')];
        mount();
        screen.getAllByTestId('task-facts').forEach((facts) => {
            expect(facts.textContent).not.toMatch(/去气口|笔记|旧任务|等处理/);
        });
    });

    it('links to the original video or 图文 so it can be checked there', () => {
        tasks = [
            {...failedLink('d', 'failed'), metadata: {display_title: '图文', video_source_url: 'https://www.douyin.com/note/769'}},
            {...failedLink('s', 'failed'), metadata: {display_title: '分享', video_source_input_preview: '6.43 复制打开抖音，看看【某人的作品】标题... https://v.douyin.com/5MH8Sj7x-o8/ abc'}},
        ];
        mount();
        const links = screen.getAllByTestId('task-source-link');
        expect(links.map((link) => link.getAttribute('href'))).toEqual(['https://www.douyin.com/note/769', 'https://v.douyin.com/5MH8Sj7x-o8/']);
        links.forEach((link) => {
            expect(link.textContent).toBe('打开原链接');
            expect(link.getAttribute('target')).toBe('_blank');
        });
    });

    it('does not link a finished record that has nothing wrong', () => {
        tasks = [{...finished('ok'), metadata: {display_title: '好的', video_source_url: 'https://www.douyin.com/video/1'}}];
        mount();
        expect(screen.queryByTestId('task-source-link')).toBeNull();
    });

    it('still shows a step it did finish', () => {
        tasks = [failedLink('n', 'failed', {summary_chars: 800, debreath: {status: 'completed', plan: {cut_count: 2, removed_seconds: 30}}})];
        mount();
        const facts = screen.getByTestId('task-facts').textContent;
        expect(facts).toMatch(/去气口 剪掉 30 秒/);
        expect(facts).toMatch(/笔记 800 字/);
    });
});

it('keeps one pinned heading during a recut, and lets the reader skip cut review without losing the warning', async () => {
    tasks = [
        finished('a', {audio_duration_seconds: 60, debreath: {status: 'completed', survey: {has_report: true, to_judge: 4}}}),
        finished('b', {debreath: {status: 'running'}}),
        finished('c', {}),
    ];
    tasks.forEach((job, index) => { job.metadata.pinned_at = `2026-12-10T10:00:0${3 - index}Z`; });
    localStorage.setItem('fluentflow_playback_position_a', JSON.stringify({time: 90, duration: 120}));
    mount();
    expect(screen.getAllByText('正在学')).toHaveLength(1);
    expect(screen.queryByText(/上次看到/)).toBeNull();
    const card = screen.getByText('录像 a').closest('article');
    expect(within(card).getByTestId('task-outcome')).toBeTruthy();
    fireEvent.click(within(card).getByRole('button', {name: '继续学习'}));
    expect((await screen.findByTestId('editor-address')).textContent).toBe('/editor?task=a');
});

it('shows playable length for a cut recording and keeps original length in details', () => {
    const lesson = finished('shorter', {
        task_id: 'shorter', audio_duration_seconds: 600, transcript_media: 'debreath_media',
        artifacts: {debreath_media: {filename: 'shorter.mp4'}},
        debreath: {status: 'completed', plan: {kept_seconds: 360, source_duration_seconds: 600, removed_seconds: 240}},
    });
    lesson.metadata.pinned_at = '2026-12-10T10:00:00Z';
    tasks = [lesson];
    localStorage.setItem('fluentflow_playback_position_shorter', JSON.stringify({time: 410, duration: 600}));
    mount();
    expect(screen.queryByText(/上次看到/)).toBeNull();
    expect(screen.getByTestId('task-facts').textContent).toMatch(/^6 分/);
    fireEvent.click(screen.getByRole('button', {name: '详情'}));
    expect(screen.getByText(/原片 10 分/)).toBeTruthy();
});
