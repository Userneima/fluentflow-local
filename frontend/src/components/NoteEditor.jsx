import {useEffect, useRef, useState} from 'react';
import {Compartment, EditorState} from '@codemirror/state';
import {EditorView, keymap} from '@codemirror/view';
import {defaultKeymap, history, historyKeymap, indentWithTab, redo, redoDepth, undo, undoDepth} from '@codemirror/commands';
import {markdown, markdownKeymap} from '@codemirror/lang-markdown';
import SvgIcon from './SvgIcon.jsx';
import NoteImageCropDialog from './NoteImageCropDialog.jsx';
import NoteImageViewer from './NoteImageViewer.jsx';
import SelectField from './SelectField.jsx';
import {noteImages, noteLivePreview, syncFocus} from '../lib/noteLivePreview.js';
import {lineStyleOf, setLineStyle, toggleInline, toggleList} from '../lib/noteEditorCommands.js';
import {followSection, noteFollow, setNoteFollow} from '../lib/noteFollowEditor.js';
import {findImageRange} from '../lib/noteImageCrop.js';
import {noteReadingStorage, readReadingPlace, readingPlaceOf, scrollTopForPlace, writeReadingPlace} from '../lib/noteReadingPlace.js';
import {toolbarButton} from '../lib/ui.js';

// The note editor (decision 5.34): the note's markdown source edited in place,
// shown the way Obsidian's live preview shows it. Nothing is converted on the
// way in or out, so callouts, heading links, tables and screenshot crops keep
// their exact text.
//
// What it reports: every change the user makes, as the whole markdown
// (onChange). What it takes: a newer note handed down by the page (an Obsidian
// edit taken in, a Feishu pull, a poll) replaces the text and is not reported
// back, so it is never saved again as if the user had typed it.
//
// `follow` (the note-follows-playback mock-up, decision 6.37): the sections'
// rows of times, the row playing now and whether to keep it in view. It only
// adds decorations. The reader scrolling (wheel, touch, keys) or pressing in
// the note (the scrollbar dragged, text selected, the cursor placed) reports
// `onUserScroll`, so the page stops pulling the note along. Only those, not
// every scroll event: the editor scrolls itself too (keeping its place while
// images load, taking in a newer note), and that is not the reader.
//
// Where the reader left the note (decision 5.63): the line that was at the top
// of the pane is put back when the note opens again, and kept there while the
// editor measures and the screenshots above it load. Only a note the reader
// scrolled themselves is written down; the follow switch kept with it is read
// by the page (useNoteFollow), so a note left away from the playback does not
// jump to it on opening.

const calloutColors = {
    question: '236, 117, 0',
    tip: '0, 160, 158',
    note: '8, 109, 221',
    todo: '8, 109, 221',
};

const calloutTheme = Object.fromEntries(Object.entries(calloutColors).flatMap(([type, rgb]) => [
    [`.cm-ob-callout-${type}`, {backgroundColor: `rgba(${rgb}, 0.1)`, '--ob-callout': `rgb(${rgb})`}],
]));

const editorTheme = EditorView.theme({
    '&': {height: '100%', color: 'var(--c-on-surface)', backgroundColor: 'transparent', fontSize: '16px'},
    '&.cm-focused': {outline: 'none'},
    '.cm-scroller': {
        fontFamily: 'inherit', lineHeight: '1.85', overflow: 'auto', padding: '20px 28px 160px',
    },
    '.cm-content': {maxWidth: '760px', margin: '0 auto', caretColor: 'var(--c-on-surface)', fontWeight: '500'},
    '.cm-line': {padding: '0 4px'},
    '.cm-cursor': {borderLeftColor: 'var(--c-on-surface)'},
    '&.cm-focused .cm-selectionBackground, .cm-selectionBackground, ::selection': {backgroundColor: 'rgba(59, 130, 246, 0.22)'},
    '.cm-ob-h1': {fontSize: '1.6em', fontWeight: '800', lineHeight: '1.35', padding: '0.4em 4px 0.3em'},
    '.cm-ob-h2': {fontSize: '1.4em', fontWeight: '800', lineHeight: '1.4', padding: '0.9em 4px 0.25em'},
    '.cm-ob-h3': {fontSize: '1.18em', fontWeight: '800', lineHeight: '1.45', padding: '0.7em 4px 0.2em'},
    '.cm-ob-h4, .cm-ob-h5, .cm-ob-h6': {fontWeight: '800'},
    '.cm-ob-delim': {color: 'var(--c-outline)', fontWeight: '500'},
    '.cm-ob-strong': {fontWeight: '800'},
    '.cm-ob-em': {fontStyle: 'italic'},
    '.cm-ob-code': {
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.88em',
        backgroundColor: 'var(--c-surface-container-high)', borderRadius: '4px', padding: '1px 4px',
    },
    '.cm-ob-codeblock': {
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.88em',
        backgroundColor: 'var(--c-surface-container-high)',
    },
    '.cm-ob-comment': {color: 'var(--c-outline)', fontSize: '0.85em'},
    '.cm-ob-source': {color: 'var(--c-outline)', fontSize: '0.9em'},
    '.cm-ob-marker': {display: 'inline-block', width: '1.6em', textIndent: '0', color: 'var(--c-on-surface-variant)'},
    '.cm-ob-marker-bullet': {textAlign: 'center', fontWeight: '800'},
    '.cm-ob-marker-ordered, .cm-ob-marker-src': {textAlign: 'left'},
    '.cm-ob-marker-src': {color: 'var(--c-outline)'},
    '.cm-ob-li': {},
    '.cm-ob-rule': {display: 'block', borderTop: '1px solid var(--c-outline-variant)', margin: '0.9em 0'},
    '.cm-ob-wikilink, .cm-ob-link': {
        color: '#3B82F6', cursor: 'pointer', textDecoration: 'underline', textDecorationColor: 'rgba(59,130,246,0.35)',
        textUnderlineOffset: '3px',
    },
    '.cm-ob-wikilink-src, .cm-ob-link-src': {color: '#3B82F6'},
    '.cm-ob-quote': {
        borderLeft: '3px solid var(--c-outline-variant)', paddingLeft: '14px !important',
        color: 'var(--c-on-surface-variant)',
    },
    '.cm-ob-callout': {
        borderLeft: '3px solid var(--ob-callout)', paddingLeft: '14px !important', paddingRight: '14px !important',
    },
    '.cm-ob-callout.cm-ob-block-first': {paddingTop: '8px !important', borderTopRightRadius: '6px', marginTop: '6px'},
    '.cm-ob-callout.cm-ob-block-last': {paddingBottom: '8px !important', borderBottomRightRadius: '6px', marginBottom: '6px'},
    '.cm-ob-callout-title': {color: 'var(--ob-callout)', fontWeight: '800'},
    '.cm-ob-callout-label': {
        display: 'inline-flex', alignItems: 'center', gap: '6px', marginRight: '6px',
        color: 'var(--ob-callout)', fontWeight: '800', verticalAlign: 'baseline',
    },
    '.cm-ob-callout-icon': {
        display: 'inline-flex', alignItems: 'center', justifyContent: 'center', width: '1.25em', height: '1.25em',
        borderRadius: '999px', border: '1.5px solid var(--ob-callout)', fontSize: '0.75em', lineHeight: '1',
    },
    ...calloutTheme,
    '.cm-ob-table-wrap': {padding: '4px 0 8px'},
    '.cm-ob-table-wrap.cm-ob-callout': {padding: '4px 14px 10px'},
    '.cm-ob-table-scroll': {overflowX: 'auto'},
    '.cm-ob-table-wrap table': {borderCollapse: 'collapse', width: '100%', fontSize: '0.92em', lineHeight: '1.6'},
    '.cm-ob-table-wrap th, .cm-ob-table-wrap td': {
        border: '1px solid var(--c-outline-variant)', padding: '6px 10px', textAlign: 'left', verticalAlign: 'top',
    },
    '.cm-ob-table-wrap th': {backgroundColor: 'var(--c-surface-container-low)', fontWeight: '800'},
    '.cm-ob-table-wrap code': {
        fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.88em',
        backgroundColor: 'var(--c-surface-container-high)', borderRadius: '4px', padding: '1px 4px',
    },
    '.cm-ob-table-src': {fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace', fontSize: '0.82em'},
    '.cm-ob-image': {display: 'block', position: 'relative', margin: '8px 0', textIndent: '0'},
    '.cm-ob-image img': {display: 'block', maxWidth: '100%', borderRadius: '8px', cursor: 'zoom-in'},
    '.cm-ob-image-crop': {
        position: 'absolute', top: '6px', right: '6px', zIndex: '2',
        opacity: '0', pointerEvents: 'none', transition: 'opacity 0.15s',
    },
    '.cm-ob-image:hover .cm-ob-image-crop, .cm-ob-image:focus-within .cm-ob-image-crop': {
        opacity: '1', pointerEvents: 'auto',
    },
    '.cm-ob-crop': {
        display: 'block', position: 'relative', overflow: 'hidden', width: '100%', aspectRatio: '16 / 9', borderRadius: '8px',
    },
    '.cm-ob-crop img': {position: 'absolute', maxWidth: 'none', borderRadius: '0'},
    '.cm-ob-caption': {display: 'block', fontSize: '0.78em', color: 'var(--c-on-surface-variant)', marginTop: '4px'},
    '.cm-ob-flash': {backgroundColor: 'rgba(59, 130, 246, 0.14)', transition: 'background-color 0.3s'},
});


const ToolbarButton = ({className = 'inline-flex', disabled = false, icon, label, onClick}) => (
    <button
        type="button"
        title={label}
        aria-label={label}
        disabled={disabled}
        onMouseDown={(event) => event.preventDefault()}
        onClick={onClick}
        className={`${className} ${toolbarButton()}`}
    >
        <SvgIcon name={icon} className="text-[17px]"/>
    </button>
);

// A note written with Windows line ends keeps them; any other note uses \n.
const lineSeparatorFor = (text) => (text.includes('\r\n') ? '\r\n' : undefined);

const NoteEditor = ({readOnly = false, lang = 'zh', markdown: source = '', onChange, onEditingChange, taskId = '', apiBase = '', follow = null, viewMode = 'preview'}) => {
    const hostRef = useRef(null);
    const viewRef = useRef(null);
    // The reader's own place in the note (noteReadingPlace.js): the place this
    // editor was opened at, kept in view while the editor measures and the
    // screenshots above it load, and whether the reader has touched the note
    // since (only then is a place written down again).
    const keepingPlaceRef = useRef(null);
    const readerMovedRef = useRef(false);
    const onChangeRef = useRef(onChange);
    onChangeRef.current = onChange;
    const onEditingChangeRef = useRef(onEditingChange);
    onEditingChangeRef.current = onEditingChange;
    const followRef = useRef(follow);
    followRef.current = follow;
    // Whether this note follows playback is fixed when the editor is built
    // (the page builds one per note).
    const followOnRef = useRef(!!follow);
    const pushFollow = (view) => {
        if (!followOnRef.current || !view) return;
        view.dispatch({effects: setNoteFollow.of({rows: followRef.current?.rows || null, activeKey: followRef.current?.activeKey || null, alsoKeys: followRef.current?.alsoKeys || []})});
    };
    // The texts this editor reported recently. The page hands them back as
    // `markdown`, possibly a keystroke behind; an echo must not be applied
    // over newer typing.
    const reportedRef = useRef([]);
    // A table cell being edited holds its text until it is left; a newer copy
    // from the page waits for that, so the cell is not taken away mid-typing.
    const cellOpenRef = useRef(false);
    const pendingSourceRef = useRef(null);
    const createStateRef = useRef(null);
    const [toolbar, setToolbar] = useState({style: 'p', canUndo: false, canRedo: false});
    const [cellOpen, setCellOpen] = useState(false);
    const [crop, setCrop] = useState(null);
    // The enlarged picture (decision 5.67): every screenshot of the note in
    // order, and the one whose picture was pressed.
    const [viewer, setViewer] = useState(null);
    const viewRequestRef = useRef(null);
    viewRequestRef.current = (request) => {
        const view = viewRef.current;
        if (!view || !request) return;
        const text = view.state.doc.toString();
        const images = noteImages(text, {apiBase, taskId});
        let pos;
        try { pos = request.node ? view.posAtDOM(request.node) : undefined; } catch (_) { pos = undefined; }
        // The citation's own range says which copy was pressed when the same
        // picture appears in the note more than once.
        const range = findImageRange(text, request.src, request.alt, pos);
        const index = range ? images.findIndex((image) => image.from === range.from) : -1;
        if (index < 0) return;
        setViewer({images, index});
    };
    // The picture whose 「裁剪」 button was pressed: its src and alt as the note
    // writes them, and where it sits now (the widget's node is read while the
    // editor still holds it).
    const cropRequestRef = useRef(null);
    cropRequestRef.current = (request) => {
        const view = viewRef.current;
        let pos;
        try { pos = view && request?.node ? view.posAtDOM(request.node) : undefined; } catch (_) { pos = undefined; }
        setCrop({...request, pos});
    };
    // The view the page asks for (its 预览 / 源码 switch): 预览 shows the note
    // formatted, the line under the cursor as its markdown; 源码 shows every
    // line as the markdown it is. Both edit the same text, so changing the
    // view reports no edit. Kept in a compartment so the editor is not rebuilt
    // and the undo history and caret stay.
    const viewModeRef = useRef(viewMode);
    viewModeRef.current = viewMode;
    const shownViewModeRef = useRef(viewMode);
    const previewCompartmentRef = useRef(new Compartment());
    const livePreview = () => noteLivePreview({
        taskId,
        apiBase,
        lang,
        readOnly,
        onCropImage: readOnly ? undefined : (request) => cropRequestRef.current?.(request),
        onViewImage: (request) => viewRequestRef.current?.(request),
        onCellEditing: (open) => {
            cellOpenRef.current = open;
            setCellOpen(open);
            onEditingChangeRef.current?.(open);
            const view = viewRef.current;
            const pending = pendingSourceRef.current;
            if (open || !view || pending == null) return;
            pendingSourceRef.current = null;
            if (!reportedRef.current.includes(pending) && view.state.sliceDoc() !== pending) takePageCopy(view, pending);
        },
    });

    const toolbarFor = (state) => ({
        style: lineStyleOf(state),
        canUndo: undoDepth(state) > 0,
        canRedo: redoDepth(state) > 0,
    });

    // Take the page's copy as a fresh start: undo cannot step back into the
    // text it replaced, which would save the old note over the newer one.
    const takePageCopy = (view, text) => {
        const head = Math.min(view.state.selection.main.head, text.length);
        view.setState(createStateRef.current(text, head));
        syncFocus(view);
        pushFollow(view);
        reportedRef.current = [];
        // A newer note is not the place the reader left: its lines are not
        // the same ones.
        keepingPlaceRef.current = null;
        setToolbar(toolbarFor(view.state));
    };

    useEffect(() => {
        const extensions = (text) => [
            ...(lineSeparatorFor(text) ? [EditorState.lineSeparator.of(lineSeparatorFor(text))] : []),
            ...(readOnly ? [
                EditorState.readOnly.of(true), EditorView.editable.of(false),
                EditorState.changeFilter.of(() => false),
            ] : [history()]),
            markdown(),
            keymap.of([...markdownKeymap, ...defaultKeymap, ...historyKeymap, indentWithTab]),
            EditorView.lineWrapping,
            EditorView.contentAttributes.of({
                'aria-label': lang === 'zh' ? '笔记正文' : 'Note body',
                ...(readOnly ? {tabindex: '0', 'aria-readonly': 'true'} : {}),
                spellcheck: 'false',
            }),
            EditorView.updateListener.of((update) => {
                if (update.docChanged) {
                    // The user's edit is made on the text shown; a newer copy
                    // held back for an open cell is the page's to sort out
                    // (its save names the version this text came from).
                    pendingSourceRef.current = null;
                    const text = update.state.sliceDoc();
                    reportedRef.current = [...reportedRef.current.slice(-19), text];
                    onChangeRef.current?.(text);
                }
                if (update.docChanged || update.selectionSet) setToolbar(toolbarFor(update.state));
            }),
            editorTheme,
            ...(followOnRef.current ? [noteFollow({
                lang,
                onSeek: (seconds, rowId) => followRef.current?.onSeek?.(seconds, rowId),
                onFindOriginal: (text, spans) => followRef.current?.onFindOriginal?.(text, spans),
                canFind: () => !!followRef.current?.canFind,
                onAsk: (text, from) => followRef.current?.onAskPassage?.(text, from),
                canAsk: () => !!followRef.current?.canAsk,
            })] : []),
            previewCompartmentRef.current.of(viewModeRef.current === 'source' ? [] : livePreview()),
        ];
        createStateRef.current = (text, head = 0) => EditorState.create({doc: text, selection: {anchor: head}, extensions: extensions(text)});
        const view = new EditorView({parent: hostRef.current, state: createStateRef.current(source)});
        viewRef.current = view;
        pushFollow(view);
        // The place the reader left this note at is put back and kept there
        // while CodeMirror measures the lines and the screenshots above it
        // load. A place is written down only after the reader moved the note
        // themselves, so a note opened and left again keeps opening at the
        // top, or where the playback is (noteReadingPlace.js).
        const scroller = view.scrollDOM;
        const storage = noteReadingStorage();
        let saveTimer = 0;
        let pictureWindow = 0;
        const savePlace = () => {
            if (!taskId || !readerMovedRef.current) return;
            const place = readingPlaceOf(view);
            if (place) writeReadingPlace(storage, taskId, {...place, following: followRef.current?.following !== false});
        };
        const putBack = () => {
            const place = keepingPlaceRef.current;
            if (!place) return;
            const top = scrollTopForPlace(view, place);
            if (top !== null && Math.abs(top - scroller.scrollTop) > 1) scroller.scrollTop = top;
        };
        const settle = (frames) => {
            putBack();
            if (frames > 1 && keepingPlaceRef.current) requestAnimationFrame(() => settle(frames - 1));
        };
        const onPictureLoad = () => {
            if (pictureWindow && Date.now() < pictureWindow) putBack();
        };
        keepingPlaceRef.current = readReadingPlace(storage, taskId);
        if (keepingPlaceRef.current) {
            // CodeMirror measures the viewport in frames of its own; keeping
            // the place for about a second and a half outlasts those passes
            // without holding the note once the reader moves it.
            requestAnimationFrame(() => settle(90));
            pictureWindow = Date.now() + 3000;
            scroller.addEventListener('load', onPictureLoad, true);
        }
        const markReaderMoved = () => {
            readerMovedRef.current = true;
            keepingPlaceRef.current = null;
        };
        const saveSoon = () => {
            if (!readerMovedRef.current || saveTimer) return;
            saveTimer = window.setTimeout(() => { saveTimer = 0; savePlace(); }, 300);
        };
        scroller.addEventListener('scroll', saveSoon, {passive: true});
        scroller.addEventListener('wheel', markReaderMoved, {passive: true});
        scroller.addEventListener('touchmove', markReaderMoved, {passive: true});
        scroller.addEventListener('pointerdown', markReaderMoved);
        view.contentDOM.addEventListener('keydown', markReaderMoved);
        window.addEventListener('pagehide', savePlace);
        // Scrolling the note means the reader is reading elsewhere: the page
        // stops pulling the note along with the playback until they ask.
        // Typing or pressing in the text stops it only while they are in it:
        // leaving the text follows again (owner, 2026-11-19).
        const userScrolled = () => followRef.current?.onUserScroll?.();
        const userEditing = () => followRef.current?.onUserEdit?.();
        // Switching to another app is not leaving the note.
        const userLeft = () => { if (document.hasFocus()) followRef.current?.onEditLeave?.(); };
        const pressed = (event) => (view.contentDOM.contains(event.target) ? userEditing() : userScrolled());
        if (followOnRef.current) {
            view.scrollDOM.addEventListener('wheel', userScrolled, {passive: true});
            view.scrollDOM.addEventListener('touchmove', userScrolled, {passive: true});
            view.scrollDOM.addEventListener('pointerdown', pressed);
            view.contentDOM.addEventListener('keydown', userEditing);
            view.contentDOM.addEventListener('blur', userLeft);
        }
        return () => {
            window.removeEventListener('pagehide', savePlace);
            scroller.removeEventListener('scroll', saveSoon);
            scroller.removeEventListener('wheel', markReaderMoved);
            scroller.removeEventListener('touchmove', markReaderMoved);
            scroller.removeEventListener('pointerdown', markReaderMoved);
            scroller.removeEventListener('load', onPictureLoad, true);
            view.contentDOM.removeEventListener('keydown', markReaderMoved);
            if (saveTimer) window.clearTimeout(saveTimer);
            savePlace();
            keepingPlaceRef.current = null;
            view.scrollDOM.removeEventListener('wheel', userScrolled);
            view.scrollDOM.removeEventListener('touchmove', userScrolled);
            view.scrollDOM.removeEventListener('pointerdown', pressed);
            view.contentDOM.removeEventListener('keydown', userEditing);
            view.contentDOM.removeEventListener('blur', userLeft);
            if (cellOpenRef.current) onEditingChangeRef.current?.(false);
            view.destroy();
        };
        // Built once per note (the page keys this component by task).
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    useEffect(() => {
        const view = viewRef.current;
        if (!view || shownViewModeRef.current === viewMode) return;
        shownViewModeRef.current = viewMode;
        // A table cell open in 预览 is left first, so the page is not left
        // waiting on a cell that is no longer on screen.
        if (cellOpenRef.current) {
            cellOpenRef.current = false;
            setCellOpen(false);
            onEditingChangeRef.current?.(false);
        }
        view.dispatch({effects: previewCompartmentRef.current.reconfigure(viewMode === 'source' ? [] : livePreview())});
        syncFocus(view);
        pushFollow(view);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [viewMode]);

    useEffect(() => {
        const view = viewRef.current;
        if (!view || reportedRef.current.includes(source)) return;
        if (cellOpenRef.current) {
            pendingSourceRef.current = source;
            return;
        }
        if (view.state.sliceDoc() === source) return;
        takePageCopy(view, source);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [source]);

    useEffect(() => {
        pushFollow(viewRef.current);
    }, [follow?.rows, follow?.activeKey, follow?.alsoKeys]);

    useEffect(() => {
        if (follow?.following && follow?.activeKey) {
            // The playback decides where the note is from now on; the place
            // put back when it opened is not kept any longer.
            keepingPlaceRef.current = null;
            followSection(viewRef.current, follow.activeKey, follow.progress ?? 0);
        }
    }, [follow?.following, follow?.activeKey, follow?.revealToken, follow?.progress]);

    const run = (command) => { const view = viewRef.current; if (view) command(view); };

    const closeCrop = () => {
        setCrop(null);
        viewRef.current?.focus();
    };

    const closeViewer = () => {
        setViewer(null);
        viewRef.current?.focus();
    };

    // Swap only the citation that was pressed, in one step the history can
    // undo. The picture is gone from the note already: nothing to change.
    const applyCrop = (nextSrc) => {
        const view = viewRef.current;
        const request = crop;
        setCrop(null);
        if (!view || !request) {
            viewRef.current?.focus();
            return;
        }
        const range = findImageRange(view.state.doc.toString(), request.src, request.alt, request.pos);
        if (range) {
            view.dispatch({
                changes: {from: range.from, to: range.to, insert: `![${request.alt}](${nextSrc})`},
                userEvent: 'input',
            });
        }
        view.focus();
    };

    const labels = lang === 'zh'
        ? {style: '文本样式', paragraph: '正文', heading1: '一级标题', heading2: '二级标题', heading3: '三级标题', bold: '加粗', italic: '斜体', bulletList: '项目列表', orderedList: '编号列表', undo: '撤销', redo: '重做'}
        : {style: 'Text style', paragraph: 'Paragraph', heading1: 'Heading 1', heading2: 'Heading 2', heading3: 'Heading 3', bold: 'Bold', italic: 'Italic', bulletList: 'Bullet list', orderedList: 'Numbered list', undo: 'Undo', redo: 'Redo'};

    return (
        <div className="@container flex min-h-0 flex-1 flex-col">
            {!readOnly && <div data-testid="note-toolbar" className="flex shrink-0 flex-nowrap items-center gap-1.5 border-b border-outline-variant bg-surface-container-low px-4 py-2">
                <SelectField
                    id="note-line-style"
                    label={labels.style}
                    value={['h2', 'h3', 'h4'].includes(toolbar.style) ? toolbar.style : 'p'}
                    options={[
                        {value: 'p', label: labels.paragraph},
                        {value: 'h2', label: labels.heading1},
                        {value: 'h3', label: labels.heading2},
                        {value: 'h4', label: labels.heading3},
                    ]}
                    disabled={cellOpen}
                    size="md"
                    className="w-[7.25rem]"
                    onChange={(next) => run((view) => setLineStyle(view, next))}
                />
                <span className="h-5 w-px bg-outline-variant" aria-hidden="true"/>
                <ToolbarButton disabled={cellOpen} icon="format_bold" label={labels.bold} onClick={() => run((view) => toggleInline(view, '**'))}/>
                <ToolbarButton disabled={cellOpen} icon="format_italic" label={labels.italic} onClick={() => run((view) => toggleInline(view, '*'))}/>
                <ToolbarButton disabled={cellOpen} icon="format_list_bulleted" label={labels.bulletList} onClick={() => run((view) => toggleList(view, 'bullet'))}/>
                <ToolbarButton disabled={cellOpen} icon="format_list_numbered" label={labels.orderedList} onClick={() => run((view) => toggleList(view, 'ordered'))}/>
                {/* A narrow pane keeps the formatting buttons on one row; undo and redo stay on Ctrl+Z and Ctrl+Shift+Z there. */}
                <ToolbarButton className="hidden @[25rem]:inline-flex" disabled={cellOpen || !toolbar.canUndo} icon="undo" label={labels.undo} onClick={() => run((view) => { undo(view); view.focus(); })}/>
                <ToolbarButton className="hidden @[25rem]:inline-flex" disabled={cellOpen || !toolbar.canRedo} icon="redo" label={labels.redo} onClick={() => run((view) => { redo(view); view.focus(); })}/>
            </div>}
            <div ref={hostRef} data-testid="note-editor" className="min-h-0 flex-1"/>
            {crop ? (
                <NoteImageCropDialog
                    lang={lang}
                    taskId={taskId}
                    apiBase={apiBase}
                    src={crop.src}
                    alt={crop.alt}
                    onApply={applyCrop}
                    onClose={closeCrop}
                />
            ) : null}
            {viewer ? (
                <NoteImageViewer
                    lang={lang}
                    images={viewer.images}
                    index={viewer.index}
                    onClose={closeViewer}
                />
            ) : null}
        </div>
    );
};

export default NoteEditor;
