// @vitest-environment jsdom

// 有问题 after 2026-12-03: the page counts only the records that still need the
// user. The service answers per row (``problem``: open / dismissed_at /
// resolved_by, from backend/core/problem_records.py), so an agent's list_tasks
// counts the same records.
// Requirements:
// - the chip's count and the filter keep only rows whose problem is open: a
//   problem later solved by another run of the same recording, and one the
//   user said 不管了 about, are out;
// - 不管了 is offered on a card that counts as a problem, and only there;
//   a dismissed card offers 放回有问题 instead;
// - a card a later run solved offers neither;
// - a row from an older service (no ``problem``) still counts by its outcome.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

let tasks = [];
const ingestJobs = vi.fn();
const deleteJob = vi.fn(async () => ({}));
const markProblemDismissed = vi.fn(async (taskId, dismissed) => ({
    task_id: taskId, status: 'completed', updated_at: '2026-12-03T10:00:00Z',
    metadata: {problem_dismissed_at: dismissed ? '2026-12-03T06:00:00Z' : null},
    // The answer carries the whole answer, as GET /jobs does, so the row the
    // page drops into its list says the same thing.
    problem: {kind: 'failed', base: true, open: !dismissed, reason: '这段录音里没检测到人声', dismissed_at: dismissed ? '2026-12-03T06:00:00Z' : '', resolved_by: ''},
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
            pinJob: async () => ({}),
            markChatUse: async () => ({}),
            markProblemDismissed,
            retryJob: async () => ({}),
            stopJobStep: async () => ({}),
            resumeJob: async () => ({}),
            createVideoSourceJob: async () => ({}),
            downloadJobMedia: async () => ({}),
            openOutputFolder: async () => ({}),
        }),
    };
});

const {default: AgentTasks} = await import('./agent-tasks.jsx');

const record = (id, problem, extra = {}) => ({
    task_id: id,
    status: 'failed',
    source_type: 'video',
    source_filename: `${id}.mp4`,
    error_reason: '这段录音里没检测到人声',
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    // The mark lives in metadata (what the list's marks merge keeps), and the
    // card reads it from there.
    metadata: {display_title: `录像 ${id}`, ...(problem?.dismissed_at ? {problem_dismissed_at: problem.dismissed_at} : {})},
    result: {task_id: id, summary_error: '这段录音里没检测到人声'},
    problem,
    ...extra,
});

const open = {kind: 'failed', base: true, open: true, reason: '这段录音里没检测到人声', dismissed_at: '', resolved_by: ''};
const solved = {kind: 'failed', base: true, open: false, reason: '这段录音里没检测到人声', dismissed_at: '', resolved_by: 'newer'};
const dismissed = {kind: 'failed', base: true, open: false, reason: '这段录音里没检测到人声', dismissed_at: '2026-12-03T06:00:00Z', resolved_by: ''};

const mount = () => render(<MemoryRouter initialEntries={['/agent']}><AgentTasks/></MemoryRouter>);

const cardTitles = () => screen.getAllByRole('article').map((card) => within(card).getByRole('heading').textContent);

afterEach(() => {
    cleanup();
    ingestJobs.mockClear();
    markProblemDismissed.mockClear();
    deleteJob.mockClear();
});

describe('有问题 counts only what still needs the user', () => {
    it('counts the open ones, not the solved or dismissed ones', () => {
        tasks = [record('open', open), record('solved', solved), record('dismissed', dismissed)];
        mount();
        expect(screen.getByRole('button', {name: /有问题/}).textContent).toBe('有问题1');
        expect(screen.getByRole('button', {name: /全部/}).textContent).toContain('3');
    });

    it('shows only the open ones under 有问题', () => {
        tasks = [record('open', open), record('solved', solved), record('dismissed', dismissed)];
        mount();
        fireEvent.click(screen.getByRole('button', {name: /有问题/}));
        expect(cardTitles()).toEqual(['录像 open']);
    });

    // The service decides; a page served by an older one has no answer per row
    // and keeps counting by the outcome, as it did.
    it('still counts a failed record from an older service, which sends no problem', () => {
        const {problem: _problem, ...older} = record('older', open);
        tasks = [older];
        mount();
        expect(screen.getByRole('button', {name: /有问题/}).textContent).toBe('有问题1');
    });
});

describe('不管了 on a problem card', () => {
    it('is offered on a problem card only', () => {
        tasks = [record('open', open), record('solved', solved)];
        mount();
        const cards = screen.getAllByRole('article');
        fireEvent.click(within(cards[0]).getByRole('button', {name: '更多'}));
        expect(screen.getByRole('menuitem', {name: '不管了'})).toBeTruthy();
        fireEvent.click(within(cards[0]).getByRole('button', {name: '更多'}));
        fireEvent.click(within(cards[1]).getByRole('button', {name: '更多'}));
        expect(screen.queryByRole('menuitem', {name: '不管了'})).toBeNull();
        expect(screen.queryByRole('menuitem', {name: '放回有问题'})).toBeNull();
    });

    it('takes the record out and puts the answered row into the list', async () => {
        tasks = [record('open', open)];
        mount();
        fireEvent.click(within(screen.getByRole('article')).getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '不管了'}));
        await waitFor(() => expect(markProblemDismissed).toHaveBeenCalledWith('open', true));
        await waitFor(() => expect(ingestJobs).toHaveBeenCalledTimes(1));
        expect(ingestJobs.mock.calls[0][0][0].metadata.problem_dismissed_at).toBe('2026-12-03T06:00:00Z');
        // The row that goes into the list already says it no longer counts.
        expect(ingestJobs.mock.calls[0][0][0].problem.open).toBe(false);
    });

    it('offers 放回有问题 on a dismissed card, and puts it back', async () => {
        tasks = [record('dismissed', dismissed)];
        mount();
        fireEvent.click(within(screen.getByRole('article')).getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '放回有问题'}));
        await waitFor(() => expect(markProblemDismissed).toHaveBeenCalledWith('dismissed', false));
    });
});

// 2026-12-11: hard-to-fix records piled up under 有问题; each one cost the menu
// and a confirmation to clear. A failed record has nothing to pin.
describe('deleting from a problem card', () => {
    const transcribed = (id) => record(id, open, {status: 'completed', result: {task_id: id, transcript_text: '有转录', artifacts: {playback_audio: 'a.m4a'}}});

    it('puts 删除 on the right of a problem card, and not in its menu', () => {
        tasks = [record('open', open), record('solved', solved)];
        mount();
        const [problemCard, solvedCard] = screen.getAllByRole('article');
        expect(within(problemCard).getByTestId('task-quick-delete')).toBeTruthy();
        expect(within(solvedCard).queryByTestId('task-quick-delete')).toBeNull();
        fireEvent.click(within(problemCard).getByRole('button', {name: '更多'}));
        expect(screen.queryByRole('menuitem', {name: '删除记录'})).toBeNull();
    });

    it('deletes a failed link that kept nothing at once', async () => {
        tasks = [record('open', open, {source_type: 'video_link', source_filename: '', result: null})];
        mount();
        fireEvent.click(screen.getByTestId('task-quick-delete'));
        await waitFor(() => expect(deleteJob).toHaveBeenCalledTimes(1));
        expect(deleteJob.mock.calls[0][0]).toBe('open');
        expect(screen.queryByRole('alertdialog')).toBeNull();
    });

    it('still asks before deleting one that kept a transcript', async () => {
        tasks = [transcribed('kept')];
        mount();
        fireEvent.click(screen.getByTestId('task-quick-delete'));
        expect(await screen.findByRole('alertdialog')).toBeTruthy();
        expect(deleteJob).not.toHaveBeenCalled();
    });

    // The download finished, then the task failed: the task holds the only
    // copy of the video, and deleting it removes that copy too.
    it('still asks before deleting a failed link whose video was downloaded', async () => {
        tasks = [record('dl', open, {result: null, metadata: {display_title: '录像 dl', video_source: {file_path: '/x/dl.mp4', downloaded_at: '2026-12-01T10:00:00Z'}}})];
        mount();
        fireEvent.click(screen.getByTestId('task-quick-delete'));
        expect(await screen.findByRole('alertdialog')).toBeTruthy();
        expect(deleteJob).not.toHaveBeenCalled();
    });

    it('still asks before deleting a failed uploaded file', async () => {
        tasks = [record('up', open, {result: null})];
        mount();
        fireEvent.click(screen.getByTestId('task-quick-delete'));
        expect(await screen.findByRole('alertdialog')).toBeTruthy();
        expect(deleteJob).not.toHaveBeenCalled();
    });

    it('has no 置顶 on a failed record', () => {
        tasks = [record('solved', solved)];
        mount();
        expect(screen.queryByTestId('task-pin')).toBeNull();
    });
});
