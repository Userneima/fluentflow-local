// @vitest-environment jsdom

// Choosing from a short list without the browser's own popup, written from the
// requirements (owner, 2026-11-30: every select in the product looks like the
// rest of the product):
//   - The trigger shows the chosen label; the other choices are not on the page
//     until it is opened.
//   - Clicking a choice reports its value once and closes; the current choice is
//     the one marked selected.
//   - Enter, Space or an arrow opens it; arrows move, Enter takes; Escape closes
//     without reporting anything.
//   - A disabled control does not open.

import {afterEach, describe, expect, it, vi} from 'vitest';
import {cleanup, fireEvent, render, screen} from '@testing-library/react';
import SelectField from './SelectField.jsx';

const OPTIONS = [
    {value: 'p', label: '正文'},
    {value: 'h2', label: '一级标题'},
    {value: 'h3', label: '二级标题'},
];

const renderField = (props = {}) => {
    const onChange = vi.fn();
    render(
        <SelectField label="文本样式" value="p" options={OPTIONS} onChange={onChange} {...props}/>,
    );
    return {onChange, trigger: screen.getByRole('button', {name: '文本样式'})};
};

afterEach(cleanup);

describe('choosing with a click', () => {
    it('shows the chosen label and hides the other choices until opened', () => {
        renderField();
        expect(screen.getByRole('button', {name: '文本样式'}).textContent).toContain('正文');
        expect(screen.queryByRole('option', {name: '一级标题'})).toBeNull();
    });

    it('reports the choice once and closes', () => {
        const {onChange, trigger} = renderField();
        fireEvent.click(trigger);
        fireEvent.click(screen.getByRole('option', {name: '二级标题'}));
        expect(onChange).toHaveBeenCalledTimes(1);
        expect(onChange).toHaveBeenCalledWith('h3');
        expect(screen.queryByRole('option', {name: '一级标题'})).toBeNull();
        expect(trigger.getAttribute('aria-expanded')).toBe('false');
    });

    it('marks the choice that is chosen now', () => {
        const {trigger} = renderField({value: 'h2'});
        fireEvent.click(trigger);
        expect(screen.getByRole('option', {name: '一级标题'}).getAttribute('aria-selected')).toBe('true');
        expect(screen.getByRole('option', {name: '正文'}).getAttribute('aria-selected')).toBe('false');
    });
});

describe('choosing from the keyboard', () => {
    it('Enter opens, Down moves, Enter takes the one under the highlight', () => {
        const {onChange, trigger} = renderField();
        fireEvent.keyDown(trigger, {key: 'Enter'});
        fireEvent.keyDown(trigger, {key: 'ArrowDown'});
        fireEvent.keyDown(trigger, {key: 'Enter'});
        expect(onChange).toHaveBeenCalledWith('h2');
        expect(trigger.getAttribute('aria-expanded')).toBe('false');
    });

    it('Escape closes without reporting anything', () => {
        const {onChange, trigger} = renderField();
        fireEvent.keyDown(trigger, {key: 'ArrowDown'});
        fireEvent.keyDown(screen.getByRole('listbox'), {key: 'Escape'});
        expect(onChange).not.toHaveBeenCalled();
        expect(screen.queryByRole('option', {name: '正文'})).toBeNull();
    });

    it('arrows work while the focus sits on a choice', () => {
        const {onChange, trigger} = renderField();
        fireEvent.click(trigger);
        const first = screen.getByRole('option', {name: '正文'});
        fireEvent.keyDown(first, {key: 'ArrowDown'});
        fireEvent.keyDown(first, {key: 'Enter'});
        expect(onChange).toHaveBeenCalledWith('h2');
    });

    it('Tab leaves and closes the list', () => {
        const {trigger} = renderField();
        fireEvent.click(trigger);
        fireEvent.keyDown(trigger, {key: 'Tab'});
        expect(screen.queryByRole('option', {name: '正文'})).toBeNull();
    });
});

describe('a disabled control', () => {
    it('does not open', () => {
        const {trigger} = renderField({disabled: true});
        expect(trigger.disabled).toBe(true);
        fireEvent.click(trigger);
        expect(screen.queryByRole('option', {name: '正文'})).toBeNull();
    });
});

describe('near the bottom of the window', () => {
    it('opens upwards so the choices stay in view', () => {
        vi.spyOn(HTMLButtonElement.prototype, 'getBoundingClientRect').mockReturnValue({
            top: 700, bottom: 740, left: 0, right: 160, width: 160, height: 40,
        });
        const {trigger} = renderField();
        fireEvent.click(trigger);
        expect(screen.getByRole('listbox').className).toContain('bottom-full');
    });
});
