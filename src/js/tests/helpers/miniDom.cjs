// A small DOM for unit tests: elements, attributes, bubbling events, focus and
// the few selector forms the app uses. Markup given to innerHTML is kept as a
// string, never parsed: checks that need a real parser belong in a browser.

const kebab = name => name.replace(/[A-Z]/g, c => `-${c.toLowerCase()}`);
const ENTITIES = { amp: '&', lt: '<', gt: '>', quot: '"' };

function compound(selector) {
    const tests = [];
    const rest = selector.replace(/:not\(([^)]+)\)/g, (_, inner) => { const m = compound(inner); tests.push(el => !m(el)); return ''; });
    for (const [, prefix, name] of rest.matchAll(/([.#]?)([\w-]+)(?![^[]*\])/g)) {
        tests.push(prefix === '.' ? el => el.classList.contains(name)
            : prefix === '#' ? el => el.id === name : el => el.tagName === name.toUpperCase());
    }
    for (const [, name, , value] of rest.matchAll(/\[([\w-]+)(="([^"]*)")?\]/g)) {
        tests.push(el => el.hasAttribute(name) && (value === undefined || el.getAttribute(name) === value));
    }
    return el => tests.every(test => test(el));
}
function matcher(list) {
    // Each path is compound selectors, with '>' kept between parent and child
    const paths = list.split(',').map(path => path.trim().split(/\s+/).map(part => part === '>' ? part : compound(part)));
    const fits = (el, path, i) => {
        if (!el?.attributes || !path[i](el)) return false;
        if (i === 0) return true;
        if (path[i - 1] === '>') return fits(el.parentNode, path, i - 2);
        for (let up = el.parentNode; up?.attributes; up = up.parentNode) if (fits(up, path, i - 1)) return true;
        return false;
    };
    return el => paths.some(path => fits(el, path, path.length - 1));
}

function createDocument() {
    const listeners = new Map();
    class Node {
        constructor() { this.childNodes = []; this.parentNode = null; }
        get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === document.body; }
        contains(other) { for (let n = other; n; n = n.parentNode) if (n === this) return true; return false; }
        remove() {
            if (!this.parentNode) return;
            if (this.contains(document.activeElement)) document.activeElement = document.body;
            this.parentNode.childNodes.splice(this.parentNode.childNodes.indexOf(this), 1);
            this.parentNode = null;
        }
        replaceWith(...nodes) {
            const parent = this.parentNode, old = parent.childNodes, at = old.indexOf(this), after = old.slice(at + 1);
            this.remove();
            parent.childNodes = parent.childNodes.slice(0, at);
            parent.append(...nodes);
            parent.childNodes.push(...after);
        }
    }
    class Text extends Node {
        constructor(text) { super(); this.text = String(text); }
        get textContent() { return this.text; }
    }
    class Element extends Node {
        constructor(tag) {
            super();
            this.tagName = tag.toUpperCase();
            this.attributes = new Map();
            this.listeners = {};
            this.scrollTop = 0;
            this.style = { setProperty(name, value) { this[name] = value; }, removeProperty(name) { delete this[name]; } };
            this.dataset = new Proxy({}, {
                get: (_, key) => this.attributes.get(`data-${kebab(key)}`),
                set: (_, key, value) => { this.setAttribute(`data-${kebab(key)}`, value); return true; },
                has: (_, key) => this.attributes.has(`data-${kebab(key)}`),
                deleteProperty: (_, key) => this.attributes.delete(`data-${kebab(key)}`)
            });
            const classes = () => (this.attributes.get('class') || '').split(/\s+/).filter(Boolean);
            const write = list => this.setAttribute('class', list.join(' '));
            this.classList = {
                contains: name => classes().includes(name),
                add: (...names) => write([...new Set([...classes(), ...names])]),
                remove: (...names) => write(classes().filter(name => !names.includes(name))),
                toggle: (name, on = !classes().includes(name)) => write(on ? [...new Set([...classes(), name])] : classes().filter(c => c !== name)),
                get 0() { return classes()[0]; }
            };
        }
        setAttribute(name, value) { this.attributes.set(name, String(value)); }
        getAttribute(name) { return this.attributes.get(name) ?? null; }
        hasAttribute(name) { return this.attributes.has(name); }
        removeAttribute(name) { this.attributes.delete(name); }
        get children() { return this.childNodes.filter(n => n instanceof Element); }
        get childElementCount() { return this.children.length; }
        get firstElementChild() { return this.children[0] || null; }
        get lastElementChild() { return this.children.at(-1) || null; }
        append(...nodes) {
            for (const item of nodes) {
                const node = item instanceof Node ? item : new Text(item);
                node.remove();
                node.parentNode = this;
                this.childNodes.push(node);
            }
        }
        appendChild(node) { this.append(node); return node; }
        prepend(...nodes) { const old = this.childNodes; this.childNodes = []; this.append(...nodes); this.childNodes.push(...old); }
        replaceChildren(...nodes) { [...this.childNodes].forEach(n => n.remove()); this.append(...nodes); }
        get textContent() { return this.childNodes.map(n => n.textContent).join(''); }
        set textContent(text) { this.replaceChildren(...(text === '' ? [] : [text])); }
        set innerHTML(html) {
            this.html = html;
            this.value = html.replace(/&(\w+);/g, (all, name) => ENTITIES[name] ?? all); // <textarea>
            this.replaceChildren();
        }
        get innerHTML() { return this.html; }
        matches(selector) { return matcher(selector)(this); }
        closest(selector) { for (let n = this; n?.attributes; n = n.parentNode) if (n.matches(selector)) return n; return null; }
        querySelectorAll(selector) {
            const test = matcher(selector), found = [];
            (function walk(el) { for (const child of el.children) { if (test(child)) found.push(child); walk(child); } })(this);
            return found;
        }
        querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
        addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
        dispatch(type, init = {}) {
            const event = { type, target: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; },
                stopPropagation() { this.stopped = true; }, ...init };
            for (let n = this; n?.listeners && !event.stopped; n = n.parentNode) (n.listeners[type] || []).forEach(fn => fn(event));
            return event;
        }
        click() { this.dispatch('click'); }
        focus() { if (this.isConnected && !this.closest('[inert]')) document.activeElement = this; }
        scrollTo({ left = this.scrollLeft, top = this.scrollTop }) { Object.assign(this, { scrollLeft: left, scrollTop: top }); }
        getContext() { return { measureText: text => ({ width: text.length * 8 }) }; }
        getBoundingClientRect() { return { left: 0, top: 0, right: 0, bottom: 0 }; }
    }
    // Properties that mirror an attribute
    for (const [prop, attr = prop] of [['className', 'class'], ['id'], ['href'], ['title'], ['type']]) {
        Object.defineProperty(Element.prototype, prop, {
            get() { return this.getAttribute(attr) || ''; }, set(value) { this.setAttribute(attr, value); }
        });
    }
    for (const prop of ['hidden', 'inert']) {
        Object.defineProperty(Element.prototype, prop, {
            get() { return this.hasAttribute(prop); },
            set(on) { if (on) this.setAttribute(prop, ''); else this.removeAttribute(prop); }
        });
    }
    Object.defineProperty(Element.prototype, 'tabIndex', {
        get() { return this.hasAttribute('tabindex') ? +this.getAttribute('tabindex') : /^(A|BUTTON|INPUT)$/.test(this.tagName) ? 0 : -1; },
        set(value) { this.setAttribute('tabindex', value); }
    });

    const document = {
        createElement: tag => new Element(tag),
        createTextNode: text => new Text(text),
        getElementById: id => document.body.querySelector(`#${id}`),
        querySelector: selector => document.body.querySelector(selector),
        querySelectorAll: selector => document.body.querySelectorAll(selector),
        addEventListener: (type, fn) => listeners.set(type, [...(listeners.get(type) || []), fn]),
        dispatch: (type, event) => (listeners.get(type) || []).forEach(fn => fn(event))
    };
    document.body = new Element('body');
    document.documentElement = new Element('html');
    document.activeElement = document.body;
    return document;
}

module.exports = { createDocument };
