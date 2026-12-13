import {useCallback, useEffect, useRef, useState} from 'react';
import {taskIdForJob as idOf} from './agent-tasks-jobs.js';
import {API_BASE, apiFetch} from '../app/shared.jsx';

async function request(body) {
    const response = await apiFetch(`${API_BASE}/study-topics`, body ? {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : {cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || String(response.status));
    return data;
}

export function useTopicNotes(groups, confirm, zh) {
    const [states, setStates] = useState(new Map());
    const [error, setError] = useState('');
    const [starting, setStarting] = useState('');
    const serial = useRef(0);
    const refresh = useCallback(async () => {
        const id = ++serial.current;
        try {
            const {topics} = await request();
            if (id !== serial.current) return;
            setStates(new Map(topics.map((t) => [t.title,t])));
            setError('');
        } catch {
            if (id === serial.current) setError(zh ? '总笔记状态读取失败' : 'Could not load topic notes');
        }
    }, [zh]);
    const titles = JSON.stringify(groups.map((g) => [g.title, g.jobs.map(idOf).sort()]));
    useEffect(() => {
        if (titles === '[]') return;
        refresh();
        window.addEventListener('focus', refresh);
        return () => { window.removeEventListener('focus',refresh); };
    }, [titles,refresh]);
    const running = [...states.values()].some((item) => item.stage);
    useEffect(() => {
        if (!running) return;
        const timer = setInterval(refresh, 2500);
        return () => clearInterval(timer);
    }, [running, refresh]);

    const start = async (item) => {
        if (starting || running || !item.count) return;
        const {title, count, revision, url} = item;
        const label = url ? (zh ? '更新总笔记' : 'Update note') : (zh ? '生成总笔记' : 'Generate note');
        const message = zh
            ? `用本机登录的 Claude 订阅整理这个主题的 ${count} 篇${url ? '新增' : ''}笔记，包含已学完的，排除已跳过的，不受当前筛选影响。\n${url ? '同时读取飞书现稿，核对后追加到原文，保留已有内容。' : '核对后保存到飞书「我的文档库」。'}不改变学习状态。`
            : `Use the signed-in Claude subscription for ${count} notes across this topic, including completed clips and excluding skipped ones, regardless of filters. ${url ? 'Read the current document and append to it.' : 'Save to My Document Library in Feishu.'} Study status stays unchanged.`;
        if (!await confirm({title: `${label} · ${title}`, message, confirmLabel: label})) return;
        setStarting(title);
        serial.current++;
        try {
            const state = await request({title,revision});
            setStates((items) => new Map(items).set(title,state));
            setError('');
        } catch (err) {
            await refresh();
            setError(err.message);
        } finally { setStarting(''); }
    };
    return {states, error, starting, running, refresh, start};
}
