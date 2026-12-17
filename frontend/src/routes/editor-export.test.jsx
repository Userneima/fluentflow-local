// @vitest-environment jsdom

// The note pane's 「导出」 menu (editor-export.jsx): Obsidian writes through the
// service and asks for the vault only when the service says there are several;
// Notion hands the user a sentence for their agent.
import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import NoteExportMenu, {notionAsk} from './editor-export.jsx';

const exportObsidian = vi.fn();
const getJob = vi.fn();
const copied = [];

vi.mock('../app/shared.jsx', () => ({useApi: () => ({exportObsidian, getJob})}));
vi.mock('../lib/clipboard.js', () => ({copyToClipboard: async (text) => { copied.push(text); return true; }}));

const refused = (detail) => Object.assign(new Error(detail.message), {payload: {detail}});
const showToast = vi.fn();
const mount = (result = {task_id: 't1'}) => render(
    <NoteExportMenu lang="zh" result={result} title="课程一" saving={false} showToast={showToast}/>,
);
const pick = (label) => {
    fireEvent.click(screen.getByTestId('note-export'));
    fireEvent.click(screen.getByRole('menuitem', {name: label}));
};

beforeEach(() => {
    exportObsidian.mockReset();
    getJob.mockReset();
    getJob.mockResolvedValue({result: {task_id: 't1'}});
    showToast.mockReset();
    copied.length = 0;
});
afterEach(cleanup);

describe('the note export menu', () => {
    it('writes into the vault the service picks, and says which', async () => {
        exportObsidian.mockResolvedValue({vault_name: '我的库', obsidian_uri: 'obsidian://open?path=x'});
        mount();
        pick('Obsidian');
        await waitFor(() => expect(showToast).toHaveBeenCalledWith('已写进 Obsidian 库「我的库」'));
        expect(exportObsidian).toHaveBeenCalledTimes(1);
        expect(exportObsidian).toHaveBeenCalledWith('t1', undefined);
        expect(screen.queryByTestId('obsidian-vault-dialog')).toBeNull();
    });

    it('asks which vault when there are several, then exports to the one picked', async () => {
        exportObsidian.mockRejectedValueOnce(refused({
            code: 'choose_vault', message: '选一个库',
            vaults: [{path: '/v/a', name: 'a'}, {path: '/v/b', name: 'b'}],
        }));
        exportObsidian.mockResolvedValueOnce({vault_name: 'b', obsidian_uri: 'obsidian://open?path=y'});
        mount();
        pick('Obsidian');
        const options = await screen.findAllByTestId('obsidian-vault-option');
        expect(options.map((option) => option.textContent)).toEqual(['a/v/a', 'b/v/b']);
        expect(showToast).not.toHaveBeenCalled();
        fireEvent.click(options[1]);
        await waitFor(() => expect(exportObsidian).toHaveBeenLastCalledWith('t1', '/v/b'));
        await waitFor(() => expect(showToast).toHaveBeenCalledWith('已写进 Obsidian 库「b」'));
        expect(screen.queryByTestId('obsidian-vault-dialog')).toBeNull();
    });

    it('shows the service\'s reason when the export is refused otherwise', async () => {
        exportObsidian.mockRejectedValue(refused({code: 'no_vault', message: '这台电脑上没找到 Obsidian 的库'}));
        mount();
        pick('Obsidian');
        await waitFor(() => expect(showToast).toHaveBeenCalledWith('这台电脑上没找到 Obsidian 的库', false));
        expect(screen.queryByTestId('obsidian-vault-dialog')).toBeNull();
    });

    it('copies the sentence for the agent for Notion, naming the note and task', async () => {
        mount();
        pick('Notion（交给 agent）');
        await waitFor(() => expect(copied).toEqual([notionAsk('课程一', 't1')]));
        expect(copied[0]).toContain('课程一');
        expect(copied[0]).toContain('t1');
        expect(exportObsidian).not.toHaveBeenCalled();
    });

    it('offers to open the Notion page once one was recorded', () => {
        getJob.mockResolvedValue({result: {task_id: 't1', notion_export: {url: 'https://www.notion.so/abc'}}});
        mount({task_id: 't1', notion_export: {url: 'https://www.notion.so/abc'}});
        fireEvent.click(screen.getByTestId('note-export'));
        expect(screen.getByRole('menuitem', {name: '打开 Notion 页面'})).toBeTruthy();
    });

    it('finds the page the agent recorded after the editor opened', async () => {
        getJob.mockResolvedValue({result: {task_id: 't1', notion_export: {url: 'https://www.notion.so/new'}}});
        mount();
        fireEvent.click(screen.getByTestId('note-export'));
        expect(getJob).toHaveBeenCalledWith('t1');
        expect(await screen.findByRole('menuitem', {name: '打开 Notion 页面'})).toBeTruthy();
    });

    it('waits for an unsaved edit before exporting', () => {
        render(<NoteExportMenu lang="zh" result={{task_id: 't1'}} title="课程一" saving showToast={showToast}/>);
        expect(screen.getByTestId('note-export').disabled).toBe(true);
    });
});
