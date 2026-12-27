from __future__ import annotations

import json

from django.conf import settings
from django.http import HttpResponse


DEMO_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>tomato ops — Dispatch &amp; Order Console</title>
<style>
  :root {
    --bg: #f6f7f9;
    --surface: #ffffff;
    --surface-alt: #f9fafb;
    --border: #e2e5ea;
    --border-strong: #cbd1da;
    --text: #111827;
    --text-2: #4b5563;
    --text-3: #788294;
    --accent: #c8332b;
    --accent-hover: #a82821;
    --ok-bg: #ecfdf5;
    --ok-fg: #047857;
    --ok-bd: #a7f3d0;
    --warn-bg: #fffbeb;
    --warn-fg: #b45309;
    --warn-bd: #fde68a;
    --err-bg: #fef2f2;
    --err-fg: #b91c1c;
    --err-bd: #fecaca;
    --neutral-bg: #f3f4f6;
    --neutral-fg: #374151;
    --neutral-bd: #e5e7eb;
    --font-ui: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
    --font-mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }

  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0;
    font-family: var(--font-ui);
    font-size: 13px;
    line-height: 1.45;
    background: var(--bg);
    color: var(--text);
    -webkit-font-smoothing: antialiased;
  }

  .num { font-variant-numeric: tabular-nums; }
  .mono { font-family: var(--font-mono); font-size: 12px; }

  /* Top navigation bar */
  .topbar {
    height: 48px;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 0 16px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    position: sticky;
    top: 0;
    z-index: 20;
  }
  .topbar-left { display: flex; align-items: center; gap: 14px; }
  .wordmark {
    font-weight: 700;
    font-size: 14px;
    letter-spacing: -0.02em;
    color: var(--text);
  }
  .wordmark span { color: var(--accent); font-weight: 500; }
  .sep { width: 1px; height: 18px; background: var(--border); }
  .meta-inline { font-size: 12px; color: var(--text-3); display: flex; align-items: center; gap: 10px; }
  .topbar-right { display: flex; align-items: center; gap: 6px; }
  .nav-link {
    font-size: 12px;
    color: var(--text-2);
    text-decoration: none;
    padding: 4px 10px;
    border: 1px solid transparent;
    border-radius: 5px;
  }
  .nav-link:hover { background: var(--surface-alt); border-color: var(--border); color: var(--text); }

  /* Shell layout */
  .shell {
    display: grid;
    grid-template-columns: 310px 1fr;
    min-height: calc(100vh - 48px);
  }
  @media (max-width: 980px) {
    .shell { grid-template-columns: 1fr; }
    .sidebar { border-right: none; border-bottom: 1px solid var(--border); }
  }

  /* Left rail */
  .sidebar {
    background: var(--surface);
    border-right: 1px solid var(--border);
    display: flex;
    flex-direction: column;
  }
  .side-section {
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
  }
  .section-title {
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--text-3);
    margin: 0 0 8px;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }

  /* Buttons */
  button {
    font-family: var(--font-ui);
    font-size: 12px;
    font-weight: 500;
    padding: 6px 10px;
    border-radius: 5px;
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--text);
    cursor: pointer;
    line-height: 1.25;
  }
  button:hover:not(:disabled) { background: var(--surface-alt); border-color: #9ca3af; }
  button:disabled { opacity: 0.42; cursor: not-allowed; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.primary:hover:not(:disabled) { background: var(--accent-hover); border-color: var(--accent-hover); }
  button.danger { color: var(--err-fg); border-color: var(--err-bd); background: var(--surface); }
  button.danger:hover:not(:disabled) { background: var(--err-bg); }
  button.sm { padding: 4px 8px; font-size: 11.5px; }

  .action-list { display: flex; flex-direction: column; gap: 5px; }
  .action-row {
    display: grid;
    grid-template-columns: 1fr auto;
    align-items: center;
    gap: 8px;
    padding: 3px 0;
  }
  .action-label { font-size: 12px; color: var(--text-2); }
  .action-label code {
    font-family: var(--font-mono);
    font-size: 10.5px;
    color: var(--text-3);
    display: block;
  }

  /* Order queue list */
  .queue { display: flex; flex-direction: column; max-height: 200px; overflow-y: auto; }
  .queue-empty { font-size: 12px; color: var(--text-3); padding: 6px 0; }
  .queue-item {
    border: 1px solid var(--border);
    border-radius: 5px;
    padding: 8px 10px;
    margin-bottom: 6px;
    cursor: pointer;
    background: var(--surface);
  }
  .queue-item:hover { background: var(--surface-alt); }
  .queue-item.selected { border-color: var(--accent); background: #fff8f7; }
  .q-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 2px; }
  .q-sub { font-size: 11.5px; color: var(--text-3); display: flex; justify-content: space-between; }

  /* Key-value compact */
  .kv-mini { display: grid; grid-template-columns: 78px 1fr; gap: 3px 8px; font-size: 11.5px; }
  .kv-mini dt { color: var(--text-3); }
  .kv-mini dd { margin: 0; color: var(--text); font-family: var(--font-mono); font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* Badges */
  .badge {
    display: inline-flex;
    align-items: center;
    font-family: var(--font-mono);
    font-size: 10.5px;
    font-weight: 600;
    padding: 1px 6px;
    border-radius: 4px;
    border: 1px solid var(--neutral-bd);
    background: var(--neutral-bg);
    color: var(--neutral-fg);
    white-space: nowrap;
  }
  .badge.ok { background: var(--ok-bg); color: var(--ok-fg); border-color: var(--ok-bd); }
  .badge.warn { background: var(--warn-bg); color: var(--warn-fg); border-color: var(--warn-bd); }
  .badge.err { background: var(--err-bg); color: var(--err-fg); border-color: var(--err-bd); }

  /* Toast / command output bar */
  .notice {
    margin: 0;
    padding: 8px 16px;
    border-bottom: 1px solid var(--border);
    background: var(--surface-alt);
    font-size: 12px;
    color: var(--text-2);
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
  }
  .notice.err { background: var(--err-bg); color: var(--err-fg); border-bottom-color: var(--err-bd); }
  .notice.ok { background: var(--ok-bg); color: var(--ok-fg); border-bottom-color: var(--ok-bd); }

  /* Main content workspace */
  .workspace { display: flex; flex-direction: column; min-width: 0; }

  /* Order detail header + stepper */
  .order-header {
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 14px 16px;
  }
  .oh-top {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    flex-wrap: wrap;
    gap: 10px;
    margin-bottom: 12px;
  }
  .oh-title {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    letter-spacing: -0.02em;
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .summary-strip {
    display: flex;
    flex-wrap: wrap;
    gap: 0;
    border: 1px solid var(--border);
    border-radius: 5px;
    background: var(--surface-alt);
    overflow: hidden;
  }
  .summary-cell {
    padding: 7px 14px;
    border-right: 1px solid var(--border);
    min-width: 112px;
  }
  .summary-cell:last-child { border-right: none; }
  .summary-cell .lbl { font-size: 10.5px; color: var(--text-3); text-transform: uppercase; letter-spacing: 0.03em; }
  .summary-cell .val { font-size: 13px; font-weight: 600; color: var(--text); margin-top: 1px; }

  /* Horizontal stepper */
  .stepper {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    margin-top: 14px;
    border-top: 1px solid var(--border);
    padding-top: 12px;
    gap: 8px;
  }
  .step-col { position: relative; padding-left: 16px; }
  .step-dot {
    position: absolute;
    left: 0;
    top: 4px;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #d1d5db;
  }
  .step-col.done .step-dot { background: var(--ok-fg); }
  .step-col.active .step-dot { background: var(--accent); }
  .step-name { font-size: 11.5px; font-weight: 600; color: var(--text-3); }
  .step-col.done .step-name, .step-col.active .step-name { color: var(--text); }
  .step-ts { font-family: var(--font-mono); font-size: 10.5px; color: var(--text-3); margin-top: 1px; }

  /* Map + Telemetry Split */
  .map-band {
    display: grid;
    grid-template-columns: 1.4fr 1fr;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
  }
  @media (max-width: 980px) { .map-band { grid-template-columns: 1fr; } }
  .map-pane {
    position: relative;
    border-right: 1px solid var(--border);
    background: #f2f4f7;
    min-height: 230px;
  }
  .map-pane svg { display: block; width: 100%; height: 230px; }
  .map-legend {
    position: absolute;
    left: 10px;
    bottom: 8px;
    background: rgba(255,255,255,0.94);
    border: 1px solid var(--border);
    border-radius: 4px;
    padding: 4px 8px;
    font-size: 11px;
    color: var(--text-2);
    display: flex;
    gap: 12px;
  }
  .lg-item { display: flex; align-items: center; gap: 5px; }
  .lg-sq { width: 8px; height: 8px; background: #111827; display: inline-block; }
  .lg-circ { width: 8px; height: 8px; border-radius: 50%; border: 2px solid var(--accent); background: #fff; display: inline-block; }
  .lg-rider { width: 8px; height: 8px; border-radius: 50%; background: var(--ok-fg); display: inline-block; }

  .map-aside {
    padding: 12px 14px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 10px;
  }
  .telemetry-table { width: 100%; border-collapse: collapse; font-size: 12px; }
  .telemetry-table th {
    text-align: left;
    font-size: 10.5px;
    font-weight: 600;
    color: var(--text-3);
    text-transform: uppercase;
    padding: 4px 6px;
    border-bottom: 1px solid var(--border);
  }
  .telemetry-table td {
    padding: 5px 6px;
    border-bottom: 1px solid var(--border);
    color: var(--text-2);
  }
  .telemetry-table tr:last-child td { border-bottom: none; }

  /* Tabs */
  .tabs {
    display: flex;
    background: var(--surface);
    border-bottom: 1px solid var(--border);
    padding: 0 16px;
    gap: 18px;
  }
  .tab {
    background: none;
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0;
    padding: 10px 2px;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--text-3);
    cursor: pointer;
  }
  .tab:hover { background: none; color: var(--text); }
  .tab.active { color: var(--text); border-bottom-color: var(--accent); font-weight: 600; }

  .tab-panel { display: none; padding: 14px 16px; background: var(--bg); flex: 1; }
  .tab-panel.active { display: block; }

  /* Support Desk (Tab 1) */
  .support-grid { display: grid; grid-template-columns: 1.25fr 1fr; gap: 12px; align-items: start; }
  @media (max-width: 980px) { .support-grid { grid-template-columns: 1fr; } }
  .panel-box {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 5px;
    overflow: hidden;
  }
  .panel-head {
    padding: 8px 12px;
    background: var(--surface-alt);
    border-bottom: 1px solid var(--border);
    font-size: 11.5px;
    font-weight: 600;
    color: var(--text-2);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  .transcript {
    padding: 12px;
    max-height: 290px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .entry {
    border-left: 2px solid var(--border-strong);
    padding: 2px 0 2px 10px;
  }
  .entry.q { border-left-color: #6b7280; }
  .entry.a { border-left-color: var(--accent); }
  .entry-role { font-size: 10.5px; font-weight: 600; color: var(--text-3); text-transform: uppercase; letter-spacing: 0.03em; margin-bottom: 2px; display: flex; align-items: center; gap: 6px; }
  .entry-body { font-size: 12.5px; color: var(--text); }
  .ask-bar {
    display: flex;
    gap: 6px;
    padding: 10px 12px;
    border-top: 1px solid var(--border);
    background: var(--surface-alt);
  }
  input[type="text"] {
    flex: 1;
    border: 1px solid var(--border-strong);
    border-radius: 5px;
    padding: 6px 9px;
    font-size: 12.5px;
    font-family: var(--font-ui);
    background: var(--surface);
    color: var(--text);
  }
  input[type="text"]:focus { outline: none; border-color: var(--accent); }
  .quick-prompts { display: flex; flex-wrap: wrap; gap: 5px; padding: 8px 12px 0; }
  .json-view {
    margin: 0;
    padding: 10px 12px;
    font-family: var(--font-mono);
    font-size: 11px;
    line-height: 1.5;
    max-height: 350px;
    overflow: auto;
    color: #1f2937;
    background: var(--surface);
    white-space: pre-wrap;
    word-break: break-word;
  }

  /* Data table (Tab 2 & Tab 3) */
  .data-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12px;
    background: var(--surface);
  }
  .data-table th {
    text-align: left;
    font-size: 10.5px;
    font-weight: 600;
    color: var(--text-3);
    text-transform: uppercase;
    letter-spacing: 0.03em;
    padding: 7px 10px;
    border-bottom: 1px solid var(--border);
    background: var(--surface-alt);
  }
  .data-table td {
    padding: 6px 10px;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }
  .data-table tbody tr:hover { background: var(--surface-alt); }
  .data-table tbody tr:last-child td { border-bottom: none; }
</style>
</head>
<body>

<header class="topbar">
  <div class="topbar-left">
    <div class="wordmark">tomato <span>/ ops</span></div>
    <div class="sep"></div>
    <div class="meta-inline">
      <span>Zone: New Delhi (28.6139, 77.2090)</span>
      <span id="sysBadge" class="badge">checking</span>
      <span id="sseBadge" class="badge">sse: idle</span>
    </div>
  </div>
  <div class="topbar-right">
    <a class="nav-link" href="/docs" target="_blank">OpenAPI Docs</a>
    <a class="nav-link" href="/ready" target="_blank">Readiness</a>
    <a class="nav-link" href="/api/schema?format=json" target="_blank">Schema</a>
  </div>
</header>

<div class="shell">
  <!-- Left Rail -->
  <aside class="sidebar">
    <div class="side-section">
      <div class="section-title">
        <span>Test Harness Actors</span>
        <button class="primary sm" onclick="seedActors()">Seed Actors</button>
      </div>
      <dl class="kv-mini">
        <dt>Customer</dt><dd id="actorCustomer">—</dd>
        <dt>Restaurant</dt><dd id="actorRestaurant">—</dd>
        <dt>Riders</dt><dd id="actorRiders">—</dd>
      </dl>
    </div>

    <div class="side-section">
      <div class="section-title">
        <span>Order Actions</span>
        <button class="sm" onclick="resetSession()">Clear</button>
      </div>
      <div class="action-list">
        <div class="action-row">
          <div class="action-label">Create Order <code>POST /api/orders</code></div>
          <button id="btnOrder" class="sm primary" disabled onclick="placeOrder(false)">Place</button>
        </div>
        <div class="action-row">
          <div class="action-label">Replay Idempotency-Key <code>same key check</code></div>
          <button id="btnDup" class="sm" disabled onclick="placeOrder(true)">Replay</button>
        </div>
        <div class="action-row">
          <div class="action-label">Payment Webhook <code>HMAC-SHA256</code></div>
          <button id="btnPay" class="sm" disabled onclick="sendSignedPayment()">Pay</button>
        </div>
        <div class="action-row">
          <div class="action-label">Restaurant Accept <code>requires payment</code></div>
          <button id="btnAccept" class="sm" disabled onclick="setStatus('ACCEPTED','restaurant')">Accept</button>
        </div>
        <div class="action-row">
          <div class="action-label">Mark Ready <code>outbox -&gt; dispatch</code></div>
          <button id="btnReady" class="sm" disabled onclick="setStatus('READY','restaurant')">Ready</button>
        </div>
        <div class="action-row">
          <div class="action-label">Rider Offer Accept <code>atomic lock</code></div>
          <button id="btnOffers" class="sm" disabled onclick="checkAndAcceptOffer()">Claim</button>
        </div>
        <div class="action-row">
          <div class="action-label">GPS Ping (+25% route) <code>POST /location</code></div>
          <button id="btnPing" class="sm" disabled onclick="moveRiderPing()">Ping</button>
        </div>
        <div class="action-row">
          <div class="action-label">Mark Picked Up <code>assigned rider</code></div>
          <button id="btnPickup" class="sm" disabled onclick="setStatus('PICKED_UP','rider')">Pick Up</button>
        </div>
        <div class="action-row">
          <div class="action-label">Mark Delivered <code>frees capacity</code></div>
          <button id="btnDeliver" class="sm" disabled onclick="setStatus('DELIVERED','rider')">Deliver</button>
        </div>
        <div class="action-row">
          <div class="action-label">Cancel Order <code>before pickup</code></div>
          <button id="btnCancel" class="sm danger" disabled onclick="setStatus('CANCELLED','customer')">Cancel</button>
        </div>
      </div>
    </div>

    <div class="side-section" style="flex:1;">
      <div class="section-title">
        <span>Session Orders</span>
        <span id="orderCount" class="num">0</span>
      </div>
      <div class="queue" id="orderQueue">
        <div class="queue-empty">Seed actors and place an order to populate the queue.</div>
      </div>
    </div>
  </aside>

  <!-- Main Workspace -->
  <section class="workspace">
    <div id="noticeBar" class="notice">
      <span id="noticeText">Ready. Click <strong>Seed Actors</strong> in the left rail to initialize a test customer, restaurant, and 2 riders.</span>
      <span id="noticeCode" class="mono"></span>
    </div>

    <!-- Order Header + Horizontal Stepper -->
    <div class="order-header">
      <div class="oh-top">
        <h1 class="oh-title">
          <span id="hdrOrderId" class="mono">No active order</span>
          <span id="hdrStatus" class="badge">IDLE</span>
          <span id="hdrDelay" class="badge">—</span>
        </h1>
        <div class="meta-inline">
          <span class="num" id="hdrVersion">v—</span>
          <span>·</span>
          <span class="num" id="hdrFence">fence —</span>
        </div>
      </div>

      <div class="summary-strip">
        <div class="summary-cell"><div class="lbl">Payment</div><div class="val mono" id="sumPay">—</div></div>
        <div class="summary-cell"><div class="lbl">Total</div><div class="val num" id="sumTotal">—</div></div>
        <div class="summary-cell"><div class="lbl">ETA</div><div class="val num" id="sumEta">—</div></div>
        <div class="summary-cell"><div class="lbl">Assigned Rider</div><div class="val mono" id="sumRider">—</div></div>
        <div class="summary-cell"><div class="lbl">Last GPS</div><div class="val mono" id="sumGps">—</div></div>
      </div>

      <div class="stepper" id="stepper">
        <div class="step-col" data-s="PLACED"><span class="step-dot"></span><div class="step-name">Placed</div><div class="step-ts" data-ts="created_at">—</div></div>
        <div class="step-col" data-s="ACCEPTED"><span class="step-dot"></span><div class="step-name">Accepted</div><div class="step-ts" data-ts="accepted_at">—</div></div>
        <div class="step-col" data-s="READY"><span class="step-dot"></span><div class="step-name">Ready</div><div class="step-ts" data-ts="ready_at">—</div></div>
        <div class="step-col" data-s="PICKED_UP"><span class="step-dot"></span><div class="step-name">Picked Up</div><div class="step-ts" data-ts="picked_up_at">—</div></div>
        <div class="step-col" data-s="DELIVERED"><span class="step-dot"></span><div class="step-name">Delivered</div><div class="step-ts" data-ts="delivered_at">—</div></div>
      </div>
    </div>

    <!-- Coordinate Map + Rider Snapshot -->
    <div class="map-band">
      <div class="map-pane">
        <svg id="routeMap" viewBox="0 0 600 230" preserveAspectRatio="xMidYMid meet" aria-label="Live delivery route map">
          <!-- Light city grid -->
          <defs>
            <pattern id="grid" width="30" height="30" patternUnits="userSpaceOnUse">
              <path d="M 30 0 L 0 0 0 30" fill="none" stroke="#e3e6eb" stroke-width="1"/>
            </pattern>
          </defs>
          <rect width="600" height="230" fill="#f3f5f8"/>
          <rect width="600" height="230" fill="url(#grid)"/>
          <line id="roadA" x1="0" y1="150" x2="600" y2="85" stroke="#ffffff" stroke-width="8"/>
          <line id="roadB" x1="170" y1="0" x2="360" y2="230" stroke="#ffffff" stroke-width="6"/>
          <line id="routeLine" x1="0" y1="0" x2="0" y2="0" stroke="#94a3b8" stroke-width="1.8" stroke-dasharray="5 4" visibility="hidden"/>
          <g id="mapMarkers"></g>
        </svg>
        <div class="map-legend">
          <span class="lg-item"><span class="lg-sq"></span>Restaurant</span>
          <span class="lg-item"><span class="lg-circ"></span>Customer</span>
          <span class="lg-item"><span class="lg-rider"></span>Rider</span>
        </div>
      </div>

      <div class="map-aside">
        <div>
          <div class="section-title" style="margin-bottom:6px;">
            <span>Fleet Snapshot</span>
            <button class="sm" onclick="refreshRiders()">Refresh</button>
          </div>
          <table class="telemetry-table">
            <thead><tr><th>Rider</th><th>Cap</th><th>Pending Offer</th><th>Status</th></tr></thead>
            <tbody id="fleetBody"><tr><td colspan="4" style="color:var(--text-3);">No riders seeded.</td></tr></tbody>
          </table>
        </div>
        <div class="meta-inline" style="justify-content:space-between; border-top:1px solid var(--border); padding-top:8px;">
          <span id="backendInfo" class="mono">db: — · redis: —</span>
          <span id="surgeInfo" class="num">surge: —</span>
        </div>
      </div>
    </div>

    <!-- Bottom Tabbed Inspector -->
    <div class="tabs">
      <button class="tab active" data-tab="support" onclick="switchTab('support')">Support Query (POST /api/support/ask)</button>
      <button class="tab" data-tab="events" onclick="switchTab('events')">SSE Event Stream (<span id="evtCount" class="num">0</span>)</button>
    </div>

    <div id="tab-support" class="tab-panel active">
      <div class="support-grid">
        <div class="panel-box">
          <div class="panel-head">
            <span>Grounded Transcript</span>
            <span id="supportMeta" class="badge">tool-backed</span>
          </div>
          <div class="quick-prompts">
            <button class="sm" onclick="quickAsk('Where is my order?')">Where is my order?</button>
            <button class="sm" onclick="quickAsk('Why is it late?')">Why is it late?</button>
            <button class="sm" onclick="quickAsk('What is my rider status and ETA?')">Rider &amp; ETA</button>
          </div>
          <div class="transcript" id="transcript">
            <div class="entry a">
              <div class="entry-role">System</div>
              <div class="entry-body">Select or place an order, then submit a query. Answers are generated strictly from read-only database &amp; tracking tool calls.</div>
            </div>
          </div>
          <form class="ask-bar" onsubmit="event.preventDefault(); askSupport();">
            <input type="text" id="chatInput" placeholder="Ask about the selected order..." value="Where is my order?" />
            <button id="btnAsk" type="submit" class="primary" disabled>Query</button>
          </form>
        </div>

        <div class="panel-box">
          <div class="panel-head">
            <span>Tool Call Audit Payload</span>
            <span id="toolCount" class="mono">0 calls</span>
          </div>
          <pre class="json-view" id="toolJson">// Tool call arguments &amp; raw DB/tracking results appear here after a support query.</pre>
        </div>
      </div>
    </div>

    <div id="tab-events" class="tab-panel">
      <div class="panel-box">
        <div class="panel-head">
          <span>GET /api/orders/:id/track (text/event-stream)</span>
          <button class="sm" onclick="clearEvents()">Clear</button>
        </div>
        <table class="data-table">
          <thead><tr><th style="width:88px;">Time</th><th style="width:120px;">Event</th><th style="width:105px;">Status</th><th style="width:76px;">ETA</th><th>Payload Summary</th></tr></thead>
          <tbody id="eventBody"><tr><td colspan="5" style="color:var(--text-3);">No SSE frames received yet.</td></tr></tbody>
        </table>
      </div>
    </div>
  </section>
</div>

<script>
const WEBHOOK_SECRET = __WEBHOOK_SECRET__;
const ORDER_FLOW = ["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED"];

const state = {
  customer: null,
  restaurant: null,
  riders: [],
  orders: [],
  order: null,
  activeRider: null,
  idemKey: null,
  sse: null,
  pingStep: 0,
  events: [],
};

function shortId(id) { return id ? (id.length > 16 ? id.slice(0, 14) + ".." : id) : "—"; }
function fmtTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return isNaN(d.getTime()) ? "—" : d.toLocaleTimeString([], { hour12: false, hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
function setNotice(text, kind = "", code = "") {
  const bar = document.getElementById("noticeBar");
  bar.className = "notice" + (kind ? ` ${kind}` : "");
  document.getElementById("noticeText").textContent = text;
  document.getElementById("noticeCode").textContent = code;
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach(b => b.classList.toggle("active", b.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach(p => p.classList.toggle("active", p.id === `tab-${name}`));
}

async function api(path, { method = "GET", token = null, body = null, headers = {} } = {}) {
  const h = { ...headers };
  if (token) h["Authorization"] = `Bearer ${token}`;
  if (body !== null && !h["Content-Type"]) h["Content-Type"] = "application/json";
  const res = await fetch(path, {
    method,
    headers: h,
    body: body === null ? null : (typeof body === "string" ? body : JSON.stringify(body)),
  });
  const data = await res.json().catch(() => ({}));
  return { ok: res.ok, status: res.status, data, headers: res.headers };
}

async function pollReadiness() {
  const r = await api("/ready");
  const sys = document.getElementById("sysBadge");
  if (r.ok) {
    sys.textContent = r.data.status;
    sys.className = "badge ok";
    document.getElementById("backendInfo").textContent = `db: ${r.data.database_engine} · redis: ${r.data.redis === "ok" ? "ok" : "mem"}`;
    document.getElementById("surgeInfo").textContent = `surge: ${r.data.surge_ratio}`;
  } else {
    sys.textContent = "degraded";
    sys.className = "badge err";
  }
}

function badgeClassForStatus(st) {
  if (st === "DELIVERED" || st === "SUCCEEDED" || st === "ON_TIME") return "ok";
  if (st === "CANCELLED" || st === "FAILED" || st === "RIDER_OFFLINE" || st === "NO_RIDER_AVAILABLE") return "err";
  if (st === "READY" || st === "PICKED_UP" || st === "PAYMENT_PENDING" || st === "OFFER_TIMEOUT_CHURN") return "warn";
  return "";
}

function renderMap() {
  const line = document.getElementById("routeLine");
  const g = document.getElementById("mapMarkers");
  g.innerHTML = "";
  const o = state.order;
  if (!o || !o.pickup || !o.delivery) { line.setAttribute("visibility", "hidden"); return; }

  const pts = [o.pickup, o.delivery];
  if (o.rider_location) pts.push(o.rider_location);
  const lats = pts.map(p => p.lat), lngs = pts.map(p => p.lng);
  const minLat = Math.min(...lats), maxLat = Math.max(...lats);
  const minLng = Math.min(...lngs), maxLng = Math.max(...lngs);
  const padLat = Math.max(0.004, (maxLat - minLat) * 0.25);
  const padLng = Math.max(0.005, (maxLng - minLng) * 0.25);

  const proj = (lat, lng) => {
    const x = 48 + ((lng - (minLng - padLng)) / ((maxLng + padLng) - (minLng - padLng))) * 504;
    const y = 26 + (1 - (lat - (minLat - padLat)) / ((maxLat + padLat) - (minLat - padLat))) * 170;
    return [x, y];
  };

  const [px, py] = proj(o.pickup.lat, o.pickup.lng);
  const [dx, dy] = proj(o.delivery.lat, o.delivery.lng);
  line.setAttribute("x1", px); line.setAttribute("y1", py);
  line.setAttribute("x2", dx); line.setAttribute("y2", dy);
  line.setAttribute("visibility", "visible");

  const NS = "http://www.w3.org/2000/svg";
  const addEl = (tag, attrs, text) => {
    const el = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
    if (text) el.textContent = text;
    g.appendChild(el);
  };

  // Restaurant square pin
  addEl("rect", { x: px - 6, y: py - 6, width: 12, height: 12, fill: "#111827", rx: 1 });
  addEl("text", { x: px + 10, y: py + 4, "font-size": 10.5, fill: "#374151", "font-family": "var(--font-mono)" }, "PICKUP");

  // Customer dropoff circle pin
  addEl("circle", { cx: dx, cy: dy, r: 6.5, fill: "#ffffff", stroke: "#c8332b", "stroke-width": 2.5 });
  addEl("text", { x: dx + 11, y: dy + 4, "font-size": 10.5, fill: "#374151", "font-family": "var(--font-mono)" }, "DROPOFF");

  if (o.rider_location) {
    const [rx, ry] = proj(o.rider_location.lat, o.rider_location.lng);
    addEl("circle", { cx: rx, cy: ry, r: 6, fill: "#047857", stroke: "#ffffff", "stroke-width": 2 });
    addEl("text", { x: rx + 10, y: ry - 6, "font-size": 10, fill: "#047857", "font-weight": 600, "font-family": "var(--font-mono)" }, shortId(o.assigned_rider_id));
  }
}

function updateQueue() {
  document.getElementById("orderCount").textContent = String(state.orders.length);
  const q = document.getElementById("orderQueue");
  if (!state.orders.length) {
    q.innerHTML = '<div class="queue-empty">Seed actors and place an order to populate the queue.</div>';
    return;
  }
  q.innerHTML = state.orders.map(o => {
    const sel = state.order && state.order.id === o.id ? " selected" : "";
    return `<div class="queue-item${sel}" onclick="selectOrder('${o.id}')">
      <div class="q-top"><span class="mono">${shortId(o.id)}</span><span class="badge ${badgeClassForStatus(o.status)}">${o.status}</span></div>
      <div class="q-sub"><span class="num">INR ${Number(o.total).toFixed(2)}</span><span class="num">${o.eta_minutes != null ? o.eta_minutes + ' min' : '—'}</span></div>
    </div>`;
  }).join("");
}

function upsertOrder(order) {
  const idx = state.orders.findIndex(x => x.id === order.id);
  if (idx >= 0) state.orders[idx] = { ...state.orders[idx], ...order };
  else state.orders.unshift(order);
  if (state.order && state.order.id === order.id) state.order = state.orders[idx >= 0 ? idx : 0];
}

async function selectOrder(id) {
  const r = await api(`/api/orders/${id}`, { token: state.customer.token });
  if (r.ok) {
    upsertOrder(r.data);
    state.order = r.data;
    state.activeRider = state.riders.find(x => x.id === r.data.assigned_rider_id) || null;
    updateUI();
    connectSSE();
  }
}

function updateUI() {
  document.getElementById("actorCustomer").textContent = state.customer ? state.customer.id : "—";
  document.getElementById("actorRestaurant").textContent = state.restaurant ? state.restaurant.id : "—";
  document.getElementById("actorRiders").textContent = state.riders.length ? `${state.riders.length} online (cap ${state.riders[0].capacity})` : "—";

  const o = state.order;
  const hasActors = !!state.customer;
  document.getElementById("btnOrder").disabled = !hasActors;
  document.getElementById("btnDup").disabled = !o || !state.idemKey;
  document.getElementById("btnPay").disabled = !o || o.payment_status === "SUCCEEDED" || o.status === "CANCELLED";
  document.getElementById("btnAccept").disabled = !o || o.status !== "PLACED";
  document.getElementById("btnReady").disabled = !o || o.status !== "ACCEPTED";
  document.getElementById("btnOffers").disabled = !o || o.status !== "READY" || !!o.assigned_rider_id;
  document.getElementById("btnPing").disabled = !o || !state.activeRider || o.status === "DELIVERED" || o.status === "CANCELLED";
  document.getElementById("btnPickup").disabled = !o || !state.activeRider || o.status !== "READY";
  document.getElementById("btnDeliver").disabled = !o || !state.activeRider || o.status !== "PICKED_UP";
  document.getElementById("btnCancel").disabled = !o || o.status === "PICKED_UP" || o.status === "DELIVERED" || o.status === "CANCELLED";
  document.getElementById("btnAsk").disabled = !o;

  if (!o) {
    document.getElementById("hdrOrderId").textContent = "No active order";
    document.getElementById("hdrStatus").textContent = "IDLE";
    document.getElementById("hdrStatus").className = "badge";
    document.getElementById("hdrDelay").textContent = "—";
    document.getElementById("hdrDelay").className = "badge";
    document.getElementById("hdrVersion").textContent = "v—";
    document.getElementById("hdrFence").textContent = "fence —";
    ["sumPay","sumTotal","sumEta","sumRider","sumGps"].forEach(id => document.getElementById(id).textContent = "—");
    document.querySelectorAll(".step-col").forEach(el => { el.className = "step-col"; el.querySelector(".step-ts").textContent = "—"; });
    renderMap();
    updateQueue();
    return;
  }

  document.getElementById("hdrOrderId").textContent = o.id;
  const stEl = document.getElementById("hdrStatus");
  stEl.textContent = o.status;
  stEl.className = `badge ${badgeClassForStatus(o.status)}`;
  const dEl = document.getElementById("hdrDelay");
  dEl.textContent = o.delay_reason || "ON_TIME";
  dEl.className = `badge ${badgeClassForStatus(o.delay_reason)}`;
  document.getElementById("hdrVersion").textContent = `v${o.version ?? 1}`;
  document.getElementById("hdrFence").textContent = `fence ${o.fencing_token ?? 0}`;

  document.getElementById("sumPay").textContent = o.payment_status || "—";
  document.getElementById("sumTotal").textContent = `INR ${Number(o.total).toFixed(2)}`;
  document.getElementById("sumEta").textContent = o.eta_minutes != null ? `${o.eta_minutes} min (${o.eta_seconds}s)` : "—";
  document.getElementById("sumRider").textContent = o.assigned_rider_id ? shortId(o.assigned_rider_id) : "unassigned";
  document.getElementById("sumGps").textContent = o.rider_location ? `${Number(o.rider_location.lat).toFixed(4)}, ${Number(o.rider_location.lng).toFixed(4)}` : "—";

  const curIdx = ORDER_FLOW.indexOf(o.status);
  const tsMap = o.timestamps || {};
  document.querySelectorAll(".step-col").forEach(el => {
    const sIdx = ORDER_FLOW.indexOf(el.dataset.s);
    el.className = "step-col" + (curIdx >= 0 && sIdx < curIdx ? " done" : sIdx === curIdx ? " active" : "");
    const key = el.querySelector(".step-ts").dataset.ts;
    el.querySelector(".step-ts").textContent = fmtTime(tsMap[key]);
  });

  renderMap();
  updateQueue();
}

async function refreshRiders() {
  const tbody = document.getElementById("fleetBody");
  if (!state.riders.length) {
    tbody.innerHTML = '<tr><td colspan="4" style="color:var(--text-3);">No riders seeded.</td></tr>';
    return;
  }
  const rows = [];
  for (const r of state.riders) {
    const oResp = await api(`/api/riders/${r.id}/offers`, { token: r.token });
    const offers = oResp.data?.offers || [];
    const active = state.activeRider && state.activeRider.id === r.id;
    const offerCell = offers.length ? `<span class="mono">${shortId(offers[0].offer_id)}</span>` : "—";
    const statusCell = active ? '<span class="badge ok">ASSIGNED</span>' : offers.length ? '<span class="badge warn">OFFERED</span>' : '<span class="badge">FREE</span>';
    rows.push(`<tr><td class="mono">${shortId(r.id)}</td><td class="num">${r.capacity}</td><td>${offerCell}</td><td>${statusCell}</td></tr>`);
  }
  tbody.innerHTML = rows.join("");
}

async function seedActors() {
  const r = await api("/api/eval/actors", {
    method: "POST",
    body: { riders: 2, restaurants: 1, customers: 1, near: { lat: 28.6139, lng: 77.2090 }, rider_capacity: 2 },
  });
  if (!r.ok) return setNotice(r.data?.error?.message || "Failed to seed actors", "err", `${r.status}`);
  state.customer = r.data.customers[0];
  state.restaurant = r.data.restaurants[0];
  state.riders = r.data.riders;
  state.orders = [];
  state.order = null;
  state.activeRider = null;
  state.idemKey = null;
  disconnectSSE();
  setNotice("Seeded 1 customer, 1 restaurant, and 2 riders (capacity 2).", "ok", "201 CREATED");
  updateUI();
  refreshRiders();
  pollReadiness();
}

async function placeOrder(replay = false) {
  if (!replay) state.idemKey = `ops-${Date.now()}-${Math.random().toString(16).slice(2, 7)}`;
  const r = await api("/api/orders", {
    method: "POST",
    token: state.customer.token,
    headers: { "Idempotency-Key": state.idemKey },
    body: {
      restaurant_id: state.restaurant.id,
      items: [{ name: "Chicken Biryani", quantity: 1, unit_price: "350.00" }],
      total: 350.0,
      delivery_lat: 28.6280,
      delivery_lng: 77.2240,
    },
  });
  if (!r.ok) return setNotice(r.data?.error?.message || "Order creation failed", "err", `${r.status}`);
  state.order = r.data;
  state.activeRider = null;
  state.pingStep = 0;
  upsertOrder(r.data);
  const replayed = r.headers.get("X-Idempotent-Replay") === "true";
  setNotice(
    replayed ? `Idempotent replay returned existing order ${r.data.id}. No duplicate created.` : `Created order ${r.data.id}. Payment is pending before restaurant accept.`,
    "ok",
    replayed ? "200 REPLAY" : "201 CREATED"
  );
  updateUI();
  if (!replayed) connectSSE();
}

async function signHmacHex(secret, message) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const sig = await crypto.subtle.sign("HMAC", key, enc.encode(message));
  return [...new Uint8Array(sig)].map(b => b.toString(16).padStart(2, "0")).join("");
}

async function sendSignedPayment() {
  const raw = JSON.stringify({
    id: `evt_ops_${state.order.id}_${Date.now()}`,
    type: "payment.succeeded",
    data: { order_id: state.order.id, amount: state.order.total },
  });
  const ts = Math.floor(Date.now() / 1000);
  const v1 = await signHmacHex(WEBHOOK_SECRET, `${ts}.${raw}`);
  const r = await api("/api/payments/webhook", {
    method: "POST",
    body: raw,
    headers: { "Content-Type": "application/json", "X-Signature": `t=${ts},v1=${v1}` },
  });
  if (!r.ok) return setNotice(r.data?.error?.message || "Webhook failed", "err", `${r.status}`);
  const refreshed = await api(`/api/orders/${state.order.id}`, { token: state.customer.token });
  if (refreshed.ok) { upsertOrder(refreshed.data); state.order = refreshed.data; }
  setNotice(`Payment webhook verified (${r.data.outcome}). Restaurant accept is unlocked.`, "ok", "200 HMAC OK");
  updateUI();
}

async function setStatus(targetStatus, actorType) {
  const token = actorType === "restaurant" ? state.restaurant.token : actorType === "rider" ? state.activeRider.token : state.customer.token;
  const r = await api(`/api/orders/${state.order.id}/status`, {
    method: "POST",
    token,
    body: { status: targetStatus, reason: `Ops console (${actorType})` },
  });
  if (!r.ok) return setNotice(r.data?.error?.message || "Transition rejected", "err", `${r.status} ${r.data?.error?.code || ""}`);
  upsertOrder(r.data);
  state.order = r.data;
  setNotice(
    targetStatus === "READY" ? "Order marked READY with transactional outbox row. Dispatch worker is creating offer..." : `Transitioned order to ${r.data.status}.`,
    "ok",
    `200 ${r.data.status}`
  );
  updateUI();
  if (targetStatus === "READY") setTimeout(refreshRiders, 800);
  if (targetStatus === "DELIVERED" || targetStatus === "CANCELLED") refreshRiders();
}

async function checkAndAcceptOffer() {
  for (const r of state.riders) {
    const oResp = await api(`/api/riders/${r.id}/offers`, { token: r.token });
    const match = (oResp.data?.offers || []).find(x => x.order_id === state.order.id);
    if (match) {
      const acc = await api(`/api/riders/${r.id}/offers/${match.offer_id}/accept`, { method: "POST", token: r.token });
      if (!acc.ok) return setNotice(acc.data?.error?.message || "Accept failed", "err", `${acc.status} ${acc.data?.error?.code || ""}`);
      state.activeRider = r;
      upsertOrder(acc.data.order);
      state.order = acc.data.order;
      setNotice(`Rider ${r.id} accepted offer ${match.offer_id}.`, "ok", "200 ACCEPTED");
      updateUI();
      refreshRiders();
      return;
    }
  }
  await refreshRiders();
  setNotice("No pending offer found yet. Wait a moment after READY and retry.", "", "NO OFFER");
}

async function moveRiderPing() {
  if (!state.activeRider || !state.order) return;
  state.pingStep += 1;
  const t = Math.min(1, state.pingStep * 0.25);
  const lat = state.order.pickup.lat + (state.order.delivery.lat - state.order.pickup.lat) * t;
  const lng = state.order.pickup.lng + (state.order.delivery.lng - state.order.pickup.lng) * t;
  const r = await api(`/api/riders/${state.activeRider.id}/location`, {
    method: "POST",
    token: state.activeRider.token,
    body: { lat, lng, ts: Date.now() / 1000 },
  });
  if (!r.ok) return setNotice(r.data?.error?.message || "Location ping failed", "err", `${r.status}`);
  setNotice(`Ingested ping #${state.pingStep} (${lat.toFixed(4)}, ${lng.toFixed(4)}) -> fanned out to ${r.data.notified_orders} SSE subscriber(s).`, "ok", "200 GEO OK");
}

function disconnectSSE() {
  if (state.sse) { state.sse.close(); state.sse = null; }
  const b = document.getElementById("sseBadge");
  b.textContent = "sse: idle"; b.className = "badge";
}

function recordEvent(name, payload) {
  state.events.unshift({
    time: new Date().toLocaleTimeString([], { hour12: false }),
    name,
    status: payload.status || (state.order ? state.order.status : "—"),
    eta: payload.eta_minutes != null ? `${payload.eta_minutes}m` : "—",
    summary: name === "location"
      ? `${Number(payload.lat).toFixed(4)}, ${Number(payload.lng).toFixed(4)} (${shortId(payload.rider_id)})`
      : name === "offer_created" && payload.offer
        ? `offer ${shortId(payload.offer.offer_id)} -> ${shortId(payload.offer.rider_id)}`
        : name === "rider_assigned"
          ? `rider ${shortId(payload.assigned_rider_id)} assigned`
          : `payment=${payload.payment_status || "—"} delay=${payload.delay_reason || "—"}`,
  });
  if (state.events.length > 60) state.events.pop();
  document.getElementById("evtCount").textContent = String(state.events.length);
  document.getElementById("eventBody").innerHTML = state.events.map(ev =>
    `<tr><td class="mono num">${ev.time}</td><td><span class="badge">${ev.name}</span></td><td class="mono">${ev.status}</td><td class="num mono">${ev.eta}</td><td class="mono" style="color:var(--text-2);">${ev.summary}</td></tr>`
  ).join("");
}

function clearEvents() {
  state.events = [];
  document.getElementById("evtCount").textContent = "0";
  document.getElementById("eventBody").innerHTML = '<tr><td colspan="5" style="color:var(--text-3);">Cleared.</td></tr>';
}

function connectSSE() {
  disconnectSSE();
  const es = new EventSource(`/api/orders/${state.order.id}/track?token=${encodeURIComponent(state.customer.token)}`);
  state.sse = es;
  const b = document.getElementById("sseBadge");
  b.textContent = "sse: live"; b.className = "badge ok";

  ["snapshot", "payment", "offer_created", "rider_assigned", "location", "status"].forEach(evtName => {
    es.addEventListener(evtName, ev => {
      const payload = JSON.parse(ev.data);
      recordEvent(evtName, payload);
      if (evtName === "location") {
        state.order = {
          ...state.order,
          eta_seconds: payload.eta_seconds,
          eta_minutes: payload.eta_minutes,
          rider_location: { lat: payload.lat, lng: payload.lng, is_online: payload.is_online },
        };
      } else {
        state.order = { ...state.order, ...payload };
      }
      upsertOrder(state.order);
      updateUI();
      if (evtName === "offer_created") refreshRiders();
      if (payload.status === "DELIVERED" || payload.status === "CANCELLED") {
        b.textContent = `sse: closed (${payload.status})`; b.className = "badge";
        es.close();
      }
    });
  });
  es.onerror = () => {
    b.textContent = es.readyState === EventSource.CLOSED ? "sse: closed" : "sse: reconnecting";
    b.className = es.readyState === EventSource.CLOSED ? "badge" : "badge warn";
  };
}

function quickAsk(q) {
  if (!state.order) return setNotice("Seed actors and place an order first.", "err");
  document.getElementById("chatInput").value = q;
  askSupport();
}

function addEntry(roleLabel, bodyText, isAnswer, meta = null) {
  const t = document.getElementById("transcript");
  const div = document.createElement("div");
  div.className = `entry ${isAnswer ? "a" : "q"}`;
  const badges = meta
    ? ` <span class="badge ${badgeClassForStatus(meta.order_status)}">${meta.order_status}</span> <span class="badge ${badgeClassForStatus(meta.delay_reason)}">${meta.delay_reason}</span> <span class="badge ok">grounded</span>`
    : "";
  div.innerHTML = `<div class="entry-role">${roleLabel}${badges}</div><div class="entry-body"></div>`;
  div.querySelector(".entry-body").textContent = bodyText;
  t.appendChild(div);
  t.scrollTop = t.scrollHeight;
}

async function askSupport() {
  if (!state.order) return;
  const input = document.getElementById("chatInput");
  const q = input.value.trim();
  if (!q) return;
  addEntry("Customer", q, false);
  const r = await api("/api/support/ask", {
    method: "POST",
    token: state.customer.token,
    body: { order_id: state.order.id, question: q },
  });
  if (!r.ok) {
    addEntry("Error", r.data?.error?.message || "Support request failed", true);
    return;
  }
  addEntry(`Support (${r.data.provider})`, r.data.answer, true, r.data);
  document.getElementById("supportMeta").textContent = r.data.delay_reason;
  document.getElementById("supportMeta").className = `badge ${badgeClassForStatus(r.data.delay_reason)}`;
  document.getElementById("toolCount").textContent = `${(r.data.tool_calls || []).length} calls`;
  document.getElementById("toolJson").textContent = JSON.stringify(r.data.tool_calls, null, 2);
}

function resetSession() {
  disconnectSSE();
  state.order = null;
  state.activeRider = null;
  state.idemKey = null;
  state.pingStep = 0;
  clearEvents();
  document.getElementById("toolJson").textContent = "// Tool call arguments & raw DB/tracking results appear here after a support query.";
  document.getElementById("toolCount").textContent = "0 calls";
  setNotice("Cleared active selection.", "");
  updateUI();
}

pollReadiness();
updateUI();
</script>
</body>
</html>
"""


def demo_console_view(request):
    if not getattr(settings, "ENABLE_EVAL_HOOKS", False):
        return HttpResponse(
            "<h1>Demo console disabled</h1><p>Set ENABLE_EVAL_HOOKS=true to enable /demo.</p>",
            status=404,
            content_type="text/html; charset=utf-8",
        )
    html = DEMO_HTML.replace("__WEBHOOK_SECRET__", json.dumps(str(settings.PAYMENT_WEBHOOK_SECRET)))
    return HttpResponse(html, content_type="text/html; charset=utf-8")
