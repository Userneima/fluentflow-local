// @vitest-environment jsdom

// 边看边问 (decisions 6.133, 6.134), from the requirements: kept questions come
// back when the box opens; an answer shows as it is written and can be
// stopped, and a stopped one is not kept; clearing takes two clicks; a passage
// from 问这段 goes with the question and decides where the answer goes in the
// note; a cited time plays only where something was said.

import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import AskPanel from './editor-ask-panel.jsx';

const api = {askAboutRecording: vi.fn(), listAskTurns: vi.fn(), forgetAskTurns: vi.fn()};
vi.mock('../app/shared.jsx', () => ({useApi: () => api}));

const NOTE = '# 笔记\n\n## 一、发版\n\n每两周发一次版。\n\n## 二、计划\n\n按季度排。\n';
const KEPT = {id: 1, question: '为什么两周？', at: 30, passage: '', answer: '因为 [00:31] 讲到节奏，[09:59] 也提过。', model: 'claude/sonnet（订阅）'};

const baseProps = (saveNote) => ({
    lang: 'zh',
    taskId: 't1',
    canAsk: true,
    clock: () => 42,
    seek: vi.fn(),
    canPlay: (seconds) => seconds < 120,
    noteMarkdown: NOTE,
    noteRows: [],
    canSaveToNote: true,
    saveNote,
    noteSaveStatus: 'saved',
    askRequest: null,
});

const renderPanel = (props = {}) => {
    const saveNote = vi.fn();
    const view = render(<AskPanel {...baseProps(saveNote)} {...props}/>);
    return {...view, saveNote};
};

const open = async () => {
    fireEvent.click(screen.getByTestId('ask-open'));
    await waitFor(() => expect(api.listAskTurns).toHaveBeenCalled());
};

const ask = (text) => {
    fireEvent.change(screen.getByTestId('ask-input'), {target: {value: text}});
    fireEvent.click(screen.getByTestId('ask-send'));
};

afterEach(cleanup);

beforeEach(() => {
    localStorage.clear();
    api.askAboutRecording.mockReset();
    api.listAskTurns.mockReset().mockResolvedValue({turns: [], answeredBy: 'subscription'});
    api.forgetAskTurns.mockReset().mockResolvedValue(1);
});

describe('边看边问 box', () => {
    it('shows the questions kept for this recording when it opens, with only playable times as buttons', async () => {
        api.listAskTurns.mockResolvedValue({turns: [KEPT], answeredBy: 'subscription'});
        renderPanel();
        await open();
        expect(await screen.findByText('为什么两周？')).toBeTruthy();
        expect(api.listAskTurns).toHaveBeenCalledWith('t1');
        expect(screen.getByRole('button', {name: '00:31'})).toBeTruthy();
        expect(screen.queryByRole('button', {name: '09:59'})).toBeNull();
        expect(screen.getByText('09:59').tagName).toBe('SPAN');
    });

    it('shows the answer as it is written, then keeps it', async () => {
        let finish;
        api.askAboutRecording.mockImplementation((taskId, body, {onText}) => new Promise((resolve) => {
            onText('先说');
            finish = () => { onText('结论。'); resolve({id: 2, ...body, answer: '先说结论。'}); };
        }));
        renderPanel();
        await open();
        ask('这里讲什么？');
        expect(api.askAboutRecording.mock.calls[0][1]).toEqual({question: '这里讲什么？', at: 42, passage: '', passageAt: null});
        expect(await screen.findByText('先说')).toBeTruthy();
        expect(screen.getByTestId('ask-stop')).toBeTruthy();
        await act(async () => { finish(); });
        expect(screen.getByText('先说结论。')).toBeTruthy();
        expect(screen.getByTestId('ask-turn')).toBeTruthy();
        expect(screen.getByTestId('ask-send')).toBeTruthy();
    });

    it('says it is searching the web before the words come, and links the pages it read', async () => {
        let finish;
        api.askAboutRecording.mockImplementation((taskId, body, {onText, onStatus}) => new Promise((resolve) => {
            onStatus('searching_web');
            finish = () => { onText('见 [官方文档](https://example.com/doc)。'); resolve({id: 3, ...body, answer: '见 [官方文档](https://example.com/doc)。'}); };
        }));
        renderPanel();
        await open();
        ask('最新版本是多少？');
        expect((await screen.findByTestId('ask-status')).textContent).toContain('正在联网搜索');
        await act(async () => { finish(); });
        expect(screen.queryByTestId('ask-status')).toBeNull();
        const link = screen.getByRole('link', {name: '官方文档'});
        expect(link.getAttribute('href')).toBe('https://example.com/doc');
        expect(link.getAttribute('target')).toBe('_blank');
    });

    it('stops following a growing answer once the reader scrolls up, keeps their place when it ends, and follows a new question', async () => {
        const answers = [];
        api.askAboutRecording.mockImplementation((taskId, body, {onText}) => new Promise((resolve) => {
            answers.push({onText, finish: (text) => resolve({id: answers.length + 10, ...body, answer: text})});
        }));
        renderPanel();
        await open();
        const list = screen.getByTestId('ask-list');
        let height = 1000;
        Object.defineProperty(list, 'scrollHeight', {configurable: true, get: () => height});
        Object.defineProperty(list, 'clientHeight', {configurable: true, get: () => 300});
        ask('第一问');
        await waitFor(() => expect(answers).toHaveLength(1));
        act(() => answers[0].onText('开头'));
        expect(list.scrollTop).toBe(1000);

        list.scrollTop = 100;
        fireEvent.scroll(list);
        height = 1600;
        act(() => answers[0].onText('又写了一大段'));
        expect(list.scrollTop).toBe(100);
        // A button says the answer goes on below and takes the reader back.
        fireEvent.click(screen.getByTestId('ask-to-bottom'));
        expect(list.scrollTop).toBe(1600);
        expect(screen.queryByTestId('ask-to-bottom')).toBeNull();
        list.scrollTop = 100;
        fireEvent.scroll(list);
        expect(screen.getByTestId('ask-to-bottom').textContent).toContain('下面在继续写');
        await act(async () => answers[0].finish('开头又写了一大段'));
        await screen.findByTestId('ask-send');
        expect(list.scrollTop).toBe(100);

        height = 2000;
        ask('第二问');
        await waitFor(() => expect(answers).toHaveLength(2));
        expect(list.scrollTop).toBe(2000);
    });

    it('stops an answer on request; the part written stays on the page, marked not kept, and cannot go into the note', async () => {
        api.askAboutRecording.mockImplementation((taskId, body, {onText, signal}) => new Promise((resolve, reject) => {
            onText('写到一半');
            signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
        }));
        renderPanel();
        await open();
        ask('问一个');
        await screen.findByText('写到一半');
        await act(async () => { fireEvent.click(screen.getByTestId('ask-stop')); });
        expect(screen.getByText(/已停止，这条没有保存/)).toBeTruthy();
        expect(screen.queryByTestId('ask-save')).toBeNull();
        expect(screen.queryByTestId('ask-error')).toBeNull();
    });

    it('gives the question back with the reason when asking fails', async () => {
        api.askAboutRecording.mockRejectedValue(new Error('这个 Claude 账号的用量到上限了'));
        renderPanel();
        await open();
        ask('问一个');
        expect((await screen.findByTestId('ask-error')).textContent).toBe('这个 Claude 账号的用量到上限了');
        expect(screen.getByTestId('ask-input').value).toBe('问一个');
    });

    it('clears the kept questions only on a second click', async () => {
        api.listAskTurns.mockResolvedValue({turns: [KEPT], answeredBy: 'subscription'});
        renderPanel();
        await open();
        await screen.findByText('为什么两周？');
        fireEvent.click(screen.getByTestId('ask-clear'));
        expect(api.forgetAskTurns).not.toHaveBeenCalled();
        expect(screen.getByTestId('ask-clear').textContent).toBe('再点一次清空');
        await act(async () => { fireEvent.click(screen.getByTestId('ask-clear')); });
        expect(api.forgetAskTurns).toHaveBeenCalledWith('t1');
        expect(screen.queryByText('为什么两周？')).toBeNull();
    });

    it('opens with a passage handed over by 问这段, asks with it, and saves the answer after that paragraph', async () => {
        api.askAboutRecording.mockImplementation(async (taskId, body) => ({id: 3, ...body, answer: '就是固定节奏。'}));
        const {rerender, saveNote} = renderPanel();
        rerender(<AskPanel {...baseProps(saveNote)} askRequest={{text: '每两周发一次版。', at: 23, nonce: 1}}/>);
        await waitFor(() => expect(screen.getByTestId('ask-panel')).toBeTruthy());
        expect(screen.getAllByText('每两周发一次版。').length).toBe(1);
        ask('什么意思？');
        expect(api.askAboutRecording.mock.calls[0][1].passageAt).toBe(23);
        expect(api.askAboutRecording.mock.calls[0][1].passage).toBe('每两周发一次版。');
        await screen.findByText('就是固定节奏。');
        fireEvent.click(screen.getByTestId('ask-save'));
        const saved = saveNote.mock.calls[0][0];
        expect(saved.indexOf('> [!question]')).toBeGreaterThan(saved.indexOf('每两周发一次版。'));
        expect(saved.indexOf('> [!question]')).toBeLessThan(saved.indexOf('## 二、计划'));
    });

    it('uses the saved position of a repeated passage when reopening a recording', async () => {
        const passage = '固定节奏。';
        const noteMarkdown = '开始。\n\n固定节奏。\n\n再来。\n\n固定节奏。\n\n结束。';
        const passageAt = noteMarkdown.lastIndexOf(passage);
        api.listAskTurns.mockResolvedValue({turns: [{...KEPT, passage, passageAt}], answeredBy: 'subscription'});
        const {saveNote} = renderPanel({noteMarkdown});
        await open();
        fireEvent.click(await screen.findByTestId('ask-save'));
        const saved = saveNote.mock.calls[0][0];
        expect(saved.indexOf('> [!question]')).toBeGreaterThan(passageAt);
        expect(saved.indexOf('> [!question]')).toBeLessThan(saved.indexOf('结束。'));
    });

    it('keeps an answer finished while the kept questions were still on their way', async () => {
        let deliver;
        api.listAskTurns.mockReturnValue(new Promise((resolve) => { deliver = resolve; }));
        api.askAboutRecording.mockImplementation(async (taskId, body) => ({id: 9, ...body, answer: '新的回答。'}));
        renderPanel();
        fireEvent.click(screen.getByTestId('ask-open'));
        ask('新问题');
        await screen.findByText('新的回答。');
        // The list was read before the new answer was kept.
        await act(async () => { deliver({turns: [KEPT], answeredBy: 'subscription'}); });
        expect(screen.getByText('新的回答。')).toBeTruthy();
        expect(screen.getByText('为什么两周？')).toBeTruthy();
        expect(screen.getAllByTestId('ask-turn').length).toBe(2);
    });

    it('can drop the passage before asking', async () => {
        renderPanel({askRequest: {text: '按季度排。', nonce: 1}});
        await waitFor(() => expect(screen.getByTestId('ask-passage-remove')).toBeTruthy());
        fireEvent.click(screen.getByTestId('ask-passage-remove'));
        expect(screen.queryByText('按季度排。')).toBeNull();
    });

    it('with no model here, keeps a question for the user\'s agent, offers the words to hand it, and shows its answer when saved', async () => {
        vi.useFakeTimers({shouldAdvanceTime: true});
        try {
            const writeText = vi.fn().mockResolvedValue(undefined);
            Object.defineProperty(navigator, 'clipboard', {value: {writeText}, configurable: true});
            api.listAskTurns.mockResolvedValue({turns: [], answeredBy: 'agent'});
            renderPanel();
            await open();
            expect(screen.getByText(/由你自己的 agent 用它的订阅/)).toBeTruthy();
            const waitingTurn = {id: 5, question: '这里讲什么？', at: 42, passage: '', answer: '', model: 'agent', pending: true};
            api.askAboutRecording.mockResolvedValue(waitingTurn);
            ask('这里讲什么？');
            expect(await screen.findByTestId('ask-waiting')).toBeTruthy();
            expect(screen.queryByTestId('ask-save')).toBeNull();
            fireEvent.click(screen.getByTestId('ask-copy-agent'));
            await waitFor(() => expect(writeText).toHaveBeenCalled());
            expect(writeText.mock.calls[0][0]).toContain('answer_recording_questions');
            api.listAskTurns.mockResolvedValue({turns: [{...waitingTurn, answer: '讲发版节奏 [00:31]。', model: 'claude-opus', pending: false}], answeredBy: 'agent'});
            await act(async () => { vi.advanceTimersByTime(3100); });
            expect(await screen.findByText(/讲发版节奏/)).toBeTruthy();
            expect(screen.queryByTestId('ask-waiting')).toBeNull();
            expect(screen.getByTestId('ask-save')).toBeTruthy();
        } finally {
            vi.useRealTimers();
        }
    });

    it('an agent\'s answer keeps where in the note the passage was selected, and a list read before 清空 does not bring cleared questions back', async () => {
        vi.useFakeTimers({shouldAdvanceTime: true});
        try {
            const twice = '# 笔记\n\n## 一、发版\n\n每两周发一次版。\n\n## 二、计划\n\n每两周发一次版。\n';
            const second = twice.lastIndexOf('每两周发一次版。');
            api.listAskTurns.mockResolvedValue({turns: [], answeredBy: 'agent'});
            const saveNote = vi.fn();
            const {rerender} = render(<AskPanel {...baseProps(saveNote)} noteMarkdown={twice}/>);
            rerender(<AskPanel {...baseProps(saveNote)} noteMarkdown={twice} askRequest={{text: '每两周发一次版。', at: second, nonce: 1}}/>);
            await waitFor(() => expect(api.listAskTurns).toHaveBeenCalled());
            const waitingTurn = {id: 7, question: '为什么？', at: 42, passage: '每两周发一次版。', answer: '', model: 'agent', pending: true};
            api.askAboutRecording.mockResolvedValue(waitingTurn);
            ask('为什么？');
            await screen.findByTestId('ask-waiting');
            api.listAskTurns.mockResolvedValue({turns: [{...waitingTurn, answer: '节奏固定。', pending: false}], answeredBy: 'agent'});
            await act(async () => { vi.advanceTimersByTime(3100); });
            await screen.findByText('节奏固定。');
            fireEvent.click(screen.getByTestId('ask-save'));
            const saved = saveNote.mock.calls[0][0];
            expect(saved.indexOf('> [!question]')).toBeGreaterThan(saved.indexOf('## 二、计划'));

            // A second question waits; a list read before 清空 arrives after it.
            api.askAboutRecording.mockResolvedValue({...waitingTurn, id: 8, question: '还有呢？', passage: ''});
            ask('还有呢？');
            await screen.findByTestId('ask-waiting');
            let late;
            api.listAskTurns.mockReturnValue(new Promise((resolve) => { late = resolve; }));
            await act(async () => { vi.advanceTimersByTime(3100); });
            fireEvent.click(screen.getByTestId('ask-clear'));
            await act(async () => { fireEvent.click(screen.getByTestId('ask-clear')); });
            await act(async () => { late({turns: [{...waitingTurn, answer: '节奏固定。', pending: false}, {...waitingTurn, id: 8, question: '还有呢？'}], answeredBy: 'agent'}); });
            expect(screen.queryByText('还有呢？')).toBeNull();
            expect(screen.queryByTestId('ask-waiting')).toBeNull();
        } finally {
            vi.useRealTimers();
        }
    });
});
