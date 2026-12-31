/**
 * topograph-card
 * ---------------------------------------------------------------------------
 * Renders the topology published by the Topograph integration.
 *
 * M2 ships the `topology` layout: a free, auto-laid-out radial graph with the
 * WAN/router at the centre, edges coloured and styled by link type, node
 * borders coloured by status, and a legend. The `rack` layout arrives in M3.
 *
 * The card subscribes to the `topograph/subscribe` WebSocket command for push
 * updates and falls back to the topology sensor's `tree` attribute when the
 * subscription is unavailable.
 *
 * Build-free on purpose: a single ES module that drops into HA with no
 * toolchain. The renderer is pure (tree + options -> SVG); a later milestone
 * may port it to LitElement + TypeScript without changing that contract.
 */

const CARD_VERSION = "0.7.0";

const DEFAULTS = Object.freeze({
  layout: "topology",
  cable_style: "alternating",
  cable_colors: ["#38d6ff", "#ff6ab0"],
  show_legend: true,
  multiline_labels: true,
  show_virtual: true,
  show_ports: true,
  scale: 0.7,
  tap_action: "more-info",
});

// Status drives the node border (see docs/card.md colour semantics).
const STATUS_COLOR = Object.freeze({
  up: "#2ed573",
  down: "#ff4757",
  warn: "#ffa502",
  stale: "#747d8c",
});
const STATUS_FALLBACK = "#5f6b7a";

// Link type drives edge colour + dash style. `eth` colour alternates so a
// single run stands out; the others are reserved hues.
const LINK_STYLE = Object.freeze({
  fiber: { color: "#ff9f43", width: 4, dash: "" },
  wifi: { color: "#2ed573", width: 2, dash: "6 5" },
  virt: { color: "#a55eea", width: 2, dash: "2 5" },
});

// Palette for cable_style: per-device (stable colour per node id).
const DEVICE_PALETTE = [
  "#38d6ff", "#ff6ab0", "#ffd32a", "#2ed573", "#a55eea",
  "#ff9f43", "#5ac8fa", "#ff7979", "#7bed9f", "#e056fd",
];

function _hash(str) {
  let h = 0;
  for (let i = 0; i < String(str).length; i += 1) {
    h = (h * 31 + String(str).charCodeAt(i)) | 0;
  }
  return Math.abs(h);
}

// ---------------------------------------------------------------------------
// Pure layout: nested tree -> positioned nodes + edges + bounding box.
// ---------------------------------------------------------------------------
const RING = 150; // radial gap between depth levels
const NODE_W = 150;
const NODE_H = 46;

function countLeaves(node, showVirtual) {
  const kids = childrenOf(node, showVirtual);
  if (!kids.length) return 1;
  return kids.reduce((sum, k) => sum + countLeaves(k, showVirtual), 0);
}

function childrenOf(node, showVirtual) {
  const kids = node.children || [];
  if (showVirtual) return kids;
  return kids.filter((k) => k.link_type !== "virt");
}

function computeLayout(tree, opts) {
  const nodes = [];
  const edges = [];
  const totalLeaves = Math.max(1, countLeaves(tree, opts.show_virtual));
  let leafCursor = 0;

  // Post-order: leaves get an angular slot, parents the mean of their children.
  function place(node, depth, parent, childIndex) {
    const kids = childrenOf(node, opts.show_virtual);
    let angle;
    if (!kids.length) {
      angle = ((leafCursor + 0.5) / totalLeaves) * Math.PI * 2;
      leafCursor += 1;
    } else {
      const childAngles = kids.map((k, i) => place(k, depth + 1, node, i));
      angle = childAngles.reduce((a, b) => a + b, 0) / childAngles.length;
    }
    const radius = depth * RING;
    const x = Math.cos(angle) * radius;
    const y = Math.sin(angle) * radius;
    const entry = { id: node.id, node, x, y, depth };
    nodes.push(entry);
    if (parent) edges.push({ parent, child: node, childIndex });
    node.__pos = { x, y };
    return angle;
  }

  place(tree, 0, null, 0);

  const xs = nodes.map((n) => n.x);
  const ys = nodes.map((n) => n.y);
  const pad = NODE_W;
  const bbox = {
    minX: Math.min(...xs) - pad,
    minY: Math.min(...ys) - pad,
    maxX: Math.max(...xs) + pad,
    maxY: Math.max(...ys) + pad,
  };
  return { nodes, edges, bbox };
}

// ---------------------------------------------------------------------------
// Pure render: layout + options -> SVG markup string.
// ---------------------------------------------------------------------------
function edgeStyle(child, childIndex, opts) {
  const preset = LINK_STYLE[child.link_type];
  // Base width/dash come from the link type; colour depends on cable_style.
  const base = preset || { color: "#5f6b7a", width: 2, dash: "" };
  const style = opts.cable_style || DEFAULTS.cable_style;

  if (style === "status") {
    return { ...base, color: STATUS_COLOR[child.status] || STATUS_FALLBACK };
  }
  if (style === "per-device") {
    return { ...base, color: DEVICE_PALETTE[_hash(child.id) % DEVICE_PALETTE.length] };
  }
  // alternating (default): typed links keep their identifying colour; plain
  // Ethernet alternates the two cable colours so one run stands out.
  if (preset) return preset;
  const colors = opts.cable_colors || DEFAULTS.cable_colors;
  return { color: colors[childIndex % colors.length], width: 2, dash: "" };
}

function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])
  );
}

function nodeMarkup(entry, opts) {
  const { node, x, y } = entry;
  const border = STATUS_COLOR[node.status] || STATUS_FALLBACK;
  const faded = node.discovery === "stale" ? ' opacity="0.55"' : "";
  const left = x - NODE_W / 2;
  const top = y - NODE_H / 2;

  const name = esc(node.name || node.id);
  const sub = node.ip ? esc(node.ip) : node.mac ? esc(node.mac) : "";
  const port = node.port ? `·${esc(node.port)}` : "";

  // Big, legible text with a fixed size independent of any render scale.
  const subLine =
    sub && opts.multiline_labels
      ? `<text x="${x}" y="${y + 11}" class="tg-sub" text-anchor="middle">${sub} ${port}</text>`
      : "";
  const nameY = sub && opts.multiline_labels ? y - 3 : y + 4;

  return `
    <g class="tg-node" data-id="${esc(node.id)}"${faded}>
      <rect x="${left}" y="${top}" width="${NODE_W}" height="${NODE_H}" rx="8"
            fill="var(--card-background-color,#1c1f26)" stroke="${border}"
            stroke-width="2"></rect>
      <text x="${x}" y="${nameY}" class="tg-name" text-anchor="middle">${name}</text>
      ${subLine}
    </g>`;
}

function edgeMarkup(edge, opts) {
  const p = edge.parent.__pos;
  const c = edge.child.__pos;
  if (!p || !c) return "";
  const s = edgeStyle(edge.child, edge.childIndex, opts);
  const dash = s.dash ? ` stroke-dasharray="${s.dash}"` : "";
  return `<line x1="${p.x}" y1="${p.y}" x2="${c.x}" y2="${c.y}"
      stroke="${s.color}" stroke-width="${s.width}"${dash}
      stroke-linecap="round"></line>`;
}

function legendMarkup(bbox) {
  const items = [
    ["Ethernet", "#38d6ff", ""],
    ["Fiber", "#ff9f43", ""],
    ["Wi-Fi", "#2ed573", "6 5"],
    ["Virtual", "#a55eea", "2 5"],
  ];
  const statuses = [
    ["Up", STATUS_COLOR.up],
    ["Warn", STATUS_COLOR.warn],
    ["Down", STATUS_COLOR.down],
    ["Stale", STATUS_COLOR.stale],
  ];
  const x = bbox.minX + 16;
  let y = bbox.maxY - 16 - (items.length + statuses.length + 1) * 20;
  const rows = [];
  for (const [label, color, dash] of items) {
    const d = dash ? ` stroke-dasharray="${dash}"` : "";
    rows.push(
      `<line x1="${x}" y1="${y}" x2="${x + 26}" y2="${y}" stroke="${color}" stroke-width="3"${d}></line>
       <text x="${x + 34}" y="${y + 4}" class="tg-legend">${label}</text>`
    );
    y += 20;
  }
  y += 6;
  for (const [label, color] of statuses) {
    rows.push(
      `<rect x="${x}" y="${y - 7}" width="14" height="14" rx="3" fill="none" stroke="${color}" stroke-width="2"></rect>
       <text x="${x + 34}" y="${y + 4}" class="tg-legend">${label}</text>`
    );
    y += 20;
  }
  return `<g class="tg-legendbox">${rows.join("")}</g>`;
}

function renderTopology(tree, opts) {
  const pending = (tree.children || []).filter((node) =>
    node.link_type === "unknown" && !node.children?.length);
  if (pending.length) {
    const keep = new Set(pending);
    const connected = (tree.children || []).filter((node) => !keep.has(node));
    const graph = connected.length ? renderTopology({ ...tree, children: connected }, opts) : "";
    return graph + renderNeighbors(pending);
  }
  if (tree.id === "wan" && !tree.children?.length) {
    return '<div class="tg-empty">Listening for local network announcements…</div>';
  }
  const layout = computeLayout(tree, opts);
  const { bbox } = layout;
  const w = bbox.maxX - bbox.minX;
  const h = bbox.maxY - bbox.minY;
  const edges = layout.edges.map((e) => edgeMarkup(e, opts)).join("");
  const nodes = layout.nodes.map((n) => nodeMarkup(n, opts)).join("");
  const legend = opts.show_legend ? legendMarkup(bbox) : "";
  return `
    <svg viewBox="${bbox.minX} ${bbox.minY} ${w} ${h}"
         preserveAspectRatio="xMidYMid meet" class="tg-svg">
      <g class="tg-edges">${edges}</g>
      <g class="tg-nodes">${nodes}</g>
      ${legend}
    </svg>`;
}

// Draw only known connections. Show LAN sightings without inventing a cable.
function renderNeighbors(devices) {
  const order = ["Router", "Switch", "Access point"];
  const rank = (n) => order.includes(n.role) ? order.indexOf(n.role) : order.length;
  const cards = devices.sort((a, b) => rank(a) - rank(b) ||
    String(a.name).localeCompare(String(b.name))).map((node) => {
    const details = [...new Set([node.vendor, node.model].filter(v => v && v !== node.name))];
    const sources = (node.observed_via || []).join(" · ");
    const state = node.discovery === "stale" ? "Stale" : node.status === "up" ? "Seen" : "Cached";
    return `<div data-id="${esc(node.id)}" class="tg-node tg-neighbor">
      <div class="tg-meta"><span>${esc(node.role || "Device")}</span><span>${state}</span></div>
      <strong>${esc(node.name || node.ip)}</strong>
      <div>${esc(node.ip)}</div><div>${esc(node.mac)}</div>
      <div>${esc(details.join(" · "))}</div>
      <small>${esc(sources)}</small>
    </div>`;
  });
  return `<section class="tg-neighbors"><h3>Local network · ${devices.length} with unknown port</h3>
    <div class="tg-grid">${cards.join("")}</div></section>`;
}

// ---------------------------------------------------------------------------
// Pure layout + render: RACK (19" elevation). M3.
// ---------------------------------------------------------------------------
const U_H = 30; // pixels per rack unit
const RACK_W = 300; // inner 19" mounting width
const RAIL = 16; // rail width on each side
const RACK_TOP = 12;
const MIN_U = 8;
const FLANK_W = 150;
const FLANK_H = 48;
const FLANK_GAP = 12;
const COL_GAP = 70; // gap between a rail and a flank column
const PORT = 15;
const PORT_GAP = 4;

function flatten(tree, showVirtual) {
  const out = [];
  (function walk(node) {
    for (const child of childrenOf(node, showVirtual)) {
      out.push({ node: child, parent: node });
      walk(child);
    }
  })(tree);
  return out; // excludes the root (WAN); DFS order
}

function attach(box, tx, ty) {
  const dx = tx - box.cx;
  const dy = ty - box.cy;
  if (Math.abs(dx) >= Math.abs(dy)) {
    return { x: dx >= 0 ? box.x + box.w : box.x, y: box.cy };
  }
  return { x: box.cx, y: dy >= 0 ? box.y + box.h : box.y };
}

function computeRack(tree, opts) {
  const entries = flatten(tree, opts.show_virtual);
  const rackEntries = entries.filter((e) => Number.isInteger(e.node.rack_unit));
  const flankEntries = entries.filter((e) => !Number.isInteger(e.node.rack_unit));

  const totalU = Math.max(
    MIN_U,
    ...rackEntries.map((e) => e.node.rack_unit + (e.node.size_u || 1) - 1),
    1
  );
  const rackH = totalU * U_H;
  const rack = { x: 0, y: RACK_TOP, w: RACK_W, h: rackH, totalU };

  const pos = {}; // id -> box {x,y,w,h,cx,cy,rack,ports}
  const rackBoxes = [];
  for (const { node } of rackEntries) {
    const su = node.size_u || 1;
    const y = RACK_TOP + (node.rack_unit - 1) * U_H;
    const box = {
      x: 0,
      y,
      w: RACK_W,
      h: su * U_H,
      cx: RACK_W / 2,
      cy: y + (su * U_H) / 2,
      rack: true,
      ports: {},
      node,
    };
    pos[node.id] = box;
    rackBoxes.push(box);
  }

  // Port cells along the bottom of each rack device, one per child with a port.
  for (const box of rackBoxes) {
    const portedKids = childrenOf(box.node, opts.show_virtual).filter((c) => c.port);
    let px = box.x + 8;
    const py = box.y + box.h - PORT - 6;
    box.cells = [];
    for (const kid of portedKids) {
      if (px + PORT > box.x + box.w - 8) break; // one row; overflow clipped (M3)
      const cell = {
        childId: kid.id,
        x: px,
        y: py,
        cx: px + PORT / 2,
        cy: py + PORT / 2,
        status: kid.status,
        poe: kid.poe,
        label: kid.port,
      };
      box.cells.push(cell);
      box.ports[kid.id] = { x: cell.cx, y: cell.cy };
      px += PORT + PORT_GAP;
    }
  }

  // Flank cards: alternate right/left columns, stacked from the rack top.
  let yRight = RACK_TOP;
  let yLeft = RACK_TOP;
  const rightX = RACK_W + RAIL + COL_GAP;
  const leftX = -(RAIL + COL_GAP + FLANK_W);
  const flankBoxes = [];
  flankEntries.forEach((e, i) => {
    const right = i % 2 === 0;
    const x = right ? rightX : leftX;
    const y = right ? yRight : yLeft;
    if (right) yRight += FLANK_H + FLANK_GAP;
    else yLeft += FLANK_H + FLANK_GAP;
    const box = {
      x,
      y,
      w: FLANK_W,
      h: FLANK_H,
      cx: x + FLANK_W / 2,
      cy: y + FLANK_H / 2,
      rack: false,
      side: right ? "right" : "left",
      node: e.node,
    };
    pos[e.node.id] = box;
    flankBoxes.push(box);
  });

  // Cables: child -> parent (skip links to the WAN root). Alternating lanes.
  const cables = [];
  let lane = 0;
  for (const { node, parent } of entries) {
    if (parent.id === tree.id) continue; // uplink to WAN not drawn as a cable
    const childBox = pos[node.id];
    const parentBox = pos[parent.id];
    if (!childBox || !parentBox) continue;
    const target =
      (parentBox.ports && parentBox.ports[node.id]) ||
      attach(parentBox, childBox.cx, childBox.cy);
    const source = attach(childBox, target.x, target.y);
    cables.push({ x1: source.x, y1: source.y, x2: target.x, y2: target.y, node, lane });
    lane += 1;
  }

  const boxes = [rack, ...rackBoxes, ...flankBoxes];
  const xs = boxes.map((b) => b.x).concat(boxes.map((b) => b.x + b.w));
  const ys = boxes.map((b) => b.y).concat(boxes.map((b) => b.y + b.h));
  const pad = 24;
  const bbox = {
    minX: Math.min(...xs) - RAIL - pad,
    minY: Math.min(...ys) - pad,
    maxX: Math.max(...xs) + RAIL + pad,
    maxY: Math.max(...ys) + pad,
  };
  return { rack, rackBoxes, flankBoxes, cables, bbox };
}

function deviceLabel(node, x, y, w, opts) {
  const name = esc(node.name || node.id);
  const sub = node.model
    ? esc(node.model)
    : node.ip
    ? esc(node.ip)
    : node.mac
    ? esc(node.mac)
    : "";
  const cx = x + w / 2;
  if (sub && opts.multiline_labels) {
    return `<text x="${cx}" y="${y - 3}" class="tg-devname" text-anchor="middle">${name}</text>
            <text x="${cx}" y="${y + 12}" class="tg-devsub" text-anchor="middle">${sub}</text>`;
  }
  return `<text x="${cx}" y="${y + 4}" class="tg-devname" text-anchor="middle">${name}</text>`;
}

function rackBoxMarkup(box, opts) {
  const border = STATUS_COLOR[box.node.status] || STATUS_FALLBACK;
  const faded = box.node.discovery === "stale" ? ' opacity="0.55"' : "";
  const cells = (box.cells || [])
    .map((c) => {
      const col = STATUS_COLOR[c.status] || STATUS_FALLBACK;
      const poe = c.poe
        ? `<circle cx="${c.x + PORT - 3}" cy="${c.y + 3}" r="2.5" fill="#ffd32a"></circle>`
        : "";
      return `<rect x="${c.x}" y="${c.y}" width="${PORT}" height="${PORT}" rx="2"
                fill="${col}" fill-opacity="0.25" stroke="${col}" stroke-width="1.5"></rect>${poe}`;
    })
    .join("");
  const ports = opts.show_ports ? cells : "";
  return `<g class="tg-rackdev" data-id="${esc(box.node.id)}"${faded}>
    <rect x="${box.x}" y="${box.y}" width="${box.w}" height="${box.h}" rx="4"
          fill="var(--card-background-color,#1c1f26)" stroke="${border}" stroke-width="2"></rect>
    ${ports}
    ${deviceLabel(box.node, box.x, box.y + box.h / 2 - 6, box.w, opts)}
  </g>`;
}

function flankCardMarkup(box, opts) {
  const border = STATUS_COLOR[box.node.status] || STATUS_FALLBACK;
  const faded = box.node.discovery === "stale" ? ' opacity="0.55"' : "";
  return `<g class="tg-node" data-id="${esc(box.node.id)}"${faded}>
    <rect x="${box.x}" y="${box.y}" width="${box.w}" height="${box.h}" rx="8"
          fill="var(--card-background-color,#1c1f26)" stroke="${border}" stroke-width="2"></rect>
    ${deviceLabel(box.node, box.x, box.y + box.h / 2, box.w, opts)}
  </g>`;
}

function rackFrameMarkup(rack) {
  const rows = [];
  for (let u = 0; u < rack.totalU; u += 1) {
    const y = rack.y + u * U_H;
    rows.push(
      `<line x1="${rack.x}" y1="${y}" x2="${rack.x + rack.w}" y2="${y}"
         stroke="var(--divider-color,#2b2f36)" stroke-width="1"></line>
       <text x="${rack.x - RAIL / 2}" y="${y + U_H / 2 + 4}" class="tg-ulabel"
         text-anchor="middle">${u + 1}</text>`
    );
  }
  return `<g class="tg-rack" data-top="${rack.y}" data-uh="${U_H}"
       data-totalu="${rack.totalU}" data-x="${rack.x}" data-w="${rack.w}">
    <rect x="${rack.x - RAIL}" y="${rack.y}" width="${RAIL}" height="${rack.h}" class="tg-rail"></rect>
    <rect x="${rack.x + rack.w}" y="${rack.y}" width="${RAIL}" height="${rack.h}" class="tg-rail"></rect>
    <rect x="${rack.x}" y="${rack.y}" width="${rack.w}" height="${rack.h}"
          fill="none" stroke="var(--divider-color,#2b2f36)" stroke-width="1"></rect>
    ${rows.join("")}
  </g>`;
}

function cableMarkup(cable, opts) {
  const s = edgeStyle(cable.node, cable.lane, opts);
  const dash = s.dash ? ` stroke-dasharray="${s.dash}"` : "";
  return `<line x1="${cable.x1}" y1="${cable.y1}" x2="${cable.x2}" y2="${cable.y2}"
    stroke="${s.color}" stroke-width="${s.width}"${dash} stroke-linecap="round"></line>`;
}

function renderRack(tree, opts) {
  const L = computeRack(tree, opts);
  const { bbox } = L;
  const w = bbox.maxX - bbox.minX;
  const h = bbox.maxY - bbox.minY;
  const frame = rackFrameMarkup(L.rack);
  const cables = L.cables.map((c) => cableMarkup(c, opts)).join("");
  const rackDevs = L.rackBoxes.map((b) => rackBoxMarkup(b, opts)).join("");
  const flanks = L.flankBoxes.map((b) => flankCardMarkup(b, opts)).join("");
  const legend = opts.show_legend ? legendMarkup(bbox) : "";
  // In edit mode, label the flank area as the holding zone and hint the gesture.
  const hint =
    opts.edit && L.flankBoxes.length
      ? `<text x="${bbox.minX + 12}" y="${bbox.minY + 16}" class="tg-legend">Drag onto the rack to place · drop outside to unplace</text>`
      : "";
  return `
    <svg viewBox="${bbox.minX} ${bbox.minY} ${w} ${h}"
         preserveAspectRatio="xMidYMid meet" class="tg-svg ${opts.edit ? "tg-edit" : ""}">
      ${frame}
      ${hint}
      <g class="tg-cables">${cables}</g>
      <g class="tg-rackdevs">${rackDevs}</g>
      <g class="tg-flanks">${flanks}</g>
      ${legend}
    </svg>`;
}

function renderGraph(tree, opts) {
  return opts.layout === "rack" ? renderRack(tree, opts) : renderTopology(tree, opts);
}

const STYLES = `
  :host { display: block; }
  ha-card { padding: 8px 8px 4px; overflow: hidden; }
  .tg-wrap { width: 100%; }
  .tg-neighbors { padding: 6px; }
  .tg-neighbors h3 { font-size: 15px; font-weight: 500; margin: 4px 0 12px; }
  .tg-grid { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit,minmax(min(175px,100%),1fr)); }
  .tg-neighbor { border: 1px solid var(--divider-color,#80808055); border-radius: 10px;
    padding: 10px 12px; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
  .tg-neighbor strong { display: block; margin: 5px 0; font-size: 15px; }
  .tg-meta { display: flex; justify-content: space-between; color: var(--primary-color,#2699cf); }
  .tg-meta, .tg-neighbor small { font-size: 12px; }
  .tg-neighbor small { color: var(--secondary-text-color,#9aa0a6); }
  .tg-svg { width: 100%; height: auto; display: block; }
  .tg-name { fill: var(--primary-text-color,#e8eaed); font-size: 13px; font-weight: 600; }
  .tg-sub { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-legend { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-devname { fill: var(--primary-text-color,#e8eaed); font-size: 13px; font-weight: 600; }
  .tg-devsub { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-ulabel { fill: var(--secondary-text-color,#9aa0a6); font-size: 9px; }
  .tg-rail { fill: var(--secondary-background-color,#2b2f36); }
  .tg-rackdev { cursor: pointer; }
  .tg-rackdev:hover rect:first-of-type { filter: brightness(1.2); }
  .tg-edit .tg-node, .tg-edit .tg-rackdev { cursor: grab; }
  .tg-edit .tg-node:active, .tg-edit .tg-rackdev:active { cursor: grabbing; }
  .tg-node { cursor: pointer; }
  .tg-node:hover rect { filter: brightness(1.25); }
  .tg-empty { padding: 24px; text-align: center; color: var(--secondary-text-color,#9aa0a6); }
  .tg-head { display:flex; justify-content:space-between; align-items:center;
             padding: 4px 6px; font-size: 13px; color: var(--secondary-text-color,#9aa0a6); }`;

const EDITOR_STYLES = `
  :host { display: block; }
  .row { display: flex; align-items: center; justify-content: space-between;
         padding: 6px 2px; gap: 12px; }
  .row label { color: var(--primary-text-color,#e8eaed); font-size: 14px; }
  select, input[type="text"] { padding: 4px 6px; }
  .hint { color: var(--secondary-text-color,#9aa0a6); font-size: 12px; padding: 4px 2px 10px; }`;

// ---------------------------------------------------------------------------
// Custom element
// ---------------------------------------------------------------------------
class TopographCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._tree = null;
    this._summary = null;
    this._unsub = null;
    this._subscribing = false;
    this._subFailed = false;
    this._built = false;
  }

  static getStubConfig() {
    return { layout: "topology" };
  }

  static getConfigElement() {
    return document.createElement("topograph-card-editor");
  }

  setConfig(config) {
    const layout = config.layout || DEFAULTS.layout;
    if (layout !== "topology" && layout !== "rack") {
      throw new Error(`topograph-card: unknown layout "${layout}"`);
    }
    this._config = { ...DEFAULTS, ...config, layout };
  }

  set hass(hass) {
    this._hass = hass;
    if (!this._unsub && !this._subscribing && !this._subFailed) {
      this._subscribe();
    }
    if (this._subFailed) {
      this._readFromSensor();
    }
    this._render();
  }

  connectedCallback() {
    this._render();
  }

  disconnectedCallback() {
    if (this._unsub) {
      this._unsub();
      this._unsub = null;
    }
  }

  getCardSize() {
    return 8;
  }

  async _subscribe() {
    if (!this._hass || !this._hass.connection) return;
    this._subscribing = true;
    const msg = { type: "topograph/subscribe" };
    if (this._config && this._config.entry_id) msg.entry_id = this._config.entry_id;
    try {
      this._unsub = await this._hass.connection.subscribeMessage((payload) => {
        this._tree = payload.tree;
        this._summary = payload.summary;
        this._render();
      }, msg);
    } catch (err) {
      // No integration loaded, or old backend: fall back to the sensor.
      this._subFailed = true;
      this._readFromSensor();
    } finally {
      this._subscribing = false;
    }
  }

  _resolveSensor() {
    if (this._config && this._config.source) return this._config.source;
    if (!this._hass) return null;
    return Object.keys(this._hass.states).find((eid) => {
      const attrs = this._hass.states[eid].attributes;
      return eid.startsWith("sensor.") && attrs && attrs.tree;
    });
  }

  _readFromSensor() {
    const sensor = this._resolveSensor();
    const state = sensor && this._hass.states[sensor];
    if (state && state.attributes && state.attributes.tree) {
      this._tree = state.attributes.tree;
      this._summary = state.attributes.summary || null;
    }
  }

  _ensureShell() {
    if (this._built) return;
    const card = document.createElement("ha-card");
    const style = document.createElement("style");
    style.textContent = STYLES;
    const head = document.createElement("div");
    head.className = "tg-head";
    const wrap = document.createElement("div");
    wrap.className = "tg-wrap";
    card.appendChild(head);
    card.appendChild(wrap);
    this.shadowRoot.append(style, card);
    this._head = head;
    this._wrap = wrap;
    wrap.addEventListener("click", (ev) => this._onClick(ev));
    wrap.addEventListener("pointerdown", (ev) => this._onPointerDown(ev));
    wrap.addEventListener("pointerup", (ev) => this._onPointerUp(ev));
    this._built = true;
  }

  _onClick(ev) {
    const cfg = this._config || DEFAULTS;
    if (cfg.edit) return; // clicks are drags in edit mode
    if (cfg.tap_action === "none") return;
    const group = ev.target.closest(".tg-node, .tg-rackdev");
    if (!group) return;
    const id = group.getAttribute("data-id");
    this.dispatchEvent(
      new CustomEvent("topograph-node-selected", {
        detail: { id },
        bubbles: true,
        composed: true,
      })
    );
  }

  // --- drag-to-place editor (rack layout) --------------------------------- #
  _onPointerDown(ev) {
    if (!this._config || !this._config.edit) return;
    const group = ev.target.closest(".tg-node, .tg-rackdev");
    if (!group) return;
    this._drag = { id: group.getAttribute("data-id") };
    try {
      this._wrap.setPointerCapture(ev.pointerId);
    } catch (_e) {
      /* capture is best-effort */
    }
  }

  _onPointerUp(ev) {
    if (!this._drag) return;
    const { id } = this._drag;
    this._drag = null;
    const svg = this._wrap.querySelector("svg");
    const rack = this._wrap.querySelector(".tg-rack");
    if (!svg || !rack) return;
    const pt = this._clientToSvg(svg, ev.clientX, ev.clientY);
    const d = rack.dataset;
    const rx = +d.x;
    const rw = +d.w;
    let patch;
    if (pt.x >= rx && pt.x <= rx + rw) {
      let u = Math.floor((pt.y - +d.top) / +d.uh) + 1;
      u = Math.max(1, Math.min(+d.totalu, u));
      patch = { rack_unit: u };
    } else {
      patch = {}; // dropped off the rack -> unplace (back to holding zone)
    }
    this._sendPlacement(id, patch);
  }

  _clientToSvg(svg, cx, cy) {
    const p = svg.createSVGPoint();
    p.x = cx;
    p.y = cy;
    const r = p.matrixTransform(svg.getScreenCTM().inverse());
    return { x: r.x, y: r.y };
  }

  _sendPlacement(nodeId, patch) {
    if (!this._hass || !this._hass.connection) return;
    const msg = { type: "topograph/set_placement", node_id: nodeId, ...patch };
    if (this._config && this._config.entry_id) msg.entry_id = this._config.entry_id;
    this._hass.connection
      .sendMessagePromise(msg)
      .catch((err) => console.warn("topograph-card: placement failed", err));
  }

  _render() {
    this._ensureShell();
    if (!this._tree) {
      this._wrap.innerHTML = `<div class="tg-empty">Waiting for topology…</div>`;
      this._head.textContent = "";
      return;
    }
    if (this._summary) {
      const s = this._summary;
      this._head.textContent =
        `${s.device_count ?? 0} devices · ${s.online ?? 0} up` +
        (s.stale ? ` · ${s.stale} stale` : "");
    }
    const cfg = this._config || DEFAULTS;
    this._wrap.innerHTML = renderGraph(this._tree, cfg);
    // `scale` shrinks the rack elevation on the dashboard (rack layout only);
    // the SVG viewBox keeps proportions and label legibility intact.
    const scale = cfg.scale ?? DEFAULTS.scale;
    this._wrap.style.maxWidth =
      cfg.layout === "rack" && scale && scale < 1 ? `${Math.round(scale * 100)}%` : "";
  }
}

// ---------------------------------------------------------------------------
// Visual config editor (layout + options + edit toggle).
// ---------------------------------------------------------------------------
const BOOL_OPTS = [
  ["edit", "Edit mode (drag devices onto the rack)"],
  ["show_legend", "Show legend"],
  ["show_ports", "Show port grid (rack)"],
  ["show_virtual", "Show virtual (VM/container) children"],
  ["multiline_labels", "Multi-line labels"],
];

class TopographCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
  }

  setConfig(config) {
    this._config = { ...config };
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
  }

  _emit(patch) {
    this._config = { ...this._config, ...patch };
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this._config },
        bubbles: true,
        composed: true,
      })
    );
  }

  _render() {
    const c = { ...DEFAULTS, ...this._config };
    const bools = BOOL_OPTS.map(
      ([key, label]) => `
      <div class="row">
        <label>${label}</label>
        <input type="checkbox" data-key="${key}" ${c[key] ? "checked" : ""} />
      </div>`
    ).join("");
    this.shadowRoot.innerHTML = `
      <style>${EDITOR_STYLES}</style>
      <div class="row">
        <label>Layout</label>
        <select data-key="layout">
          <option value="rack" ${c.layout === "rack" ? "selected" : ""}>Rack</option>
          <option value="topology" ${c.layout === "topology" ? "selected" : ""}>Topology</option>
        </select>
      </div>
      <div class="row">
        <label>Cable style</label>
        <select data-key="cable_style">
          ${["alternating", "per-device", "status"]
            .map((v) => `<option value="${v}" ${c.cable_style === v ? "selected" : ""}>${v}</option>`)
            .join("")}
        </select>
      </div>
      ${bools}
      <div class="hint">Drag-to-place works in the rack layout with Edit mode on. Placements are saved to the integration and survive restarts.</div>`;

    this.shadowRoot.querySelectorAll("select[data-key]").forEach((el) => {
      el.addEventListener("change", () => this._emit({ [el.dataset.key]: el.value }));
    });
    this.shadowRoot.querySelectorAll('input[type="checkbox"][data-key]').forEach((el) => {
      el.addEventListener("change", () => this._emit({ [el.dataset.key]: el.checked }));
    });
  }
}

if (!customElements.get("topograph-card")) {
  customElements.define("topograph-card", TopographCard);
}
if (!customElements.get("topograph-card-editor")) {
  customElements.define("topograph-card-editor", TopographCardEditor);
}

// Register with the Lovelace card picker.
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "topograph-card")) {
  window.customCards.push({
    type: "topograph-card",
    name: "Topograph",
    description: "Self-discovering network topology — rack elevation or free graph.",
    preview: false,
    documentationURL: "https://github.com/lilfire/Topograph",
  });
}

console.info(`%c TOPOGRAPH-CARD %c ${CARD_VERSION} `,
  "color:#1c1f26;background:#38d6ff;font-weight:700;border-radius:3px 0 0 3px;padding:2px 6px",
  "color:#38d6ff;background:#1c1f26;border-radius:0 3px 3px 0;padding:2px 6px");
