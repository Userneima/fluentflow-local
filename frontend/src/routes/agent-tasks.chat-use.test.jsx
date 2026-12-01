// @vitest-environment jsdom

// A clip only used in the conversation (owner, 2026-12-01): the user had it read
// once while talking to an agent, never revisits it, never checks its cut.
// Requirements:
// - it is out of the records above: not in 全部's count, not in any filter;
// - it sits in its own group at the bottom, closed by default, and opening it
//   shows the same cards;
// - its cut places are not announced — no 「N 处待你判断」 badge on the card, and
//   opening it does not open the cut report;
// - the 更多 menu moves it into the group and back out.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

let tasks = [];
const ingestJobs = vi.fn();
const markChatUse = vi.fn(async (taskId, value) => ({
    task_id: taskId, status: 'completed', updated_at: '2026-10-20T10:00:00Z',
    metadata: {chat_use_at: value ? '2026-12-01T06:00:00Z' : null},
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
            deleteJob: async () => ({}),
            pinJob: async () => ({}),
            markChatUse,
            retryJob: async () => ({}),
            createVideoSourceJob: async () => ({}),
            downloadJobMedia: async () => ({}),
            openOutputFolder: async () => ({}),
        }),
    };
});

const {default: AgentTasks} = await import('./agent-tasks.jsx');

const record = (id, chatUseAt = null) => ({
    task_id: id,
    status: 'completed',
    source_type: 'video_file',
    source_filename: `${id}.mp4`,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    metadata: {display_title: `录像 ${id}`, chat_use_at: chatUseAt},
    result: {
        task_id: id, summary_status: 'completed', summary_chars: 1200, transcript_text: '有转录',
        // The cut left a place open; an ordinary record would announce it.
        debreath: {status: 'completed', survey: {has_report: true, to_judge: 1}},
    },
});

const mount = () => render(<MemoryRouter initialEntries={['/agent']}><AgentTasks/></MemoryRouter>);

const cardTitles = () => screen.getAllByRole('article').map((card) => within(card).getByRole('heading').textContent);

afterEach(() => {
    cleanup();
    ingestJobs.mockClear();
    markChatUse.mockClear();
});

describe('a clip only used in the conversation', () => {
    it('stays out of the count and the list, in its own closed group', () => {
        tasks = [record('course'), record('clip', '2026-12-01T06:00:00Z')];
        mount();
        expect(cardTitles()).toEqual(['录像 course']);
        const all = screen.getByRole('button', {name: /全部/});
        expect(all.textContent).toContain('1');
        const group = screen.getByTestId('records-chat-use');
        expect(group.textContent).toContain('对话里用的 1 条');
        expect(screen.queryByText('录像 clip')).toBeNull();
    });

    // The toolbar's "N 个在处理" counts the records above it; a conversation-only
    // clip processing behind the group must not make it climb (decision 6.116).
    it('stays out of the 在处理 count too', () => {
        tasks = [
            record('course'),
            {...record('clip', '2026-12-01T06:00:00Z'), status: 'running', task_state: 'running'},
        ];
        mount();
        expect(screen.queryByTestId('live-summary')).toBeNull();
    });

    it('shows the same card once the group is opened', () => {
        tasks = [record('course'), record('clip', '2026-12-01T06:00:00Z')];
        mount();
        fireEvent.click(screen.getByRole('button', {name: /对话里用的/}));
        expect(cardTitles()).toEqual(['录像 course', '录像 clip']);
    });

    it('does not announce the cut places it left open', () => {
        tasks = [record('clip', '2026-12-01T06:00:00Z')];
        mount();
        fireEvent.click(screen.getByRole('button', {name: /对话里用的/}));
        const card = screen.getByRole('article');
        expect(within(card).queryByText(/待你判断/)).toBeNull();
        expect(within(card).queryByTestId('task-outcome')?.textContent || '').not.toContain('待你判断');
    });

    it('moves a record into the group and back through the 更多 menu', async () => {
        tasks = [record('course')];
        mount();
        fireEvent.click(within(screen.getByRole('article')).getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '移到对话里用的'}));
        await waitFor(() => expect(markChatUse).toHaveBeenCalledWith('course', true));
        await waitFor(() => expect(ingestJobs).toHaveBeenCalledTimes(1));
        expect(ingestJobs.mock.calls[0][0][0].metadata.chat_use_at).toBe('2026-12-01T06:00:00Z');
    });

    it('offers 移回处理记录 on one of them', async () => {
        tasks = [record('clip', '2026-12-01T06:00:00Z')];
        mount();
        fireEvent.click(screen.getByRole('button', {name: /对话里用的/}));
        fireEvent.click(within(screen.getByRole('article')).getByRole('button', {name: '更多'}));
        fireEvent.click(screen.getByRole('menuitem', {name: '移回处理记录'}));
        await waitFor(() => expect(markChatUse).toHaveBeenCalledWith('clip', false));
    });
});
