import {useState} from 'react';
import {useApi} from '../app/shared.jsx';
import {useDismissable} from '../lib/useDismissable.js';
import {button, floatingLayer} from '../lib/ui.js';
import {taskIdForJob} from './agent-tasks-jobs.js';

export function folderItems(job, lang, manage) {
    if (!job.result?.output_folder?.path || !manage) return [];
    return [
        {label: lang === 'zh' ? '改名' : 'Rename', disabled: !!job.activity?.busy, onClick: () => manage({job})},
        {label: lang === 'zh' ? '重新定位文件夹' : 'Locate folder', disabled: !!job.activity?.busy, onClick: () => manage({job, locate: true})},
    ];
}

export function FolderDialog({job, lang, locate, onClose, reload}) {
    const zh = lang === 'zh';
    const {updateRecord} = useApi();
    const path = job.result.output_folder.path;
    const [name, setName] = useState(job.metadata?.record_name || path.split(/[\\/]/).at(-1));
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const ref = useDismissable(true, () => { if (!busy) onClose(); }, {trapFocus: true, closeOnOutsideClick: true});
    const save = async (event) => {
        event.preventDefault();
        if (busy) return;
        setBusy(true);
        try {
            const answer = await updateRecord(taskIdForJob(job), 'output-folder/manage', locate ? {locate: true} : {name: name.trim()});
            if (answer.ok) await reload({full: true});
            onClose();
        } catch (err) { setError(err.message); setBusy(false); }
    };
    return <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/45 p-5">
        <form ref={ref} onSubmit={save} role="dialog" aria-modal="true" aria-labelledby="folder-heading" className={`w-full max-w-md space-y-4 p-5 ${floatingLayer}`}>
            <h2 id="folder-heading" className="text-[16px] font-bold">{locate ? (zh ? '重新定位产出文件夹' : 'Locate output folder') : (zh ? '改记录和产出文件的名字' : 'Rename record and outputs')}</h2>
            <p className="break-all text-[12px] text-[#676970] dark:text-white/70">{path}</p>
            {!locate && <input aria-label={zh ? '新名称' : 'New name'} className="w-full rounded-[10px] border border-[#dedada] bg-transparent px-3 py-2 text-[14px]" value={name} onChange={(e) => setName(e.target.value)}/>}
            <p className="text-[13px] leading-6">{locate ? (zh ? '选择移走后的整个文件夹。会核对记录标记，不移动文件。' : 'Select the moved folder. Its task marker will be verified.')
                : (zh ? '同时修改文件夹、剪后或压缩视频、笔记（含复习和历史版本）、字幕、转录稿和剪辑表的名称。原片和截图保留原名。外部链接可能需要更新。' : 'Renames the folder and generated media, notes (including reviews and history), subtitles, transcript and cut list. Originals and screenshots keep their names. External links may break.')}</p>
            {error && <p role="alert" className="break-words text-[13px] text-red-600">{error}</p>}
            <div className="flex justify-end gap-2">
                <button type="button" disabled={busy} onClick={onClose} className={button()}>{zh ? '取消' : 'Cancel'}</button>
                <button type="submit" disabled={busy || (!locate && !name.trim())} className={button('primary')}>{locate ? (zh ? '选择文件夹' : 'Choose folder') : (zh ? '确认改名' : 'Rename')}</button>
            </div>
        </form>
    </div>;
}
