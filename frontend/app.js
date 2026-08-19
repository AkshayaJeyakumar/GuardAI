/**
 * GuardAI Dashboard — app.js
 *
 * Architecture:
 *   - All governance decisions come from the backend PolicyEngine.
 *   - The frontend is purely: input → display → approval interaction.
 *   - No policy logic is duplicated here (no delete limits, email rules, etc.)
 *
 * Sections:
 *   1. API layer          — typed wrappers around fetch()
 *   2. State              — minimal reactive state
 *   3. Renderers          — DOM-update functions
 *   4. Event handlers     — user actions (form submit, approve, reject)
 *   5. Refresh cycle      — orchestrate all data refreshes
 *   6. Scenario buttons   — pre-fill and submit quick scenarios
 *   7. Init               — bind events and start the refresh cycle
 */

'use strict';

/* ═══════════════════════════════════════════════════════════════════
   1. API LAYER
═══════════════════════════════════════════════════════════════════ */

const API = (() => {
  /**
   * Perform a GET request and return parsed JSON.
   * Throws on non-2xx responses.
   */
  async function get(path) {
    const res = await fetch(path, { headers: { 'Accept': 'application/json' } });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `HTTP ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  /**
   * Perform a POST request with a JSON body.
   * Throws on non-2xx responses, including the detail message from FastAPI.
   */
  async function post(path, data = {}) {
    const res = await fetch(path, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
      },
      body: JSON.stringify(data),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.detail || `HTTP ${res.status} ${res.statusText}`);
    }
    return res.json();
  }

  return { get, post };
})();


/* ═══════════════════════════════════════════════════════════════════
   2. STATE
═══════════════════════════════════════════════════════════════════ */

const State = {
  isBackendUp:  false,
  auditLimit:   25,
  refreshTimer: null,
  REFRESH_MS:   10_000,   // auto-refresh interval
};


/* ═══════════════════════════════════════════════════════════════════
   3. RENDERERS  (pure DOM mutations — no fetch calls)
═══════════════════════════════════════════════════════════════════ */

/** Format an ISO timestamp as "HH:MM:SS" with a tooltip showing the full date. */
function formatTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso + (iso.endsWith('Z') ? '' : 'Z'));
  const pad = n => String(n).padStart(2, '0');
  return `<span title="${d.toLocaleString()}">${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}</span>`;
}

/** Convert a decision / status string to a CSS badge class. */
function badgeClass(value) {
  const v = (value || '').toLowerCase().replace(/[^a-z_]/g, '_');
  return `badge badge--${v}`;
}

/** Human-readable label for an outcome. */
function outcomeLabel(outcome) {
  const MAP = {
    'LOG_AND_ALLOW': '✓ Action Allowed & Logged',
    'BLOCK':         '✗ Action Blocked',
    'REQUIRE_HITL':  '⚑ Human Approval Required',
  };
  return MAP[outcome] || outcome;
}

/** Map an outcome string to the result-outcome CSS modifier. */
function outcomeClass(outcome) {
  if (outcome === 'LOG_AND_ALLOW') return 'result-outcome--allow';
  if (outcome === 'BLOCK')         return 'result-outcome--block';
  return 'result-outcome--hitl';
}

/** Escape HTML to safely render user-provided strings in tables. */
function esc(str) {
  if (str == null) return '—';
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

// ── Health indicator ────────────────────────────────────────────────

function renderHealth(healthy) {
  const dot   = document.getElementById('health-dot');
  const label = document.getElementById('health-label');
  const badge = document.getElementById('health-badge');
  State.isBackendUp = healthy;

  if (healthy) {
    dot.className   = 'health-dot health-dot--healthy';
    label.textContent = 'System Healthy';
    badge.title     = 'Backend is reachable';
  } else {
    dot.className   = 'health-dot health-dot--unhealthy';
    label.textContent = 'System Unavailable';
    badge.title     = 'Unable to reach backend';
  }
}

// ── Stats cards ─────────────────────────────────────────────────────

function renderStats(stats) {
  const set = (id, val) => {
    const el = document.getElementById(id);
    if (el) el.textContent = val ?? '—';
  };
  set('stat-total-val',    stats.total_actions);
  set('stat-allowed-val',  stats.allowed);
  set('stat-blocked-val',  stats.blocked);
  set('stat-pending-val',  stats.pending_hitl);
  set('stat-rejected-val', stats.rejected);
}

// ── Audit table ─────────────────────────────────────────────────────

function renderAudit(logs) {
  const tbody = document.getElementById('audit-tbody');
  if (!logs || !logs.length) {
    tbody.innerHTML = '<tr class="table-empty-row"><td colspan="6">No actions recorded yet.</td></tr>';
    return;
  }

  tbody.innerHTML = logs.map(r => `
    <tr>
      <td class="mono">${formatTime(r.timestamp)}</td>
      <td>${esc(r.agent_id)}</td>
      <td><code class="mono">${esc(r.tool)}</code></td>
      <td><span class="${badgeClass(r.decision)}">${esc(r.decision)}</span></td>
      <td><span class="${badgeClass(r.execution_status)}">${esc(r.execution_status)}</span></td>
      <td class="mono" style="font-size:11px;color:var(--text-muted)">${esc(r.matched_rule)}</td>
    </tr>
  `).join('');
}

// ── Pending approvals ────────────────────────────────────────────────

function renderPending(approvals) {
  const list  = document.getElementById('pending-list');
  const empty = document.getElementById('pending-empty');
  const count = document.getElementById('pending-count');

  count.textContent = approvals.length;

  if (!approvals.length) {
    list.innerHTML = '';
    list.appendChild(empty);
    empty.classList.remove('hidden');
    return;
  }

  empty.classList.add('hidden');

  list.innerHTML = approvals.map(a => {
    let params = '{}';
    try { params = JSON.stringify(JSON.parse(a.parameters || '{}'), null, 2); }
    catch { params = String(a.parameters || '{}'); }

    return `
    <article class="approval-card" data-approval-id="${a.id}">
      <div class="approval-card-header">
        <code class="approval-tool">${esc(a.tool)}</code>
        <span class="approval-time">${formatTime(a.timestamp)}</span>
      </div>

      <div class="approval-field">
        <span class="approval-field-label">Agent</span>
        <span class="approval-field-value">${esc(a.agent_id)}</span>
      </div>

      <div class="approval-field">
        <span class="approval-field-label">Parameters</span>
        <pre class="approval-field-value approval-field-value--mono">${esc(params)}</pre>
      </div>

      <div class="approval-field">
        <span class="approval-field-label">Reason</span>
        <span class="approval-reason">${esc(a.reason)}</span>
      </div>

      <div class="approval-actions">
        <button
          class="btn-approve"
          id="approve-${a.id}"
          data-id="${a.id}"
          type="button"
          aria-label="Approve approval ${a.id}"
        >✓ Approve</button>
        <button
          class="btn-reject"
          id="reject-${a.id}"
          data-id="${a.id}"
          type="button"
          aria-label="Reject approval ${a.id}"
        >✗ Reject</button>
      </div>
    </article>`;
  }).join('');

  // Bind approve / reject buttons on the freshly rendered cards
  list.querySelectorAll('.btn-approve').forEach(btn =>
    btn.addEventListener('click', () => handleApprove(Number(btn.dataset.id)))
  );
  list.querySelectorAll('.btn-reject').forEach(btn =>
    btn.addEventListener('click', () => handleReject(Number(btn.dataset.id)))
  );
}

// ── Action result panel ─────────────────────────────────────────────

function renderResult(result) {
  const panel = document.getElementById('result-panel');

  // Outcome badge
  const badge = document.getElementById('result-outcome-badge');
  badge.className = `result-outcome ${outcomeClass(result.outcome)}`;
  badge.textContent = outcomeLabel(result.outcome);

  // Status fields
  document.getElementById('result-exec-status').textContent = result.execution_status || '—';
  document.getElementById('result-rule').textContent        = result.matched_rule      || '—';
  document.getElementById('result-reason').textContent      = result.reason            || '—';

  // Approval ID (only for HITL)
  const approvalRow = document.getElementById('result-approval-row');
  const approvalId  = document.getElementById('result-approval-id');
  if (result.approval_id != null) {
    approvalRow.style.display = '';
    approvalId.textContent = `#${result.approval_id}`;
  } else {
    approvalRow.style.display = 'none';
  }

  // Tool result (JSON)
  const trWrap = document.getElementById('result-tool-result-wrap');
  const trEl   = document.getElementById('result-tool-result');
  if (result.tool_result) {
    trWrap.style.display = '';
    trEl.textContent = JSON.stringify(result.tool_result, null, 2);
  } else {
    trWrap.style.display = 'none';
  }

  panel.classList.remove('hidden');
}

function hideResult() {
  document.getElementById('result-panel').classList.add('hidden');
}

// ── Last updated timestamp ──────────────────────────────────────────

function renderLastUpdated() {
  const el = document.getElementById('last-updated');
  if (el) {
    const d = new Date();
    const pad = n => String(n).padStart(2, '0');
    el.textContent = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  }
}

// ── Global connection error ─────────────────────────────────────────

function showGlobalError(visible) {
  const el = document.getElementById('global-error');
  el.classList.toggle('hidden', !visible);
}

// ── Inline error banners ────────────────────────────────────────────

function showBannerError(elementId, message) {
  const el = document.getElementById(elementId);
  if (!el) return;
  el.textContent = message;
  el.classList.remove('hidden');
}

function hideBannerError(elementId) {
  const el = document.getElementById(elementId);
  if (el) el.classList.add('hidden');
}

// ── Dynamic parameter fields ────────────────────────────────────────

function showParamFields(tool) {
  ['delete_records', 'send_email', 'read_file'].forEach(t => {
    const el = document.getElementById(`params-${t}`);
    if (el) el.classList.toggle('hidden', t !== tool);
  });
}


/* ═══════════════════════════════════════════════════════════════════
   4. DATA FETCHERS  (API calls → renderers)
═══════════════════════════════════════════════════════════════════ */

async function fetchHealth() {
  try {
    const data = await API.get('/health');
    renderHealth(data.status === 'healthy');
    showGlobalError(false);

    // ── Phase 6: show demo mode badge when demo_mode is true ──────────────
    // We probe a known demo endpoint to check if it's accessible;
    // if it returns 200, demo mode is on.
    const demoBadge  = document.getElementById('demo-mode-badge');
    const resetBtn   = document.getElementById('btn-reset-demo');
    try {
      // A lightweight OPTIONS-style check: if the endpoint exists (not 403),
      // demo mode is enabled. We rely on the demo reset responding correctly.
      const testReset = await fetch('/api/v1/demo/reset', { method: 'POST' });
      const isDemoMode = testReset.status !== 403;
      if (demoBadge) demoBadge.classList.toggle('hidden', !isDemoMode);
      if (resetBtn)  resetBtn.classList.toggle('hidden', !isDemoMode);
    } catch (_) {
      /* ignore network errors for demo check */
    }
  } catch {
    renderHealth(false);
    showGlobalError(true);
  }
}


async function fetchStats() {
  try {
    const data = await API.get('/api/v1/dashboard/stats');
    renderStats(data);
  } catch (err) {
    console.warn('Stats fetch failed:', err.message);
  }
}

async function fetchAudit() {
  try {
    const data = await API.get(`/api/v1/agent/actions?limit=${State.auditLimit}`);
    renderAudit(data.actions || []);
    hideBannerError('audit-error');
  } catch (err) {
    renderAudit([]);
    showBannerError('audit-error', `Recent actions unavailable: ${err.message}`);
  }
}

async function fetchPending() {
  try {
    const data = await API.get('/api/v1/approvals/pending');
    renderPending(data.pending || []);
    hideBannerError('pending-error');
  } catch (err) {
    showBannerError('pending-error', `Pending approvals unavailable: ${err.message}`);
  }
}

/** Refresh all dashboard sections. */
async function refreshAll() {
  await Promise.allSettled([
    fetchHealth(),
    fetchStats(),
    fetchAudit(),
    fetchPending(),
  ]);
  renderLastUpdated();
}


/* ═══════════════════════════════════════════════════════════════════
   5. EVENT HANDLERS
═══════════════════════════════════════════════════════════════════ */

/**
 * Build the parameters dict from the form fields for the currently
 * selected tool. All governance logic lives in the backend — the
 * frontend collects values only.
 */
function buildParameters(tool) {
  switch (tool) {
    case 'delete_records': {
      const cnt = parseInt(document.getElementById('param-record-count').value, 10);
      return { record_count: isNaN(cnt) ? 1 : cnt };
    }
    case 'send_email': {
      const domain  = document.getElementById('param-domain').value.trim();
      const subject = document.getElementById('param-subject').value.trim();
      return { recipient_domain: domain || 'example.com', subject: subject || '(no subject)' };
    }
    case 'read_file': {
      const path = document.getElementById('param-path').value.trim();
      return { path: path || '/data/file.txt' };
    }
    default:
      return {};
  }
}

/** Submit an action to the backend via the agent endpoint. */
async function submitAction(tool, parameters, agentId) {
  const btn = document.getElementById('submit-btn');
  btn.disabled = true;
  btn.textContent = 'Submitting…';
  hideBannerError('sim-error');
  hideResult();

  try {
    const result = await API.post('/api/v1/agent/actions', {
      agent_id:   agentId || 'evaluator-001',
      tool,
      parameters,
    });
    renderResult(result);
    // Refresh dashboard so stats and audit update immediately
    await refreshAll();
  } catch (err) {
    showBannerError('sim-error', `Error: ${err.message}`);
  } finally {
    btn.disabled = false;
    btn.innerHTML = `
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="currentColor" width="16" height="16" aria-hidden="true">
        <path d="M2 21l21-9L2 3v7l15 2-15 2v7z"/>
      </svg>
      Submit Action`;
  }
}

/** Approve a pending HITL request. */
async function handleApprove(approvalId) {
  const btn = document.getElementById(`approve-${approvalId}`);
  const rej = document.getElementById(`reject-${approvalId}`);
  if (btn) btn.disabled = true;
  if (rej) rej.disabled = true;

  try {
    await API.post(`/api/v1/approvals/${approvalId}/approve`);
    await refreshAll();
  } catch (err) {
    showBannerError('pending-error', `Approve failed: ${err.message}`);
    if (btn) btn.disabled = false;
    if (rej) rej.disabled = false;
  }
}

/** Reject a pending HITL request. */
async function handleReject(approvalId) {
  const btn = document.getElementById(`reject-${approvalId}`);
  const app = document.getElementById(`approve-${approvalId}`);
  if (btn) btn.disabled = true;
  if (app) app.disabled = true;

  try {
    await API.post(`/api/v1/approvals/${approvalId}/reject`);
    await refreshAll();
  } catch (err) {
    showBannerError('pending-error', `Reject failed: ${err.message}`);
    if (btn) btn.disabled = false;
    if (app) app.disabled = false;
  }
}


/* ═══════════════════════════════════════════════════════════════════
   6. SCENARIO BUTTONS
   Each fills the form fields and submits automatically.
   NO policy logic lives here — the backend decides the outcome.
═══════════════════════════════════════════════════════════════════ */

const SCENARIOS = [
  {
    id:         'sc-allow',
    tool:       'delete_records',
    parameters: { record_count: 5 },
    label:      'Delete 5 Records',
  },
  {
    id:         'sc-block',
    tool:       'delete_records',
    parameters: { record_count: 500 },
    label:      'Delete 500 Records',
  },
  {
    id:         'sc-hitl',
    tool:       'send_email',
    parameters: { recipient_domain: 'gmail.com', subject: 'GuardAI Demo — External Email' },
    label:      'External Email',
  },
  {
    id:         'sc-internal',
    tool:       'send_email',
    parameters: { recipient_domain: 'company.internal', subject: 'GuardAI Demo — Internal Memo' },
    label:      'Internal Email',
  },
  {
    id:         'sc-confidential',
    tool:       'read_file',
    parameters: { path: '/data/confidential/report.pdf' },
    label:      'Read Confidential File',
  },
];

function bindScenarioButtons() {
  SCENARIOS.forEach(scenario => {
    const btn = document.getElementById(scenario.id);
    if (!btn) return;

    btn.addEventListener('click', () => {
      // Update the form to reflect the chosen scenario
      const toolSel = document.getElementById('tool-select');
      toolSel.value = scenario.tool;
      showParamFields(scenario.tool);

      // Fill param fields
      if (scenario.tool === 'delete_records') {
        document.getElementById('param-record-count').value =
          scenario.parameters.record_count ?? 5;
      } else if (scenario.tool === 'send_email') {
        document.getElementById('param-domain').value  = scenario.parameters.recipient_domain || '';
        document.getElementById('param-subject').value = scenario.parameters.subject || '';
      } else if (scenario.tool === 'read_file') {
        document.getElementById('param-path').value = scenario.parameters.path || '';
      }

      // Submit immediately
      const agentId = document.getElementById('agent-id').value.trim() || 'evaluator-001';
      submitAction(scenario.tool, scenario.parameters, agentId);
    });
  });
}


/* ═══════════════════════════════════════════════════════════════════
   7. INIT — bind all events and start the data cycle
═══════════════════════════════════════════════════════════════════ */

function init() {
  // ── Tool selector → dynamic param fields
  const toolSel = document.getElementById('tool-select');
  toolSel.addEventListener('change', () => showParamFields(toolSel.value));
  showParamFields(toolSel.value);   // set initial visibility

  // ── Audit limit selector
  const limitSel = document.getElementById('audit-limit');
  if (limitSel) {
    limitSel.addEventListener('change', () => {
      State.auditLimit = parseInt(limitSel.value, 10);
      fetchAudit();
    });
  }

  // ── Manual form submit
  const form = document.getElementById('action-form');
  form.addEventListener('submit', async e => {
    e.preventDefault();
    const tool     = document.getElementById('tool-select').value;
    const agentId  = document.getElementById('agent-id').value.trim() || 'evaluator-001';
    const params   = buildParameters(tool);
    await submitAction(tool, params, agentId);
  });

  // ── Scenario buttons
  bindScenarioButtons();

  // ── Reset Demo button (Phase 6)
  const resetBtn = document.getElementById('btn-reset-demo');
  if (resetBtn) {
    resetBtn.addEventListener('click', async () => {
      if (!confirm('⚠ Reset Demo?\n\nThis will delete ALL agent actions, approvals, and audit records.\nThe application will be ready for a fresh demonstration.\n\nProceed?')) return;
      resetBtn.disabled = true;
      try {
        const r = await API.post('/api/v1/demo/reset');
        // Clear the chat conversation history as well
        const chatMessages = document.getElementById('chat-messages');
        const chatEmpty    = document.getElementById('chat-empty');
        if (chatMessages) {
          chatMessages.innerHTML = '';
          if (chatEmpty) {
            chatEmpty.style.display = '';
            chatMessages.appendChild(chatEmpty);
          }
        }
        await refreshAll();
        // Brief visual confirmation
        const orig = resetBtn.innerHTML;
        resetBtn.innerHTML = '✓ Reset!';
        setTimeout(() => { resetBtn.innerHTML = orig; resetBtn.disabled = false; }, 1800);
      } catch (err) {
        alert(`Reset failed: ${err.message}`);
        resetBtn.disabled = false;
      }
    });
  }

  // ── Initial data load
  refreshAll();

  // ── Auto-refresh every N seconds
  State.refreshTimer = setInterval(refreshAll, State.REFRESH_MS);
}

// Start when the DOM is ready
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}


/* ═══════════════════════════════════════════════════════════════════
   PHASE 5 — AI AGENT CHAT
═══════════════════════════════════════════════════════════════════ */

/* ── LLM Status Indicator ─────────────────────────────────────────── */

async function updateLLMStatus() {
  try {
    const health = await API.get('/health');
    const dot   = document.getElementById('llm-status-dot');
    const label = document.getElementById('llm-status-label');
    if (!dot || !label) return;

    if (health.llm_configured) {
      dot.className   = 'llm-status-dot active';
      label.textContent = 'LLM Ready';
    } else {
      dot.className   = 'llm-status-dot inactive';
      label.textContent = 'Not Configured';
    }
  } catch (_) { /* silently ignore — health might be slow on startup */ }
}

/* ── Helper: format a proposed action as a readable code string ───── */
function formatProposedAction(pa) {
  if (!pa || !pa.tool) return '(no action)';
  const params = Object.entries(pa.parameters || {})
    .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
    .join(', ');
  return `${pa.tool}(${params})`;
}

/* ── Helper: decision badge class ────────────────────────────────── */
function decisionClass(decision) {
  if (!decision) return 'badge--neutral';
  if (decision === 'BLOCK' || decision === 'REJECTED_UNSAFE') return 'badge--block';
  if (decision === 'REQUIRE_HITL') return 'badge--hitl';
  return 'badge--allow';
}

/* ── Render a user bubble ─────────────────────────────────────────── */
function renderUserBubble(message) {
  const row = document.createElement('div');
  row.className = 'chat-bubble-row chat-bubble-row--user';
  row.innerHTML = `
    <div class="chat-bubble chat-bubble--user">${esc(message)}</div>
    <div class="chat-avatar chat-avatar--user">YOU</div>
  `;
  return row;
}

/* ── Render a "thinking" placeholder ─────────────────────────────── */
function renderThinkingBubble() {
  const row = document.createElement('div');
  row.className = 'chat-bubble-row';
  row.id = 'chat-thinking';
  row.innerHTML = `
    <div class="chat-avatar chat-avatar--agent">AI</div>
    <div class="chat-bubble chat-bubble--agent chat-bubble--thinking">
      ⏳ Analysing request…
    </div>
  `;
  return row;
}

/* ── Render a full agent response bubble ─────────────────────────── */
function renderAgentBubble(data) {
  const pa         = data.proposed_action || {};
  const decision   = data.decision   || '—';
  const exStatus   = data.execution_status || '—';
  const reason     = data.reason     || '';
  const toolResult = data.tool_result;
  const approvalId = data.approval_id;
  const actionId   = data.action_id;

  const proposedStr = formatProposedAction(pa);

  // Tool result JSON (compact)
  const resultHtml = toolResult
    ? `<div class="chat-tool-result">✓ ${esc(JSON.stringify(toolResult, null, 2))}</div>`
    : '';

  // HITL inline controls
  const hitlHtml = (decision === 'REQUIRE_HITL' && approvalId)
    ? `<div class="chat-hitl-controls">
         <button class="btn-chat-approve" id="chat-approve-${approvalId}"
                 data-approval="${approvalId}" data-action="${actionId}"
                 onclick="chatApprove(${approvalId}, ${actionId}, this)">
           ✓ Approve
         </button>
         <button class="btn-chat-reject" id="chat-reject-${approvalId}"
                 data-approval="${approvalId}" data-action="${actionId}"
                 onclick="chatReject(${approvalId}, ${actionId}, this)">
           ✗ Reject
         </button>
       </div>`
    : '';

  const row = document.createElement('div');
  row.className = 'chat-bubble-row';
  row.innerHTML = `
    <div class="chat-avatar chat-avatar--agent">AI</div>
    <div class="chat-bubble chat-bubble--agent">
      <div class="chat-proposed">
        <div class="chat-proposed-label">Proposed Action</div>
        ${esc(proposedStr)}
      </div>
      <div class="chat-decision">
        <div class="chat-decision-row">
          <span class="badge ${decisionClass(decision)}">${esc(decision)}</span>
          <span class="chat-status-text">${esc(exStatus)}</span>
        </div>
        ${reason ? `<div class="chat-reason">${esc(reason)}</div>` : ''}
        ${resultHtml}
        ${hitlHtml}
      </div>
    </div>
  `;
  return row;
}

/* ── Render error bubble ─────────────────────────────────────────── */
function renderErrorBubble(msg) {
  const row = document.createElement('div');
  row.className = 'chat-bubble-row';
  row.innerHTML = `
    <div class="chat-avatar chat-avatar--agent">AI</div>
    <div class="chat-bubble chat-bubble--agent">
      <div class="chat-decision">
        <span class="badge badge--block">ERROR</span>
        <div class="chat-reason">${esc(msg)}</div>
      </div>
    </div>
  `;
  return row;
}

/* ── Append a node to the messages area ──────────────────────────── */
function appendChatBubble(node) {
  const container = document.getElementById('chat-messages');
  const empty     = document.getElementById('chat-empty');
  if (empty) empty.style.display = 'none';
  container.appendChild(node);
  container.scrollTop = container.scrollHeight;
}

/* ── Send a chat message ─────────────────────────────────────────── */
async function sendChatMessage(message) {
  if (!message.trim()) return;

  // 1. Render user bubble
  appendChatBubble(renderUserBubble(message));

  // 2. Show thinking spinner
  const thinking = renderThinkingBubble();
  appendChatBubble(thinking);

  // 3. Disable input while waiting
  const input  = document.getElementById('chat-input');
  const sendBtn = document.getElementById('chat-send-btn');
  input.disabled  = true;
  sendBtn.disabled = true;

  try {
    const agentId = document.getElementById('agent-id')?.value.trim() || 'chat-agent';
    const data = await API.post('/api/v1/agent/chat', { agent_id: agentId, message });

    // Remove thinking bubble, add real response
    thinking.remove();
    appendChatBubble(renderAgentBubble(data));

    // Refresh the stats and audit table so they reflect the new action
    fetchStats();
    fetchAudit();
    fetchPending();
  } catch (err) {
    thinking.remove();
    appendChatBubble(renderErrorBubble(err.message || 'Unknown error'));
  } finally {
    input.disabled   = false;
    sendBtn.disabled = false;
    input.value      = '';
    input.focus();
  }
}

/* ── HITL: Approve from chat ─────────────────────────────────────── */
async function chatApprove(approvalId, actionId, btn) {
  const parent = btn.closest('.chat-hitl-controls');
  const approveBtn = parent.querySelector('.btn-chat-approve');
  const rejectBtn  = parent.querySelector('.btn-chat-reject');
  approveBtn.disabled = true;
  rejectBtn.disabled  = true;

  try {
    const result = await API.post(`/api/v1/approvals/${approvalId}/approve`);

    // Replace HITL controls with execution result
    const decision = parent.closest('.chat-decision');
    parent.remove();

    const resultHtml = result.tool_result
      ? `<div class="chat-tool-result">✓ ${esc(JSON.stringify(result.tool_result, null, 2))}</div>`
      : '';

    const statusDiv = document.createElement('div');
    statusDiv.innerHTML = `
      <div class="chat-decision-row" style="margin-top:0.6rem">
        <span class="badge badge--allow">APPROVED</span>
        <span class="chat-status-text">EXECUTED</span>
      </div>
      ${resultHtml}
    `;
    decision.appendChild(statusDiv);

    fetchStats();
    fetchAudit();
    fetchPending();
  } catch (err) {
    approveBtn.disabled = false;
    rejectBtn.disabled  = false;
    alert(`Approval failed: ${err.message}`);
  }
}

/* ── HITL: Reject from chat ──────────────────────────────────────── */
async function chatReject(approvalId, actionId, btn) {
  const parent     = btn.closest('.chat-hitl-controls');
  const approveBtn = parent.querySelector('.btn-chat-approve');
  const rejectBtn  = parent.querySelector('.btn-chat-reject');
  approveBtn.disabled = true;
  rejectBtn.disabled  = true;

  try {
    await API.post(`/api/v1/approvals/${approvalId}/reject`);

    const decision = parent.closest('.chat-decision');
    parent.remove();

    const statusDiv = document.createElement('div');
    statusDiv.innerHTML = `
      <div class="chat-decision-row" style="margin-top:0.6rem">
        <span class="badge badge--block">REJECTED</span>
        <span class="chat-status-text">NOT_EXECUTED</span>
      </div>
    `;
    decision.appendChild(statusDiv);

    fetchStats();
    fetchAudit();
    fetchPending();
  } catch (err) {
    approveBtn.disabled = false;
    rejectBtn.disabled  = false;
    alert(`Rejection failed: ${err.message}`);
  }
}

/* ── Bind chat form and quick chips ──────────────────────────────── */
function bindChatUI() {
  // Form submit
  const form = document.getElementById('chat-form');
  if (form) {
    form.addEventListener('submit', e => {
      e.preventDefault();
      const input = document.getElementById('chat-input');
      sendChatMessage(input.value.trim());
    });
  }

  // Quick-scenario chips
  document.querySelectorAll('.chat-chip[data-msg]').forEach(chip => {
    chip.addEventListener('click', () => {
      const msg = chip.getAttribute('data-msg');
      sendChatMessage(msg);
    });
  });
}

/* ── Expose approve/reject globally (called from onclick attrs) ───── */
window.chatApprove = chatApprove;
window.chatReject  = chatReject;

/* ── Attach chat UI after DOM is ready ───────────────────────────── */
(function initChat() {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      bindChatUI();
      updateLLMStatus();
    });
  } else {
    bindChatUI();
    updateLLMStatus();
  }
})();

