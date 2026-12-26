// What the list, sheet and filter panel tests need on top of miniDom: a few more
// DOM methods, and a context to load the app's modules into.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createDocument } = require('./miniDom.cjs');

const JS = path.join(__dirname, '..', '..');

function createUiDocument() {
    const document = createDocument();
    const proto = Object.getPrototypeOf(document.createElement('div'));
    const define = (name, value) => { if (!(name in proto)) proto[name] = value; };
    define('insertBefore', function (node, before) {
        node.remove();
        const at = before ? this.childNodes.indexOf(before) : this.childNodes.length;
        node.parentNode = this;
        this.childNodes.splice(at, 0, node);
        return node;
    });
    define('after', function (node) {
        const siblings = this.parentNode.childNodes;
        this.parentNode.insertBefore(node, siblings[siblings.indexOf(this) + 1]);
    });
    define('blur', function () { if (document.activeElement === this) document.activeElement = document.body; });
    if (!('nextElementSibling' in proto)) Object.defineProperty(proto, 'nextElementSibling', {
        get() { const all = this.parentNode.children; return all[all.indexOf(this) + 1] || null; }
    });
    if (!('parentElement' in proto)) Object.defineProperty(proto, 'parentElement', { get() { return this.parentNode; } });
    return document;
}

/** A context with these [file, module name] pairs loaded in order, over the given globals. */
function load(files, globals) {
    const Motion = { ping() {}, openPopup() {}, revealRows() {}, unfold() {} };
    const context = vm.createContext({ console, Intl, URL, Motion, ...globals });
    for (const [file, name] of files) {
        vm.runInContext(`${fs.readFileSync(path.join(JS, file), 'utf8')}\nthis.${name} = ${name};`, context);
    }
    return context;
}

/** Date fixed at an instant, for `new Date()` and `Date.now()`. */
function fixedDate(iso) {
    const now = Date.parse(iso);
    return class extends Date {
        constructor(...args) { super(...(args.length ? args : [now])); }
        static now() { return now; }
    };
}

module.exports = { createUiDocument, load, fixedDate };
