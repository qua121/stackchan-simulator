// As much of a page as the dashboard's scripts use: the real HTML, read into plain objects.
const VOID = new Set(['meta', 'link', 'input', 'br', 'img']);
const camel = (name) => name.replace(/-(\w)/g, (_, c) => c.toUpperCase());

export class Element {
  constructor(tag, attributes = {}) {
    this.tagName = tag.toUpperCase();
    this.attributes = { ...attributes };
    this.childNodes = []; // elements and strings
    this.parentNode = null;
    this.style = { setProperty(name, value) { this[name] = value; } };
    this.dataset = {};
    for (const [name, value] of Object.entries(attributes)) {
      if (name.startsWith('data-')) this.dataset[camel(name.slice(5))] = value;
    }
    this.hidden = 'hidden' in attributes;
    this.disabled = 'disabled' in attributes;
    this.checked = 'checked' in attributes;
    this.name = attributes.name ?? '';
    this.type = attributes.type ?? (tag === 'input' ? 'text' : '');
    this._value = attributes.value ?? '';
    this._listeners = {};
    this._captured = new Set();
    this.rect = { left: 0, top: 0, width: 100, height: 100 };
  }

  // --- tree --- //
  get children() { return this.childNodes.filter((c) => c instanceof Element); }
  get firstChild() { return this.childNodes[0] ?? null; }
  get lastChild() { return this.childNodes.at(-1) ?? null; }
  _insert(at, nodes) {
    for (const node of nodes) if (node instanceof Element) { node.remove(); node.parentNode = this; }
    this.childNodes.splice(at, 0, ...nodes);
  }

  append(...nodes) { this._insert(this.childNodes.length, nodes); }
  prepend(...nodes) { this._insert(0, nodes); }
  appendChild(node) { this.append(node); return node; }
  insertBefore(node, before) { this._insert(before ? this.childNodes.indexOf(before) : this.childNodes.length, [node]); }
  replaceChildren(...nodes) { this.childNodes = []; this.append(...nodes); }
  remove() {
    if (this.parentNode) this.parentNode.childNodes = this.parentNode.childNodes.filter((c) => c !== this);
    this.parentNode = null;
  }

  replaceWith(node) {
    this.parentNode.insertBefore(node, this);
    this.remove();
  }

  get textContent() { return this.childNodes.map((c) => c.textContent ?? c).join(''); }
  set textContent(text) { this.childNodes = text === '' || text === null ? [] : [String(text)]; }
  set innerHTML(html) { this.childNodes = []; if (html) parse(html, this); }

  // --- attributes --- //
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return this.attributes[name] ?? null; }
  get id() { return this.attributes.id ?? ''; }
  get className() { return this.attributes.class ?? ''; }
  set className(value) { this.attributes.class = value; }
  get classList() {
    const all = () => this.className.split(' ').filter(Boolean);
    const contains = (name) => all().includes(name);
    const toggle = (name, on = !contains(name)) => {
      this.className = [...all().filter((c) => c !== name), ...(on ? [name] : [])].join(' ');
    };
    return { contains, toggle, add: (name) => toggle(name, true), remove: (name) => toggle(name, false) };
  }

  // --- finding --- //
  * _all() { for (const child of this.children) { yield child; yield* child._all(); } }
  querySelectorAll(selector) {
    const [, attribute, value] = selector.match(/^\[([\w-]+)(?:="(.*)")?\]$/) ?? [];
    const matches = (el) => {
      if (selector === '*') return true;
      if (attribute) return attribute in el.attributes && (value === undefined || el.attributes[attribute] === value);
      const [, tag, only] = selector.match(/^(\w+)\[value="(.*)"\]$/) ?? [];
      if (tag) return el.tagName === tag.toUpperCase() && el.attributes.value === only;
      if (selector.startsWith('.')) return el.classList.contains(selector.slice(1));
      return el.tagName === selector.toUpperCase();
    };
    return [...this._all()].filter(matches);
  }

  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }

  // --- forms --- //
  get elements() { return [...this._all()].filter((el) => ['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON'].includes(el.tagName)); }
  get min() { return this.attributes.min ?? ''; }
  set min(value) { this.attributes.min = String(value); this.value = this._value; }
  get max() { return this.attributes.max ?? ''; }
  set max(value) { this.attributes.max = String(value); this.value = this._value; }
  get step() { return this.attributes.step ?? ''; }
  set step(value) { this.attributes.step = String(value); }

  get value() {
    if (this.tagName !== 'SELECT') return this._value;
    const options = this.querySelectorAll('option').map((o) => o.attributes.value ?? o._value ?? '');
    return options.includes(this._value) ? this._value : (this._touched ? '' : options[0] ?? '');
  }

  set value(value) {
    this._touched = true;
    this._value = String(value);
    if (this.type !== 'range') return;
    // A slider only takes what it can show: within its ends, and on a step
    const min = Number(this.min || 0), max = Number(this.max || 100), step = Number(this.step || 1);
    let number = Number.parseFloat(this._value);
    if (Number.isNaN(number)) number = (min + max) / 2;
    number = Math.max(min, Math.min(max, number));
    number = min + Math.round((number - min) / step) * step;
    if (number > max + 1e-9) number -= step;
    this._value = String(Number(number.toFixed(6)));
  }

  // --- events --- //
  addEventListener(type, listener) { (this._listeners[type] ??= []).push(listener); }
  /** What a person or the browser does. Returns the event. */
  fire(type, more = {}) {
    const event = { type, target: this, preventDefault() { this.prevented = true; }, ...more };
    if (!this.disabled) for (const listener of this._listeners[type] ?? []) listener(event);
    return event;
  }

  click() { this.fire('click'); }
  focus() { this.focused = true; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  /** Move a slider, tick a box, choose or type. */
  enter(value) {
    if (typeof value === 'boolean') this.checked = value;
    else this.value = value;
    this.fire('input');
    this.fire('change');
  }

  getBoundingClientRect() { return this.rect; }
  setPointerCapture(id) { this._captured.add(id); }
  hasPointerCapture(id) { return this._captured.has(id); }
}

function parse(html, root) {
  let at = root;
  const token = /<!--[\s\S]*?-->|<!doctype[^>]*>|<(script|style)\b[^>]*>[\s\S]*?<\/\1>|<(\/?)([\w-]+)([^>]*)>|([^<]+)/gi;
  for (const [, , closing, tag, attributes, text] of html.matchAll(token)) {
    if (text !== undefined) {
      if (text.trim()) at.append(text);
    } else if (tag && closing) {
      while (at !== root && at.tagName !== tag.toUpperCase()) at = at.parentNode;
      at = at.parentNode ?? root;
    } else if (tag) {
      const pairs = [...attributes.matchAll(/([\w-]+)(?:="([^"]*)")?/g)].map(([, name, value]) => [name, value ?? '']);
      const el = new Element(tag, Object.fromEntries(pairs));
      if (tag === 'option' && !('value' in el.attributes)) el._value = null;
      at.append(el);
      if (!VOID.has(tag)) at = el;
    }
  }
  for (const el of root.querySelectorAll('option')) if (el._value === null) el._value = el.textContent;
}

export class Document extends Element {
  constructor(html) {
    super('document');
    parse(html, this);
  }

  get documentElement() { return this.querySelector('html'); }
  getElementById(id) { return [...this._all()].find((el) => el.id === id) ?? null; }
  createElement(tag) { return new Element(tag); }
  createElementNS(_, tag) { return new Element(tag); }
}
