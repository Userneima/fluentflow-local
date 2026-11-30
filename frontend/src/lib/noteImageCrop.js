// Where a screenshot in a note is cut: the selection is kept as fractions of
// the picture, `{x0, y0, x1, y1}`, so the same numbers mean the same region on
// screen and at the original resolution the service cuts at. Everything here is
// geometry on those fractions; the dialog draws them and the editor swaps the
// one line of markdown that cites the picture.

// A selection of the whole picture. A crop of the whole is what the service
// takes as "no crop" (`box: null`).
export const FULL_BOX = Object.freeze({x0: 0, y0: 0, x1: 1, y1: 1});

const clamp01 = (value) => {
    const number = Number(value);
    if (!Number.isFinite(number)) return 0;
    return Math.min(1, Math.max(0, number));
};

export const wholeBox = () => ({...FULL_BOX});

// The smallest selection the service will cut: a minPx edge in the picture's
// own pixels. A picture narrower than that keeps its whole edge.
export const minSizeFor = (width, height, minPx = 16) => ({
    width: width > 0 ? Math.min(1, minPx / width) : 1,
    height: height > 0 ? Math.min(1, minPx / height) : 1,
});

// A pixel rectangle (left/top/width/height) as fractions of the picture, kept
// inside it.
export const pixelsToBox = (rect, imageWidth, imageHeight) => {
    if (!(imageWidth > 0) || !(imageHeight > 0)) return wholeBox();
    const left = clamp01(rect.left / imageWidth);
    const top = clamp01(rect.top / imageHeight);
    const right = clamp01((rect.left + rect.width) / imageWidth);
    const bottom = clamp01((rect.top + rect.height) / imageHeight);
    return {x0: Math.min(left, right), y0: Math.min(top, bottom), x1: Math.max(left, right), y1: Math.max(top, bottom)};
};

// The fraction box in the picture's pixels, for drawing or for the service.
export const boxToPixels = (box, width, height) => ({
    left: box.x0 * width,
    top: box.y0 * height,
    width: (box.x1 - box.x0) * width,
    height: (box.y1 - box.y0) * height,
});

// The box between two points given in fractions (a drag in either direction).
export const boxFromPoints = (a, b) => ({
    x0: clamp01(Math.min(a.x, b.x)),
    y0: clamp01(Math.min(a.y, b.y)),
    x1: clamp01(Math.max(a.x, b.x)),
    y1: clamp01(Math.max(a.y, b.y)),
});

// Drag the whole selection: its size stays, its edges stop at the picture.
export const moveBox = (box, dx, dy) => {
    const width = Math.min(1, Math.max(0, box.x1 - box.x0));
    const height = Math.min(1, Math.max(0, box.y1 - box.y0));
    const x0 = Math.min(Math.max(clamp01(box.x0 + dx), 0), 1 - width);
    const y0 = Math.min(Math.max(clamp01(box.y0 + dy), 0), 1 - height);
    return {x0, y0, x1: x0 + width, y1: y0 + height};
};

// Drag one of the eight handles (`nw`, `n`, `ne`, `e`, `se`, `s`, `sw`, `w`):
// the opposite edge stays, the picture's edges stop the box, and the shortest
// side is the service's minimum.
export const resizeBox = (box, handle, dx, dy, {width, height, minPx = 16} = {}) => {
    const minimum = minSizeFor(width, height, minPx);
    let {x0, y0, x1, y1} = box;
    if (handle.includes('w')) x0 = clamp01(x0 + dx);
    if (handle.includes('e')) x1 = clamp01(x1 + dx);
    if (handle.includes('n')) y0 = clamp01(y0 + dy);
    if (handle.includes('s')) y1 = clamp01(y1 + dy);
    if (x1 - x0 < minimum.width) {
        if (handle.includes('w')) x0 = Math.max(0, x1 - minimum.width);
        else x1 = Math.min(1, x0 + minimum.width);
        if (x1 - x0 < minimum.width) x0 = Math.max(0, x1 - minimum.width);
    }
    if (y1 - y0 < minimum.height) {
        if (handle.includes('n')) y0 = Math.max(0, y1 - minimum.height);
        else y1 = Math.min(1, y0 + minimum.height);
        if (y1 - y0 < minimum.height) y0 = Math.max(0, y1 - minimum.height);
    }
    return {x0, y0, x1, y1};
};

// A box drawn from scratch grows to the minimum away from where the drag
// started (`anchor`), so a short drag still leaves a usable selection.
export const withMinSize = (box, {width, height, minPx = 16, anchor = null} = {}) => {
    const minimum = minSizeFor(width, height, minPx);
    let {x0, y0, x1, y1} = box;
    if (x1 - x0 < minimum.width) {
        const towardsRight = !anchor || anchor.x <= (x0 + x1) / 2;
        if (towardsRight) x1 = Math.min(1, x0 + minimum.width);
        else x0 = Math.max(0, x1 - minimum.width);
        if (x1 - x0 < minimum.width) {
            if (towardsRight) x0 = Math.max(0, x1 - minimum.width);
            else x1 = Math.min(1, x0 + minimum.width);
        }
    }
    if (y1 - y0 < minimum.height) {
        const towardsBottom = !anchor || anchor.y <= (y0 + y1) / 2;
        if (towardsBottom) y1 = Math.min(1, y0 + minimum.height);
        else y0 = Math.max(0, y1 - minimum.height);
        if (y1 - y0 < minimum.height) {
            if (towardsBottom) y0 = Math.max(0, y1 - minimum.height);
            else y1 = Math.min(1, y0 + minimum.height);
        }
    }
    return {x0, y0, x1, y1};
};

export const isFullBox = (box, tolerance = 0.001) => !!box
    && Math.abs(box.x0) <= tolerance
    && Math.abs(box.y0) <= tolerance
    && Math.abs(box.x1 - 1) <= tolerance
    && Math.abs(box.y1 - 1) <= tolerance;

export const equalBox = (a, b, tolerance = 0.0005) => !!a && !!b
    && Math.abs(a.x0 - b.x0) <= tolerance
    && Math.abs(a.y0 - b.y0) <= tolerance
    && Math.abs(a.x1 - b.x1) <= tolerance
    && Math.abs(a.y1 - b.y1) <= tolerance;

// The service's spec form, `x0,y0,x1,y1`, at the precision a drag gives.
export const formatBox = (box) => (box
    ? [box.x0, box.y0, box.x1, box.y1].map((value) => Math.round(value * 10000) / 10000).join(',')
    : '');

// An image citation's own src without its `#crop=` fragment.
const baseSrc = (value) => String(value || '').replace(/#crop=[^#\s)]*$/, '');

// Where one image citation sits in the markdown: `![alt](src)`, with or without
// a `#crop=` fragment after the src. When the same citation appears more than
// once, `pos` (the editor's position for the picture whose button was pressed)
// picks the one that contains it; anything else is left alone.
export const findImageRange = (docText, src, alt, pos) => {
    const text = String(docText || '');
    const wanted = baseSrc(src);
    if (!wanted) return null;
    const found = [];
    for (const match of text.matchAll(/!\[([^\]]*)\]\(([^)\s]+)\)/g)) {
        if (match[1] !== alt || baseSrc(match[2]) !== wanted) continue;
        found.push({from: match.index, to: match.index + match[0].length});
    }
    if (found.length === 1) return found[0];
    if (found.length > 1 && Number.isFinite(pos)) {
        return found.find((range) => range.from <= pos && pos <= range.to) || null;
    }
    return null;
};
