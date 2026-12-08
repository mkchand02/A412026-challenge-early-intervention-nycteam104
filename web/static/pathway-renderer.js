/* Human-Readable Recommended Pathway Renderer (Appended to Page) */

(function (global) {
  "use strict";

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function renderMarkdownSafe(md) {
    const raw = String(md || "");
    if (global.marked && typeof global.marked.parse === "function") {
      const html = global.marked.parse(raw, { breaks: true, gfm: true });
      if (global.DOMPurify && typeof global.DOMPurify.sanitize === "function") {
        return global.DOMPurify.sanitize(html);
      }
      return html;
    }
    return (
      "<p>" +
      escapeHtml(raw)
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`]+)`/g, "<code>$1</code>")
        .replace(/\n\n+/g, "</p><p>")
        .replace(/\n/g, "<br/>") +
      "</p>"
    );
  }

  function cleanOrgName(name) {
    return String(name || "")
      .replace(/\s*\[Synthetic\]\s*/gi, " ")
      .replace(/^Synthetic\s+/i, "")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function shortOrgName(name) {
    const clean = cleanOrgName(name);
    if (clean.length <= 42) return clean;
    return clean
      .replace("Developmental-Behavioral & Speech Evaluation Center", "Evaluation Center")
      .replace("Early Childhood Speech, Occupational & Physical Therapy Organization", "Therapy Group")
      .replace("Regional Part C Intake & Service Coordination Desk", "Service Coordination")
      .replace("Well-Child Pediatric Screening Group", "Pediatric Clinic");
  }

  function formatRoleLabel(role) {
    const map = {
      Screening_Pediatric_Clinic: "Screening Clinic",
      Part_C_Intake_Coordinator: "Service Coordinator",
      Multidisciplinary_Eval_Hub: "Evaluation Center",
      EI_Therapy_Vendor: "Therapy Provider",
    };
    return map[role] || String(role || "Provider").replace(/_/g, " ");
  }

  function formatChannel(ch) {
    const raw = String(ch || "unknown");
    if (raw === "ehr_electronic_portal") return { label: "Electronic portal", isFax: false };
    if (raw === "paper_fax") return { label: "Paper fax", isFax: true };
    if (raw === "phone_voicemail") return { label: "Phone / voicemail", isFax: false };
    if (raw === "phone") return { label: "Phone", isFax: false };
    return { label: raw.replace(/_/g, " "), isFax: raw.includes("fax") };
  }

  function kmToMiles(km) {
    if (km === null || km === undefined || Number.isNaN(Number(km))) return null;
    return Number(km) * 0.621371;
  }

  function formatMiles(km) {
    const mi = kmToMiles(km);
    if (mi === null) return "—";
    if (mi < 0.1) return "<0.1 mi";
    if (mi < 10) return `${mi.toFixed(1)} mi`;
    return `${Math.round(mi)} mi`;
  }

  function formatDays(days) {
    if (days === null || days === undefined || Number.isNaN(Number(days))) return "—";
    const rounded = Math.round(Number(days));
    return `${rounded} ${rounded === 1 ? "day" : "days"}`;
  }

  function formatBufferCaption(spareDays, clockDays) {
    const spare = Math.round(Number(spareDays || 0));
    if (spare < 0) {
      return `${Math.abs(spare)} days over the ${clockDays}-day IDEA Part C deadline`;
    }
    if (spare === 0) {
      return `Right at the ${clockDays}-day IDEA Part C deadline`;
    }
    if (spare >= 6 && spare <= 8) {
      return `About 1 week buffer (${spare} days under the ${clockDays}-day limit)`;
    }
    return `${spare} ${spare === 1 ? "day" : "days"} under the ${clockDays}-day limit`;
  }

  function formatDataSource(backend) {
    const raw = String(backend || "").toLowerCase();
    if (raw.includes("bigquery")) {
      return "Live BigQuery ReferralGraph";
    }
    if (raw.includes("local")) {
      return "Local NY Demo Dataset (Offline)";
    }
    return backend || "First Milestones";
  }

  function formatRejectKey(key) {
    const map = {
      over_45_days: "Exceeds 45-day deadline",
      medicaid_not_accepted: "Does not accept Medicaid",
      not_part_c_enrolled: "Not enrolled in Part C",
      no_bilingual_services: "No bilingual services listed",
    };
    return map[key] || String(key).replace(/_/g, " ");
  }

  function formatRejectedReason(reason) {
    return String(reason || "")
      .replace(/^exceeds 45-day clock/i, "Over the 45-day deadline")
      .replace(/^no bilingual services at/i, "No bilingual services listed at")
      .replace(/^not Part C enrolled:/i, "Not Part C enrolled:");
  }

  function routeSummaryNames(route) {
    if (!route) return "Escalation needed";
    if (Array.isArray(route.nodes) && route.nodes.length) {
      return route.nodes.map((n) => shortOrgName(n.name || n.provider_id)).join(" → ");
    }
    return String(route.route || "").replace(/->/g, "→");
  }

  function renderHopFlowHtml(route, clockDays) {
    if (!route || !Array.isArray(route.nodes) || !route.nodes.length) {
      return '<div class="pw-alert danger"><strong>No local option meets the 45-day deadline</strong>See the recommended next actions above.</div>';
    }
    const hops = route.hops || [];
    const parts = [];
    route.nodes.forEach((node, idx) => {
      const roleCls = node.role === "Multidisciplinary_Eval_Hub" ? " role-eval" : "";
      const roleLabel = formatRoleLabel(node.role);

      let distanceHtml = "";
      if (node.role === "EI_Therapy_Vendor") {
        const officeTip =
          node.km !== null && node.km !== undefined
            ? `Provider base office is ${formatMiles(node.km)} away — Part C therapy is typically delivered at home or childcare.`
            : "Part C therapy is typically delivered at home or childcare.";
        distanceHtml = `<span class="hop-km" title="${escapeHtml(officeTip)}">Home / childcare visits</span>`;
      } else if (node.km !== null && node.km !== undefined) {
        const kmTip = `${formatMiles(node.km)} (${node.km} km) from family census tract`;
        distanceHtml = `<span class="hop-km" title="${escapeHtml(kmTip)}">${escapeHtml(formatMiles(node.km))} away</span>`;
      }

      const checks = [];
      if (node.accepts_medicaid) checks.push('<span class="mini-check">Medicaid</span>');
      if (node.bilingual_services_listed) checks.push('<span class="mini-check">Bilingual</span>');
      if (node.part_c_vendor_enrolled) checks.push('<span class="mini-check">Part C</span>');
      if (node.median_internal_wait_days !== undefined && node.median_internal_wait_days !== null) {
        checks.push(
          `<span class="mini-check muted">${escapeHtml(node.median_internal_wait_days)}-day internal wait</span>`
        );
      }

      parts.push(`
        <div class="hop-node${roleCls}">
          <div class="hop-step-row">
            <span class="hop-step-num">Step ${idx + 1} · ${escapeHtml(roleLabel)}</span>
            ${distanceHtml}
          </div>
          <div class="hop-org">${escapeHtml(cleanOrgName(node.name || node.provider_id))}</div>
          <div class="hop-id">${escapeHtml(node.provider_id)}</div>
          <div class="hop-checks">${checks.join("")}</div>
        </div>
      `);

      if (idx < hops.length) {
        const hop = hops[idx];
        const ch = formatChannel(hop.usual_channel);
        const stepDays = Math.round(Number(hop.est_days || 0));
        const runningDay = Math.round(Number(hop.cumulative_days || 0));
        parts.push(`
          <div class="hop-connector">
            <span class="hop-channel-pill${ch.isFax ? " fax" : ""}" title="Typical referral channel">
              ${escapeHtml(ch.label)}
            </span>
            <div class="hop-connector-line"></div>
            <span class="hop-days-label">~${escapeHtml(stepDays)} ${stepDays === 1 ? "day" : "days"}</span>
            <span class="hop-cum-label">Day ${escapeHtml(runningDay)} of ${escapeHtml(clockDays)}</span>
          </div>
        `);
      }
    });
    return `<div class="hop-flow">${parts.join("")}</div>`;
  }

  function renderHopTableHtml(route, clockDays) {
    if (!route || !Array.isArray(route.hops) || !route.hops.length) {
      return '<p class="ctx-label">No step details available.</p>';
    }
    const rows = route.hops
      .map((h, i) => {
        const ch = formatChannel(h.usual_channel);
        const faxShare =
          h.paper_fax_share_pct !== null && h.paper_fax_share_pct !== undefined
            ? `${Math.round(Number(h.paper_fax_share_pct))}%`
            : "—";
        const fromName = shortOrgName(h.from_name || h.from);
        const toName = shortOrgName(h.to_name || h.to);
        return `
          <tr>
            <td class="mono">${i + 1}</td>
            <td>
              <strong>${escapeHtml(fromName)}</strong>
              <span class="mono" style="color:var(--text-subtle);font-size:0.75rem;">(${escapeHtml(h.from)})</span>
              &rarr;
              <strong>${escapeHtml(toName)}</strong>
              <span class="mono" style="color:var(--text-subtle);font-size:0.75rem;">(${escapeHtml(h.to)})</span>
            </td>
            <td><span class="hop-channel-pill${ch.isFax ? " fax" : ""}">${escapeHtml(ch.label)}</span></td>
            <td class="mono">~${escapeHtml(formatDays(h.est_days))}</td>
            <td class="mono"><strong>Day ${escapeHtml(Math.round(Number(h.cumulative_days || 0)))}</strong> of ${escapeHtml(clockDays)}</td>
            <td class="mono">${escapeHtml(faxShare)}</td>
            <td class="mono">${escapeHtml(h.observed_handoffs ?? "—")}</td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="pw-table-wrap">
        <table class="pw-table">
          <thead>
            <tr>
              <th>Step</th>
              <th>Handoff (From &rarr; To)</th>
              <th>How Referral Is Sent</th>
              <th>Est. Time</th>
              <th>Running Total</th>
              <th>Sent by Fax</th>
              <th>Past Cases</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  async function renderMermaidInto(containerEl, mermaidCode, uid) {
    if (!containerEl) return;
    if (!mermaidCode) {
      containerEl.innerHTML =
        '<p style="color:var(--text-muted);font-size:0.85rem;">No flow diagram available for this care path.</p>';
      return;
    }
    if (global.mermaid && typeof global.mermaid.render === "function") {
      try {
        const { svg } = await global.mermaid.render(uid, mermaidCode);
        containerEl.innerHTML = svg;
        return;
      } catch (err) {
        console.warn("Mermaid render fallback:", err);
      }
    }
    containerEl.innerHTML = `<pre><code>${escapeHtml(mermaidCode)}</code></pre>`;
  }

  function renderPathwayView(container, pkg, options) {
    if (!container || !pkg) return;
    const opts = options || {};
    const pr = pkg.pathway_result || {};
    const clockDays = pkg.clock_days || 45;
    const allRoutes = [pr.recommended, ...(pr.alternatives || [])].filter(Boolean);
    let selectedIndex = 0;
    let activeTab = "hops";

    const uidBase = `pw_${String(pkg.pathway_id || "view").replace(/[^a-zA-Z0-9]/g, "")}_${Date.now()}`;

    function renderSelected() {
      const route = allRoutes[selectedIndex] || null;
      const inputs = pr.inputs || {};
      const escalation = pr.escalation || null;
      const profile = pkg.child_profile || null;
      const tract = pkg.tract_context || null;

      // Clock summary
      let clockCls = "";
      let clockMain = "No local option";
      let clockCaption = "Supervisor escalation required";
      let pct = 100;

      if (route) {
        const est = Number(route.est_total_days || 0);
        const spare = Number(route.days_to_spare ?? clockDays - est);
        pct = Math.min(100, Math.max(4, (est / clockDays) * 100));
        clockMain = `~${formatDays(est)}`;
        clockCaption = formatBufferCaption(spare, clockDays);
        if (est > clockDays) clockCls = " danger";
        else if (route.transport_risk || spare < 5) clockCls = " warn";
      } else {
        clockCls = " danger";
      }

      // Badges
      const badges = [];
      if (route) {
        badges.push(
          route.est_total_days <= clockDays
            ? `<span class="badge badge-success">&#10003; Meets ${clockDays}-Day Deadline</span>`
            : `<span class="badge badge-danger">Exceeds ${clockDays}-Day Deadline</span>`
        );
      }
      if (inputs.needs_medicaid) {
        badges.push('<span class="badge badge-success">&#10003; Medicaid Accepted</span>');
      }
      if (inputs.needs_bilingual_services) {
        badges.push('<span class="badge badge-success">&#10003; Bilingual Services Listed</span>');
      }
      badges.push('<span class="badge badge-success">&#10003; Enrolled in Part C</span>');

      if (route && route.eval_hub_km !== null && route.eval_hub_km !== undefined) {
        const evalMi = formatMiles(route.eval_hub_km);
        if (route.transport_risk) {
          badges.push(
            `<span class="badge badge-warn">&#9888; Evaluation Center ${escapeHtml(evalMi)} Away (Transport Needed)</span>`
          );
        } else {
          badges.push(
            `<span class="badge badge-primary">Evaluation Center ${escapeHtml(evalMi)} From Home</span>`
          );
        }
      }
      if (route && route.any_paper_fax_hop) {
        badges.push('<span class="badge badge-warn">Includes paper-fax handoff</span>');
      } else if (route) {
        badges.push('<span class="badge badge-primary">Electronic handoffs (no fax)</span>');
      }
      if (profile && profile.aging_out_urgent) {
        badges.push(
          `<span class="badge badge-danger">&#9888; Approaching Age 3 (${escapeHtml(profile.months_left_in_part_c)} months left)</span>`
        );
      }

      // Escalation / Aging-out alerts
      const alertBlocks = [];
      if (profile && profile.aging_out_urgent) {
        alertBlocks.push(`
          <div class="pw-alert danger">
            <strong>Urgent: Child Approaching Age 3 (${escapeHtml(profile.child_age_months)} months old · ${escapeHtml(profile.months_left_in_part_c)} months left in Part C)</strong>
            Start the preschool (Part B) transition conference and notify the school district now while moving ahead on the fastest available care path.
          </div>
        `);
      }
      if (escalation) {
        const isHard = escalation.status === "NO_COMPLIANT_LOCAL_ROUTE";
        const evalMi =
          route && route.eval_hub_km !== null && route.eval_hub_km !== undefined
            ? formatMiles(route.eval_hub_km)
            : null;
        const alertTitle = isHard
          ? "Action Needed — No Local Option Fits Within 45 Days"
          : `Transportation Support Needed — Closest Eligible Evaluator Is ${evalMi || "Far"} Away`;
        const items = (escalation.options || [])
          .map((o) => `<li>${escapeHtml(o)}</li>`)
          .join("");
        alertBlocks.push(`
          <div class="pw-alert${isHard ? " danger" : ""}">
            <strong>${escapeHtml(alertTitle)}</strong>
            <ul>${items}</ul>
          </div>
        `);
      }

      // Context strip
      const ctxItems = [];
      const geoid = (profile && profile.home_tract_geoid) || inputs.home_tract_geoid;
      if (geoid) {
        const county = tract && tract.county ? `${tract.county} (Tract ${geoid})` : `Tract ${geoid}`;
        ctxItems.push({ label: "Neighborhood", value: county, mono: false });
      }
      if (profile && profile.child_age_months !== null && profile.child_age_months !== undefined) {
        ctxItems.push({ label: "Child Age", value: `${profile.child_age_months} months` });
      }
      if (profile && profile.home_language) {
        ctxItems.push({ label: "Home Language", value: profile.home_language });
      } else if (inputs.needs_bilingual_services !== undefined) {
        ctxItems.push({
          label: "Language Preference",
          value: inputs.needs_bilingual_services ? "Bilingual care requested" : "English",
        });
      }
      if (inputs.family_without_vehicle_assumed !== undefined) {
        ctxItems.push({
          label: "Transportation",
          value: inputs.family_without_vehicle_assumed
            ? "No family car — prioritized nearby evaluation"
            : "Standard travel",
        });
      }
      if (tract && tract.zero_vehicle_household_rate_pct !== undefined) {
        ctxItems.push({
          label: "Neighborhood Context",
          value: `${Math.round(tract.zero_vehicle_household_rate_pct)}% without a car · ${Math.round(tract.poverty_rate_pct)}% poverty`,
        });
      }
      if (tract && tract.regional_part_c_agency) {
        const ag = tract.regional_part_c_agency;
        ctxItems.push({
          label: "Regional Part C Office",
          value: `${cleanOrgName(ag.agency_name)} (${Math.round(ag.timely_45_day_ifsp_rate_pct)}% within 45 days)`,
        });
      }

      const contextHtml = ctxItems.length
        ? `<div class="pw-context-grid">${ctxItems
            .map(
              (c) => `
                <div class="ctx-item">
                  <span class="ctx-label">${escapeHtml(c.label)}</span>
                  <span class="ctx-value${c.mono ? " mono" : ""}">${escapeHtml(c.value)}</span>
                </div>
              `
            )
            .join("")}</div>`
        : "";

      // Alternatives + Rejected section
      const altCardsHtml =
        allRoutes.length > 1
          ? `
          <div style="margin-bottom:8px;font-size:0.82rem;font-weight:600;color:var(--text-muted);">
            ${escapeHtml(pr.compliant_count ?? allRoutes.length)} options meet all requirements out of ${escapeHtml(pr.candidates_evaluated ?? "—")} evaluated — select an option to preview its steps above:
          </div>
          <div class="alt-cards">
            ${allRoutes
              .map(
                (r, idx) => `
                  <button type="button" class="alt-card${idx === selectedIndex ? " selected" : ""}" data-alt-index="${idx}">
                    <div class="alt-card-top">
                      <span>${idx === 0 ? "Recommended Option" : `Alternative #${idx + 1}`}</span>
                      <span class="mono">~${escapeHtml(formatDays(r.est_total_days))}</span>
                    </div>
                    <div class="alt-card-route" style="font-family:var(--font-sans);font-weight:600;">${escapeHtml(routeSummaryNames(r))}</div>
                    <div class="alt-card-meta">
                      Evaluation: ${escapeHtml(formatMiles(r.eval_hub_km))} away · IDs: <span class="mono">${escapeHtml((r.node_ids || []).map((id) => id.slice(-3)).join("→"))}</span>
                    </div>
                  </button>
                `
              )
              .join("")}
          </div>
        `
          : "";

      const rejectedSummary = pr.rejected_summary || {};
      const rejectedChips = Object.entries(rejectedSummary)
        .map(
          ([k, count]) =>
            `<span class="badge badge-warn">${escapeHtml(formatRejectKey(k))}: <strong>${escapeHtml(count)}</strong></span>`
        )
        .join("");

      const closestRejected = pr.closest_rejected || [];
      const rejectedTableHtml = closestRejected.length
        ? `
          <div class="pw-table-wrap">
            <table class="pw-table">
              <thead>
                <tr>
                  <th>Ruled-Out Path</th>
                  <th>Est. Time</th>
                  <th>Why It Was Ruled Out</th>
                </tr>
              </thead>
              <tbody>
                ${closestRejected
                  .map(
                    (r) => `
                      <tr>
                        <td class="mono" style="font-size:0.78rem;">${escapeHtml(String(r.route || "").replace(/->/g, "→"))}</td>
                        <td class="mono">~${escapeHtml(formatDays(r.est_total_days))}</td>
                        <td>${escapeHtml((r.rejected_because || []).map(formatRejectedReason).join("; "))}</td>
                      </tr>
                    `
                  )
                  .join("")}
              </tbody>
            </table>
          </div>
        `
        : '<p style="font-size:0.84rem;color:var(--text-muted);">No ruled-out options to show.</p>';

      const hasCaregiver = Boolean(pkg.caregiver_note);
      const createdTime = pkg.created_at
        ? new Date(pkg.created_at).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })
        : "";

      const coordRate =
        route && route.coordinator_historical_breach_rate_pct !== undefined
          ? Math.round(Number(route.coordinator_historical_breach_rate_pct))
          : null;

      container.innerHTML = `
        <article class="pw-surface">
          <div class="pw-hero">
            <div class="pw-hero-top">
              <div class="pw-hero-heading">
                <div class="pw-eyebrow">
                  <span>Recommended Care Path</span>
                  <span style="color:var(--text-subtle);font-weight:500;">· Demo / Synthetic Provider Data</span>
                  ${createdTime ? `<span style="color:var(--text-subtle);font-weight:500;">· ${escapeHtml(createdTime)}</span>` : ""}
                </div>
                <h2 class="pw-hero-title">
                  ${
                    route
                      ? escapeHtml(
                          selectedIndex === 0
                            ? "Recommended Care Path (Meets 45-Day Deadline)"
                            : `Viewing Alternative Option #${selectedIndex + 1}`
                        )
                      : "Action Needed — No Local Option Fits Within 45 Days"
                  }
                </h2>
                ${pkg.prompt ? `<p class="pw-prompt-quote">For: “${escapeHtml(pkg.prompt)}”</p>` : ""}
              </div>

              <div class="pw-clock-box${clockCls}">
                <div class="pw-clock-row">
                  <span class="pw-clock-value">${escapeHtml(clockMain)}</span>
                  <span class="pw-clock-limit">of ${escapeHtml(clockDays)}-day limit</span>
                </div>
                <div class="pw-clock-bar">
                  <div class="pw-clock-fill" style="width:${pct.toFixed(1)}%"></div>
                </div>
                <div class="pw-clock-caption">${escapeHtml(clockCaption)}</div>
              </div>
            </div>

            <div class="badge-row">${badges.join("")}</div>
            ${alertBlocks.join("")}
          </div>

          ${contextHtml}

          <div class="pw-body">
            <div>
              <div class="section-header-row" style="margin-bottom:10px;">
                <h3 class="section-heading">Step-by-Step Care Path</h3>
                ${
                  coordRate !== null
                    ? `<span style="font-size:0.78rem;color:var(--text-muted);" title="Across historical referrals through this intake desk, including paper-fax cases">Note: <strong>${escapeHtml(coordRate)}%</strong> of this coordinator's past referrals exceeded 45 days (mostly when sent by fax)</span>`
                    : ""
                }
              </div>
              ${renderHopFlowHtml(route, clockDays)}
            </div>

            <div>
              <div class="pw-tabs" role="tablist">
                <button type="button" class="pw-tab${activeTab === "hops" ? " active" : ""}" data-tab="hops" role="tab">Timeline Details</button>
                <button type="button" class="pw-tab${activeTab === "diagram" ? " active" : ""}" data-tab="diagram" role="tab">Visual Flow Diagram</button>
                <button type="button" class="pw-tab${activeTab === "alternatives" ? " active" : ""}" data-tab="alternatives" role="tab">
                  Other Options &amp; Why Others Were Ruled Out (${escapeHtml(allRoutes.length)} eligible)
                </button>
                ${
                  hasCaregiver
                    ? `<button type="button" class="pw-tab${activeTab === "caregiver" ? " active" : ""}" data-tab="caregiver" role="tab">Caregiver Note (EN / ES)</button>`
                    : ""
                }
              </div>

              <div class="pw-tab-panel${activeTab === "hops" ? " active" : ""}" data-panel="hops" style="margin-top:14px;">
                ${renderHopTableHtml(route, clockDays)}
              </div>

              <div class="pw-tab-panel${activeTab === "diagram" ? " active" : ""}" data-panel="diagram" style="margin-top:14px;">
                <div class="mermaid-inline-box" id="${uidBase}_mermaid">
                  <span style="font-size:0.83rem;color:var(--text-muted);">Rendering flow diagram…</span>
                </div>
              </div>

              <div class="pw-tab-panel${activeTab === "alternatives" ? " active" : ""}" data-panel="alternatives" style="margin-top:14px;">
                ${altCardsHtml}
                ${
                  rejectedChips
                    ? `<div style="font-size:0.82rem;font-weight:600;color:var(--text-muted);">Why Other Candidate Paths Were Ruled Out</div>
                       <div class="rejected-chips">${rejectedChips}</div>`
                    : ""
                }
                ${rejectedTableHtml}
              </div>

              ${
                hasCaregiver
                  ? `
                    <div class="pw-tab-panel${activeTab === "caregiver" ? " active" : ""}" data-panel="caregiver" style="margin-top:14px;">
                      <div style="display:flex;justify-content:flex-end;margin-bottom:8px;">
                        <button type="button" class="btn btn-sm" id="${uidBase}_copy_note">Copy Caregiver Note</button>
                      </div>
                      <div class="caregiver-box md-content">${renderMarkdownSafe(pkg.caregiver_note)}</div>
                    </div>
                  `
                  : ""
              }
            </div>
          </div>

          <div class="pw-footer">
            <div><strong>Data source:</strong> ${escapeHtml(formatDataSource(pkg.backend))}</div>
            <div>
              Therapy under IDEA Part C is typically delivered at home or childcare, so the therapy provider's office distance does not represent a family trip.
              Confirm Spanish-speaking staff availability by phone (the directory flags bilingual services generally).
              All provider and agency names are synthetic placeholders; neighborhood indicators are real US Census ACS data.
            </div>
          </div>
        </article>
      `;

      // Wire tabs
      const tabs = container.querySelectorAll(".pw-tab");
      const panels = container.querySelectorAll(".pw-tab-panel");
      let mermaidRendered = false;

      function ensureMermaid() {
        if (mermaidRendered) return;
        mermaidRendered = true;
        const code = (route && route.mermaid) || pkg.mermaid;
        renderMermaidInto(
          container.querySelector(`#${uidBase}_mermaid`),
          code,
          `${uidBase}_svg_${selectedIndex}`
        );
      }

      if (activeTab === "diagram") {
        ensureMermaid();
      }

      tabs.forEach((tab) => {
        tab.addEventListener("click", () => {
          const target = tab.getAttribute("data-tab");
          activeTab = target;
          tabs.forEach((t) => t.classList.toggle("active", t === tab));
          panels.forEach((p) =>
            p.classList.toggle("active", p.getAttribute("data-panel") === target)
          );
          if (target === "diagram") {
            ensureMermaid();
          }
        });
      });

      // Wire alternative route switching
      container.querySelectorAll("[data-alt-index]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const idx = Number(btn.getAttribute("data-alt-index"));
          if (!Number.isNaN(idx) && idx !== selectedIndex) {
            selectedIndex = idx;
            renderSelected();
          }
        });
      });

      // Wire copy caregiver note
      const copyBtn = container.querySelector(`#${uidBase}_copy_note`);
      if (copyBtn && pkg.caregiver_note) {
        copyBtn.addEventListener("click", async () => {
          try {
            await navigator.clipboard.writeText(pkg.caregiver_note);
            copyBtn.textContent = "Copied!";
            setTimeout(() => {
              copyBtn.textContent = "Copy Caregiver Note";
            }, 1600);
          } catch {
            copyBtn.textContent = "Copy failed";
          }
        });
      }

      if (typeof opts.onRendered === "function") {
        opts.onRendered(route);
      }
    }

    renderSelected();
  }

  global.FirstMilestonesUI = {
    escapeHtml,
    renderMarkdownSafe,
    renderPathwayView,
    renderMermaidInto,
    cleanOrgName,
    shortOrgName,
    formatMiles,
    formatDays,
    routeSummaryNames,
  };
})(window);
