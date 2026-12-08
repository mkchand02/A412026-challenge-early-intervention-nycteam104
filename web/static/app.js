/* First Milestones Chat App + Appended Recommended Pathway Controller */

(function () {
  "use strict";

  const state = {
    sessionId: `sess_${Math.random().toString(36).slice(2, 10)}`,
    busy: false,
    pathways: [],
    activePathwayId: null,
  };

  let els = {};

  function initMermaid() {
    if (window.mermaid) {
      window.mermaid.initialize({
        startOnLoad: false,
        theme: "base",
        themeVariables: {
          primaryColor: "#E6F2F4",
          primaryTextColor: "#0F212B",
          primaryBorderColor: "#0F4C5C",
          lineColor: "#4C6270",
          fontFamily: "Plus Jakarta Sans, sans-serif",
        },
      });
    }
  }

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const info = await res.json();
      els.stateTag.textContent = `${info.state || "NY"} · Part C`;
      const isBq = String(info.backend || "").toLowerCase() === "bigquery";
      els.backendLabel.textContent = isBq ? "BigQuery Graph" : "Local Parquet";
      els.backendPill.title = `${info.backend_detail || info.backend} · Model: ${info.model}`;
      els.backendDot.classList.toggle("warn", !isBq);
    } catch {
      els.backendLabel.textContent = "Offline";
      els.backendDot.classList.add("warn");
    }
  }

  function syncAppendedSectionVisibility() {
    const showAppended = state.pathways.length > 0;
    els.appendedSection.classList.toggle("visible", showAppended);
    document.body.classList.toggle("has-appended-pathway", showAppended);
    if (showAppended) {
      renderAppendedHistoryTabs();
      const pkg =
        state.pathways.find((p) => p.pathway_id === state.activePathwayId) ||
        state.pathways[state.pathways.length - 1];
      if (pkg) {
        state.activePathwayId = pkg.pathway_id;
        window.FirstMilestonesUI.renderPathwayView(els.appendedHost, pkg);
      }
    }
  }

  function renderAppendedHistoryTabs() {
    if (state.pathways.length <= 1) {
      els.appendedHistoryTabs.innerHTML = "";
      return;
    }
    const { formatDays } = window.FirstMilestonesUI;
    els.appendedHistoryTabs.innerHTML = state.pathways
      .map((pkg, idx) => {
        const rec = pkg.pathway_result && pkg.pathway_result.recommended;
        const county = (pkg.tract_context && pkg.tract_context.county || "").replace(" County", "");
        const prefix = county ? `${county} · ` : "";
        const label = rec
          ? `Case #${idx + 1} (${prefix}~${formatDays(rec.est_total_days)})`
          : `Case #${idx + 1} (${prefix}Escalation)`;
        const active = pkg.pathway_id === state.activePathwayId ? " active" : "";
        return `<button type="button" class="history-tab${active}" data-hist-id="${pkg.pathway_id}">${label}</button>`;
      })
      .join("");

    els.appendedHistoryTabs.querySelectorAll("[data-hist-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-hist-id");
        const found = state.pathways.find((p) => p.pathway_id === id);
        if (found) {
          state.activePathwayId = found.pathway_id;
          renderAppendedHistoryTabs();
          window.FirstMilestonesUI.renderPathwayView(els.appendedHost, found);
        }
      });
    });
  }

  function jumpToAppendedPathway(pathwayId) {
    if (pathwayId) {
      state.activePathwayId = pathwayId;
    }
    syncAppendedSectionVisibility();
    els.appendedSection.scrollIntoView({ behavior: "smooth", block: "start" });
    els.appendedHost.classList.remove("pulse-highlight");
    void els.appendedHost.offsetWidth;
    els.appendedHost.classList.add("pulse-highlight");
  }

  function handleIncomingPathway(pkg, isNew) {
    if (!pkg || !pkg.pathway_id) return;
    const existingIdx = state.pathways.findIndex((p) => p.pathway_id === pkg.pathway_id);
    if (existingIdx >= 0) {
      state.pathways[existingIdx] = pkg;
    } else {
      state.pathways.push(pkg);
    }
    state.activePathwayId = pkg.pathway_id;
    syncAppendedSectionVisibility();

    if (isNew) {
      setTimeout(() => {
        els.appendedHost.classList.remove("pulse-highlight");
        void els.appendedHost.offsetWidth;
        els.appendedHost.classList.add("pulse-highlight");
      }, 120);
    }
  }

  function buildPathwayCallout(pkg) {
    const { escapeHtml, formatDays, formatMiles, routeSummaryNames } = window.FirstMilestonesUI;
    const pr = pkg.pathway_result || {};
    const rec = pr.recommended;
    const esc = pr.escalation;
    const clock = pkg.clock_days || 45;

    const div = document.createElement("div");
    div.className = `pathway-callout${esc ? " escalation" : ""}`;
    div.dataset.pathwayId = pkg.pathway_id;

    const escLabel =
      esc && esc.status === "COMPLIANT_BUT_TRANSPORT_BARRIER"
        ? "Transportation support needed"
        : esc
          ? "Supervisor escalation needed"
          : "";

    const spare = rec ? Math.round(Number(rec.days_to_spare ?? clock - rec.est_total_days)) : 0;
    const statsHtml = rec
      ? `
        <span><strong>~${escapeHtml(formatDays(rec.est_total_days))}</strong> of ${clock}-day limit (${escapeHtml(spare)}d buffer)</span>
        <span>·</span>
        <span>Evaluation center ${escapeHtml(formatMiles(rec.eval_hub_km))} away</span>
        ${escLabel ? `<span>·</span><span style="color:var(--warn);font-weight:600;">${escapeHtml(escLabel)}</span>` : ""}
      `
      : `<span style="color:var(--danger);font-weight:600;">${escapeHtml(escLabel || "No local option within 45 days")}</span>`;

    div.innerHTML = `
      <div class="pathway-callout-info">
        <div class="pathway-callout-eyebrow">
          <span>Recommended Care Path Added Below</span>
        </div>
        <div class="pathway-callout-route" style="font-family:var(--font-sans);">${escapeHtml(rec ? routeSummaryNames(rec) : "See escalation options below")}</div>
        <div class="pathway-callout-stats">${statsHtml}</div>
      </div>
      <div class="pathway-callout-actions"></div>
    `;

    const actionsEl = div.querySelector(".pathway-callout-actions");
    const jumpBtn = document.createElement("button");
    jumpBtn.type = "button";
    jumpBtn.className = "btn btn-primary btn-sm";
    jumpBtn.innerHTML = "View Care Path Below &darr;";
    jumpBtn.addEventListener("click", () => jumpToAppendedPathway(pkg.pathway_id));
    actionsEl.appendChild(jumpBtn);

    return div;
  }

  function hideWelcome() {
    if (els.welcomeState) {
      els.welcomeState.style.display = "none";
    }
  }

  function scrollChatToBottom() {
    els.chatMessages.scrollTop = els.chatMessages.scrollHeight;
  }

  function appendUserMessage(text) {
    hideWelcome();
    const { escapeHtml } = window.FirstMilestonesUI;
    const row = document.createElement("div");
    row.className = "msg-row user";
    const time = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    row.innerHTML = `
      <div class="msg-meta"><span>Coordinator</span><span>·</span><span>${escapeHtml(time)}</span></div>
      <div class="msg-bubble">${escapeHtml(text).replace(/\n/g, "<br/>")}</div>
    `;
    els.chatMessages.appendChild(row);
    scrollChatToBottom();
  }

  function createAssistantPlaceholder() {
    hideWelcome();
    const { escapeHtml } = window.FirstMilestonesUI;
    const row = document.createElement("div");
    row.className = "msg-row assistant";
    const time = new Date().toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    row.innerHTML = `
      <div class="msg-meta"><strong>First Milestones</strong><span>·</span><span>${escapeHtml(time)}</span></div>
      <div class="msg-bubble">
        <div class="activity-bar" style="display:none"></div>
        <div class="typing-status">
          <span class="spinner"></span>
          <span class="typing-label">Thinking &amp; routing to specialists…</span>
        </div>
        <div class="md-content" style="display:none"></div>
      </div>
    `;
    els.chatMessages.appendChild(row);
    scrollChatToBottom();
    return {
      row,
      bubble: row.querySelector(".msg-bubble"),
      activityBar: row.querySelector(".activity-bar"),
      typingStatus: row.querySelector(".typing-status"),
      typingLabel: row.querySelector(".typing-label"),
      mdContent: row.querySelector(".md-content"),
      chips: new Map(),
    };
  }

  function updateActivityChip(holder, payload) {
    holder.activityBar.style.display = "flex";
    const key = payload.name || "tool";
    let chip = holder.chips.get(key);
    if (!chip) {
      chip = document.createElement("span");
      chip.className = "specialist-chip running";
      holder.activityBar.appendChild(chip);
      holder.chips.set(key, chip);
    }
    if (payload.status === "done") {
      chip.className = "specialist-chip done";
      chip.innerHTML = `&#10003; ${window.FirstMilestonesUI.escapeHtml(payload.label || key)}`;
    } else {
      chip.className = "specialist-chip running";
      chip.innerHTML = `<span class="spinner"></span> ${window.FirstMilestonesUI.escapeHtml(payload.label || key)}`;
      holder.typingLabel.textContent = `${payload.verb || "Working"}…`;
    }
    scrollChatToBottom();
  }

  async function renderInlineMermaidBlocks(container) {
    const codeBlocks = container.querySelectorAll("pre > code.language-mermaid");
    let idx = 0;
    for (const codeEl of codeBlocks) {
      const pre = codeEl.parentElement;
      const src = codeEl.textContent || "";
      const box = document.createElement("div");
      box.className = "mermaid-inline-box";
      pre.replaceWith(box);
      await window.FirstMilestonesUI.renderMermaidInto(
        box,
        src,
        `inline_mermaid_${Date.now()}_${idx++}`
      );
    }
  }

  async function finalizeAssistantMessage(holder, result) {
    holder.typingStatus.style.display = "none";
    holder.mdContent.style.display = "block";
    holder.mdContent.innerHTML = window.FirstMilestonesUI.renderMarkdownSafe(result.reply || "");

    if (Array.isArray(result.specialists) && result.specialists.length) {
      holder.activityBar.style.display = "flex";
      result.specialists.forEach((s) => {
        updateActivityChip(holder, { name: s.name, label: s.label, status: "done" });
      });
    }

    await renderInlineMermaidBlocks(holder.mdContent);

    if (result.pathway) {
      const callout = buildPathwayCallout(result.pathway);
      holder.bubble.appendChild(callout);
      handleIncomingPathway(result.pathway, Boolean(result.is_new_pathway));
    }

    scrollChatToBottom();
  }

  function showAssistantError(holder, message, hint) {
    const { escapeHtml } = window.FirstMilestonesUI;
    holder.row.classList.add("error");
    holder.typingStatus.style.display = "none";
    holder.mdContent.style.display = "block";
    holder.mdContent.innerHTML = `
      <p><strong>Unable to complete request:</strong> ${escapeHtml(message || "Unknown error")}</p>
      ${hint ? `<p style="font-size:0.84rem;opacity:0.9;">${escapeHtml(hint)}</p>` : ""}
    `;
    scrollChatToBottom();
  }

  function setBusy(busy) {
    state.busy = busy;
    els.sendBtn.disabled = busy;
    els.quickPreviewBtn.disabled = busy;
  }

  async function sendChatMessage(text) {
    const msg = (text || "").trim();
    if (!msg || state.busy) return;

    setBusy(true);
    appendUserMessage(msg);
    const holder = createAssistantPlaceholder();

    try {
      const response = await fetch("/api/chat/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: msg, session_id: state.sessionId }),
      });

      if (!response.ok || !response.body) {
        throw new Error(`Server returned HTTP ${response.status}`);
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });

        const frames = buffer.split("\n\n");
        buffer = frames.pop() || "";

        for (const frame of frames) {
          if (!frame.trim()) continue;
          let eventName = "message";
          const dataLines = [];
          for (const line of frame.split("\n")) {
            if (line.startsWith("event:")) {
              eventName = line.slice(6).trim();
            } else if (line.startsWith("data:")) {
              dataLines.push(line.slice(5).trim());
            }
          }
          if (!dataLines.length) continue;
          const payload = JSON.parse(dataLines.join("\n"));

          if (eventName === "activity") {
            updateActivityChip(holder, payload);
          } else if (eventName === "done") {
            finished = true;
            await finalizeAssistantMessage(holder, payload);
          } else if (eventName === "error") {
            finished = true;
            showAssistantError(holder, payload.error, payload.hint);
          }
        }
      }

      if (!finished) {
        showAssistantError(holder, "Stream closed before receiving a response.");
      }
    } catch (err) {
      showAssistantError(
        holder,
        err.message || String(err),
        "Ensure the First Milestones web server is running."
      );
    } finally {
      setBusy(false);
    }
  }

  async function loadDemoPreview(scenario = "bronx_speech") {
    if (state.busy) return;
    setBusy(true);
    try {
      const res = await fetch("/api/demo/pathway", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scenario, session_id: state.sessionId }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      appendUserMessage(data.prompt);
      const holder = createAssistantPlaceholder();
      await finalizeAssistantMessage(holder, data);
      if (data.pathway) {
        setTimeout(() => {
          els.appendedSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }, 180);
      }
    } catch (err) {
      const holder = createAssistantPlaceholder();
      showAssistantError(holder, err.message || String(err));
    } finally {
      setBusy(false);
    }
  }

  async function resetConversation() {
    if (state.busy) return;
    const oldId = state.sessionId;
    state.sessionId = `sess_${Math.random().toString(36).slice(2, 10)}`;
    state.pathways = [];
    state.activePathwayId = null;

    fetch(`/api/sessions/${encodeURIComponent(oldId)}`, { method: "DELETE" }).catch(() => {});

    Array.from(els.chatMessages.children).forEach((child) => {
      if (child !== els.welcomeState) child.remove();
    });
    els.welcomeState.style.display = "flex";
    syncAppendedSectionVisibility();
    els.chatInput.focus();
  }

  function autoResizeInput() {
    els.chatInput.style.height = "auto";
    els.chatInput.style.height = `${Math.min(els.chatInput.scrollHeight, 150)}px`;
  }

  window.addEventListener("DOMContentLoaded", () => {
    initMermaid();

    els = {
      stateTag: document.getElementById("state-tag"),
      backendPill: document.getElementById("backend-pill"),
      backendDot: document.getElementById("backend-dot"),
      backendLabel: document.getElementById("backend-label"),
      newChatBtn: document.getElementById("new-chat-btn"),
      quickPreviewBtn: document.getElementById("quick-preview-btn"),
      chatMessages: document.getElementById("chat-messages"),
      welcomeState: document.getElementById("welcome-state"),
      chatForm: document.getElementById("chat-form"),
      chatInput: document.getElementById("chat-input"),
      sendBtn: document.getElementById("send-btn"),
      appendedSection: document.getElementById("appended-pathway-section"),
      appendedHistoryTabs: document.getElementById("appended-history-tabs"),
      appendedHost: document.getElementById("appended-pathway-host"),
      backToChatBtn: document.getElementById("back-to-chat-btn"),
      printPathwayBtn: document.getElementById("print-pathway-btn"),
    };

    els.newChatBtn.addEventListener("click", resetConversation);
    els.quickPreviewBtn.addEventListener("click", () => loadDemoPreview("bronx_speech"));
    els.printPathwayBtn.addEventListener("click", () => window.print());

    els.backToChatBtn.addEventListener("click", () => {
      window.scrollTo({ top: 0, behavior: "smooth" });
      els.chatInput.focus();
    });

    document.querySelectorAll(".starter-card[data-prompt]").forEach((btn) => {
      btn.addEventListener("click", () => {
        sendChatMessage(btn.getAttribute("data-prompt"));
      });
    });

    document.querySelectorAll("[data-demo]").forEach((btn) => {
      btn.addEventListener("click", () => {
        loadDemoPreview(btn.getAttribute("data-demo"));
      });
    });

    els.chatInput.addEventListener("input", autoResizeInput);
    els.chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        els.chatForm.requestSubmit();
      }
    });

    els.chatForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = els.chatInput.value;
      if (!val.trim() || state.busy) return;
      els.chatInput.value = "";
      autoResizeInput();
      sendChatMessage(val);
    });

    loadHealth();
  });
})();
