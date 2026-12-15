/* ARPA prescribing pad.
   Safety rules this UI must honour (CLAUDE.md):
     - nothing is accepted without the prescriber tapping a candidate
     - no "LOW risk" anywhere; NO_RULE_MATCHED and coverage gaps are shown
     - anything unresolved or any check that could not run is said loudly
     - every string from the database is escaped before it reaches the DOM   */
"use strict";

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const MARKS = {
  Contraindicated: { cls: "contra", svg: '<svg class="mark" viewBox="0 0 12 12"><circle cx="6" cy="6" r="5.5" fill="currentColor"/></svg>' },
  Major:           { cls: "major",  svg: '<svg class="mark" viewBox="0 0 12 12"><path d="M6 .8 11.6 11H.4z" fill="currentColor"/></svg>' },
  Moderate:        { cls: "mod",    svg: '<svg class="mark" viewBox="0 0 12 12"><path d="M6 .6 11.4 6 6 11.4.6 6z" fill="currentColor"/></svg>' },
  Minor:           { cls: "mod",    svg: '<svg class="mark" viewBox="0 0 12 12"><path d="M6 .6 11.4 6 6 11.4.6 6z" fill="currentColor"/></svg>' },
  Info:            { cls: "info",   svg: '<svg class="mark" viewBox="0 0 12 12"><circle cx="6" cy="6" r="4.8" fill="none" stroke="currentColor" stroke-width="2"/></svg>' },
};
const mark = (sev) => (MARKS[sev] || MARKS.Info).svg;
const sevCls = (sev) => (MARKS[sev] || MARKS.Info).cls;

/* ---------------------------------------------------------------- state */
const S = {
  view: "pad",                 // pad | detail | sign
  patient: { name: "", age: null, sex: "", weight_kg: null, egfr: null,
             hepatic_status: "normal", pregnancy_status: "Not applicable",
             has_asthma_copd: false, potassium_meq_l: null, allergies: "" },
  meds: [],                    // {input, label, kind, product_id, composition, dosing}
  audit: null,
  busy: false,
  mode: "pen",                 // pen | keyboard
  cands: null,                 // {readings, candidates, note}
  tab: "inter",
  decisions: {},               // alertKey -> {action, note}
  detailKey: null,
};

const alertKey = (a) => `${a.drug_a}|${a.drug_b}`;
const api = async (path, body) => {
  const r = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  let data = null;
  try { data = await r.json(); } catch (_) { /* empty body */ }
  if (!r.ok) {
    const d = data && data.detail;
    throw new Error(typeof d === "string" ? d : (d ? JSON.stringify(d) : "HTTP " + r.status));
  }
  return data;
};
let toastTimer = null;
function toast(msg) {
  document.querySelectorAll(".toast").forEach((t) => t.remove());
  const el = document.createElement("div");
  el.className = "toast"; el.textContent = msg;
  document.body.appendChild(el);
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.remove(), 3800);
}

/* ------------------------------------------------------------- patient */
function patientContext() {
  const p = S.patient;
  return {
    age: p.age, egfr: p.egfr, hepatic_status: p.hepatic_status,
    pregnancy_status: p.pregnancy_status, has_asthma_copd: p.has_asthma_copd,
    potassium_meq_l: p.potassium_meq_l,
    // Split on commas and slashes: prescribers write "sulfa, penicillin".
    allergies: (p.allergies || "").split(/[,;/]+/).map((s) => s.trim()).filter(Boolean),
  };
}
function patientLine() {
  const p = S.patient, bits = [];
  if (p.age != null) bits.push(p.age + " y");
  if (p.sex) bits.push(p.sex);
  if (p.weight_kg != null) bits.push(p.weight_kg + " kg");
  return bits.join(", ");
}

/* --------------------------------------------------------------- audit */
async function runAudit() {
  if (!S.meds.length) { S.audit = null; render(); return; }
  S.busy = true; render();
  try {
    S.audit = await api("/api/audit-prescription", {
      medicines: S.meds.map((m) => m.input),
      confirmed_items: S.meds.map((m) => ({ name: m.input, kind: m.kind, product_id: m.product_id })),
      live_sync: false,
      patient_context: patientContext(),
    });
  } catch (e) {
    toast("Safety check failed: " + e.message);
    S.audit = null;
  } finally { S.busy = false; render(); }
}

/* ------------------------------------------------- medicine resolution */
async function sendStrokes(dataUrl) {
  S.busy = true; render();
  try {
    const res = await api("/api/scribe/recognize", { image: dataUrl });
    S.cands = { readings: res.readings || [], candidates: res.candidates || [] };
    if (!S.cands.candidates.length) {
      S.cands.note = S.cands.readings.length
        ? "Read as “" + S.cands.readings.join("”, “") + "”, but no medicine in the database matches. Try the keyboard."
        : "Nothing was read from that line. Write it again, or use the keyboard.";
    }
  } catch (e) {
    S.cands = { readings: [], candidates: [], note: e.message };
  } finally { S.busy = false; render(); }
}
async function sendTyped(text) {
  S.busy = true; render();
  try {
    const res = await api("/api/scribe/match", { text });
    S.cands = { readings: res.readings || [text], candidates: res.candidates || [] };
    if (!S.cands.candidates.length) S.cands.note = "No medicine in the database matches “" + text + "”.";
  } catch (e) {
    S.cands = { readings: [text], candidates: [], note: e.message };
  } finally { S.busy = false; render(); }
}
function confirmCandidate(i) {
  const c = S.cands.candidates[i];
  if (!c) return;
  S.meds.push({
    input: c.label, label: c.label, kind: c.kind, product_id: c.product_id,
    composition: c.composition || "", dosing: "",
  });
  S.cands = null;
  clearCanvas();
  runAudit();
}
function removeMed(i) { S.meds.splice(i, 1); S.cands = null; runAudit(); }

/* --------------------------------------------------- alerts for a drug */
function alertsFor(label) {
  if (!S.audit) return [];
  const name = (label || "").toLowerCase();
  const hit = (a) => {
    const names = [a.drug_a, a.drug_b].map((x) => (x || "").toLowerCase());
    const brands = [].concat(a.drug_a_brands || [], a.drug_b_brands || [])
      .map((x) => (x || "").toLowerCase());
    return names.some((n) => name.includes(n) || n.includes(name)) ||
           brands.some((b) => b === name);
  };
  return (S.audit.ddi_alerts || []).filter(hit);
}
function worstFor(label) {
  const order = ["Contraindicated", "Major", "Moderate", "Minor"];
  const list = alertsFor(label);
  for (const sev of order) if (list.some((a) => a.severity === sev)) return sev;
  return null;
}

/* ================================================================ views */
function topBar(right) {
  const p = S.patient;
  return `<div class="top">
    <span class="brand">ARPA</span>
    ${p.name ? `<span class="pname">${esc(p.name)}</span>` : ""}
    ${patientLine() ? `<span class="pmeta">${esc(patientLine())}</span>` : ""}
    ${p.egfr != null ? `<span class="chip">eGFR ${esc(p.egfr)}</span>` : ""}
    ${p.hepatic_status ? `<span class="pmeta">Liver ${esc(p.hepatic_status)}</span>` : ""}
    ${p.allergies ? `<span class="allergy">Allergy: ${esc(p.allergies)}</span>` : ""}
    <button class="linklike" data-act="patient">${p.name ? "Edit patient" : "Add patient"}</button>
    <span class="spacer"></span>${right}
  </div>`;
}

function medRow(m, i) {
  const sev = worstFor(m.label);
  const n = alertsFor(m.label).length;
  const badge = sev
    ? `<button class="sev sev-${sevCls(sev)}" data-act="open-first" data-i="${i}">${mark(sev)}${esc(sev)}</button>`
    : (S.audit ? `<span class="tiny">no rule matched</span>` : "");
  return `<div class="row" data-i="${i}">
    <div class="rowmain">
      <div class="hand">${esc(m.input)}</div>
      <div><span class="resolved">${esc(m.label)}</span>
        ${m.composition ? `<span class="dosing"> · ${esc(m.composition)}</span>` : ""}</div>
      ${n > 1 ? `<div class="tiny">Involved in ${n} alerts</div>` : ""}
    </div>
    <div class="rowright">
      ${badge}
      <button class="chgbtn" data-act="remove" data-i="${i}">Remove</button>
    </div>
  </div>`;
}

function candsBlock() {
  if (!S.cands) return "";
  const c = S.cands;
  if (!c.candidates.length) {
    return `<div class="cands"><div class="candhead">${esc(c.note || "No match.")}</div>
      <button class="btn" data-act="dismiss">Dismiss</button></div>`;
  }
  return `<div class="cands">
    <div class="candhead">Read as <b>${esc((c.readings || []).join("”, “"))}</b> — tap the right one. Nothing is added until you do.</div>
    <div class="chiprow">${c.candidates.map((x, i) => `
      <button class="cand${x.near_miss || x.match_score < 0.6 ? " low" : ""}" data-act="confirm" data-i="${i}">
        <b>${esc(x.label)}</b>
        <span class="c2">${esc(x.composition || x.dosage_form || "")}${x.manufacturer ? " · " + esc(x.manufacturer) : ""}</span>
        ${x.near_miss || x.match_score < 0.6 ? '<span class="lowtag">low confidence</span>' : ""}
      </button>`).join("")}
    </div>
    <div style="margin-top:10px"><button class="btn" data-act="dismiss">None of these</button></div>
  </div>`;
}

function safetyPanel() {
  const a = S.audit;
  if (!a) return `<div class="empty">${S.meds.length ? "Checking…" : "Write a medicine to begin."}</div>`;

  let warn = "";
  // Allergy findings go first and are never collapsed: a drug from a class the
  // patient reacted to is the most actionable thing on this screen.
  const alg = a.allergy || {};
  for (const al of alg.alerts || []) {
    warn += `<div class="alert a-${sevCls(al.severity)}" style="margin-bottom:12px">
      <div class="a-title sev-${sevCls(al.severity)}">${mark(al.severity)}
        <span style="color:var(--ink)">Allergy: ${esc(al.generic_name)}</span></div>
      <div class="a-body">${esc(al.clinical_management)}</div>
      ${al.kind === "cross_class" ? '<div class="tiny">Different class \u2014 possible cross-reactivity, your judgement</div>' : ""}
      ${!al.reviewed_by ? '<div class="tiny">This allergy rule has not been reviewed by a clinician yet</div>' : ""}
    </div>`;
  }
  if ((alg.unmatched_terms || []).length)
    warn += `<div class="warnbox"><b>Allergy not understood:</b> ${esc(alg.unmatched_terms.join(", "))}.
      ARPA could not map this to a drug class, so <b>nothing was checked against it</b>.</div>`;
  if (alg.table_missing)
    warn += `<div class="warnbox"><b>Allergy checking is not available</b> — the allergy tables are not loaded.
      The allergies shown above were not checked.</div>`;

  if ((a.unresolved_medicines || []).length)
    warn += `<div class="warnbox"><b>Not analysed:</b> ${esc(a.unresolved_medicines.join(", "))}. These were not checked at all.</div>`;
  if ((a.checks_skipped || []).length)
    warn += `<div class="warnbox"><b>Checks that could not run:</b> ${
      esc(a.checks_skipped.map((c) => c.label || c.table || c).join(", "))}. This result is incomplete.</div>`;
  if (a.overall_risk === "NO_RULE_MATCHED")
    warn += `<div class="warnbox"><b>No rule matched.</b> ARPA stores known dangers only — this is not a statement that the combination is safe.</div>`;
  if (a.overall_risk === "NOT_ASSESSED")
    warn += `<div class="warnbox"><b>Not assessed.</b> Nothing could be resolved, so no check ran.</div>`;

  // A patient-context gap is worth saying on every tab, not only the Organs
  // one: the prescriber entered an eGFR and is entitled to know which of these
  // drugs that eGFR was actually used against.
  const c0 = a.coverage || {};
  const ctxGaps = (c0.no_renal_record || []).length + (c0.no_qt_serotonin_record || []).length
                + (c0.no_pregnancy_record || []).length;
  if (ctxGaps && S.tab !== "organs")
    warn += `<div class="warnbox"><b>Patient-specific checks are incomplete.</b>
      Some of these medicines have no kidney, QT or pregnancy record in ARPA.
      Open the Organs tab to see which.</div>`;

  let body = "";
  if (S.tab === "inter") {
    const list = a.ddi_alerts || [];
    body = list.length ? list.map((al) => {
      const k = alertKey(al), d = S.decisions[k];
      return `<div class="alert a-${sevCls(al.severity)}">
        <div class="a-title sev-${sevCls(al.severity)}">${mark(al.severity)}
          <span style="color:var(--ink)">${esc(al.drug_a)} with ${esc(al.drug_b)}</span></div>
        <div class="a-body">${esc(al.expected_effect || "")} ${esc(al.clinical_management || "")}</div>
        ${d ? `<div class="decided">✓ ${esc(d.action)}</div>` : `<div class="a-acts">
            <button class="btn btn-danger" data-act="detail" data-k="${esc(k)}">See options</button>
            <button class="btn btn-ghost" data-act="ack" data-k="${esc(k)}">Acknowledge</button>
          </div>`}
      </div>`;
    }).join("") : `<div class="empty">No interaction rule matched these medicines. That is not the same as safe.</div>`;

    const gaps = (a.coverage && a.coverage.pairs_without_rule) || [];
    if (gaps.length) body += `<div class="warnbox"><b>${gaps.length} pair(s) have no rule in ARPA:</b> ${
      esc(gaps.slice(0, 6).map((p) => `${p.drug_a} + ${p.drug_b}`).join("; "))}${gaps.length > 6 ? "…" : ""}</div>`;

  } else if (S.tab === "organs") {
    const r = a.phase6_registries || {};
    const groups = [["Kidney (eGFR)", r.renal_alerts], ["Pregnancy", r.pregnancy_alerts],
                    ["Lung", r.pulmonary_alerts]];
    body = groups.map(([t, items]) => (items && items.length) ? `<div class="alert a-${
      sevCls((items[0] || {}).severity)}"><div class="a-title">${mark((items[0] || {}).severity)}
      <span>${esc(t)}</span></div><div class="a-body">${items.map((i) =>
        esc(i.clinical_management || i.guidance || i.generic_name || "")).join("<br>")}</div></div>` : "").join("")
      || `<div class="empty">No organ-specific rule matched.</div>`;

    // The registries are thin: at the last count 33 of 4,840 ingredients had a
    // kidney threshold, 52 a QT entry, 39 a pregnancy record. So for most drugs
    // "no alert" means ARPA HAS NOTHING ON FILE, not that the drug is fine --
    // and this panel sits next to a header showing the patient's eGFR, which
    // makes the silence read as reassurance. Name the drugs that were not
    // checked, every time.
    const cov = a.coverage || {};
    const gapLists = [
      ["kidney dose rule", cov.no_renal_record],
      ["QT / serotonin entry", cov.no_qt_serotonin_record],
      ["pregnancy record", cov.no_pregnancy_record],
    ].filter(([, list]) => (list || []).length);
    body += gapLists.map(([what, list]) => `<div class="warnbox">
      <b>No ${esc(what)} on file for:</b> ${esc(list.join(", "))}.
      These drugs were <b>not</b> checked for this. Absence of an alert is not a safety finding.
    </div>`).join("");

  } else {
    const t = (a.summary || {});
    body = `<div class="alert a-info"><div class="a-title">${mark("Info")}<span>Pharmacokinetics</span></div>
      <div class="a-body">${t.molecular_targets_count || 0} molecular targets, ${
      t.shared_target_overlaps || 0} shared target overlap(s), ${
      t.shared_reactome_pathways || 0} shared pathway(s).<br>
      QT: ${esc(t.qt_risk_tier || "—")} · Serotonin: ${esc(t.serotonin_risk_tier || "—")}</div></div>`;
  }

  const n = (a.ddi_alerts || []).length;
  const organs = (a.summary || {}).organ_systems_flagged || 0;
  return `<div class="phead"><h2 class="ptitle">Safety check</h2>
      <span class="tiny">${S.busy ? "Checking…" : "Updated as you write"}</span></div>
    <div class="tiny" style="margin:-8px 0 12px">Ruleset ${esc(a.ruleset_version || "unknown")} · overall ${esc(a.overall_risk || "—")}</div>
    ${warn}
    <div class="tabs">
      <button data-act="tab" data-t="inter" class="${S.tab === "inter" ? "on" : ""}">Interactions ${n}</button>
      <button data-act="tab" data-t="organs" class="${S.tab === "organs" ? "on" : ""}">Organs ${organs}</button>
      <button data-act="tab" data-t="pk" class="${S.tab === "pk" ? "on" : ""}">PK and PD</button>
    </div>${body}`;
}

function viewPad() {
  return topBar(`<button class="btn btn-primary" data-act="sign" ${S.meds.length ? "" : "disabled"}>Review and sign</button>`) + `
  <div class="wrap">
    <div class="left">
      <div class="rxhead"><span class="rxglyph">&#8478;</span>
        <div><div class="rxtitle">New prescription</div>
          <div class="rxsub">${new Date().toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}</div></div>
        <span class="spacer"></span>
        <span class="tiny">${S.meds.length} medicine${S.meds.length === 1 ? "" : "s"} confirmed</span>
      </div>
      <div id="rows"><svg id="connectors"></svg>
        ${S.meds.map(medRow).join("")}
        ${candsBlock()}
        <div class="writearea">
          ${S.mode === "pen"
            ? `<div class="padwrap"><canvas id="pad"></canvas>
                 ${S.meds.length || S.cands ? "" : '<div class="padhint hand">Write the next medicine here</div>'}</div>`
            : `<input id="typebox" placeholder="Type a medicine name, then Enter" autocomplete="off">`}
        </div>
      </div>
      <div class="tools">
        <div class="seg">
          <button data-act="mode" data-m="pen" class="${S.mode === "pen" ? "on" : ""}">Pen</button>
          <button data-act="mode" data-m="keyboard" class="${S.mode === "keyboard" ? "on" : ""}">Keyboard</button>
        </div>
        ${S.mode === "pen" ? `<button class="btn" data-act="undo">Undo stroke</button>
          <button class="btn btn-primary" data-act="read">Read this line</button>` : ""}
        <span class="spacer"></span>
        <span class="tiny">Lines in the margin join medicines that interact</span>
      </div>
    </div>
    <div class="right">${safetyPanel()}</div>
  </div>`;
}

function viewDetail() {
  const a = (S.audit.ddi_alerts || []).find((x) => alertKey(x) === S.detailKey);
  if (!a) { S.view = "pad"; return viewPad(); }
  const p = S.patient, why = [];
  if (p.age != null && p.age >= 65) why.push(["Age " + p.age, "Over 65 raises the risk of this interaction"]);
  if (p.egfr != null && p.egfr < 60) why.push(["eGFR " + p.egfr, "Reduced clearance adds to the build-up"]);
  if (p.hepatic_status && p.hepatic_status !== "normal") why.push(["Liver " + p.hepatic_status, "Hepatic clearance is reduced"]);

  return topBar(`<button class="btn" data-act="back">Back to prescription</button>`) + `
  <div class="detail">
    <div class="dmain">
      <div class="sevlabel sev-${sevCls(a.severity)}">${mark(a.severity)}${esc(a.severity)}</div>
      <h1 class="dtitle">${esc(a.drug_a)} with ${esc(a.drug_b)}</h1>
      <p class="dlede">${esc(a.clinical_management || "")}</p>

      <h3 class="sec">How it happens</h3>
      <div class="mech">
        <div class="mbox"><b>${esc(a.drug_a)}</b><span class="m2">${esc((a.drug_a_brands || []).join(", "))}</span></div>
        <span class="marrow">→ ${esc(a.pathway_or_class || "affects")} →</span>
        <div class="mbox"><b>${esc(a.drug_b)}</b><span class="m2">${esc((a.drug_b_brands || []).join(", "))}</span></div>
      </div>
      <div class="mout"><b>${esc(a.expected_effect || "")}</b></div>

      ${why.length ? `<h3 class="sec" style="margin-top:28px">Why the risk is higher for this patient</h3>
        <div class="why">${why.map(([t, s]) => `<div class="whycol"><b>${esc(t)}</b><span>${esc(s)}</span></div>`).join("")}</div>` : ""}
    </div>
    <div class="dside">
      <h2 class="ptitle" style="margin-bottom:14px">Your options</h2>
      <table class="opts"><tr><th>Field</th><th>Value</th></tr>
        <tr><td><b>Action</b></td><td>${esc(a.actionability || "—")}</td></tr>
        <tr><td><b>Evidence</b></td><td>${esc(a.evidence_grade || "—")}</td></tr>
        <tr><td><b>Mechanism</b></td><td>${esc(a.pathway_or_class || "—")}</td></tr>
      </table>
      <div class="stack">
        <button class="btn btn-primary" data-act="decide" data-k="${esc(alertKey(a))}" data-d="Changed: ${esc(a.actionability || "acted on")}">${esc(a.actionability || "Act on this")}</button>
        <button class="btn" data-act="decide" data-k="${esc(alertKey(a))}" data-d="Acknowledged, prescribing unchanged">Acknowledge and keep as prescribed</button>
      </div>
      <div class="srcnote">Source: ${esc(a.ref_code || "ARPA clinical registry")}. ARPA stores known dangers only; it never reports a combination as safe.</div>
    </div>
  </div>`;
}

function viewSign() {
  const a = S.audit || {};
  const decided = Object.entries(S.decisions);
  const pending = (a.ddi_alerts || []).filter((x) => !S.decisions[alertKey(x)]);
  return topBar(`<button class="btn" data-act="back">Back to edit</button>`) + `
  <div class="detail">
    <div class="dmain">
      <div class="paper">
        <div class="clinic"><div><b>[CLINIC NAME]</b><div class="tiny">[Address, phone]</div></div>
          <div style="text-align:right"><b>Dr. [YOUR NAME]</b><div class="tiny">Reg. no. [NUMBER]</div></div></div>
        <div class="ptline"><div><b>${esc(S.patient.name || "[Patient]")}</b>${
          patientLine() ? ", " + esc(patientLine()) : ""}</div>
          <div>${new Date().toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}</div></div>
        <div class="tiny">${S.patient.egfr != null ? "eGFR " + esc(S.patient.egfr) + ". " : ""}${
          S.patient.allergies ? "Allergy: " + esc(S.patient.allergies) + "." : ""}</div>
        <div class="rxglyph" style="margin-top:14px">&#8478;</div>
        <table class="rx"><tr><th>Medicine</th><th>Composition</th><th>Note</th></tr>
          ${S.meds.map((m) => `<tr><td><b>${esc(m.label)}</b></td><td>${esc(m.composition || "")}</td>
            <td>${esc((S.decisions[Object.keys(S.decisions).find((k) => k.toLowerCase().includes(m.label.toLowerCase().split(" ")[0])) || ""] || {}).action || "")}</td></tr>`).join("")}
        </table>
        <div class="signbox">Sign here with the stylus</div>
      </div>
    </div>
    <div class="dside">
      <h2 class="ptitle">Before you sign</h2>
      <p class="tiny">${(a.ddi_alerts || []).length} alert(s). Each decision is saved with the prescription.</p>
      ${(a.ddi_alerts || []).map((al) => {
        const d = S.decisions[alertKey(al)];
        return `<div class="decision"><span class="sev-${sevCls(al.severity)}">${mark(al.severity)}</span>
          <div><b>${esc(al.drug_a)} with ${esc(al.drug_b)}</b>
          <span>${d ? esc(d.action) : "No decision recorded yet"}</span></div></div>`;
      }).join("") || `<div class="empty">No interaction rule matched.</div>`}
      ${pending.length ? `<div class="warnbox" style="margin-top:14px"><b>${pending.length} alert(s) have no decision.</b> Record a decision for each before signing.</div>` : ""}
      <div class="stack" style="margin-top:18px">
        <button class="btn btn-primary" data-act="signnow" ${pending.length ? "disabled" : ""}>Sign and send to pharmacy</button>
        <button class="btn" data-act="print">Print</button>
      </div>
    </div>
  </div>`;
}

/* ------------------------------------------------------------ canvas */
let strokes = [], drawing = false, cv = null, ctx = null;
function initCanvas() {
  cv = document.getElementById("pad");
  if (!cv) return;
  const r = cv.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
  cv.width = r.width * dpr; cv.height = r.height * dpr;
  ctx = cv.getContext("2d"); ctx.scale(dpr, dpr);
  ctx.lineWidth = 2.4; ctx.lineCap = "round"; ctx.lineJoin = "round"; ctx.strokeStyle = "#1e3a8a";
  redraw();
  const pos = (e) => { const b = cv.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
  cv.addEventListener("pointerdown", (e) => {
    drawing = true; cv.setPointerCapture(e.pointerId); strokes.push([pos(e)]); e.preventDefault();
  });
  cv.addEventListener("pointermove", (e) => {
    if (!drawing) return;
    strokes[strokes.length - 1].push(pos(e)); redraw(); e.preventDefault();
  });
  const end = () => { drawing = false; };
  cv.addEventListener("pointerup", end); cv.addEventListener("pointercancel", end);
}
function redraw() {
  if (!ctx) return;
  const r = cv.getBoundingClientRect();
  ctx.clearRect(0, 0, r.width, r.height);
  for (const s of strokes) {
    ctx.beginPath();
    s.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
    ctx.stroke();
  }
}
function clearCanvas() { strokes = []; redraw(); }

/* --------------------------------------------- connectors in the margin */
function drawConnectors() {
  const svg = document.getElementById("connectors");
  if (!svg || !S.audit) return;
  const host = document.getElementById("rows");
  svg.setAttribute("height", host.scrollHeight);
  svg.innerHTML = "";
  const rows = [...host.querySelectorAll(".row")];
  const top = host.getBoundingClientRect().top - host.scrollTop;
  let lane = 0;
  for (const al of (S.audit.ddi_alerts || []).slice(0, 4)) {
    const idx = rows.map((r, i) => [r, i])
      .filter(([r]) => {
        const name = S.meds[+r.dataset.i].label.toLowerCase();
        return [al.drug_a, al.drug_b].some((d) => name.includes((d || "").toLowerCase()) ||
               (d || "").toLowerCase().includes(name));
      }).map(([r]) => r);
    if (idx.length < 2) continue;
    const ys = idx.map((r) => { const b = r.getBoundingClientRect(); return b.top - top + b.height / 2; });
    const y1 = Math.min(...ys), y2 = Math.max(...ys);
    const x = 30 - lane * 9;
    const colour = al.severity === "Contraindicated" ? "#a4111f"
                 : al.severity === "Major" ? "#c2410c" : "#a16207";
    const dash = al.severity === "Moderate" ? ' stroke-dasharray="5 4"' : "";
    svg.insertAdjacentHTML("beforeend",
      `<path d="M${x + 8} ${y1} H${x} V${y2} H${x + 8}" fill="none" stroke="${colour}" stroke-width="2"${dash}/>`);
    lane++;
  }
}

/* ---------------------------------------------------------- patient dlg */
function patientDialog() {
  const p = S.patient;
  const dlg = document.createElement("dialog");
  dlg.innerHTML = `<form method="dialog" class="dlg"><h3>Patient</h3>
    <label class="fld"><span>Name</span><input name="name" value="${esc(p.name)}"></label>
    <label class="fld"><span>Age (years)</span><input name="age" type="number" min="0" max="120" value="${p.age ?? ""}"></label>
    <label class="fld"><span>Sex</span><select name="sex">
      <option value="">—</option><option${p.sex === "male" ? " selected" : ""}>male</option>
      <option${p.sex === "female" ? " selected" : ""}>female</option></select></label>
    <label class="fld"><span>Weight (kg)</span><input name="weight_kg" type="number" min="0" max="300" value="${p.weight_kg ?? ""}"></label>
    <label class="fld"><span>eGFR</span><input name="egfr" type="number" min="0" max="200" value="${p.egfr ?? ""}"></label>
    <label class="fld"><span>Liver</span><select name="hepatic_status">
      ${["normal", "abnormal", "unknown"].map((v) => `<option${p.hepatic_status === v ? " selected" : ""}>${v}</option>`).join("")}
    </select></label>
    <label class="fld"><span>Pregnancy</span><select name="pregnancy_status">
      ${["Not applicable", "Not pregnant", "Pregnant", "Unknown"].map((v) => `<option${p.pregnancy_status === v ? " selected" : ""}>${v}</option>`).join("")}
    </select></label>
    <label class="fld"><span>Serum potassium (mEq/L)</span><input name="potassium_meq_l" type="number" step="0.1" value="${p.potassium_meq_l ?? ""}"></label>
    <label class="fld"><span>Allergies \u2014 comma separated (e.g. sulfa, penicillin)</span><input name="allergies" value="${esc(p.allergies)}" placeholder="sulfa drugs, penicillin"></label>
    <div style="display:flex;gap:10px;justify-content:flex-end">
      <button class="btn" value="cancel">Cancel</button>
      <button class="btn btn-primary" value="ok">Save</button></div></form>`;
  document.body.appendChild(dlg);
  dlg.showModal();
  dlg.addEventListener("close", () => {
    if (dlg.returnValue === "ok") {
      const f = dlg.querySelector("form");
      const num = (v) => (v === "" || v == null ? null : Number(v));
      S.patient = {
        name: f.name.value.trim(), age: num(f.age.value), sex: f.sex.value,
        weight_kg: num(f.weight_kg.value), egfr: num(f.egfr.value),
        hepatic_status: f.hepatic_status.value, pregnancy_status: f.pregnancy_status.value,
        has_asthma_copd: p.has_asthma_copd, potassium_meq_l: num(f.potassium_meq_l.value),
        allergies: f.allergies.value.trim(),
      };
      runAudit();
    }
    dlg.remove(); render();
  });
}

/* ------------------------------------------------------------- render */
function render() {
  const app = document.getElementById("app");
  app.innerHTML = S.view === "detail" ? viewDetail() : S.view === "sign" ? viewSign() : viewPad();
  if (S.view === "pad") {
    if (S.mode === "pen") initCanvas();
    else {
      const tb = document.getElementById("typebox");
      if (tb) { tb.focus(); tb.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && tb.value.trim().length >= 2) { sendTyped(tb.value.trim()); tb.value = ""; }
      }); }
    }
    requestAnimationFrame(drawConnectors);
  }
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-act]");
  if (!b) return;
  const a = b.dataset.act;
  if (a === "mode")      { S.mode = b.dataset.m; S.cands = null; render(); }
  else if (a === "undo") { strokes.pop(); redraw(); }
  else if (a === "read") {
    if (!strokes.length) return toast("Write a medicine first.");
    sendStrokes(cv.toDataURL("image/png"));
  }
  else if (a === "confirm") confirmCandidate(+b.dataset.i);
  else if (a === "dismiss") { S.cands = null; clearCanvas(); render(); }
  else if (a === "remove") removeMed(+b.dataset.i);
  else if (a === "tab") { S.tab = b.dataset.t; render(); }
  else if (a === "detail") { S.detailKey = b.dataset.k; S.view = "detail"; render(); }
  else if (a === "open-first") {
    const first = alertsFor(S.meds[+b.dataset.i].label)[0];
    if (first) { S.detailKey = alertKey(first); S.view = "detail"; render(); }
  }
  else if (a === "ack") { S.decisions[b.dataset.k] = { action: "Acknowledged, prescribing unchanged" }; render(); }
  else if (a === "decide") { S.decisions[b.dataset.k] = { action: b.dataset.d }; S.view = "pad"; render(); }
  else if (a === "back") { S.view = "pad"; render(); }
  else if (a === "sign") { S.view = "sign"; render(); }
  else if (a === "patient") patientDialog();
  else if (a === "print") window.print();
  else if (a === "signnow") toast("Signing and pharmacy sending are not built yet — this is the prototype.");
});

render();
