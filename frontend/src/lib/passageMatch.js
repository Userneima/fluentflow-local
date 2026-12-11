// Which stretch of the transcript a passage of the note was said in (owner,
// 2026-11-30). The note's sections are matched to the recording by a model
// (backend/core/note_section_times.py); this finds the few seconds inside one
// section where the selected words were actually spoken, so a doubtful
// sentence can be checked against the original. It reads the transcript
// already on the page: no model, no stored table, so an old note works the
// moment it is opened.
//
// The note is rewritten, so this compares words, not phrases: the characters
// of every run of Chinese (bigrams, which stand in for words) and every Latin
// word. Words rare in the section weigh more than ones said all the time
// (log of how many sentences carry it), which is what makes a name, a number
// or a term land on the few sentences that said it. A passage that shares
// nothing distinctive with the section finds nothing rather than a wrong
// place: the caller then says so.
//
// Before any of that, the selection is looked for word for word (2026-12-11,
// review A5): a sentence that says exactly what was selected is where it was
// said, even when a neighbour shares most of its words ("批准" beside "不批准")
// or an earlier sentence shares more of them. That is also how a single word
// ("GPU") is found. Everyday words (我们、现在、这个) are never all a place has
// in common with the passage: in a section of one sentence every word weighs
// the same, and they alone pointed at unrelated sentences.

const CJK_RUN = /[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+/g;
const LATIN_WORD = /[a-z0-9][a-z0-9+#._-]*/g;
// How much of the best sentence a neighbour must share to join it: a sentence
// that was cut into two, or a list read out item by item.
const JOIN_SHARE = 0.25;
// A block never grows past this many sentences or this many seconds.
const MAX_SENTENCES = 8;
const MAX_SPAN_SECONDS = 150;

// The words of a text for comparison: lower case, markdown marks and
// punctuation dropped. `terms` is what is compared; `hasDistinctive` is filled
// in by the caller's weights.
export const normalizeText = (text) => String(text || '')
    .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[`*_~>#|]/g, ' ')
    .replace(/[^\p{L}\p{N}]+/gu, ' ')
    .toLowerCase()
    .replace(/\s+/g, ' ')
    .trim();

export const termsOf = (text) => {
    const terms = new Set();
    for (const run of normalizeText(text).match(CJK_RUN) || []) {
        for (let i = 0; i + 1 < run.length; i += 1) terms.add(run.slice(i, i + 2));
    }
    for (const word of normalizeText(text).match(LATIN_WORD) || []) {
        if (word.length >= 2) terms.add(word);
    }
    return terms;
};

// Words said all the time in speech, whatever the subject. They still count
// toward how much a sentence shares with the passage, but a passage needs
// words beyond these in common with it. Negations (不、没有) are not here: they
// are what tells "批准" from "不批准".
const EVERYDAY_CJK = [
    '我们', '你们', '他们', '她们', '它们', '咱们', '大家', '现在', '这个', '那个', '这些', '那些',
    '这样', '那样', '这么', '那么', '然后', '就是', '所以', '因为', '但是', '还是', '其实', '一个',
    '一些', '什么', '怎么', '可以', '的话', '时候', '东西', '已经', '如果', '还有', '也是', '不是',
    '觉得', '知道', '应该', '可能', '比较', '非常', '真的', '对吧', '好的', '嗯嗯',
];
const EVERYDAY_LATIN = new Set([
    'the', 'and', 'so', 'we', 'you', 'is', 'are', 'to', 'of', 'in', 'it', 'that', 'this', 'ok', 'okay',
    'um', 'uh', 'yeah', 'like', 'just', 'an', 'be', 'on', 'for', 'with',
]);
const EVERYDAY_RE = new RegExp(EVERYDAY_CJK.join('|'), 'g');

// The words of a passage that are not everyday words.
const contentTermsOf = (text) => {
    const terms = termsOf(normalizeText(text).replace(EVERYDAY_RE, ' '));
    for (const term of [...terms]) if (EVERYDAY_LATIN.has(term)) terms.delete(term);
    return terms;
};

// A text as it is compared word for word: normalized, with spaces kept only
// between two Latin words, so "用 GPU 跑" and "用GPU跑" read the same.
const LATIN_CHAR = /[a-z0-9]/;
// Only characters that negate what follows; 别、非、无 end everyday words
// (分别, 南非, 毫无) as often as they negate.
const NEGATION = /[不没未]/;
const compact = (text) => normalizeText(text)
    .replace(/ /g, (_space, at, whole) => (LATIN_CHAR.test(whole[at - 1] || '') && LATIN_CHAR.test(whole[at + 1] || '') ? ' ' : ''));

// How long a pause between two sentences still lets a quote run from one
// into the next: a speaker stopping to think, not another stretch of the
// recording.
const QUOTE_PAUSE_SECONDS = 30;

// The first place among `candidates` that says `passage` word for word, as
// [first, last] positions in `candidates`; a quote running over several
// sentences counts when they were said one after the other (next in the
// transcript, past sentences with no words, and no long pause). A section made of stretches
// far apart is never read as one run (2026-12-11 delivery review). A Latin word
// must be matched whole ("ai" is not in "said").
const saidWordForWord = (passage, segments, candidates) => {
    const wanted = compact(passage);
    if (!wanted) return null;
    // Runs of candidates said one after the other, each searched on its own.
    const nothingSaidBetween = (a, b) => {
        for (let i = a + 1; i < b; i += 1) if (String(segments[i]?.text || '').trim()) return false;
        return true;
    };
    const runs = [];
    candidates.forEach((index, at) => {
        const previous = candidates[at - 1];
        const pause = (Number(segments[index]?.start) || 0) - (Number(segments[previous]?.end) || Number(segments[previous]?.start) || 0);
        if (at > 0 && nothingSaidBetween(previous, index) && pause <= QUOTE_PAUSE_SECONDS) runs[runs.length - 1].push(at);
        else runs.push([at]);
    });
    for (const run of runs) {
        let joined = '';
        const startsAt = [];
        for (const at of run) {
            const text = compact(segments[candidates[at]]?.text);
            if (joined && text && LATIN_CHAR.test(joined[joined.length - 1]) && LATIN_CHAR.test(text[0])) joined += ' ';
            startsAt.push(joined.length);
            joined += text;
        }
        const positionOf = (offset) => {
            let at = 0;
            while (at + 1 < startsAt.length && startsAt[at + 1] <= offset) at += 1;
            return run[at];
        };
        for (let from = joined.indexOf(wanted); from >= 0; from = joined.indexOf(wanted, from + 1)) {
            const to = from + wanted.length;
            const before = joined[from - 1] || '';
            const after = joined[to] || '';
            if (LATIN_CHAR.test(wanted[0]) && LATIN_CHAR.test(before)) continue;
            // 「批准」 inside 「不批准」 says the opposite: not the sentence quoted.
            // The character before a sentence's start ends the sentence before
            // (「要不？」), so it negates nothing.
            if (NEGATION.test(before) && !startsAt.includes(from)) continue;
            if (LATIN_CHAR.test(wanted[wanted.length - 1]) && LATIN_CHAR.test(after)) continue;
            return [positionOf(from), positionOf(to - 1)];
        }
    }
    return null;
};

const termSets = new WeakMap();
const termsIn = (seg) => {
    if (!seg || typeof seg !== 'object') return termsOf(seg?.text);
    let found = termSets.get(seg);
    if (!found) {
        found = termsOf(seg.text);
        termSets.set(seg, found);
    }
    return found;
};

const candidatesIn = (segments, spans) => {
    const inside = (seg) => !spans?.length || spans.some((span) => {
        const start = Number(span?.[0]);
        const end = Number(span?.[1]);
        if (!Number.isFinite(start) || !Number.isFinite(end)) return false;
        // A sentence that began just before the section belongs to it too
        // when most of it was said inside; one whose last moment merely
        // overlaps the section's first does not.
        const from = Number(seg?.start) || 0;
        const to = Math.max(from, Number(seg?.end) || 0);
        if (from >= start) return from < end;
        return Math.min(to, end) - start > (to - from) / 2;
    });
    const out = [];
    segments.forEach((seg, index) => {
        if (inside(seg) && String(seg?.text || '').trim()) out.push(index);
    });
    return out;
};

// Where `passage` was said among `segments`, searching only inside `spans`
// ([[start, end], …], the section's own stretches; null for all of them).
// Returns {start, end, from, to}: the times to play and the segment indices to
// mark, or null when the section does not say anything like it.
export const findPassage = (passage, segments, spans = null) => {
    const wanted = termsOf(passage);
    const content = contentTermsOf(passage);
    if (!content.size || !Array.isArray(segments) || !segments.length) return null;
    const candidates = candidatesIn(segments, spans);
    if (!candidates.length) return null;
    const place = (first, last) => {
        const from = candidates[first];
        const to = candidates[last];
        return {
            start: Number(segments[from]?.start) || 0,
            end: Number(segments[to]?.end) || Number(segments[to]?.start) || 0,
            from,
            to,
        };
    };
    const quoted = saidWordForWord(passage, segments, candidates);
    if (quoted) return place(...quoted);
    if (wanted.size < 2) return null;

    const docs = candidates.map((index) => termsIn(segments[index]));
    const seen = new Map();
    for (const doc of docs) {
        for (const term of doc) if (wanted.has(term)) seen.set(term, (seen.get(term) || 0) + 1);
    }
    if (!seen.size) return null;
    // A word said in one sentence of two hundred is worth more than one said
    // in half of them; a word in every sentence is worth almost nothing.
    const weight = (term) => Math.log((candidates.length + 1) / ((seen.get(term) || 0) + 0.5));
    const score = docs.map((doc) => {
        let sum = 0;
        for (const term of doc) if (wanted.has(term)) sum += weight(term);
        return sum;
    });
    let bestScore = 0;
    for (const value of score) if (value > bestScore) bestScore = value;
    const total = [...seen.keys()].reduce((sum, term) => sum + weight(term), 0);
    // Nothing but the words said all through the section ("我们", "就是"):
    // no place to point at. A word said in one sentence is worth log((N+1)/1.5)
    // here, which is a few tenths in a section of one or two sentences, so both
    // floors are capped by what such a short section can offer; an exact quote
    // there is found, and a long section's thresholds are unchanged.
    const ceiling = Math.log((candidates.length + 1) / 1.5);
    const distinctiveWeight = Math.min(ceiling * 0.8, Math.max(1.2, ceiling * 0.45));
    const floorValue = Math.max(Math.min(2.2, ceiling * 2), total * 0.12);

    // The sentences around one sentence that were said as part of the same
    // passage: a sentence split in two, or a comparison read in two goes.
    const blockAt = (at) => {
        const join = Math.max(0.5, bestScore * JOIN_SHARE);
        const seconds = (from, to) => (Number(segments[candidates[to]]?.end) || 0) - (Number(segments[candidates[from]]?.start) || 0);
        let first = at;
        let last = at;
        while (first > 0 && score[first - 1] >= join && last - first + 1 < MAX_SENTENCES && seconds(first - 1, last) <= MAX_SPAN_SECONDS) first -= 1;
        while (last + 1 < score.length && score[last + 1] >= join && last - first + 2 <= MAX_SENTENCES && seconds(first, last + 1) <= MAX_SPAN_SECONDS) last += 1;
        return [first, last];
    };
    const matchedIn = (first, last) => {
        const matched = new Set();
        let value = 0;
        for (let at = first; at <= last; at += 1) {
            for (const term of docs[at]) {
                if (!wanted.has(term) || matched.has(term)) continue;
                matched.add(term);
                value += weight(term);
            }
        }
        return {matched, value};
    };
    // A sentence at the start or end of a block whose words of the passage the
    // sentence next to it says too, with more of them, is that sentence said
    // first one way and then corrected, not part of the passage: "今天终于批准
    // 这项计划" beside "今天终于不批准这项计划". A sentence said twice the same
    // way stays: playing starts at its first saying.
    const matchedAt = (at) => new Set([...docs[at]].filter((term) => wanted.has(term)));
    const outdone = (at, by) => {
        const own = matchedAt(at);
        const other = matchedAt(by);
        return other.size > own.size && [...own].every((term) => other.has(term));
    };
    const trimmed = (first, last) => {
        while (first < last && outdone(first, first + 1)) first += 1;
        while (last > first && outdone(last, last - 1)) last -= 1;
        return [first, last];
    };
    // What a place must share with the passage beyond everyday words: one
    // word, and two in a section too short for the weights above to tell a
    // common word from a rare one (the floors were lowered for it), where
    // "我们现在" alone otherwise lands on any sentence.
    const needsContent = ceiling * 0.8 < 1.2 ? Math.min(2, content.size) : 1;

    // Every place that shares enough with the passage, then the first of the
    // best ones: a paragraph is usually spoken from its first sentence on, and
    // a later stretch that shares more words (a list read out at the end) is
    // not where the reader wants to start. The same fact repeated later in the
    // section scores as high and never wins over its first saying.
    const options = [];
    const seenBlocks = new Set();
    for (let at = 0; at < score.length && bestScore > 0; at += 1) {
        if (score[at] < Math.max(0.5, bestScore * JOIN_SHARE)) continue;
        const [first, last] = trimmed(...blockAt(at));
        const key = `${first}:${last}`;
        if (seenBlocks.has(key)) continue;
        seenBlocks.add(key);
        const {matched, value} = matchedIn(first, last);
        if (matched.size < 2 || value < floorValue) continue;
        if ([...matched].filter((term) => content.has(term)).length < needsContent) continue;
        if (Math.max(...[...matched].map(weight)) < distinctiveWeight) continue;
        options.push({first, last, value});
    }
    if (!options.length) return null;
    const best = Math.max(...options.map((option) => option.value));
    const chosen = options.filter((option) => option.value >= best * 0.7).sort((a, b) => a.first - b.first)[0];
    return place(chosen.first, chosen.last);
};
