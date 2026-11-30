// Choosing which part of a screenshot the note keeps. Opened from the
// screenshot's 「裁剪」 button in the note editor's live preview: the picture is
// shown whole, the current region (if the note already points at a crop) is
// outlined, and the user drags a new one. 「完成」 hands the region to the
// service, which cuts it and answers the address the note should cite instead.
// Only that one image citation is replaced by the caller.

import {useEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {AlertCircle, LoaderCircle, X} from 'lucide-react';
import {apiFetch} from '../app/shared.jsx';
import {useDismissable} from '../lib/useDismissable.js';
import {button, floatingLayer, iconButton} from '../lib/ui.js';
import {
    boxFromPoints,
    boxToPixels,
    equalBox,
    formatBox,
    isFullBox,
    moveBox,
    pixelsToBox,
    resizeBox,
    wholeBox,
    withMinSize,
} from '../lib/noteImageCrop.js';

const copy = (lang) => (lang === 'zh' ? {
    title: '裁剪图片',
    hint: '拖框选择要保留的部分',
    close: '关闭',
    loading: '正在读取图片…',
    loadFailed: '图片没能读取，重试一次。',
    retry: '重试',
    restore: '恢复整图',
    cancel: '取消',
    done: '完成',
    cropping: '正在裁剪…',
    cropFailed: '这次没能裁好，重试一次。',
} : {
    title: 'Crop image',
    hint: 'Drag a box around the part to keep',
    close: 'Close',
    loading: 'Reading the image…',
    loadFailed: 'The image could not be read. Try again.',
    retry: 'Retry',
    restore: 'Restore full image',
    cancel: 'Cancel',
    done: 'Done',
    cropping: 'Cropping…',
    cropFailed: 'The crop did not go through. Try again.',
});

const detailOf = (payload, fallback) => {
    const detail = payload?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (detail && typeof detail.message === 'string' && detail.message.trim()) return detail.message;
    return fallback;
};

const messageOf = (error, fallback) => {
    const message = String(error?.message || '').trim();
    return message && message !== '[object Object]' ? message : fallback;
};

const clamp01 = (value) => Math.min(1, Math.max(0, Number(value) || 0));

const HANDLES = [
    {name: 'nw', cursor: 'cursor-nwse-resize', style: {left: 0, top: 0, transform: 'translate(-50%, -50%)'}},
    {name: 'n', cursor: 'cursor-ns-resize', style: {left: '50%', top: 0, transform: 'translate(-50%, -50%)'}},
    {name: 'ne', cursor: 'cursor-nesw-resize', style: {left: '100%', top: 0, transform: 'translate(-50%, -50%)'}},
    {name: 'e', cursor: 'cursor-ew-resize', style: {left: '100%', top: '50%', transform: 'translate(-50%, -50%)'}},
    {name: 'se', cursor: 'cursor-nwse-resize', style: {left: '100%', top: '100%', transform: 'translate(-50%, -50%)'}},
    {name: 's', cursor: 'cursor-ns-resize', style: {left: '50%', top: '100%', transform: 'translate(-50%, -50%)'}},
    {name: 'sw', cursor: 'cursor-nesw-resize', style: {left: 0, top: '100%', transform: 'translate(-50%, -50%)'}},
    {name: 'w', cursor: 'cursor-ew-resize', style: {left: 0, top: '50%', transform: 'translate(-50%, -50%)'}},
];

const NoteImageCropDialog = ({lang = 'zh', taskId, apiBase = '', src, alt = '', onApply, onClose}) => {
    const text = copy(lang);
    const [image, setImage] = useState(null);
    const [loading, setLoading] = useState(true);
    const [loadError, setLoadError] = useState('');
    const [box, setBoxState] = useState(wholeBox());
    const [submitting, setSubmitting] = useState(false);
    const [submitError, setSubmitError] = useState('');
    const [attempt, setAttempt] = useState(0);
    const stageRef = useRef(null);
    const imageRef = useRef(null);
    const boxRef = useRef(box);
    const dragRef = useRef(null);
    const submittingRef = useRef(submitting);
    submittingRef.current = submitting;
    const closedRef = useRef(false);
    const close = () => {
        if (closedRef.current || submittingRef.current) return;
        closedRef.current = true;
        onClose?.();
    };
    const dialogRef = useDismissable(true, close, {closeOnOutsideClick: false, trapFocus: true});

    const setBox = (next) => {
        if (equalBox(next, boxRef.current)) return;
        boxRef.current = next;
        setBoxState(next);
    };

    const url = `${apiBase}/jobs/${encodeURIComponent(taskId || '')}/note/image-crop?src=${encodeURIComponent(src || '')}`;

    useEffect(() => {
        let cancelled = false;
        setLoading(true);
        setLoadError('');
        setImage(null);
        apiFetch(url)
            .then(async (response) => {
                let payload = {};
                try { payload = await response.json(); } catch (_) { /* not json */ }
                if (!response.ok) throw new Error(detailOf(payload, text.loadFailed));
                if (!payload?.url) throw new Error(text.loadFailed);
                return payload;
            })
            .then((payload) => {
                if (cancelled) return;
                setImage(payload);
                setBox(payload.box ? {
                    x0: clamp01(payload.box[0]),
                    y0: clamp01(payload.box[1]),
                    x1: clamp01(payload.box[2]),
                    y1: clamp01(payload.box[3]),
                } : wholeBox());
                setLoading(false);
            })
            .catch((error) => {
                if (cancelled) return;
                setLoadError(messageOf(error, text.loadFailed));
                setLoading(false);
            });
        return () => { cancelled = true; };
        // `text` is built from `lang`; the values are fixed strings.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [url, attempt, lang]);

    const displaySrc = (imageUrl) => {
        if (/^(?:https?:|data:|blob:)/i.test(imageUrl)) return imageUrl;
        return `${apiBase}${imageUrl}`;
    };

    const imageWidth = Number(image?.width) || 0;
    const imageHeight = Number(image?.height) || 0;

    const pointAt = (event) => {
        const rect = imageRef.current?.getBoundingClientRect?.();
        if (!rect || !rect.width || !rect.height) return {x: 0, y: 0};
        const point = pixelsToBox({
            left: event.clientX - rect.left,
            top: event.clientY - rect.top,
            width: 0,
            height: 0,
        }, rect.width, rect.height);
        return {x: point.x0, y: point.y0};
    };

    const capture = (event) => {
        try { stageRef.current?.setPointerCapture?.(event.pointerId); } catch (_) { /* not supported */ }
    };

    const release = (event) => {
        try { stageRef.current?.releasePointerCapture?.(event.pointerId); } catch (_) { /* not supported */ }
    };

    const startDraw = (event) => {
        if (!image || submittingRef.current) return;
        if (event.button !== undefined && event.button !== 0) return;
        const point = pointAt(event);
        capture(event);
        dragRef.current = {mode: 'draw', start: point};
        setBox({x0: point.x, y0: point.y, x1: point.x, y1: point.y});
    };

    const startMove = (event) => {
        if (!image || submittingRef.current) return;
        event.preventDefault();
        event.stopPropagation();
        capture(event);
        dragRef.current = {mode: 'move', start: pointAt(event), box: boxRef.current};
    };

    // What the whole picture covers is the selection the tool opens with; a
    // press inside it draws the new region, because a picture-whole box has
    // nowhere to move. Once a region is smaller, pressing inside moves it.
    const startBoxDrag = (event) => {
        if (!image || submittingRef.current) return;
        if (!isFullBox(boxRef.current)) {
            startMove(event);
            return;
        }
        event.preventDefault();
        event.stopPropagation();
        startDraw(event);
    };

    const startResize = (handle) => (event) => {
        if (!image || submittingRef.current) return;
        event.preventDefault();
        event.stopPropagation();
        capture(event);
        dragRef.current = {mode: 'resize', handle, start: pointAt(event), box: boxRef.current};
    };

    const onPointerMove = (event) => {
        const drag = dragRef.current;
        if (!drag) return;
        const point = pointAt(event);
        if (drag.mode === 'move') {
            setBox(moveBox(drag.box, point.x - drag.start.x, point.y - drag.start.y));
        } else if (drag.mode === 'resize') {
            setBox(resizeBox(drag.box, drag.handle, point.x - drag.start.x, point.y - drag.start.y, {
                width: imageWidth, height: imageHeight, minPx: 16,
            }));
        } else {
            setBox(withMinSize(boxFromPoints(drag.start, point), {
                width: imageWidth, height: imageHeight, minPx: 16, anchor: drag.start,
            }));
        }
    };

    const onPointerUp = (event) => {
        const drag = dragRef.current;
        dragRef.current = null;
        release(event);
        if (drag?.mode === 'draw') {
            setBox(withMinSize(boxRef.current, {
                width: imageWidth, height: imageHeight, minPx: 16, anchor: drag.start,
            }));
        }
    };

    const retryLoad = () => setAttempt((value) => value + 1);

    const submit = async () => {
        if (!image || submittingRef.current) return;
        submittingRef.current = true;
        setSubmitting(true);
        setSubmitError('');
        const full = isFullBox(boxRef.current);
        const boxToSend = full ? null : formatBox(boxRef.current).split(',').map(Number);
        try {
            const response = await apiFetch(url, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({src, box: boxToSend}),
            });
            let payload = {};
            try { payload = await response.json(); } catch (_) { /* not json */ }
            if (!response.ok) throw new Error(detailOf(payload, text.cropFailed));
            const address = /^(?:https?:|\/)/i.test(String(src || '').trim()) ? payload.url : payload.file;
            if (!address) throw new Error(text.cropFailed);
            onApply?.(address);
        } catch (error) {
            submittingRef.current = false;
            setSubmitting(false);
            setSubmitError(messageOf(error, text.cropFailed));
        }
    };

    const onKeyDown = (event) => {
        if (event.key === 'Tab') return; // the focus trap keeps Tab inside
        if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            if (!submittingRef.current) close();
            return;
        }
        event.stopPropagation();
        if (!image || submittingRef.current) return;
        const step = event.shiftKey ? 10 : 1;
        const dx = imageWidth > 0 ? step / imageWidth : 0;
        const dy = imageHeight > 0 ? step / imageHeight : 0;
        let next = null;
        if (event.key === 'ArrowLeft') next = moveBox(boxRef.current, -dx, 0);
        else if (event.key === 'ArrowRight') next = moveBox(boxRef.current, dx, 0);
        else if (event.key === 'ArrowUp') next = moveBox(boxRef.current, 0, -dy);
        else if (event.key === 'ArrowDown') next = moveBox(boxRef.current, 0, dy);
        if (!next) return;
        event.preventDefault();
        setBox(next);
    };

    const ready = !!image && !loading;
    const showRestore = ready && !isFullBox(box);
    // The box as percentages of the picture shown (its own pixels / 100).
    const shown = boxToPixels(box, 100, 100);

    return createPortal(
        <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/45 px-4 py-6 backdrop-blur-sm">
            <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-labelledby="note-image-crop-title"
                aria-describedby="note-image-crop-hint"
                onKeyDown={onKeyDown}
                className={`flex max-h-[90vh] w-full max-w-[900px] flex-col overflow-hidden ${floatingLayer}`}
            >
                <div className="flex items-start gap-4 px-5 pb-2 pt-4">
                    <div className="min-w-0 flex-1">
                        <h2 id="note-image-crop-title" className="text-[16px] font-extrabold text-[#111111] dark:text-white">
                            {text.title}
                        </h2>
                        <p id="note-image-crop-hint" className="mt-1 text-[13px] leading-5 text-[#666] dark:text-white/60">
                            {text.hint}
                        </p>
                    </div>
                    <button type="button" aria-label={text.close} title={text.close} onClick={close} className={iconButton('quiet', 'md')}>
                        <X className="size-4" strokeWidth={2.15}/>
                    </button>
                </div>

                <div className="min-h-0 flex-1 overflow-auto px-5 py-3">
                    {loading ? (
                        <p className="flex items-center gap-2 py-10 text-[13px] font-semibold text-[#666] dark:text-white/60">
                            <LoaderCircle className="size-4 animate-spin" strokeWidth={2.15}/>
                            {text.loading}
                        </p>
                    ) : loadError ? (
                        <div className="flex flex-wrap items-center gap-3 rounded-[12px] bg-[#fef3f2] px-3 py-2.5 text-[13px] font-semibold text-red-700 dark:bg-red-500/10 dark:text-red-200">
                            <AlertCircle className="size-4 shrink-0" strokeWidth={2.15}/>
                            <span className="min-w-0 flex-1 break-words">{loadError}</span>
                            <button type="button" onClick={retryLoad} className={button('secondary', 'sm')}>{text.retry}</button>
                        </div>
                    ) : (
                        <div className="flex justify-center">
                            <div
                                ref={stageRef}
                                data-testid="note-crop-stage"
                                className="relative inline-block max-w-full touch-none select-none"
                                onPointerDown={startDraw}
                                onPointerMove={onPointerMove}
                                onPointerUp={onPointerUp}
                                onPointerCancel={onPointerUp}
                            >
                                <img
                                    ref={imageRef}
                                    src={displaySrc(image.url)}
                                    alt={alt}
                                    draggable={false}
                                    className="block max-h-[70vh] max-w-full rounded-[8px]"
                                />
                                <div className="pointer-events-none absolute inset-0 overflow-hidden rounded-[8px]">
                                    <div className="absolute bg-black/45" style={{left: 0, right: 0, top: 0, height: `${shown.top}%`}}/>
                                    <div className="absolute bg-black/45" style={{left: 0, right: 0, bottom: 0, height: `${100 - shown.top - shown.height}%`}}/>
                                    <div className="absolute bg-black/45" style={{left: 0, top: `${shown.top}%`, width: `${shown.left}%`, height: `${shown.height}%`}}/>
                                    <div className="absolute bg-black/45" style={{right: 0, top: `${shown.top}%`, width: `${100 - shown.left - shown.width}%`, height: `${shown.height}%`}}/>
                                </div>
                                <div
                                    data-testid="note-crop-box"
                                    className="absolute cursor-move border-2 border-white shadow-[0_0_0_1px_rgba(0,0,0,0.5)]"
                                    style={{
                                        left: `${shown.left}%`,
                                        top: `${shown.top}%`,
                                        width: `${shown.width}%`,
                                        height: `${shown.height}%`,
                                    }}
                                    onPointerDown={startBoxDrag}
                                >
                                    {HANDLES.map(({name, cursor, style}) => (
                                        <span
                                            key={name}
                                            data-handle={name}
                                            className={`absolute size-[10px] border border-white bg-[#111111] ${cursor}`}
                                            style={style}
                                            onPointerDown={startResize(name)}
                                        />
                                    ))}
                                </div>
                            </div>
                        </div>
                    )}
                </div>

                {submitError ? (
                    <div className="mx-5 mb-1 flex flex-wrap items-center gap-3 rounded-[12px] bg-[#fef3f2] px-3 py-2 text-[13px] font-semibold text-red-700 dark:bg-red-500/10 dark:text-red-200">
                        <AlertCircle className="size-4 shrink-0" strokeWidth={2.15}/>
                        <span className="min-w-0 flex-1 break-words">{submitError}</span>
                        <button type="button" disabled={submitting} onClick={submit} className={button('secondary', 'sm')}>{text.retry}</button>
                    </div>
                ) : null}

                <div className="flex flex-wrap items-center gap-2 px-5 pb-4 pt-2">
                    {showRestore ? (
                        <button type="button" disabled={submitting} onClick={() => { setBox(wholeBox()); setSubmitError(''); }} className={button('quiet', 'md')}>
                            {text.restore}
                        </button>
                    ) : null}
                    <span className="ml-auto"/>
                    <button type="button" disabled={submitting} onClick={close} className={button('secondary', 'md')}>
                        {text.cancel}
                    </button>
                    <button type="button" disabled={!ready || submitting} onClick={submit} className={button('primary', 'md')}>
                        {submitting ? <LoaderCircle className="size-4 animate-spin" strokeWidth={2.15}/> : null}
                        {submitting ? text.cropping : text.done}
                    </button>
                </div>
            </div>
        </div>,
        document.body,
    );
};

export default NoteImageCropDialog;
