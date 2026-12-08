import {describe, expect, it} from 'vitest';
import {diagnoseTaskError, friendlyTaskError, noteGenerationDiagnosis} from './format.js';

// What a failure means is the service's call (backend/core/local_error_diagnostics.py,
// checked case by case in tests/test_error_diagnosis_cases.py). The page picks
// the language of the diagnosis it was sent, and words a failure itself only
// when the service did not answer or sent none.

const fromService = {
    code: 'invalid_api_key', severity: 'error', retryable: true, settings_target: '/settings#ai-provider-row',
    title: 'DeepSeek 拒绝了 API Key', detail: 'DeepSeek 不认这把 Key。', next_action: '到设置里换一把 Key。',
    en: {title: 'DeepSeek rejected the API key', detail: 'DeepSeek does not accept this key.', next_action: 'Replace the key in Settings.'},
};

describe("the service's diagnosis", () => {
    it('is shown in the language of the page, with its settings link and retry flag', () => {
        const zh = diagnoseTaskError('401 Unauthorized', 'zh', fromService);
        expect(zh).toMatchObject({code: 'invalid_api_key', title: 'DeepSeek 拒绝了 API Key', nextAction: '到设置里换一把 Key。',
            settingsTarget: '/settings#ai-provider-row', retryable: true, pictureNote: false, raw: '401 Unauthorized'});
        expect(diagnoseTaskError('401 Unauthorized', 'en', fromService).detail).toBe('DeepSeek does not accept this key.');
    });

    it('keeps the picture-note offer and a refusal to retry', () => {
        const diag = diagnoseTaskError('x', 'zh', {...fromService, retryable: false, picture_note: true});
        expect(diag.retryable).toBe(false);
        expect(diag.pictureNote).toBe(true);
    });

    it('travels on a failed request, so friendlyTaskError shows it', () => {
        const error = Object.assign(new Error('401 Unauthorized'), {diagnosis: fromService});
        expect(friendlyTaskError(error, 'zh')).toBe('DeepSeek 不认这把 Key。');
        expect(friendlyTaskError(error, 'en')).toBe('DeepSeek does not accept this key.');
    });
});

describe('a failure the service did not diagnose', () => {
    it('tells the user to reopen FluentFlow Local when the service did not answer', () => {
        for (const message of ['Failed to fetch', 'Load failed', 'NetworkError when attempting to fetch resource.']) {
            const diag = diagnoseTaskError(message, 'zh');
            expect(diag.code).toBe('backend_unreachable');
            expect(diag.detail).toContain('任务和记录都还在');
        }
        expect(friendlyTaskError(new TypeError('Failed to fetch'), 'en')).toMatch(/Reopen FluentFlow Local/);
    });

    it('shows the message as it came, and says so when there was none', () => {
        expect(diagnoseTaskError('vendor exploded with code 999', 'zh')).toMatchObject({code: 'unknown_error', detail: 'vendor exploded with code 999'});
        expect(diagnoseTaskError('', 'en').detail).toBe('The task failed without a specific reason. Try again.');
        expect(friendlyTaskError({}, 'zh', '选择文件失败')).toBe('选择文件失败');
    });
});

describe('why a note was not written', () => {
    it('is a neutral skip without any model key, not a failure to retry', () => {
        const diag = noteGenerationDiagnosis({
            transcript_text: '大家好', summary_status: 'skipped', summary_skipped: true, summary_skipped_reason: 'no_model_key',
        }, 'zh');
        expect(diag).toMatchObject({status: 'skipped', severity: 'neutral', code: 'no_model_key'});
        expect(diag.nextAction).toContain('Key');
    });

    it("uses the service's diagnosis of the note's failure", () => {
        const diag = noteGenerationDiagnosis({
            transcript_text: '大家好', summary_status: 'failed', summary_error: '401 Unauthorized', summary_error_diagnosis: fromService,
        }, 'en');
        expect(diag).toMatchObject({status: 'failed', code: 'invalid_api_key', title: 'DeepSeek rejected the API key', canRegenerate: true});
    });

    it('falls back to a generic note failure when no diagnosis came with it', () => {
        const diag = noteGenerationDiagnosis({transcript_text: '大家好', summary_status: 'failed', summary_error: 'boom'}, 'zh');
        expect(diag).toMatchObject({status: 'failed', code: 'ai_note_failed', detail: 'boom'});
    });
});
