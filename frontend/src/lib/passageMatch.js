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
        const at = Number(seg?.start) || 0;
        return Number.isFinite(start) && Number.isFinite(end) && at >= start && at < end;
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
    if (wanted.size < 2 || !Array.isArray(segments) || !segments.length) return null;
    const candidates = candidatesIn(segments, spans);
    if (!candidates.length) return null;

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
        if (Math.max(...[...matched].map(weight)) < distinctiveWeight) continue;
        options.push({first, last, value});
    }
    if (!options.length) return null;
    const best = Math.max(...options.map((option) => option.value));
    const chosen = options.filter((option) => option.value >= best * 0.7).sort((a, b) => a.first - b.first)[0];

    const from = candidates[chosen.first];
    const to = candidates[chosen.last];
    return {
        start: Number(segments[from]?.start) || 0,
        end: Number(segments[to]?.end) || Number(segments[to]?.start) || 0,
        from,
        to,
    };
};
