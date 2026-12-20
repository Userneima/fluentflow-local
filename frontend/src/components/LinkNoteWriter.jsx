import {useEffect, useState} from 'react';
import {useApi} from '../app/shared.jsx';
import SelectField from './SelectField.jsx';

export function useLinkWriter(zh) {
    const {linkWriter} = useApi();
    const [info,setInfo] = useState(null);
    const [busy,setBusy] = useState(false);
    const [error,setError] = useState('');
    useEffect(() => {
        if (!linkWriter) return;
        let live = true;
        linkWriter().then((data) => { if (live) setInfo(data.can_bind === false && !data.writer ? {...data, writer:'configured'} : data); })
            .catch(() => { if (live) setError(zh ? '读不到写作设置，请刷新。' : 'Refresh to load writer settings.'); });
        return () => { live = false; };
    }, [linkWriter,zh]);
    const change = async (writer) => {
        if (!writer || busy) return;
        setBusy(true);
        try { setInfo(await linkWriter(writer)); setError(''); }
        catch (e) { setError(e.message); }
        finally { setBusy(false); }
    };
    const name = info?.writer === 'codex' ? 'Codex' : info?.writer === 'claude' ? 'Claude' : '';
    return {info, name, busy, error, change, zh, transcriptOnly:info?.writer === 'transcript', required:!!linkWriter && (!info?.writer || busy)};
}

export function LinkNoteWriter({state}) {
    const {info, name, busy, error, change, zh} = state;
    const options = [
        ...(!info?.writer ? [{value:'', label:zh ? '选择写作者' : 'Choose a writer'}] : []),
        {value:'codex', label:'Codex · ChatGPT'},
        ...(info?.claude || info?.writer === 'claude' ? [{value:'claude',label:zh ? 'Claude · 订阅' : 'Claude subscription'}] : []),
        {value:'configured', label:zh ? '使用已配置的模型' : 'Use configured model'},
        {value:'transcript', label:zh ? '只要转录稿' : 'Transcript only'},
    ];
    return <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 text-[13px]">
        <div className="min-w-0 flex-1 basis-52">
            <div className="font-semibold">{zh ? '链接笔记' : 'Notes from links'}</div>
            <p className="mt-1 leading-5 text-[#676970] dark:text-white/70">{busy ? (zh ? '正在检查本机登录…' : 'Checking local login…')
                : name ? (zh ? `每条链接由 ${name} 单独写，互不共享对话。失联时保留转录，不换模型。` : `One fresh ${name} session per link. No fallback.`)
                : state.transcriptOnly ? (zh ? '只转录链接里的内容，不生成笔记。' : 'Transcribe links without generating notes.')
                : info?.writer ? (zh ? '使用常规笔记模型和备用设置。' : 'Use the standard model and fallback.')
                : (zh ? '选一次，以后自动使用。可以交给本机 Agent、用常规模型，或只要转录稿。' : 'Choose once. Change later in note settings.')}</p>
        </div>
        {info?.can_bind === false ? <span>{zh ? '请在运行服务的电脑上切换' : 'Change on the host computer'}</span> : <SelectField id="link-writer" size="md" label={zh ? '链接笔记写作者' : 'Link note writer'} value={info?.writer || ''}
            options={options} disabled={busy || !info} onChange={change} className="w-full sm:w-48"/>}
        {error && <p className="w-full text-red-600" role="alert">{error}</p>}
    </div>;
}
