// Only the selected clip fetches a full note. Key this view by task id so a
// late answer, a seek or a reading position never carries to the next clip.
import {useEffect, useRef, useState} from 'react';
import {Link} from 'react-router-dom';
import {ArrowLeft, Check, ChevronLeft, ChevronRight} from 'lucide-react';
import {API_BASE, useApi} from '../app/shared.jsx';
import NoteEditor from '../components/NoteEditor.jsx';
import OutputFolderLine from '../components/OutputFolderLine.jsx';
import {button, iconButton, surfaceCard} from '../lib/ui.js';
import {openableLinkOf, taskIdForJob} from './agent-tasks-jobs.js';
import {titleOf} from './agent-tasks-learning.js';
import {playbackMediaChoice} from './editor-helpers.js';
import {useMediaSource} from './editor-media.js';
import {usePlaybackFollow} from './editor-playback.js';

const EMPTY = [];
function Clip({result, lang, job}) {
    const zh = lang === 'zh';
    const media = useMediaSource({result, lang});
    const {mediaUrl, mediaError, setMediaError, mediaObjectUrlRef} = media;
    const [notice, setNotice] = useState('');
    const segments = result.display_segments || result.raw_segments || EMPTY;
    const playback = usePlaybackFollow({
        result, activeTaskId: result.task_id, durSec: result.audio_duration_seconds,
        mediaUrl, setMediaError, mediaObjectUrlRef, segments, visibleTranscriptSegments: segments,
        noteReady: true, summaryMarkdownForEditor: result.summary_markdown, summaryResultKey: result.task_id,
        playingCutVersion: !!playbackMediaChoice(result)?.isCut, showToast: setNotice, lang,
    });
    const {mediaRef, noteFollow, updateMediaCurrentTime, restoreMediaPosition, mediaSeeked, setMediaPlaying} = playback;
    const link = openableLinkOf(job);
    const follow = {...noteFollow.editorProps, onSeek: (...args) => {
        noteFollow.editorProps.onSeek(...args);
        mediaRef.current?.play()?.catch((err) => setNotice(err.message));
    }};
    return (
        <div className="grid min-h-0 flex-1 grid-cols-[minmax(0,39%)_minmax(0,1fr)] gap-4 max-[699px]:grid-cols-1 max-[699px]:grid-rows-[36%_minmax(0,1fr)] max-[699px]:gap-2">
            <div className="flex min-h-0 min-w-0 flex-col gap-2">
                {mediaUrl ? <video ref={mediaRef} src={mediaUrl} controls playsInline
                    className="min-h-0 w-full flex-1 rounded-[16px] bg-black object-contain"
                    onLoadedMetadata={({currentTarget: m}) => restoreMediaPosition(m, m.duration)}
                    onTimeUpdate={({currentTarget: m}) => updateMediaCurrentTime(m.currentTime, {duration: m.duration})}
                    onSeeked={({currentTarget: m}) => mediaSeeked(m.currentTime, {duration: m.duration, force: true})}
                    onPlay={() => setMediaPlaying(true)} onEnded={() => setMediaPlaying(false)}
                    onError={() => setMediaError(zh ? '媒体无法播放，可在编辑器中检查文件。' : 'Media unavailable. Check the editor.')}
                    onPause={({currentTarget: m}) => {setMediaPlaying(false); updateMediaCurrentTime(m.currentTime, {duration: m.duration, force: true});}}/>
                    : <div className={`grid flex-1 place-items-center p-4 text-[13px] ${surfaceCard}`}>{mediaError || (media.mediaLoading ? (zh ? '正在加载…' : 'Loading…') : (zh ? '找不到可播放的文件' : 'Media unavailable'))}</div>}
                <div className="flex flex-wrap items-center gap-1">
                    {link && <a href={link} target="_blank" rel="noopener noreferrer" className={button('quiet', 'sm')}>{zh ? '打开原链接' : 'Original'}</a>}
                    <OutputFolderLine taskId={result.task_id} result={result} lang={lang} compact labelled/>
                    <Link to={`/editor?task=${encodeURIComponent(result.task_id)}`} className={button('quiet', 'sm')}>{zh ? '打开编辑器' : 'Editor'}</Link>
                </div>
                {(notice || (mediaUrl && mediaError)) && <p role="alert" className="text-[12px]">{notice || mediaError}</p>}
            </div>
            <div className={`relative flex min-h-0 flex-col overflow-hidden ${surfaceCard}`}>
                {mediaUrl && segments.length > 0 && <p className="border-b border-[#efeeee] px-5 py-2 text-[12px] text-[#676970] dark:border-white/10 dark:text-white/65">{zh ? '选中笔记里的文字，点「看原话」回放对应片段' : 'Select text and choose “Find the words” to replay it.'}</p>}
                <NoteEditor readOnly lang={lang} markdown={result.summary_markdown} taskId={result.task_id} apiBase={API_BASE} follow={follow}/>
                {noteFollow.available && !noteFollow.following && <button type="button" className={`${button('primary', 'sm')} absolute bottom-3 right-4`} onClick={noteFollow.resume}>{zh ? '跟随播放' : 'Follow playback'}</button>}
            </div>
        </div>
    );
}

export default function ShortReader({job, lang, previous, next, onSelect, onMark, busy, error, count}) {
    const zh = lang === 'zh';
    const id = taskIdForJob(job);
    const {getJob} = useApi();
    const fetchJob = useRef(getJob);
    const [full, setFull] = useState(null);
    const [failure, setFailure] = useState('');
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        let stale = false;
        setFailure('');
        fetchJob.current(id).then((answer) => {
            if (stale) return;
            if (!answer?.result?.summary_markdown || (answer.task_id && answer.task_id !== id)) throw new Error(zh ? '没有读到完整笔记' : 'No note');
            setFull({...answer.result, task_id: id});
        }).catch((err) => { if (!stale) setFailure(err.message); });
        return () => { stale = true; };
    }, [id, attempt, zh]);
    return (
        <section className="flex h-[calc(100dvh-40px)] min-h-[440px] flex-col gap-3">
            <div className="flex shrink-0 flex-wrap items-center gap-2">
                <button type="button" disabled={busy} onClick={() => onSelect('')} className={button('quiet', 'sm')}><ArrowLeft className="size-4"/>{zh ? '待学列表' : 'Queue'} {count}</button>
                <h1 className="min-w-0 flex-1 truncate text-[16px] font-bold max-[599px]:order-last max-[599px]:basis-full" title={titleOf(job, lang)}>{titleOf(job, lang)}</h1>
                <button type="button" aria-label={zh ? '上一篇' : 'Previous'} disabled={busy || !previous} className={iconButton()} onClick={() => onSelect(previous)}><ChevronLeft className="size-4"/></button>
                <button type="button" aria-label={zh ? '下一篇' : 'Next'} disabled={busy || !next} className={iconButton()} onClick={() => onSelect(next)}><ChevronRight className="size-4"/></button>
            </div>
            {full ? <Clip result={full} job={job} lang={lang}/> : <div className="grid flex-1 place-items-center">
                {failure ? <div>{failure} <button type="button" className={button()} onClick={() => setAttempt(attempt + 1)}>{zh ? '重试' : 'Retry'}</button></div> : (zh ? '正在读笔记…' : 'Loading…')}
            </div>}
            <div className="flex flex-wrap items-center justify-end gap-2">
                {error && <span role="alert" className="text-[13px] text-red-600">{error}</span>}
                <button type="button" disabled={busy} className={button('quiet')} onClick={() => onMark('skip')}>{zh ? '跳过' : 'Skip'}</button>
                <button type="button" disabled={busy || !full} className={button('primary')} onClick={() => onMark('done')}><Check className="size-4"/>{next || previous ? (zh ? '学完，下一篇' : 'Finish and next') : (zh ? '学完了' : 'Finish')}</button>
            </div>
        </section>
    );
}
