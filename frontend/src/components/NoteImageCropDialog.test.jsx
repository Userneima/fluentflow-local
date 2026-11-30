// @vitest-environment jsdom

// Cropping a note's screenshot from the dialog, written from the requirements:
//   - Opening reads the picture and the region the note currently cites; the
//     picture is shown whole and 完成 waits until it is there. A failed read
//     says why and offers 重试.
//   - Dragging on the picture draws a box; dragging inside the box moves it.
//     The whole picture is what the dialog opens with, and a press inside it
//     starts a new box (a picture-whole box cannot be moved).
//     完成 sends that box as fractions of the picture.
//   - The address written back follows how the note wrote it: a path under this
//     app gets the service's URL, a bare file name gets its file name.
//   - 恢复整图 resets the box; 完成 then sends no box (`null`).
//   - While the service is cutting, the dialog stays, 完成 is disabled and says
//     正在裁剪. A failed cut keeps the box and offers 重试.
//   - Esc and 取消 close without changing anything.

import {afterEach, beforeEach, describe, expect, it, vi} from 'vitest';
import {act, cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';

vi.mock('../app/shared.jsx', () => ({apiFetch: vi.fn()}));

import {apiFetch} from '../app/shared.jsx';
import NoteImageCropDialog from './NoteImageCropDialog.jsx';

const IMAGE = '/jobs/t1/artifacts/frame?file=note_0003.jpg';
const CROP_FILE = 'note_0003_crop_ab12cd34.jpg';
const CROP_URL = `/jobs/t1/artifacts/frame?file=${CROP_FILE}`;
const SRC = IMAGE;

const payload = (overrides = {}) => ({
    ok: true,
    task_id: 't1',
    file: 'note_0003.jpg',
    url: IMAGE,
    width: 1280,
    height: 720,
    box: null,
    ...overrides,
});

const answer = (body, {ok = true, status = 200} = {}) => ({
    ok,
    status,
    json: async () => body,
});

const rendered = {left: 0, top: 0, width: 400, height: 225, right: 400, bottom: 225, x: 0, y: 0, toJSON: () => ({})};

const renderDialog = (props = {}) => {
    const onApply = vi.fn();
    const onClose = vi.fn();
    const view = render(
        <NoteImageCropDialog
            lang="zh"
            taskId="t1"
            apiBase=""
            src={SRC}
            alt="图"
            onApply={onApply}
            onClose={onClose}
            {...props}
        />,
    );
    return {onApply, onClose, ...view};
};

const waitForImage = async () => {
    await waitFor(() => expect(screen.getByRole('img')).toBeTruthy());
};

const drag = (from, to) => {
    const stage = screen.getByTestId('note-crop-stage');
    fireEvent.pointerDown(stage, {clientX: from.x, clientY: from.y, button: 0, pointerId: 1});
    fireEvent.pointerMove(stage, {clientX: to.x, clientY: to.y, pointerId: 1});
    fireEvent.pointerUp(stage, {clientX: to.x, clientY: to.y, pointerId: 1});
};

const postCall = () => apiFetch.mock.calls.find(([, init]) => init?.method === 'POST');

beforeEach(() => {
    apiFetch.mockReset();
    vi.spyOn(HTMLImageElement.prototype, 'getBoundingClientRect').mockReturnValue(rendered);
});

afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
});

describe('opening the crop dialog', () => {
    it('shows 正在读取图片… until the picture is here, then the picture and 完成', async () => {
        apiFetch.mockResolvedValue(answer(payload()));
        renderDialog();
        expect(screen.getByText('正在读取图片…')).toBeTruthy();
        expect(screen.getByRole('button', {name: '完成'}).disabled).toBe(true);
        await waitForImage();
        expect(screen.getByRole('img').getAttribute('src')).toBe(IMAGE);
        expect(screen.getByRole('button', {name: '完成'}).disabled).toBe(false);
        expect(screen.getByText('裁剪图片')).toBeTruthy();
    });

    it('says why the picture could not be read, and 重试 reads it again', async () => {
        apiFetch
            .mockResolvedValueOnce(answer({detail: '这张截图不在这个任务里'}, {ok: false, status: 404}))
            .mockResolvedValueOnce(answer(payload()));
        renderDialog();
        expect(await screen.findByText('这张截图不在这个任务里')).toBeTruthy();
        expect(screen.queryByRole('img')).toBeNull();
        fireEvent.click(screen.getByRole('button', {name: '重试'}));
        await waitForImage();
        expect(apiFetch).toHaveBeenCalledTimes(2);
    });
});

describe('choosing the part to keep', () => {
    it('sends the dragged box as fractions, and writes back the URL for an address src', async () => {
        apiFetch.mockImplementation((url, init) => Promise.resolve(init?.method === 'POST'
            ? answer({ok: true, file: CROP_FILE, url: CROP_URL})
            : answer(payload())));
        const {onApply} = renderDialog();
        await waitForImage();
        drag({x: 40, y: 22.5}, {x: 240, y: 135});
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(onApply).toHaveBeenCalledWith(CROP_URL));
        const body = JSON.parse(postCall()[1].body);
        expect(body.src).toBe(SRC);
        expect(body.box[0]).toBeCloseTo(0.1, 5);
        expect(body.box[1]).toBeCloseTo(0.1, 5);
        expect(body.box[2]).toBeCloseTo(0.6, 5);
        expect(body.box[3]).toBeCloseTo(0.6, 5);
    });

    it('writes back the file name for a bare file name src', async () => {
        apiFetch.mockImplementation((url, init) => Promise.resolve(init?.method === 'POST'
            ? answer({ok: true, file: CROP_FILE, url: CROP_URL})
            : answer(payload())));
        const {onApply} = renderDialog({src: 'note_0003.jpg'});
        await waitForImage();
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(onApply).toHaveBeenCalledWith(CROP_FILE));
        // No drag: the whole picture is what is kept, and that is sent as no box.
        expect(JSON.parse(postCall()[1].body).box).toBeNull();
    });

    it('拖动框内 moves the box instead of drawing a new one', async () => {
        apiFetch.mockImplementation((url, init) => Promise.resolve(init?.method === 'POST'
            ? answer({ok: true, file: CROP_FILE, url: CROP_URL})
            : answer(payload({box: [0.1, 0.1, 0.6, 0.6]}))));
        const {onApply} = renderDialog();
        await waitForImage();
        const box = screen.getByTestId('note-crop-box');
        fireEvent.pointerDown(box, {clientX: 100, clientY: 50, button: 0, pointerId: 2});
        fireEvent.pointerMove(screen.getByTestId('note-crop-stage'), {clientX: 140, clientY: 72.5, pointerId: 2});
        fireEvent.pointerUp(screen.getByTestId('note-crop-stage'), {clientX: 140, clientY: 72.5, pointerId: 2});
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(onApply).toHaveBeenCalled());
        const body = JSON.parse(postCall()[1].body);
        expect(body.box[0]).toBeCloseTo(0.2, 5);
        expect(body.box[1]).toBeCloseTo(0.2, 5);
        expect(body.box[2]).toBeCloseTo(0.7, 5);
        expect(body.box[3]).toBeCloseTo(0.7, 5);
    });

    it('starts a new box when the drag begins inside the whole-picture selection', async () => {
        apiFetch.mockImplementation((url, init) => Promise.resolve(init?.method === 'POST'
            ? answer({ok: true, file: CROP_FILE, url: CROP_URL})
            : answer(payload())));
        const {onApply} = renderDialog();
        await waitForImage();
        const box = screen.getByTestId('note-crop-box');
        fireEvent.pointerDown(box, {clientX: 40, clientY: 22.5, button: 0, pointerId: 3});
        fireEvent.pointerMove(screen.getByTestId('note-crop-stage'), {clientX: 240, clientY: 135, pointerId: 3});
        fireEvent.pointerUp(screen.getByTestId('note-crop-stage'), {clientX: 240, clientY: 135, pointerId: 3});
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(onApply).toHaveBeenCalledWith(CROP_URL));
        const body = JSON.parse(postCall()[1].body);
        expect(body.box[0]).toBeCloseTo(0.1, 5);
        expect(body.box[1]).toBeCloseTo(0.1, 5);
        expect(body.box[2]).toBeCloseTo(0.6, 5);
        expect(body.box[3]).toBeCloseTo(0.6, 5);
    });

    it('恢复整图 resets the box, and 完成 then sends no box', async () => {
        apiFetch.mockImplementation((url, init) => Promise.resolve(init?.method === 'POST'
            ? answer({ok: true, file: 'note_0003.jpg', url: IMAGE})
            : answer(payload({box: [0.1, 0.1, 0.6, 0.6]}))));
        const {onApply} = renderDialog();
        await waitForImage();
        fireEvent.click(screen.getByRole('button', {name: '恢复整图'}));
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(onApply).toHaveBeenCalledWith(IMAGE));
        expect(JSON.parse(postCall()[1].body).box).toBeNull();
    });

    it('offers 恢复整图 only when a region is chosen', async () => {
        apiFetch.mockResolvedValue(answer(payload({box: [0.1, 0.1, 0.6, 0.6]})));
        renderDialog();
        await waitForImage();
        expect(screen.getByRole('button', {name: '恢复整图'})).toBeTruthy();
        cleanup();
        apiFetch.mockResolvedValue(answer(payload()));
        renderDialog();
        await waitForImage();
        expect(screen.queryByRole('button', {name: '恢复整图'})).toBeNull();
    });
});

describe('cutting', () => {
    it('disables 完成 and says 正在裁剪… while the service works', async () => {
        let resolvePost;
        apiFetch.mockImplementation((url, init) => (init?.method === 'POST'
            ? new Promise((resolve) => { resolvePost = resolve; })
            : Promise.resolve(answer(payload()))));
        renderDialog();
        await waitForImage();
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        await waitFor(() => expect(screen.getByRole('button', {name: /正在裁剪/}).disabled).toBe(true));
        expect(screen.getByRole('button', {name: '取消'}).disabled).toBe(true);
        await act(async () => { resolvePost(answer({ok: true, file: CROP_FILE, url: CROP_URL})); });
    });

    it('keeps the box and the dialog when the cut fails, and 重试 sends it again', async () => {
        apiFetch.mockImplementation((url, init) => {
            if (init?.method !== 'POST') return Promise.resolve(answer(payload()));
            return Promise.resolve(apiFetch.mock.calls.filter(([, i]) => i?.method === 'POST').length === 1
                ? answer({detail: {message: '原图暂时读不到'}}, {ok: false, status: 500})
                : answer({ok: true, file: CROP_FILE, url: CROP_URL}));
        });
        const {onApply} = renderDialog();
        await waitForImage();
        drag({x: 40, y: 22.5}, {x: 240, y: 135});
        fireEvent.click(screen.getByRole('button', {name: '完成'}));
        expect(await screen.findByText('原图暂时读不到')).toBeTruthy();
        expect(screen.queryByRole('img')).toBeTruthy();
        expect(screen.getByTestId('note-crop-box')).toBeTruthy();
        fireEvent.click(screen.getByRole('button', {name: '重试'}));
        await waitFor(() => expect(onApply).toHaveBeenCalledWith(CROP_URL));
        expect(JSON.parse(apiFetch.mock.calls.filter(([, i]) => i?.method === 'POST').at(-1)[1].body).box[0]).toBeCloseTo(0.1, 5);
    });
});

describe('leaving without a change', () => {
    it('取消 closes without calling the service', async () => {
        apiFetch.mockResolvedValue(answer(payload()));
        const {onClose} = renderDialog();
        await waitForImage();
        fireEvent.click(screen.getByRole('button', {name: '取消'}));
        expect(onClose).toHaveBeenCalledTimes(1);
        expect(postCall()).toBeUndefined();
    });

    it('Escape closes without calling the service', async () => {
        apiFetch.mockResolvedValue(answer(payload()));
        const {onClose} = renderDialog();
        await waitForImage();
        fireEvent.keyDown(screen.getByRole('dialog'), {key: 'Escape'});
        expect(onClose).toHaveBeenCalledTimes(1);
        expect(postCall()).toBeUndefined();
    });
});
