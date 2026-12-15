// 边看边问 on the editor page: reading the times out of an answer, and putting
// a question with its answer into the note as an Obsidian question box, the
// same `> [!question]` the reader writes by hand (decision 6.19). The service
// side is backend/core/note_question.py.
import {matchRows, noteSections, rowHolds, sectionAt} from './noteFollow.js';
import {fmtTime} from './format.js';

// [12:34] or [1:02:05], as the service tells the model to cite.
const TIME = /\[(\d{1,3}):(\d{2})(?::(\d{2}))?\]/g;

const clockSeconds = (h, m, s) => (s === undefined
    ? Number(h) * 60 + Number(m)
    : Number(h) * 3600 + Number(m) * 60 + Number(s));

// One line of an answer as pieces: plain text, **bold**, and times to play.
const lineParts = (line) => {
    const parts = [];
    let last = 0;
    const push = (text) => {
        text.split(/(\*\*[^*]+\*\*)/).forEach((bit) => {
            if (!bit) return;
            if (bit.startsWith('**') && bit.endsWith('**') && bit.length > 4) parts.push({bold: bit.slice(2, -2)});
            else parts.push({text: bit});
        });
    };
    for (const match of line.matchAll(TIME)) {
        push(line.slice(last, match.index));
        parts.push({seconds: clockSeconds(match[1], match[2], match[3]), label: match[0].slice(1, -1)});
        last = match.index + match[0].length;
    }
    push(line.slice(last));
    return parts;
};

// The answer laid out: paragraphs and list items, each made of pieces.
export const answerBlocks = (answer) => String(answer || '')
    .replace(/\r\n/g, '\n')
    .split('\n')
    .map((raw) => raw.trim())
    .filter(Boolean)
    .map((line) => {
        const item = /^(?:[-*•]|\d+[.、)])\s+(.*)$/.exec(line);
        return {item: !!item, parts: lineParts(item ? item[1] : line.replace(/^#+\s*/, ''))};
    });

// The question box as the note keeps it.
export const questionCallout = ({question, at, answer}) => {
    const title = String(question || '').replace(/\s+/g, ' ').trim();
    const when = Number.isFinite(at) ? ` [${fmtTime(at)}]` : '';
    const body = String(answer || '').replace(/\r\n/g, '\n').trim().split('\n')
        .map((line) => (line.trim() ? `> ${line}` : '>'));
    return [`> [!question] ${title}${when}`, ...body].join('\n');
};

// The note with the box added at the end of the section that holds `at`
// (the one note following marks at that time), or at
// the end of the note when no section's time holds it.
export const withQuestion = (markdown, {rows = [], at, question, answer}) => {
    const text = String(markdown || '');
    const lines = text.split('\n');
    const sections = noteSections(text);
    const matched = matchRows(rows || [], sections);
    // The section note following marks at that moment (decided in
    // noteFollow.sectionAt), or, when none is mainly about it, the last one
    // that touches on it.
    const found = sections.filter((section) => matched.has(section.index));
    const activeId = Number.isFinite(at) ? sectionAt(at, found.map((section) => matched.get(section.index)), rows || []) : null;
    let target = found.find((section) => matched.get(section.index).id === activeId) || null;
    if (!target && Number.isFinite(at)) {
        found.forEach((section) => { if (rowHolds(matched.get(section.index), at)) target = section; });
    }
    let end = lines.length;
    if (target) {
        const next = sections.find((section) => section.index > target.index);
        if (next) end = next.line - 1;
    }
    while (end > 0 && !lines[end - 1].trim()) end -= 1;
    const box = questionCallout({question, at, answer}).split('\n');
    const after = lines.slice(end);
    const rest = after.some((line) => line.trim()) ? ['', ...after.slice(after.findIndex((line) => line.trim()))] : [''];
    return [...lines.slice(0, end), '', ...box, ...rest].join('\n');
};
