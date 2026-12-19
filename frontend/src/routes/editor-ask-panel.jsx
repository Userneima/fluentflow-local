// 边看边问 on the editor page: a button in the window's bottom-right corner
// opens a floating box over the page, moved by its title bar and resized from
// any edge or corner; where it was and how big stay for the next visit. A
// question takes the time the video is at, and a passage selected in the note
// or the transcript when asked from 「问这段」 (`askRequest`). The answer is
// shown as it is written and can be stopped; its times play the video when
// they are where something was said. Answered questions are kept with the
// recording and shown again when it is opened. 「存进笔记」 puts a question and
// answer into the note as a question box after the paragraph asked about or
// in the section playing (lib/noteQuestion.js); the note saves as after any
// edit. With no model on this machine a question waits for the user's own
// agent (answer_recording_questions); the box offers the words to hand it and
// picks the answer up every few seconds. The service side is
// backend/core/note_question.py.
import {useCallback, useEffect, useRef, useState} from 'react';
import SvgIcon from '../components/SvgIcon.jsx';
import {useApi} from '../app/shared.jsx';
import {fmtTime} from '../lib/format.js';
import {answerBlocks, questionCallout, withQuestion} from '../lib/noteQuestion.js';
import {askAgentPrompt} from '../lib/noteKeyOnboarding.js';
import {button, floatingLayer, iconButton, linkButton, timestampButton} from '../lib/ui.js';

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

const OUTSIDE = '视频外补充';
// How often a box with a question waiting for the agent looks for its answer.
const AGENT_POLL_MS = 3000;

// The kept turns, then what only this page has: stopped answers, and turns
// kept after the list was read. A turn the list has is taken from it
// (answered or not), keeping where in the note its passage was selected. The
// same list again leaves the turns as they are, so the box does not scroll.
const merged = (kept, current) => {
    const ids = new Set(kept.map((turn) => turn.id));
    const newest = Math.max(-Infinity, ...kept.map((turn) => turn.id));
    const mine = new Map(current.filter((turn) => turn.id).map((turn) => [turn.id, turn]));
    const next = [
        ...kept.map((turn) => (mine.get(turn.id)?.passageAt != null ? {...turn, passageAt: mine.get(turn.id).passageAt} : turn)),
        ...current.filter((turn) => !turn.id || (!ids.has(turn.id) && turn.id > newest)),
    ];
    return JSON.stringify(next) === JSON.stringify(current) ? current : next;
};

// What the answer is doing before its words come (the service's status).
const statusWords = (status, lang) => {
    const zh = lang === 'zh';
    if (status === 'searching_web') return zh ? '正在联网搜索…' : 'Searching the web…';
    if (status === 'reading_page') return zh ? '正在读网页…' : 'Reading a web page…';
    return zh ? '正在回答…' : 'Answering…';
};

const Answer = ({text, onSeek, canPlay, lang}) => {
    let outside = false;
    return (
        <div className="space-y-1.5 text-[14px] leading-relaxed text-[#111111] dark:text-white/[0.92]">
            {answerBlocks(text).map((block, index) => {
                // What the recording does not say, set apart from what it does.
                if (!block.item && String(block.parts[0]?.text || block.parts[0]?.bold || '').startsWith(OUTSIDE)) outside = true;
                const apart = outside ? 'rounded-[8px] bg-[#f2f1f1] px-2 py-1 text-[#444] dark:bg-white/[0.06] dark:text-white/75' : '';
                return (
                    <p key={index} className={`${block.item ? 'relative pl-4' : ''} ${apart}`}>
                        {block.item && <span aria-hidden="true" className="absolute left-1 text-[#8a8a8a]">•</span>}
                        {block.parts.map((part, at) => (
                            part.seconds !== undefined ? (
                                canPlay(part.seconds) ? (
                                    <button
                                        key={at}
                                        type="button"
                                        onClick={() => onSeek(part.seconds)}
                                        title={lang === 'zh' ? '播放这里' : 'Play from here'}
                                        className={`mx-0.5 ${timestampButton(false)}`}
                                    >
                                        {part.label}
                                    </button>
                                ) : (
                                    <span key={at} title={lang === 'zh' ? '录像里这个时间没有对应的话，没法播放' : 'Nothing was said at this time'} className="mx-0.5 text-[#8a8a8a] line-through">{part.label}</span>
                                )
                            ) : part.href !== undefined ? (
                                <a key={at} href={part.href} target="_blank" rel="noopener noreferrer" className={linkButton('blue')}>{part.label}</a>
                            ) : part.bold !== undefined ? <strong key={at}>{part.bold}</strong> : <span key={at}>{part.text}</span>
                        ))}
                    </p>
                );
            })}
        </div>
    );
};

const Passage = ({text, onRemove, lang}) => (
    <div className="flex items-start gap-2 rounded-[10px] border-l-2 border-[#8a8a8a] bg-[#f7f6f6] px-2.5 py-1.5 text-[13px] text-[#444] dark:bg-white/[0.05] dark:text-white/70">
        <span className="line-clamp-3 flex-1 whitespace-pre-wrap">{text}</span>
        {onRemove && (
            <button type="button" data-testid="ask-passage-remove" onClick={onRemove} aria-label={lang === 'zh' ? '不问这段' : 'Remove'} className={iconButton('quiet', 'sm')}>
                <SvgIcon name="close" className="text-xs"/>
            </button>
        )}
    </div>
);

const AskPanel = ({lang, runtimeConfig, taskId, canAsk, clock, seek, canPlay, noteMarkdown, noteRows, canSaveToNote, saveNote, noteSaveStatus, askRequest}) => {
    const {askAboutRecording, listAskTurns, forgetAskTurns} = useApi();
    const [open, setOpen] = useState(false);
    const [geometry, setGeometry] = useState(readGeometry);
    const [turns, setTurns] = useState([]);
    const [draft, setDraft] = useState('');
    // The passage asked about, and where it was in the note when selected there.
    const [passage, setPassage] = useState('');
    const [passageAt, setPassageAt] = useState(null);
    const passageRef = useRef('');
    passageRef.current = passage;
    // The question being answered: its words grow as they arrive.
    const [answering, setAnswering] = useState(null);
    const [error, setError] = useState('');
    const [savedKeys, setSavedKeys] = useState(() => new Set());
    const [confirmClear, setConfirmClear] = useState(false);
    // Who answers here: subscription, key, or agent (the user's own).
    const [answeredBy, setAnsweredBy] = useState('');
    const [copied, setCopied] = useState(false);
    const listRef = useRef(null);
    const inputRef = useRef(null);
    const geometryRef = useRef(geometry);
    geometryRef.current = geometry;
    const taskRef = useRef(taskId);
    taskRef.current = taskId;
    const abortRef = useRef(null);
    const loadedRef = useRef('');
    // Bumped by 清空: a list read before it is not shown.
    const clearedRef = useRef(0);

    // A new recording: the answer on its way for the old one is stopped, and
    // its own questions are read when the box opens.
    useEffect(() => {
        abortRef.current?.abort();
        abortRef.current = null;
        loadedRef.current = '';
        setTurns([]); setError(''); setDraft(''); setPassage(''); setPassageAt(null); setAnswering(null); setSavedKeys(new Set());
    }, [taskId]);

    useEffect(() => {
        if (!open || !taskId || loadedRef.current === taskId) return;
        loadedRef.current = taskId;
        const asked = taskId;
        listAskTurns(taskId)
            // Merged by id: an answer finished while the list was on its way
            // stays, whether or not the list already had it.
            .then(({turns: kept, answeredBy: by}) => {
                if (taskRef.current !== asked) return;
                setTurns((current) => merged(kept, current));
                setAnsweredBy(by);
            })
            .catch(() => { /* the box still works; earlier questions just are not shown */ });
    }, [open, taskId, listAskTurns]);

    // A question waiting for the agent: its answer is picked up when saved.
    const waiting = turns.some((turn) => turn.pending);
    useEffect(() => {
        if (!open || !taskId || !waiting) return undefined;
        const asked = taskId;
        const timer = window.setInterval(() => {
            const cleared = clearedRef.current;
            listAskTurns(asked)
                .then(({turns: kept}) => {
                    if (taskRef.current === asked && clearedRef.current === cleared) setTurns((current) => merged(kept, current));
                })
                .catch(() => { /* tried again on the next tick */ });
        }, AGENT_POLL_MS);
        return () => window.clearInterval(timer);
    }, [open, taskId, waiting, listAskTurns]);

    const copyForAgent = async () => {
        try {
            await navigator.clipboard.writeText(askAgentPrompt(runtimeConfig || {}));
            setCopied(true);
            window.setTimeout(() => setCopied(false), 2000);
        } catch (_) {
            setError(lang === 'zh' ? '没能复制，换个浏览器窗口再试。' : 'Could not copy. Try again.');
        }
    };

    // 「问这段」 from the note or the transcript.
    useEffect(() => {
        if (!askRequest?.text) return;
        setOpen(true);
        setPassage(askRequest.text);
        setPassageAt(Number.isFinite(askRequest.at) ? askRequest.at : null);
        window.setTimeout(() => inputRef.current?.focus(), 0);
    }, [askRequest]);

    useEffect(() => () => abortRef.current?.abort(), []);

    useEffect(() => {
        const onResize = () => setGeometry((current) => clampGeometry(current));
        window.addEventListener('resize', onResize);
        return () => window.removeEventListener('resize', onResize);
    }, []);

    useEffect(() => {
        if (open) inputRef.current?.focus();
    }, [open]);

    // Follow a streaming answer only while the reader is at the bottom: once
    // they scroll up to read, the answer keeps growing below and lands in the
    // list without pulling it away from them (owner, 2026-12-17). Sending a
    // question brings the list back to the bottom.
    // While they are up there, a button at the foot of the list says there is
    // more below and takes them back (owner, 2026-12-17).
    const followRef = useRef(true);
    const wasAnsweringRef = useRef(false);
    const [behind, setBehind] = useState(false);
    const onListScroll = useCallback(() => {
        const list = listRef.current;
        if (!list) return;
        followRef.current = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
        setBehind(!followRef.current);
    }, []);
    const backToBottom = () => {
        const list = listRef.current;
        followRef.current = true;
        setBehind(false);
        if (list) list.scrollTop = list.scrollHeight;
    };
    useEffect(() => {
        // Kept up while the box is closed too, so a question asked after an
        // answer ended unseen still counts as a new one.
        if (answering && !wasAnsweringRef.current) followRef.current = true;
        wasAnsweringRef.current = Boolean(answering);
        const list = listRef.current;
        if (!list) return;
        if (followRef.current) {
            list.scrollTop = list.scrollHeight;
            setBehind(false);
        }
    }, [turns, answering]);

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
        if (!question || answering || !taskId) return;
        const now = clock?.();
        const at = Number.isFinite(now) ? now : null;
        const asked = {question, at, passage, passageAt, answer: ''};
        const controller = new AbortController();
        abortRef.current = controller;
        setAnswering(asked);
        setError('');
        setDraft('');
        setPassage('');
        setPassageAt(null);
        const askedFor = taskId;
        let written = '';
        try {
            const turn = await askAboutRecording(taskId, {question, at, passage, passageAt}, {
                signal: controller.signal,
                onText: (piece) => {
                    written += piece;
                    if (taskRef.current === askedFor) setAnswering({...asked, answer: written});
                },
                onStatus: (words) => {
                    if (taskRef.current === askedFor) setAnswering({...asked, answer: written, status: words});
                },
            });
            if (taskRef.current !== askedFor) return;
            setTurns((previous) => [...previous, turn ? {...turn, passageAt: asked.passageAt} : {...asked, answer: written, stopped: true}]);
        } catch (err) {
            if (taskRef.current !== askedFor) return;
            if (controller.signal.aborted) {
                // Stopped by the reader: what was written stays on the page, not kept.
                if (written) setTurns((previous) => [...previous, {...asked, answer: written, stopped: true}]);
            } else {
                // Given back only when nothing new was typed meanwhile.
                setDraft((current) => (current.trim() ? current : question));
                if (!passageRef.current) { setPassage(asked.passage); setPassageAt(asked.passageAt); }
                setError(err?.message || (lang === 'zh' ? '没有问成，再试一次。' : 'The question did not go through. Try again.'));
            }
        } finally {
            if (taskRef.current === askedFor) setAnswering(null);
            if (abortRef.current === controller) abortRef.current = null;
        }
    };

    const stopAnswer = () => abortRef.current?.abort();

    const clearTurns = async () => {
        if (!confirmClear) {
            setConfirmClear(true);
            window.setTimeout(() => setConfirmClear(false), 3000);
            return;
        }
        setConfirmClear(false);
        try {
            clearedRef.current += 1;
            await forgetAskTurns(taskId);
            clearedRef.current += 1;
            setTurns([]);
            setSavedKeys(new Set());
        } catch (err) {
            setError(err?.message || (lang === 'zh' ? '没有清空，再试一次。' : 'Not cleared. Try again.'));
        }
    };

    const turnKey = (turn, index) => turn.id ?? `page-${index}`;

    const saveTurn = (turn, index) => {
        saveNote(withQuestion(noteMarkdown, {rows: noteRows, at: turn.at ?? undefined, question: turn.question, answer: turn.answer, passage: turn.passage, passageAt: turn.passageAt}));
        setSavedKeys((previous) => new Set(previous).add(turnKey(turn, index)));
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

    const saveButton = (turn, index) => {
        // Put in only while the note still holds it (a save refused for a
        // newer note reloads that one, and it can be put in again); called
        // saved only once the note's own save says so.
        const inNote = savedKeys.has(turnKey(turn, index)) && String(noteMarkdown || '').includes(questionCallout({question: turn.question, at: turn.at ?? undefined, answer: turn.answer}).split('\n')[0]);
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
                onClick={() => saveTurn(turn, index)}
                disabled={inNote}
                title={inNote && noteSaveStatus === 'failed' ? (lang === 'zh' ? '已放进笔记，但笔记保存失败，看笔记上方的保存状态' : 'Put in the note, but the note did not save; see the note’s save status') : undefined}
                className={button('secondary', 'sm')}
            >
                <SvgIcon name={inNote && noteSaveStatus === 'saved' ? 'check' : 'edit_note'} className="text-[14px]"/>
                {label}
            </button>
        );
    };

    const renderTurn = (turn, index, live = false) => (
        <div key={live ? 'answering' : turnKey(turn, index)} data-testid={live ? 'ask-answering' : 'ask-turn'} className="space-y-2">
            <div className="space-y-1.5 rounded-[12px] bg-[#f2f1f1] px-3 py-2 text-[14px] font-semibold dark:bg-white/[0.07]">
                {turn.passage && <Passage text={turn.passage} lang={lang}/>}
                <div>
                    {turn.at !== null && turn.at !== undefined && (
                        <button type="button" onClick={() => seek(turn.at)} className={`mr-2 ${timestampButton(false)}`}>
                            {fmtTime(turn.at)}
                        </button>
                    )}
                    {turn.question}
                </div>
            </div>
            {turn.pending && (
                <div data-testid="ask-waiting" className="space-y-2 text-[13px] leading-relaxed text-[#666] dark:text-white/60">
                    <p className="flex items-center gap-2">
                        <SvgIcon name="sync" className="h-4 w-4 animate-spin"/>
                        {lang === 'zh' ? '等你的 agent 回答。把下面这句话交给它，它用自己的订阅回答，答完会出现在这里。' : 'Waiting for your agent. Hand it the words below; its answer appears here.'}
                    </p>
                    <button type="button" data-testid="ask-copy-agent" onClick={copyForAgent} className={button('secondary', 'sm')}>
                        {copied && <SvgIcon name="check" className="text-[14px]"/>}
                        {copied ? (lang === 'zh' ? '已复制' : 'Copied') : (lang === 'zh' ? '复制给 agent' : 'Copy for your agent')}
                    </button>
                </div>
            )}
            {turn.answer && <Answer text={turn.answer} onSeek={seek} canPlay={canPlay} lang={lang}/>}
            {live && (turn.status || !turn.answer) && (
                <p data-testid="ask-status" className="flex items-center gap-2 text-[13px] text-[#666] dark:text-white/60">
                    <SvgIcon name="sync" className="h-4 w-4 animate-spin"/>
                    {statusWords(turn.status, lang)}
                </p>
            )}
            {turn.stopped && (
                <p className="text-[12px] text-[#8a8a8a]">{lang === 'zh' ? '已停止，这条没有保存，离开这一页就没了。' : 'Stopped; not kept after you leave this page.'}</p>
            )}
            {!live && !turn.stopped && !turn.pending && canSaveToNote && saveButton(turn, index)}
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
                {turns.some((turn) => turn.id) && (
                    <button
                        type="button"
                        data-testid="ask-clear"
                        onClick={clearTurns}
                        disabled={!!answering}
                        title={lang === 'zh' ? '删掉这条录像问过的所有问题（已存进笔记的不受影响）' : 'Delete every question asked about this recording (what is in the note stays)'}
                        className={button(confirmClear ? 'danger' : 'quiet', 'sm')}
                    >
                        {confirmClear ? (lang === 'zh' ? '再点一次清空' : 'Click again to clear') : (lang === 'zh' ? '清空' : 'Clear')}
                    </button>
                )}
                <button
                    type="button"
                    data-testid="ask-close"
                    onClick={() => setOpen(false)}
                    aria-label={lang === 'zh' ? '收起' : 'Close'}
                    title={lang === 'zh' ? '收起（问过的会保存，下次打开还在）' : 'Close (questions are kept)'}
                    className={iconButton('quiet', 'sm')}
                >
                    <SvgIcon name="close" className="text-sm"/>
                </button>
            </header>
            <div className="relative min-h-0 flex-1">
            <div ref={listRef} data-testid="ask-list" onScroll={onListScroll} className="h-full space-y-4 overflow-y-auto px-4 py-3">
                {!turns.length && !answering && (
                    <p className="text-[13px] leading-relaxed text-[#666] dark:text-white/60">
                        {lang === 'zh'
                            ? `问的时候会带上视频现在播到的位置，${answeredBy === 'agent' ? '由你自己的 agent 用它的订阅' : ''}按这条视频的原话回答。也可以在笔记或转录里选中一段，点「问这段」。`
                            : `Each question takes the point the video is at, and is answered${answeredBy === 'agent' ? ' by your own agent' : ''} from what this recording says. You can also select a passage in the note or transcript and click Ask about this.`}
                    </p>
                )}
                {turns.map((turn, index) => renderTurn(turn, index))}
                {answering && renderTurn(answering, -1, true)}
            </div>
            {behind && (
                <div className="pointer-events-none absolute inset-x-0 bottom-3 flex justify-center">
                    <button type="button" data-testid="ask-to-bottom" onClick={backToBottom} className={`pointer-events-auto ${button('secondary', 'sm')}`}>
                        {answering ? (lang === 'zh' ? '↓ 下面在继续写' : '↓ Still writing below') : (lang === 'zh' ? '↓ 回到底部' : '↓ Back to the bottom')}
                    </button>
                </div>
            )}
            </div>
            {error && (
                <p data-testid="ask-error" className="mx-4 mb-2 rounded-[12px] border border-[#fda29b] bg-[#fef3f2] px-3 py-2 text-[13px] font-semibold text-[#b42318] dark:border-[#f04438]/40 dark:bg-[#f04438]/[0.12] dark:text-[#f97066]">
                    {error}
                </p>
            )}
            <div className="shrink-0 space-y-2 border-t border-[#e4e0e0] px-3 py-3 dark:border-white/[0.12]">
                {passage && <Passage text={passage} onRemove={() => { setPassage(''); setPassageAt(null); }} lang={lang}/>}
                <div className="flex items-end gap-2">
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
                        placeholder={passage
                            ? (lang === 'zh' ? '关于这段想问什么？（回车发送）' : 'What about this passage? (Enter to send)')
                            : (lang === 'zh' ? '这里讲的 X 是什么意思？（回车发送）' : 'What does X mean here? (Enter to send)')}
                        className="min-h-[40px] flex-1 resize-none rounded-[10px] border border-[#dedada] bg-[#ffffff] px-3 py-2 text-[14px] text-[#111111] outline-none focus:border-[#111111] dark:border-white/[0.14] dark:bg-white/[0.06] dark:text-white dark:focus:border-white/60"
                    />
                    {answering ? (
                        <button type="button" data-testid="ask-stop" onClick={stopAnswer} className={button('secondary', 'lg')}>
                            {lang === 'zh' ? '停止' : 'Stop'}
                        </button>
                    ) : (
                        <button type="button" data-testid="ask-send" onClick={send} disabled={!draft.trim()} className={button('primary', 'lg')}>
                            {lang === 'zh' ? '问' : 'Ask'}
                        </button>
                    )}
                </div>
            </div>
            {EDGES.map(([edge, place]) => (
                <div key={edge} aria-hidden="true" onPointerDown={(event) => startDrag(event, edge)} className={`absolute ${place}`}/>
            ))}
        </section>
    );
};

export default AskPanel;
