// @vitest-environment jsdom

// What the start page says when a new install still lacks something before
// its first recording, from the service's step list (GET /workflow-status).
// Requirements:
//   - The transcription model not on disk: the page says so and starts its
//     download once by itself; the line then says it is downloading and that
//     a recording can be submitted now. Submitting stays open.
//   - A failed download shows its reason and a 重新下载 button, and does not
//     start again by itself.
//   - A required component missing: the page says what to install and the
//     video and audio entries cannot be started; subtitle files still can.
//     只下载视频 stays open when only the transcription engine is missing.

import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter, Route, Routes} from 'react-router-dom';
import {NOTE_KEY_ONBOARDING_DISMISSED} from '../lib/noteKeyOnboarding.js';

// The service as workflow_status answers: `model` is the transcription
// model's state, `missing` the required components not installed.
let model = 'ready';
let modelError = '';
let missing = [];
const MODEL_TEXT = {
    missing: '转录模型还没下载，有几 GB，只要下一次。现在提交，任务会先等它下完。',
    downloading: '转录模型正在下载，只有第一次要下，有几 GB。现在提交也行，下完会自动接着转录。',
};
const getWorkflowStatus = vi.fn(async () => ({
    steps: [],
    attention: [
        ...missing.map((name) => ({id: `missing-${name}`, target: 'transcription', action: 'none', blocks_submit: true,
            blocks_download: name === 'ffmpeg',
            text: {zh: `还处理不了录像：未找到 ${name}：请先安装（macOS 执行 brew install ffmpeg）。`, en: ''}})),
        ...(model === 'ready' ? [] : [{
            id: 'speech-model', target: 'transcription', state: model,
            action: model === 'downloading' ? 'none' : 'download_speech_model',
            text: {zh: model === 'failed' ? `转录模型没下载成功，多半是网络连不上下载源，或磁盘空间不够（${modelError}）。检查后点「重新下载」。` : MODEL_TEXT[model], en: ''},
        }]),
    ],
}));
// Counts its own calls, so the test checks the page started it exactly once.
const startSpeechModelDownload = vi.fn(async () => { model = 'downloading'; return {ready: false, downloading: true, error: ''}; });
const stableApi = {
    getCredentialsStatus: async () => ({deepseek_api_key_configured: true}),
    getWorkflowStatus,
    startSpeechModelDownload,
    getPreferences: async () => ({}),
    savePreferences: async () => ({preferences: {}}),
    summarizeTranscriptFile: vi.fn(),
    createVideoSourceJob: vi.fn(),
    getJob: vi.fn(),
};

vi.mock('../app/AppContext.jsx', () => ({
    useApp: () => ({
        history: [],
        addToHistory: () => {},
        currentJob: null,
        setCurrentJob: () => {},
        setLastResult: () => {},
        setLastSourceFile: () => {},
        addLarkExport: () => {},
        runtimeConfig: {allowedSttProviders: ['local'], defaultSttProvider: 'local', writesItsOwnNote: true, limits: {}},
        setPendingUploadAbort: () => {},
        abortPendingUpload: () => {},
        backendDown: false,
        reportBackendError: () => {},
    }),
}));

vi.mock('../app/shared.jsx', async () => {
    const actual = await vi.importActual('../app/shared.jsx');
    return {...actual, useI18n: () => ({t: (key) => key, lang: 'zh'}), useApi: () => stableApi};
});

const {default: MediaText} = await import('./media-text.jsx');

const mount = (entry = '/media-text') => render(
    <MemoryRouter initialEntries={[entry]}>
        <Routes>
            <Route path="/media-text" element={<MediaText/>}/>
        </Routes>
    </MemoryRouter>,
);

describe('what the start page says a new install still lacks', () => {
    beforeEach(() => {
        localStorage.clear();
        localStorage.setItem(NOTE_KEY_ONBOARDING_DISMISSED, '1');
        model = 'ready';
        modelError = '';
        missing = [];
        startSpeechModelDownload.mockClear();
    });
    afterEach(() => {
        cleanup();
        localStorage.clear();
    });

    it('says nothing when everything is in place', async () => {
        mount();
        await waitFor(() => expect(getWorkflowStatus).toHaveBeenCalled());
        expect(screen.queryByTestId('setup-banner')).toBeNull();
    });

    it('starts a missing model downloading once and says so, leaving submit open', async () => {
        model = 'missing';
        mount();
        expect(await screen.findByText(MODEL_TEXT.downloading)).toBeTruthy();
        expect(startSpeechModelDownload).toHaveBeenCalledTimes(1);
        expect(screen.getByTestId('submit-video-link').disabled).toBe(false);
    });

    it('shows why a download failed and retries only on the button', async () => {
        model = 'failed';
        modelError = 'No space left on device';
        mount();
        expect(await screen.findByText(/No space left on device/)).toBeTruthy();
        expect(startSpeechModelDownload).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', {name: '重新下载'}));
        expect(await screen.findByText(MODEL_TEXT.downloading)).toBeTruthy();
        expect(startSpeechModelDownload).toHaveBeenCalledTimes(1);
    });

    it('holds video and audio back while a required component is missing', async () => {
        missing = ['ffmpeg'];
        mount();
        expect(await screen.findByText(/brew install ffmpeg/)).toBeTruthy();
        expect(screen.getByTestId('submit-video-link').disabled).toBe(true);
        expect(screen.getByTestId('download-video-link').disabled).toBe(true);
        fireEvent.click(screen.getByRole('tab', {name: '本机文件'}));
        expect(screen.getByRole('button', {name: /拖放或选择音视频文件/}).disabled).toBe(true);
        expect(screen.getByRole('button', {name: /处理整个文件夹/}).disabled).toBe(true);
    });

    it('leaves subtitle files open while a component is missing', async () => {
        missing = ['ffmpeg'];
        mount('/media-text?mode=subtitle');
        expect(await screen.findByText(/brew install ffmpeg/)).toBeTruthy();
        expect(screen.getByRole('button', {name: /选择字幕文件/}).disabled).toBe(false);
    });

    it('keeps 只下载视频 open when only the transcription engine is missing', async () => {
        missing = ['faster-whisper'];
        mount();
        expect(await screen.findByText(/faster-whisper/)).toBeTruthy();
        expect(screen.getByTestId('submit-video-link').disabled).toBe(true);
        expect(screen.getByTestId('download-video-link').disabled).toBe(false);
    });
});
