// @vitest-environment jsdom

// Tasks that were never meant to produce a note here (owner, 2026-12-03): the
// agent asked for the transcript only, or the video only. Kept with the clips
// read in the conversation, out of the records above. Alongside them, the
// records page's source and length choices: short Douyin clips and long
// meetings need finding apart.
//
// Requirements:
// - a finished task with no note and note_declined or download_only sits in
//   只转录或下载的, closed by default, and is out of 全部's count;
// - one that got a note later stays in the list above;
// - the 来源 choice narrows the list to that platform, and is only offered when
//   the list holds more than one kind;
// - the 时长 choice splits by the recording's own length.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';

let tasks = [];
const ingestJobs = vi.fn();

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
            markChatUse: async () => ({}),
            retryJob: async () => ({}),
            createVideoSourceJob: async () => ({}),
            downloadJobMedia: async () => ({}),
            openOutputFolder: async () => ({}),
        }),
    };
});

const {default: AgentTasks} = await import('./agent-tasks.jsx');

const record = (id, {note = '', url = '', seconds = 0, status = 'completed', extra = {}} = {}) => ({
    task_id: id,
    status,
    source_type: url ? 'video_link' : 'video_file',
    source_filename: `${id}.mp4`,
    created_at: '2026-12-03T10:00:00Z',
    updated_at: '2026-12-03T10:00:00Z',
    metadata: {display_title: `录像 ${id}`, ...(url ? {video_source_input_preview: url} : {})},
    result: {
        task_id: id,
        summary_status: note ? 'completed' : 'skipped',
        summary_chars: note.length,
        summary_markdown: note,
        audio_duration_seconds: seconds,
        transcript_text: '有转录',
        ...extra,
    },
});

const mount = () => render(<MemoryRouter initialEntries={['/agent']}><AgentTasks/></MemoryRouter>);
const cardTitles = () => screen.getAllByRole('article').map((card) => within(card).getByRole('heading').textContent);
const choose = (label, option) => {
    fireEvent.click(screen.getByRole('button', {name: label}));
    fireEvent.click(screen.getByRole('option', {name: option}));
};

afterEach(() => {
    cleanup();
    ingestJobs.mockClear();
});

describe('a task that only produces a transcript or a download', () => {
    it('stays out of the count and the list, in its own closed group', () => {
        tasks = [
            record('course', {note: '# 笔记', seconds: 600}),
            record('read', {extra: {note_declined: true}}),
            record('saved', {extra: {download_only: true}}),
        ];
        mount();
        expect(cardTitles()).toEqual(['录像 course']);
        expect(screen.getByRole('button', {name: /全部/}).textContent).toContain('1');
        const group = screen.getByTestId('records-quiet');
        expect(group.textContent).toContain('只转录或下载的 2 条');
        expect(screen.queryByText('录像 read')).toBeNull();
    });

    it('shows both of them once the group is opened', () => {
        tasks = [record('read', {extra: {note_declined: true}}), record('saved', {extra: {download_only: true}})];
        mount();
        fireEvent.click(screen.getByRole('button', {name: /只转录或下载的/}));
        expect(cardTitles()).toEqual(['录像 read', '录像 saved']);
    });

    // A task the agent declined a note for, then someone wrote one for: it has
    // a note now, and belongs in the list above.
    it('keeps a declined task that got a note later in the list', () => {
        tasks = [record('later', {note: '# 后来写的', extra: {note_declined: true}})];
        mount();
        expect(cardTitles()).toEqual(['录像 later']);
        expect(screen.queryByTestId('records-quiet')).toBeNull();
    });

    // A transcript-only task that failed still has something to show: its
    // problem. Only a finished, clean one is quiet.
    it('keeps a failed transcript-only task in the list, under 有问题', () => {
        tasks = [record('broken', {status: 'failed', extra: {note_declined: true, summary_error: '下载失败'}})];
        mount();
        expect(cardTitles()).toEqual(['录像 broken']);
        expect(screen.queryByTestId('records-quiet')).toBeNull();
    });
});

describe('the source and length choices', () => {
    it('narrows the list to Douyin', () => {
        tasks = [
            record('douyin', {note: '# 抖音', url: 'https://www.douyin.com/video/123', seconds: 90}),
            record('course', {note: '# 课程', url: 'https://www.bilibili.com/video/BV1', seconds: 3600}),
        ];
        mount();
        expect(cardTitles().sort()).toEqual(['录像 course', '录像 douyin']);
        choose('来源', '抖音');
        expect(cardTitles()).toEqual(['录像 douyin']);
    });

    it('keeps a finished download, and a link\'s subtitles, under its platform', () => {
        // 2026-12-04 review, B5: a download that finished is stored as
        // `video` (or `transcript_file` for the platform's subtitles), with
        // the link left in the metadata.
        const downloaded = (id, sourceType, metadata) => ({
            ...record(id, {note: `# ${id}`, seconds: 90}),
            source_type: sourceType,
            metadata: {display_title: `录像 ${id}`, ...metadata},
        });
        tasks = [
            downloaded('video', 'video', {video_source_url: 'https://v.douyin.com/abc/'}),
            downloaded('subs', 'transcript_file', {video_source: {source_url: 'https://www.douyin.com/video/9'}}),
            record('local', {note: '# 本机', seconds: 90}),
        ];
        mount();
        choose('来源', '抖音');
        expect(cardTitles().sort()).toEqual(['录像 subs', '录像 video']);
    });

    it('sorts files with no stored source by their extension', () => {
        tasks = [
            {...record('clip', {note: '# 视频', seconds: 90}), source_type: undefined, source_filename: 'clip.mp4'},
            {...record('lesson', {note: '# 字幕', seconds: 90}), source_type: undefined, source_filename: 'lesson.srt'},
        ];
        mount();
        choose('来源', '本机视频或录音');
        expect(cardTitles()).toEqual(['录像 clip']);
    });

    it('splits by the recording length', () => {
        tasks = [
            record('short', {note: '# 短', seconds: 300}),
            record('long', {note: '# 长', seconds: 5400}),
        ];
        mount();
        choose('时长', '15 分钟内');
        expect(cardTitles()).toEqual(['录像 short']);
        choose('时长', '1 小时以上');
        expect(cardTitles()).toEqual(['录像 long']);
    });

    it('sorts a cut recording by the original\'s length, not the cut one', () => {
        // 2026-12-04 review, B6: cut first and transcribed after, the stored
        // length is the cut file's.
        tasks = [
            record('cut', {note: '# 剪过', seconds: 880, extra: {debreath: {plan: {source_duration_seconds: 920}}}}),
            record('short', {note: '# 短', seconds: 300}),
        ];
        mount();
        choose('时长', '15 分钟到 1 小时');
        expect(cardTitles()).toEqual(['录像 cut']);
    });

    it('offers no source choice when every record came from the same kind', () => {
        tasks = [record('one', {note: '# 一'}), record('two', {note: '# 二'})];
        mount();
        expect(screen.queryByRole('button', {name: '来源'})).toBeNull();
    });

    it('combines with the filter above it', () => {
        tasks = [
            record('studied', {note: '# 学完', url: 'https://www.douyin.com/video/1', seconds: 90}),
            record('other', {note: '# 没学', url: 'https://www.douyin.com/video/2', seconds: 90}),
            record('course', {note: '# 课程', url: 'https://www.bilibili.com/video/BV1', seconds: 3600}),
        ];
        mount();
        choose('来源', '抖音');
        expect(cardTitles().sort()).toEqual(['录像 other', '录像 studied']);
        choose('时长', '15 分钟内');
        expect(cardTitles().sort()).toEqual(['录像 other', '录像 studied']);
    });

    // The chosen kind can lose its last record (deleted, or moved to a group).
    // The control stays, so the page can be switched back instead of showing an
    // empty list with nothing to click (review, 2026-12-03).
    it('keeps a chosen source reachable after its last record goes', () => {
        tasks = [
            record('douyin', {note: '# 抖音', url: 'https://www.douyin.com/video/1', seconds: 90}),
            record('course', {note: '# 课程', url: 'https://www.bilibili.com/video/BV1', seconds: 3600}),
        ];
        const view = mount();
        choose('来源', '抖音');
        expect(cardTitles()).toEqual(['录像 douyin']);
        tasks = [record('course', {note: '# 课程', url: 'https://www.bilibili.com/video/BV1', seconds: 3600})];
        view.rerender(<MemoryRouter initialEntries={['/agent']}><AgentTasks/></MemoryRouter>);
        expect(screen.getByRole('button', {name: '来源'})).toBeTruthy();
        choose('来源', '全部来源');
        expect(cardTitles()).toEqual(['录像 course']);
    });
});
