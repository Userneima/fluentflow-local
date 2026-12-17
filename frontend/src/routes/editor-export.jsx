// The note pane's 「导出」 menu: the note into the user's Obsidian vault
// (backend/core/obsidian_export.py; the vault is picked once when there are
// several, then remembered), or to Notion through the user's own agent, which
// has the Notion connection FluentFlow does not (backend/core/notion_export.py):
// the item copies the sentence to paste to it. The agent records the page it
// made after the editor opened, so the menu asks the service for it each time
// it opens.
import {useState} from 'react';
import {createPortal} from 'react-dom';
import {Download} from 'lucide-react';
import {DropdownMenu} from '../app/DropdownMenu.jsx';
import {useApi} from '../app/shared.jsx';
import {copyToClipboard} from '../lib/clipboard.js';
import {useDismissable} from '../lib/useDismissable.js';
import {button, floatingLayer, optionCard} from '../lib/ui.js';

// What to paste to the agent; it names the task so the agent finds it.
export const notionAsk = (title, taskId) => `用 FluentFlow 把笔记《${title}》导出到我的 Notion（任务 ${taskId}）。`;

const VaultDialog = ({zh, vaults, onPick, onCancel}) => {
    const dialogRef = useDismissable(true, onCancel, {closeOnOutsideClick: true, trapFocus: true});
    return createPortal(
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-black/45 p-6 backdrop-blur-sm">
            <div ref={dialogRef} role="dialog" aria-modal="true" aria-labelledby="vault-dialog-title" data-testid="obsidian-vault-dialog"
                className={`w-full max-w-md overflow-hidden ${floatingLayer}`}>
                <div className="px-6 pb-3 pt-5">
                    <h2 id="vault-dialog-title" className="font-headline text-[16px] font-extrabold text-[#111111] dark:text-white">
                        {zh ? '导出到哪个 Obsidian 库' : 'Which Obsidian vault'}
                    </h2>
                    <p className="mt-1 text-[13px] font-medium text-[#666] dark:text-white/60">
                        {zh ? '笔记和截图放进库里的 FluentFlow 文件夹，以后都用这个库，设置里可以换。' : 'The note and its screenshots go in the vault\'s FluentFlow folder. Later exports use it too; change it in the settings.'}
                    </p>
                </div>
                <div className="flex max-h-[50vh] flex-col gap-2 overflow-y-auto px-6 pb-3">
                    {vaults.map((vault) => (
                        <button key={vault.path} type="button" data-testid="obsidian-vault-option" onClick={() => onPick(vault.path)} className={optionCard(false)}>
                            <span className="min-w-0">
                                <span className="block text-[14px] font-bold text-[#111111] dark:text-white">{vault.name}</span>
                                <span className="block truncate text-[12px] font-medium text-[#85868c] dark:text-white/55" title={vault.path}>{vault.path}</span>
                            </span>
                        </button>
                    ))}
                </div>
                <div className="flex justify-end px-6 pb-5 pt-1">
                    <button type="button" onClick={onCancel} className={button('secondary', 'md')}>{zh ? '取消' : 'Cancel'}</button>
                </div>
            </div>
        </div>,
        document.body,
    );
};

const NoteExportMenu = ({lang, result, title, saving, showToast}) => {
    const zh = lang === 'zh';
    const {exportObsidian, getJob} = useApi();
    const [busy, setBusy] = useState(false);
    const [vaults, setVaults] = useState(null);
    const taskId = result?.task_id || '';
    const [recordedUrl, setRecordedUrl] = useState(null);
    const notionUrl = recordedUrl ?? (result?.notion_export?.url || '');
    const refreshNotionUrl = () => {
        getJob(taskId).then((job) => setRecordedUrl(job?.result?.notion_export?.url || ''), () => {});
    };

    const toObsidian = async (vault) => {
        setVaults(null);
        setBusy(true);
        try {
            const done = await exportObsidian(taskId, vault);
            showToast(zh ? `已写进 Obsidian 库「${done.vault_name}」` : `Written to the Obsidian vault "${done.vault_name}"`);
            // Open the note where it now is: that is what the user came for.
            window.location.assign(done.obsidian_uri);
        } catch (error) {
            const detail = error?.payload?.detail;
            if (detail?.code === 'choose_vault' && Array.isArray(detail.vaults)) setVaults(detail.vaults);
            else showToast(error?.message || (zh ? '没导出成功' : 'Export failed'), false);
        } finally {
            setBusy(false);
        }
    };
    const toNotion = async () => {
        const copied = await copyToClipboard(notionAsk(title, taskId));
        showToast(copied
            ? (zh ? '已复制，粘贴给你的 agent，它用自己的 Notion 连接建页面' : 'Copied: paste it to your agent, which makes the page with its Notion connection')
            : (zh ? '没复制上，对你的 agent 说：把这篇笔记导出到 Notion' : 'Copy failed: ask your agent to export this note to Notion'), copied);
    };
    const items = [
        {label: 'Obsidian', onClick: () => toObsidian()},
        {label: zh ? 'Notion（交给 agent）' : 'Notion (through your agent)', onClick: toNotion},
        ...(notionUrl ? [{label: zh ? '打开 Notion 页面' : 'Open the Notion page', icon: 'open_in_new', onClick: () => window.open(notionUrl, '_blank', 'noopener')}] : []),
    ];
    return (
        <>
            <DropdownMenu
                trigger={(
                    <button
                        type="button"
                        data-testid="note-export"
                        onClick={refreshNotionUrl}
                        disabled={busy || saving || !taskId}
                        title={saving ? (zh ? '你刚改的还在保存，存好再导出' : 'Your last edit is still saving') : (zh ? '导出到 Obsidian 或 Notion' : 'Export to Obsidian or Notion')}
                        className={button('secondary', 'sm')}
                    >
                        <Download className="size-4" strokeWidth={2.15}/>
                        {busy ? (zh ? '导出中' : 'Exporting') : (zh ? '导出' : 'Export')}
                    </button>
                )}
                items={items}
            />
            {vaults && <VaultDialog zh={zh} vaults={vaults} onPick={toObsidian} onCancel={() => setVaults(null)}/>}
        </>
    );
};

export default NoteExportMenu;
