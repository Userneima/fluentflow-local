// A choice from a short list, drawn the way the rest of the product is: the
// trigger is a secondary button and the choices are menu entries in the same
// floating layer the menus use. The browser's own popup (a <select>) looked
// nothing like the page and could not be styled (owner, 2026-11-30).
//
// Keyboard: Enter, Space, Down or Up opens; Up/Down moves between choices;
// Enter or Space takes one; Tab or Escape closes without changing anything.
// Focus stays on the trigger while the list is open.

import {useEffect, useId, useRef, useState} from 'react';
import {Check, ChevronDown} from 'lucide-react';
import {useDismissable} from '../lib/useDismissable.js';
import {floatingLayer, menuItem, selectTrigger} from '../lib/ui.js';

export const SelectField = ({
    id,
    label,
    value,
    options,
    onChange,
    size = 'md',
    disabled = false,
    className = '',
    menuClassName = '',
}) => {
    const [open, setOpen] = useState(false);
    const [active, setActive] = useState(0);
    const [above, setAbove] = useState(false);
    const wrapperRef = useRef(null);
    const triggerRef = useRef(null);
    const listId = useId();
    const selected = Math.max(0, options.findIndex((option) => option.value === value));
    const current = options[selected] || options[0];
    const wrapperClass = `relative inline-block ${className}`;
    const close = (focusTrigger = false) => {
        setOpen(false);
        if (focusTrigger) triggerRef.current?.focus();
    };
    const listRef = useDismissable(open, () => close(true), {closeOnOutsideClick: true, outsideOf: wrapperRef});

    useEffect(() => {
        if (open) setActive(selected);
        // `selected` is read when the list opens; following it while open would
        // move the highlight under the pointer.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open]);

    const choose = (index) => {
        const option = options[index];
        close(true);
        if (option && option.value !== value) onChange?.(option.value);
    };

    // A choice list near the bottom of the window opens upwards, so the page it
    // belongs to does not have to be scrolled to read it.
    const openList = () => {
        const rect = triggerRef.current?.getBoundingClientRect?.();
        setAbove(!!rect && window.innerHeight - rect.bottom < 300 && rect.top > 300);
        setOpen(true);
    };

    const onKeyDown = (event) => {
        if (disabled) return;
        if (!open) {
            if (['Enter', ' ', 'ArrowDown', 'ArrowUp'].includes(event.key)) {
                event.preventDefault();
                openList();
            }
            return;
        }
        if (event.key === 'ArrowDown') {
            event.preventDefault();
            setActive((index) => Math.min(options.length - 1, index + 1));
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            setActive((index) => Math.max(0, index - 1));
        } else if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            choose(active);
        } else if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            close(true);
        } else if (event.key === 'Tab') {
            close();
        }
    };

    return (
        <span
            ref={(node) => { wrapperRef.current = node; listRef.current = node; }}
            className={wrapperClass}
            onKeyDown={onKeyDown}
        >
            <button
                ref={triggerRef}
                id={id}
                type="button"
                disabled={disabled}
                aria-label={label}
                aria-haspopup="listbox"
                aria-expanded={open}
                aria-controls={open ? listId : undefined}
                className={selectTrigger(size)}
                onClick={() => (open ? close() : openList())}
            >
                <span className="truncate">{current?.label ?? ''}</span>
                <ChevronDown className="size-4 shrink-0 opacity-60" strokeWidth={2.15}/>
            </button>
            {open && (
                <div
                    ref={listRef}
                    id={listId}
                    role="listbox"
                    aria-label={label}
                    className={`absolute left-0 z-50 max-h-72 w-max min-w-full max-w-[22rem] overflow-y-auto p-1 hide-scrollbar ${above ? 'bottom-full mb-1' : 'top-full mt-1'} ${floatingLayer} ${menuClassName}`}
                >
                    {options.map((option, index) => (
                        <button
                            key={option.value}
                            type="button"
                            role="option"
                            aria-selected={option.value === value}
                            className={menuItem('default', index === active)}
                            onMouseEnter={() => setActive(index)}
                            onClick={() => choose(index)}
                        >
                            <span className="flex-1 truncate">{option.label}</span>
                            {option.value === value && <Check className="size-4 shrink-0" strokeWidth={2.15}/>}
                        </button>
                    ))}
                </div>
            )}
        </span>
    );
};

export default SelectField;
