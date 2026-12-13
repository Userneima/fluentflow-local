// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import {LinkNoteWriter, useLinkWriter} from './LinkNoteWriter.jsx';

const writer = vi.hoisted(() => vi.fn());
vi.mock('../app/shared.jsx', () => ({useApi:() => ({linkWriter:writer})}));
function Panel() {
    const state = useLinkWriter(true);
    return <LinkNoteWriter state={state}/>;
}
afterEach(() => { cleanup(); writer.mockReset(); });

it('remembers the selected agent and keeps it if the next login fails', async () => {
    let saved = '';
    writer.mockImplementation(async (next) => {
        if (next === 'claude') throw new Error('offline');
        if (next) saved = next;
        return {writer:saved, claude:true};
    });
    render(<Panel/>);
    await screen.findByText(/选一次/);
    fireEvent.click(screen.getByRole('button',{name:'链接笔记写作者'}));
    fireEvent.click(await screen.findByText('Codex · ChatGPT'));
    await screen.findByText(/每条链接由 Codex/);
    cleanup();
    render(<Panel/>);
    await screen.findByText(/每条链接由 Codex/);
    fireEvent.click(screen.getByRole('button',{name:'链接笔记写作者'}));
    fireEvent.click(await screen.findByText('Claude · 订阅'));
    await screen.findByText('offline');
    expect(screen.getByText(/每条链接由 Codex/)).toBeTruthy();
});

it('lets a remote device continue with the standard writer before local binding', async () => {
    writer.mockResolvedValue({writer:'', can_bind:false});
    render(<Panel/>);
    await screen.findByText(/使用常规笔记模型/);
    expect(screen.queryByRole('button',{name:'链接笔记写作者'})).toBeNull();
});
