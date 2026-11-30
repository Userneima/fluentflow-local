// The five records the records-page mockup draws, as task rows shaped like the
// ones the service returns (getJobs / the task list). They exist so the mockup
// reads its status through the real taskOutcome rather than through words
// written for the picture: change a field here and the card follows the same
// rule the page follows today.
//
// Nothing imports this outside the mockup page (records-mockup.jsx); no
// service, test or page uses it.

const FIXTURE_TIME = '2026-11-29T06:12:00.000Z';
const FIXTURE_UPDATED = '2026-11-29T06:54:00.000Z';

// A recording whose cut went through and whose note was written: the ordinary
// record. Each variant below changes one field of this one.
const record = ({id, title, durationSeconds = 2538, sizeMb = 1229, updatedAt = FIXTURE_UPDATED, activity = null, result = {}, metadata = {}}) => ({
    task_id: id,
    status: 'completed',
    source_type: 'video_file',
    source_filename: `${id}.mp4`,
    created_at: FIXTURE_TIME,
    updated_at: updatedAt,
    source_duration_seconds: durationSeconds,
    source_file_size_mb: sizeMb,
    ...(activity ? {activity} : {}),
    metadata: {display_title: title, folder_intake: true, ...metadata},
    result: {
        task_id: id,
        source: 'video_file',
        filename: `${id}.mp4`,
        summary_status: 'completed',
        summary_chars: 8420,
        debreath: {status: 'completed', rendered: true, delivered: true, plan: {cut_count: 37, removed_seconds: 372}},
        ...result,
    },
});

// A finished record with nothing wrong: no status, no third line. Studied, in
// the shape backend/core/study_record.py writes (at, verdict, course, the
// study record's id, how many edits it took in): the 学完的 filter counts it
// and the card shows the mark beside the title.
export const RECORD_DONE = record({
    id: 'mockup-done',
    title: '讲故事的分镜怎么排：三个片子的拆解',
    metadata: {
        studied: {
            at: '2026-11-30T01:26:00.000Z',
            verdict: 'good',
            course: '剪辑课',
            record_id: 'study-mockup-done',
            edits: 2,
        },
    },
});

// The cut stopped to ask about 20 places; the task is finished otherwise.
export const RECORD_TO_JUDGE = record({
    id: 'mockup-to-judge',
    title: '剪辑课的第七讲：收口的三种做法',
    durationSeconds: 4752,
    sizeMb: 2411,
    result: {
        summary_chars: 15460,
        debreath: {
            status: 'completed',
            rendered: true,
            delivered: true,
            plan: {cut_count: 52, removed_seconds: 611},
            survey: {to_judge: 20},
        },
    },
});

// The cut did not render; the note was written from the original recording, so
// the record has a result and one thing that failed.
export const RECORD_CUT_FAILED = record({
    id: 'mockup-cut-failed',
    title: '客户访谈：搬家之前的那一周',
    durationSeconds: 1932,
    sizeMb: 886,
    result: {
        summary_chars: 6420,
        debreath: {status: 'failed'},
    },
});

// No model Key, so the note step was skipped and only the transcript exists.
export const RECORD_NOTE_SKIPPED = record({
    id: 'mockup-note-skipped',
    title: '播客第 42 期：一个人做产品',
    durationSeconds: 3288,
    sizeMb: 1502,
    result: {
        summary_status: 'skipped',
        summary_chars: 0,
        summary_skipped: true,
        summary_skipped_reason: 'no_model_key',
    },
});

// The ordinary record again, pinned by the user. Pinning is a place in the
// list, not an outcome: its title still starts where every other title starts.
export const RECORD_PINNED = record({
    id: 'mockup-pinned',
    title: '年度复盘会的录音',
    durationSeconds: 5106,
    sizeMb: 3018,
    result: {summary_chars: 21980},
    metadata: {pinned_at: '2026-11-30T02:10:00.000Z'},
});

// The state the contract keeps a third line and a button for: the task stopped
// for the user's own agent to judge the cut (components/AgentCutWait.jsx).
//
// The activity block is what /jobs really sends for it, field for field
// (backend/core/task_activity.Activity.as_dict, the waiting_for_agent branch):
// nothing on this machine is working, so busy is false — a restart resumes it.
// Without that block the row falls back to the old summary_status='pending'
// reading and counts as 进行中, which the list would not do for the real job.
const RECORD_AGENT_WAIT = record({
    id: 'mockup-agent-wait',
    title: '工作室的一天：三个机位的素材',
    durationSeconds: 2412,
    sizeMb: 1104,
    updatedAt: '2026-11-30T05:02:00.000Z',
    activity: {
        busy: false,
        label: '等 agent 判断剪辑',
        current_step: null,
        open_steps: ['cut', 'note', 'compress', 'feishu'],
        waiting_for_agent: true,
        failed_steps: [],
        stopped: false,
        stopped_steps: [],
        resume_from: null,
        note_progress: null,
    },
    result: {
        summary_status: 'pending',
        summary_chars: 0,
        debreath: null,
        agent_cut: {status: 'waiting'},
    },
});

// In the order the page lists them: pinned first, then by time. The order is a
// fixture detail (the service supplies it); the mockup does not re-sort
// (agent-tasks-list.js owns the filters, not the order).
export const MOCKUP_RECORDS = [
    RECORD_PINNED,
    RECORD_AGENT_WAIT,
    RECORD_TO_JUDGE,
    RECORD_CUT_FAILED,
    RECORD_NOTE_SKIPPED,
    RECORD_DONE,
];
