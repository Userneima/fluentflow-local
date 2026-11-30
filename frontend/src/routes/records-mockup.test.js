// The mockup's sixth record against the page's own filters
// (docs/任务卡/2026-11-30-处理记录样机.md). It is a record waiting for the
// user's agent to judge the cut, and /jobs sends it with an activity block
// (busy=false, waiting_for_agent=true). What the page files it under is the
// filters' answer, not a wording this file may invent: it belongs to 全部 and
// to nothing else.
//
// The test reads the fixture the page draws, so a fixture that loses its
// activity — and falls back to the old summary_status='pending' reading, which
// puts it in 进行中 — fails here instead of quietly changing the mockup.
import {describe, expect, it} from 'vitest';
import {RECORD_FILTERS} from './agent-tasks-list.js';
import {MOCKUP_RECORDS} from './records-mockup-fixtures.js';

const waiting = MOCKUP_RECORDS.find((job) => job?.result?.agent_cut?.status === 'waiting');
const filtersMatching = (job) => RECORD_FILTERS.filter((item) => item.match(job)).map((item) => item.id);

describe('the record waiting for the agent', () => {
    it('is drawn at all', () => {
        expect(waiting?.task_id).toBe('mockup-agent-wait');
    });

    it('belongs to 全部 and to no other filter', () => {
        expect(filtersMatching(waiting)).toEqual(['all']);
    });

    it('would be filed under 进行中 without its activity block', () => {
        const {activity: _activity, ...bare} = waiting;
        expect(filtersMatching(bare)).toEqual(['all', 'live']);
    });
});
