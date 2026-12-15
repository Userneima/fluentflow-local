// 边看边问 on the editor page: a button in the window's bottom-right corner
// opens a floating box over the page, moved by its title bar and resized from
// any edge or corner; where it was and how big stay for the next visit. A
// question takes the time the video is at; the answer's times play the video;
// 「存进笔记」 puts the question and answer into the note as a question box in
// the section playing (lib/noteQuestion.js) and the note saves as after any
// edit. The conversation lasts as long as the page. The service side is
// backend/core/note_question.py.
import {useCallback, useEffect, useRef, useState} from 'react';
import SvgIcon from '../components/SvgIcon.jsx';
import {useApi} from '../app/shared.jsx';
import {fmtTime} from '../lib/format.js';
import {answerBlocks, questionCallout, withQuestion} from '../lib/noteQuestion.js';
import {button, floatingLayer, iconButton, timestampButton} from '../lib/ui.js';

const GEOMETRY_KEY = 'fluentflow_ask_panel';
const MIN_WIDTH = 300;
const MIN_HEIGHT = 240;
const MARGIN = 8;

const defaultGeometry = () => {
    const width = 400;
    const height = 520;
    const vw = window.innerWidth || 1440;
    const vh = window.innerHeight || 900;
    return {x: Math.max(MARGIN, vw - width - 24), y: Math.max(MARGIN, vh - height - 84), width, height};
};

// Kept inside the window: at least its title bar stays reachable after the
// window shrinks.
const clampGeometry = (geometry, vw = window.innerWidth || 1440, vh = window.innerHeight || 900) => {
    const width = Math.min(Math.max(MIN_WIDTH, geometry.width), Math.max(MIN_WIDTH, vw - MARGIN * 2));
    const height = Math.min(Math.max(MIN_HEIGHT, geometry.height), Math.max(MIN_HEIGHT, vh - MARGIN * 2));
    const x = Math.min(Math.max(MARGIN, geometry.x), Math.max(MARGIN, vw - width - MARGIN));
    const y = Math.min(Math.max(MARGIN, geometry.y), Math.max(MARGIN, vh - height - MARGIN));
    return {x, y, width, height};
};

const readGeometry = () => {
    try {
        const saved = JSON.parse(localStorage.getItem(GEOMETRY_KEY) || 'null');
        if (saved && ['x', 'y', 'width', 'height'].every((key) => Number.isFinite(saved[key]))) return clampGeometry(saved);
    } catch (_) { /* a broken value is replaced by the default */ }
    return clampGeometry(defaultGeometry());
};

const saveGeometry = (geometry) => {
    try { localStorage.setItem(GEOMETRY_KEY, JSON.stringify(geometry)); } catch (_) { /* this visit only */ }
};

// How a drag from each edge changes the box.
const resized = (start, edge, dx, dy) => {
    let {x, y, width, height} = start;
    if (edge.includes('e')) width = Math.max(MIN_WIDTH, start.width + dx);
    if (edge.includes('s')) height = Math.max(MIN_HEIGHT, start.height + dy);
    if (edge.includes('w')) {
        width = Math.max(MIN_WIDTH, start.width - dx);
        x = start.x + start.width - width;
    }
    if (edge.includes('n')) {
        height = Math.max(MIN_HEIGHT, start.height - dy);
        y = start.y + start.height - height;
    }
    return {x, y, width, height};
};

const EDGES = [
    ['n', 'left-2 right-2 top-0 h-1.5 cursor-ns-resize'],
    ['s', 'bottom-0 left-2 right-2 h-1.5 cursor-ns-resize'],
    ['e', 'bottom-2 right-0 top-2 w-1.5 cursor-ew-resize'],
    ['w', 'bottom-2 left-0 top-2 w-1.5 cursor-ew-resize'],
    ['ne', 'right-0 top-0 size-3 cursor-nesw-resize'],
    ['nw', 'left-0 top-0 size-3 cursor-nwse-resize'],
    ['se', 'bottom-0 right-0 size-3 cursor-nwse-resize'],
    ['sw', 'bottom-0 left-0 size-3 cursor-nesw-resize'],
];

const Answer = ({text, onSeek, lang}) => (
    <div className="space-y-1.5 text-[14px] leading-relaxed text-[#111111] dark:text-white/[0.92]">
        {answerBlocks(text).map((block, index) => (
            <p key={index} className={block.item ? 'relative pl-4' : ''}>
                {block.item && <span aria-hidden="true" className="absolute left-1 text-[#8a8a8a]">•</span>}
                {block.parts.map((part, at) => (
                    part.seconds !== undefined ? (
                        <button
                            key={at}
                            type="button"
                            onClick={() => onSeek(part.seconds)}
                            title={lang === 'zh' ? '播放这里' : 'Play from here'}
                            className={`mx-0.5 ${timestampButton(false)}`}
                        >
                            {part.label}
                        </button>
                    ) : part.bold !== undefined ? <strong key={at}>{part.bold}</strong> : <span key={at}>{part.text}</span>
                ))}
            </p>
        ))}
    </div>
);

const AskPanel = ({lang, taskId, canAsk, clock, seek, noteMarkdown, noteRows, canSaveToNote, saveNote, noteSaveStatus}) => {
    const {askAboutRecording} = useApi();
    const [open, setOpen] = useState(false);
    const [geometry, setGeometry] = useState(readGeometry);
    const [turns, setTurns] = useState([]);
    const [draft, setDraft] = useState('');
    const [pending, setPending] = useState(false);
    const [error, setError] = useState('');
    const listRef = useRef(null);
    const inputRef = useRef(null);
    const geometryRef = useRef(geometry);
    geometryRef.current = geometry;
    const taskRef = useRef(taskId);
    taskRef.current = taskId;

    // A new recording starts a new conversation; an answer still on its way
    // for the old one is dropped when it comes.
    useEffect(() => { setTurns([]); setError(''); setDraft(''); setPending(false); }, [taskId]);

    useEffect(() => {
        const onResize = () => setGeometry((current) => clampGeometry(current));
        window.addEventListener('resize', onResize);
        return () => window.removeEventListener('resize', onResize);
    }, []);

    useEffect(() => {
        if (open) inputRef.current?.focus();
    }, [open]);

    useEffect(() => {
        const list = listRef.current;
        if (list) list.scrollTop = list.scrollHeight;
    }, [turns, pending]);

    // Moving and resizing: the pointer is followed on the window so a fast
    // drag does not lose the box.
    const startDrag = useCallback((event, edge) => {
        if (event.button !== 0) return;
        if (!edge && event.target instanceof Element && event.target.closest('button')) return;
        event.preventDefault();
        const start = geometryRef.current;
        const from = {x: event.clientX, y: event.clientY};
        const move = (moveEvent) => {
            const dx = moveEvent.clientX - from.x;
            const dy = moveEvent.clientY - from.y;
            setGeometry(clampGeometry(edge ? resized(start, edge, dx, dy) : {...start, x: start.x + dx, y: start.y + dy}));
        };
        const stop = () => {
            window.removeEventListener('pointermove', move);
            window.removeEventListener('pointerup', stop);
            saveGeometry(geometryRef.current);
        };
        window.addEventListener('pointermove', move);
        window.addEventListener('pointerup', stop);
    }, []);

    const send = async () => {
        const question = draft.trim();
        if (!question || pending || !taskId) return;
        const now = clock?.();
        const at = Number.isFinite(now) ? now : null;
        setPending(true);
        setError('');
        setDraft('');
        const askedFor = taskId;
        try {
            const data = await askAboutRecording(taskId, {
                question,
                at,
                note: noteMarkdown || '',
                history: turns.map(({question: q, answer}) => ({question: q, answer})),
            });
            if (taskRef.current !== askedFor) return;
            setTurns((previous) => [...previous, {question, at, answer: data.answer || '', saved: false}]);
        } catch (err) {
            if (taskRef.current !== askedFor) return;
            // Given back only when nothing new was typed meanwhile.
            setDraft((current) => (current.trim() ? current : question));
            setError(err?.message || (lang === 'zh' ? '没有问成，再试一次。' : 'The question did not go through. Try again.'));
        } finally {
            if (taskRef.current === askedFor) setPending(false);
        }
    };

    const saveTurn = (index) => {
        const turn = turns[index];
        if (!turn) return;
        saveNote(withQuestion(noteMarkdown, {rows: noteRows, at: turn.at ?? undefined, question: turn.question, answer: turn.answer}));
        setTurns((previous) => previous.map((item, i) => (i === index ? {...item, saved: true} : item)));
    };

    if (!canAsk) return null;

    if (!open) return (
        <div className="fixed bottom-6 right-6 z-40 rounded-[10px] shadow-[0_12px_32px_-12px_rgba(17,17,17,0.5)]">
            <button type="button" data-testid="ask-open" onClick={() => setOpen(true)} className={button('primary', 'lg')}>
                <SvgIcon name="ask" className="text-[17px]"/>
                {lang === 'zh' ? '边看边问' : 'Ask'}
            </button>
        </div>
    );

    return (
        <section
            data-testid="ask-panel"
            aria-label={lang === 'zh' ? '边看边问' : 'Ask about the recording'}
            style={{left: geometry.x, top: geometry.y, width: geometry.width, height: geometry.height}}
            className={`fixed z-40 flex flex-col overflow-hidden ${floatingLayer}`}
        >
            <header
                onPointerDown={(event) => startDrag(event, null)}
                className="flex shrink-0 cursor-move select-none items-center gap-2 border-b border-[#e4e0e0] px-4 py-2.5 dark:border-white/[0.12]"
            >
                <SvgIcon name="ask" className="text-[#111111] dark:text-white"/>
                <h2 className="mr-auto font-headline text-[15px] font-extrabold">{lang === 'zh' ? '边看边问' : 'Ask'}</h2>
                <button
                    type="button"
                    data-testid="ask-close"
                    onClick={() => setOpen(false)}
                    aria-label={lang === 'zh' ? '收起' : 'Close'}
                    title={lang === 'zh' ? '收起（对话保留到离开这一页）' : 'Close (kept until you leave this page)'}
                    className={iconButton('quiet', 'sm')}
                >
                    <SvgIcon name="close" className="text-sm"/>
                </button>
            </header>
            <div ref={listRef} className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-3">
                {!turns.length && !pending && (
                    <p className="text-[13px] leading-relaxed text-[#666] dark:text-white/60">
                        {lang === 'zh'
                            ? '问的时候会带上视频现在播到的位置，按这条视频的原话回答。'
                            : 'Each question takes the point the video is at, and is answered from what this recording says.'}
                    </p>
                )}
                {turns.map((turn, index) => (
                    <div key={index} data-testid="ask-turn" className="space-y-2">
                        <div className="rounded-[12px] bg-[#f2f1f1] px-3 py-2 text-[14px] font-semibold dark:bg-white/[0.07]">
                            {turn.at !== null && (
                                <button type="button" onClick={() => seek(turn.at)} className={`mr-2 ${timestampButton(false)}`}>
                                    {fmtTime(turn.at)}
                                </button>
                            )}
                            {turn.question}
                        </div>
                        <Answer text={turn.answer} onSeek={seek} lang={lang}/>
                        {canSaveToNote && (() => {
                            // Put in only while the note still holds it (a save
                            // refused for a newer note reloads that one, and
                            // it can be put in again); called saved only once
                            // the note's own save says so.
                            const inNote = turn.saved && String(noteMarkdown || '').includes(questionCallout({question: turn.question, at: turn.at ?? undefined, answer: turn.answer}).split('\n')[0]);
                            const label = !inNote
                                ? (lang === 'zh' ? '存进笔记' : 'Save to note')
                                : noteSaveStatus === 'saved'
                                    ? (lang === 'zh' ? '已存进笔记' : 'In the note')
                                    : noteSaveStatus === 'failed'
                                        ? (lang === 'zh' ? '笔记没存上' : 'Note not saved')
                                        : (lang === 'zh' ? '正在存…' : 'Saving…');
                            return (
                            <button
                                type="button"
                                data-testid="ask-save"
                                onClick={() => saveTurn(index)}
                                disabled={inNote}
                                title={inNote && noteSaveStatus === 'failed' ? (lang === 'zh' ? '已放进笔记，但笔记保存失败，看笔记上方的保存状态' : 'Put in the note, but the note did not save; see the note’s save status') : undefined}
                                className={button('secondary', 'sm')}
                            >
                                <SvgIcon name={inNote && noteSaveStatus === 'saved' ? 'check' : 'edit_note'} className="text-[14px]"/>
                                {label}
                            </button>
                            );
                        })()}
                    </div>
                ))}
                {pending && (
                    <p className="flex items-center gap-2 text-[13px] text-[#666] dark:text-white/60">
                        <SvgIcon name="sync" className="h-4 w-4 animate-spin"/>
                        {lang === 'zh' ? '正在回答…' : 'Answering…'}
                    </p>
                )}
            </div>
            {error && (
                <p data-testid="ask-error" className="mx-4 mb-2 rounded-[12px] border border-[#fda29b] bg-[#fef3f2] px-3 py-2 text-[13px] font-semibold text-[#b42318] dark:border-[#f04438]/40 dark:bg-[#f04438]/[0.12] dark:text-[#f97066]">
                    {error}
                </p>
            )}
            <div className="flex shrink-0 items-end gap-2 border-t border-[#e4e0e0] px-3 py-3 dark:border-white/[0.12]">
                <textarea
                    ref={inputRef}
                    data-testid="ask-input"
                    rows={2}
                    value={draft}
                    onChange={(event) => setDraft(event.target.value)}
                    onKeyDown={(event) => {
                        if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                            event.preventDefault();
                            send();
                        }
                    }}
                    placeholder={lang === 'zh' ? '这里讲的 X 是什么意思？（回车发送）' : 'What does X mean here? (Enter to send)'}
                    className="min-h-[40px] flex-1 resize-none rounded-[10px] border border-[#dedada] bg-[#ffffff] px-3 py-2 text-[14px] text-[#111111] outline-none focus:border-[#111111] dark:border-white/[0.14] dark:bg-white/[0.06] dark:text-white dark:focus:border-white/60"
                />
                <button type="button" data-testid="ask-send" onClick={send} disabled={!draft.trim() || pending} className={button('primary', 'lg')}>
                    {lang === 'zh' ? '问' : 'Ask'}
                </button>
            </div>
            {EDGES.map(([edge, place]) => (
                <div key={edge} aria-hidden="true" onPointerDown={(event) => startDrag(event, edge)} className={`absolute ${place}`}/>
            ))}
        </section>
    );
};

export default AskPanel;
