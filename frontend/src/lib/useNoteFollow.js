import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {alsoAt, matchRows, normalizeRows, noteSections, rowHolds, sectionAt, spanProgress} from './noteFollow.js';
import {noteReadingStorage, readReadingPlace, writeReadingPlace} from './noteReadingPlace.js';

// The editor page's side of the note following playback (decision 6.37,
// on in every editor, decision 6.56). Reads the section times every POLL_MS while
// the note is open, and asks the service to match whatever has no time (an
// older note, a heading renamed here, an earlier try that failed): the
// service waits for typing to stop, backs off after a failure and ignores a
// repeated ask, so asking on every look is safe. Works out the section
// playing on each tick of the player, stored only when it changes, like the
// transcript's sentence. A section whose time was clicked stays the one
// highlighted while the time is inside its spans, even where another
// section's span starts at the same second. Sections that draw on the moment
// only through another span (the recap at the end of a meeting) are listed in
// `alsoKeys`: marked lightly, never scrolled to.

export const POLL_MS = 20000;
// How finely the place inside the section playing is reported: the note is
// moved at most this many times while one section plays.
export const PROGRESS_STEPS = 50;
const ASK = new Set(['missing', 'partial', 'failed']);

export const useNoteFollow = ({enabled, taskId, noteReady, markdown, playingCut, hasMedia, clock, apiFetch, apiBase, seek, onFindOriginal, canFind}) => {
    const [table, setTable] = useState(null);
    const [following, setFollowing] = useState(true);
    const [activeKey, setActiveKey] = useState(null);
    // Joined with spaces so an unchanged list is the same string and the
    // editor is not redrawn on every tick of the player.
    const [alsoJoined, setAlsoJoined] = useState('');
    const [revealToken, setRevealToken] = useState(0);
    // How far into the section playing the talk is (0 to 1, in steps of
    // 1/PROGRESS_STEPS), so the note scrolls through a long section too.
    const [progress, setProgress] = useState(0);
    const pinnedRef = useRef(null);
    const activeRef = useRef(null);

    useEffect(() => {
        setTable(null);
        setActiveKey(null);
        activeRef.current = null;
        setAlsoJoined('');
        // The note was left scrolled away from the playback: it opens at the
        // reader's own place and follows again when they ask (decision 5.63).
        setFollowing(readReadingPlace(noteReadingStorage(), taskId)?.following ?? true);
        pinnedRef.current = null;
    }, [taskId]);

    useEffect(() => {
        if (!enabled || !taskId || !noteReady) return undefined;
        let stopped = false;
        let timer = null;
        const url = `${apiBase}/jobs/${encodeURIComponent(taskId)}/note/section-times`;
        const read = async () => {
            let status = null;
            try {
                const response = await apiFetch(url);
                if (response.ok) status = await response.json();
            } catch (_) { /* tried again on the next look */ }
            // Switched off in the settings (wanted false): nothing is asked
            // (2026-12-04 review, A7).
            if (!stopped && status && status.wanted !== false && ASK.has(status.state)) {
                // Refused in the read-only preview, which shows what is stored.
                try {
                    const response = await apiFetch(url, {method: 'POST'});
                    if (response.ok) status = await response.json();
                } catch (_) { /* the editor works without the times */ }
            }
            if (stopped) return;
            if (status) setTable(status);
            timer = window.setTimeout(read, POLL_MS);
        };
        read();
        return () => { stopped = true; if (timer) window.clearTimeout(timer); };
    }, [enabled, taskId, noteReady, apiBase, apiFetch]);

    // The times are on one file; shown only while that file is playing.
    const onPlayingFile = table?.timeline === 'debreath_media' ? playingCut : table?.timeline ? !playingCut : false;
    const rows = useMemo(
        // With note following turned off in the settings, times already stored
        // stop being used too: no highlight, no scrolling (decision 6.106).
        () => (enabled && hasMedia && onPlayingFile && table?.wanted !== false ? normalizeRows(table?.sections) : []),
        [enabled, hasMedia, onPlayingFile, table],
    );
    // The rows whose section is in the note as it is now (a renamed heading's
    // row is not, until the service matches it again).
    const sections = useMemo(() => (rows.length ? noteSections(markdown) : []), [rows, markdown]);
    const foundIds = useMemo(() => [...matchRows(rows, sections).values()].map((row) => row.id).sort().join(' '), [rows, sections]);
    const foundRows = useMemo(() => {
        const ids = new Set(foundIds.split(' '));
        return rows.filter((row) => ids.has(row.id));
    }, [rows, foundIds]);

    useEffect(() => {
        if (!foundRows.length) { setActiveKey(null); activeRef.current = null; setAlsoJoined(''); setProgress(0); return undefined; }
        const update = (time) => {
            const pinned = foundRows.find((row) => row.id === pinnedRef.current);
            let key = null;
            if (pinned && rowHolds(pinned, time)) key = pinned.id;
            else {
                pinnedRef.current = null;
                key = sectionAt(time, foundRows, rows);
            }
            if (key) {
                activeRef.current = key;
                setActiveKey((previous) => (previous === key ? previous : key));
            }
            const share = spanProgress(foundRows.find((row) => row.id === activeRef.current), time);
            if (share !== null) {
                const step = Math.floor(share * PROGRESS_STEPS) / PROGRESS_STEPS;
                setProgress((previous) => (previous === step ? previous : step));
            }
            const also = alsoAt(time, foundRows, activeRef.current).join(' ');
            setAlsoJoined((previous) => (previous === also ? previous : also));
        };
        update(clock.get());
        return clock.subscribe(update);
    }, [clock, foundRows, rows]);

    // Set while following is off only because the reader went into the note's
    // text: leaving it follows again (owner, 2026-11-19).
    const followingRef = useRef(following);
    followingRef.current = following;
    const editPausedRef = useRef(false);
    const pause = useCallback(() => {
        editPausedRef.current = false;
        setFollowing((value) => (value ? false : value));
    }, []);
    const pauseForEdit = useCallback(() => {
        if (followingRef.current) editPausedRef.current = true;
        setFollowing((value) => (value ? false : value));
    }, []);
    const leaveEdit = useCallback(() => {
        if (!editPausedRef.current) return;
        editPausedRef.current = false;
        setFollowing(true);
    }, []);
    // A header click need not move the editor. Keep an existing reading
    // position, but never invent one just because playback started.
    const rememberSwitch = useCallback((on) => {
        const storage = noteReadingStorage();
        const place = readReadingPlace(storage, taskId);
        if (place && place.following !== on) writeReadingPlace(storage, taskId, {...place, following: on});
    }, [taskId]);
    const resume = useCallback(() => {
        rememberSwitch(true);
        editPausedRef.current = false;
        setFollowing(true);
        setRevealToken((value) => value + 1);
    }, [rememberSwitch]);
    const seekSection = useCallback((seconds, rowId) => {
        if (rowId) {
            pinnedRef.current = rowId;
            activeRef.current = rowId;
            setActiveKey(rowId);
        }
        seek(seconds);
        resume();
    }, [seek, resume]);

    const alsoKeys = useMemo(() => (alsoJoined ? alsoJoined.split(' ') : []), [alsoJoined]);
    const available = foundRows.length > 0;
    // A note an agent wrote has no times yet and the settings still ask for
    // them (decision 6.106): the page says whom it is waiting for, instead of
    // showing nothing where the switch would be.
    const waitingForAgent = enabled && !!table && table.wanted !== false
        && table.executor === 'agent' && ASK.has(table.state);
    const wanted = table?.wanted !== false;
    return {
        available,
        aligning: enabled && wanted && !available && table?.state === 'aligning',
        waitingForAgent,
        // Why there are no times, when a try failed.
        failedReason: enabled && wanted && !available && !waitingForAgent && table?.state === 'failed' ? (table.error || '') : '',
        following,
        activeKey,
        alsoKeys,
        toggle: () => {
            if (!following) return resume();
            rememberSwitch(false);
            pause();
        },
        resume,
        editorProps: enabled ? {rows, activeKey, alsoKeys, following, revealToken, progress, onSeek: seekSection, onFindOriginal, canFind, onUserScroll: pause, onUserEdit: pauseForEdit, onEditLeave: leaveEdit} : null,
    };
};
