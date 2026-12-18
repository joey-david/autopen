/* In-page DOM scanner, batch filler, validator, and button driver for autopen. */
(() => {
  if (window.__autopen && window.__autopen.version === 3) return;

  const clean = (s) => (s || "").replace(/\s+/g, " ").replace(/\s*\*\s*$/, "").trim();
  const norm = (s) =>
    clean(s)
      .normalize("NFKD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, " ")
      .trim();

  const macroTick = () =>
    new Promise((resolve) => {
      const ch = new MessageChannel();
      ch.port1.onmessage = () => resolve();
      ch.port2.postMessage(null);
    });

  // WebKit throttles setTimeout heavily in hidden/background tabs; use macrotask yields there.
  const sleep = (ms) => (document.hidden ? macroTick().then(macroTick) : new Promise((r) => setTimeout(r, ms)));

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function collectAll(root, selector, out = []) {
    if (!root || !root.querySelectorAll) return out;
    for (const el of root.querySelectorAll(selector)) out.push(el);
    for (const el of root.querySelectorAll("*")) {
      if (el.shadowRoot) collectAll(el.shadowRoot, selector, out);
    }
    return out;
  }

  function resolveAriaLabelledBy(el) {
    const ids = (el.getAttribute("aria-labelledby") || "").trim().split(/\s+/).filter(Boolean);
    if (!ids.length) return "";
    return clean(ids.map((id) => document.getElementById(id)?.innerText || document.getElementById(id)?.textContent || "").join(" "));
  }

  function findContainerQuestion(el) {
    // Google Forms & ARIA listitem question containers.
    const listItem = el.closest('[role="listitem"]');
    if (listItem) {
      const heading = listItem.querySelector('[role="heading"], .M7eMe, h1, h2, h3, h4');
      if (heading && !heading.contains(el)) {
        const t = clean(heading.innerText || heading.textContent);
        if (t) return t;
      }
    }
    const fieldset = el.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector("legend");
      if (legend) {
        const t = clean(legend.innerText || legend.textContent);
        if (t) return t;
      }
    }
    return "";
  }

  function findRadioGroupLabel(first, name) {
    const containerQ = findContainerQuestion(first);
    if (containerQ) return containerQ;
    const row = first.closest(".row, .form-group, .form-item, .field");
    if (row) {
      for (const child of row.children) {
        if (child.contains(first) || child.querySelector("input, select, textarea")) continue;
        const t = clean(child.innerText || child.textContent);
        if (t && t.length < 80) return t;
      }
    }
    return name || findSectionHeading(first);
  }

  function findSectionHeading(el) {
    const fieldset = el.closest("fieldset");
    if (fieldset) {
      const legend = fieldset.querySelector("legend");
      if (legend) return clean(legend.innerText || legend.textContent);
    }
    let cur = el.parentElement;
    for (let depth = 0; cur && depth < 6; depth++, cur = cur.parentElement) {
      const h = cur.querySelector(":scope > h1, :scope > h2, :scope > h3, :scope > h4, :scope > legend");
      if (h && !h.contains(el)) {
        const t = clean(h.innerText || h.textContent);
        if (t && t.length < 120) return t;
      }
    }
    return "";
  }

  function labelTextOnly(lbl) {
    if (!lbl) return "";
    // Exclude text inside nested form controls (e.g. <label>Pick <select><option>...</select></label>).
    const parts = [];
    const walk = (node) => {
      if (node.nodeType === Node.TEXT_NODE) {
        parts.push(node.textContent || "");
      } else if (node.nodeType === Node.ELEMENT_NODE) {
        if (["SELECT", "INPUT", "TEXTAREA", "OPTION"].includes(node.tagName)) return;
        for (const child of node.childNodes) walk(child);
      }
    };
    walk(lbl);
    return clean(parts.join(" "));
  }

  function getLabel(el, isGroup = false) {
    if (isGroup) {
      return (
        clean(resolveAriaLabelledBy(el)) ||
        clean(el.getAttribute("aria-label")) ||
        findContainerQuestion(el) ||
        clean(el.getAttribute("name")) ||
        ""
      );
    }
    // Native labels
    if (el.labels && el.labels.length) {
      const t = clean(Array.from(el.labels).map((l) => labelTextOnly(l)).join(" "));
      if (t) return t;
    }
    const labelled = resolveAriaLabelledBy(el);
    if (labelled) return labelled;
    const aria = clean(el.getAttribute("aria-label"));
    // On Google Forms, segmented date/time inputs have aria-label="Day"/"Month"/"Year" inside a listitem.
    const containerQ = findContainerQuestion(el);
    if (aria && containerQ && norm(aria) !== norm(containerQ)) {
      if (["day", "month", "year", "hour", "minute", "jour", "mois", "annee", "your answer", "votre reponse"].includes(norm(aria))) {
        return `${containerQ} (${aria})`;
      }
      return aria;
    }
    if (aria) return aria;
    if (containerQ) return containerQ;
    const ph = clean(el.getAttribute("placeholder"));
    // Fallback: nearby label in same form row/group (handles Bootstrap .row > .col label + .col input).
    // When a row holds multiple inputs (e.g. First Name + Last Name under one "Name" label), prefer placeholder.
    const wrap = el.closest(".form-item, .form-group, .field, .row, .mb-3, .input-group, tr, li");
    if (wrap) {
      const siblingInputs = Array.from(wrap.querySelectorAll('input:not([type="hidden"]):not([type="radio"]):not([type="checkbox"]), select, textarea')).filter(isVisible);
      const lbls = Array.from(wrap.querySelectorAll("label")).filter((l) => !l.contains(el) && isVisible(l));
      if (lbls.length === 1 && (siblingInputs.length <= 1 || !ph)) {
        const t = labelTextOnly(lbls[0]);
        if (t && t.length < 160) return t;
      }
    }
    if (ph) return ph;
    return clean(el.getAttribute("name") || el.id || "");
  }

  function setNativeValue(el, value) {
    const proto =
      el.tagName === "TEXTAREA"
        ? HTMLTextAreaElement.prototype
        : el.tagName === "SELECT"
          ? HTMLSelectElement.prototype
          : HTMLInputElement.prototype;
    const desc = Object.getOwnPropertyDescriptor(proto, "value");
    if (desc && desc.set) {
      desc.set.call(el, value);
    } else {
      el.value = value;
    }
  }

  function dispatchInputEvents(el) {
    el.dispatchEvent(new Event("input", { bubbles: true, composed: true }));
    el.dispatchEvent(new Event("change", { bubbles: true, composed: true }));
    el.dispatchEvent(new FocusEvent("blur", { bubbles: true, composed: true }));
  }

  const SYNONYM_GROUPS = [
    ["male", "man", "homme", "masculin", "mr", "m", "monsieur"],
    ["female", "woman", "femme", "feminin", "ms", "mrs", "mme", "madame"],
    ["yes", "oui", "true", "y"],
    ["no", "non", "false", "n"],
  ];

  function expandSynonyms(str) {
    const n = norm(str);
    const out = new Set([n]);
    for (const grp of SYNONYM_GROUPS) {
      if (grp.includes(n)) grp.forEach((g) => out.add(g));
    }
    return out;
  }

  function similarity(a, b) {
    if (!a || !b) return 0;
    if (a === b) return 1;
    if (b.includes(a) || a.includes(b)) {
      return 0.88 - 0.1 * (Math.abs(a.length - b.length) / Math.max(a.length, b.length, 1));
    }
    const ta = new Set(a.split(" "));
    const tb = new Set(b.split(" "));
    let inter = 0;
    for (const t of ta) if (tb.has(t)) inter++;
    return (2 * inter) / (ta.size + tb.size);
  }

  function bestOptionIndex(target, options) {
    const tStr = String(target ?? "").trim();
    if (!tStr) return -1;
    const syns = expandSynonyms(tStr);
    const nt = norm(tStr);
    let bestIdx = -1;
    let bestScore = 0;
    options.forEach((opt, i) => {
      const nl = norm(opt.label || "");
      const nv = norm(opt.value || "");
      if (!nl && !nv) return;
      if (syns.has(nl) || syns.has(nv)) {
        if (1.0 > bestScore) {
          bestScore = 1.0;
          bestIdx = i;
        }
        return;
      }
      const s = Math.max(similarity(nt, nl), similarity(nt, nv));
      if (s > bestScore) {
        bestScore = s;
        bestIdx = i;
      }
    });
    return bestScore >= 0.55 ? bestIdx : -1;
  }

  function coerceDate(val, inputType) {
    const s = String(val || "").trim();
    if (inputType === "date") {
      if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
      // DD/MM/YYYY or DD-MM-YYYY -> YYYY-MM-DD
      const m = s.match(/^(\d{1,2})[\/.\-](\d{1,2})[\/.\-](\d{4})$/);
      if (m) return `${m[3]}-${m[2].padStart(2, "0")}-${m[1].padStart(2, "0")}`;
    }
    return s;
  }

  function readRecordValue(rec) {
    if (rec.kind === "input" || rec.kind === "textarea") {
      return rec.el.value || "";
    }
    if (rec.kind === "contenteditable") {
      return clean(rec.el.innerText || rec.el.textContent || "");
    }
    if (rec.kind === "select") {
      const opt = rec.el.selectedOptions && rec.el.selectedOptions[0];
      if (!opt || opt.value === "") return "";
      return clean(opt.textContent || opt.value);
    }
    if (rec.kind === "radio_group") {
      const checked = rec.elements.find((r) => r.checked);
      if (!checked) return "";
      const lbl = checked.labels && checked.labels[0] ? clean(checked.labels[0].innerText) : "";
      return lbl || checked.value || "";
    }
    if (rec.kind === "aria_radiogroup") {
      const checked = rec.elements.find((r) => r.getAttribute("aria-checked") === "true");
      return checked ? clean(checked.getAttribute("data-value") || checked.getAttribute("aria-label") || checked.innerText) : "";
    }
    if (rec.kind === "checkbox") {
      return rec.el.checked ? "true" : "false";
    }
    if (rec.kind === "aria_checkbox") {
      return rec.el.getAttribute("aria-checked") === "true" ? "true" : "false";
    }
    if (rec.kind === "checkbox_group") {
      return rec.elements
        .filter((c) => c.checked)
        .map((c) => (c.labels && c.labels[0] ? clean(c.labels[0].innerText) : c.value))
        .join(", ");
    }
    if (rec.kind === "aria_checkbox_group") {
      return rec.elements
        .filter((c) => c.getAttribute("aria-checked") === "true")
        .map((c) => clean(c.getAttribute("data-answer-value") || c.getAttribute("aria-label") || c.innerText))
        .join(", ");
    }
    if (rec.kind === "aria_listbox") {
      const sel = rec.el.querySelector('[role="option"][aria-selected="true"]');
      if (sel) {
        const dv = clean(sel.getAttribute("data-value") || sel.innerText);
        if (dv && !["choose", "choisir", "select", "selectionner"].includes(norm(dv))) return dv;
      }
      const txt = clean(rec.el.innerText);
      if (["choose", "choisir", "select", "selectionner"].includes(norm(txt))) return "";
      return txt;
    }
    return "";
  }

  function findFieldError(el) {
    if (!el) return "";
    if (el.validity && !el.validity.valid && el.validationMessage) {
      return clean(el.validationMessage);
    }
    const container = el.closest('[role="listitem"], .form-item, .form-group, fieldset, .field') || el.parentElement;
    if (container) {
      const err = container.querySelector('[role="alert"], .error, .invalid-feedback, .form-item--error-message, .field-error, .error-message');
      if (err && isVisible(err)) {
        const txt = clean(err.innerText || err.textContent);
        if (txt) return txt;
      }
    }
    if (el.getAttribute("aria-invalid") === "true") {
      return "aria-invalid=true";
    }
    return "";
  }

  function classifyButton(el, text) {
    const id = el.id || "";
    const cls = typeof el.className === "string" ? el.className : "";
    const explicitType = (el.getAttribute("type") || "").toLowerCase();
    const blob = norm(`${text} ${id} ${cls}`);
    if (/\b(clear form|reset|effacer)\b/.test(blob)) return "clear";
    if (/\b(prev|previous|back|precedent|retour|wizard prev)\b/.test(blob)) return "prev";
    if (/\b(next|continue|suivant|continuer|proceed|etape suivante|wizard next)\b/.test(blob)) return "next";
    if (/\b(submit|send|confirm|envoyer|valider|soumettre|confirmer|finish|complete|register|apply)\b/.test(blob)) {
      return "submit";
    }
    if (el.tagName === "INPUT" && explicitType === "submit") return "submit";
    if (el.tagName === "BUTTON" && explicitType === "submit" && el.closest("form")) return "submit";
    return "other";
  }

  function scan(includeHidden = false) {
    const registry = {};
    const fields = [];
    const seen = new Set();
    let idx = 0;

    const addField = (rec, meta) => {
      const fid = `f${idx++}`;
      registry[fid] = rec;
      fields.push({ id: fid, ...meta });
    };

    // 1. ARIA radiogroups (Google Forms & custom widgets)
    for (const rg of collectAll(document, '[role="radiogroup"]')) {
      if (!includeHidden && !isVisible(rg)) continue;
      const radios = Array.from(rg.querySelectorAll('[role="radio"]')).filter((r) => includeHidden || isVisible(r));
      if (!radios.length) continue;
      radios.forEach((r) => seen.add(r));
      const options = radios.map((r) => ({
        value: clean(r.getAttribute("data-value") || r.getAttribute("aria-label") || r.innerText),
        label: clean(r.getAttribute("aria-label") || r.getAttribute("data-value") || r.innerText),
      }));
      const rec = { kind: "aria_radiogroup", el: rg, elements: radios, options };
      addField(rec, {
        label: getLabel(rg, true),
        aria_label: clean(rg.getAttribute("aria-label")),
        name: clean(rg.getAttribute("name")),
        type: "radio",
        required: rg.getAttribute("aria-required") === "true",
        section: findSectionHeading(rg),
        options,
        current_value: readRecordValue(rec),
        visible: isVisible(rg),
      });
    }

    // 2. ARIA checkbox groups inside Google Forms [role="listitem"] -> [role="list"]
    for (const listItem of collectAll(document, '[role="listitem"]')) {
      if (!includeHidden && !isVisible(listItem)) continue;
      const cbs = Array.from(listItem.querySelectorAll('[role="checkbox"]')).filter(
        (c) => !seen.has(c) && (includeHidden || isVisible(c))
      );
      if (cbs.length > 1) {
        cbs.forEach((c) => seen.add(c));
        const options = cbs.map((c) => ({
          value: clean(c.getAttribute("data-answer-value") || c.getAttribute("aria-label") || c.innerText),
          label: clean(c.getAttribute("aria-label") || c.getAttribute("data-answer-value") || c.innerText),
        }));
        const rec = { kind: "aria_checkbox_group", el: listItem, elements: cbs, options };
        addField(rec, {
          label: findContainerQuestion(cbs[0]) || getLabel(listItem, true),
          aria_label: "",
          name: "",
          type: "checkbox_group",
          required: listItem.querySelector('[aria-required="true"]') !== null,
          section: findSectionHeading(listItem),
          options,
          current_value: readRecordValue(rec),
          visible: true,
        });
      }
    }

    // 3. ARIA listboxes (Google Forms dropdowns, Radix/MUI selects)
    for (const lb of collectAll(document, '[role="listbox"]')) {
      if (seen.has(lb) || (!includeHidden && !isVisible(lb))) continue;
      // Skip if it is a popup menu owned by an already-scanned combobox.
      if (lb.closest('[role="dialog"]') && !lb.closest('[role="listitem"]')) continue;
      seen.add(lb);
      const rawOpts = Array.from(lb.querySelectorAll('[role="option"]'))
        .map((o) => ({
          value: clean(o.getAttribute("data-value") || o.innerText),
          label: clean(o.innerText || o.getAttribute("data-value")),
        }))
        .filter((o) => o.label && !["choose", "choisir", "select"].includes(norm(o.label)));
      const rec = { kind: "aria_listbox", el: lb, options: rawOpts };
      addField(rec, {
        label: getLabel(lb, true) || findContainerQuestion(lb),
        aria_label: clean(lb.getAttribute("aria-label")),
        name: "",
        type: "listbox",
        required: lb.getAttribute("aria-required") === "true",
        section: findSectionHeading(lb),
        options: rawOpts,
        current_value: readRecordValue(rec),
        visible: isVisible(lb),
      });
    }

    // 4. Native inputs, selects, textareas, contenteditables, standalone ARIA checkboxes
    const nativeSelector = 'input, select, textarea, [contenteditable="true"], [role="checkbox"]';
    const nativeEls = collectAll(document, nativeSelector);
    const radioGroups = new Map();

    for (const el of nativeEls) {
      if (seen.has(el)) continue;
      if (el.disabled || el.readOnly) continue;

      if (el.tagName === "INPUT") {
        const t = (el.type || "text").toLowerCase();
        if (t === "hidden" || t === "submit" || t === "button" || t === "reset" || t === "image") continue;
        // File inputs are often visually hidden behind custom dropzone labels/buttons.
        const fileVisible = t === "file" && el.parentElement && isVisible(el.parentElement);
        if (!includeHidden && !isVisible(el) && !fileVisible) continue;

        if (t === "radio" && el.name) {
          if (!radioGroups.has(el.name)) radioGroups.set(el.name, []);
          radioGroups.get(el.name).push(el);
          seen.add(el);
          continue;
        }
        if (t === "checkbox") {
          seen.add(el);
          const rec = { kind: "checkbox", el };
          addField(rec, {
            label: getLabel(el),
            aria_label: clean(el.getAttribute("aria-label")),
            name: el.name || "",
            autocomplete: el.getAttribute("autocomplete") || "",
            type: "checkbox",
            required: !!el.required,
            section: findSectionHeading(el),
            current_value: readRecordValue(rec),
            visible: isVisible(el),
          });
          continue;
        }

        seen.add(el);
        const rec = { kind: "input", el };
        addField(rec, {
          label: getLabel(el),
          aria_label: clean(el.getAttribute("aria-label")),
          placeholder: clean(el.getAttribute("placeholder")),
          name: el.name || "",
          autocomplete: el.getAttribute("autocomplete") || "",
          type: t,
          required: !!el.required || el.getAttribute("aria-required") === "true",
          section: findSectionHeading(el),
          current_value: readRecordValue(rec),
          visible: isVisible(el),
        });
      } else if (el.tagName === "TEXTAREA") {
        if (!includeHidden && !isVisible(el)) continue;
        seen.add(el);
        const rec = { kind: "textarea", el };
        addField(rec, {
          label: getLabel(el),
          aria_label: clean(el.getAttribute("aria-label")),
          placeholder: clean(el.getAttribute("placeholder")),
          name: el.name || "",
          autocomplete: el.getAttribute("autocomplete") || "",
          type: "textarea",
          required: !!el.required || el.getAttribute("aria-required") === "true",
          section: findSectionHeading(el),
          current_value: readRecordValue(rec),
          visible: isVisible(el),
        });
      } else if (el.tagName === "SELECT") {
        if (!includeHidden && !isVisible(el)) continue;
        seen.add(el);
        const options = Array.from(el.options)
          .filter((o) => !o.disabled && (o.value !== "" || clean(o.textContent) !== ""))
          .slice(0, 250)
          .map((o) => ({ value: o.value, label: clean(o.textContent) }));
        const rec = { kind: "select", el, options };
        addField(rec, {
          label: getLabel(el),
          aria_label: clean(el.getAttribute("aria-label")),
          name: el.name || "",
          autocomplete: el.getAttribute("autocomplete") || "",
          type: "select",
          required: !!el.required,
          section: findSectionHeading(el),
          options,
          current_value: readRecordValue(rec),
          visible: isVisible(el),
        });
      } else if (el.getAttribute("contenteditable") === "true") {
        if (!includeHidden && !isVisible(el)) continue;
        seen.add(el);
        const rec = { kind: "contenteditable", el };
        addField(rec, {
          label: getLabel(el),
          aria_label: clean(el.getAttribute("aria-label")),
          placeholder: clean(el.getAttribute("data-placeholder") || el.getAttribute("placeholder")),
          name: el.getAttribute("name") || el.id || "",
          type: "contenteditable",
          required: el.getAttribute("aria-required") === "true",
          section: findSectionHeading(el),
          current_value: readRecordValue(rec),
          visible: isVisible(el),
        });
      } else if (el.getAttribute("role") === "checkbox") {
        if (!includeHidden && !isVisible(el)) continue;
        seen.add(el);
        const rec = { kind: "aria_checkbox", el };
        addField(rec, {
          label: getLabel(el),
          aria_label: clean(el.getAttribute("aria-label")),
          name: "",
          type: "checkbox",
          required: el.getAttribute("aria-required") === "true",
          section: findSectionHeading(el),
          current_value: readRecordValue(rec),
          visible: isVisible(el),
        });
      }
    }

    // Add grouped native radio buttons.
    for (const [name, els] of radioGroups.entries()) {
      const options = els.map((r) => ({
        value: r.value,
        label: r.labels && r.labels[0] ? clean(r.labels[0].innerText) : r.value,
      }));
      const first = els[0];
      const rec = { kind: "radio_group", el: first, elements: els, options };
      addField(rec, {
        label: findRadioGroupLabel(first, name),
        aria_label: "",
        name,
        type: "radio",
        required: els.some((r) => r.required),
        section: findSectionHeading(first),
        options,
        current_value: readRecordValue(rec),
        visible: true,
      });
    }

    // 5. Scan form action buttons
    const buttonRegistry = {};
    const buttons = [];
    let bIdx = 0;
    const btnEls = collectAll(document, 'button, input[type="submit"], input[type="button"], [role="button"]');
    for (const b of btnEls) {
      if (!isVisible(b)) continue;
      // Ignore ARIA buttons that are really form controls (e.g. inside listbox)
      if (b.closest('[role="listbox"]')) continue;
      const text = clean(b.tagName === "INPUT" ? b.value : b.innerText || b.getAttribute("aria-label"));
      if (!text || text.length > 60) continue;
      const kind = classifyButton(b, text);
      // Prioritize form-relevant buttons so page chrome doesn't flood output.
      const inForm = !!b.closest("form");
      if (!inForm && kind === "other") continue;
      const bid = `b${bIdx++}`;
      buttonRegistry[bid] = { el: b, text, kind };
      buttons.push({
        id: bid,
        text,
        kind,
        disabled: !!b.disabled || b.getAttribute("aria-disabled") === "true",
      });
    }

    window.__autopen_registry = registry;
    window.__autopen_buttons = buttonRegistry;

    return {
      url: location.href,
      domain: location.hostname,
      title: document.title,
      fields,
      buttons,
    };
  }

  async function fillOne(rec, rawValue, retryPass = false, lastError = "") {
    const el = rec.el;
    if (!el || !el.isConnected) {
      return { ok: false, error: "element detached from DOM; re-run scan" };
    }

    if (rec.kind === "input" || rec.kind === "textarea") {
      const inputType = (el.type || "text").toLowerCase();
      if (inputType === "file") {
        const spec = rawValue && typeof rawValue === "object" && Array.isArray(rawValue.__autopen_files__)
          ? rawValue.__autopen_files__
          : null;
        if (!spec || !spec.length) {
          return { ok: false, error: "use 'autopen attach <field_id> <file...>' for file inputs" };
        }
        const dt = new DataTransfer();
        for (const item of spec) {
          const bin = atob(item.b64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          dt.items.add(new File([bytes], item.name, { type: item.mime || "application/octet-stream" }));
        }
        el.files = dt.files;
        dispatchInputEvents(el);
        const names = Array.from(el.files || []).map((f) => f.name).join(", ");
        return { ok: (el.files && el.files.length === spec.length), actual: names };
      }
      let val = coerceDate(rawValue, inputType);
      if (retryPass) {
        const pat = el.getAttribute("pattern") || "";
        const errWantsDigits = /\b(number|numeric|digits|chiffre|nombre)\b/i.test(lastError || "");
        const digitsOnly = inputType === "tel" || inputType === "number" || /^\^?\\d|\^?\[0-9\]/.test(pat) || errWantsDigits;
        if (digitsOnly) {
          let digits = val.replace(/\D+/g, "");
          const maxLen = el.maxLength > 0 ? el.maxLength : 0;
          // If international phone like +33612345678 exceeds 10-digit local field, convert to 0XXXXXXXXX or last N digits.
          if (maxLen && digits.length > maxLen) {
            if (digits.startsWith("33") && digits.length === maxLen + 1) {
              digits = "0" + digits.slice(2);
            } else {
              digits = digits.slice(-maxLen);
            }
          }
          val = digits;
        }
      }
      el.focus();
      setNativeValue(el, val);
      dispatchInputEvents(el);
      // React-Select / ARIA combobox: if popup options appear after typing, click the best match.
      if (el.getAttribute("role") === "combobox" || el.getAttribute("aria-autocomplete") === "list") {
        await sleep(150);
        const popOpts = collectAll(document, '[role="option"], [id*="-option-"]').filter(isVisible);
        if (popOpts.length) {
          const meta = popOpts.map((o) => ({ value: clean(o.innerText), label: clean(o.innerText) }));
          const idx = bestOptionIndex(rawValue, meta);
          if (idx >= 0) {
            popOpts[idx].click();
            await sleep(80);
            return { ok: true, actual: meta[idx].label };
          }
        }
      }
      // Fallback for stubborn editors on retry: execCommand insertText.
      if (retryPass && el.value !== val) {
        el.focus();
        if (el.select) el.select();
        document.execCommand("insertText", false, val);
        dispatchInputEvents(el);
      }
      return { ok: el.value === val || norm(el.value) === norm(val), actual: el.value };
    }

    if (rec.kind === "contenteditable") {
      const val = String(rawValue ?? "");
      el.focus();
      el.textContent = val;
      dispatchInputEvents(el);
      return { ok: clean(el.innerText) === clean(val), actual: clean(el.innerText) };
    }

    if (rec.kind === "select") {
      const opts = Array.from(el.options).map((o) => ({ value: o.value, label: clean(o.textContent) }));
      const idx = bestOptionIndex(rawValue, opts);
      if (idx < 0) return { ok: false, error: `no matching option for "${rawValue}"`, actual: readRecordValue(rec) };
      el.focus();
      setNativeValue(el, el.options[idx].value);
      el.selectedIndex = idx;
      dispatchInputEvents(el);
      return { ok: el.selectedIndex === idx, actual: readRecordValue(rec) };
    }

    if (rec.kind === "radio_group") {
      const idx = bestOptionIndex(rawValue, rec.options);
      if (idx < 0) return { ok: false, error: `no matching radio option for "${rawValue}"`, actual: readRecordValue(rec) };
      const radio = rec.elements[idx];
      radio.click();
      radio.checked = true;
      dispatchInputEvents(radio);
      return { ok: radio.checked, actual: readRecordValue(rec) };
    }

    if (rec.kind === "aria_radiogroup") {
      const idx = bestOptionIndex(rawValue, rec.options);
      if (idx < 0) return { ok: false, error: `no matching radio option for "${rawValue}"`, actual: readRecordValue(rec) };
      const radio = rec.elements[idx];
      radio.scrollIntoView({ block: "center", behavior: "instant" });
      radio.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, cancelable: true }));
      radio.dispatchEvent(new MouseEvent("mouseup", { bubbles: true, cancelable: true }));
      radio.click();
      await macroTick();
      const checked = radio.getAttribute("aria-checked") === "true";
      if (!checked && radio.classList.contains("RDPZE") && document.hidden) {
        return { ok: false, error: "widget not hydrated while browser tab is hidden; focus tab or use Brave", actual: "" };
      }
      return { ok: checked, actual: readRecordValue(rec) };
    }

    if (rec.kind === "checkbox") {
      const want = typeof rawValue === "boolean" ? rawValue : !["false", "0", "no", "non", "off", ""].includes(norm(String(rawValue)));
      if (el.checked !== want) {
        el.click();
        if (el.checked !== want) {
          el.checked = want;
          dispatchInputEvents(el);
        }
      }
      return { ok: el.checked === want, actual: String(el.checked) };
    }

    if (rec.kind === "aria_checkbox") {
      const want = typeof rawValue === "boolean" ? rawValue : !["false", "0", "no", "non", "off", ""].includes(norm(String(rawValue)));
      const cur = el.getAttribute("aria-checked") === "true";
      if (cur !== want) {
        el.click();
        await macroTick();
      }
      return { ok: (el.getAttribute("aria-checked") === "true") === want, actual: el.getAttribute("aria-checked") || "false" };
    }

    if (rec.kind === "aria_checkbox_group") {
      const wants = Array.isArray(rawValue)
        ? rawValue
        : String(rawValue).split(/\s*[,;]\s*/).filter(Boolean);
      const targetIdxs = new Set();
      for (const w of wants) {
        const idx = bestOptionIndex(w, rec.options);
        if (idx >= 0) targetIdxs.add(idx);
      }
      if (!targetIdxs.size && wants.length) {
        return { ok: false, error: `no matching checkbox options for ${JSON.stringify(wants)}`, actual: readRecordValue(rec) };
      }
      for (let i = 0; i < rec.elements.length; i++) {
        const cb = rec.elements[i];
        const want = targetIdxs.has(i);
        const cur = cb.getAttribute("aria-checked") === "true";
        if (cur !== want) {
          cb.scrollIntoView({ block: "center", behavior: "instant" });
          cb.click();
        }
      }
      await macroTick();
      return { ok: true, actual: readRecordValue(rec) };
    }

    if (rec.kind === "aria_listbox") {
      el.scrollIntoView({ block: "center", behavior: "instant" });
      el.click();
      await sleep(180);
      // Google Forms renders popup options inside a visible popup layer or inside the listbox itself.
      const visibleOpts = collectAll(document, '[role="option"]').filter(isVisible);
      const optMeta = visibleOpts.map((o) => ({
        value: clean(o.getAttribute("data-value") || o.innerText),
        label: clean(o.innerText || o.getAttribute("data-value")),
      }));
      const idx = bestOptionIndex(rawValue, optMeta);
      if (idx < 0) {
        document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
        return { ok: false, error: `no matching listbox option for "${rawValue}"`, actual: readRecordValue(rec) };
      }
      visibleOpts[idx].click();
      await sleep(140);
      return { ok: true, actual: readRecordValue(rec) };
    }

    return { ok: false, error: `unsupported field kind: ${rec.kind}` };
  }

  async function fillBatch(mapping, retries = 1) {
    if (!window.__autopen_registry) scan(false);
    const reg = window.__autopen_registry || {};
    const beforeKeys = new Set(Object.values(reg).map((r) => r.el));

    const filled = [];
    const failed = [];
    const entries = Object.entries(mapping || {});

    // Pass 1: fill all fields quickly.
    const toRetry = [];
    for (const [fid, wanted] of entries) {
      const rec = reg[fid];
      if (!rec) {
        failed.push({ id: fid, wanted, error: "unknown field id; run scan first" });
        continue;
      }
      let res;
      try {
        res = await fillOne(rec, wanted, false);
      } catch (err) {
        res = { ok: false, error: String(err && err.message || err) };
      }
      if (!res.ok) {
        toRetry.push([fid, wanted, rec, res]);
      } else {
        filled.push({ id: fid, value: res.actual });
      }
    }

    await sleep(180);

    // Check for post-fill validation errors on filled fields too.
    for (let i = filled.length - 1; i >= 0; i--) {
      const item = filled[i];
      const rec = reg[item.id];
      const err = findFieldError(rec.el);
      if (err) {
        toRetry.push([item.id, mapping[item.id], rec, { ok: false, error: err, actual: readRecordValue(rec) }]);
        filled.splice(i, 1);
      }
    }

    // Retry pass for failed or invalid fields.
    for (let attempt = 0; attempt < retries && toRetry.length; attempt++) {
      const nextRetry = [];
      for (const [fid, wanted, rec, prevRes] of toRetry) {
        const res = await fillOne(rec, wanted, true, (prevRes && prevRes.error) || "");
        await sleep(120);
        const err = findFieldError(rec.el);
        if (res.ok && !err) {
          filled.push({ id: fid, value: res.actual, retried: true });
        } else {
          nextRetry.push([fid, wanted, rec, { ok: false, error: err || res.error || "value did not stick", actual: res.actual }]);
        }
      }
      toRetry.length = 0;
      toRetry.push(...nextRetry);
    }

    for (const [fid, wanted, rec, res] of toRetry) {
      const safeWanted =
        wanted && typeof wanted === "object" && Array.isArray(wanted.__autopen_files__)
          ? wanted.__autopen_files__.map((f) => f.name)
          : wanted;
      const failObj = {
        id: fid,
        label: getLabel(rec.el, rec.kind.includes("group") || rec.kind === "aria_listbox"),
        wanted: safeWanted,
        actual: res.actual ?? readRecordValue(rec),
        error: res.error || "failed to fill",
      };
      if (rec.el && rec.el.getAttribute) {
        const pat = rec.el.getAttribute("pattern");
        if (pat) failObj.pattern = pat;
        if (rec.el.maxLength > 0) failObj.maxlength = rec.el.maxLength;
      }
      failed.push(failObj);
    }

    // Collect any page-level visible validation alerts.
    const pageErrors = [];
    for (const alertEl of collectAll(document, '[role="alert"], .error-message, .messages--error')) {
      if (isVisible(alertEl)) {
        const t = clean(alertEl.innerText);
        if (t && !pageErrors.includes(t)) pageErrors.push(t);
      }
    }

    // Detect newly revealed conditional fields (e.g. selecting a country shows region dropdown).
    const postScan = scan(false);
    const newlyVisible = [];
    for (const f of postScan.fields) {
      const rec = window.__autopen_registry[f.id];
      if (rec && !beforeKeys.has(rec.el)) {
        newlyVisible.push({ id: f.id, label: f.label, type: f.type, required: f.required });
      }
    }

    return {
      url: location.href,
      filled_count: filled.length,
      failed_count: failed.length,
      filled,
      failed,
      page_errors: pageErrors,
      newly_visible: newlyVisible,
    };
  }

  function clickButton(target, allowSubmit = false) {
    if (!window.__autopen_buttons) scan(false);
    const btns = window.__autopen_buttons || {};
    let chosenId = null;
    if (btns[target]) {
      chosenId = target;
    } else if (["next", "prev", "submit"].includes(target)) {
      for (const [bid, info] of Object.entries(btns)) {
        if (info.kind === target && !info.el.disabled && info.el.getAttribute("aria-disabled") !== "true") {
          chosenId = bid;
          break;
        }
      }
    }
    if (!chosenId) {
      return { ok: false, error: `no matching visible button for "${target}"` };
    }
    const info = btns[chosenId];
    if (info.kind === "submit" && !allowSubmit) {
      return {
        ok: false,
        blocked: true,
        button: { id: chosenId, text: info.text, kind: info.kind },
        error: "refused to click submit button without --confirm-submit",
      };
    }
    info.el.scrollIntoView({ block: "center", behavior: "instant" });
    info.el.click();
    return { ok: true, clicked: { id: chosenId, text: info.text, kind: info.kind } };
  }

  function capture() {
    const snap = scan(false);
    const items = [];
    for (const f of snap.fields) {
      const val = (f.current_value || "").trim();
      if (!val || (f.type === "checkbox" && val === "false")) continue;
      items.push({
        label: f.label,
        field_name: f.name || "",
        section: f.section || "",
        domain: snap.domain,
        type: f.type,
        autocomplete: f.autocomplete || "",
        answer: val,
      });
    }
    return { url: snap.url, domain: snap.domain, title: snap.title, items };
  }

  window.__autopen = {
    version: 3,
    scan,
    fillBatch,
    clickButton,
    capture,
  };
})();
