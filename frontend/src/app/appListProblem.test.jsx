// @vitest-environment jsdom

// 不管了 through the real list merge (review of a24361d6, B1). The page puts
// the answer straight into the list it already has, and the dismissal must
// show at once — the mark does not move updated_at, so no poll brings it, and
// a poll sent before the click must not put the record back.
//
// The rows here are shaped as GET /jobs sends them, and the click's answer as
// the route answers it (``taskStateRow`` of a row that carries ``problem``).

import {afterEach, describe, expect, it} from 'vitest';
import {act, cleanup, render, screen} from '@testing-library/react';

// The provider's own first read of the list is left waiting: this test drives
// the list through ingestJobs, as a click's answer and a poll do.
import {vi} from 'vitest';
vi.mock('./apiConfig.js', async () => {
    const actual = await vi.importActual('./apiConfig.js');
    return {
        ...actual,
        apiFetch: async (url) => {
            if (String(url).endsWith('/jobs')) return new Promise(() => {});
            return {ok: true, json: async () => ({})};
        },
    };
});

const {LocalAppProvider} = await import('./LocalAppProvider.jsx');
const {useApp} = await import('./AppContext.jsx');
const {taskStateRow} = await import('../lib/jobMappers.js');
const {isOpenProblemRecord} = await import('../lib/taskState.js');

const UPDATED = '2026-12-03T10:00:00+08:00';
const DISMISSED = '2026-12-03T10:05:00.000000+00:00';

// A row as GET /jobs answers it; ``problem`` is what the service said at that
// moment (``base`` is the record's own outcome, before marks and later runs).
const row = (metadata = {}, problem = {}) => ({
    task_id: 'p1', status: 'failed', created_at: UPDATED, updated_at: UPDATED,
    source_filename: '旧的.mp4', error_reason: '没人说话',
    metadata: {display_title: '旧的录像', ...metadata},
    result: {task_id: 'p1', summary_error: '没人说话'},
    problem: {kind: 'failed', base: true, open: true, reason: '没人说话', dismissed_at: '', resolved_by: '', ...problem},
});

// The row POST /jobs/p1/problem-dismissed answers with (``_task_row``: the
// task read back after the mark was written, so ``marks_changed_at`` moves
// both ways and the key is written as null when it is taken back).
const answer = (dismissed, at = DISMISSED) => taskStateRow({
    ...row({problem_dismissed_at: dismissed ? at : null, marks_changed_at: at}),
    problem: {
        kind: 'failed', base: true, open: !dismissed, reason: '没人说话',
        dismissed_at: dismissed ? at : '', resolved_by: '',
    },
});

let ingest;
const Probe = () => {
    const {tasks, ingestJobs} = useApp();
    ingest = ingestJobs;
    const open = tasks.filter(isOpenProblemRecord).length;
    return <p data-testid="open">{String(open)}</p>;
};

const openCount = () => screen.getByTestId('open').textContent;

describe('the 有问题 count after 不管了', () => {
    afterEach(cleanup);

    it('drops at once and a poll sent before the click does not bring it back', async () => {
        localStorage.clear();
        render(<LocalAppProvider><Probe/></LocalAppProvider>);
        await act(async () => { ingest([row()]); });
        expect(openCount()).toBe('1');

        await act(async () => { ingest([answer(true)]); });
        expect(openCount()).toBe('0');

        // A poll that left the service before the click: same updated_at, the
        // record's old row with no mark.
        await act(async () => { ingest([row()]); });
        expect(openCount()).toBe('0');
    });

    it('comes back at once when put back, and a poll from while it was set aside does not hide it', async () => {
        localStorage.clear();
        render(<LocalAppProvider><Probe/></LocalAppProvider>);
        await act(async () => { ingest([row({problem_dismissed_at: DISMISSED, marks_changed_at: DISMISSED})]); });
        expect(openCount()).toBe('0');

        await act(async () => { ingest([answer(false, '2026-12-03T10:09:00.000000+00:00')]); });
        expect(openCount()).toBe('1');

        // A poll sent while it was still set aside: it says open=false. It
        // must not hide the record the user just put back (review m1).
        await act(async () => {
            ingest([row({problem_dismissed_at: DISMISSED, marks_changed_at: DISMISSED}, {open: false, dismissed_at: DISMISSED})]);
        });
        expect(openCount()).toBe('1');
    });
});
