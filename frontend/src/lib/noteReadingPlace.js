// Where the reader left the note (owner, 2026-11-30): the line at the top of
// the note pane and how far its top sits above or below the pane's top edge,
// kept per task, so opening the note again reads on from there. A line and a
// gap, not a pixel count from the top of the document: the same line is found
// again after the window is resized or a screenshot above it loads at another
// height. Whether the note was following the playback is kept with it, so a
// note left scrolled away from the playback opens again at the reader's place
// instead of jumping to the section playing at the restored playback time.

const keyFor = (taskId) => `fluentflow_note_reading_place_${taskId}`;

const isPlace = (place) => !!place
    && Number.isInteger(place.line) && place.line >= 1
    && Number.isFinite(place.offset);

export const noteReadingStorage = () => {
    try {
        return typeof window === 'undefined' ? null : window.localStorage;
    } catch (_) {
        // Storage blocked (private mode, a policy): the note only loses the place.
        return null;
    }
};

export const readReadingPlace = (storage, taskId) => {
    if (!storage || !taskId) return null;
    try {
        const saved = JSON.parse(storage.getItem(keyFor(taskId)) || 'null');
        if (!isPlace(saved)) return null;
        return {line: saved.line, offset: Number(saved.offset), following: saved.following !== false};
    } catch (_) {
        return null;
    }
};

export const writeReadingPlace = (storage, taskId, place) => {
    if (!storage || !taskId || !isPlace(place)) return;
    try {
        storage.setItem(keyFor(taskId), JSON.stringify({
            line: place.line,
            offset: Math.round(place.offset),
            following: place.following !== false,
        }));
    } catch (_) { /* a full storage only costs the place */ }
};

// The place is the first line that starts inside the pane, and the gap from
// the pane's top edge to that line's top. A tall block running over the top
// edge (a screenshot taller than the pane) is not the anchor: its own height
// has to be measured for the offset inside it to mean anything, and it is the
// line under it that the reader reads next. A block filling the whole pane is
// the anchor, with a negative gap.
export const readingPlaceOf = (view) => {
    const scroller = view?.scrollDOM;
    const blocks = view?.viewportLineBlocks;
    if (!scroller || !blocks?.length) return null;
    const edge = scroller.getBoundingClientRect().top;
    const top = edge - view.documentTop;
    const block = blocks.find((item) => item.top >= top && item.top - top < scroller.clientHeight)
        || view.lineBlockAtHeight(top);
    const line = view.state.doc.lineAt(block.from);
    return {
        line: line.number,
        offset: view.documentTop + block.top - edge,
    };
};

// The scrollTop that puts the place's line back where it was. CodeMirror's
// block tops are measured from the top of the document, which sits at
// `documentTop` on screen.
export const scrollTopForPlace = (view, place) => {
    const scroller = view?.scrollDOM;
    if (!scroller || !view?.state || !isPlace(place)) return null;
    const line = view.state.doc.line(Math.min(Math.max(1, place.line), view.state.doc.lines));
    const block = view.lineBlockAt(line.from);
    const offsetNow = view.documentTop + block.top - scroller.getBoundingClientRect().top;
    return Math.max(0, scroller.scrollTop + offsetNow - place.offset);
};
