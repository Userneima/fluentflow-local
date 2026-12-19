// A screenshot from the note, enlarged to the window (decision 5.67): the
// reader presses a picture in the note's live preview and sees it whole, at the
// region the note shows (a `#crop=` citation stays cropped), with its caption.
// 「看原图」 shows the whole frame of a cropped picture instead. The arrows and
// the left / right keys walk the note's other screenshots; Esc, the × and a
// press on the backdrop close it. Only the region the note shows is cut here;
// nothing about the picture or the note changes.

import {useEffect, useRef, useState} from 'react';
import {createPortal} from 'react-dom';
import {ChevronLeft, ChevronRight, X} from 'lucide-react';
import {parseCrop} from '../lib/noteLivePreview.js';
import {useDismissable} from '../lib/useDismissable.js';
import {button, iconButton} from '../lib/ui.js';

const copy = (lang) => (lang === 'zh' ? {
    close: '关闭',
    previous: '上一张',
    next: '下一张',
    showWhole: '看原图',
    showCrop: '看裁剪后的',
    label: '查看图片',
    failed: '这张图打不开',
} : {
    close: 'Close',
    previous: 'Previous image',
    next: 'Next image',
    showWhole: 'Show full image',
    showCrop: 'Show cropped region',
    label: 'View image',
    failed: 'Could not load this image',
});

const NoteImageViewer = ({lang = 'zh', images = [], index: openedAt = 0, onClose}) => {
    const text = copy(lang);
    const [index, setIndex] = useState(openedAt);
    const [failed, setFailed] = useState(false);
    const [whole, setWhole] = useState(false);
    // The size this picture takes on screen once it is measured: the region
    // shown fits the window in both directions, keeping the picture's shape.
    const [size, setSize] = useState(null);
    const stageRef = useRef(null);
    const imageRef = useRef(null);
    const dialogRef = useDismissable(true, () => onClose?.(), {closeOnOutsideClick: false, trapFocus: true});

    const image = images[index] || {src: '', alt: '', rawSrc: ''};
    const crop = whole ? null : parseCrop(image.rawSrc).crop;
    const spanW = crop ? crop.x1 - crop.x0 : 1;
    const spanH = crop ? crop.y1 - crop.y0 : 1;
    const last = images.length - 1;

    const measure = () => {
        const stage = stageRef.current;
        const img = imageRef.current;
        if (!stage || !img) return;
        const naturalWidth = img.naturalWidth || 0;
        const naturalHeight = img.naturalHeight || 0;
        const width = stage.clientWidth || 0;
        const height = stage.clientHeight || 0;
        if (!naturalWidth || !naturalHeight || !width || !height) return;
        const scale = Math.min(width / (naturalWidth * spanW), height / (naturalHeight * spanH));
        const next = {
            width: Math.max(1, Math.round(naturalWidth * spanW * scale)),
            height: Math.max(1, Math.round(naturalHeight * spanH * scale)),
        };
        setSize((prev) => (prev && prev.width === next.width && prev.height === next.height ? prev : next));
    };

    // Another picture, or the whole frame instead of the region: measured again
    // as soon as it has loaded and whenever the window changes size.
    useEffect(() => {
        measure();
        window.addEventListener('resize', measure);
        let observer = null;
        if (typeof ResizeObserver !== 'undefined' && stageRef.current) {
            observer = new ResizeObserver(() => measure());
            observer.observe(stageRef.current);
        }
        return () => {
            window.removeEventListener('resize', measure);
            observer?.disconnect();
        };
        // `measure` reads the picture now shown and the region it keeps.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [index, whole]);

    const step = (delta) => {
        const next = index + delta;
        if (next < 0 || next > last || next === index) return;
        setFailed(false);
        setIndex(next);
        setWhole(false);
        setSize(null);
    };

    // On the document, not the dialog: a click on the picture (which cannot
    // hold focus) drops focus to the body, and the arrows must still turn the
    // page. Capture phase, so the editor behind never sees them.
    const stepRef = useRef(step);
    stepRef.current = step;
    useEffect(() => {
        const onKey = (event) => {
            if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
            event.preventDefault();
            event.stopPropagation();
            stepRef.current(event.key === 'ArrowLeft' ? -1 : 1);
        };
        document.addEventListener('keydown', onKey, true);
        // The note behind does not scroll while the picture is open.
        const overflow = document.body.style.overflow;
        document.body.style.overflow = 'hidden';
        return () => {
            document.removeEventListener('keydown', onKey, true);
            document.body.style.overflow = overflow;
        };
    }, []);

    // A press on the dark space around the picture closes it; a press on the
    // picture, the caption or a control is those things' own.
    const onBackdrop = (event) => {
        if (event.target === event.currentTarget) onClose?.();
    };

    return createPortal(
        <div
            className="fixed inset-0 z-[80] flex flex-col bg-black/85 backdrop-blur-sm"
            onMouseDown={onBackdrop}
            data-testid="note-image-viewer"
        >
            <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-label={text.label}
                className="flex min-h-0 flex-1 flex-col"
            >
                <div className="flex shrink-0 items-center gap-2 px-4 py-3">
                    <span className="text-[13px] font-semibold tabular-nums text-white/60">
                        {images.length > 1 ? `${index + 1} / ${images.length}` : ''}
                    </span>
                    <span className="ml-auto"/>
                    {parseCrop(image.rawSrc).crop ? (
                        <button type="button" onClick={() => setWhole((value) => !value)} className={button('secondary', 'sm')}>
                            {whole ? text.showCrop : text.showWhole}
                        </button>
                    ) : null}
                    <button type="button" aria-label={text.close} title={text.close} onClick={() => onClose?.()} className={iconButton('secondary', 'md')}>
                        <X className="size-4" strokeWidth={2.15}/>
                    </button>
                </div>

                <div className="relative flex min-h-0 flex-1 items-center justify-center gap-3 px-4 pb-2" onMouseDown={onBackdrop}>
                    {index > 0 ? (
                        <button type="button" aria-label={text.previous} title={text.previous} onClick={() => step(-1)} className={`${iconButton('secondary', 'lg')} shrink-0`}>
                            <ChevronLeft className="size-5" strokeWidth={2.15}/>
                        </button>
                    ) : null}
                    {/* self-stretch: the row centres its items, so without it the
                        stage is only as tall as its content (the picture is
                        absolutely placed, so 0px) and nothing ever shows. */}
                    <div ref={stageRef} data-testid="note-image-viewer-stage" onMouseDown={onBackdrop} className="flex min-h-0 min-w-0 flex-1 items-center justify-center self-stretch">
                        {failed && <span role="status" className="text-sm text-white">{text.failed}</span>}
                        <div hidden={failed} className="relative overflow-hidden" style={size ? {width: `${size.width}px`, height: `${size.height}px`} : {width: '100%', height: '100%'}}>
                            <img
                                key={index}
                                ref={imageRef}
                                onError={() => setFailed(true)}
                                src={image.src}
                                alt={image.alt}
                                draggable={false}
                                onLoad={measure}
                                data-testid="note-image-viewer-image"
                                className="absolute"
                                style={{
                                    width: `${100 / spanW}%`,
                                    maxWidth: 'none',
                                    left: `${-100 * (crop ? crop.x0 : 0) / spanW}%`,
                                    top: `${-100 * (crop ? crop.y0 : 0) / spanH}%`,
                                }}
                            />
                        </div>
                    </div>
                    {index < last ? (
                        <button type="button" aria-label={text.next} title={text.next} onClick={() => step(1)} className={`${iconButton('secondary', 'lg')} shrink-0`}>
                            <ChevronRight className="size-5" strokeWidth={2.15}/>
                        </button>
                    ) : null}
                </div>

                {image.alt ? (
                    <p className="shrink-0 px-6 pb-6 text-center text-[13px] leading-5 text-white/70">{image.alt}</p>
                ) : null}
            </div>
        </div>,
        document.body,
    );
};

export default NoteImageViewer;
