// Node 22 and later have a `localStorage` of their own, unusable without
// --localstorage-file, and it takes the place of the one a page in jsdom would
// have (which this jsdom build does not provide either), so `localStorage`
// was undefined in every page test. Where the test runs as a page, it gets the
// browser's behaviour with nothing kept between test files.
if (typeof window !== 'undefined') {
    const items = new Map();
    const storage = {
        get length() { return items.size; },
        key: (index) => [...items.keys()][index] ?? null,
        getItem: (key) => (items.has(String(key)) ? items.get(String(key)) : null),
        setItem: (key, value) => { items.set(String(key), String(value)); },
        removeItem: (key) => { items.delete(String(key)); },
        clear: () => { items.clear(); },
    };
    Object.defineProperty(globalThis, 'localStorage', {value: storage, configurable: true, writable: true});
    Object.defineProperty(window, 'localStorage', {value: storage, configurable: true, writable: true});
    Object.defineProperty(globalThis, 'sessionStorage', {value: storage, configurable: true, writable: true});
}
