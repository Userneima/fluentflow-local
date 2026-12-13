import {taskStateRow} from './jobMappers.js';
import {markBackendJob} from './taskState.js';

// The server decides eligibility. Only a separate, explicit yes authorises
// model use and publishing the review notes to Feishu.
export async function askReviewNotes(ids, {lang, confirm, writeReviewNote, ingestJobs}) {
    const count = ids.length;
    if (!count) return;
    const zh = lang === 'zh';
    const yes = await confirm(count > 1 ? {
        title: zh ? `为其中 ${count} 篇写复习笔记吗？` : `Write ${count} review notes?`,
        message: zh ? `写好后会分别发到对应的飞书笔记上方。每篇最多 45 分钟，共用 ${count} 次模型额度。`
            : `Each review goes to its Feishu note. Up to 45 minutes per note, ${count} model runs total.`,
        confirmLabel: zh ? `写 ${count} 篇复习笔记` : `Write ${count} reviews`,
        cancelLabel: zh ? '先不写' : 'Not now',
        tone: 'primary',
    } : {
        title: zh ? '给这篇写复习笔记吗？' : 'Write the review note?',
        message: zh
            ? '按主线把随看笔记重新整理成一篇，写好自动发到飞书，挂在这篇笔记上面。最多要 45 分钟，用一次模型额度。'
            : 'The note reorganised by topic, sent to Feishu above this one when written. Up to 45 minutes, one model run.',
        confirmLabel: zh ? '写复习笔记' : 'Write it',
        cancelLabel: zh ? '先不写' : 'Not now',
        tone: 'primary',
    });
    if (!yes) return;
    for (const id of ids) {
        const updated = await writeReviewNote(id);
        if (updated?.task_id) ingestJobs([taskStateRow(markBackendJob(updated))]);
    }
}
