/* ==========================================================================
   ResponseRenderer - main entry point for rendering an AI response.

   Takes a classification plan (from ResponseClassifier) and a host element,
   then renders the appropriate components via the ComponentRegistry. Also
   renders sources, suggested prompts, attachments, and the message action
   bar around the content.

   Error boundaries: each component render is wrapped in try/catch so a
   single bad component never breaks the whole message. Unsupported component
   types render a graceful fallback note.
   ========================================================================== */
(function () {
  "use strict";
  const Nova = window.NovaRender;
  const { el, esc } = Nova;

  /* Protocol shape is {type, data:{...}}, but models frequently emit the
     fields flat ({type, title, message}). Accept both - dropping a valid
     component because of nesting renders an empty slot. */
  function componentData(comp) {
    if (comp.data && typeof comp.data === "object") return comp.data;
    const flat = {};
    Object.keys(comp).forEach((k) => { if (k !== "type") flat[k] = comp[k]; });
    return flat;
  }

  function renderComponent(comp, host) {
    comp = Object.assign({}, comp, { data: componentData(comp) });
    const fn = Nova.ComponentRegistry.getComponent(comp.type);
    const slot = el("div", { class: "nova-comp-slot" });
    if (!fn) {
      // Unknown component type: never lose the content - render it as a
      // readable generic card instead of an error note.
      const data = comp.data;
      // Models invent list-like types ("bullet_list", "steps", ...) with an
      // `items` array - render those as a real list instead of raw JSON.
      if (data && typeof data === "object" && Array.isArray(data.items)) {
        const listFn = Nova.ComponentRegistry.getComponent("list");
        if (listFn) {
          try {
            const node = listFn({ items: data.items, ordered: data.ordered, title: data.title });
            if (node) {
              slot.append(node);
              host.append(slot);
              return;
            }
          } catch (_) { /* fall through to generic card */ }
        }
      }
      const card = el("div", { class: "nova-comp-card", style: "padding:10px 12px;border:1px solid var(--border-1);border-radius:10px;background:var(--bg-1)" });
      card.append(el("div", { class: "t-xs tx-3", style: "margin-bottom:6px;text-transform:uppercase;letter-spacing:.06em" }, `✦ ${esc(comp.type || "component")}`));
      const text = typeof data === "string" ? data
        : data && typeof data === "object" && typeof data.text === "string" ? data.text
        : JSON.stringify(data ?? {}, null, 2);
      card.append(el("div", { style: "white-space:pre-wrap;font-size:13px" }, String(text).slice(0, 4000)));
      slot.append(card);
      host.append(slot);
      return;
    }
    try {
      const node = fn(comp.data || {});
      if (node) slot.append(node);
    } catch (e) {
      slot.append(
        el("div", { class: "nova-unsupported" }, `Failed to render ${esc(comp.type)}: ${esc(e.message)}`)
      );
    }
    host.append(slot);
  }

  // Only http(s) URLs may become links or image sources.
  function safeHttpUrl(u) {
    try {
      const p = new URL(String(u || ""));
      return p.protocol === "http:" || p.protocol === "https:" ? p.href : "";
    } catch (_) {
      return "";
    }
  }

  function renderSources(sources, host) {
    if (!sources || !sources.length) return;
    const wrap = el("div", { class: "nova-sources" });
    wrap.append(el("div", { class: "nova-sources-label" }, "Sources"));
    const list = el("div", { class: "nova-sources-list" });
    sources.forEach((s) => {
      const url = safeHttpUrl(s && s.url);
      const item = url
        ? el("a", { class: "nova-source", href: url, target: "_blank", rel: "noopener" })
        : el("div", { class: "nova-source" });
      const fav = safeHttpUrl(s && s.favicon);
      if (fav)
        item.append(el("img", { class: "nova-fav", src: fav, alt: "" }));
      item.append(el("span", { class: "nova-source-title" }, s.title || s.url || ""));
      if (s.source) item.append(el("span", { class: "nova-source-name" }, s.source));
      list.append(item);
    });
    wrap.append(list);
    host.append(wrap);
  }

  function renderAttachments(attachments, host) {
    if (!attachments || !attachments.length) return;
    const files = attachments.map((a) => ({
      name: a.name,
      url: a.url,
      mime_type: a.mime_type || a.type,
      size: a.size,
    }));
    host.append(Nova.MediaRenderer.filePreview({ files }));
  }

  // Main entry: render a plan into a host element.
  // opts: { message, showActions, showSuggestions }
  function render(plan, host, opts) {
    opts = opts || {};
    host.innerHTML = "";
    host.classList.add("nova-response");

    if (plan.kind === "envelope") {
      renderEnvelope(plan, host, opts);
    } else if (plan.kind === "markdown") {
      host.innerHTML = Nova.MarkdownRenderer.render(plan.text || "");
      Nova.MarkdownRenderer.upgrade(host);
    } else if (plan.kind === "mixed") {
      renderSegments(plan.segments || [], host);
    }

    return host;
  }

  function renderEnvelope(plan, host, opts) {
    const env = plan.envelope;
    // Prose content (envelope.content or surrounding prose). When the
    // envelope carries no components, segment the content so markdown
    // tables/code/lists still become native components in order - prose
    // stays prose, nothing is duplicated or inferred.
    const prose = plan.prose != null ? plan.prose : env.content || "";
    const comps = env.components || [];
    if (prose && prose.trim() && !comps.length &&
        Nova.ResponseClassifier && Nova.ResponseClassifier.segmentMarkdown) {
      const segs = Nova.ResponseClassifier.segmentMarkdown(prose);
      if (segs && segs.length && segs.some(s => s.type !== "markdown")) {
        renderSegments(segs, host);
      } else if (prose && prose.trim()) {
        const mdHost = el("div", { class: "nova-prose" });
        mdHost.innerHTML = Nova.MarkdownRenderer.render(prose);
        Nova.MarkdownRenderer.upgrade(mdHost);
        host.append(mdHost);
      }
    } else if (prose && prose.trim()) {
      const mdHost = el("div", { class: "nova-prose" });
      mdHost.innerHTML = Nova.MarkdownRenderer.render(prose);
      Nova.MarkdownRenderer.upgrade(mdHost);
      host.append(mdHost);
    }

    // Components in order, laid out as widget tiles: small component
    // types (see Nova.TILE_TYPES) pack side by side, wide ones span the
    // full row.
    if (comps.length) {
      const grid = el("div", { class: "nova-comp-grid" });
      comps.forEach((c) => {
        renderComponent(c, grid);
        const slot = grid.lastElementChild;
        if (slot && Nova.isTile && Nova.isTile(c && c.type))
          slot.classList.add("nova-tile");
      });
      host.append(grid);
    }

    // Top-level visualization hint.
    if (env.visualization) {
      renderComponent({ type: "chart", data: env.visualization }, host);
    }

    // Attachments.
    renderAttachments(env.attachments, host);

    // Sources.
    if (opts.richSources && Array.isArray(env.sources) && env.sources.length &&
        !comps.some(c => c.type === "search_result")) {
      const results = env.sources.map(s => ({
        title: s.title || s.url || "Source",
        url: safeHttpUrl(s.url),
        description: s.description || s.snippet || "",
      }));
      renderComponent({
        type: "search_result",
        data: { title: "Sources consulted", results },
      }, host);
    } else {
      renderSources(env.sources, host);
    }

    // Suggested prompts (honor showSuggestions:false).
    const prompts = env.suggested_prompts;
    if (prompts && prompts.length && opts.showSuggestions !== false) {
      const sp = Nova.SuggestedPrompts.render(prompts);
      if (sp) host.append(sp);
    }
  }

  function renderSegments(segments, host) {
    segments.forEach((s) => {
      if (s.type === "markdown") {
        const md = Nova.MarkdownRenderer.render(s.text || "");
        if (md.trim()) {
          const wrap = el("div", { class: "nova-prose" });
          wrap.innerHTML = md;
          Nova.MarkdownRenderer.upgrade(wrap);
          host.append(wrap);
        }
      } else {
        renderComponent(s, host);
      }
    });
  }

  // Render a fully-classified message (content + actions). Used by chat.js
  // for completed (non-streaming) messages.
  function renderMessage(message, host, opts) {
    opts = opts || {};
    host.innerHTML = "";
    host.classList.add("nova-response");
    // Accept both chat-shaped ({text}) and API-shaped ({content}) messages -
    // a caller passing {content} used to render an empty pane with only the
    // actions bar, which is exactly what the research page did.
    const text = message.text ?? message.content ?? "";
    const plan = Nova.ResponseClassifier.classify(text);
    render(plan, host, { ...opts, message });

    // Infer suggestions only when none supplied and content warrants them.
    // Envelopes render their own suggested_prompts in renderEnvelope; only
    // infer for plain markdown responses so chips never appear twice.
    if (message.role !== "user" && !message.failed && plan.kind !== "envelope" &&
        opts.showSuggestions !== false) {
      const prompts = Nova.SuggestedPrompts.infer(text);
      if (prompts && prompts.length) {
        const sp = Nova.SuggestedPrompts.render(prompts);
        if (sp) host.append(sp);
      }
    }

    if (opts.showActions !== false) {
      const actions = Nova.MessageActions.render(message);
      host.append(actions);
    }
    return host;
  }

  Nova.componentData = componentData;
  Nova.ResponseRenderer = { render, renderMessage, renderComponent, renderEnvelope, renderSegments };
})();
