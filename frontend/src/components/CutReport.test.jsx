// @vitest-environment jsdom

// Requirements (owner, 2026-10-15):
// - The task card offers the processing report; while items wait for the
//   user it says how many ("有 N 处需要你判断").
// - Only the first group asks: "剪得对" / "确实该保留" is recorded at once and the
//   item leaves the group for a folded "你已确认的", where it can be taken back;
//   "这段不该剪" / "这段应该剪掉" change the video and ask first.
// - Every other item is Claude's account: text, listen, and a quiet
//   "改成保留" / "改成剪掉" that also asks first. A count over many places has
//   no buttons at all.
// - Every change is in the bin at the bottom, undoable after asking.
// Owner, 2026-11-19 (decisions 2.18, 2.19): once the user kept agreeing with
// this judge the report offers, in his words, to close its reminders and
// keeps asking until he does (关闭提醒 / 继续问我). Closed, the group reads
// 默认照 AI 的判断 with why and 重新打开提醒; nothing is answered for him and
// each place can still be turned around.
// Owner, 2026-12-01: a report whose judge can never earn the offer says
// 以后都不问了 instead, which stops the asking about every judge at once.

import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {afterEach, describe, expect, it, vi} from 'vitest';
import {CutReport} from './CutReport.jsx';

vi.mock('../app/shared.jsx', () => ({API_BASE: '/api', apiFetch: vi.fn()}));
import {apiFetch} from '../app/shared.jsx';

afterEach(() => {
    cleanup();
    vi.clearAllMocks();
});

const JUDGE = {title: '需要你判断', folded: false, judge: true, items: [
    {ref: 'r1', key: 'k1', kind: 'removed_talk', action: 'removed', start: 832.4, end: 2316, seconds: 1483.6,
        text: '说完拜拜之后多录的', said: '好拜拜', doubt: '去掉的是有人说话的内容，请你确认。'},
]};
const READ = {title: '保留的画面', folded: false, items: [
    {ref: 'g2', key: 'k2', kind: 'long_gap', action: 'kept', start: 24, end: 55, seconds: 31, text: '在演示操作'},
]};
const SHORT = {title: '短停顿', folded: true, items: [
    {ref: 'short', key: 'short', kind: 'short_gaps', action: 'removed', seconds: 95, count: 120, text: '3 秒以下的停顿，全部剪掉。'},
]};
const REPORT = {before_seconds: 2316, after_seconds: 252, summary: '去掉了会后多录的部分。', sections: [JUDGE, READ, SHORT]};
const ok = (body) => Promise.resolve({ok: true, json: () => Promise.resolve(body)});
const listJob = (toJudge = 1) => ({task_id: 't1', result: {debreath: {survey: {has_report: true, to_judge: toJudge}}}});
const opened = (survey) => {
    apiFetch.mockImplementationOnce(() => ok({result: {debreath: {survey}}}));
    render(<CutReport job={listJob()}/>);
    fireEvent.click(screen.getByText('有 1 处需要你判断'));
};

describe('CutReport', () => {
    it('offers to close a judge\'s reminders and keeps asking until the user does', async () => {
        const offer = '这个 AI 的剪辑判断已多次确认，要关闭它的存疑提醒吗？';
        const closed = '你已关闭这个 AI 的存疑提醒（你确认过它 47 处判断、没改过），这些地方默认照它的判断，有不对的可以直接改。';
        apiFetch.mockImplementationOnce(() => ok({result: {debreath: {survey: {report: REPORT}}}, cut_standing: {offer: true, released: false, sentence: offer}}));
        render(<CutReport job={listJob()}/>);
        fireEvent.click(screen.getByText('有 1 处需要你判断'));
        await waitFor(() => screen.getByText(offer));
        expect(screen.getByText('需要你判断')).toBeTruthy();
        expect(screen.getByText('剪得对')).toBeTruthy();

        apiFetch.mockImplementationOnce(() => ok({standing: {offer: false, released: true, sentence: closed}}));
        fireEvent.click(screen.getByText('关闭提醒'));
        await waitFor(() => screen.getByText('默认照 AI 的判断'));
        expect(apiFetch.mock.calls.at(-1)[0]).toBe('/api/jobs/t1/cut-report/reminders');
        expect(JSON.parse(apiFetch.mock.calls.at(-1)[1].body)).toEqual({choice: 'close'});
        expect(screen.getByText(closed)).toBeTruthy();
        expect(screen.queryByText('需要你判断')).toBeNull();
        expect(screen.queryByText('剪得对')).toBeNull();
        expect(screen.getByText('改成保留')).toBeTruthy();
        expect(screen.getByText('重新打开提醒')).toBeTruthy();
    });

    it('stops asking about every judge from an old record the offer never reaches', async () => {
        const stopped = '你已关掉所有 AI 的剪辑存疑提醒：这些地方默认照 AI 的判断，有不对的可以直接改；改过一处会重新打开提醒。';
        apiFetch.mockImplementationOnce(() => ok({result: {debreath: {survey: {report: REPORT}}}, cut_standing: {offer: false, released: false, sentence: null}}));
        render(<CutReport job={listJob()}/>);
        fireEvent.click(screen.getByText('有 1 处需要你判断'));
        const stop = await waitFor(() => screen.getByText('以后都不问了'));
        apiFetch.mockImplementationOnce(() => ok({standing: {offer: false, released: true, all_closed: true, sentence: stopped}}));

        fireEvent.click(stop);

        await waitFor(() => screen.getByText('默认照 AI 的判断'));
        expect(JSON.parse(apiFetch.mock.calls.at(-1)[1].body)).toEqual({choice: 'close_all'});
        expect(screen.getByText(stopped)).toBeTruthy();
        expect(screen.queryByText('以后都不问了')).toBeNull();
        expect(screen.getByText('重新打开提醒')).toBeTruthy();
    });

    it('offers nothing when the task has no report', () => {
        const {container} = render(<CutReport job={{task_id: 't1', result: {debreath: {}}}}/>);
        expect(container.innerHTML).toBe('');
    });

    it('says plainly when nothing waits for the user', () => {
        render(<CutReport job={listJob(0)}/>);
        expect(screen.getByText('看看这条视频处理了什么')).toBeTruthy();
    });

    it('asks only in the first group, with why', async () => {
        opened({report: REPORT});
        // Lengths in the shared duration wording (walkthrough 2026-10-22, item 12).
        await waitFor(() => screen.getByText('原片 38 分 36 秒，剪后 4 分 12 秒'));
        expect(screen.getByText('请你判断：去掉的是有人说话的内容，请你确认。')).toBeTruthy();
        expect(screen.getAllByText('剪得对').length).toBe(1);
        expect(screen.queryByText('确实该保留')).toBeNull();
        // Every other group starts folded.
        expect(screen.queryByText('在演示操作')).toBeNull();
        fireEvent.click(screen.getByText('保留的画面'));
        expect(screen.getByText('改成剪掉')).toBeTruthy();
        fireEvent.click(screen.getByText('短停顿'));
        expect(screen.getByText('3 秒以下的停顿，全部剪掉。')).toBeTruthy();
        expect(screen.getAllByText('在原片里听').length).toBe(2);
    });

    it('plays the stored audio when the original is gone', async () => {
        opened({report: REPORT});
        await waitFor(() => screen.getByText('剪得对'));
        fireEvent.click(screen.getAllByText('在原片里听')[0]);
        const video = document.querySelector('video');
        expect(video.getAttribute('src')).toContain('/api/jobs/t1/source#t=');
        fireEvent.error(video);
        await waitFor(() => expect(screen.getByText(/原片找不到了/)).toBeTruthy());
        expect(document.querySelector('video').getAttribute('src')).toContain('/api/jobs/t1/artifacts/playback_audio#t=');
    });

    it('moves an agreed item out of the group, where it can be taken back', async () => {
        opened({report: REPORT});
        await waitFor(() => screen.getByText('剪得对'));
        apiFetch.mockImplementationOnce(() => ok({verdicts: {k1: {verdict: 'agree'}}}));
        fireEvent.click(screen.getByText('剪得对'));
        await waitFor(() => expect(screen.getByText('需要你判断的都处理完了')).toBeTruthy());
        expect(JSON.parse(apiFetch.mock.calls[1][1].body)).toEqual({keys: ['k1'], verdict: 'agree'});
        expect(screen.queryByText('说完拜拜之后多录的')).toBeNull();
        fireEvent.click(screen.getByText('你已确认的'));
        apiFetch.mockImplementationOnce(() => ok({verdicts: {}}));
        fireEvent.click(screen.getByText('撤回'));
        await waitFor(() => expect(screen.queryByText('需要你判断的都处理完了')).toBeNull());
        expect(screen.getByText('说完拜拜之后多录的')).toBeTruthy();
    });

    it('asks before changing the video, then renders again', async () => {
        opened({report: REPORT});
        await waitFor(() => screen.getByText('剪得对'));
        apiFetch.mockImplementation(() => ok({ok: true}));
        fireEvent.click(screen.getByText('这段不该剪'));
        expect(apiFetch.mock.calls.length).toBe(1);
        fireEvent.click(screen.getByText('确定放回去'));
        await waitFor(() => expect(screen.getByText(/按你的改动重新导出剪后视频/)).toBeTruthy());
        expect(apiFetch.mock.calls[1][0]).toBe('/api/jobs/t1/cut-report/r1/flip');
    });

    it('lets Claude\'s account be changed quietly, after asking', async () => {
        opened({report: REPORT});
        await waitFor(() => screen.getByText('保留的画面'));
        fireEvent.click(screen.getByText('保留的画面'));
        apiFetch.mockImplementation(() => ok({ok: true}));
        fireEvent.click(screen.getByText('改成剪掉'));
        fireEvent.click(screen.getByText('确定剪掉'));
        await waitFor(() => expect(apiFetch.mock.calls[1][0]).toBe('/api/jobs/t1/cut-report/g2/flip'));
    });

    it('lists every change in the bin, each undoable after asking', async () => {
        opened({report: REPORT, user_changes: [
            {start: 60, end: 64, model_said: 'removed', user_said: 'kept', model_reason: '确认声音', at: 'a'},
            {start: 70, end: 75, model_said: 'kept', user_said: 'removed', at: 'b', undone_at: 'c'},
        ]});
        await waitFor(() => screen.getByText('你改过的地方'));
        expect(screen.getByText('原片 01:00 – 01:04 · 原来剪掉，你改成保留')).toBeTruthy();
        expect(screen.getByText('已撤销')).toBeTruthy();
        apiFetch.mockImplementation(() => ok({ok: true}));
        fireEvent.click(screen.getByText('撤销这次改动'));
        fireEvent.click(screen.getByText('确定撤销'));
        await waitFor(() => expect(apiFetch.mock.calls[1][0]).toBe('/api/jobs/t1/cut-report/changes/0/undo'));
    });
});

// Walkthrough review 2026-10-22: opened from the records "更多" menu (embedded),
// the report must not flash "没有处理说明" before it has been read.
describe('CutReport embedded', () => {
    it('says it is reading on the first frame, then shows the report', async () => {
        let answer;
        apiFetch.mockImplementationOnce(() => new Promise((resolve) => { answer = resolve; }));
        render(<CutReport job={listJob(0)} embedded/>);
        expect(screen.queryByText('这条视频没有处理说明。')).toBeNull();
        expect(screen.getByText('正在读取…')).toBeTruthy();
        answer({ok: true, json: () => Promise.resolve({result: {debreath: {survey: {report: REPORT}}}})});
        await waitFor(() => screen.getByText('原片 38 分 36 秒，剪后 4 分 12 秒'));
    });
});
