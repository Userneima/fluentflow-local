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
