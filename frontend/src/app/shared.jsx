import {useState,createContext,useContext,useMemo} from 'react';
import { localExecutionHeaders } from '../lib/localExecution.js';
import {
    isLocalLarkExportRoute,
    normalizeLarkExportRoute,
    sanitizeSettings,
} from '../lib/settingsModel.js';
import { _dl } from '../lib/download.js';
import { API_BASE, getAccessToken, getClientId, apiFetch, apiError } from './apiConfig.js';

export { API_BASE, ACCESS_TOKEN_KEY, CLIENT_ID_KEY, LOCAL_SINGLE_USER_CLIENT_ID, getAccessToken, rememberAccessTokenCookie, setAccessToken, createClientId, rememberClientIdCookie, getClientId, apiFetch, apiErrorMessage } from './apiConfig.js';
export { shouldUseLocalSingleUserClientId } from '../lib/localExecution.js';

// A task's media saved by the browser straight from the service's address
// (``kind`` is an artifact kind, or 'source' for the recording). One byte is
// asked for first so a missing file is reported here. Reading it into a Blob
// first held a recording of several gigabytes in the tab before saving.
const downloadJobMedia = async (taskId, kind, filename) => {
    const id = encodeURIComponent(taskId);
    const url = kind === 'source'
        ? `${API_BASE}/jobs/${id}/source`
        : `${API_BASE}/jobs/${id}/artifacts/${encodeURIComponent(kind)}`;
    const probe = await apiFetch(url, {headers: {Range: 'bytes=0-0'}});
    if(!probe.ok) throw new Error(kind === 'source' ? 'Source file not found' : 'Artifact not found');
    try { await probe.body?.cancel?.(); } catch (_) { /* nothing left to read */ }
    const link = document.createElement('a');
    link.href = url;
    link.download = filename || kind;
    document.body.appendChild(link);
    link.click();
    link.remove();
};

export { fileNameStem, stripGeneratedFilenamePrefix, displayTitleForUser } from '../lib/format.js';
export {
    normalizeSourceMode,
    SENSITIVE_SETTING_KEYS,
    LEGACY_REMOVED_SETTING_KEYS,
    SUPPORTED_FRONTEND_NOTE_MODES,
    NOTE_MODE_OPTIONS,
    LARK_EXPORT_ROUTE_OPENAPI,
    LARK_EXPORT_ROUTE_LOCAL_CLI,
    LARK_EXPORT_ROUTE_AUTO,
    normalizeLarkExportRoute,
    larkExportRouteFromSettings,
    isLocalLarkExportRoute,
    normalizeAiModel,
    sanitizeSettings,
    sensitivePatchFromSettings,
    noteModeLabel,
    DEFAULT_STT_MODEL,
    normalizeSttModel,
} from '../lib/settingsModel.js';
export {
    normalizeSttProvider,
    defaultRuntimeConfig,
    normalizeRuntimeConfig,
    effectiveSttProvider,
    submittedSttProvider,
} from '../lib/sttPolicy.js';
export const createTaskId = () => (
    window.crypto?.randomUUID?.() ||
    `task_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`
);
// localExecutionHeaders now has a single source of truth in
// ../lib/localExecution.js (imported at the top). Re-exported here so existing
// importers of shared.jsx keep working, without a second copy to drift.
export { localExecutionHeaders };
export const isLocalHistoryResult = (result={}) => (
    !!result?.imported_from_local_history ||
    result?.source === 'imported_local_history' ||
    result?.source === 'browser_local_history' ||
    String(result?.task_id || '').startsWith('imported_')
);
/* ═══════════════ i18n ═══════════════ */
export const msgs = {
  en:{
    'confirm.cancel':'Cancel','confirm.deleteRecordTitle':'Delete this processing record?','confirm.deleteRecordDesc':'This deletes the record and what the app keeps for it: the transcript, the note, an uploaded or downloaded video, and a cut file kept in the app. It cannot be undone.\nThe original recording on your computer, the files in the task\'s folder (Open folder), and documents already sent to Lark stay as they are.','confirm.deleteRecordAction':'Delete record',
    'confirm.cancelTaskTitle':'Cancel this task?','confirm.cancelTaskDesc':'The task stops and no complete result is made. The record stays in Processing records, marked cancelled.','confirm.cancelUploadOrTaskDesc':'The upload or processing stops and no complete result is made. If it was already queued, the record stays in Processing records, marked cancelled.','confirm.cancelTaskAction':'Cancel task','confirm.keepTask':'Keep going',
    'confirm.cancelUploadTitle':'Cancel the upload?','confirm.cancelUploadDesc':'Files not uploaded yet will not be queued. Files already queued can be cancelled one by one below.','confirm.cancelUploadAction':'Cancel upload','confirm.keepUpload':'Keep uploading',
    'confirm.batchFilesTitle':'Process {count} files?','confirm.batchFolderTitle':'Process {count} recordings in this folder?','confirm.batchAction':'Start processing',
    'confirm.removeKeyTitle':'Remove the saved {label}?','confirm.removeKeyDesc':'You will need to enter it again to use it.','confirm.removeKeyAction':'Remove',
    'nav.subtitle':'Local video notes','nav.processing':'Processing records','nav.editor':'Editor','nav.settings':'Settings',
    'status.ready':'System ready','status.idle':'Awaiting task','status.queued':'Queued','status.resolving':'Resolving link…','status.downloading':'Downloading video…','status.saving':'Saving video…','status.upload':'Uploading…','status.prepare_media':'Removing breath gaps (takes minutes)…','status.render_video':'Finishing the cut video…','status.audio':'Extracting audio…','status.stt':'Transcribing…','status.subtitle_correction':'Checking names against the on-screen subtitles…','status.glossary_correction':'Correcting misheard names and terms…','status.translation':'Translating subtitles…','status.transcript_ready':'Transcript ready','status.summary':'Writing the note…','status.export':'Exporting to Lark…','status.done':'Done','status.failed':'Failed',
    'dash.linkEmpty':'Paste a share text or video link first.','dash.done':'Processing complete','dash.viewEditor':'View in Editor','dash.recent':'Recent Activity','dash.viewAll':'View All','dash.fileError':'Unsupported format. Please select a video or audio file.','dash.subtitleFileError':'Unsupported transcript file. Please select SRT, VTT, TXT, or MD.','dash.noActivity':'No activity yet. Completed jobs will appear here.','dash.justNow':'just now','dash.mAgo':'m ago','dash.hAgo':'h ago','dash.dAgo':'d ago',
    'dash.cancel':'Cancel','dash.fileSize':'File Size','dash.waitingSegment':'Waiting for first transcript segment','dash.progressUnknown':'Working','dash.sttStarting':'Starting transcription engine','dash.sttDownloadingModel':'Downloading the transcription model (first use only; it carries on when done)','dash.sttLoadingModel':'Loading local model','dash.sttChunking':'Preparing progress tracking','dash.sttPreparingAudio':'Preparing audio features','dash.sttWaitingFirst':'Waiting for the first transcript segment','dash.sttChunks':'Transcribing audio','dash.sttSegments':'Receiving transcript segments',
    'edit.title':'Editor','edit.noResult':'No result selected','edit.noResultDesc':'Choose a completed record, then review and edit its transcript and note here.','edit.chooseRecord':'Choose record','edit.summarySkipped':'No note was written this time, as requested. Click Write the note when you want one.','edit.summaryNoKey':'No model key is filled in yet, so this time there is a transcript and no note. Add a key in Settings and click Write the note, or hand the line below to your agent.','edit.summaryFailed':'The transcript is saved, but the note was not written. Click Write the note to try again.','edit.regenerateConfirmTitle':'Write the note','edit.regenerateConfirmDesc':'FluentFlow writes the note from the current transcript. The audio is not transcribed again.','edit.regenerateConfirmAction':'Start writing','edit.retranscribeDone':'Retranscription complete','edit.retranscribeConfirmTitle':'Retranscribe this audio?','edit.retranscribeConfirmDesc':'FluentFlow transcribes the recording again as a new result in the records; this one stays as it is.','edit.retranscribeUnavailableTitle':'Source file is not available','edit.retranscribeUnavailableDesc':'Browsers cannot reopen a local file from history without your permission. Choose the original audio/video file to retranscribe it with current settings.','edit.retranscribeConfirmAction':'Start retranscription','edit.retranscribeChooseAction':'Choose original file','edit.cancel':'Cancel','edit.regenDone':'The note is written','edit.transcriptSaving':'Saving…','edit.transcriptSaveFailed':'Save failed','edit.editRecords':'Edit records','edit.editRecordsTitle':'Transcript edit records','edit.editRecordsDesc':'Each record keeps the changed sentence and nearby context. These records are saved locally with the edited transcript.','edit.editRecordsEmpty':'No changed segment has been recorded yet.','edit.before':'Before','edit.after':'After','edit.previousSentence':'Previous sentence','edit.nextSentence':'Next sentence','edit.followPlayback':'Transcript follows','edit.backToPlayback':'Back to playback','edit.audioUnavailable':'Choose the original audio/video to listen while editing.','edit.chooseAudio':'Choose source audio','edit.sourceLoading':'Loading source audio…','edit.playbackAudioFailed':'The audio for playback could not be made. The transcript and note are not affected; choose the original audio/video to listen while editing.','edit.mediaOpenFailed':'The audio could not be opened. Choose the original audio/video to listen while editing.','edit.cutFileMissing':'The cut file cannot be read. The transcript\'s times follow it, so the original recording would not line up. To listen, choose the cut file if you still have it.',
    'noteProgress.frames':'Taking the pictures out of the recording','noteProgress.reading':'Reading the transcript for its points: {done} of {total} stretches','noteProgress.planning':'Points found; choosing the chapters','noteProgress.chapters':'Writing the chapters: {done} of {total} done','noteProgress.draft':'Writing the note: {chars} so far','noteProgress.draftWaiting':'Writing the note; waiting for the model\'s first words','noteProgress.codexOne':'Codex is writing the note from the transcript and the pictures','noteProgress.claudeOne':'Claude is writing the note from the transcript and the pictures','noteProgress.part':'Writing part {index} of {total}','noteProgress.partsDone':'{done} of {total} parts written','noteProgress.unifying':'All chapters written; making the whole note read as one','noteProgress.checking':'Checking the note against the transcript for anything left out','noteProgress.checkingPart':'Checking part {index} of {total} for anything left out','noteProgress.revising':'Writing what the check found missing back into the note','noteProgress.finishing':'Written; saving the note','noteProgress.elapsed':'{time} so far','noteProgress.remaining':'about {time} to go at this pace','noteProgress.draftTitle':'Written so far','noteProgress.draftHint':'A draft: the finished note replaces it.','noteProgress.shortFrames':'pictures','noteProgress.shortReading':'points {done}/{total}','noteProgress.shortPlanning':'chapters','noteProgress.shortChapters':'chapters {done}/{total}','noteProgress.shortPart':'part {index}/{total}','noteProgress.shortDraft':'{chars}','noteProgress.shortUnifying':'one voice','noteProgress.shortChecking':'checking','noteProgress.shortRevising':'filling gaps','noteProgress.shortFinishing':'saving',
    'set.title':'Settings','set.autoExport':'Auto-export to Lark after processing','set.larkExportRoute':'Lark export route','set.larkRouteOpenapi':'Feishu app export','set.larkRouteOpenapiHint':'Exports with a Feishu app you created on the open platform. Enter its App ID and App Secret under Accounts and keys.','set.larkRouteLocalCli':'Local identity export','set.larkRouteLocalCliHint':'Uses the Feishu command-line tool lark-cli already signed in on this computer, and writes to My Library as you. No app needed.','set.larkRouteAuto':'Automatic','set.larkRouteAutoHint':'If lark-cli is installed and signed in on this computer, writes to My Library as you; otherwise uses your Feishu app.','set.larkFolder':'Feishu folder (app export)','set.larkFolderHint':'Paste a Feishu folder link. Without one, app exports land in the app\'s own space, which you may not be able to open. Share the folder with your app (can edit) first.','set.larkFolderPh':'https://….feishu.cn/drive/folder/…','set.provider':'Provider','set.aiModel':'AI Model','set.dashscopeKey':'Qwen (Alibaba Cloud Bailian) API Key',
  },
  zh:{
    'confirm.cancel':'取消','confirm.deleteRecordTitle':'删除这条处理记录？','confirm.deleteRecordDesc':'会删掉这条记录，和应用里替它存的东西：转录稿、笔记、上传或下载来的视频、留在应用里的剪后文件。删了找不回来。\n你电脑上的原片、点「打开文件夹」看到的文件、已经发到飞书的文档，都不会动。','confirm.deleteRecordAction':'删除记录',
    'confirm.cancelTaskTitle':'取消这个任务？','confirm.cancelTaskDesc':'任务会停下，这次不会生成完整结果。记录会留在处理记录里，标为已取消。','confirm.cancelUploadOrTaskDesc':'上传或处理会停下，这次不会生成完整结果。已经进了队列的，记录会留在处理记录里，标为已取消。','confirm.cancelTaskAction':'取消任务','confirm.keepTask':'继续处理',
    'confirm.cancelUploadTitle':'取消上传？','confirm.cancelUploadDesc':'还没传完的文件不会进处理队列；已经进了队列的，可以在下面单独取消。','confirm.cancelUploadAction':'取消上传','confirm.keepUpload':'继续上传',
    'confirm.batchFilesTitle':'处理这 {count} 个文件？','confirm.batchFolderTitle':'处理这个文件夹里的 {count} 个录像？','confirm.batchAction':'开始处理',
    'confirm.removeKeyTitle':'移除已保存的{label}？','confirm.removeKeyDesc':'移除后要重新填才能用。','confirm.removeKeyAction':'移除',
    'nav.subtitle':'视频转笔记，在本机处理','nav.processing':'处理记录','nav.editor':'编辑器','nav.settings':'设置',
    'status.ready':'系统就绪','status.idle':'等待任务','status.queued':'排队中','status.resolving':'解析链接中…','status.downloading':'下载视频中…','status.saving':'保存视频中…','status.upload':'上传中…','status.prepare_media':'正在剪掉气口，要几分钟…','status.render_video':'转录好了，等剪后视频导出完…','status.audio':'音频提取中…','status.stt':'转录中…','status.subtitle_correction':'正在对照画面上的字幕核对人名和术语…','status.glossary_correction':'正在按词表和上下文改正听错的名字和术语…','status.translation':'正在翻译字幕…','status.transcript_ready':'转录已完成','status.summary':'正在写笔记…','status.export':'导出到飞书…','status.done':'完成','status.failed':'失败',
    'dash.linkEmpty':'请先粘贴分享文本或视频链接。','dash.done':'处理完成','dash.viewEditor':'在编辑器中查看','dash.recent':'最近活动','dash.viewAll':'查看全部','dash.fileError':'不支持的格式，请选择视频或音频文件。','dash.subtitleFileError':'不支持的字幕/转录文件，请选择 SRT、VTT、TXT 或 MD。','dash.noActivity':'暂无活动记录，完成的任务会显示在这里。','dash.justNow':'刚刚','dash.mAgo':'分钟前','dash.hAgo':'小时前','dash.dAgo':'天前',
    'dash.cancel':'取消','dash.fileSize':'文件大小','dash.waitingSegment':'等待第一段转录结果','dash.progressUnknown':'处理中','dash.sttStarting':'正在启动转录引擎','dash.sttDownloadingModel':'正在下载转录模型（只有第一次，下完自动接着转）','dash.sttLoadingModel':'正在加载本机的转录模型','dash.sttChunking':'正在准备进度追踪','dash.sttPreparingAudio':'正在准备音频特征','dash.sttWaitingFirst':'等待第一段转录结果','dash.sttChunks':'正在转录音频','dash.sttSegments':'正在接收转录片段',
    'edit.title':'编辑器','edit.noResult':'未选择结果','edit.noResultDesc':'从处理记录选择一条已完成结果后，在这里复查和编辑转录与笔记。','edit.chooseRecord':'选择处理记录','edit.summarySkipped':'这次按要求没写笔记，需要时点「写笔记」。','edit.summaryNoKey':'还没有填写模型 Key，这次只出了转录稿。在「设置」里填好 Key 后点「写笔记」，或者把下面这句交给你的 agent 来写。','edit.summaryFailed':'转录已保存，但笔记没写成。可以点「写笔记」再试一次。','edit.regenerateConfirmTitle':'写笔记','edit.regenerateConfirmDesc':'FluentFlow 会按当前转录写笔记；不会重新转录音频。','edit.regenerateConfirmAction':'开始写','edit.retranscribeDone':'重新转录完成','edit.retranscribeConfirmTitle':'重新转录当前音频？','edit.retranscribeConfirmDesc':'FluentFlow 会把这段录像重新转录一遍，作为一条新结果出现在处理记录里；这一条保留不动。','edit.retranscribeUnavailableTitle':'当前没有可直接重转的原文件','edit.retranscribeUnavailableDesc':'浏览器不会在历史记录里长期保留本机音视频文件的权限。请选择原始音视频文件，再用当前设置重新转录。','edit.retranscribeConfirmAction':'确认重新转录','edit.retranscribeChooseAction':'选择原始文件','edit.cancel':'取消','edit.regenDone':'笔记写好了','edit.transcriptSaving':'保存中…','edit.transcriptSaveFailed':'保存失败','edit.editRecords':'修改记录','edit.editRecordsTitle':'转录稿修改记录','edit.editRecordsDesc':'每条记录会保留修改句子和相邻上下文，并随编辑稿一起保存在这台电脑上。','edit.editRecordsEmpty':'还没有记录到分段修改。','edit.before':'修改前','edit.after':'修改后','edit.previousSentence':'上一句','edit.nextSentence':'下一句','edit.followPlayback':'转录稿跟随','edit.backToPlayback':'回到播放处','edit.audioUnavailable':'选择原始音视频后，可边听边校对。','edit.chooseAudio':'选择原音频','edit.sourceLoading':'正在读取原音频…','edit.playbackAudioFailed':'播放用的音频没做成，转录稿和笔记不受影响。选择原始音视频后，可边听边校对。','edit.mediaOpenFailed':'这条的音频没能打开。选择原始音视频后，可边听边校对。','edit.cutFileMissing':'剪后的文件读不到了。转录稿的时间是按它对的，换成原片会对不上；要边听边校对，选你手上那份剪后的文件。',
    'noteProgress.frames':'正在从录像里取画面','noteProgress.reading':'正在读转录稿、提取要点：已读 {done}/{total} 段','noteProgress.planning':'要点提好了，正在定章节','noteProgress.chapters':'正在写各章：已写好 {done}/{total} 章','noteProgress.draft':'正在写笔记：已写 {chars}','noteProgress.draftWaiting':'正在写笔记，等模型返回第一段文字','noteProgress.codexOne':'Codex 正在结合画面和转录稿写笔记','noteProgress.claudeOne':'Claude 正在结合画面和转录稿写笔记','noteProgress.part':'正在写第 {index} 部分，共 {total} 部分','noteProgress.partsDone':'已写好 {done}/{total} 部分','noteProgress.unifying':'各章写好了，正在统一全文的文风和编号','noteProgress.checking':'正在对照转录稿查有没有漏掉的内容','noteProgress.checkingPart':'正在查第 {index}/{total} 部分有没有漏掉的内容','noteProgress.revising':'正在把漏掉的内容补进笔记','noteProgress.finishing':'写好了，正在保存','noteProgress.elapsed':'已用 {time}','noteProgress.remaining':'按目前的速度大约还要 {time}','noteProgress.draftTitle':'已写好的部分','noteProgress.draftHint':'这是初稿，写完会换成定稿。','noteProgress.shortFrames':'取画面','noteProgress.shortReading':'提要点 {done}/{total}','noteProgress.shortPlanning':'定章节','noteProgress.shortChapters':'写好 {done}/{total} 章','noteProgress.shortPart':'第 {index}/{total} 部分','noteProgress.shortDraft':'已写 {chars}','noteProgress.shortUnifying':'统一文风','noteProgress.shortChecking':'查漏','noteProgress.shortRevising':'补漏','noteProgress.shortFinishing':'保存中',
    'set.title':'设置','set.autoExport':'处理完成后自动导出到飞书','set.larkExportRoute':'飞书导出路线','set.larkRouteOpenapi':'飞书应用导出','set.larkRouteOpenapiHint':'用你自己在飞书开放平台建的应用导出，App ID 和 App Secret 填在「账号和 Key」里。','set.larkRouteLocalCli':'本机身份导出','set.larkRouteLocalCliHint':'用这台电脑上已登录的飞书命令行工具 lark-cli，以你本人的身份写进「我的文档库」，不用建应用。','set.larkRouteAuto':'自动选择','set.larkRouteAutoHint':'这台电脑装了并登录了 lark-cli，就以你本人的身份写进「我的文档库」；否则用你的飞书应用导出。','set.larkFolder':'飞书文件夹（应用导出用）','set.larkFolderHint':'粘贴一个飞书云空间文件夹的链接。不填的话，用应用导出的文档会建在应用自己的空间里，你可能打不开。先把这个文件夹共享给你的应用（可编辑）。','set.larkFolderPh':'https://….feishu.cn/drive/folder/…','set.provider':'服务商','set.aiModel':'AI 模型','set.dashscopeKey':'通义千问（阿里云百炼）API Key',
  },
};
export const I18nCtx = createContext();
export const I18nProvider = ({children}) => {
    const [lang,setLang] = useState(() => localStorage.getItem('fluentflow_lang')||'zh');
    const t = (k) => msgs[lang]?.[k] ?? msgs.en[k] ?? k;
    const toggleLang = () => { const n = lang==='en'?'zh':'en'; setLang(n); localStorage.setItem('fluentflow_lang',n); };
    return <I18nCtx.Provider value={{t,lang,toggleLang}}>{children}</I18nCtx.Provider>;
};
export const useI18n = () => useContext(I18nCtx);

export { accountJobsCacheKey, readCachedAccountJobs, writeCachedAccountJobs, mergeCachedJobs, sortJobsForHistoryView, hasTranscriptResult, historyStatusFromJob, jobVisibleInHistory, resultDisplayTitle, jobDisplayTitle, resultToHistoryEntry, jobToHistoryEntry, jobToCurrentJob, historyEntryToResult, isPinnedJob, studiedOf, isStudiedJob, chatUseAtOf, isChatUseJob } from '../lib/jobMappers.js';

export { fmtTime, autoSizeTextarea, composeTranscriptText, normalizeTranscriptSegments, normalizeDisplaySegments, pickTranscriptSegments, pickTranscriptBaselineSegments, pickDisplayTranscriptSegments, buildTranscriptEditRecords, fmtElapsed, fmtFileSize, totalFileSizeMb, fmtBytes, friendlyTaskError, diagnoseTaskError, providerDisplayName, sttStatusLabel, sttProgressFraction, isSttProgressUnmeasured, isDownloadProgressUnmeasured, videoSourceProgressOf, jobProgressLabel, timeAgo, noteGenerationDiagnosis } from '../lib/format.js';

export { MD_TABLE_ALIGN_RE, splitMdTableRow, isPipeTableRow, looksLikeMdTable, looksLikeLoosePipeTable, renderTableHtml, simpleMd } from '../lib/markdown.js';


export { DropdownMenu } from './DropdownMenu.jsx';

/* ═══════════════ hooks ═══════════════ */
// The API surface has no inputs, so one object per component is enough. Pages
// list these functions as effect dependencies; a fresh identity every render
// would re-run those effects every render.
export const useApi = () => useMemo(createApi, []);
const createApi = () => {
    // Every way into the pipeline sends the same settings under the same names.
    // The upload, the link, a path from the system dialog and a whole folder used
    // to each spell their own list, and the shorter lists dropped settings
    // without an error: a recording picked through the dialog quietly skipped
    // the Feishu export the same file got when dragged in. One list, here.
    const submitOptionFields = (options={}) => {
        const fields = {};
        if(options.exportToLark) {
            const larkRoute = normalizeLarkExportRoute(options.larkExportRoute, !!options.larkViaCli);
            fields.export_to_lark = "true";
            fields.lark_export_route = larkRoute;
            fields.lark_via_cli = isLocalLarkExportRoute(larkRoute) ? "true" : "false";
        } else if(options.exportToLark === false) {
            // Said only by a retry repeating what its task recorded; a page
            // submission leaves it out and the saved choice applies (decision 6.31).
            fields.export_to_lark = "false";
        }
        if(options.title) fields.title = options.title;
        if(options.folderToken) fields.folder_token = options.folderToken;
        if(options.skipSummary) fields.skip_summary = "true";
        if(options.aiProvider) fields.ai_provider = options.aiProvider;
        if(options.aiModel) fields.ai_model = options.aiModel;
        if(options.systemPrompt) fields.system_prompt = options.systemPrompt;
        if(options.noteMode) fields.note_mode = options.noteMode;
        if(options.promptPreset) fields.prompt_preset = options.promptPreset;
        if(options.promptPresetLabel) fields.prompt_preset_label = options.promptPresetLabel;
        if(options.generateVisuals) fields.generate_visuals = "true";
        if(options.sttProvider) fields.stt_provider = options.sttProvider;
        if(options.sttModel) fields.stt_model = options.sttModel;
        if(options.sttLanguage) fields.stt_language = options.sttLanguage;
        if(options.speakerDiarization) fields.speaker_diarization = "true";
        else if(options.speakerDiarization === false) fields.speaker_diarization = "false";
        if(options.voiceEnhance) fields.voice_enhance = "true";
        if(options.durationLimitSeconds) fields.duration_limit_seconds = String(options.durationLimitSeconds);
        return fields;
    };
    const appendProcessOptions = (fd, options={}) => {
        Object.entries(submitOptionFields(options)).forEach(([key, value]) => fd.append(key, value));
    };
    // A subtitle file is not transcribed or exported: only the note fields apply.
    const appendAiOptions = (fd, options={}) => {
        const fields = submitOptionFields(options);
        ["ai_provider", "ai_model", "system_prompt", "note_mode", "prompt_preset", "prompt_preset_label", "generate_visuals"]
            .forEach((key) => { if (fields[key]) fd.append(key, fields[key]); });
    };
    const readSseResult = async (r, onProgress) => {
        const reader = r.body.getReader();
        const decoder = new TextDecoder();
        let buf = '', result = null;
        while(true){
            const {value,done} = await reader.read();
            if(done) break;
            buf += decoder.decode(value,{stream:true});
            const parts = buf.split('\n\n');
            buf = parts.pop() || '';
            for(const part of parts){
                const dl = part.split('\n').find(l=>l.startsWith('data: '));
                if(!dl) continue;
                try{
                    const data = JSON.parse(dl.slice(6));
                    if(data.stage==='done'){ result=data.result; onProgress?.({stage:'done',progress:100,result:data.result}); }
                    else if(data.stage==='transcript_ready'){ onProgress?.({stage:'transcript_ready',progress:data.progress||60,result:data.result}); }
                    else if(data.stage==='error'){ throw apiError({detail: data.error||'Processing failed', diagnosis: data.diagnosis}, 200); }
                    else { onProgress?.(data); }
                }catch(pe){ if(pe.message && !pe.message.startsWith('Unexpected')) throw pe; }
            }
        }
        if(!result) throw new Error('No result received from server');
        return result;
    };
    const processVideoSSE = async (file, options={}, onProgress, signal) => {
        const fd = new FormData();
        fd.append("file", file);
        if(options.taskId) fd.append("task_id", options.taskId);
        if(options.sourceLastModifiedMs) fd.append("source_last_modified_ms", String(options.sourceLastModifiedMs));
        appendProcessOptions(fd, options);
        const headers = localExecutionHeaders(options);
        const r = await apiFetch(`${API_BASE}/process`,{method:"POST",body:fd,headers,signal});
        if(!r.ok){
            const e = await r.json().catch(()=>({}));
            throw apiError(e, r.status);
        }
        return await readSseResult(r, onProgress);
    };
    // Uploads go through XHR (not fetch) so we can report real upload progress
    // and, critically, fail fast on a stalled connection instead of hanging the
    // UI forever. A watchdog aborts the request if no bytes move (and no server
    // response arrives) for `stallMs`.
    const enqueueProcessFiles = (files, options={}, {onProgress, signal, stallMs=120000}={}) => {
        return new Promise((resolve, reject) => {
        const fd = new FormData();
        Array.from(files || []).forEach((file) => fd.append("files", file));
        appendProcessOptions(fd, options);
        const xhr = new XMLHttpRequest();
        xhr.open("POST", `${API_BASE}/queue/process`);
        xhr.withCredentials = true;
        const token = getAccessToken();
        xhr.setRequestHeader("X-FluentFlow-Client-Id", getClientId());
        if (token) xhr.setRequestHeader("X-FluentFlow-Access-Token", token);
        Object.entries(localExecutionHeaders(options)).forEach(([k, v]) => xhr.setRequestHeader(k, v));

        let lastTick = Date.now();
        let settled = false;
        const finish = (fn) => { if (settled) return; settled = true; clearInterval(watchdog); fn(); };
        const watchdog = setInterval(() => {
            if (Date.now() - lastTick > stallMs) {
                // Reject with the stall error BEFORE aborting, so the abort's
                // onabort handler (which would look like a user cancel) is a no-op.
                finish(() => reject(new Error("Upload stalled or timed out. Please try again.")));
                try { xhr.abort(); } catch(_) {}
            }
        }, 5000);

        xhr.upload.onprogress = (e) => {
            lastTick = Date.now();
            if (onProgress && e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
        };
        xhr.upload.onload = () => { lastTick = Date.now(); };
        xhr.onload = () => {
            let data = {};
            try { data = JSON.parse(xhr.responseText || "{}"); } catch(_) {}
            if (xhr.status >= 200 && xhr.status < 300) finish(() => resolve(data));
            else finish(() => reject(apiError(data, xhr.status)));
        };
        xhr.onerror = () => finish(() => reject(new Error("Upload failed. Please check the connection and try again.")));
        xhr.onabort = () => finish(() => reject(Object.assign(new Error("Upload cancelled."), {aborted: true})));
        if (signal) signal.addEventListener("abort", () => { try { xhr.abort(); } catch(_) {} });
            xhr.send(fd);
        });
    };
    const linkWriter = async (writer) => {
        const response = await apiFetch(`${API_BASE}/video-sources/note-writer`, writer ? {
            method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({writer}),
        } : {cache:'no-store'});
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || String(response.status));
        return data;
    };
    const createVideoSourceJob = async (input, options={}, signal) => {
        const payloadOptions = submitOptionFields(options);
        if(options.cookiesFromBrowser) payloadOptions.cookies_from_browser = options.cookiesFromBrowser;
        // Only the video file: no transcript, cut or note after it.
        if(options.downloadOnly) payloadOptions.download_only = 'true';
        const r = await apiFetch(`${API_BASE}/video-sources/jobs`, {
            method:"POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            // allow_duplicate is a request flag, not a run option: it sits beside
            // `options`, so it is never stored with the task or reused on retry.
            body: JSON.stringify({input, writer: options.linkWriter, options: payloadOptions, ...(options.allowDuplicate ? {allow_duplicate: true} : {})}),
            signal,
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) {
            // A 409 "already processed this link" carries the earlier task, which
            // the page offers to open; the payload travels with the error.
            throw apiError(data, r.status);
        }
        return data;
    };
    const checkVideoCookies = async (browser) => {
        const r = await apiFetch(`${API_BASE}/video-sources/cookie-check`, {
            method:"POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({})},
            body: JSON.stringify({browser}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const subscribeJobEvents = async (taskId, onProgress, signal, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/events`, {headers: localExecutionHeaders(options), signal});
        if(!r.ok){
            throw apiError(await r.json().catch(()=>({})), r.status);
        }
        return await readSseResult(r, onProgress);
    };
    const summarizeTranscriptFile = async (file, options={}, signal) => {
        const fd = new FormData();
        fd.append("file", file);
        if(options.taskId) fd.append("task_id", options.taskId);
        if(options.skipSummary) fd.append("skip_summary", "true");
        appendAiOptions(fd, options);
        const r = await apiFetch(`${API_BASE}/summarize-transcript-file`, {method:"POST", body:fd, signal});
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const recordEvent = async (payload) => {
        try {
            await apiFetch(`${API_BASE}/events`, {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify(payload || {}),
            });
        } catch(_) {}
    };
    const getJob = async (taskId, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}`, {headers: localExecutionHeaders(options)});
        const data = await r.json().catch(()=>({}));
        if(!r.ok) {
            throw apiError(r.status === 404 && !data?.detail ? {...data, detail: 'Job not found'} : data, r.status);
        }
        return data;
    };
    const cancelJob = async (taskId, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/cancel`, {
            method:"POST",
            headers: localExecutionHeaders(options),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Stop the step a task is on, or carry it on from the step that did not
    // finish (backend/core/task_actions.py). Refusals come back in words.
    const postTaskAction = async (taskId, action, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/${action}`, {
            method: "POST",
            headers: localExecutionHeaders(options),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // The task row with its activity (whether a step works, failed or was
    // stopped), for a page that only needs that and not to replace its result.
    const getJobActivity = (taskId, options={}) => getJob(taskId, options);
    // How far FluentFlow's own writer has got on a note, and the text so far
    // (GET /jobs/{id}/note-progress); both empty when no writer is on it.
    const getNoteProgress = async (taskId, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/note-progress`, {
            headers: localExecutionHeaders(options),
        });
        if(!r.ok) throw new Error(`HTTP ${r.status}`);
        return r.json();
    };
    const stopJobStep = (taskId, options={}) => postTaskAction(taskId, 'stop', options);
    const resumeJob = (taskId, options={}) => postTaskAction(taskId, 'resume', options);
    // Pin a record to the top of the list, or unpin it; answers the task row.
    const pinJob = async (taskId, pinned) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/pin`, {
            method: "POST",
            headers: {"Content-Type": "application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({pinned: Boolean(pinned)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Only used in the conversation (chat_use true), or back among the ordinary
    // records (false): POST /jobs/{id}/chat-use; answers the task row.
    const markChatUse = async (taskId, chatUse) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/chat-use`, {
            method: "POST",
            headers: {"Content-Type": "application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({chat_use: Boolean(chatUse)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const updateRecord = async (taskId, action, payload) => {
        const response = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/${action}`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json', ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify(payload),
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw apiError(data, response.status);
        return data;
    };
    // 不管了 on a record that counts as 有问题, or put it back (dismissed
    // false): POST /jobs/{id}/problem-dismissed; answers the task row.
    const markProblemDismissed = async (taskId, dismissed) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/problem-dismissed`, {
            method: "POST",
            headers: {"Content-Type": "application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({dismissed: Boolean(dismissed)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // 学完了, or take it back (studied false); answers the task row. A verdict
    // is not the page's to say (decision 5.64), only an agent's.
    const markStudied = async (taskId, studied) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/studied`, {
            method: "POST",
            headers: {"Content-Type": "application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({studied: Boolean(studied)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // The Obsidian vaults this machine has and the one chosen (GET /obsidian/vaults).
    const listObsidianVaults = async () => {
        const r = await apiFetch(`${API_BASE}/obsidian/vaults`);
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Write the task's note into an Obsidian vault; a vault named here is remembered.
    // Refused with payload.detail.code choose_vault (and .vaults) when it has to be picked.
    const exportObsidian = async (taskId, vault) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/export-obsidian`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(vault ? {vault} : {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Yes to the review note 学完了 offered (review_note_offer); answers the task row.
    const writeReviewNote = async (taskId) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/review-note`, {
            method: "POST",
            headers: {...localExecutionHeaders({sttProvider: 'local'})},
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // 边看边问: one question about the recording. The answer comes back as it
    // is written: onText gets each piece; the kept turn is returned. Aborting
    // `signal` stops the answer.
    const askAboutRecording = async (taskId, {question, at, passage, passageAt}, {onText, onStatus, signal}={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/ask`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({question, at, passage, passageAt}),
            signal,
        });
        if(!r.ok) throw apiError(await r.json().catch(()=>({})), r.status);
        const reader = r.body.getReader();
        const decoder = new TextDecoder();
        let buffered = '';
        for (;;) {
            const {value, done} = await reader.read();
            buffered += decoder.decode(value || new Uint8Array(), {stream: !done});
            const lines = buffered.split('\n');
            buffered = done ? '' : lines.pop();
            for (const line of lines) {
                if (!line.trim()) continue;
                const event = JSON.parse(line);
                if (event.type === 'text') onText?.(event.text);
                // What it is doing before it writes: searching the web.
                else if (event.type === 'status') onStatus?.(event.text);
                else if (event.type === 'done') return event.turn;
                else if (event.type === 'error') throw new Error(event.message);
                else if (event.type === 'stopped') return null;
                // No model on this machine: kept for the user's own agent.
                else if (event.type === 'waiting') return event.turn;
            }
            if (done) throw new Error('回答中途断了，再问一次试试。');
        }
    };
    const listAskTurns = async (taskId) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/ask`);
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return {turns: data.turns || [], answeredBy: data.answered_by || ''};
    };
    const forgetAskTurns = async (taskId) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/ask`, {method: "DELETE"});
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Cancel a record the page is holding, rather than a bare task id.
    const cancelJobRecord = (job={}) => cancelJob(job.taskId, {sttProvider: job.sttProvider});
    const deleteJob = async (taskId, options={}) => {
        const headers = localExecutionHeaders(options);
        let r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}`, {method:"DELETE", headers});
        if (r.status === 405) {
            r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/delete`, {method:"POST", headers});
        }
        const data = await r.json().catch(()=>({}));
        if(!r.ok) {
            throw apiError(data, r.status);
        }
        return data;
    };
    // `pictureNote`: 「照画面写笔记」 on a video no one speaks in.
    const retryJob = async (taskId, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/retry`, {
            method: "POST",
            headers: options.pictureNote
                ? {...localExecutionHeaders(options), 'Content-Type': 'application/json'}
                : localExecutionHeaders(options),
            ...(options.pictureNote ? {body: JSON.stringify({picture_note: true})} : {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) {
            throw apiError(data, r.status);
        }
        return data;
    };
    const fetchJobSourceFile = async (taskId, filename='source', options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/source`, {
            headers: localExecutionHeaders(options),
        });
        if(!r.ok) throw new Error('Source file not found');
        const blob = await r.blob();
        return new File([blob], filename || 'source', {type: blob.type || 'application/octet-stream'});
    };
    const fetchJobArtifactFile = async (taskId, kind, filename='artifact', options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(kind)}`, {
            headers: localExecutionHeaders(options),
        });
        if(!r.ok) throw new Error('Artifact not found');
        const blob = await r.blob();
        return new File([blob], filename || kind, {type: blob.type || 'application/octet-stream'});
    };
    // Every task, not a window: the records page lists all of them. A poll
    // passes `updatedSince` (the newest `updated_at` it already holds) to get
    // only the rows written since, instead of every summary again.
    const getJobs = async (options={}) => {
        const params = new URLSearchParams();
        if(options.updatedSince) params.set('updated_since', options.updatedSince);
        const query = params.toString();
        const r = await apiFetch(`${API_BASE}/jobs${query ? `?${query}` : ''}`, {
            headers: localExecutionHeaders(options),
        });
        if(!r.ok) throw new Error('Jobs unavailable');
        const data = await r.json();
        return Array.isArray(data?.jobs) ? data.jobs : [];
    };
    const getInterruptedJobs = async () => {
        const r = await apiFetch(`${API_BASE}/jobs/interrupted`, {
            headers: localExecutionHeaders({sttProvider: 'local'}),
        });
        if(!r.ok) throw new Error('Interrupted tasks unavailable');
        const data = await r.json();
        return Array.isArray(data?.tasks) ? data.tasks : [];
    };
    const acknowledgeInterruptedJobs = async (taskIds=[]) => {
        const r = await apiFetch(`${API_BASE}/jobs/interrupted/acknowledge`, {
            method: "POST",
            headers: {...localExecutionHeaders({sttProvider: 'local'}), 'Content-Type': 'application/json'},
            body: JSON.stringify({task_ids: taskIds}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const downloadJobArtifact = async (taskId, kind, filename, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(kind)}`, {
            headers: localExecutionHeaders(options),
        });
        if(!r.ok) throw new Error('Artifact not found');
        const blob = await r.blob();
        _dl(blob, filename || `${kind}.txt`);
    };
    // Starts breath-gap removal and returns once it is accepted. The render takes
    // minutes and writes its progress into the job result, so callers poll getJob
    // rather than holding this request open. A refusal — another render running,
    // source gone, task not finished — comes back here with its reason.
    const startJobDebreath = async (taskId, payload={}, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/debreath`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            body: JSON.stringify(payload || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Two shapes, and the cheap one is the default the page reaches for first.
    // `{preview: true}` answers "would this work, what would it send, and whose
    // Claude allowance pays" without spending anything; a call without it
    // extracts frames and writes the note in the background, so callers poll
    // getJob rather than holding this request open.
    const startJobVisualNote = async (taskId, payload={}, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/visual-note`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            body: JSON.stringify(payload || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) {
            // The status travels with the error: a 409 is a refusal with a reason
            // (busy queue, no cut file), which the page words differently.
            throw apiError(data, r.status);
        }
        return data;
    };
    // Whether this task can be rewritten by Claude from its frames: it needs a
    // cut file still on disk, a recording rather than a subtitle file, and so
    // on. Asked of the rewrite route itself with `preview: true`, which runs the
    // same eligibility check as the real run and starts nothing. Returns
    // {available: true|false|null, reason}; null means the service could not
    // say, and the page offers both ways then. A busy queue is not part of
    // this answer: the real start reports it as a 409.
    const getVisualNoteAvailability = async (taskId, options={}) => {
        try {
            const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/visual-note`, {
                method: "POST",
                headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
                body: JSON.stringify({preview: true}),
            });
            if(!r.ok) return {available: null, reason: null};
            const data = await r.json().catch(()=>({}));
            if(typeof data?.eligible !== 'boolean') return {available: null, reason: null};
            return {available: data.eligible, reason: data.reason ? String(data.reason) : null, running: data.running === true};
        } catch (_) {
            return {available: null, reason: null};
        }
    };
    // Ask the machine to open its own file dialog, and process what comes back
    // where it lies. The browser's picker cannot tell this page which folder a
    // file came from, so a normal upload has no "next to the original" to save the
    // cut version into; the system dialog answers with a real path.
    // Show a task's output folder in Explorer or Finder. The service opens only
    // the folder the task recorded; the page names the task, never a path.
    const openOutputFolder = async (taskId) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/output-folder/open`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const chooseLocalMedia = async (payload={}) => {
        const r = await apiFetch(`${API_BASE}/local/choose-media`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify(payload || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // Ask this machine where a dropped file lives, before deciding to upload it.
    //
    // The browser hands over a dropped file's bytes plus three labels — name,
    // size, modification time — and never its folder; a web page must not learn
    // the shape of somebody's disk. This is not a web page. Sending only the
    // labels lets the local service look in the folders it has already been
    // pointed at, and a hit means the gigabyte never has to be copied at all.
    // A miss costs nothing and the caller uploads, exactly as before.
    const locateDroppedFile = async (file) => {
        try {
            const r = await apiFetch(`${API_BASE}/local/locate-dropped`, {
                method: "POST",
                headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
                body: JSON.stringify({
                    name: file?.name || '',
                    size_bytes: file?.size || 0,
                    modified_ms: file?.lastModified || null,
                }),
            });
            if (!r.ok) return null;
            const data = await r.json().catch(()=>({}));
            return data?.found ? data : null;
        } catch (_) {
            // Never a reason to refuse the drop: the upload path is still there.
            return null;
        }
    };
    // Ask the machine for a folder, and get back what is in it. One call, because
    // the count is what the next decision is about: a folder is however many
    // Claude calls it has recordings in it.
    const chooseLocalFolder = async (payload={}) => {
        const r = await apiFetch(`${API_BASE}/local/choose-folder`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify(payload || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // The by-path routes take the same fields as the upload (submitOptionFields),
    // in a JSON body. The paths are always transcribed on this machine, so no
    // engine is named. Speaker labels are sent only when a caller names them;
    // otherwise the service uses the saved choice (decision 6.31).
    const localQueueBody = (options={}) => {
        const body = submitOptionFields(options);
        delete body.stt_provider;
        delete body.stt_language;
        if (options.speakerDiarization !== undefined) body.speaker_diarization = options.speakerDiarization ? "true" : "false";
        return body;
    };
    const processLocalFolder = async (path, options={}) => {
        const r = await apiFetch(`${API_BASE}/queue/process-folder`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({path, ...localQueueBody(options)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const processLocalPaths = async (paths, options={}) => {
        const r = await apiFetch(`${API_BASE}/queue/process-local-files`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders({sttProvider: 'local'})},
            body: JSON.stringify({paths, ...localQueueBody(options)}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // A save the server refused because the task moved on since this page
    // loaded it (409): the caller reloads instead of retrying the old copy.
    const saveError = (status, data) => {
        const detail = data?.detail;
        const error = new Error((detail && typeof detail === 'object' ? detail.message : detail) || `HTTP ${status}`);
        error.stale = status === 409;
        return error;
    };
    const saveTranscriptEdit = async (taskId, payload={}, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/transcript`, {
            method: "PATCH",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            body: JSON.stringify(payload),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw saveError(r.status, data);
        return data;
    };
    const saveSummaryEdit = async (taskId, payload={}, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/summary`, {
            method: "PATCH",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            body: JSON.stringify(payload),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw saveError(r.status, data);
        return data;
    };
    const translateJobSegments = async (taskId, payload={}, options={}) => {
        const r = await apiFetch(`${API_BASE}/jobs/${encodeURIComponent(taskId)}/translations/zh`, {
            method: "POST",
            headers: {"Content-Type":"application/json", ...localExecutionHeaders(options)},
            body: JSON.stringify(payload || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const getCredentialsStatus = async () => {
        const r = await apiFetch(`${API_BASE}/credentials/status`);
        if(!r.ok) throw new Error('Credential status unavailable');
        return await r.json();
    };
    const getSpeakerDiarizationStatus = async () => {
        const r = await apiFetch(`${API_BASE}/speaker-diarization/status`);
        if(!r.ok) throw new Error('Speaker diarization status unavailable');
        return await r.json();
    };
    // Who does each step now (backend/core/workflow_status.py). `choices` are
    // the ones kept in this browser, which only the page can tell it.
    const getWorkflowStatus = async (choices = {}) => {
        const params = new URLSearchParams(Object.entries(choices).filter(([, value]) => value !== '' && value != null).map(([key, value]) => [key, String(value)]));
        const r = await apiFetch(`${API_BASE}/workflow-status?${params}`);
        if(!r.ok) throw new Error('Workflow status unavailable');
        return await r.json();
    };
    // Starts or retries the transcription model's download in the service
    // (backend/core/speech_model_download.py); answers its state.
    const startSpeechModelDownload = async () => {
        const r = await apiFetch(`${API_BASE}/speech-model/download`, {method: "POST"});
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const saveCredentials = async (payload) => {
        const r = await apiFetch(`${API_BASE}/credentials`, {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify(payload || {}),
        });
        if(!r.ok) throw new Error('Credential save failed');
        return await r.json();
    };
    // Asks the service whether the saved key for `provider` ("deepseek" or
    // "anthropic") works: {ok, reason, message}. The key itself is not sent.
    const checkCredential = async (provider) => {
        const r = await apiFetch(`${API_BASE}/credentials/check`, {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify({provider}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    // The service's remembered choices (see lib/videoLinkPrefs.js). Both return
    // the whole preference map.
    const getPreferences = async () => {
        const r = await apiFetch(`${API_BASE}/preferences`);
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data?.preferences && typeof data.preferences === 'object' ? data.preferences : {};
    };
    // The text model a task naming none will use (decision 6.31).
    const getTextModelInUse = async () => {
        const r = await apiFetch(`${API_BASE}/preferences`);
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data?.text_model && typeof data.text_model === 'object' ? data.text_model : null;
    };
    const savePreferences = async (patch) => {
        const r = await apiFetch(`${API_BASE}/preferences`, {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify(patch || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data?.preferences && typeof data.preferences === 'object' ? data.preferences : {};
    };
    // 「我的笔记风格」: the user's own note skill (see backend/routers/local_note_style.py).
    // One call per action; every one returns the service's JSON or throws its message.
    const noteStyleCall = async (path, body) => {
        const r = await apiFetch(`${API_BASE}/note-style${path}`, body === undefined ? undefined : {
            method: "POST",
            headers: {"Content-Type":"application/json"},
            body: JSON.stringify(body || {}),
        });
        const data = await r.json().catch(()=>({}));
        if(!r.ok) throw apiError(data, r.status);
        return data;
    };
    const noteStyle = {
        read: () => noteStyleCall(''),
        restore: (payload) => noteStyleCall('/restore', payload),
    };
    // The models a text provider currently offers, newest first ([] when no
    // key is saved or the provider cannot be reached).
    const getProviderModels = async (provider) => {
        const r = await apiFetch(`${API_BASE}/credentials/models?provider=${encodeURIComponent(provider)}`);
        const data = await r.json().catch(()=>({}));
        return r.ok && Array.isArray(data?.models) ? data.models : [];
    };
    const getModelDefaults = async () => {
        const r = await apiFetch(`${API_BASE}/models/defaults`);
        const data = await r.json().catch(()=>({}));
        return r.ok && data?.providers ? data.providers : {};
    };
    const checkHealth = async () => { try{ const r = await apiFetch(`${API_BASE}/health`); return r.ok ? await r.json() : false;}catch(_){return false;} };
    return {processVideoSSE, enqueueProcessFiles, linkWriter, createVideoSourceJob, checkVideoCookies, subscribeJobEvents, summarizeTranscriptFile, recordEvent, getJob, cancelJob, cancelJobRecord, getJobActivity, getNoteProgress, stopJobStep, resumeJob, pinJob, markStudied, writeReviewNote, listObsidianVaults, exportObsidian, askAboutRecording, listAskTurns, forgetAskTurns, markChatUse, updateRecord, markProblemDismissed, deleteJob, retryJob, getJobs, getInterruptedJobs, acknowledgeInterruptedJobs, fetchJobSourceFile, fetchJobArtifactFile, downloadJobMedia, downloadJobArtifact, startJobDebreath, startJobVisualNote, getVisualNoteAvailability, openOutputFolder, chooseLocalMedia, chooseLocalFolder, locateDroppedFile, processLocalPaths, processLocalFolder, saveTranscriptEdit, saveSummaryEdit, translateJobSegments, getCredentialsStatus, saveCredentials, checkCredential, getSpeakerDiarizationStatus, getWorkflowStatus, startSpeechModelDownload, getTextModelInUse, getPreferences, savePreferences, noteStyle, getProviderModels, getModelDefaults, checkHealth};
};

export const useSettings = () => {
    const loadSettings = () => {
        try{
            const raw = JSON.parse(localStorage.getItem("fluentflow_settings")||"{}");
            const clean = sanitizeSettings(raw);
            if (JSON.stringify(raw) !== JSON.stringify(clean)) {
                localStorage.setItem("fluentflow_settings", JSON.stringify(clean));
            }
            return clean;
        } catch(_){return {};}
    };
    const saveSettings = (s) => localStorage.setItem("fluentflow_settings", JSON.stringify(sanitizeSettings(s)));
    return {loadSettings, saveSettings};
};
