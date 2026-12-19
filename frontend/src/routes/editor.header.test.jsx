// @vitest-environment jsdom

// The editor's slim header (界面优化清单线二第 8 条). Written from the checklist:
//   - One thin row: 处理记录 / task name on the left, one status in the middle
//     only when something needs the user (clicking it goes there), 打开文件夹
//     on the right.
//   - Gone: the big title, transcription time, the output path line, 重写笔记,
//     导出到飞书, the more menu, the transcript's 导出, the note's 下载笔记 and
//     the 处理记录 button at the bottom right.
//   - Without a note, the note pane says so with a 写笔记 button; with a note,
//     no such button.

import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {useState} from 'react';
import {MemoryRouter, Route, Routes, useLocation} from 'react-router-dom';

const runtimeConfig = {allowedSttProviders: ['local'], defaultSttProvider: 'local', limits: {}};

let jobs = {};
let getJobCalls = [];

vi.mock('../app/AppContext.jsx', async () => {
    const React = await vi.importActual('react');
    const Ctx = React.createContext(null);
    return {AppCtx: Ctx, useApp: () => React.useContext(Ctx)};
});

vi.mock('../app/shared.jsx', async () => {
    const actual = await vi.importActual('../app/shared.jsx');
    return {
        ...actual,
        useI18n: () => ({t: (key) => key, lang: 'zh'}),
        useSettings: () => ({loadSettings: () => ({}), saveSettings: () => {}}),
        // One object for the whole page, as the real useApi gives (useMemo).
        useApi: () => (globalThis.__headerV2TestApi ||= {
            processVideoSSE: async () => ({}),
            fetchJobArtifactFile: async () => new File(['x'], 'x'),
            downloadJobMedia: async () => {},
            recordEvent: () => {},
            getJob: async (taskId) => {
                getJobCalls.push(taskId);
                if (!jobs[taskId]) {
                    const err = new Error('Job not found');
                    err.status = 404;
                    throw err;
                }
                return jobs[taskId];
            },
            saveTranscriptEdit: async () => ({}),
            saveSummaryEdit: async () => ({}),
            getCredentialsStatus: async () => null,
            pinJob: async (taskId, pinned) => {
                globalThis.__headerPinCalls.push([taskId, pinned]);
                // The whole record, as POST /jobs/{id}/pin answers.
                return {task_id: taskId, status: 'completed', metadata: {pinned_at: pinned ? '2026-11-19T06:00:00Z' : null},
                    result: {task_id: taskId, raw_segments: [{text: 'a'}], stt_raw_segments: [{text: 'a'}]}};
            },
            markStudied: async (taskId, studied, verdict) => {
                globalThis.__headerStudyCalls.push([taskId, studied, verdict ?? null]);
                return {task_id: taskId, status: 'completed', metadata: {pinned_at: null, studied: studied ? {at: '2026-11-25T06:00:00Z', verdict, course: '实战 1'} : null},
                    result: {task_id: taskId, display_segments: [{text: 'a'}], source_stt_raw_segments: [{text: 'a'}]},
                    review_note_offer: Boolean(studied && globalThis.__headerOffer)};
            },
            writeReviewNote: async (taskId) => {
                globalThis.__headerWriteCalls.push(taskId);
                return {task_id: taskId, status: 'completed', metadata: {studied: {at: '2026-11-25T06:00:00Z'}, review_note_auto: {state: 'writing'}},
                    result: {task_id: taskId}};
            },
        }),
    };
});

const {AppCtx} = await import('../app/AppContext.jsx');
const {default: Editor} = await import('./editor.jsx');

const Address = () => {
    const location = useLocation();
    return <output data-testid="address">{location.pathname + location.search}</output>;
};

const Harness = ({initial}) => {
    const [lastResult, setLastResult] = useState(initial);
    // The shared list as the app keeps it: rows ingested replace their task's.
    const [tasks, setTasks] = useState(globalThis.__headerTasks);
    const value = {
        lastResult,
        setLastResult,
        lastSourceFile: null,
        setLastSourceFile: () => {},
        addToHistory: () => {},
        currentJob: null,
        setCurrentJob: () => {},
        addLarkExport: () => {},
        runtimeConfig,
        tasks,
        ingestJobs: (rows) => {
            globalThis.__headerIngested.push(rows);
            setTasks((current) => [...rows, ...(current || []).filter((job) => !rows.some((row) => row.task_id === job.task_id))]);
        },
    };
    return (
        <AppCtx.Provider value={value}>
            <Editor/>
            <Address/>
        </AppCtx.Provider>
    );
};

const mount = (url, initial = null) => render(
    <MemoryRouter initialEntries={[url]}>
        <Routes><Route path="/editor" element={<Harness initial={initial}/>}/></Routes>
    </MemoryRouter>,
);

const address = () => screen.getByTestId('address').textContent;

const task = (id, extra = {}) => ({
    task_id: id,
    filename: `${id}.mp4`,
    display_title: `课程 ${id}`,
    transcript_text: 'hello there, this is long enough to be a whole transcript. '.repeat(8),
    segments: [{start: 0, end: 3, text: 'hello'}],
    summary_markdown: 'note',
    summary_status: 'completed',
    ...extra,
});

// A cut whose report asks the user about two places, one answered already.
const judgedCut = (verdicts = {a: 'agree'}) => ({
    status: 'completed',
    survey: {
        report: {
            before_seconds: 600,
            after_seconds: 420,
            sections: [
                {judge: true, title: '需要你判断', items: [
                    {key: 'a', ref: 'r-a', action: 'removed', start: 10, end: 14, seconds: 4, text: '一段停顿', doubt: '可能是在思考'},
                    {key: 'b', ref: 'r-b', action: 'removed', start: 30, end: 33, seconds: 3, text: '一句口误', doubt: '也可能是重点'},
                ]},
                {title: '剪掉的空白', items: [{key: 'c', ref: 'r-c', action: 'removed', start: 40, end: 42, seconds: 2, text: '空白'}]},
            ],
        },
        verdicts,
    },
});

beforeEach(() => {
    jobs = {};
    getJobCalls = [];
    URL.createObjectURL = () => 'blob:x';
    URL.revokeObjectURL = () => {};
    globalThis.fetch = vi.fn(async (url) => {
        const match = String(url).match(/\/jobs\/([^/?#]+)$/);
        if (match && jobs[match[1]]) {
            return new Response(JSON.stringify(jobs[match[1]]), {status: 200, headers: {'content-type': 'application/json'}});
        }
        const type = String(url).includes('playback_audio') ? 'audio/mpeg' : 'video/mp4';
        return new Response('x', {status: 206, headers: {'content-type': type}});
    });
});

afterEach(() => {
    vi.restoreAllMocks();
    delete navigator.clipboard;
    cleanup();
});


const withFolder = (extra = {}) => task('t1', {output_folder: {path: '/Users/me/Movies/课程 t1'}, stt_elapsed_seconds: 30, ...extra});

globalThis.__headerTasks = [];
globalThis.__headerIngested = [];
globalThis.__headerPinCalls = [];
globalThis.__headerStudyCalls = [];
globalThis.__headerOffer = false;
globalThis.__headerWriteCalls = [];

// Pinning from the note page (2026-11-19): the header has a pin button whose
// state is the shared task list's; clicking it sends the opposite state and
// puts the answered row into that list.
describe('the pin button in the header', () => {
    afterEach(() => {
        globalThis.__headerTasks = [];
        globalThis.__headerIngested = [];
        globalThis.__headerPinCalls = [];
    });

    it('pins an unpinned task', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {}}];
        // The task's own record says what the list says.
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        const pin = await screen.findByTestId('editor-pin');
        expect(pin.getAttribute('aria-pressed')).toBe('false');
        expect(pin.textContent).toContain('置顶');
        fireEvent.click(pin);
        await waitFor(() => expect(globalThis.__headerPinCalls).toEqual([['t1', true]]));
        await waitFor(() => expect(globalThis.__headerIngested.at(-1)[0].metadata.pinned_at).toBeTruthy());
        // Its state and marks only, not the transcript (review of 5554f67).
        const [row] = globalThis.__headerIngested.at(-1);
        expect(row.__marksOnly).toBe(true);
        expect(row.result.raw_segments).toBe(null);
        expect(row.result.stt_raw_segments).toBe(null);
    });

    it('shows a pinned task as pressed and unpins it', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {pinned_at: '2026-11-19T06:00:00Z'}}];
        // The task's own record says what the list says.
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        const pin = await screen.findByTestId('editor-pin');
        expect(pin.getAttribute('aria-pressed')).toBe('true');
        expect(pin.textContent).toContain('已置顶');
        fireEvent.click(pin);
        await waitFor(() => expect(globalThis.__headerPinCalls).toEqual([['t1', false]]));
    });
});

// 学完了 (2026-11-25): one click marks the note studied and unpins it; once
// studied the button only offers taking the mark back (2026-12-01: it no
// longer asks 好用 / 有错 / 有漏; the changes he made are kept either way).
// No note, no button.
describe('the studied button in the header', () => {
    afterEach(() => {
        globalThis.__headerTasks = [];
        globalThis.__headerIngested = [];
        globalThis.__headerStudyCalls = [];
    });

    it('marks a note studied and puts the answered row into the list', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {pinned_at: '2026-11-19T06:00:00Z'}}];
        // The task's own record says what the list says.
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        const studied = await screen.findByTestId('editor-studied');
        expect(studied.textContent).toContain('学完了');
        fireEvent.click(studied);
        await waitFor(() => expect(globalThis.__headerStudyCalls).toEqual([['t1', true, null]]));
        await waitFor(() => expect(globalThis.__headerIngested.at(-1)[0].metadata.studied.at).toBeTruthy());
        const [row] = globalThis.__headerIngested.at(-1);
        expect(row.__marksOnly).toBe(true);
        expect(row.result.display_segments).toBe(null);
        expect(row.result.source_stt_raw_segments).toBe(null);
    });

    // 2026-12-11: a note kept in Feishu is offered its review note after the
    // click; it is written only on a yes, and the header says it is being written.
    it('asks before writing the review note the service offers, and writes it on yes', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {}}];
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        globalThis.__headerOffer = true;
        globalThis.__headerWriteCalls = [];
        mount('/editor', result);
        fireEvent.click(await screen.findByTestId('editor-studied'));
        fireEvent.click(await screen.findByTestId('confirm-dialog-confirm'));
        await waitFor(() => expect(globalThis.__headerWriteCalls).toEqual(['t1']));
        expect((await screen.findByTestId('editor-review-note')).textContent).toContain('复习笔记写着');
        globalThis.__headerOffer = false;
    });

    it('writes nothing when he says not now, and asks nothing when not offered', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {}}];
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        globalThis.__headerOffer = true;
        globalThis.__headerWriteCalls = [];
        mount('/editor', result);
        fireEvent.click(await screen.findByTestId('editor-studied'));
        fireEvent.click(await screen.findByTestId('confirm-dialog-cancel'));
        await waitFor(() => expect(screen.queryByTestId('confirm-dialog-confirm')).toBeNull());
        expect(globalThis.__headerWriteCalls).toEqual([]);
        globalThis.__headerOffer = false;
    });

    it('reads the task again while the review note is written, until it is done', async () => {
        vi.useFakeTimers({shouldAdvanceTime: true});
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {
            studied: {at: '2026-11-25T06:00:00Z'}, review_note_auto: {state: 'writing'}}}];
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        expect((await screen.findByTestId('editor-review-note')).textContent).toContain('写着');
        jobs.t1 = {...jobs.t1, metadata: {studied: {at: '2026-11-25T06:00:00Z'}, review_note_auto: {state: 'written'}}};
        await vi.advanceTimersByTimeAsync(61_000);
        await waitFor(() => expect(screen.queryByTestId('editor-review-note')).toBeNull());
        vi.useRealTimers();
    });

    it('says when the review note was not written and offers writing it again', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {
            studied: {at: '2026-11-25T06:00:00Z'}, review_note_auto: {state: 'failed', reason: '额度用完了'}}}];
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        const line = await screen.findByTestId('editor-review-note');
        expect(line.textContent).toContain('没写成');
        expect(line.getAttribute('title')).toContain('额度用完了');
        fireEvent.click(screen.getByTestId('editor-studied'));
        expect(await screen.findByRole('menuitem', {name: '再写复习笔记'})).toBeTruthy();
    });

    it('shows the mark once studied and only offers taking it back', async () => {
        const result = withFolder();
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {studied: {at: '2026-11-25T06:00:00Z', verdict: null}}}];
        // The task's own record says what the list says.
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        const studied = await screen.findByTestId('editor-studied');
        expect(studied.textContent).toContain('已学完');
        fireEvent.click(studied);
        for (const gone of ['好用', '有错', '有漏']) {
            expect(screen.queryByRole('menuitem', {name: gone})).toBeNull();
        }
        fireEvent.click(await screen.findByRole('menuitem', {name: '取消学完'}));
        await waitFor(() => expect(globalThis.__headerStudyCalls).toEqual([['t1', false, null]]));
    });

    it('is not offered without a note', async () => {
        const result = withFolder({summary_markdown: '', summary_status: 'skipped', summary_skipped: true});
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {}}];
        // The task's own record says what the list says.
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        await screen.findByTestId('editor-pin');
        expect(screen.queryByTestId('editor-studied')).toBeNull();
    });

    it('is not offered for a note kept only in this browser', async () => {
        const {task_id: _none, ...result} = withFolder();
        mount('/editor', result);
        await screen.findByTestId('editor-pin');
        expect(screen.queryByTestId('editor-studied')).toBeNull();
    });
});

describe('the slim header', () => {
    it('is one row: records / task name and the folder, nothing else', async () => {
        const result = withFolder();
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const header = await screen.findByTestId('editor-header');
        // The full note is on the page before anything about it is asserted.
        await waitFor(() => expect(document.querySelector('.cm-content')).toBeTruthy());
        expect(header.textContent).toContain('处理记录');
        expect(header.textContent).toContain('课程 t1');
        expect(screen.getByRole('button', {name: /打开文件夹/})).toBeTruthy();
        for (const gone of ['edit.regenerate', 'edit.export', 'edit.sttElapsed', '产出在']) {
            expect(document.body.textContent).not.toContain(gone);
        }
        expect(screen.queryByRole('button', {name: '更多操作'})).toBeNull();
        // The Obsidian/Notion export menu sits on the note pane, not in this row.
        expect(within(header).queryByRole('button', {name: '导出'})).toBeNull();
        expect(screen.queryByText('dl.summary')).toBeNull();
        expect(screen.getAllByRole('link', {name: '处理记录'})).toHaveLength(1);
        expect(screen.queryByTestId('editor-header-status')).toBeNull();
        expect(screen.queryByTestId('write-note')).toBeNull();
        expect(screen.queryByTestId('lark-export-link')).toBeNull();
        await waitFor(() => expect(address()).toBe('/editor?task=t1'));
    });

    it('opens the Feishu document the note was exported to, named on hover', async () => {
        const result = withFolder({lark_response: {url: 'https://feishu.example/doc'}, lark_doc_title: '课程 t1 笔记'});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const link = await screen.findByTestId('lark-export-link');
        expect(link.getAttribute('href')).toBe('https://feishu.example/doc');
        expect(link.getAttribute('title')).toContain('课程 t1 笔记');
        expect(link.textContent).toContain('飞书');
    });

    // The page is opened on the phone (decision 6.115), so the computer's
    // button copies its link instead of opening it here.
    it('copies the review page link instead of opening it, and says so', async () => {
        const writeText = vi.fn(async () => {});
        Object.defineProperty(navigator, 'clipboard', {value: {writeText}, configurable: true});
        const result = withFolder({review_page: {url: 'https://review.example/n/abc'}});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const button = await screen.findByTestId('review-page-link');
        expect(button.tagName).toBe('BUTTON');
        expect(button.hasAttribute('href')).toBe(false);
        expect(button.textContent).toContain('存疑核对');
        expect(button.getAttribute('title')).toContain('到手机上打开');
        fireEvent.click(button);
        await waitFor(() => expect(writeText).toHaveBeenCalledWith('https://review.example/n/abc'));
        await waitFor(() => expect(button.textContent).toContain('已复制，手机上打开'));
        // Nothing moved: the note stays where it was.
        expect(address()).toBe('/editor?task=t1');
    });

    it('says so when the link could not be copied', async () => {
        const writeText = vi.fn(async () => { throw new Error('denied'); });
        Object.defineProperty(navigator, 'clipboard', {value: {writeText}, configurable: true});
        document.execCommand = vi.fn(() => false);
        const result = withFolder({review_page: {url: 'https://review.example/n/abc'}});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const button = await screen.findByTestId('review-page-link');
        fireEvent.click(button);
        await waitFor(() => expect(button.textContent).toContain('没复制上'));
        // The link is handed over in a field it can be selected from.
        const field = await screen.findByTestId('review-page-link-field');
        expect(field.value).toBe('https://review.example/n/abc');
        expect(button.getAttribute('title')).toContain('https://review.example/n/abc');
    });

    it('shows the reason before a first review link exists', async () => {
        const reason = '存疑核对页没发出去。下次导出或改笔记时会再试。';
        const result = withFolder({review_page_error: reason});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        expect((await screen.findByTestId('editor-header-status')).title).toBe(reason);
        expect(screen.queryByTestId('review-page-link')).toBeNull();
    });

    it('says why the review page is not whole when hovering it', async () => {
        const reason = '存疑核对页已发，但第 2 处没找到对应的话（页面上这几处没有音频）；下次会再试。';
        const result = withFolder({review_page: {url: 'https://review.example/n/abc'}, review_page_error: reason});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const button = await screen.findByTestId('review-page-link');
        expect(button.getAttribute('title')).toContain(reason);
    });

    it('offers 写笔记 for a note skipped on request too', async () => {
        const result = withFolder({summary_markdown: '', summary_status: 'skipped', summary_skipped: true});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        expect(await screen.findByTestId('write-note')).toBeTruthy();
        // Not 笔记没生成: the note was left out on request, which is not a fault
        // (the records card says 只有转录稿 / 已跳过 for the same task).
        expect((await screen.findByTestId('editor-header-status')).textContent).toBe('还没有笔记');
    });

    it('takes 笔记没生成 to the 写笔记 button', async () => {
        const result = withFolder({summary_markdown: '', summary_status: 'failed', summary_error: 'AI summarization returned empty result'});
        jobs.t1 = {task_id: 't1', result};
        const scrolled = [];
        Element.prototype.scrollIntoView = function scrollIntoView() { scrolled.push(this.getAttribute('data-testid')); };
        mount('/editor', result);
        fireEvent.click(await screen.findByTestId('editor-header-status'));
        expect(scrolled).toContain('write-note');
        expect(document.activeElement?.getAttribute('data-testid')).toBe('write-note');
    });

    it('links a failed note to the task\'s processing steps', async () => {
        const result = withFolder({summary_markdown: '', summary_status: 'failed', summary_error: 'AI summarization returned empty result'});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        expect((await screen.findByTestId('task-steps-link')).getAttribute('href')).toBe('/tasks/t1/agent');
    });

    it('shows the cut places waiting for a judgement and opens them', async () => {
        const result = withFolder({debreath: judgedCut()});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        const status = await screen.findByTestId('editor-header-status');
        expect(status.textContent).toBe('剪辑有 1 处需要你判断');
        fireEvent.click(status);
        expect(await screen.findByRole('dialog')).toBeTruthy();
    });

    // A clip the user only wanted read in the conversation: its cut places are
    // not announced, even though the report still has them.
    it('does not announce cut places on a record used only in a conversation', async () => {
        const result = withFolder({debreath: judgedCut()});
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {chat_use_at: '2026-12-01T06:00:00Z'}}];
        jobs.t1 = {...globalThis.__headerTasks[0], result};
        mount('/editor', result);
        await screen.findByTestId('transcript-scroll');
        // The cut has one place open (judgedCut leaves 'b'), and no other
        // status applies to this task.
        expect(screen.queryByTestId('editor-header-status')).toBeNull();
    });

    it('says when there is no note, with a 写笔记 button in the note pane', async () => {
        const result = withFolder({summary_markdown: '', summary_status: 'failed', summary_error: 'AI summarization returned empty result'});
        jobs.t1 = {task_id: 't1', result};
        mount('/editor', result);
        expect((await screen.findByTestId('editor-header-status')).textContent).toBe('笔记没生成');
        fireEvent.click(await screen.findByTestId('write-note'));
        const dialog = await screen.findByRole('dialog');
        expect(dialog.textContent).toContain('edit.regenerateConfirmTitle');
        // The dialog writes a note for a task that has none: it says so.
        const {msgs} = await import('../app/shared.jsx');
        expect(msgs.zh['edit.regenerateConfirmTitle']).toBe('写笔记');
        expect(msgs.zh['edit.regenerateConfirmAction']).toBe('开始写');
        expect(msgs.zh['edit.regenerateConfirmDesc']).not.toMatch(/重写|替换/);
    });
});

// 置顶 and 学完了 on a fresh load (to-do 2026-11-25): the shared list holds the
// browser's cached copy until the whole list arrives, which took seconds; the
// header says what the task's own record says as soon as it is read.
describe('the header on a fresh load', () => {
    afterEach(() => {
        globalThis.__headerTasks = [];
        globalThis.__headerIngested = [];
    });

    it('shows the pin and the studied mark from the task it opens, before the list arrives', async () => {
        jobs.t1 = {task_id: 't1', status: 'completed', result: withFolder(),
            metadata: {pinned_at: '2026-11-19T06:00:00Z', studied: {at: '2026-11-25T06:00:00Z', verdict: null}}};
        // The cached list predates both.
        globalThis.__headerTasks = [{task_id: 't1', status: 'completed', metadata: {}}];
        mount('/editor?task=t1');

        await waitFor(() => expect(screen.getByTestId('editor-pin').getAttribute('aria-pressed')).toBe('true'));
        expect(screen.getByTestId('editor-studied').textContent).toContain('已学完');
    });
});
