// @vitest-environment jsdom
import {afterEach, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import TopicCards from './agent-tasks-topics.jsx';

const api = vi.hoisted(() => vi.fn());
vi.mock('../app/shared.jsx', async () => ({...await vi.importActual('../app/shared.jsx'), apiFetch:api}));
const title = '学习方法';
const url = 'https://my.feishu.cn/docx/abc';
const state = {title, count:3, revision:'rev'};
const reply = (data) => ({ok:true, json:async () => data});
const show = (confirm) => render(<TopicCards groups={[{title, jobs:[{task_id:'x'}]}]}
    selected={[]} zh lesson={() => null} confirm={confirm}/>);
afterEach(() => {cleanup();api.mockReset();});

it('creates only after confirmation, renders progress and reads back the new link', async () => {
    api.mockResolvedValueOnce(reply({topics:[state]}))
        .mockResolvedValueOnce(reply({...state, stage:'提取知识点 1/3'}))
        .mockResolvedValueOnce(reply({topics:[{...state, url, count:0}]}));
    const confirm = vi.fn(async () => true);
    show(confirm);
    fireEvent.click(await screen.findByText('生成总笔记'));
    expect(await screen.findByText('提取知识点 1/3')).toBeTruthy();
    expect(confirm.mock.calls[0][0].message).toContain('3 篇');
    expect(JSON.parse(api.mock.calls[1][1].body)).toEqual({title, revision:'rev'});
    expect((await screen.findByRole('link', {}, {timeout:5000})).getAttribute('href')).toBe(url);
    expect(screen.queryByText('生成总笔记')).toBeNull();
}, 7000);

it('keeps the published link while offering an update and respects cancel', async () => {
    api.mockResolvedValue(reply({topics:[{...state,url}]}));
    const confirm = vi.fn(async () => false);
    show(confirm);
    fireEvent.click(await screen.findByText('更新总笔记 · 3 条新增'));
    expect(screen.getByRole('link').getAttribute('href')).toBe(url);
    expect(confirm.mock.calls[0][0].message).toContain('追加');
    expect(api).toHaveBeenCalledTimes(1);
});

it('keeps the old document accessible after a failed update', async () => {
    api.mockResolvedValue(reply({topics:[{...state,url,error:'核对失败'}]}));
    show(vi.fn());
    expect(await screen.findByText('核对失败')).toBeTruthy();
    expect(screen.getByRole('link').getAttribute('href')).toBe(url);
    expect(screen.getByText('重试')).toBeTruthy();
});
