"""Extract interactive elements from a web page via Playwright.

Waits for SPA hydration, then collects forms, buttons, and nav links — including
open Shadow DOM and same-origin iframes — into a PageExtraction with stable
selectors the executor can act on.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field, asdict
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class FormField:
    """A single input/select/textarea in a form."""
    tag: str                        # input, select, textarea
    type: str = "text"# text, email, number, date, password, etc.
    name: str = ""# name attribute
    id: str = ""# id attribute
    label: str = ""# associated <label> text
    placeholder: str = ""# placeholder text
    required: bool = False
    options: list[str] = field(default_factory=list)  # <select> labels, or radio/checkbox group values
    aria_label: str = ""
    value: str = ""# current/default value
    selector: str = ""# stable CSS selector to target this field
    option_labels: list[str] = field(default_factory=list)  # radio/checkbox groups: visible label per option
    multiple: bool = False          # checkbox group (several values may be chosen)


@dataclass
class InteractiveElement:
    """A high-level interactive element on the page."""
    kind: str                       # "form", "button", "link", "widget"
    text: str = ""# visible text / label
    action: str = ""# form action URL, link href, etc.
    method: str = ""# GET/POST for forms
    fields: list[FormField] = field(default_factory=list)  # for forms
    selector: str = ""# stable CSS selector to target this element
    context: str = ""# surrounding text for context
    aria_label: str = ""
    element_index: int = -1         # index in the extraction for stable reference
    heading: str = ""# nearest heading / legend for a form
    form_id: str = ""# id attribute of the form
    form_name: str = ""# name attribute of the form
    has_submit: bool = True         # False for forms without a submit button (live widgets)


@dataclass
class PageExtraction:
    """Everything interactive we found on a page."""
    url: str
    title: str
    description: str = ""
    elements: list[InteractiveElement] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def find_forms(self) -> list[InteractiveElement]:
        """Get all form elements."""
        return [e for e in self.elements if e.kind == "form"]

    def find_buttons(self) -> list[InteractiveElement]:
        """Get all button elements."""
        return [e for e in self.elements if e.kind == "button"]

    def find_links(self) -> list[InteractiveElement]:
        """Get all link elements."""
        return [e for e in self.elements if e.kind == "link"]


# --- JavaScript extraction scripts ---
# These are injected into the page to extract interactive elements.
# They handle Shadow DOM by recursively traversing shadowRoots.

EXTRACT_JS = r"""
() => {
    const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'SVG']);
    const SR_ONLY = /(^|[\s_-])(visually-?hidden|sr-only|screen-reader-text|sronly)($|[\s_-])/i;
    const HONEYPOT = /(^|[\s_-])(hp|honeypot|honey-pot|hpot)($|[\s_-])/i;
    const NON_FIELD_TYPES = new Set(['submit', 'button', 'reset', 'image']);

    function norm(s) { return (s || '').replace(/\s+/g, ' ').trim(); }

    function classOf(el) { return (el.getAttribute && el.getAttribute('class')) || ''; }

    // Not rendered / hidden from assistive tech (display:none variants, aria-hidden)
    function isHiddenNode(el) {
        if (el.getAttribute('aria-hidden') === 'true' || el.hidden) return true;
        const cs = getComputedStyle(el);
        return cs.display === 'none' || cs.visibility === 'hidden';
    }

    // Text of a node the way a person reads it: skips hidden and sr-only
    // duplicates, and puts a space between block-level children so adjacent
    // blocks never fuse into one word.
    function textOf(node, includeSr, skip, joined) {
        if (node.nodeType === 3) return node.nodeValue;
        if (node.nodeType !== 1 || node === skip) return '';
        if (SKIP_TAGS.has(node.tagName.toUpperCase())) return '';
        if (isHiddenNode(node)) return '';
        if (!includeSr && SR_ONLY.test(classOf(node))) return '';
        const tag = node.tagName.toUpperCase();
        if (tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return '';
        if (tag === 'IMG') return node.getAttribute('alt') || '';
        const cs = getComputedStyle(node);
        // children of a gapless flex row sit edge to edge, like inline text
        const flexRow = cs.display.endsWith('flex') && !cs.flexDirection.startsWith('column')
            && !(parseFloat(cs.columnGap) > 0);
        let out = '';
        node.childNodes.forEach(c => { out += textOf(c, includeSr, skip, flexRow); });
        const d = cs.display;
        // inline-level boxes (inline, inline-block, ...) flow into their neighbours
        return (joined || d.startsWith('inline') || d === 'contents') ? out : ' ' + out + ' ';
    }

    function readText(el, skip) {
        return norm(textOf(el, false, skip)) || norm(textOf(el, true, skip));
    }

    function idsText(ids) {
        return norm((ids || '').split(/\s+/).map(id => {
            const t = id ? document.getElementById(id) : null;
            return t ? readText(t) : '';
        }).join(' '));
    }

    // Accessible name: aria-label > aria-labelledby > rendered text > title
    function accessibleName(el) {
        return norm(el.getAttribute('aria-label'))
            || idsText(el.getAttribute('aria-labelledby'))
            || readText(el)
            || norm(el.getAttribute('title'));
    }

    // Cut at a word boundary, never mid-word
    function clip(s, max) {
        if (s.length <= max) return s;
        const cut = s.slice(0, max);
        const sp = cut.lastIndexOf(' ');
        return (sp > max * 0.5 ? cut.slice(0, sp) : cut).replace(/[\s,;:.\-·]+$/, '') + '…';
    }

    function attrQuote(v) { return String(v).replace(/(["\\])/g, '\\$1'); }

    // Helper: build a stable selector for an element
    function stableSelector(el, scope) {
        if (el.id) return '#' + CSS.escape(el.id);
        if (el.getAttribute('data-testid')) return `[data-testid="${attrQuote(el.getAttribute('data-testid'))}"]`;
        const tag = el.tagName.toLowerCase();
        if (el.getAttribute('name') && (tag === 'input' || tag === 'select' || tag === 'textarea')) {
            const own = `${tag}[name="${attrQuote(el.getAttribute('name'))}"]`;
            return scope ? `${scope} ${own}` : own;
        }

        // Build a path-based selector
        const parts = [];
        let current = el;
        while (current && current !== document.body && parts.length < 5) {
            let selector = current.tagName.toLowerCase();
            if (current.id) {
                selector = '#' + CSS.escape(current.id);
                parts.unshift(selector);
                break;
            }
            const parent = current.parentElement;
            if (parent) {
                const siblings = Array.from(parent.children).filter(c => c.tagName === current.tagName);
                if (siblings.length > 1) {
                    const idx = siblings.indexOf(current) + 1;
                    selector += `:nth-of-type(${idx})`;
                }
            }
            parts.unshift(selector);
            current = parent;
        }
        return parts.join('> ');
    }

    // Helper: get context heading near an element (legacy, coarse)
    function getContext(el) {
        let current = el.parentElement;
        let depth = 0;
        while (current && depth < 6) {
            const heading = current.querySelector('h1, h2, h3, h4');
            if (heading) {
                const text = norm(heading.textContent);
                if (text.length <= 80) return text;
            }
            current = current.parentElement;
            depth++;
        }
        return '';
    }

    // Closest heading for a form: inside it, else the last one before it, else a legend
    function formHeading(root, form) {
        const inner = form.querySelector('h1, h2, h3, h4, h5, h6');
        if (inner) return readText(inner);
        let best = null;
        root.querySelectorAll('h1, h2, h3, h4, h5, h6').forEach(h => {
            if (h.contains(form)) return;
            if (h.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING) best = h;
        });
        if (best) return readText(best);
        const lg = form.querySelector('legend');
        return lg ? readText(lg) : '';
    }

    // A field a user can actually reach: rendered, not a honeypot
    function isUsable(el, container) {
        if (el.getClientRects().length === 0) return false;
        for (let n = el; n && n !== container && n.nodeType === 1; n = n.parentElement) {
            if (n.getAttribute('aria-hidden') === 'true') return false;
            if (HONEYPOT.test(classOf(n))) return false;
        }
        if (el.getAttribute('tabindex') === '-1') {
            const r = el.getBoundingClientRect();
            if (r.right < 0 || r.bottom < 0 || r.width <= 1 || r.height <= 1) return false;
        }
        return true;
    }

    // Label for a single field
    function getLabel(el) {
        if (el.labels && el.labels.length > 0) {
            const t = readText(el.labels[0], el);
            if (t) return t;
        }
        if (el.id) {
            const label = document.querySelector(`label[for="${attrQuote(el.id)}"]`);
            if (label) { const t = readText(label, el); if (t) return t; }
        }
        const parentLabel = el.closest('label');
        if (parentLabel) {
            const t = readText(parentLabel, el);
            if (t) return t;
        }
        return norm(el.getAttribute('aria-label'))
            || idsText(el.getAttribute('aria-labelledby'));
    }

    function commonAncestor(els) {
        let a = els[0].parentElement;
        while (a && !els.every(e => a.contains(e))) a = a.parentElement;
        return a;
    }

    // Question/legend a radio or checkbox group answers
    function groupLabel(inputs, boundary) {
        const first = inputs[0];
        const fs = first.closest('fieldset');
        if (fs && fs.querySelector('legend')) return readText(fs.querySelector('legend'));
        const grp = first.closest('[role="radiogroup"], [role="group"]');
        if (grp) {
            const n = norm(grp.getAttribute('aria-label')) || idsText(grp.getAttribute('aria-labelledby'));
            if (n) return n;
        }
        let c = commonAncestor(inputs);
        for (let i = 0; c && c !== boundary && i < 4; i++, c = c.parentElement) {
            const n = norm(c.getAttribute('aria-label')) || idsText(c.getAttribute('aria-labelledby'));
            if (n) return n;
            const p = c.previousElementSibling;
            if (p && p.matches('p, span, div, legend, label, strong, h1, h2, h3, h4, h5, h6')) {
                const t = readText(p);
                if (t) return clip(t, 160);
            }
        }
        return '';
    }

    function optionOf(input) {
        const label = getLabel(input);
        const value = input.getAttribute('value');
        return { value: value !== null && value !== '' ? value : label, label: label || value || '' };
    }

    // Turn a form's controls into fields. Radio/checkbox controls sharing a
    // name collapse into ONE field that carries every option.
    function buildFields(controls, scope, boundary) {
        const fields = [];
        const groups = new Map();
        controls.forEach((el) => {
            try {
                const tag = el.tagName.toLowerCase();
                if (!['input', 'select', 'textarea'].includes(tag)) return;
                const elType = (el.getAttribute('type') || el.type || 'text').toLowerCase();
                const elName = el.getAttribute('name') || '';
                if (NON_FIELD_TYPES.has(elType)) return;
                if (elType === 'hidden') {
                    if (elName) fields.push({
                        tag, type: 'hidden', name: elName, id: el.getAttribute('id') || '',
                        label: '', placeholder: '', required: false, options: [], option_labels: [],
                        multiple: false, aria_label: '', value: el.getAttribute('value') || '',
                        selector: stableSelector(el, scope)
                    });
                    return;
                }
                if (!isUsable(el, boundary)) return;

                if ((elType === 'radio' || elType === 'checkbox') && elName) {
                    const key = elType + ':' + elName;
                    if (!groups.has(key)) {
                        const g = { type: elType, name: elName, inputs: [], field: null };
                        groups.set(key, g);
                        fields.push(g);
                    }
                    groups.get(key).inputs.push(el);
                    return;
                }

                const options = [];
                if (tag === 'select') {
                    el.querySelectorAll('option').forEach(opt => {
                        if (opt.disabled) return;
                        const label = norm(opt.textContent);
                        const val = opt.hasAttribute('value') ? opt.getAttribute('value') : label;
                        if (val === '' || !label) return;   // placeholder
                        if (!options.includes(label)) options.push(label);
                    });
                }
                fields.push({
                    tag,
                    type: elType,
                    name: elName,
                    id: el.getAttribute('id') || '',
                    label: getLabel(el),
                    placeholder: el.getAttribute('placeholder') || '',
                    required: el.hasAttribute('required') || el.getAttribute('aria-required') === 'true',
                    options: options.slice(0, 40),
                    option_labels: [],
                    multiple: false,
                    aria_label: el.getAttribute('aria-label') || '',
                    value: '',
                    selector: stableSelector(el, scope)
                });
            } catch (fieldErr) { /* skip malformed field */ }
        });

        return fields.map((f) => {
            if (!f.inputs) return f;
            const opts = f.inputs.map(optionOf);
            const nameSel = `input[name="${attrQuote(f.name)}"][type="${f.type}"]`;
            return {
                tag: 'input',
                type: f.type,
                name: f.name,
                id: '',
                label: f.inputs.length === 1 && f.type === 'checkbox'
                    ? getLabel(f.inputs[0])
                    : groupLabel(f.inputs, boundary),
                placeholder: '',
                required: f.inputs.some(i => i.hasAttribute('required')),
                options: opts.map(o => o.value).slice(0, 40),
                option_labels: opts.map(o => o.label).slice(0, 40),
                multiple: f.type === 'checkbox' && f.inputs.length > 1,
                aria_label: '',
                value: '',
                selector: scope ? `${scope} ${nameSel}` : nameSel
            };
        });
    }

    function submitOf(container) {
        return container.querySelector(
            'button[type="submit"], input[type="submit"], button:not([type])');
    }

    // Collect all elements, including inside shadow DOM
    function collectAll(root, results) {
        // Forms (controls come from form.elements, so fields outside the
        // <form> subtree linked by form="id" are included)
        const formEls = Array.from(root.querySelectorAll('form'));
        formEls.forEach((form) => {
          try {
            const scope = stableSelector(form);
            const controls = Array.from(form.elements || form.querySelectorAll('input, select, textarea'));
            // Fields nested in the form but not reported by .elements (rare)
            form.querySelectorAll('input, select, textarea').forEach(c => {
                if (!controls.includes(c)) controls.push(c);
            });
            const fields = buildFields(controls, scope, form);

            const submit = submitOf(form);
            const submitText = submit
                ? (accessibleName(submit) || submit.getAttribute('value') || '')
                : '';

            results.push({
                kind: 'form',
                text: String(submitText || 'Submit').substring(0, 60),
                has_submit: !!submit,
                action: form.getAttribute('action') || '',
                method: (form.getAttribute('method') || 'GET').toUpperCase(),
                fields: fields,
                selector: scope,
                context: getContext(form),
                heading: clip(formHeading(root, form), 100),
                form_id: form.getAttribute('id') || '',
                form_name: form.getAttribute('name') || '',
                aria_label: norm(form.getAttribute('aria-label')) || idsText(form.getAttribute('aria-labelledby'))
            });
          } catch (formErr) { /* skip malformed form, keep extracting */ }
        });

        // Fields outside any <form>: group by nearest landmark/fieldset
        const orphans = new Map();
        root.querySelectorAll('input, select, textarea').forEach((el) => {
            if (el.form || el.closest('form')) return;
            const type = (el.getAttribute('type') || 'text').toLowerCase();
            if (type === 'hidden' || NON_FIELD_TYPES.has(type)) return;
            const holder = el.closest('[role="search"], fieldset, section, main') || document.body;
            if (!orphans.has(holder)) orphans.set(holder, []);
            orphans.get(holder).push(el);
        });
        orphans.forEach((controls, holder) => {
          try {
            const scope = holder === document.body ? '' : stableSelector(holder);
            const fields = buildFields(controls, scope, holder);
            if (!fields.length) return;
            const btn = holder.querySelector('button:not([type]), button[type="submit"], input[type="submit"]');
            const lg = holder.querySelector && holder.querySelector('legend');
            results.push({
                kind: 'form',
                text: btn ? String(accessibleName(btn) || btn.getAttribute('value') || 'Submit').substring(0, 60) : 'Submit',
                has_submit: !!btn,
                action: '',
                method: '',
                fields: fields,
                selector: scope || 'body',
                context: getContext(holder),
                heading: clip(lg ? readText(lg) : formHeading(root, holder), 100),
                form_id: holder.getAttribute ? (holder.getAttribute('id') || '') : '',
                form_name: '',
                aria_label: holder.getAttribute ? (norm(holder.getAttribute('aria-label')) || idsText(holder.getAttribute('aria-labelledby'))) : ''
            });
          } catch (e) { /* skip */ }
        });

        // Standalone buttons (not in forms)
        root.querySelectorAll('button, [role="button"]').forEach((el) => {
            if (el.closest('form')) return;
            if (el.getClientRects().length === 0) return; // hidden
            const text = clip(accessibleName(el), 60);
            if (!text || text.length < 2) return;

            results.push({
                kind: 'button',
                text: text,
                selector: stableSelector(el),
                aria_label: el.getAttribute('aria-label') || '',
                action: el.getAttribute('data-action') || el.getAttribute('data-href') || '',
                context: getContext(el)
            });
        });

        // Navigation links
        root.querySelectorAll('nav a, header a, [role="navigation"] a, [role="menubar"] a').forEach((el) => {
            if (el.getClientRects().length === 0) return;
            const text = clip(accessibleName(el), 80);
            if (!text || text.length < 2) return;
            // Skip anchor-only links
            const href = el.getAttribute('href') || '';
            if (href === '#' || href === '') return;

            results.push({
                kind: 'link',
                text: text,
                action: el.href || '',
                selector: stableSelector(el),
                context: 'navigation',
                aria_label: el.getAttribute('aria-label') || ''
            });
        });

        // Traverse open shadow DOMs
        root.querySelectorAll('*').forEach(el => {
            if (el.shadowRoot) {
                collectAll(el.shadowRoot, results);
            }
        });
    }

    const results = [];
    collectAll(document, results);

    // Also check iframes (same-origin only)
    try {
        document.querySelectorAll('iframe').forEach(iframe => {
            try {
                const iframeDoc = iframe.contentDocument || iframe.contentWindow?.document;
                if (iframeDoc) collectAll(iframeDoc, results);
            } catch(e) { /* cross-origin, skip */ }
        });
    } catch(e) {}

    return results;
}
"""

WAIT_FOR_HYDRATION_JS = """
() => new Promise((resolve) => {
    // If page already seems loaded, resolve quickly
    if (document.readyState === 'complete') {
        // Wait for any pending React/Vue/Svelte hydration
        let mutations = 0;
        const observer = new MutationObserver((records) => {
            mutations += records.length;
        });
        observer.observe(document.body, { childList: true, subtree: true, attributes: true });

        // Wait up to 3 seconds for DOM to stabilize
        const check = () => {
            const prev = mutations;
            setTimeout(() => {
                if (mutations === prev) {
                    observer.disconnect();
                    resolve(true);
                } else {
                    mutations = 0;
                    setTimeout(check, 500);
                }
            }, 500);
        };
        setTimeout(check, 500);

        // Hard timeout at 5 seconds
        setTimeout(() => { observer.disconnect(); resolve(true); }, 5000);
    } else {
        window.addEventListener('load', () => resolve(true));
        setTimeout(() => resolve(true), 5000);
    }
})
"""


def _build_elements(raw_elements: list[dict]) -> list[InteractiveElement]:
    """Turn the raw dicts returned by EXTRACT_JS into InteractiveElements."""
    known = set(FormField.__dataclass_fields__)
    elements = []
    for i, raw in enumerate(raw_elements):
        fields_raw = raw.get("fields") or []
        fields = [FormField(**{k: v for k, v in f.items() if k in known})
                  for f in fields_raw]
        elements.append(InteractiveElement(
            kind=raw.get("kind", "unknown"),
            text=raw.get("text", ""),
            action=raw.get("action", ""),
            method=raw.get("method", ""),
            fields=fields,
            selector=raw.get("selector", ""),
            context=raw.get("context", ""),
            aria_label=raw.get("aria_label", ""),
            element_index=i,
            heading=raw.get("heading", ""),
            form_id=raw.get("form_id", ""),
            form_name=raw.get("form_name", ""),
            has_submit=raw.get("has_submit", True),
        ))
    return elements


async def extract_page(url: str, timeout: int = 30000,
                       wait_for_hydration: bool = True,
                       stealth: bool = True,
                       headless: bool = True) -> PageExtraction:
    """Load a URL and extract all interactive elements.

    Args:
        url: The URL to load and extract from.
        timeout: Page load timeout in milliseconds.
        wait_for_hydration: If True, wait for SPA frameworks to finish rendering.
        stealth: If True, apply anti-detection evasions.
        headless: If False, show the browser window.

    Returns:
        A PageExtraction with structured data about interactive elements.
    """
    from playwright.async_api import async_playwright
    from .stealth import (
        stealth_context_options, apply_stealth,
        STEALTH_LAUNCH_ARGS, STEALTH_USER_AGENT,
    )

    async with async_playwright() as p:
        launch_args = STEALTH_LAUNCH_ARGS if stealth else []
        browser = await p.chromium.launch(headless=headless, args=launch_args)

        if stealth:
            context = await browser.new_context(**stealth_context_options())
            await apply_stealth(context)
        else:
            context = await browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent=STEALTH_USER_AGENT,
            )
        page = await context.new_page()

        try:
            response = await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            if response and response.status >= 400:
                logger.warning(f"Page returned HTTP {response.status}")
        except Exception as e:
            logger.error(f"Navigation failed: {e}")
            raise

        # Wait for SPA hydration
        if wait_for_hydration:
            try:
                await page.evaluate(WAIT_FOR_HYDRATION_JS)
            except Exception:
                # Fallback: simple timeout
                await page.wait_for_timeout(3000)
        else:
            await page.wait_for_timeout(1500)

        # Get page metadata
        title = await page.title()
        description = await page.evaluate("""
            () => {
                const meta = document.querySelector('meta[name="description"], meta[property="og:description"]');
                return meta ? meta.content : '';
            }
        """)

        # Extract all interactive elements — retry once if a late navigation
        # destroys the execution context.
        raw_elements = []
        for attempt in range(2):
            try:
                raw_elements = await page.evaluate(EXTRACT_JS)
                break
            except Exception as e:
                msg = str(e)
                if ("context was destroyed" in msg or "navigating" in msg.lower()) and attempt == 0:
                    try:
                        await page.wait_for_load_state("domcontentloaded", timeout=5000)
                    except Exception:
                        pass
                    await page.wait_for_timeout(1000)
                    continue
                logger.warning(f"extraction failed: {e}")
                break

        await context.close()
        await browser.close()

    # Build structured extraction
    elements = _build_elements(raw_elements)

    # Deduplicate: remove elements with identical text + kind
    seen = set()
    deduped = []
    for el in elements:
        key = (el.kind, el.text, el.selector)
        if key not in seen:
            seen.add(key)
            deduped.append(el)

    return PageExtraction(
        url=url,
        title=title,
        description=description,
        elements=deduped,
    )


async def extract_from_page(page) -> PageExtraction:
    """Extract from an already-open Playwright page (for the executor to re-extract)."""
    raw_elements = await page.evaluate(EXTRACT_JS)
    title = await page.title()

    elements = _build_elements(raw_elements)

    return PageExtraction(url=page.url, title=title, elements=elements)
