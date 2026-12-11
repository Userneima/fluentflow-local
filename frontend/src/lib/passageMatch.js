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

// Whether a passage says anything beyond everyday words: "我们" alone is
// nowhere in particular, "比较器" and "我们现在可以了" are.
const hasOwnWords = (text) => /[\p{L}\p{N}]/u.test(normalizeText(text)
    .replace(EVERYDAY_RE, ' ')
    .replace(/[a-z0-9]+/g, (word) => (EVERYDAY_LATIN.has(word) ? ' ' : word)));

// A text as it is compared word for word: lower case, Chinese characters run
// together and Latin words kept whole with a space between two of them, so
// "用 GPU 跑" and "用GPU跑" read the same, and "GPU-Z" or "C++" stay one word.
// `breaks` are the places where the speaker's punctuation stood: a quote may
// run over one only where the passage has a mark too, so "不用，备份照常" does
// not say "不用备份" (2026-12-11 Codex review).
const WORD_CHAR = /[a-z0-9+#._-]/;
// Only characters that negate what follows; 别、非、无 end everyday words
// (分别, 南非, 毫无) as often as they negate.
const NEGATION = /[不没未]/;
const TOKEN = /[a-z0-9][a-z0-9+#._-]*|[\p{L}\p{N}]|[^\p{L}\p{N}]+/gu;
const compact = (raw) => {
    const lower = String(raw || '')
        .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
        .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
        .replace(/[`*~>|]/g, ' ')
        .toLowerCase();
    let text = '';
    const breaks = new Set();
    let lastLatin = false;
    let pendingBreak = false;
    for (const token of lower.match(TOKEN) || []) {
        if (!/[\p{L}\p{N}]/u.test(token[0])) {
            if (/[^\s]/u.test(token) && text) pendingBreak = true;
            continue;
        }
        const latin = /[a-z0-9]/.test(token[0]);
        const word = latin ? token.replace(/[._-]+$/, '') : token;
        if (latin && lastLatin) text += ' ';
        if (pendingBreak) breaks.add(text.length);
        pendingBreak = false;
        text += word;
        lastLatin = latin;
    }
    return {text, breaks};
};

// How long a pause between two sentences still lets a quote run from one
// into the next: a speaker stopping to think, not another stretch of the
// recording.
const QUOTE_PAUSE_SECONDS = 30;

// The first place among `candidates` that says `passage` word for word, as
// [first, last] positions in `candidates`; a quote running over several
// sentences counts when they were said one after the other (next in the
// transcript, past sentences with no words, and no long pause). A section made of stretches
// far apart is never read as one run (2026-12-11 delivery review). A Latin word
// must be matched whole ("ai" is not in "said", "gpu" not in "gpu-z").
const saidWordForWord = (passage, segments, candidates) => {
    const wanted = compact(passage);
    // One Chinese character ("好") points nowhere; one Latin word ("R") does.
    if (!wanted.text || (wanted.text.length < 2 && !/[a-z0-9]/.test(wanted.text))) return null;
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
        const breaks = new Set();
        const startsAt = [];
        for (const at of run) {
            const {text, breaks: own} = compact(segments[candidates[at]]?.text);
            if (joined && text && /[a-z0-9]/.test(joined[joined.length - 1]) && /[a-z0-9]/.test(text[0])) joined += ' ';
            startsAt.push(joined.length);
            for (const offset of own) breaks.add(joined.length + offset);
            joined += text;
        }
        const positionOf = (offset) => {
            let at = 0;
            while (at + 1 < startsAt.length && startsAt[at + 1] <= offset) at += 1;
            return run[at];
        };
        const crossesAPause = (from, to) => [...breaks].some((offset) => offset > from && offset < to && !wanted.breaks.has(offset - from));
        for (let from = joined.indexOf(wanted.text); from >= 0; from = joined.indexOf(wanted.text, from + 1)) {
            const to = from + wanted.text.length;
            const before = joined[from - 1] || '';
            const after = joined[to] || '';
            if (/[a-z0-9]/.test(wanted.text[0]) && WORD_CHAR.test(before)) continue;
            // 「批准」 inside 「不批准」 says the opposite: not the sentence quoted.
            // The character before a sentence's start, or before the
            // speaker's punctuation, ends what came before (「要不？」), so it
            // negates nothing.
            if (NEGATION.test(before) && !startsAt.includes(from) && !breaks.has(from)) continue;
            if (/[a-z0-9+#]/.test(wanted.text[wanted.text.length - 1]) && WORD_CHAR.test(after)) continue;
            if (crossesAPause(from, to)) continue;
            return [positionOf(from), positionOf(to - 1)];
        }
    }
    return null;
};

// The two-character words of a text said just after 不 or 没 (one character
// may stand between: "不是周期股", "没有批准"), and those said without:
// "不批准这项计划" negates 批准. Words that only begin with the character
// (不管、不过、没错…) negate nothing.
const NEGATING = /不|没/g;
const NOT_NEGATING = /不管|不过|不同|不错|不少|不断|不仅|不但|不如|不然|没错/g;
const NEGATION_REACH = 2;
const polarityOf = (text) => {
    const negated = new Set();
    const plain = new Set();
    for (const run of normalizeText(text).match(CJK_RUN) || []) {
        const marks = run.replace(NOT_NEGATING, (word) => '　'.repeat(word.length));
        for (let i = 0; i + 1 < run.length; i += 1) {
            const before = marks.slice(Math.max(0, i - NEGATION_REACH), i);
            (before.search(NEGATING) >= 0 ? negated : plain).add(run.slice(i, i + 2));
        }
    }
    return {negated, plain};
};
const saysTheOpposite = (passage, sentence, shared) => [...shared].some((term) => (
    (passage.plain.has(term) && !passage.negated.has(term) && sentence.negated.has(term) && !sentence.plain.has(term))
    || (passage.negated.has(term) && !passage.plain.has(term) && sentence.plain.has(term) && !sentence.negated.has(term))
));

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
        return Math.min(to, end) - start >= (to - from) / 2;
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
    if (!hasOwnWords(passage) || !Array.isArray(segments) || !segments.length) return null;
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
    if (wanted.size < 2 || !content.size) return null;

    const docs = candidates.map((index) => termsIn(segments[index]));
    const seen = new Map();
    for (const doc of docs) {
        for (const term of doc) if (wanted.has(term)) seen.set(term, (seen.get(term) || 0) + 1);
    }
    if (!seen.size) return null;
    // A word said in one sentence of two hundred is worth more than one said
    // in half of them; a word in every sentence is worth almost nothing.
    const weight = (term) => Math.log((candidates.length + 1) / ((seen.get(term) || 0) + 0.5));
    // A sentence that says the opposite of the passage is set aside only when
    // the sentence next to it says every word of it the passage has, the right
    // way round (the speaker saying it both ways in a row):
    // "最终批准这项计划" between "今天终于不批准这项计划" and "今天终于批准这项
    // 计划". A note reworded around a 不 or 没 alone sets nothing aside
    // (2026-12-11 comparison on real notes).
    const polarity = polarityOf(passage);
    const shared = docs.map((doc) => new Set([...doc].filter((term) => wanted.has(term))));
    const opposite = shared.map((terms, at) => saysTheOpposite(polarity, polarityOf(segments[candidates[at]]?.text), terms));
    const score = docs.map((doc, at) => {
        const rightWayRound = (other) => other >= 0 && other < shared.length && !opposite[other]
            && [...shared[at]].every((term) => shared[other].has(term));
        if (opposite[at] && (rightWayRound(at - 1) || rightWayRound(at + 1))) return 0;
        let sum = 0;
        for (const term of shared[at]) sum += weight(term);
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
    // What a place must share with the passage beyond everyday words: one
    // word; in a section too short for the weights above to tell a common word
    // from a rare one (the floors were lowered for it), more than half of the
    // passage's own words and at least two, or "到时候一起去" alone lands on
    // "到时候一起去开会" (2026-12-11 Codex review).
    const short = ceiling * 0.8 < 1.2;
    const enoughContent = (count) => (short
        ? count >= Math.min(2, content.size) && count > content.size / 2
        : count >= 1);

    // Every place that shares enough with the passage, then the first of the
    // best ones: a paragraph is usually spoken from its first sentence on, and
    // a later stretch that shares more words (a list read out at the end) is
    // not where the reader wants to start. The same fact repeated later in the
    // section scores as high and never wins over its first saying.
    const options = [];
    const seenBlocks = new Set();
    for (let at = 0; at < score.length && bestScore > 0; at += 1) {
        if (score[at] < Math.max(0.5, bestScore * JOIN_SHARE)) continue;
        const [first, last] = blockAt(at);
        const key = `${first}:${last}`;
        if (seenBlocks.has(key)) continue;
        seenBlocks.add(key);
        const {matched, value} = matchedIn(first, last);
        if (matched.size < 2 || value < floorValue) continue;
        if (!enoughContent([...matched].filter((term) => content.has(term)).length)) continue;
        if (Math.max(...[...matched].map(weight)) < distinctiveWeight) continue;
        options.push({first, last, value});
    }
    if (!options.length) return null;
    const best = Math.max(...options.map((option) => option.value));
    const chosen = options.filter((option) => option.value >= best * 0.7).sort((a, b) => a.first - b.first)[0];
    return place(chosen.first, chosen.last);
};
