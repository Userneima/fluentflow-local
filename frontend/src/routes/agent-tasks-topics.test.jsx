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
        .mockResolvedValueOnce(reply({threads:[{id:'picked',title:'My thread',model:'Codex'}]}))
        .mockResolvedValueOnce(reply({...state, stage:'提取知识点 1/3'}))
        .mockResolvedValueOnce(reply({topics:[{...state, url, count:0}]}));
    const confirm = vi.fn(async () => true);
    show(confirm);
    fireEvent.click(await screen.findByText('生成总笔记'));
    await screen.findByText('My thread');
    expect(screen.getByText('发送到对话').disabled).toBe(true);
    expect(screen.getByText(/3 篇/)).toBeTruthy();
    fireEvent.click(screen.getByText('My thread'));
    fireEvent.click(screen.getByText('发送到对话'));
    expect(await screen.findByText('提取知识点 1/3')).toBeTruthy();
    expect(JSON.parse(api.mock.calls[2][1].body)).toEqual({title, revision:'rev',writer:'agent',thread:'picked'});
    expect((await screen.findByRole('link', {}, {timeout:5000})).getAttribute('href')).toBe(url);
    expect(screen.queryByText('生成总笔记')).toBeNull();
}, 7000);

it('keeps the published link while offering an update and respects cancel', async () => {
    api.mockResolvedValue(reply({topics:[{...state,url}]}));
    const confirm = vi.fn(async () => false);
    show(confirm);
    fireEvent.click(await screen.findByText('更新总笔记 · 3 条新增'));
    expect(screen.getByRole('link').getAttribute('href')).toBe(url);
    expect(await screen.findByText(/追加/)).toBeTruthy();
    fireEvent.click(screen.getByText('取消'));
    expect(api.mock.calls.every(([,opts]) => !opts.body)).toBe(true);
});

it('keeps the old document accessible after a failed update', async () => {
    api.mockResolvedValue(reply({topics:[{...state,url,error:'核对失败'}]}));
    show(vi.fn());
    expect(await screen.findByText('核对失败')).toBeTruthy();
    expect(screen.getByRole('link').getAttribute('href')).toBe(url);
    expect(screen.getByText('重试')).toBeTruthy();
});

it('waits for a pasted task and only selects the subscription explicitly', async () => {
    const writeText = vi.fn();
    Object.defineProperty(navigator,'clipboard',{value:{writeText}, configurable:true});
    api.mockResolvedValueOnce(reply({topics:[state]})).mockResolvedValueOnce(reply({threads:[]}))
        .mockResolvedValueOnce(reply({...state,run:'abc',instruction:'task',waiting:'审查'}));
    show(vi.fn());
    fireEvent.click(await screen.findByText('生成总笔记'));
    await screen.findByText(/未找到本项目/);
    fireEvent.click(screen.getByText(/复制任务到其他/));
    fireEvent.click(screen.getByRole('button',{name:'复制任务'}));
    expect(await screen.findByText(/等待 Agent/)).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith('task');
    expect(JSON.parse(api.mock.calls[2][1].body)).toEqual({title,revision:'rev',writer:'agent'});
});

it('offers a reminder even with an empty queue and never sends on view or cancel', async () => {
    const additions = Array.from({length:10}, (_,i) => ({title:`Clip ${i}`, studied:true}));
    api.mockResolvedValueOnce(reply({topics:[{...state, count:10, remind:true, studied_count:10, additions}]}))
        .mockResolvedValueOnce(reply({threads:[]}));
    render(<TopicCards groups={[]} allJobs={[{task_id:'x', study_topic:{title}}]} selected={[]} zh/>);
    await screen.findByText(/已学完 10 条新笔记/);
    expect(screen.queryByRole('checkbox')).toBeNull();
    fireEvent.click(screen.getByText('生成总笔记'));
    await screen.findByText(/Clip 9 · 已学完/);
    fireEvent.click(screen.getByText('取消'));
    expect(api.mock.calls.every(([,options]) => !options.method)).toBe(true);
});
