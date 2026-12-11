// Finding where a passage of the note was said (owner, 2026-11-30). Written
// from what he must be able to count on:
//   - A paragraph of the note lands on the few sentences that said it, so a
//     doubtful sentence can be checked against the original words.
//   - The words of the note are rewritten, so a paraphrase that keeps the
//     names and terms still lands there.
//   - The search stays inside the section the passage is in: the same words
//     said elsewhere do not win.
//   - A passage the recording does not say finds nothing, rather than a
//     wrong place: words said all through the section are not enough.
//   - A sentence cut into two, or a point read out in two sentences, is
//     marked as one stretch.
//   - A sentence said word for word wins, and playing starts on it, not on
//     the neighbour that says the opposite; everyday words alone point
//     nowhere; a single English word is found (2026-12-11, review A5).

import {describe, expect, it} from 'vitest';
import {findPassage, normalizeText, termsOf} from './passageMatch.js';

const SEGMENTS = [
    {start: 0, end: 6, text: '大家好，今天想聊聊文科生在 AI 时代能做什么。'},
    {start: 6, end: 14, text: '她引李彦宏在 AI 智能组织大会上的说法，未来职业只有两类，一类是 seller，一类是 builder。'},
    {start: 14, end: 22, text: '这学期她还上了北大的 AI 创业与投资，课上来朱啸虎、王小川、Manus 的张涛做讲座。'},
    {start: 22, end: 32, text: '一、做产品要有非共识。所谓非共识就是和多数人看法不一样，但事后被证明是对的判断。'},
    {start: 32, end: 42, text: '她自己做社区调研，发现社区里提供服务的全是非营利组织，不挣钱却要稳定持续运营，她觉得奇怪。'},
    {start: 42, end: 55, text: '二、要真实地去做，亲手去摸。只在象牙塔里读书不行，她举 GitHub 上一个十多万 star 的 skill 叫 Agent Search。'},
    {start: 55, end: 66, text: '它解决的是 AI 搜不到真实平台及时信息的痛点，直接问 AI 做旅游攻略，它能帮你把小红书上点赞收藏最多的内容搜出来。'},
    {start: 66, end: 78, text: '而普通搜索来源宽泛，还受 GEO 这类东西影响。她用完才发现作者是自己学校的学长。'},
    {start: 78, end: 90, text: '三、大学学的东西是有用的。课堂上一句话、图书馆里一本书，会潜移默化塑造价值观。'},
];

describe('the words a passage is compared by', () => {
    it('drops markdown and punctuation and keeps names and numbers', () => {
        expect(normalizeText('**Agent Search**（存疑）解决 56 个')).toBe('agent search 存疑 解决 56 个');
        expect([...termsOf('小红书上点赞')]).toEqual(['小红', '红书', '书上', '上点', '点赞']);
        expect(termsOf('GitHub 十多万 star').has('github')).toBe(true);
    });
});

describe('finding where a passage was said', () => {
    it('lands on the sentences that said the paragraph, though the note rewrote it', () => {
        const found = findPassage(
            '要真实地去做，亲手去摸。她强调两边都要：一边是发现真问题，一边是真的动手，只在象牙塔里读书不行。她举 GitHub 上一个十多万 star 的 skill 叫 Agent Search，解决 AI 搜不到真实平台及时信息的痛点',
            SEGMENTS,
        );
        expect(found).not.toBeNull();
        expect(found.from).toBe(5);
        expect(found.start).toBe(42);
    });

    it('marks a point read out in two sentences as one stretch', () => {
        const found = findPassage(
            '它能把小红书上点赞、收藏最多的内容搜出来，而普通搜索来源宽泛，还受 GEO（存疑）这类东西影响',
            SEGMENTS,
        );
        expect(found).toMatchObject({from: 6, to: 7, start: 55, end: 78});
    });

    it('goes to where the words were first said when the same words are said twice', () => {
        const filler = Array.from({length: 24}, (_, i) => ({start: 200 + i * 10, end: 210 + i * 10, text: `第 ${i} 段别的发言，讲的是团队和排期。`}));
        const said = [
            {start: 0, end: 10, text: '开场。'},
            {start: 100, end: 112, text: '非共识就是和多数人看法不一样，但事后被证明是对的判断'},
            {start: 900, end: 912, text: '再说一次，非共识就是和多数人看法不一样，但事后被证明是对的判断'},
            ...filler,
        ];
        expect(findPassage('非共识就是和多数人看法不一样，但事后被证明是对的判断', said)).toMatchObject({start: 100});
    });

    it('stays inside the section it was selected in', () => {
        expect(findPassage('GitHub 上十多万 star 的 skill Agent Search', SEGMENTS, [[0, 42]])).toBeNull();
        expect(findPassage('GitHub 上十多万 star 的 skill Agent Search', SEGMENTS, [[42, 90]]))
            .toMatchObject({from: 5});
    });

    it('finds nothing when the recording does not say anything like it', () => {
        expect(findPassage('今天下午我们一起去公园散步，天气很好', SEGMENTS)).toBeNull();
    });

    it('finds the words in a section of only a few sentences', () => {
        // A section with one or two sentences has almost no room to weigh
        // words: an exact quote must still be found (2026-11-30 delivery
        // review).
        const short = [
            {start: 0, end: 5, text: '今天先讲一件事。'},
            {start: 5, end: 12, text: '要真实地去做，亲手去摸，只在象牙塔里读书不行。'},
        ];
        expect(findPassage('要真实地去做，亲手去摸，只在象牙塔里读书不行', short)).toMatchObject({start: 5});
        expect(findPassage('今天下午我们一起去公园散步', short)).toBeNull();
    });

    it('finds nothing on the words said all through the section', () => {
        expect(findPassage('我们这个时代需要有一双眼睛', SEGMENTS)).toBeNull();
    });

    it('finds nothing on a selection too short to point anywhere', () => {
        expect(findPassage('好', SEGMENTS)).toBeNull();
        expect(findPassage('', SEGMENTS)).toBeNull();
    });

    it('has nothing to search when the section is not on the played file', () => {
        expect(findPassage('二、要真实地去做，亲手去摸', SEGMENTS, [[200, 260]])).toBeNull();
    });
});

// What the reader picks 「看原话」 for, written from the 2026-11-30 push review
// and the 2026-12-04 weak-model review (A5): playing must start on the
// sentences that said the selection, not on a neighbour that merely shares
// its common words or says the opposite.
describe('starting on the sentence that said it', () => {
    const fill = (from, count) => Array.from({length: count}, (_, i) => ({
        start: from + i * 10, end: from + i * 10 + 8, text: `第 ${i} 段别的发言，讲的是团队和排期。`,
    }));

    it('does not follow a few everyday words in a one-sentence section', () => {
        const one = [{start: 0, end: 5, text: '我们现在需要讨论数据库。'}];
        expect(findPassage('我们现在去吃饭', one)).toBeNull();
        expect(findPassage('我们现在需要吃饭', one)).toBeNull();
        expect(findPassage('我们现在需要讨论数据库', one)).toMatchObject({start: 0});
        expect(findPassage('要讨论一下数据库', one)).toMatchObject({start: 0});
    });

    it('plays only the sentence said word for word, not the opposite one beside it', () => {
        const both = [
            {start: 1, end: 8, text: '今天终于批准这项计划。'},
            {start: 20, end: 27, text: '今天终于不批准这项计划。'},
        ];
        expect(findPassage('今天终于不批准这项计划', both)).toMatchObject({start: 20, from: 1, to: 1});
        expect(findPassage('今天终于批准这项计划', both)).toMatchObject({start: 1, from: 0, to: 0});
        expect(findPassage('今天终于不批准这项计划', [...fill(100, 12), ...both].sort((a, b) => a.start - b.start)))
            .toMatchObject({start: 20, end: 27});
    });

    it('does not take the end of a negated sentence for the sentence that affirms it', () => {
        // 2026-12-11 delivery review P1: the negated sentence said first held
        // the affirmed one as its last characters, and won by coming first.
        const both = [
            {start: 1, end: 8, text: '不批准这项计划。'},
            {start: 20, end: 27, text: '批准这项计划。'},
        ];
        expect(findPassage('批准这项计划', both)).toMatchObject({start: 20, from: 1, to: 1});
        expect(findPassage('不批准这项计划', both)).toMatchObject({start: 1, from: 0, to: 0});
    });

    it('reads a negating character as negation only inside the quoted sentence', () => {
        // 2026-12-11 extra review: 「要不？」 ending the sentence before, and
        // 分别 before the quote, were read as 「not」.
        const afterAQuestion = [
            {start: 1, end: 2, text: '要不？'},
            {start: 3, end: 8, text: 'GPU 完成推理。'},
            {start: 60, end: 66, text: '最后由 GPU 完成推理和渲染两件事。'},
        ];
        expect(findPassage('GPU 完成推理', afterAQuestion)).toMatchObject({start: 3, from: 1, to: 1});
        const afterAnEverydayWord = [
            {start: 1, end: 8, text: '三个阶段分别是准备、实施、复盘。'},
            {start: 60, end: 66, text: '复盘、实施、准备，三个阶段是这样排的吗？'},
        ];
        expect(findPassage('是准备、实施、复盘', afterAnEverydayWord)).toMatchObject({start: 1, from: 0, to: 0});
    });

    it('does not run a reworded passage into the opposite sentence beside it', () => {
        const both = [
            {start: 1, end: 8, text: '今天终于批准这项计划。'},
            {start: 20, end: 27, text: '今天终于不批准这项计划。'},
            ...fill(100, 12),
        ];
        expect(findPassage('今天还是不批准这项计划', both)).toMatchObject({start: 20, from: 1, to: 1});
    });

    it('prefers the sentence said word for word over an earlier one that shares its words', () => {
        const said = [
            {start: 0, end: 9, text: '去年我们把数据库换成了 Postgres，因为它便宜。'},
            ...fill(10, 10),
            {start: 200, end: 208, text: '数据库换成 Postgres 是因为它便宜。'},
        ];
        expect(findPassage('数据库换成 Postgres 是因为它便宜', said)).toMatchObject({start: 200});
    });

    it('finds a single English word where it is said, as a whole word', () => {
        const said = [...fill(0, 6), {start: 100, end: 108, text: '这次训练要用八张 GPU 跑三天。'}, ...fill(200, 6)];
        expect(findPassage('GPU', said)).toMatchObject({start: 100, end: 108});
        expect(findPassage('AI', [{start: 0, end: 5, text: 'he said the main thing'}])).toBeNull();
    });

    it('finds a sentence that began just before the section did', () => {
        const said = [
            {start: 30, end: 40, text: '上一节的结尾。'},
            {start: 40, end: 52, text: '她举 GitHub 上一个十多万 star 的 skill 叫 Agent Search。'},
            {start: 52, end: 60, text: '后面接着讲别的。'},
        ];
        expect(findPassage('GitHub 上十多万 star 的 Agent Search', said, [[45, 90]])).toMatchObject({start: 40});
    });

    it('does not join two stretches of the recording that were not said one after the other', () => {
        // A section can come from two stretches far apart (2026-12-11 delivery
        // review): the end of one and the start of the other are not one
        // sentence, though their words run on.
        const apart = [
            {start: 0, end: 5, text: '今天先讲数据库'},
            {start: 500, end: 505, text: '怎么迁移到新的集群'},
        ];
        const found = findPassage('今天先讲数据库怎么迁移到新的集群', apart, [[0, 10], [500, 510]]);
        expect(found === null || found.end <= 5 || found.start >= 500).toBe(true);
        const together = [
            {start: 0, end: 5, text: '今天先讲数据库'},
            {start: 5.4, end: 10, text: '怎么迁移到新的集群'},
        ];
        expect(findPassage('今天先讲数据库怎么迁移到新的集群', together)).toMatchObject({start: 0, end: 10});
    });

    it('still reads a quote over a longer pause or a sentence the reader emptied', () => {
        const said = [
            {start: 1, end: 8, text: '不批准这项计划'},
            {start: 12, end: 20, text: '要下周开始'},
            {start: 30, end: 37, text: '批准这项计划'},
            {start: 37.5, end: 41, text: ''},
            {start: 41.5, end: 46, text: '要下周开始'},
        ];
        expect(findPassage('批准这项计划要下周开始', said)).toMatchObject({start: 30, end: 46});
    });

    it('finds nothing on one everyday word', () => {
        expect(findPassage('我们', SEGMENTS)).toBeNull();
    });
});

// The cases the 2026-12-11 Codex delivery review reproduced against the first
// version of the rules above, written from the same requirement.
describe('what the delivery review found', () => {
    const fill = (from, count) => Array.from({length: count}, (_, i) => ({
        start: from + i * 10, end: from + i * 10 + 8, text: '讨论团队结构与排期调整。',
    }));

    it('does not read words across a pause the speaker made as the quote', () => {
        const said = [
            {start: 1, end: 8, text: '不用，备份照常。'},
            {start: 10, end: 18, text: '不用备份。'},
        ];
        expect(findPassage('不用备份', said)).toMatchObject({start: 10});
    });

    it('keeps two stretches of a section apart when a sentence of another section lies between', () => {
        const said = [
            {start: 0, end: 4, text: '下一项是数据库迁移。'},
            {start: 20, end: 27, text: '在隔壁项目我们也说过其他事。'},
            {start: 100, end: 106, text: '失败的是支付回调。'},
            {start: 110, end: 116, text: '数据库迁移失败。'},
        ];
        expect(findPassage('数据库迁移失败', said, [[0, 5], [100, 120]])).toMatchObject({start: 110, from: 3, to: 3});
    });

    it('does not follow everyday words the list does not name in a one-sentence section', () => {
        expect(findPassage('到时候一起去吃饭', [{start: 1, end: 8, text: '到时候一起去开会。'}])).toBeNull();
    });

    it('finds a word said word for word even when it contains an everyday word', () => {
        expect(findPassage('比较器', [{start: 1, end: 8, text: '这种比较器通常比放大器快。'}])).toMatchObject({start: 1});
        expect(findPassage('我们现在可以了', [{start: 1, end: 8, text: '我们现在可以了。'}])).toMatchObject({start: 1});
    });

    it('starts on the sentence that opened the point, though the next says the same words and more', () => {
        const said = [
            {start: 10, end: 13, text: '数据库宕机了。'},
            {start: 13, end: 19, text: '执行数据库宕机应急预案，马上切换到备用库。'},
            ...fill(250, 10),
        ];
        expect(findPassage('数据库宕机后，执行应急预案切换备用库。', said)).toMatchObject({start: 10, end: 19});
    });

    it('does not start a reworded affirmed passage on the negated sentence before it', () => {
        const said = [
            {start: 1, end: 3, text: '今天终于不批准这项计划。'},
            {start: 20, end: 22, text: '今天终于批准这项计划。'},
            ...fill(250, 10),
        ];
        expect(findPassage('最终批准这项计划了', said)).toMatchObject({start: 20, from: 1, to: 1});
    });

    it('matches an English word whole: GPU is not GPU-Z, and R and C++ are found', () => {
        const said = [
            {start: 0, end: 5, text: '先打开 GPU-Z 看看。'},
            {start: 10, end: 16, text: '接下来介绍 GPU。'},
        ];
        expect(findPassage('GPU', said)).toMatchObject({start: 10});
        expect(findPassage('R', [{start: 0, end: 5, text: '这个统计脚本用 R 写。'}])).toMatchObject({start: 0});
        expect(findPassage('C++', [{start: 0, end: 5, text: '这个模块是 C++ 写的。'}])).toMatchObject({start: 0});
    });

    it('finds a sentence half inside the section', () => {
        expect(findPassage('数据库迁移失败', [{start: 40, end: 50, text: '数据库迁移失败。'}], [[45, 90]])).toMatchObject({start: 40});
    });
});
