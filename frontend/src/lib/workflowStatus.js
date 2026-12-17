// The choices still kept only in this browser that change a step's line, in
// the form GET /workflow-status takes them (backend/core/workflow_status.py).
// The text model, speaker labels and auto export are read by the service
// itself (decision 6.31).
export const workflowChoicesFrom = (settings = {}) => ({
    default_source: settings.defaultSourceMode || '',
    voice_enhance: settings.voiceEnhance ? '1' : '',
});

// What the service says needs the person before a note can be written: an
// expired Claude login, or nothing that can write a note.
export const NOTE_ATTENTION_IDS = ['claude-login', 'no-writer'];

// What the service says stands between a new install and its first recording:
// a required component missing (`blocks_submit`: the start page holds video
// and audio back until it is installed; `blocks_download` also holds back
// 只下载视频) and the transcription model not yet
// on disk (`state`: missing, downloading or failed; never blocking, a
// recording submitted meanwhile waits for it).
export const isSetupAttention = (item) => item?.id === 'speech-model' || !!item?.blocks_submit;
