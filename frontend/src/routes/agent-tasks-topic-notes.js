import {useCallback, useEffect, useRef, useState} from 'react';
import {taskIdForJob as idOf} from './agent-tasks-jobs.js';
import {API_BASE, apiFetch, isStudiedJob} from '../app/shared.jsx';

async function request(body) {
    const response = await apiFetch(`${API_BASE}/study-topics`, body ? {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    } : {cache:'no-store'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || String(response.status));
    return data;
}

export function useTopicNotes(groups, confirm, zh, allJobs) {
    const [states, setStates] = useState(new Map());
    const [error, setError] = useState('');
    const [starting, setStarting] = useState('');
    const [dialog,setDialog] = useState(null);
    const [manual,setManual] = useState('');
    const [copied,setCopied] = useState('');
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
    // The last clip leaves the visible queue on completion. Keep watching its
    // topic even when no unstudied clips remain.
    const titles = JSON.stringify(allJobs
        ? allJobs.filter((job) => job.study_topic?.title).map((job) => [
            idOf(job), job.study_topic.title, isStudiedJob(job), !!job.metadata?.study_skipped,
            job.status, job.updated_at,
        ])
        : groups.map((g) => [g.title, g.jobs.map(idOf).sort()]));
    useEffect(() => {
        if (titles === '[]') {
            serial.current++;
            setStates(new Map());
            return;
        }
        refresh();
        window.addEventListener('focus', refresh);
        return () => { window.removeEventListener('focus',refresh); };
    }, [titles,refresh]);
    const running = [...states.values()].some((item) => item.stage);
    const waiting = [...states.values()].some((item) => item.waiting);
    useEffect(() => {
        if (!running && !waiting) return;
        const timer = setInterval(refresh, 2500);
        return () => clearInterval(timer);
    }, [running, waiting, refresh]);

    const copy = async (item) => {
        try {
            await navigator.clipboard.writeText(item.instruction);
            setCopied(item.run);
        } catch { setManual(item.run); }
    };
    const submit = async (item, choice, chosen) => {
        if (starting || (running && choice !== 'cancel')) return;
        const {title, revision} = item;
        if (choice === 'cancel' && !await confirm({title:zh ? '取消这次写作？' : 'Cancel writing?',
            message:zh ? '保留本机草稿，后续回复将不再写入飞书。' : 'Keep drafts and reject late replies.'})) return;
        setDialog(null);
        const payload = choice === 'cancel' ? {title,cancel:item.run}
            : {title,revision,writer:choice === 'claude' ? 'claude' : 'agent',thread:chosen?.id};
        setStarting(title);
        serial.current++;
        try {
            const state = await request(payload);
            if (choice === "copy" && state.instruction) await copy(state);
            setStates((items) => new Map(items).set(title,state));
            setError('');
        } catch (err) {
            await refresh();
            setError(err.message);
        } finally { setStarting(''); }
    };
    return {states, error, starting, running, refresh, dialog, setDialog, submit, copy, copied, manual};
}
