import {describe, expect, it} from 'vitest';
import {answerBlocks, playableTime, questionCallout, withQuestion} from './noteQuestion.js';
import {bodyHash} from './noteFollow.js';

const NOTE = [
    '# 第三课',
    '',
    '## 一、召回',
    '召回率的定义。',
    '',
    '### 1. 怎么算',
    '分子分母。',
    '',
    '## 二、重排',
    '重排模型。',
    '',
].join('\n');

const row = (id, heading, level, body, primary) => ({id, heading, level, bodyHash: bodyHash(body), primary, others: []});
const ROWS = [
    row('a', '一、召回', 2, '召回率的定义。', [0, 300]),
    row('b', '1. 怎么算', 3, '分子分母。', [200, 300]),
    row('c', '二、重排', 2, '重排模型。', [300, 600]),
];

describe('answerBlocks', () => {
    it('turns cited times into seconds to play and keeps bold and list items', () => {
        const blocks = answerBlocks('召回率是**找回来的比例** [05:00]，见 [1:02:05]。\n\n- 第一点 [00:31]\n视频外补充：常用 F1。');
        expect(blocks).toHaveLength(3);
        expect(blocks[0].item).toBe(false);
        expect(blocks[0].parts).toEqual([
            {text: '召回率是'},
            {bold: '找回来的比例'},
            {text: ' '},
            {seconds: 300, label: '05:00'},
            {text: '，见 '},
            {seconds: 3725, label: '1:02:05'},
            {text: '。'},
        ]);
        expect(blocks[1]).toEqual({item: true, parts: [{text: '第一点 '}, {seconds: 31, label: '00:31'}]});
        expect(blocks[2].parts).toEqual([{text: '视频外补充：常用 F1。'}]);
    });

    it('turns a web page it read into a link, beside the times', () => {
        const [block] = answerBlocks('官方说只支持两种 [Agent SDK 概览](https://code.claude.com/docs/en/agent-sdk/overview) [2:20:24]');
        expect(block.parts).toEqual([
            {text: '官方说只支持两种 '},
            {href: 'https://code.claude.com/docs/en/agent-sdk/overview', label: 'Agent SDK 概览'},
            {text: ' '},
            {seconds: 8424, label: '2:20:24'},
        ]);
        // A page whose address has its own brackets (Wikipedia).
        expect(answerBlocks('[水星](https://en.wikipedia.org/wiki/Mercury_(planet))。')[0].parts).toEqual([
            {href: 'https://en.wikipedia.org/wiki/Mercury_(planet)', label: '水星'},
            {text: '。'},
        ]);
        expect(answerBlocks('[不是链接](javascript:alert(1))')[0].parts).toEqual([{text: '[不是链接](javascript:alert(1))'}]);
    });
});

describe('questionCallout', () => {
    it('writes the question box the reader writes by hand, with the time asked', () => {
        expect(questionCallout({question: '这里\n怎么算？', at: 214, answer: '第一行\n\n第二行'}))
            .toBe('> [!question] 这里 怎么算？ [03:34]\n> 第一行\n>\n> 第二行');
        expect(questionCallout({question: '问', at: null, answer: '答'})).toBe('> [!question] 问\n> 答');
    });
});

describe('withQuestion', () => {
    it('goes at the end of the innermost section playing at the time asked', () => {
        const out = withQuestion(NOTE, {rows: ROWS, at: 250, question: '分母是什么', answer: '全部相关文档'});
        expect(out).toBe([
            '# 第三课', '', '## 一、召回', '召回率的定义。', '',
            '### 1. 怎么算', '分子分母。', '',
            '> [!question] 分母是什么 [04:10]', '> 全部相关文档', '',
            '## 二、重排', '重排模型。', '',
        ].join('\n'));
    });

    it('goes at the end of the last section when that one is playing', () => {
        const out = withQuestion(NOTE, {rows: ROWS, at: 400, question: 'q', answer: 'a'});
        expect(out.endsWith('重排模型。\n\n> [!question] q [06:40]\n> a\n')).toBe(true);
    });

    it('goes at the end of the note when no section time holds it, or there are no times', () => {
        const none = withQuestion(NOTE, {rows: [], at: 250, question: 'q', answer: 'a'});
        expect(none.endsWith('重排模型。\n\n> [!question] q [04:10]\n> a\n')).toBe(true);
        expect(withQuestion(NOTE, {rows: ROWS, at: 9999, question: 'q', answer: 'a'}))
            .toBe(withQuestion(NOTE, {rows: [], at: 9999, question: 'q', answer: 'a'}));
    });

    it('leaves the rest of the note as it was', () => {
        const out = withQuestion(NOTE, {rows: ROWS, at: 100, question: 'q', answer: 'a'});
        expect(out.replace('\n> [!question] q [01:40]\n> a\n', '')).toBe(NOTE);
    });

    it('goes where note following marks the moment when a later section also spans it', () => {
        // The later chapter's time reaches back over the subsection; note
        // following marks the subsection, so the question goes there.
        const rows = [ROWS[0], ROWS[1], {...ROWS[2], primary: [150, 600]}];
        const out = withQuestion(NOTE, {rows, at: 250, question: 'q', answer: 'a'});
        expect(out.indexOf('> [!question] q')).toBeGreaterThan(out.indexOf('分子分母。'));
        expect(out.indexOf('> [!question] q')).toBeLessThan(out.indexOf('## 二、重排'));
    });

    it('prefers the section mainly about that moment over a later one that only touches on it', () => {
        const rows = [...ROWS.slice(0, 2), {...ROWS[2], others: [[200, 260]]}];
        const out = withQuestion(NOTE, {rows, at: 250, question: 'q', answer: 'a'});
        expect(out.indexOf('> [!question] q')).toBeLessThan(out.indexOf('## 二、重排'));
    });

    it('goes right after the paragraph a passage selected in the note is from, before the rest of its section', () => {
        const note = ['## 一、召回', '第一段讲定义，', '接着讲用途。', '', '第二段讲公式。', '', '## 二、重排', '重排模型。', ''].join('\n');
        const out = withQuestion(note, {rows: ROWS, at: 400, question: 'q', answer: 'a', passage: '讲定义'});
        expect(out).toBe(['## 一、召回', '第一段讲定义，', '接着讲用途。', '', '> [!question] q [06:40]', '> a', '', '第二段讲公式。', '', '## 二、重排', '重排模型。', ''].join('\n'));
    });

    it('goes by the time when the passage is not in the note (selected in the transcript)', () => {
        expect(withQuestion(NOTE, {rows: ROWS, at: 250, question: 'q', answer: 'a', passage: '转录里的一句'}))
            .toBe(withQuestion(NOTE, {rows: ROWS, at: 250, question: 'q', answer: 'a'}));
    });
});

describe('playableTime', () => {
    const segments = [{start: 10, end: 20}, {start: 300, end: 330}];
    it('plays a cited time that is inside the recording and near something said', () => {
        expect(playableTime(12, segments, 600)).toBe(true);
        expect(playableTime(296, segments, 600)).toBe(true);
    });
    it('does not play a time past the recording or where nothing was said', () => {
        expect(playableTime(700, [...segments, {start: 700, end: 710}], 600)).toBe(false);
        expect(playableTime(150, segments, 600)).toBe(false);
        expect(playableTime(Number.NaN, segments, 600)).toBe(false);
    });
});

describe('the same words in the note twice', () => {
    const note = '## 一\n\n固定节奏。\n\n## 二\n\n固定节奏。\n\n## 三\n\n结尾。\n';
    it('puts the answer after the copy that was selected', () => {
        const second = note.lastIndexOf('固定节奏。');
        const out = withQuestion(note, {question: '为什么？', answer: '因为。', passage: '固定节奏。', passageAt: second});
        expect(out.indexOf('> [!question]')).toBeGreaterThan(out.indexOf('## 二'));
        expect(out.indexOf('> [!question]')).toBeLessThan(out.indexOf('## 三'));
    });
    it('takes the first copy when where it was is not known', () => {
        const out = withQuestion(note, {question: '为什么？', answer: '因为。', passage: '固定节奏。'});
        expect(out.indexOf('> [!question]')).toBeLessThan(out.indexOf('## 二'));
    });
});
