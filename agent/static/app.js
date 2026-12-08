let APP = {
  sessionState: null,
  history: [],
  bigquerySql: {},
  adkStatus: null,
  sending: false,
};

function escapeHtml(str) {
  return String(str || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function formatMarkdownLite(text) {
  return escapeHtml(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(
      /`([^`]+)`/g,
      "<code style='background:#08101f;padding:1px 5px;border-radius:4px;color:#9cdcfe;'>$1</code>"
    )
    .replace(/\n/g, "<br/>");
}

function updateAdkBadge(status) {
  if (!status) return;
  APP.adkStatus = status;
  const badge = document.getElementById("adk-mode-badge");
  if (!badge) return;
  badge.textContent = "🤖 " + status.status_label;
  badge.className = status.api_key_configured ? "badge badge-green" : "badge badge-amber";
}

async function bootstrap() {
  const res = await fetch("/api/bootstrap");
  const data = await res.json();
  APP.bigquerySql = data.bigquery_sql || {};
  updateAdkBadge(data.adk_status);
  APP.sessionState = data.initial_turn.session_state;
  APP.history = [
    { role: "user", text: data.initial_prompt },
    {
      role: "assistant",
      text: data.initial_turn.assistant_reply,
      toolCalls: data.initial_turn.tool_calls,
    },
  ];

  renderStarterChips(data.starter_prompts);
  renderContextStrip();
  renderChatHistory();
  renderBrief(data.initial_turn.brief);
  bindEvents();
}

function bindEvents() {
  const form = document.getElementById("chat-form");
  const input = document.getElementById("chat-input");

  // Submit on Enter (without Shift); allow Shift+Enter for newline
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      form.requestSubmit ? form.requestSubmit() : form.dispatchEvent(new Event("submit", { cancelable: true }));
    }
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (APP.sending) return;
    const msg = input.value.trim();
    if (!msg) return;
    input.value = "";
    await sendTurn(msg);
    input.focus();
  });

  document.getElementById("btn-reset").addEventListener("click", async () => {
    const res = await fetch("/api/reset", { method: "POST" });
    const turn = await res.json();
    APP.sessionState = turn.session_state;
    updateAdkBadge(turn.adk_status);
    APP.history = [
      {
        role: "user",
        text: "Reset to baseline: 20-month-old bilingual Spanish referral under CalViva Medicaid in West Fresno (93706).",
      },
      { role: "assistant", text: turn.assistant_reply, toolCalls: turn.tool_calls },
    ];
    renderContextStrip();
    renderChatHistory();
    renderBrief(turn.brief);
  });

  // Code & SQL Modal
  const sqlModal = document.getElementById("sql-modal");
  document.getElementById("btn-open-sql").addEventListener("click", () => {
    const body = document.getElementById("sql-modal-body");
    body.innerHTML = Object.entries(APP.bigquerySql)
      .map(
        ([fname, content]) => `
        <div style="margin-bottom:14px;">
          <div style="font-size:12px;font-weight:700;color:var(--primary);margin-bottom:4px;">${escapeHtml(fname)}</div>
          <pre class="gql-box">${escapeHtml(content)}</pre>
        </div>`
      )
      .join("");
    sqlModal.classList.add("open");
  });
  document.getElementById("btn-close-sql").addEventListener("click", () => {
    sqlModal.classList.remove("open");
  });

  // Gemini API Key Modal
  const keyModal = document.getElementById("key-modal");
  document.getElementById("btn-open-key").addEventListener("click", () => {
    keyModal.classList.add("open");
    document.getElementById("api-key-input").focus();
  });
  document.getElementById("btn-close-key").addEventListener("click", () => {
    keyModal.classList.remove("open");
  });
  document.getElementById("btn-save-key").addEventListener("click", async () => {
    const apiKey = document.getElementById("api-key-input").value.trim();
    const res = await fetch("/api/adk-key", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: apiKey }),
    });
    const out = await res.json();
    updateAdkBadge(out.adk_status);
    keyModal.classList.remove("open");
  });
}

function renderStarterChips(starters) {
  const wrap = document.getElementById("starter-chips");
  wrap.innerHTML = starters
    .map(
      (s, i) => `
      <button type="button" class="chip-btn" data-idx="${i}">
        <span style="color:var(--primary);font-weight:700;">${escapeHtml(s.track)}:</span> ${escapeHtml(s.label)}
      </button>`
    )
    .join("");

  wrap.querySelectorAll(".chip-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (APP.sending) return;
      const s = starters[Number(btn.dataset.idx)];
      sendTurn(s.prompt);
    });
  });
}

async function sendTurn(message) {
  APP.sending = true;
  const sendBtn = document.getElementById("btn-send");
  if (sendBtn) {
    sendBtn.disabled = true;
    sendBtn.textContent = "Running ADK…";
  }

  const priorHistory = APP.history.map((h) => ({ role: h.role, text: h.text }));
  APP.history.push({ role: "user", text: message });
  APP.history.push({ role: "assistant", text: "Running ADK agent tools…", toolCalls: [] });
  renderChatHistory();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        session_state: APP.sessionState,
        history: priorHistory,
      }),
    });
    const turn = await res.json();
    APP.history.pop();
    if (!res.ok || turn.error) {
      APP.history.push({
        role: "assistant",
        text: "Error from server: " + (turn.error || res.statusText),
        toolCalls: [],
      });
    } else {
      APP.sessionState = turn.session_state;
      updateAdkBadge(turn.adk_status);
      APP.history.push({
        role: "assistant",
        text: turn.assistant_reply,
        toolCalls: turn.tool_calls,
      });
      renderContextStrip();
      renderBrief(turn.brief);
    }
  } catch (err) {
    APP.history.pop();
    APP.history.push({
      role: "assistant",
      text: "Connection error reaching local ADK server: " + String(err),
      toolCalls: [],
    });
  } finally {
    APP.sending = false;
    if (sendBtn) {
      sendBtn.disabled = false;
      sendBtn.textContent = "Send";
    }
    renderChatHistory();
  }
}

function renderContextStrip() {
  const s = APP.sessionState;
  document.getElementById("turn-badge").textContent = `Turn ${s.turn_count}`;
  document.getElementById("context-pills").innerHTML = `
    <span class="pill primary">${escapeHtml(s.child_label || "Child")} · ${escapeHtml(s.age_months)}m</span>
    <span class="pill primary">ZCTA ${escapeHtml(s.geoid)}</span>
    <span class="pill">${escapeHtml(s.language)}</span>
    <span class="pill">${escapeHtml(s.medicaid_mco)}</span>
    <span class="pill">Eval: ${escapeHtml(s.disciplines.join(", "))}</span>
    <span class="pill">${s.require_home_visit ? "Home Visit Required" : "Clinic or Home"}</span>
    <span class="pill">Clock: Day ${escapeHtml(s.elapsed_days)}/45</span>
  `;
}

function renderChatHistory() {
  const wrap = document.getElementById("chat-messages");
  wrap.innerHTML = APP.history
    .map((m) => {
      if (m.role === "user") {
        return `<div class="msg user">${escapeHtml(m.text)}</div>`;
      }
      const toolsHtml = (m.toolCalls || [])
        .map(
          (t) => `
          <div class="tool-item">
            <div style="display:flex;justify-content:space-between;gap:6px;">
              <strong style="color:var(--primary);">⚙ ${escapeHtml(t.tool)}</strong>
              <span style="color:var(--muted);">${escapeHtml(t.target)}</span>
            </div>
            <div style="color:var(--muted);margin-top:2px;">${escapeHtml(t.summary)}</div>
            ${
              t.iso_gql
                ? `<details style="margin-top:4px;"><summary style="cursor:pointer;color:var(--primary);">View Executed BigQuery ISO GQL</summary><pre class="gql-box">${escapeHtml(t.iso_gql)}</pre></details>`
                : ""
            }
          </div>`
        )
        .join("");

      return `
        <div class="msg assistant">
          <div>${formatMarkdownLite(m.text)}</div>
          ${toolsHtml ? `<div class="tool-trace">${toolsHtml}</div>` : ""}
        </div>`;
    })
    .join("");
  wrap.scrollTop = wrap.scrollHeight;
}

function buildTracedGraphSvg(brokenChain, recRoute) {
  const bHops = brokenChain.hops;
  const rHops = recRoute ? recRoute.traced_hops : [];

  const brokenNodes = [bHops[0].from_name, ...bHops.map((h) => h.to_name)];
  const recNodes = rHops.length ? [rHops[0].from_name, ...rHops.map((h) => h.to_name)] : [];

  const short = (s) => (s.length > 22 ? s.slice(0, 20) + "…" : s);

  return `
    <svg viewBox="0 0 820 235" style="width:100%;height:auto;background:#090f1d;border:1px solid var(--border);border-radius:10px;display:block;">
      <defs>
        <marker id="arr-red" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
          <path d="M0,0 L8,4 L0,8 Z" fill="#f87171" />
        </marker>
        <marker id="arr-green" markerWidth="8" markerHeight="8" refX="7" refY="4" orient="auto">
          <path d="M0,0 L8,4 L0,8 Z" fill="#34d399" />
        </marker>
      </defs>

      <text x="16" y="24" fill="#f87171" font-size="12" font-weight="700">
        UNASSISTED FLAT-DIRECTORY LOOP (${bHops.length} HOPS → DAY ${brokenChain.total_days} BREACH)
      </text>

      ${brokenNodes
        .map((n, idx) => {
          const stepW = 780 / brokenNodes.length;
          const x = 16 + idx * stepW;
          const boxW = Math.min(138, stepW - 22);
          const isHub = n.includes("Paper-Fax");
          const stroke = isHub ? "#fbbf24" : "#f87171";
          const line =
            idx < bHops.length
              ? `<line x1="${x + boxW}" y1="62" x2="${x + stepW - 4}" y2="62" stroke="#f87171" stroke-width="2" stroke-dasharray="4,3" marker-end="url(#arr-red)" />
                 <text x="${x + boxW + 3}" y="53" fill="#fbbf24" font-size="11" font-weight="600">+${bHops[idx].days_elapsed}d</text>`
              : "";
          return `
            <rect x="${x}" y="38" width="${boxW}" height="48" rx="8" fill="#171f34" stroke="${stroke}" stroke-width="1.6" />
            <text x="${x + 8}" y="59" fill="#eaf0fa" font-size="11" font-weight="600">${escapeHtml(short(n))}</text>
            <text x="${x + 8}" y="75" fill="#93a5c4" font-size="11">${isHub ? "BOTTLENECK HUB" : idx === brokenNodes.length - 1 ? "Day " + brokenChain.total_days + " (>45d!)" : "Hop Node"}</text>
            ${line}
          `;
        })
        .join("")}

      <text x="16" y="132" fill="#34d399" font-size="12" font-weight="700">
        ${
          recRoute
            ? `RECOMMENDED <=45-DAY VERIFIED ROUTE (${rHops.length} STEPS → IFSP DAY ${recRoute.projected_ifsp_days} · ${recRoute.safety_buffer_days}d BUFFER)`
            : "NO STANDARD IN-NETWORK <=45-DAY PATH — ESCALATE TO SINGLE-CASE OVERRIDE"
        }
      </text>

      ${recNodes
        .map((n, idx) => {
          const stepW = 780 / recNodes.length;
          const x = 16 + idx * stepW;
          const boxW = Math.min(165, stepW - 28);
          const line =
            idx < rHops.length
              ? `<line x1="${x + boxW}" y1="174" x2="${x + stepW - 4}" y2="174" stroke="#34d399" stroke-width="2.2" marker-end="url(#arr-green)" />
                 <text x="${x + boxW + 4}" y="165" fill="#34d399" font-size="11" font-weight="700">+${rHops[idx].days_elapsed}d</text>`
              : "";
          return `
            <rect x="${x}" y="148" width="${boxW}" height="52" rx="8" fill="#102626" stroke="#34d399" stroke-width="1.8" />
            <text x="${x + 8}" y="170" fill="#eaf0fa" font-size="11.5" font-weight="700">${escapeHtml(short(n))}</text>
            <text x="${x + 8}" y="187" fill="#a7f3d0" font-size="11">${idx < rHops.length ? escapeHtml(rHops[idx].day_window) : "Mandate Met"}</text>
            ${line}
          `;
        })
        .join("")}
    </svg>
  `;
}

function renderBrief(brief) {
  const pane = document.getElementById("brief-pane");
  const nb = brief.neighborhood_profile;
  const rec = brief.section_2_recommended_45d_route;
  const backup = brief.backup_route;
  const broken = brief.section_1_traced_paths.broken_multi_hop_chain;
  const hub = brief.section_3_regional_bounce_hub;
  const eq = brief.section_4_equity_audit;
  const note = brief.section_5_caregiver_action_note;
  const isOutreach = brief.generated_for_track === "track_3_outreach";

  pane.innerHTML = `
    <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:10px;margin-bottom:14px;">
      <div>
        <div class="eyebrow">Deliverable ("You in hand") · Synchronized With ADK Agent</div>
        <h2 style="margin:2px 0 0;font-size:19px;">45-Day Pathway & Bottleneck Brief</h2>
      </div>
      <span class="badge ${eq.audit_passed ? "badge-green" : "badge-amber"}">
        Equity Audit: ${eq.audit_passed ? "PASSED" : "OVERRIDE"} · ZCTA ${escapeHtml(nb.geoid)} (${escapeHtml(nb.neighborhood_name)})
      </span>
    </div>

    <div class="brief-section">
      <div class="sec-num">1 · Traced Multi-Hop Referral Paths (BigQuery Property Graph)</div>
      <div class="sec-title">3-to-4-Hop Bounce Loop vs. Verified &le;45-Day Path</div>
      ${buildTracedGraphSvg(broken, rec)}
      <div style="margin-top:10px;display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:8px;font-size:11.5px;">
        ${broken.hops
          .map(
            (h) => `
          <div style="background:#141c2f;border-left:3px solid var(--red);padding:7px 9px;border-radius:0 8px 8px 0;">
            <strong>Hop ${h.hop_seq} (+${h.days_elapsed}d):</strong> ${escapeHtml(h.to_name)}<br/>
            <span style="color:var(--muted);">${escapeHtml(h.note)}</span>
          </div>`
          )
          .join("")}
      </div>
    </div>

    <div class="brief-section">
      <div class="sec-num">2 · Recommended &le;45-Day Route & Last-Minute Contact</div>
      ${
        rec
          ? `
        <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
          <div class="sec-title" style="margin:2px 0;">${escapeHtml(rec.evaluator_name)}</div>
          <span class="badge badge-green">IFSP Day ${rec.projected_ifsp_days} / 45 (${rec.safety_buffer_days}d Buffer)</span>
        </div>
        <div style="font-size:12.5px;color:var(--muted);">
          Traced Hops: <strong style="color:var(--text);">${escapeHtml(rec.node_chain_names.join(" → "))}</strong> ·
          Queue: <strong>${rec.queue_wait_days}d</strong> · Eval Turnaround: <strong>${rec.eval_turnaround_days}d</strong> ·
          Home Visit: <strong>${rec.home_visit_capable ? "Yes (Mobile Team)" : "Clinic (Transit Line)"}</strong>
        </div>
        <div class="contact-box">
          <div style="font-weight:700;color:var(--primary);">Who to Ask When a Referral Changes at the Last Minute:</div>
          <div style="margin-top:3px;">
            <strong>${escapeHtml(rec.coordinator_contact_name)}</strong> · Direct Warm Line: <strong>${escapeHtml(rec.coordinator_direct_phone)}</strong><br/>
            <span style="color:var(--muted);">${escapeHtml(rec.coordinator_role_note)}</span>
            ${
              backup
                ? `<div style="margin-top:5px;color:var(--muted);">Backup &le;45d Swap: <strong style="color:var(--text);">${escapeHtml(backup.evaluator_name)}</strong> (Day ${backup.projected_ifsp_days}) — ${escapeHtml(backup.coordinator_contact_name)} (${escapeHtml(backup.coordinator_direct_phone)})</div>`
                : ""
            }
          </div>
        </div>`
          : `<div class="badge badge-red">No standard in-network path clears 45 days — call Sandra Morales (DDS Lead, 559-555-0108) for Single-Case Override.</div>`
      }
    </div>

    ${
      isOutreach
        ? `
      <div class="brief-section">
        <div class="sec-num">Outreach Season Deployment Matrix (Census ACS Poverty &times; Screening Gap &times; Graph Capacity)</div>
        <div class="sec-title">Where Community Developmental Screening Days Go First</div>
        <div style="overflow-x:auto;">
          <table>
            <thead>
              <tr>
                <th>Rank & Neighborhood</th>
                <th>Under-5 Poverty</th>
                <th>Part C Screening Gap</th>
                <th>Pre-Paired &le;45d Evaluator & Contact</th>
              </tr>
            </thead>
            <tbody>
              ${brief.outreach_ranking
                .slice(0, 5)
                .map(
                  (o) => `
                <tr>
                  <td><strong>#${o.rank} ${escapeHtml(o.neighborhood_name)} (${escapeHtml(o.geoid)})</strong><br/><span style="color:var(--muted);">${escapeHtml(o.rural_status)} · ~${o.estimated_unscreened_children} unscreened</span></td>
                  <td><span class="badge badge-red">${o.under5_poverty_pct}%</span><br/><span style="color:var(--muted);">${o.spanish_lep_pct}% Spanish LEP</span></td>
                  <td><strong>${o.part_c_screening_rate_pct}%</strong> vs 28% target<br/><span style="color:var(--amber);">-${o.screening_gap_pct}% deficit</span></td>
                  <td><strong style="color:var(--green);">${escapeHtml(o.paired_evaluator_name)} (Day ${o.paired_ifsp_days})</strong><br/><span style="color:var(--muted);">${escapeHtml(o.paired_contact)}</span></td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`
        : ""
    }

    <div class="brief-section">
      <div class="sec-num">3 · The Regional Bounce Hub to Fix First (ISO GQL {2,4}-Hop Audit)</div>
      <div style="display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:8px;">
        <div class="sec-title" style="margin:2px 0;">${escapeHtml(hub.node_name)}</div>
        <span class="badge badge-red">${hub.breached_chains_through_hub} / 153 Breaches (${hub.share_of_regional_breaches_pct}%)</span>
      </div>
      <div style="font-size:12.5px;color:var(--muted);margin-bottom:6px;">
        <strong>Primary Bounce Loop:</strong> ${escapeHtml(hub.top_loop_pair)} · Avg <strong>${hub.avg_chain_hops} hops</strong> (${hub.avg_days_burned} days)
      </div>
      <div style="font-size:12.5px;margin-bottom:6px;">${escapeHtml(hub.root_mechanism)}</div>
      <div style="font-size:12px;padding:8px 10px;background:var(--amber-soft);border-radius:8px;color:var(--amber);">
        <strong>Structural Fix:</strong> ${escapeHtml(hub.structural_fix)}
      </div>
    </div>

    <div class="brief-section">
      <div class="sec-num">4 · Post-Output Equity Audit ("Who the Bottlenecks Land On")</div>
      <div class="sec-title">${eq.breach_disparity_ratio}x Breach Disparity on High-Poverty Spanish Medi-Cal Neighborhoods</div>
      <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px;">${escapeHtml(eq.headline_finding)}</div>
      <div style="overflow-x:auto;margin-bottom:10px;">
        <table>
          <thead>
            <tr>
              <th>Neighborhood Poverty & Language Stratum</th>
              <th>Avg Hops</th>
              <th>3+ Hop Bounce %</th>
              <th>Median IFSP</th>
              <th>&gt;45d Breach %</th>
            </tr>
          </thead>
          <tbody>
            ${eq.strata_breakdown
              .map(
                (st) => `
              <tr>
                <td><strong>${escapeHtml(st.stratum)}</strong><br/><span style="color:var(--muted);">${escapeHtml(st.neighborhoods)}</span></td>
                <td>${st.avg_hops}</td>
                <td>${st.three_plus_hop_bounce_pct}%</td>
                <td>Day ${st.median_days_to_ifsp}</td>
                <td><span class="badge ${st.breached_45d_pct >= 30 ? "badge-red" : "badge-green"}">${st.breached_45d_pct}%</span></td>
              </tr>`
              )
              .join("")}
          </tbody>
        </table>
      </div>
      <div style="display:flex;flex-direction:column;gap:5px;font-size:12px;">
        ${eq.post_output_checks
          .map(
            (chk) => `
          <div>
            <span style="color:${chk.passed ? "var(--green)" : "var(--red)"};font-weight:700;">
              ${chk.passed ? "✓" : "✕"} ${escapeHtml(chk.check)}:
            </span>
            <span style="color:var(--muted);">${escapeHtml(chk.detail)}</span>
          </div>`
          )
          .join("")}
      </div>
    </div>

    <div class="brief-section">
      <div class="sec-num">5 · Plain-Language Caregiver Action Note (Ready to Text / Print)</div>
      <div class="sec-title">Zero-Cost Part C Rights, Timeline & Direct Bilingual Contact</div>
      <div class="grid-2">
        <div class="note-card">
          <div style="font-weight:700;color:var(--primary);margin-bottom:4px;">English (Caregiver SMS / Handout)</div>
          <div>${escapeHtml(note.english)}</div>
        </div>
        <div class="note-card">
          <div style="font-weight:700;color:var(--green);margin-bottom:4px;">Español (Nota de Acción para la Familia)</div>
          <div>${escapeHtml(note.spanish)}</div>
        </div>
      </div>
    </div>
  `;
}

bootstrap();
