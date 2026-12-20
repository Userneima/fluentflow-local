import {createPortal} from 'react-dom';
import {useEffect, useState} from 'react';
import {API_BASE, apiFetch} from '../app/shared.jsx';
import {button, floatingLayer} from '../lib/ui.js';
import {useDismissable} from '../lib/useDismissable.js';

export function TopicDialog({item, zh, close, submit}) {
    const [threads,setThreads] = useState(null);
    const [choice,setChoice] = useState('');
    const ref = useDismissable(true, close, {trapFocus:true, closeOnOutsideClick:true});
    useEffect(() => {
        let live = true;
        apiFetch(`${API_BASE}/study-topics/threads`, {cache:'no-store'})
            .then((r) => r.json()).then((data) => { if (live) setThreads(data.threads || []); })
            .catch(() => { if (live) setThreads([]); });
        return () => { live = false; };
    }, []);
    const {url, title, count} = item;
    const chosen = threads?.find((t) => choice === 't3:' + t.id);
    const options = [
        ...(threads || []).map((t) => ({id:'t3:' + t.id, label:t.title, detail:'T3 · ' + t.model})),
        {id:'copy',label:zh ? '复制任务到其他 Agent 对话' : 'Copy task to another agent'},
        {id:'claude',label:zh ? '备用 · 后台 Claude 订阅' : 'Fallback · Claude subscription'},
    ];
    const label = url ? (zh ? '更新总笔记' : 'Update note') : (zh ? '生成总笔记' : 'Generate note');
    return createPortal(<div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/45 p-5 backdrop-blur-sm">
        <form ref={ref} role="dialog" aria-modal="true" aria-labelledby="topic-heading"
            className={`w-full max-w-md min-w-0 max-h-[90vh] overflow-y-auto space-y-4 p-5 ${floatingLayer}`}
            onSubmit={(e) => { e.preventDefault(); if (choice) submit(item, choice, chosen); }}>
            <div>
                <h2 id="topic-heading" tabIndex={0} className="outline-none break-words text-[16px] font-bold">{label} · {title}</h2>
                <p className="mt-2 text-[13px] leading-5 text-[#676970] dark:text-white/70">
                    {zh ? `整理整个主题的 ${count} 篇${url ? '新增' : ''}笔记，含已学完的，排除已跳过的。` : `${count} notes across the topic, including studied clips and excluding skipped ones.`}
                    {url ? (zh ? '读取飞书现稿，核对后追加到原文。' : ' Read and append to the original in Feishu.')
                        : (zh ? '核对后保存到飞书「我的文档库」。' : ' Save to My Document Library in Feishu.')}
                </p>
            </div>
            {!!item.additions?.length && <details open={item.remind}>
                <summary className="cursor-pointer text-[13px] font-semibold">{zh ? '本次整理的笔记' : 'Notes to include'}</summary>
                <ol className="mt-2 max-h-[32vh] list-decimal space-y-1 overflow-y-auto pl-5 text-[13px]">
                    {item.additions.map((note, i) => <li key={i} className="break-words">
                        {note.title} · {note.studied ? (zh ? '已学完' : 'Studied') : (zh ? '待学' : 'To study')}
                    </li>)}
                </ol>
            </details>}
            <fieldset className="min-w-0 text-[13px]">
                <legend className="mb-1 font-semibold">{zh ? '交给谁写' : 'Writer'}</legend>
                <div className="max-h-[34vh] overflow-y-auto divide-y divide-[#efeeee] dark:divide-white/10">
                    {options.map((opt) => <label key={opt.id} className="flex cursor-pointer items-center gap-3 py-2">
                        <input type="radio" name="writer" className="size-4 shrink-0" checked={choice === opt.id} onChange={() => setChoice(opt.id)}/>
                        <span className="min-w-0 break-words">{opt.label}
                            {opt.detail && <span className="block text-[12px] text-[#676970] dark:text-white/70">{opt.detail}</span>}
                        </span>
                    </label>)}
                </div>
            </fieldset>
            <p className="break-words text-[13px] leading-5">{chosen ? (zh ? '将发送到所选对话，不会新开对话。' : 'Send to this existing conversation.')
                : choice === 'claude' ? (zh ? '仅这次由后台 Claude 读取笔记并写作。' : 'Use background Claude for this request only.')
                : choice === 'copy' ? (zh ? '复制后粘贴到你正在用的对话，发送后开始写作。' : 'Paste and send the task in your agent conversation.')
                : !threads ? (zh ? '正在查找本项目的 T3 对话…' : 'Finding project threads…')
                : threads.length ? (zh ? '选中的对话会收到任务，由该对话的 Agent 写作。' : 'The chosen agent will receive this task.')
                : (zh ? '未找到本项目的 T3 对话，可复制任务到当前对话。' : 'No project threads found. Copy the task to your agent.')}</p>
            <div className="flex justify-end gap-2">
                <button type="button" className={button('quiet')} onClick={close}>{zh ? '取消' : 'Cancel'}</button>
                <button disabled={!choice} type="submit" className={button('primary')}>{choice === 'copy' ? (zh ? '复制任务' : 'Copy task')
                    : choice === 'claude' ? label : (zh ? '发送到对话' : 'Send to conversation')}</button>
            </div>
        </form>
    </div>, document.body);
}
