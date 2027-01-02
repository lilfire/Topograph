/**
 * topograph-card
 * ---------------------------------------------------------------------------
 * Renders the topology published by the Topograph integration.
 *
 * The card subscribes to the `topograph/subscribe` WebSocket command for push
 * updates and falls back to the topology sensor's `tree` attribute when the
 * subscription is unavailable.
 *
 * Build-free on purpose: a single ES module that drops into HA with no
 * toolchain. The renderer is pure (tree + options -> SVG); a later milestone
 * may port it to LitElement + TypeScript without changing that contract.
 */

const CARD_VERSION = "0.8.61";

const DEFAULTS = Object.freeze({
  layout: "topology",
  cable_style: "alternating",
  cable_colors: ["#38d6ff", "#ff6ab0"],
  show_legend: true,
  multiline_labels: true,
  show_virtual: false,
  show_docker: false,
  show_unconfirmed: false,
  show_ports: true,
  rack_units: 8,
  auto_rack: true,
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
const LAST_PORT_STYLE = { color: STATUS_COLOR.stale, width: 2, dash: "3 5" };
const INFERRED_STYLE = { color: "#90b6ca", width: 2, dash: "3 4" };

// Link type drives edge colour + dash style. `eth` colour alternates so a
// single run stands out; the others are reserved hues.
const LINK_STYLE = Object.freeze({
  fiber: { color: "#ff9f43", width: 4, dash: "" },
  dac: { color: "#36cec4", width: 3, dash: "10 3" },
  unspecified: { color: "#a4adb8", width: 2, dash: "" },
  wifi: { color: "#2ed573", width: 2, dash: "6 5" },
  virt: { color: "#a55eea", width: 2, dash: "2 5" },
});

// Palette for cable_style: per-device (stable colour per node id).
const DEVICE_PALETTE = [
  "#38d6ff",
  "#ff6ab0",
  "#ffd32a",
  "#2ed573",
  "#a55eea",
  "#ff9f43",
  "#5ac8fa",
  "#ff7979",
  "#7bed9f",
  "#e056fd",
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
  return kids.filter((k) => k.link_type !== "virt" || k.guestKind === "docker");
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
function ethernetColors(opts) {
  return Array.isArray(opts.cable_colors) && opts.cable_colors.length ? opts.cable_colors : DEFAULTS.cable_colors;
}

function cableMedium(node) {
  if (!["eth","fiber"].includes(node.link_type)) return null;
  return node.medium_override || (node.link_type === "fiber" ? "fiber" : node.medium) || null;
}

function mediumLabel(value,nb) {
  return ({copper:nb ? "Kobber" : "Copper",fiber:"Fiber",dac:"DAC",
    unknown:nb ? "Ukjent kabeltype" : "Unknown medium"})[value];
}

function edgeStyle(child, childIndex, opts) {
  if (child.discovery === "stale" && child.status === "warn")
    return { color: STATUS_COLOR.warn, width: 2, dash: "3 5" };
  if (child.discovery === "stale" && child.last_seen)
    return LAST_PORT_STYLE;
  if (child.link_type === "unknown" && child.discovery === "inferred")
    return INFERRED_STYLE;
  const medium = cableMedium(child);
  const preset = medium === "unknown" ? LINK_STYLE.unspecified : LINK_STYLE[medium || child.link_type];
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
  const colors = ethernetColors(opts);
  return { color: colors[childIndex % colors.length], width: 2, dash: "" };
}

function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

// WAN terminates a cable. Only synthetic internet markers use this shape.
function isWanEnd(node) {
  return node.portMarker && node.device_type === "cloud";
}

function wanEndpoint(node, opts, x, y, right, width) {
  const sign = right ? 1 : -1;
  const port = /^\d+$/.test(node.port) ? "Port " + node.port : node.port;
  const details = [port, node.speed].filter(Boolean).join(" · ");
  const title = [node.name, node.model, details].filter(Boolean).join(" · ");
  const action = opts.editCables ? portAction(node.parent, node.port, title) : ` role="img" aria-label="${esc(title)}"`;
  const status = STATUS_COLOR[node.status] || STATUS_FALLBACK;
  const down = node.status === "down";
  const ink = down ? "#9aa9b8" : "#53d9ff";
  const lines = opts.multiline_labels && details;
  const textWidth = width - 62;
  return `<g class="tg-wan-end" data-endpoint="${esc(node.id)}" transform="translate(${x} ${y})"${action}>
    <title>${esc(title)}</title>
    <path d="M${right ? -26 : 26-width} -21h${width}v42h-${width}z" fill="transparent"/>
    <path class="tg-cloud" d="M-14 14a12 12 0 0 1-1-24A16 16 0 0 1 15-7a10.5 10.5 0 0 1 0 21Z"
      stroke="${ink}" stroke-width="2" fill="${down ? "#242c36" : "#12374b"}" stroke-linejoin="round"/>
    <g fill="none" stroke="${ink}" stroke-width="1.4">
      <circle r="9" cy="-1"/><ellipse rx="4" ry="9" cy="-1"/><path d="M-9-1H9"/>
    </g>
    <circle cx="${sign*17}" cy="12" r="5.5" fill="${status}" stroke="#151c24" stroke-width="2"/>
    ${down ? `<path d="M${sign*17-2.5} 12h5" stroke="#fff" stroke-width="1.7"/>` : ""}
    <svg x="${right ? 36 : -36-textWidth}" y="-20" width="${textWidth}" height="40" overflow="hidden">
    <g transform="translate(${right ? 0 : textWidth} 20)" text-anchor="${right ? "start" : "end"}" font-family="Arial,sans-serif">
      <text y="${lines ? -3 : 5}" font-size="15" font-weight="700" fill="var(--primary-text-color,#eff7ff)">${clipped(node.name,Math.floor(textWidth/9))}</text>
      ${lines ? `<text y="13" font-size="12" fill="var(--secondary-text-color,#b1c6d9)">${clipped(details,Math.floor(textWidth/7))}</text>` : ""}
    </g></svg>
  </g>`;
}

function nodeMarkup(entry, opts) {
  const { node, x, y } = entry;
  if (isWanEnd(node)) return wanEndpoint(node,opts,x,y,x>=0,NODE_W);
  const border = STATUS_COLOR[node.status] || STATUS_FALLBACK;
  const faded = node.discovery === "stale" ? ' opacity="0.55"' : "";
  const left = x - NODE_W / 2;
  const top = y - NODE_H / 2;

  const fitProduct = node.hostname && !node.entityName;
  const name = clipped(node.entityName || node.name || node.id, fitProduct ? 22 : 15);
  const sub = addressLabel(node, opts.nb) || node.mac || "";
  const caption = [sub, node.port].filter(Boolean).join(" · ");

  // Big, legible text with a fixed size independent of any render scale.
  const subLine =
    sub && opts.multiline_labels
      ? `<text x="${left + 34}" y="${y + 11}" class="tg-sub">${clipped(caption,19)}</text>`
      : "";
  const nameY = sub && opts.multiline_labels ? y - 3 : y + 4;

  return `
    <g class="tg-node" data-id="${esc(node.id)}"${faded}${linkAction(node,opts)}>
      ${deviceTitle(node, opts)}
      <rect x="${left}" y="${top}" width="${NODE_W}" height="${NODE_H}" rx="8"
            fill="var(--card-background-color,#1c1f26)" stroke="${border}"
            stroke-width="2"></rect>
      ${rackIcon(node,left+5,y-12)}
      <text x="${left + 34}" y="${nameY}" class="tg-name"${fitProduct ? ' textLength="109" lengthAdjust="spacingAndGlyphs"' : ""}>${name}</text>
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
    ["DAC", LINK_STYLE.dac.color, LINK_STYLE.dac.dash],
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
       <text x="${x + 34}" y="${y + 4}" class="tg-legend">${label}</text>`,
    );
    y += 20;
  }
  y += 6;
  for (const [label, color] of statuses) {
    rows.push(
      `<rect x="${x}" y="${y - 7}" width="14" height="14" rx="3" fill="none" stroke="${color}" stroke-width="2"></rect>
       <text x="${x + 34}" y="${y + 4}" class="tg-legend">${label}</text>`,
    );
    y += 20;
  }
  return `<g class="tg-legendbox">${rows.join("")}</g>`;
}

function renderTopology(tree, opts) {
  const pending = (tree.children || []).filter(
    (node) => node.link_type === "unknown" && !node.children?.length,
  );
  if (pending.length) {
    const keep = new Set(pending);
    const connected = (tree.children || []).filter((node) => !keep.has(node));
    const graph = connected.length ? renderTopology({ ...tree, children: connected }, opts) : "";
    return graph + renderNeighbors(pending, opts, !connected.length);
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
function renderNeighbors(devices, opts, standalone = false) {
  if (!devices.length) return "";
  const t = (nb, en) => opts.nb ? nb : en;
  const order = ["Router", "Switch", "Access point"];
  const rank = (n) => (order.includes(n.role) ? order.indexOf(n.role) : order.length);
  const cards = [...devices]
    .sort((a, b) => Number(b.status === "up") - Number(a.status === "up") ||
      rank(a) - rank(b) || String(a.name).localeCompare(String(b.name)))
    .map((node) => {
      const details = [...new Set([node.vendor, node.model].filter((v) => v && v !== node.name))];
      const sources = (node.observed_via || []).map(v => v === "Router ARP" ?
        t("ARP fra ruter", "Router ARP") : v === "Lease" ? t("Adressetabell", "Address table") : v).join(" · ");
      const state = node.discovery === "stale" ? t("Tidligere sett", "Previously seen") :
        node.status === "up" ? t("Annonsert", "Announced") :
        node.status === "down" ? t("Frakoblet", "Offline") : t("Ubekreftet", "Unconfirmed");
      return `<div data-id="${esc(node.id)}" class="tg-node tg-neighbor"${linkAction(node,opts)}>
      <div class="tg-meta"><span>${esc(node.role || t("Enhet", "Device"))}</span><span>${state}</span></div>
      <strong><svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true">${rackIcon(node,0,0,null,opts)}</svg>${esc(node.entityName || node.name || node.ip || node.mac)}</strong>
      <div>${esc(node.name === node.ip ? "" : node.ip)}</div><div>${esc(node.mac)}</div>
      <div>${esc(details.join(" · "))}</div>
      <small>${esc(sources)}</small>
    </div>`;
    });
  return `<details class="tg-neighbors" ${(opts.neighborsOpen ?? standalone) ? "open" : ""}>
    <summary>${t("Uten kjent tilkobling", "Connection unknown")} · ${devices.length}</summary>
    <div class="tg-hint">${t("Ingen port eller Wi-Fi-tilkobling er bekreftet. En lagret adresse sier ikke om enheten er på.",
      "No port or Wi-Fi association has been confirmed. A cached address does not establish whether a device is online.")}</div>
    <div class="tg-grid">${cards.join("")}</div></details>`;
}

// ---------------------------------------------------------------------------
// Rack coordinates use one pitch per U. Labels and port sockets have separate space.
const U_H = 82,
  RACK_W = 900,
  RAIL = 32,
  FLANK_W = 204,
  FLANK_H = 56;

function flatten(tree, showVirtual) {
  const entries = [];
  function visit(parent) {
    for (const node of childrenOf(parent, showVirtual)) {
      entries.push({ node, parent });
      visit(node);
    }
  }
  visit(tree);
  return entries;
}

function portIndex(label) {
  const match = String(label || "").match(/(\d+)$/);
  return match && Number(match[1]) <= 96 ? Number(match[1]) : 0;
}

function unnumberedLink(parent, node) {
  return parent.role === "Switch" && node.link_type === "unknown" &&
    ["inferred", "stale"].includes(node.discovery) && !node.port;
}

function needsPortAccess(node) {
  return node.role === "Switch" && node.access_driver === "snmp" &&
    node.children?.some(child => unnumberedLink(node, child));
}

function portGrid(box, entries) {
  const n = box.node;
  const connections = entries
    .filter((e) => e.parent === n && e.node.port && !["wifi", "virt", "unknown"].includes(e.node.link_type))
    .map(({ node }) => ({ node, label: node.port }));
  if (n.peer_port) connections.push({ node: n, label: n.peer_port });
  for (const [label,info] of Object.entries(n.ports || {})) {
    if (!info.logical && !connections.some(c=>c.label===label)) connections.push({label});
  }
  for (const c of connections) c.slot = n.ports?.[c.label]?.slot || c.label;
  // A saved port count from a former switch must not cover the server front.
  // Keep any actual connections and managed port grids.
  box.requiresGrid = !!connections.length || ["Switch","Router","Access point"].includes(n.role);
  if (n.device_type === "server" && !box.requiresGrid) {
    box.cells = [];
    return;
  }
  const model = n.model || "";
  const hp48 = /\b1810-48G\b/i.test(model);
  const copper = connections.filter((c) => !/sfp/i.test(c.slot) && (!hp48 || portIndex(c.slot) <= 48));
  const spec = model.match(/(?:CRS\d+-|CSS\d+-|[- ])(8|16|24|48)(?:[GP-]|$)/i);
  const count = Math.min(96, Math.max(n.port_count || (spec ? +spec[1] : 0),
    ...copper.map((c) => portIndex(c.slot))));
  // Some chassis expose a separate management jack after the paired banks.
  const management = spec && count === +spec[1] + 1;
  const bank = count - (management ? 1 : 0);
  const slots = Array.from({ length: bank }, (_, i) => ({ label: String(i + 1), links: [] }));
  const optics = new Map();
  const addOptic = (key, label) => {
    if (!optics.has(key)) optics.set(key, { key, label, links: [] });
    return optics.get(key);
  };
  const sfp = Number(model.match(/[-+](\d+)S\+/i)?.[1] || 0);
  const qsfp = Number(model.match(/(\d+)Q\+/i)?.[1] || 0);
  for (let i = 1; i <= Math.min(sfp, 32); i++) addOptic("+" + i, "SFP+" + i);
  for (let i = 1; i <= Math.min(qsfp, 16); i++) addOptic("Q" + i, "QSFP+" + i);
  if (/^RB3011/i.test(model)) addOptic("+1", "SFP");
  if (hp48) for (let i = 49; i <= 52; i++) addOptic(String(i), "SFP " + i);
  if (management) addOptic("M", "ether" + count);
  for (const c of connections) {
    const optic = String(c.slot).match(/(q?sfp)(?:-sfp)?(?:plus|\+)?[- ]?(\d+)/i);
    const number = portIndex(c.slot);
    let slot;
    if (hp48 && number >= 49 && number <= 52) slot = optics.get(String(number));
    else if (hp48 && optic && number >= 1 && number <= 4) slot = optics.get(String(48 + number));
    else if (optic) slot = addOptic((/^q/i.test(optic[1]) ? "Q" : "+") + Number(optic[2]), c.label);
    else if (management && number === count) slot = optics.get("M");
    else slot = slots[number - 1] || addOptic(c.label, c.label);
    // Stack members may have the same trailing port number (e.g. Gi1/0/1
    // and Gi2/0/1). Never route the second cable to the first jack.
    if (slot.assigned && slot.label !== c.label) slot = addOptic(c.label, c.label);
    slot.assigned = true;
    if (c.node) slot.links.push(c.node);
    slot.label = c.label;
  }
  const rows = bank > 16 ? 2 : 1;
  const extra = [...optics.values()].sort((a, b) =>
    Number(a.key === "M") - Number(b.key === "M") || a.key.localeCompare(b.key, "en", {numeric:true}));
  const columns = Math.ceil(bank / rows);
  const pitch = Math.min(26, 680 / Math.max(1, columns + Math.ceil(extra.length / rows)));
  box.cells = [...slots, ...extra].map((slot, i) => {
    const special = i >= bank;
    const col = special ? columns + Math.floor((i - bank) / rows) : Math.floor(i / rows);
    const bottom = rows === 2 && (special ? i - bank : i) % 2 === 1;
    const x = box.x + 178 + col * pitch + (special ? 16 : 0);
    const y = box.cy + (rows === 1 ? 1 : bottom ? 11 : -11);
    const cell = {
      ...slot, x, y, bottom, single: rows === 1,
      side: special || col >= columns / 2 ? 1 : 0,
      width: Math.min(18, pitch - 2),
      short: slot.key === "+1" && /^RB3011/i.test(model) ? "SFP" :
        slot.key?.slice(-4) || i + 1,
    };
    for (const child of slot.links) box.ports[child.id] = cell;
    return cell;
  });
  // Reachable behind the chassis, with no evidence for a numbered socket.
  if (n.role === "Switch") {
    const links = entries.filter(e => e.parent === n && unnumberedLink(n, e.node)).map(e => e.node);
    if (links.length) {
      box.downstream = { links, inferred: true, side: 1 };
      for (const child of links) box.ports[child.id] = box.downstream;
    }
  }
}

function rackUnits(value) {
  const n = Math.floor(Number(value ?? DEFAULTS.rack_units));
  return Number.isFinite(n) ? Math.max(1, Math.min(60, n)) : DEFAULTS.rack_units;
}

function hiddenReservations(tree, visible, reservations, nb) {
  const shown = new Set(flatten(visible, true).map(e => e.node.id));
  const nodes = new Map(flatten(tree, true).map(e => [e.node.id, e.node]));
  return Object.entries(reservations || {}).filter(([id]) => !shown.has(id)).map(([id, slot]) => {
    const node = nodes.get(id);
    const label = node?.name || node?.ip || (/^ip_\d+_\d+_\d+_\d+$/.test(id)
      ? id.slice(3).replaceAll("_", ".") : id);
    const reason = !node ? (nb ? "Tidligere plassering" : "Previous placement") :
      vmMatch(node) ? (nb ? "Skjult VM" : "Hidden VM") :
      dockerMatch(node) ? (nb ? "Skjult Docker-container" : "Hidden Docker container") :
      (nb ? "Skjult enhet" : "Hidden device");
    const range = "U" + slot.unit + (slot.height > 1 ? "–U" + (slot.unit + slot.height - 1) : "");
    return { id, slot, label: [range, reason, label].join(" · ") };
  });
}

// Keep siblings close and reserve extra space only between different parents.
// Split the padding evenly so an isolated list stays centred on its source.
const SOURCE_GAP = 18;

// An already packed block can touch an earlier block, so check backwards.
function sideBlocks(bySource, rackHeight) {
  const blocks = [];
  const sources = [...bySource.keys()].filter(Boolean).sort((a,b) => a.cy - b.cy);
  for (const source of sources) {
    const section = bySource.get(source);
    let block = {sections:[section], height:section.height + SOURCE_GAP, center:source.cy};
    while (blocks.length) {
      const prev = blocks.at(-1);
      if (prev.center + prev.height / 2 <= block.center - block.height / 2) break;
      blocks.pop();
      const total = prev.height + block.height;
      block = {
        sections: prev.sections.concat(block.sections),
        height: total,
        center: (prev.center * prev.height + block.center * block.height) / total,
      };
    }
    blocks.push(block);
  }
  // Unattached items must not push connected clients away from their source.
  const loose = bySource.get(undefined);
  if (loose) {
    const last = blocks.at(-1);
    const height = loose.height + SOURCE_GAP;
    const center = last ? last.center + (last.height + height) / 2 : rackHeight / 2;
    blocks.push({sections:[loose], height, center});
  }
  return blocks;
}

function computeRack(tree, opts) {
  const unlocated = [];
  const entries = flatten(tree, opts.show_virtual).filter(({node, parent}) => {
    if (parent !== tree || node.link_type !== "unknown" || node.children?.length ||
        node.rack_unit || node.manual_link) return true;
    unlocated.push(node);
    return false;
  });
  const rackBoxes = [],
    flankBoxes = [],
    cables = [];
  const pos = new Map(),
    occupied = new Set(),
    conflicts = new Set(),
    overflow = new Set();
  const rack = { x: 0, y: 0, w: RACK_W, totalU: rackUnits(opts.rack_units) };
  const fits = (u, size) => u >= 1 && u + size - 1 <= rack.totalU;
  const free = (u, size) => !Array.from({length:size}, (_,i) => u+i).some(j => occupied.has(j));
  const placed = entries
    .filter((e) => Number.isInteger(e.node.rack_unit))
    .sort((a, b) => a.node.rack_unit - b.node.rack_unit || a.node.id.localeCompare(b.node.id));
  function place(node, u, size, suggested) {
    for (let j = u; j < u + size; j++) occupied.add(j);
    const y = (u - 1) * U_H;
    const box = {
      node,
      rack: true,
      suggested,
      x: 0,
      y,
      w: RACK_W,
      h: size * U_H,
      cy: y + (size * U_H) / 2,
      ports: Object.create(null),
    };
    portGrid(box, entries);
    pos.set(node.id, box);
    rackBoxes.push(box);
  }
  for (const { node } of placed) {
    const u = node.rack_unit, size = Math.max(1, node.size_u || 1);
    if (!fits(u, size)) overflow.add(node.id);
    else if (!free(u, size)) conflicts.add(node.id);
    else place(node, u, size, false);
  }
  // A suggested row is only a preview. Never persist a guessed physical position.
  if (opts.auto_rack) {
    for (const {slot} of opts.reserved || []) {
      for (let j = 0; j < slot.height; j++) occupied.add(slot.unit + j);
    }
    const rank = (n) =>
      n.role === "Access point" ? 3 :
      n.role === "Switch" && n.port && (n.access_driver === "snmp" || n.model === "HP 1810-48G") ? 1.5 :
      n.role === "Switch" || n.port_count > 12
        ? 0
        : n.role === "Router" || n.port_count || n.children?.some((c) => c.port && c.link_type === "eth")
          ? 1
          : n.role === "File server"
            ? 2
            : 3;
    const candidates = entries
      .map((e) => e.node)
      .filter((n) => !n.rack_unit && !n.rack_hidden && n.link_type !== "virt" && rank(n) < 3)
      .sort((a, b) => rank(a) - rank(b) || a.id.localeCompare(b.id));
    for (const node of candidates) {
      const size = Math.max(1, node.size_u || 1);
      let u = 1;
      while (fits(u, size) && !free(u, size)) u++;
      if (fits(u, size)) place(node, u, size, true);
    }
  }
  // Reserve one track per occupied socket, independently in each quadrant.
  // Sockets near the edge turn first. Inner runs clear the outer runs.
  let maxTracks = 0;
  for (const box of rackBoxes) {
    const counters = [0, 0, 0, 0];
    for (const cell of box.cells.filter((c) => c.links.length)
      .sort((a,b) => a.side - b.side || (a.side ? b.x - a.x : a.x - b.x))) {
      const section = cell.side + (cell.bottom ? 2 : 0);
      cell.track = counters[section]++;
      maxTracks = Math.max(maxTracks, counters[section]);
    }
  }
  const pitch = rack.pitch = Math.max(98, 76 + maxTracks * 10);
  for (const b of rackBoxes) {
    const oldCy = b.cy;
    b.y = b.y / U_H * pitch;
    b.h = b.h / U_H * pitch;
    b.cy = b.y + b.h / 2;
    b.inset = (pitch - 62) / 2;
    if (b.downstream) Object.assign(b.downstream, { x: b.w - 6, y: b.cy + 16, exitY: b.cy + 16 });
    for (const c of b.cells) {
      c.y += b.cy - oldCy;
      c.exitY = (c.bottom ? b.y + b.h - b.inset : b.y + b.inset)
        + (c.bottom ? 1 : -1) * (6 + (c.track || 0) * 5);
    }
  }
  const roots = entries.filter((e) => !pos.has(e.node.id) && (e.parent === tree || pos.has(e.parent.id)));
  const sides = [new Map(), new Map()], heights = [0, 0];
  const socketGroups = new Map();
  const bundles = [];
  const other = [];
  function family(node, depth = 0) {
    const kids = childrenOf(node, opts.show_virtual)
      .filter((n) => !pos.has(n.id))
      .sort((a,b) => a.id.localeCompare(b.id))
      .map((n) => family(n, depth + 1));
    const h = node.portHints?.length ? FLANK_H + node.portHints.length * PORT_HINT_H :
      depth && !kids.length ? 38 : FLANK_H;
    return { node, kids, h, height: h + 5 };
  }
  for (const e of roots.sort((a,b) => a.node.id.localeCompare(b.node.id))) {
    const box = pos.get(e.parent.id);
    const cell = box?.ports[e.node.id];
    const group = family(e.node);
    if (!cell) {
      other.push({group, source:box});
      continue;
    }
    if (!socketGroups.has(cell)) socketGroups.set(cell, {groups:[], source:box});
    socketGroups.get(cell).groups.push(group);
  }
  function append(group, side, source, cell) {
    const column = sides[side];
    if (!column.has(source)) column.set(source, {groups:[], height:0});
    const section = column.get(source);
    // Keep the whole group together while clearing the lower cable turns.
    if (opts.show_ports && cell?.bottom) {
      section.minTop = Math.max(section.minTop ?? 0, cell.exitY + 8 - section.height - group.height / 2);
    }
    section.groups.push(group);
    section.height += group.height;
    heights[side] += group.height;
  }
  for (const [cell, {groups, source}] of [...socketGroups].sort(([a],[b]) => a.exitY - b.exitY || a.x - b.x)) {
    if (!cell.inferred && groups.length >= 5 && groups.every(g => !g.kids.length && !g.node.portHints?.length && !g.node.manual_link && !g.node.rack_unit)) {
      const key = groups[0].node.parent + "/" + cell.label;
      const openByDefault = groups.length <= 8 && groups.every(g => g.node.discovery === "resolved");
      const expanded = openByDefault !== Boolean(opts.expanded?.has(key));
      const summary = { key, expanded, cell, groups, height: 59 };
      bundles.push(summary);
      append(summary, cell.side, source, cell);
      if (!expanded) continue;
    }
    for (const group of groups) {
      if (groups.length > 1 && !group.kids.length && !group.node.portHints?.length && !group.node.rack_unit && !group.node.last_seen) {
        group.h = 40;
        group.height = 45;
      }
      append(group, cell.side, source, cell);
    }
  }
  for (const {group, source} of other) append(group, heights[0] <= heights[1] ? 0 : 1, source);
  // Side columns may extend below the rails. Only the SVG bounds grow.
  rack.h = rack.totalU * pitch;
  const gap = Math.max(125, RAIL + 55 + 7 * (socketGroups.size + rackBoxes.length + other.length));
  function put(group, side, top, depth, next) {
    const { node, kids, height, h } = group;
    const cy = top + height / 2, w = depth ? 174 : FLANK_W;
    const offset = gap + (depth ? FLANK_W + 34 + (depth - 1) * 208 : 0);
    const x = side ? rack.w + offset : -offset - w;
    if (group.cell) {
      Object.assign(group, { x, cy, w, side });
      if (!group.expanded) for (const g of group.groups) pos.set(g.node.id, group);
      return;
    }
    const box = { node, x, y: cy - h / 2, w, h, cy, side, conflict: conflicts.has(node.id), overflow: overflow.has(node.id) };
    pos.set(node.id, box);
    flankBoxes.push(box);
    if (kids.length) next.set(box, {
      groups:kids, height:kids.reduce((sum,k) => sum + k.height, 0),
    });
  }
  function separateBranches(bySource) {
    // Adjacent client groups can share a vertical span when one is pushed
    // past its AP. Bend the displaced link nearer its AP to avoid crossing.
    let prev, lastY, lane = 0, min = 0, max = 0;
    for (const [source, {groups}] of bySource) {
      const firstY = pos.get(groups[0].node.id).cy;
      if (prev && prev.cy >= firstY) lane++;
      else if (prev && source.cy <= lastY) lane--;
      else lane = 0;
      source.branchLane = lane;
      min = Math.min(min, lane);
      max = Math.max(max, lane);
      lastY = pos.get(groups.at(-1).node.id).cy;
      prev = source;
    }
    const step = Math.min(10, 22 / Math.max(1, max - min));
    for (const source of bySource.keys()) {
      source.branchOffset = (source.branchLane - (min + max) / 2) * step;
    }
  }
  sides.forEach((bySource, side) => {
    // Each depth gets its own column. A crowded AP only needs one row
    // beside the switch, regardless of how many clients it serves.
    for (let depth = 0; bySource.size; depth++) {
      const next = new Map();
      // Anchor every column at U1. Carry displacement into later groups
      // so a dense switch or Wi-Fi group cannot overlap the next one.
      let top = 0;
      for (const block of sideBlocks(bySource, rack.h)) {
        top = Math.max(top, block.center - block.height / 2 + SOURCE_GAP / 2);
        for (const section of block.sections) {
          top = Math.max(top, section.minTop ?? 0);
          for (const group of section.groups) {
            put(group, side, top, depth, next);
            top += group.height;
          }
          top += SOURCE_GAP;
        }
      }
      if (depth && bySource.size > 1) separateBranches(bySource);
      bySource = next;
    }
  });

  // Each shared port gets one cable to a fan-out. A learned MAC is not
  // evidence of another physical jack on the switch.
  const routes = [[], []];
  const handled = new Set();
  const edgeX = (side, d) => side ? rack.w + d : -d;
  for (const { node, parent } of entries) {
    if (parent === tree || (node.link_type === "unknown" && !unnumberedLink(parent, node))) continue;
    const a = pos.get(parent.id), b = pos.get(node.id);
    if (!a || !b) continue;
    if (!a.rack && !b.rack) {
      const x1 = a.x + (b.x > a.x ? a.w : 0), x2 = b.x + (a.x > b.x ? b.w : 0);
      const mid = (x1 + x2) / 2 + Math.sign(x2 - x1) * (a.branchOffset || 0);
      cables.push({ node, parent, lane: cables.length, points: [[x1,a.cy],[mid,a.cy],[mid,b.cy],[x2,b.cy]] });
      continue;
    }
    const outlet = a.ports?.[node.id];
    const ac = opts.show_ports && outlet, bc = opts.show_ports && b.ports?.[node.id];
    // Group by the physical jack before taking any rack-to-rack shortcuts.
    // One collapsed side group is a single destination, even for many MACs.
    if (outlet?.links.length > 1) {
      if (handled.has(outlet)) continue;
      const links = outlet.links.filter(n => n !== parent && pos.has(n.id));
      if (links.length > 1) {
        handled.add(outlet);
        const leader = links.find(n => n.discovery !== "stale" && n.medium_override) ||
          links.find(n => n.discovery !== "stale") || links[0];
        const targets = [...new Set(links.map(n => pos.get(n.id)))].sort((p,q) => p.cy - q.cy);
        const from = ac ? ac.exitY : a.cy;
        const to = (targets[0].cy + targets.at(-1).cy) / 2;
        routes[outlet.side].push({
          node: leader, parent, a, ac, b: targets[0], from, to,
          members: targets, linkIds: links.map(n => n.id),
        });
        continue;
      }
    }
    if (a.rack && b.rack && ac && bc) {
      const upper = a.y < b.y ? a : b, lower = upper === a ? b : a;
      const top = upper === a ? ac : bc, bottom = upper === a ? bc : ac;
      if (upper.y + upper.h === lower.y && (top.bottom || top.single) && !bottom.bottom) {
        const y = lower.y;
        cables.push({ node, parent, lane: cables.length, points: [[ac.x, ac.y],[ac.x,y],[bc.x,y],[bc.x,bc.y]] });
        continue;
      }
    }
    const side = b.side ?? a.side ?? ac?.side ?? bc?.side ?? 1;
    const from = ac ? ac.exitY : a.cy, to = bc ? bc.exitY : b.cy;
    routes[side].push({node,parent,a,b,ac,bc,from,to});
  }
  routes.forEach((runs, side) => {
    // Runs going down use the outside lanes first. Runs going up use
    // the inside first, preserving the order at both ends of each turn.
    runs.sort((p,q) => p.from - q.from || p.to - q.to || p.node.id.localeCompare(q.node.id));
    let inner = 0, outer = runs.length - 1;
    for (const [lane, run] of runs.entries()) {
      const { node,parent,a,b,ac,bc,members,linkIds,from,to } = run;
      const track = edgeX(side, RAIL + 10 + (from < to ? outer-- : inner++) * 7);
      const end = (box, cell, y) => {
        if (!box.rack) return [[edgeX(side, gap), y]];
        if (cell) return [[cell.x,cell.y],[cell.x,y]];
        (box.cableSides ??= new Set()).add(side);
        return [[edgeX(side,-18),y]];
      };
      const points = [...end(a,ac,from),[track,from]];
      const branches = [];
      if (members?.length > 1) {
        // Split outside the rail. A dashed branch shows reachability, not
        // a claimed direct cable to a particular downstream device.
        const taps = members.map(box => {
          const peer = opts.show_ports && box.ports?.[box.node.id];
          return end(box, peer, peer ? peer.exitY : box.cy).reverse();
        });
        const ys = taps.map(path => path[0][1]);
        const low = Math.min(...ys), high = Math.max(...ys);
        const junction = members.some(box => box.rack) ? track : edgeX(side, gap - 21);
        const y = junction === track ? Math.max(low, Math.min(from, high)) : to;
        if (y !== from) points.push([track, y]);
        if (junction !== track) points.push([junction, y]);
        if (low !== high) branches.push([[junction, low], [junction, high]]);
        for (const tap of taps) branches.push([[junction, tap[0][1]], ...tap]);
      } else {
        points.push([track,to],...end(b,bc,to).reverse());
      }
      cables.push({ node,parent,lane,points,members,linkIds,branches });
    }
  });
  const pad = 22;
  const bbox = {
    minX: Math.min(-RAIL, ...flankBoxes.map((b) => b.x)) - pad,
    maxX: Math.max(rack.w + RAIL, ...flankBoxes.map((b) => b.x + b.w)) + pad,
    minY: -24, // 12px above the top rail
    maxY: Math.max(rack.h + 20, ...flankBoxes.map((b) => b.y + b.h)) + pad,
  };
  for (const box of bundles) {
    bbox.minX = Math.min(bbox.minX, box.x - pad);
    bbox.maxX = Math.max(bbox.maxX, box.x + box.w + pad);
    bbox.maxY = Math.max(bbox.maxY, box.cy + 28 + pad);
  }
  return { rack, rackBoxes, flankBoxes, cables, bbox, conflicts, overflow, bundles, unlocated };
}

function clipped(value, limit) {
  const chars = Array.from(String(value || ""));
  return esc(chars.length > limit ? chars.slice(0, limit - 1).join("") + "…" : chars.join(""));
}

const GRAPHITE = "#343c45";

function validFaceColor(value) {
  return typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value) ? value.toLowerCase() : null;
}

function faceColor(node, opts) {
  const hp = /\b(?:J9660A|V?1810-48G)\b/i.test(node.model || "");
  const value = opts?.preview && opts.preview.id === node.id ? opts.preview.color : node.face_color;
  return validFaceColor(value) || (hp ? GRAPHITE : null);
}

function faceInk(hex) {
  if (!hex) return null;
  const [r,g,b] = hex.slice(1).match(/../g).map(pair => {
    const c = parseInt(pair,16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126*r + 0.7152*g + 0.0722*b > 0.179 ? "#000000" : "#ffffff";
}

// All paths are local and use a 24×24 viewBox. Only a key is saved in HA.
const ICONS = {
  alarm: ["Alarm","Alarm","M12 2 3.5 5.5v6c0 4.6 3.4 8.1 8.5 10.5 5.1-2.4 8.5-5.9 8.5-10.5v-6Z M12 7v5 M12 15.5v.2"],
  camera: ["Kamera","Camera","M2 9l14-6 3 7-14 6z M18 6l3-1 2 5-3 1 M11 14l3 6h7 M21 17v5"],
  bridge: ["Lysbro","Lighting bridge","M7 2h10q5 0 5 5v10q0 5-5 5H7q-5 0-5-5V7q0-5 5-5 M8 13a4 4 0 1 0 8 0 4 4 0 1 0-8 0 M9 5.5h.1m2.9 0h.1m2.9 0h.1"],
  bulb: ["Lyspære","Light","M9 16c0-3-4-3-4-8a7 7 0 1 1 14 0c0 5-4 5-4 8z M9 19h6 M11 22h2"],
  sprinkler: ["Vanning","Sprinkler","M10 22V12h4v10 M8 12h8 M12 8V6m0-3V2 M8 8L6 6M3 5H2 M16 8l2-2m3-1h1 M6 11H3m15 0h3"],
  charger: ["Elbillader","EV charger","M3 21V5q0-3 3-3h7q3 0 3 3v16z M11 6l-4 6h5l-4 6 M16 12h2q1 0 1 2v2a1.5 1.5 0 0 0 3 0V8l-3-3"],
  "heat-pump": ["Varmepumpe","Heat pump","M4 3h16a2 2 0 0 1 2 2v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M5 13V9.5h14V13 M17 6h2 M8 16q0 3-3 4 M12 16v5 M16 16q0 3 3 4"],
  vacuum: ["Robotstøvsuger","Robot vacuum","M2 12a10 10 0 1 0 20 0 10 10 0 1 0-20 0 M4 13q8 11 16 0 M9 9a3 3 0 1 0 6 0 3 3 0 1 0-6 0"],
  speaker: ["Høyttaler","Speaker","M6 2h12q2 0 2 2v16q0 2-2 2H6q-2 0-2-2V4q0-2 2-2 M8 15a4 4 0 1 0 8 0 4 4 0 1 0-8 0 M11 6a1 1 0 1 0 2 0 1 1 0 1 0-2 0"],
  tv: ["TV","TV","M2 4h20v14H2z M8 21h8 M12 18v3 M5 8l2-1m-2 5 5-4"],
  desktop: ["PC","Computer","M2 4h20v13H2z M12 17v4M7 21h10"],
  laptop: ["Bærbar PC","Laptop","M4 16V5h16v11 M1 17h22l-2 3H3z"],
  phone: ["Telefon","Phone","M8 2h8q2 0 2 2v16q0 2-2 2H8q-2 0-2-2V4q0-2 2-2 M11 19h2"],
  tablet: ["Nettbrett","Tablet","M3 4h18v16H3z M17 4v16 M19 12h.1"],
  watch: ["Klokke","Watch","M8 6l1-4h6l1 4M8 18l1 4h6l1-4 M5 12a7 7 0 1 0 14 0 7 7 0 1 0-14 0 M12 8v4l3 1"],
  smartwatch: ["Smartklokke","Smartwatch","M8 5l1-4h6l1 4M8 19l1 4h6l1-4 M8 5h8a3 3 0 0 1 3 3v8a3 3 0 0 1-3 3H8a3 3 0 0 1-3-3V8a3 3 0 0 1 3-3ZM21 10v3 M8 12h2l1.5-3 2 6 1.5-3h1"],
  printer: ["Skriver","Printer","M6 8V2h12v6 M6 17H2V8h20v9h-4 M6 14h12v8H6z M17 11h1"],
  chip: ["Mikrokontroller","Microcontroller","M5 5h14v14H5z M9 9h6v6H9z M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3M19 9h3m-3 6h3"],
  sensor: ["Sensor","Sensor","M10 12a2 2 0 1 0 4 0 2 2 0 1 0-4 0 M7 7q-5 5 0 10m10-10q5 5 0 10M4 4q-7 8 0 16M20 4q7 8 0 16"],
  home: ["Smarthus","Smart home","M2 11L12 2l10 9 M5 9v12h14V9 M12 21v-9m0 5-4-3m4 1 4-4"],
  ap: ["Aksesspunkt","Access point","M2 9Q12 0 22 9M5 13Q12 6 19 13M8 16Q12 12 16 16M11 20h2"],
  router: ["Ruter","Router","M2 12h20v8H2z M5 12V4m14 8V4 M6 16h.1m3 0h.1m5 0h4 M9 7q3-3 6 0M11 10h2"],
  switch: ["Switch","Switch","M2 6h20v12H2z M5 10v3m3-3v3m3-3v3m3-3v3m4-3h1m-1 3h1"],
  server: ["Server","Server","M2 3h20v8H2z M2 13h20v8H2z M5 7h2M5 17h2 M12 7h7m-7 10h7"],
  vm: ["Virtuell maskin","Virtual machine","M2 3h15v5H7v9H2z M7 8h15v13H7z M7 12h15"],
  cloud: ["Internett","Internet","M6 19a5 5 0 0 1-1-10 7 7 0 0 1 13.5 1A4.5 4.5 0 0 1 18 19z"],
  unknown: ["Ukjent","Unknown","M7 8a5 5 0 1 1 8 4c-2 1-3 2-3 4 M12 20v.5"],
};

const ICON_HINTS = [
  ["camera", /camera|kamera|webcam|\b(?:ipcam|cam|cctv|reolink|hikvision|dahua)\b/],
  ["bridge", /\bhue\b.*(?:bridge|bro)|\b(?:philips hue|hue bridge|hue bro)\b/],
  ["sprinkler", /\b(?:gardena|sprinkler|irrigation|vanning)\b/],
  ["charger", /\b(?:easee|zaptec|wallbox|ev charger|elbillader)\b/],
  ["heat-pump", /\b(?:varme ?pumpe(?:n|r)?|heat ?pump)(?=\b|\d)/],
  ["vacuum", /roborock|roomba|vacuum|robotstøvsuger/],
  ["home", /home ?assistant|zigbee|deconz|phoscon|slzb/],
  ["speaker", /speaker|soundbar|lydplanke|sonos|audiocast|homepod|google home|nest (?:mini|audio)|høyttaler/],
  ["tv", /\btv\b|television|chromecast|bravia|\b(?:smart|android|google|webos)tv\b|\b\d{2,3}(?:pus|oled)\d{3,4}(?:\/\d{2})?\b/],
  ["tablet", /tablet|ipad|nettbrett|wall ?display|smart ?mirror/],
  ["smartwatch", /\bsm\s*r940\b|\b(?:(?:smart|galaxy|apple|pixel)\s*watch|smart\s*klokke)(?=\b|\d)/],
  ["watch", /\bwatch\b/],
  ["phone", /phone|mobil|\bpixel\b|smarttelefon/],
  ["laptop", /macbook|laptop|thinkpad|notebook/],
  ["printer", /printer|skriver|laserjet/],
  ["server", /server|storage|openmediavault|unraid|synology|truenas|\bnas\b/],
  ["ap", /access point|aksesspunkt|\b(?:wap|cap|ap)\b/],
  ["switch", /\bswitch\b/],
  ["router", /router|gateway|\bruter\b/],
  ["bulb", /bulb|lyspære|lightstrip/],
  ["chip", /raspberry pi|espressif|\besp(?:32|8266)?\b|arduino/],
  ["sensor", /sensor|thermostat/],
  ["desktop", /desktop|computer|\bpc\b/],
  ["cloud", /\b(?:internet|internett|wan)\b/],
];

function typeHint(n) {
  if (n.guestKind === "docker") return "chip";
  if (n.id === "wan") return "cloud";
  if (vmMatch(n)) return "vm";
  const role = String(n.role || "").toLowerCase();
  const primary = {switch:"switch", router:"router", "access point":"ap", printer:"printer", "file server":"server"};
  if (Object.hasOwn(primary,role)) return primary[role];
  if (n.autoHost) return "server";
  if (n.product === "verisure-cu2") return "alarm";
  if (role === "android tv") return "tv";
  // Split a camel-case TV suffix before lowering the case, keeping CCTV intact.
  const hint = [n.model,n.name,role].join(" ").replace(/(\p{Ll})TV(?=$|[\s._-]|\d)/gu,"$1 TV")
    .toLowerCase().replace(/[-_]+/g," ");
  return ICON_HINTS.find(([,pattern]) => pattern.test(hint))?.[0];
}

// TP Vision also makes audio equipment. Only offer a tentative TV suggestion
// for an unidentified MAC-based label, after checking specific product hints.
function possibleTV(n) {
  return n.name_from_vendor && !n.model && !n.children?.length &&
    (!n.role || n.role === "Media player") && /^tp\s*vision\b/i.test(n.vendor || "");
}

function suggestedType(n) {
  return typeHint(n) || (possibleTV(n) ? "tv" :
    String(n.role || "").toLowerCase() === "media player" ? "speaker" : "unknown");
}

function suggestionLabel(n, key, nb) {
  return key === "tv" && possibleTV(n) && !typeHint(n)
    ? (nb ? "Antatt TV" : "Likely TV") : typeName(key,nb);
}

function iconKey(value) {
  const key = typeof value === "string" ? value.replace(/^mdi:/,"") : "";
  return Object.hasOwn(ICONS,key) ? key : "";
}

// The display category is independent of network roles and the VM filter.
function deviceType(n) {
  return iconKey(n.device_type) || suggestedType(n);
}

// A server may host both workloads.
const HOST_ROLES = [
  {key:"vm_host", kind:"vm", nb:"VM-vert", en:"VM host", color:"#cbb5ff"},
  {key:"docker_host", kind:"docker", nb:"Docker-vert", en:"Docker host", color:"#75dafa"},
];

function hostRoles(n) {
  return deviceType(n) === "server" ? HOST_ROLES.filter(r => n[r.key] === true) : [];
}

function typeLabel(n, nb) {
  const roles = hostRoles(n).map(r => nb ? r.nb : r.en);
  const type = deviceType(n);
  const label = iconKey(n.device_type) ? typeName(type,nb) : suggestionLabel(n,type,nb);
  return [label, ...roles, deviceLocation(n)].filter(Boolean).join(" · ");
}

const LOCATION_TYPES = new Set(["tablet", "ap"]);

// Entity links are optional UI shortcuts, never evidence of network presence.
const ENTITY_DOMAINS = {
  alarm:["alarm_control_panel"],
  camera:["camera"], bulb:["light"], vacuum:["vacuum"],
  speaker:["media_player"], tv:["media_player"], sprinkler:["valve","switch"],
  sensor:["sensor","binary_sensor"], charger:["sensor","switch","number"],
  "heat-pump":["climate"],
  phone:["device_tracker"], watch:["device_tracker"], smartwatch:["device_tracker"],
  tablet:["device_tracker","media_player"],
  laptop:["device_tracker"], desktop:["device_tracker"], printer:["sensor","binary_sensor"],
};

function matchesEntity(type, id) {
  return typeof id === "string" && !!ENTITY_DOMAINS[type]?.includes(id.split(".")[0]);
}

function entityChoices(states, type) {
  return Object.keys(states).filter(id => type === undefined || matchesEntity(type,id)).map(id => {
    const name = states[id]?.attributes?.friendly_name;
    return {id, label:name && name !== id ? name + " · " + id : id};
  }).sort((a,b) => a.label.localeCompare(b.label));
}

function entityOptions(choices, selected, query, nb, limit=Infinity) {
  const search = query.trim().toLowerCase();
  const rows = choices.filter(c => c.id === selected || c.label.toLowerCase().includes(search));
  const truncated = rows.length > limit;
  if (truncated) {
    const current = rows.find(c => c.id === selected);
    rows.length = limit;
    if (current && !rows.includes(current)) rows.unshift(current);
  }
  if (selected && !rows.some(c => c.id === selected)) {
    rows.unshift({id:selected,label:(nb ? "Inaktiv kobling" : "Inactive link") + " · " + selected});
  }
  return `<option value="">${nb ? "Ingen kobling" : "No link"}</option>` +
    rows.map(({id,label}) => `<option value="${esc(id)}" ${id===selected ? "selected" : ""}>${esc(label)}</option>`).join("") +
    (truncated ? `<option disabled>${nb ? "Søk for å se flere" : "Search to find more"}</option>` : "") +
    (rows.length ? "" : `<option disabled>${nb ? "Ingen treff" : "No matches"}</option>`);
}

// One searchable picker serves all numbered slots, even with thousands of entities.
function bayEditor(field, saved, states, nb, refresh) {
  const buttons = field.querySelector("[data-slots]");
  const label = field.querySelector("legend");
  const search = field.querySelector("input");
  const select = field.querySelector("select");
  const draft = {...saved};
  const title = i => (nb ? "Diskplass " : "Drive bay ") + String(i).padStart(2,"0");
  let active = 1, count = 0, choices;
  function options() {
    select.innerHTML = entityOptions(choices,draft[active],search.value,nb,150);
  }
  function paint() {
    label.textContent = title(active) + (nb ? " · Home Assistant-entitet" : " · Home Assistant entity");
    select.setAttribute("aria-label",label.textContent);
    for (const b of buttons.children) {
      const slot = Number(b.dataset.slot);
      b.setAttribute("aria-pressed",String(slot === active));
      b.toggleAttribute("data-linked",!!draft[slot]);
      b.title = title(slot) + " · " + (draft[slot] || (nb ? "Ingen kobling" : "No link"));
      b.setAttribute("aria-label",b.title);
    }
  }
  function choose(slot) {
    if (!slot || slot > count) return;
    active = slot;
    search.value = "";
    paint();
    options();
  }
  buttons.onclick = ev => {
    const slot = Number(ev.target.closest("[data-slot]")?.dataset.slot);
    if (slot) { choose(slot); refresh(); }
  };
  search.oninput = options;
  search.onkeydown = ev => {
    if (ev.key === "Enter") { ev.preventDefault(); select.focus(); }
  };
  select.onchange = () => {
    draft[active] = select.value || null;
    paint();
    refresh();
  };
  return {
    draft,
    get active() { return count ? active : null; },
    focus(slot) {
      if (!count) return;
      choose(slot);
      refresh();
      field.scrollIntoView({block:"nearest"});
      buttons.children[active-1].focus({preventScroll:true});
    },
    setCount(next) {
      field.hidden = field.disabled = !next;
      if (count === next) return;
      count = next;
      if (!count) return;
      choices ??= entityChoices(states);
      search.hidden = choices.length <= 10;
      buttons.innerHTML = Array.from({length:count},(_,i) =>
        `<button type="button" data-slot="${i+1}">${String(i+1).padStart(2,"0")}</button>`).join("");
      choose(Math.min(count,active));
    },
    changes() {
      return Object.fromEntries(Object.entries(draft).filter(([slot,id]) =>
        Number(slot) <= count && id !== (saved[slot] ?? null)));
    },
  };
}

function bindEntity(node, id, states) {
  if (!matchesEntity(deviceType(node),id) || !states?.[id] || node.role === "Switch") return;
  node.linkedEntity = id;
  const name = states[id].attributes?.friendly_name;
  if (name && (node.name_from_vendor || !node.name || [node.id,node.mac,node.ip].includes(node.name))) node.entityName = name;
}

function linkAction(node,opts) {
  return opts.edit || (node.linkedEntity && opts.tap_action !== "none")
    ? ' role="button" tabindex="0" aria-haspopup="dialog"' : "";
}

function deviceLocation(n) {
  return n.location && LOCATION_TYPES.has(deviceType(n)) ? n.location : "";
}

function typeName(key, nb) {
  return ICONS[key][nb ? 0 : 1];
}

function typePicker(n, nb) {
  const selected = iconKey(n.device_type);
  const name = k => typeName(k,nb);
  const keys = Object.keys(ICONS).sort((a,b) => name(a).localeCompare(name(b),nb ? "nb" : "en"));
  return `<label>${nb ? "Enhetstype" : "Device type"}<select name="device_type">
    <option value="">${nb ? "Automatisk" : "Automatic"} · ${suggestionLabel(n,suggestedType(n),nb)}</option>
    ${keys.map(k => `<option value="${k}" ${selected === k ? "selected" : ""}>${name(k)}</option>`).join("")}
  </select></label>`;
}

function iconPath(key, x, y, ink) {
  return `<path data-icon="${key}" transform="translate(${x} ${y})" d="${ICONS[key][2]}" stroke="${ink || "#25c4ee"}" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>`;
}

function rackIcon(node, x, y, ink = null, opts = {}) {
  const key = opts.iconPreview && opts.iconPreview.id === node.id ? iconKey(opts.iconPreview.key) : null;
  return iconPath(key || iconKey(node.icon) || deviceType(node), x, y, ink);
}

function iconPicker(n, nb) {
  const selected = iconKey(n.icon), auto = deviceType(n);
  const name = key => typeName(key,nb);
  const autoLabel = (nb ? "Følg enhetstype" : "Match device type") + " · " + name(auto);
  const choice = (key, label) => `<label title="${label}">
    <input type="radio" name="icon" value="${key}" aria-label="${label}" ${selected===key ? "checked" : ""}/>
    <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">${iconPath(key || auto,0,0,"currentColor")}</svg>
    ${!key ? `<span>${label}</span>` : ""}
  </label>`;
  return `<div class="tg-icon-field">${nb ? "Ikon" : "Icon"}
    <details class="tg-icons">
      <summary><svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">${rackIcon(n,0,0,"currentColor")}</svg>
        <span>${selected ? name(selected) : autoLabel}</span></summary>
      <fieldset aria-label="${nb ? "Velg ikon" : "Choose icon"}">
        ${choice("",autoLabel)}${Object.keys(ICONS).map(k => choice(k,name(k))).join("")}
      </fieldset>
    </details>
  </div>`;
}

const POE_COLOR = "#ffb800";
const POE_BOLT = "M1.5 -6L-4 1h3.4l-1.2 5 5.6 -7h-3.4z";

function rackLabels(node, x, y, width, opts, light = false, detail = "", server = false) {
  const ink = faceInk(faceColor(node, opts));
  const name = node.entityName || (light && node.model && /^(switch|router)$/i.test(node.name) ? node.model : node.name) || node.ip || node.id;
  const sub = [addressLabel(node, opts.nb), node.model, node.mac, node.vendor].find((t) => t && t !== name);
  const port = server && /^\d+$/.test(node.port) ? "Port " + node.port : node.port;
  // Side boxes show the power in their lower right corner.
  const power = !light && !server && opts.multiline_labels && node.port && node.poeLabel;
  const watts = power ? node.poeLabel.slice(4) : "";
  const powerW = power ? 14 + Array.from(watts).reduce((w,c) => w + (/\d/.test(c) ? 6.7 : c === "W" ? 11.4 : 3.4),0) : 0;
  const text = detail || (node.guestKind === "docker" ? "Docker" : node.link_type === "virt" ? "VM" : node.last_seen ?
    [port, seenLabel(node, opts.nb, true)].filter(Boolean).join(" · ") :
    node.discovery === "stale" && node.status === "warn" ?
    [opts.nb ? "Sist sett" : "Last seen", port].filter(Boolean).join(" · ") :
    node.link_type === "wifi" ? [node.band ? node.band + " GHz" : "Wi-Fi",deviceLocation(node)].filter(Boolean).join(" · ") :
    [port, !power && node.poeLabel, node.speed, deviceLocation(node)].filter(Boolean).join(" · "));
  const wide = server && width > 240;
  const lines = !opts.multiline_labels ? [name] : wide
    ? [name, [sub, text].filter(Boolean).join("   ·   ")].filter(Boolean)
    : [name, sub, text].filter(Boolean);
  return (
    `<svg x="${x}" y="${y - 26}" width="${width}" height="52" overflow="hidden">` +
    lines
      .map((line, i) => {
        const room = power && i && i === lines.length-1 ? width-powerW-8 : width;
        const limit = Math.floor(room / (i ? 7 : server ? 9 : 8));
        const product = i === 0 && node.hostname && !node.entityName;
        const fit = (light || product) && String(line).length >= limit ? `textLength="${width-4}" lengthAdjust="spacingAndGlyphs"` : "";
        return `<text x="1" y="${31 + (i - (lines.length - 1) / 2) * (wide?20:15)}" font-family="Arial,sans-serif" ${fit}
      font-size="${wide ? (i ? 14 : 18) : server ? (i ? 13 : 16) : (i ? 12 : 14)}" font-weight="${i ? 400 : 700}" fill="${ink || (light ? "#152332" : i ? "#aec1d3" : "#f4f7fc")}">${clipped(line, product ? 22 : limit + (light ? 4 : 0))}</text>`;
      })
      .join("") +
    (power ? (() => {
      const base = 31 + (lines.length - 1) * 7.5, color = ink && ink !== "#ffffff" ? ink : POE_COLOR;
      return `<path transform="translate(${width-powerW+3} ${base-4}) scale(.85)" d="${POE_BOLT}" fill="${color}"/>` +
        (watts ? `<text x="${width-2}" y="${base}" text-anchor="end" font-family="Arial,sans-serif" font-size="12" font-weight="700" fill="${color}">${esc(watts)}</text>` : "");
    })() : "") +
    "</svg>"
  );
}

function seenLabel(n, nb, short = false) {
  if (!n.last_seen) return "";
  const date = new Date(n.last_seen * 1000);
  if (short) {
    const minutes = Math.max(0, Math.floor((Date.now() - date.getTime()) / 60000));
    const age = minutes < 60 ? minutes + " min" : minutes < 1440 ?
      Math.floor(minutes / 60) + (nb ? " t" : " h") : Math.floor(minutes / 1440) + " d";
    return nb ? age + " siden" : age + " ago";
  }
  return (nb ? "Sist sett " : "Last seen ") +
    date.toLocaleString(nb ? "nb-NO" : "en", {dateStyle:"medium",timeStyle:"short"});
}

function addressLabel(n, nb) {
  return n.ip || (n.last_ip ? (nb ? "Sist " : "Last ") + n.last_ip : "");
}

function deviceTitle(n, opts) {
  const previous = !n.ip && n.last_ip_seen && new Date(n.last_ip_seen * 1000).toLocaleString(opts.nb ? "nb-NO" : "en");
  const source = n.ip && n.observed_via?.includes("ARP broadcast") && (opts.nb ? "ARP fra enheten" : "ARP broadcast");
  const type = typeLabel(n,opts.nb);
  return `<title>${esc([...new Set([n.entityName || n.name, n.hostname, type, n.linkedEntity, n.vendor, n.model, addressLabel(n,opts.nb), previous, source, n.mac, n.port, n.speed, n.poeLabel, seenLabel(n,opts.nb)].filter(Boolean))].join(" · "))}</title>`;
}

// Both inventories use the same header, status vocabulary and search controls.
function inventoryState(d,nb) {
  const key = d.missing ? "missing" : d.last_seen || d.status==="warn" ? "seen" :
    d.status==="up" || d.status==="down" ? d.status : "unknown";
  const label = {up:["Aktiv","Online"],down:["Frakoblet","Offline"],seen:["Sist sett","Last seen"],
    missing:["Ikke sett","Not seen"],unknown:["Ukjent","Unknown"]}[key][nb ? 0 : 1];
  const date = d.last_seen && !d.missing ? new Date(d.last_seen*1000).toLocaleString(nb?"nb-NO":"en",
    {dateStyle:"short",timeStyle:"short"}) : "";
  return `<td class="tg-state"><span data-state="${key}">${label}</span>${date ? `<small>${esc(date)}</small>` : ""}</td>`;
}

function inventoryName(art, name, detail) {
  return `<td class="tg-device"><div><svg aria-hidden="true" viewBox="0 0 24 24">${art}</svg>
    <div><strong>${esc(name)}</strong>${detail && detail!==name ? `<small>${esc(detail)}</small>` : ""}</div></div></td>`;
}

function inventoryDialog({node,nb,kind,subtitle,hint="",key="",filters=[],fields,rows,countLabel}) {
  const t = (no,en) => nb ? no : en;
  const sw = kind === "switch";
  const title = node.name || node.model || node.ip || node.id;
  const search = sw ? t("Søk etter enhet, port, IP eller MAC","Search device, port, IP or MAC") :
    t("Søk etter navn, IP eller MAC","Search name, IP or MAC");
  const close = t("Lukk","Close");
  const label = sw ? t("Enheter på switchen","Switch devices") : t("VM-er og containere","VMs and containers");
  const count = countLabel || rows.length+" "+(rows.length===1?t("enhet","device"):t("enheter","devices"));
  return `<header>
      <svg class="tg-inv-icon" aria-hidden="true" viewBox="0 0 24 24">${iconPath(kind,0,0,"currentColor")}</svg>
      <div><h3 id="tg-switch-title">${esc(title)}</h3><small>${esc(subtitle || label)}</small></div>
      <form method="dialog"><button aria-label="${close}" title="${close}" autofocus>
        <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M6 6l12 12M18 6 6 18"/></svg>
      </button></form>
    </header>
    ${hint ? `<div class="tg-inv-hint">${esc(hint)}</div>` : ""}
    <div class="tg-inv-tools">
      ${filters.length ? `<div role="group" aria-label="${t("Vis gruppe","Show group")}">${filters.map(f =>
        `<button type="button" data-group="${f.key}" aria-pressed="${key===f.key}">${f.label} <b>${f.count}</b></button>`).join("")}</div>` :
        `<strong>${esc(count)}</strong>`}
      <label class="tg-find">
        <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="10" cy="10" r="6.5"/><path d="m15 15 6 6"/></svg>
        <input type="search" autocomplete="off" aria-label="${search}" placeholder="${search}">
        <output aria-live="polite"></output>
      </label>
    </div>
    <div class="tg-inv-scroll" tabindex="0" role="region" aria-label="${label}">
      <table class="tg-inventory tg-${kind}-list" aria-label="${label}">
        <thead><tr>${fields.map(f=>`<th scope="col">${f}</th>`).join("")}</tr></thead>
        <tbody>${rows.join("")}</tbody>
      </table>
      <p ${rows.length?"hidden":""}>${rows.length?t("Ingen treff","No matches"):t("Ingen enheter å vise","No devices to display")}</p>
    </div>`;
}

function switchDetails(node, parent, nb, admin) {
  const t = (no, en) => nb ? no : en;
  const devices = (node.children || []).filter(n => !n.portMarker).sort((a,b) =>
    (a.port || "~").localeCompare(b.port || "~", "en", { numeric:true }) ||
    (a.name || a.ip || a.id).localeCompare(b.name || b.ip || b.id, "en", { numeric:true }));
  const cable = d => [mediumLabel(cableMedium(d),nb), cableMedium(d) && d.medium_override && t("valgt","override")].filter(Boolean).join(" · ");
  const watts = Object.values(node.ports || {}).filter(p => p.poe).map(p => p.poe_watts).filter(Number.isFinite);
  const uplink = node.port && [parent?.name, node.port, node.peer_port].filter(Boolean).join(" → ");
  const subtitle = [node.name && node.model!==node.name && node.model,node.ip!==node.name && node.ip,
    uplink && t("Fra ","From ")+uplink, uplink && cable(node),
    watts.length && t("PoE totalt ","PoE total ")+poeNumber(watts.reduce((a,b) => a+b,0),nb)+" W"].filter(Boolean).join(" · ");
  const uncertain = devices.some(d => d.link_type === "unknown" && !d.port);
  const hint = [uncertain && t("Stiplet linje betyr at plasseringen er antatt. Porten er ukjent.",
    "Dashed lines indicate inferred connections with unknown ports."),
    admin && node.access_driver === "snmp" && t("Gi Topograph SNMP-lesetilgang under Innstillinger → Enheter og tjenester → Oppdaget for å hente portnumre.",
    "Grant SNMP read access in Settings → Devices & services → Discovered to retrieve port numbers.")].filter(Boolean).join(" ");
  const fields = [t("Enhet","Device"),t("Port og kabel","Port and cable"),"IP / MAC",t("Produsent","Vendor"),"Status"];
  const rows = devices.map(d => {
    const name = d.entityName || d.name || d.model || d.ip || d.id;
    const port = d.port ? d.port + (d.manual_link ? t(" (manuell)"," (manual)") : "") : t("Ukjent","Unknown");
    const wired = ["eth","fiber"].includes(d.link_type) && d.discovery !== "stale";
    const link = [cable(d),d.speed,wired && poeLabel(node.ports?.[d.port],nb)].filter(Boolean).join(" · ");
    return `<tr>${inventoryName(rackIcon(d,0,0,"currentColor"),name,typeLabel(d,nb))}
      <td class="tg-port"><b>${esc(port)}</b>${link ? `<small>${esc(link)}</small>` : ""}</td>
      <td class="tg-address">${esc(addressLabel(d,nb) || "—")}<small>${esc(d.mac || "—")}</small></td>
      <td class="tg-vendor">${esc(d.vendor || "—")}</td>${inventoryState(d,nb)}</tr>`;
  });
  return inventoryDialog({node,nb,kind:"switch",subtitle,hint,fields,rows});
}

// Use the physical U count for the default grid, independently of cable spacing.
function driveColumns(count, units, requested) {
  if (Number.isInteger(requested) && requested>0 && requested<=count &&
      count%requested===0 && count/requested<=(units===1?1:units*2)) return requested;
  return Math.ceil(count / Math.min(units, 4));
}

function driveLayout(count, units, width, height, requested) {
  if (count === 0) return [];
  const columns = driveColumns(count,units,requested);
  const rows = Math.ceil(count / columns);
  const gap = height/rows<28 || width/columns<40 ? 3 : 5;
  const w = Math.min(400, (width - (columns - 1) * gap) / columns);
  const h = Math.min(256, Math.max(104,w*1.5), (height - (rows - 1) * gap) / rows);
  const top = (height - rows * h - (rows - 1) * gap) / 2;
  return Array.from({length:count}, (_,i) => {
    const row = Math.floor(i / columns), col = i % columns;
    const inRow = Math.min(columns,count - row * columns);
    const left = (width - inRow * w - (inRow - 1) * gap) / 2;
    return {x:left + col * (w + gap), y:top + row * (h + gap), w, h, number:i+1};
  });
}

// Use the unit reported by HA. Decimal MB and binary MiB are different scales.
function bayReading(state, id, nb) {
  const raw = state?.state;
  if (!state) return {value:id ? (nb ? "Mangler" : "Missing") : ""};
  if (raw === "unknown") return {value:nb ? "Ukjent" : "Unknown"};
  if (raw === "unavailable") return {value:nb ? "Ingen data" : "No data"};
  const {unit_of_measurement:unit, friendly_name:name} = state.attributes || {};
  const time = Date.parse(state.last_updated);
  const updated = Number.isFinite(time) && (nb ? "Oppdatert " : "Updated ") +
    new Date(time).toLocaleString(nb ? "nb-NO" : "en",{dateStyle:"short",timeStyle:"short"});
  // Template helpers can combine two readings in one text state.
  const pair = !unit && String(raw).match(/^(\d+(?:[.,]\d+)?|–)\s*([kKMGTPE]?i?B)\s+(?:ledig|free)\s*·\s*(-?\d+(?:[.,]\d+)?|–)\s*(°[CF])$/i);
  if (pair) {
    const local = n => n.replace(/[.,]/,nb ? "," : ".");
    return {value:local(pair[1])+" "+pair[2],caption:nb ? "Ledig" : "Free",
      temperature:local(pair[3])+" "+pair[4],updated};
  }
  const original = [raw,unit].filter(Boolean).join(" ");
  if (!String(raw).trim() || !Number.isFinite(Number(raw))) return {value:original};
  const binary = typeof unit === "string" && unit.endsWith("iB");
  const units = binary ? ["B","KiB","MiB","GiB","TiB","PiB","EiB"] : ["B","kB","MB","GB","TB","PB","EB"];
  let index = units.indexOf(unit === "KB" ? "kB" : unit);
  if (index < 0 && !["°C","°F","%"].includes(unit)) return {value:original};
  const base = binary ? 1024 : 1000;
  let amount = Number(raw), caption;
  if (index >= 0) {
    while (index > 0 && amount && Math.abs(amount) < 1) { amount *= base; index--; }
    while (index < units.length-1 && Math.abs(amount) >= base - .05) { amount /= base; index++; }
    const label = `${name || ""} ${id}`.toLowerCase().replace(/[_-]+/g," ");
    if (/\b(?:free|available|ledig|tilgjengelig)\b/.test(label)) caption = nb ? "Ledig" : "Free";
    else if (/\b(?:used|brukt)\b/.test(label)) caption = nb ? "Brukt" : "Used";
    else if (/\b(?:total|capacity|kapasitet)\b/.test(label)) caption = nb ? "Kapasitet" : "Capacity";
  }
  const number = amount.toLocaleString(nb ? "nb-NO" : "en", {maximumFractionDigits:1,useGrouping:false});
  const value = number + " " + (units[index] || unit);
  return {value, caption, updated, original:original !== value && original};
}

function driveTray({x,y,w,h,number}, opts, serverId) {
  const {nb, bayLinks, bayStates, edit} = opts;
  const id = bayLinks?.[serverId]?.[number];
  const state = id && bayStates?.[id];
  const selected = opts.bayFocus?.id === serverId && opts.bayFocus.slot === number;
  const interactive = edit ? !!bayLinks : state && opts.tap_action !== "none";
  const {value,caption,temperature,updated,original} = bayReading(state,id,nb);
  const title = [(nb ? "Diskplass " : "Drive bay ") + number,state?.attributes?.friendly_name,id,
    [value,caption?.toLowerCase()].filter(Boolean).join(" "),temperature,original,updated]
    .filter(Boolean).join(" · ");
  const compact = w < 80;
  const tag = String(number).padStart(2,"0");
  const latch = w >= 140 ? 26 : 19;
  const font = w >= 140 ? 15 : 12;
  const ventX = compact ? 4 : w >= 140 ? 43 : 32, ventY = compact ? 21 : h<34 ? 4 : 7;
  const ink = state && !["unknown","unavailable"].includes(state.state) ? "#6ce4ff" : "#abb5bd";
  const readout = w-ventX-latch-4;
  const paired = temperature && h >= 48 && readout >= 64;
  const labelled = caption && h >= (paired ? 78 : 66) && readout >= 82;
  const panelH = paired ? (labelled ? 66 : 42) : labelled ? 46 : 22;
  const valueFont = Math.min(labelled ? 17 : w >= 180 ? 15 : 12,
    Math.max(10,Math.floor((readout-4)/(Math.max(1,value.length)*.64))));
  const showValue = id && !compact && h >= 24 && w-ventX-latch >= 54;
  const valueWidth = w-94;
  const tall = h>=112 && w>=120 && (!id || valueWidth>=Math.min(10,value.length)*8);
  const face = tall ? `
    <rect x="9" y="9" width="${w-18}" height="${h-59}" rx="4" fill="url(#tg-vent)" stroke="#0b1015" stroke-width="2"/>
    ${temperature ? `<rect x="${w/2-44}" y="${(h-41)/2-14}" width="88" height="28" rx="5" fill="#101a22"/>
      <text x="${w/2}" y="${(h-41)/2+5}" text-anchor="middle" font-size="16" fill="#f6d5a1">${temperature}</text>` :
      caption ? `<text x="${w/2}" y="${(h-41)/2+4}" text-anchor="middle" font-size="14" fill="#cedbe7">${caption}</text>` : ""}
    <path d="M13 ${h-49}H${w-13}" stroke="#49545e"/>
    <rect x="8" y="${h-41}" width="${w-16}" height="32" rx="4" fill="#131a22" stroke="#45505c"/>
    <text x="28" y="${h-19}" font-family="monospace" font-weight="600" font-size="16" text-anchor="middle" fill="${id ? ink : "#d7e2ec"}">${tag}</text>
    <path d="M48 ${h-35}v20" stroke="#35414b"/>
    ${id ? `<text x="${52+valueWidth/2}" y="${h-20}" fill="${ink}" font-size="13" text-anchor="middle" font-family="monospace">${clipped(value,Math.floor(valueWidth/8))}</text>` :
      `<rect x="57" y="${h-28}" width="${valueWidth-8}" height="6" rx="3" fill="#090f15" stroke="#26313d"/>`}
    <rect x="${w-39}" y="${h-38}" width="28" height="26" rx="3" fill="#303c47" stroke="#0a1016"/>
    <path d="M${w-32} ${h-30}h14m-14 5h14m-14 5h14" stroke="#64717f" stroke-width="1.6"/>` : `
    ${compact && h<33 ? "" : `<rect x="${ventX}" y="${ventY}" width="${w-ventX-(compact ? 4 : latch+4)}" height="${h-ventY-(compact?6:ventY)}"
      rx="3" fill="url(#tg-vent)" stroke="#0c1015"/>`}
    <text x="${compact ? w/2 : ventX/2}" y="${compact ? 15 : h/2+font*.35}" text-anchor="middle"
      font-family="monospace" font-size="${font}" font-weight="600" fill="${id ? ink : "#d7e2ec"}">${tag}</text>
    ${showValue ? `<rect x="${ventX}" y="${(h-panelH)/2}" width="${readout}" height="${panelH}" rx="3" fill="#101a22"/>
      ${labelled ? `<text x="${ventX+readout/2}" y="${h/2-(paired ? 17 : 6)}" text-anchor="middle" fill="#b9cad8" font-size="12">${caption}</text>` : ""}
      ${paired ? `<text x="${ventX+readout/2}" y="${(h+panelH)/2-8}" text-anchor="middle" font-size="14" font-weight="600" fill="#f6d5a1">${temperature}</text>` : ""}
      <text x="${ventX+readout/2}" y="${h/2+(labelled ? 14 : 5)-(paired ? 11 : 0)}" text-anchor="middle" font-size="${valueFont}" font-family="monospace"
        fill="${ink}">${clipped(value,Math.floor((readout-4)/(valueFont*.64)))}</text>` :
      id ? `<circle cx="${w-7}" cy="7" r="3" fill="${ink}"/>` : ""}
    ${compact ? "" : `<rect x="${w-latch}" y="4" width="${latch-4}" height="${h-8}" rx="3" fill="#151c24" stroke="#47525c"/>
      <path d="M${w-latch+4} ${h/2-4}h${latch-12}m0 4h-${latch-12}m0 4h${latch-12}" stroke="#485765" stroke-width="2"/>
      ${showValue ? `<path d="M${ventX/2-7} ${h/2+11}h14" stroke="${ink}" stroke-width="2"/>` : ""}`}`;
  return `<g data-bay="${number}" transform="translate(${x} ${y})"${interactive ?
    ` role="button" tabindex="0" aria-haspopup="dialog" aria-label="${esc(title)}"` : ""}>
    <title>${esc(title)}</title>
    <rect width="${w}" height="${h}" rx="4" fill="url(#tg-tray)" stroke="${selected ? "#6ce4ff" : "#080c10"}" stroke-width="2"/>
    <path d="M4 1h${w-8}" stroke="#586673"/>
    ${face}
  </g>`;
}

function hostInventory(node, nb = false) {
  const guests = node.hostGuests ?? (node.children || []).filter(c => c.link_type === "virt");
  return HOST_ROLES.filter(role => node[role.key] ||
    (role.kind === "vm" && node.autoHost && node.vm_host == null)).map(role => {
    const items = guests.filter(g => (g.guestKind || "vm") === role.kind)
      .map(g => {
        const raw = g.name || "";
        const named = raw && ![g.id,g.ip,g.last_ip,g.mac].includes(raw) && !/^(?:[\da-f]{2}[:-]){5}[\da-f]{2}$/i.test(raw);
        const label = named ? raw : g.ip || g.last_ip ||
          (role.kind === "docker" ? (nb ? "Ukjent container" : "Unnamed container") : "VM");
        return {...g, label, named:!!named};
      })
      .sort((a,b) => Number(b.named)-Number(a.named) || a.label.localeCompare(b.label,undefined,{numeric:true}));
    return {...role,items};
  });
}

function guestDetails(node, key, nb) {
  const t = (no,en) => nb ? no : en;
  const fields = [t("Navn","Name"),"Type","IP","MAC","Status"];
  const visible = hostInventory(node,nb).filter(r => node[r.kind+"_display"] !== "hidden" && r.items.length);
  const roles = visible.filter(r => !key || r.key===key);
  const filters = visible.length>1 ? [
    {key:"",label:t("Alle","All"),count:visible.reduce((sum,r)=>sum+r.items.length,0)},
    ...visible.map(r=>({key:r.key,label:r.kind==="vm"?"VM":"Docker",count:r.items.length})),
  ] : [];
  const rows = roles.flatMap(r => r.items.map(g => `<tr>
    ${inventoryName(serviceArt(g,0,0,24),g.named ? g.label : t("Uten navn","Unnamed"))}
    <td class="tg-kind"><span data-kind="${r.kind}">${r.kind==="vm"?"VM":"Docker"}</span></td>
    <td class="tg-address">${esc(addressLabel(g,nb) || "—")}</td>
    <td class="tg-mac">${esc(g.mac || g.id)}</td>${inventoryState(g,nb)}</tr>`));
  const group = visible.length===1 ? (visible[0].kind==="vm" ? t("Virtuelle maskiner","Virtual machines") : "Docker") :
    t("VM-er og containere","VMs and containers");
  const subtitle = [node.ip!==node.name && node.ip,group].filter(Boolean).join(" · ");
  const countLabel = rows.length+" "+(visible[0]?.kind==="vm" ? "VM" : "Docker");
  return inventoryDialog({node,nb,kind:"server",subtitle,key,filters,fields,rows,countLabel});
}

function filterInventory(dialog, query) {
  const rows = dialog.querySelectorAll("tbody tr");
  let count = 0;
  const needle = query.toLowerCase().trim();
  for (const row of rows) {
    row.hidden = !row.textContent.toLowerCase().includes(needle);
    if (!row.hidden) count++;
  }
  dialog.querySelector("output").textContent = needle ? count + " / " + rows.length : "";
  dialog.querySelector("p").hidden = !!count;
  dialog.querySelector(".tg-inv-scroll").scrollTop = 0;
}

// Small local service illustrations. Unrecognised names get a stable monogram.
const SERVICE_ART = [
  [/home[ -]?assistant|^hass(io)?$/, "#25bdee", '<path d="M2 11 12 1l10 10v11H2Z"/><path d="M12 22V8m0 9-5-4m5 1 5-4" stroke="white" stroke-width="1.6"/><g fill="white"><circle cx="7" cy="13" r="1.7"/><circle cx="17" cy="10" r="1.7"/><circle cx="12" cy="8" r="1.7"/></g>'],
  [/sonarr/, "#14c6fb", '<circle cx="12" cy="12" r="11" fill="#e5ecf3"/><path d="M4 4Q12 12 20 4Q12 12 20 20Q12 12 4 20Q12 12 4 4" fill="#233144" stroke="#233144" stroke-width="3"/><circle cx="12" cy="12" r="3.2"/>'],
  [/radarr|plex|jellyfin|emby/, "#ffc442", '<path d="M4 3Q4 0 7 2L22 11Q24 12 22 13L7 22Q4 24 4 21Z" opacity=".24"/><path d="M8 6 19 12 8 18Z"/>'],
  [/listenarr|audiobookshelf|lidarr|music|airsonic/, "#389dfc", '<path d="M3 15v-3a9 9 0 0 1 18 0v3" fill="none" stroke="currentColor" stroke-width="2.5"/><rect x="1" y="12" width="5" height="9" rx="2"/><rect x="18" y="12" width="5" height="9" rx="2"/><path d="M7 11l4.5 2v9L7 20zm10 0-4.5 2v9l4.5-2z" opacity=".75"/>'],
  [/adguard|pihole|pi-hole|firewall|guard/, "#75cd8b", '<path d="M12 1 22 5q0 12-10 18Q2 17 2 5z"/><path d="m6 11 5 5 8-9" fill="none" stroke="#163d34" stroke-width="2"/>'],
  [/cloudflare|cloudflared/, "#ff9b36", '<path d="M2 15a5 5 0 0 1 4-5 7 7 0 0 1 13 2q4 0 4 5H1z"/><path d="M1 15h14l-2-2" stroke="white" fill="none"/>'],
  [/rclone|nextcloud|syncthing|sync|backup/, "#42b6ff", '<path d="M5 18a4 4 0 0 1-1-8 7 7 0 0 1 14 0 4 4 0 0 1 0 8" stroke="currentColor" fill="none" stroke-width="2"/><path d="M6 15l4-5 4 5h-3v6H9v-6zm9-3h2v6h2l-3 4-3-4h2z"/>'],
  [/postgres|maria|sql|redis|influx|mongo|databas/, "#69afff", '<ellipse cx="12" cy="5" rx="9" ry="4"/><path d="M3 8Q12 14 21 8v5q-9 6-18 0zm0 7q9 6 18 0v5q-9 6-18 0z"/>'],
  [/grafana|prometheus|monitor|metrics|stat[s]?$/,"#ff9464",'<path d="M2 20V9h4v11zm6 0V4h4v16zm6 0v-7h3v7zm5 0V1h3v19z"/>'],
  [/unraid/, "#ff693f", '<path d="M2 10v5m4-2v5m4-4v6m4-15v6m4-8v6m4-2v5" stroke="currentColor" stroke-width="2"/>'],
  [/openmediavault|^omv|storage|^nas/, "#65bdf9", '<rect x="2" y="2" width="20" height="20" rx="3"/><path d="M5 7h14M5 12h14M5 17h14" stroke="#fff" stroke-width="4"/><path d="M6 7h2m-2 5h2m-2 5h2" stroke="currentColor" stroke-width="2"/>'],
  [/portainer|docker/, "#4ebaf1", '<path d="m2 6 10-5 10 5-10 5zm0 2 9 5v10l-9-5zm20 0-9 5v10l9-5z"/>'],
  [/frigate|camera/, "#61d5c9", '<path d="M1 4h15v16H1zm16 6 6-5v14l-6-5z"/><circle cx="8.5" cy="12" r="4" fill="#142733"/>'],
  [/wordpress/, "#3babe6", '<circle cx="12" cy="12" r="11"/><text x="12" y="18" font-size="18" text-anchor="middle" font-family="serif" fill="white">W</text>'],
  [/nginx|apache|website|^web|[- ]web$/, "#55d4bd", '<g fill="none" stroke="currentColor" stroke-width="1.6"><circle cx="12" cy="12" r="10"/><ellipse cx="12" cy="12" rx="5" ry="10"/><path d="M2 12h20M4 6h16M4 18h16"/></g>'],
];

function serviceArt(g, x, y, size) {
  const name = g.label.toLowerCase().replaceAll("_","-");
  const match = SERVICE_ART.find(([re]) => re.test(name));
  const ink = match?.[1] || DEVICE_PALETTE[_hash(name) % DEVICE_PALETTE.length];
  const key = iconKey(g.icon);
  const letter = esc(Array.from(g.label)[0]?.toUpperCase() || "?");
  const art = key ? iconPath(key,0,0,ink) : match?.[2] ||
    `<rect x="1" y="1" width="22" height="22" rx="6" opacity=".16"/>
      <text x="12" y="17" text-anchor="middle" font-size="14" font-weight="600">${letter}</text>`;
  return `<g transform="translate(${x} ${y}) scale(${size/24})" color="${ink}" fill="${ink}">${art}</g>`;
}

// Guest panels and drive trays share one rectangle inside the rack ears.
function serverLayout(node, opts, w, h, bays) {
  const units = node.size_u || 1, compact = units === 1;
  const roles = hostInventory(node,opts.nb).map(r => ({...r, mode:node[r.kind+"_display"]}))
    .filter(r => r.mode !== "hidden");
  const panels = roles.filter(r => !compact && r.items.length && r.mode !== "count");
  const x = compact ? 334 : 48, y = compact ? 10 : h<200 ? 48 : 58;
  const area = {x,y,w:w-x-48,h:h-y-10};
  const drives = {...area}, guests = {...area};
  const columns = driveColumns(bays,units,node.drive_columns);
  const rows = bays ? Math.ceil(bays/columns) : 0;
  const position = node.guest_position || (columns <= 2 || area.h<155 ? "right" : "below");
  if (panels.length && bays) {
    const minHeight = rows*24-4;
    const gap = area.h<155 ? 8 : 14;
    if (position === "left" || position === "right" || area.h-minHeight-gap < panels.length*31) {
      drives.w = Math.max(330,Math.min(440,columns*187),columns*26);
      guests.w -= drives.w+gap;
      if (position==="left") drives.x += guests.w+gap;
      else guests.x += drives.w+gap;
    } else {
      drives.h = Math.max(minHeight,Math.min(rows*99,Math.round((area.h-gap)*.55)));
      guests.h -= drives.h+gap;
      if (position==="above") drives.y += guests.h+gap;
      else guests.y += drives.h+gap;
    }
  }
  if (panels.length) {
    const gap = guests.h<120 ? 4 : 8;
    const available = guests.h-gap*(panels.length-1);
    // A small VM group should not reserve half the face when Docker has many entries.
    const weights = panels.map(r=>Math.sqrt(Math.ceil(r.items.length/Math.max(1,Math.floor(guests.w/110)))));
    const share = Math.min(.67,Math.max(.33,weights[0]/(weights[0]+(weights[1]||0))));
    const first = panels.length===1 ? available : available<110 ? Math.floor(available/2) : Math.round(available*share);
    panels.forEach((r,i) => {
      r.area = {...guests,y:guests.y+(i ? first+gap : 0),h:i ? available-first : first};
    });
  }
  return {roles,drives: bays || !panels.length ? drives : null, columns, mid:compact?h/2:y/2};
}

// Fill the panel in reading order. Prefer a single list when every label fits,
// and distribute uneven item counts across rows instead of leaving empty tiles.
function serviceGrid(total,w,h,icons,large,details) {
  const maxCols = Math.max(2,Math.floor((w-6)/(large?135:icons?105:details?174:150)));
  const maxRows = Math.max(1,Math.floor(h/(large?108:icons?85:details?44:32)));
  const capacity = maxCols*maxRows;
  const count = Math.min(total,capacity);
  const more = total>capacity ? total-capacity+1 : 0;
  const cols = icons ? maxCols : Math.ceil(count/maxRows);
  const rows = Math.min(maxRows,Math.ceil(count/cols));
  const stepY = h/rows;
  const slots = [];
  for (let row=0; row<rows; row++) {
    const across = Math.ceil((count-slots.length)/(rows-row));
    const stepX = (w-6)/across;
    for (let col=0; col<across; col++) {
      slots.push({x:9+col*stepX,y:3+row*stepY,w:stepX-6,h:stepY-6});
    }
  }
  return {slots,more};
}

function servicePanel(role, opts) {
  const {x,y,w,h} = role.area;
  const {items,mode,color} = role;
  const icons = (!mode || mode==="icons") && h>=67;
  const details = mode==="details" || (!mode && !icons && h>=44);
  const large = mode==="icons" && icons;
  const {slots,more} = serviceGrid(items.length,w,h,icons,large,details);
  // Use the smallest cell to size the whole group, including a wider last row.
  const {w:minWidth,h:height} = slots[0];
  const spacious = !icons && height>=62 && minWidth>=245;
  const pad = spacious ? Math.min(24,Math.round(minWidth*.055)) : 7;
  const withIp = details ? height>=34 : icons && height>=143 && minWidth>140;
  const size = icons ? Math.min(108,minWidth*.56,height-(withIp?64:42)) :
    spacious ? Math.min(64,Math.round(height*.52),Math.round(minWidth*.16)) : Math.min(24,height-4);
  const font = spacious ? (minWidth>320?20:17) : icons && height>140 ? 17 : 14;
  const ipFont = spacious ? 16 : 13;
  const tiles = slots.map(({x:tx,y:ty,w:width},i)=>{
    const last = more && i===slots.length-1;
    const g = items[i];
    const ip = g.missing ? (opts.nb?"Ikke sett":"Not seen") : g.ip;
    const hint = [...new Set([g.label,ip,g.mac].filter(Boolean))].join(" · ");
    const mid = height/2;
    const showIp = withIp && ip && ip!==g.label;
    const cx = width/2;
    const labelX = icons ? cx : size+pad+(spacious ? 20 : 9);
    const labelY = icons ? mid+size/2+(showIp?1:10) : mid+(showIp?(spacious?-5:-2):6);
    const labelW = width-(icons ? 10 : labelX+pad+14);
    const limit = Math.max(5,Math.floor(labelW/(font*.56)));
    const label = clipped(g.label,limit);
    const status = g.missing ? STATUS_COLOR.stale : STATUS_COLOR[g.status] || STATUS_FALLBACK;
    const content = last
      ? `<text x="${cx}" y="${mid+6}" text-anchor="middle" font-size="${icons?20:15}" font-weight="600" fill="${color}">+${more}</text>`
      : `<title>${esc(hint)}</title>
        ${serviceArt(g,icons?cx-size/2:pad,mid-size/2-(icons?(showIp?19:11):0),size)}
        <svg x="${icons?5:labelX}" width="${labelW}" height="${height}" text-anchor="${icons?"middle":"start"}" fill="#e1ebf4" overflow="hidden">
          <text x="${icons?labelW/2:0}" y="${labelY}" font-size="${font}" font-weight="${spacious?600:500}">${label}</text>
          ${showIp ? `<text x="${icons?labelW/2:0}" y="${labelY+(spacious?24:16)}" font-family="monospace" font-size="${ipFont}" fill="#adc1cf">${clipped(ip,Math.floor(labelW/(ipFont*.62)))}</text>` : ""}
        </svg>
        <circle cx="${width-pad-3}" cy="${icons?11:mid}" r="${spacious?5:3.6}" fill="${status}" stroke="${status}" stroke-width="${spacious?8:0}" stroke-opacity=".14"/>`;
    return `<svg x="${tx}" y="${ty}" width="${width}" height="${height}" overflow="hidden">
      <rect x=".5" y=".5" width="${width-1}" height="${height-1}" rx="6" fill="${last?"#16212b":"#1d2935"}" stroke="${last?color:"#32414f"}" stroke-opacity="${last ? .5 : 1}"/>
      ${content}</svg>`;
  }).join("");
  return `<g data-panel="${role.kind}" transform="translate(${x} ${y})">
    <rect width="${w}" height="${h}" rx="6" fill="#101820"/>
    <rect x="1" y="4" width="3" height="${h-8}" rx="1.5" fill="${color}"/>${tiles}</g>`;
}

function hostPanel(roles, w, mid, compact, opts) {
  const enabled = !opts.edit && opts.tap_action !== "none";
  return roles.map((r,i) => {
    const width = compact ? 106 : 174;
    const x = compact ? 215 : w-48-(roles.length-i)*(width+10)+10;
    const y = compact ? mid-10+(i-(roles.length-1)/2)*25 : mid-16;
    const label = opts.nb ? r.nb : r.en;
    const title = label+" · "+r.items.length;
    const icon = r.kind === "docker" ? "M1 6l8-4 8 4-8 4zM1 6v9l8 4 8-4V6M9 10v9" :
      "M1 3h16v11H1zM9 14v4M5 18h8";
    const ink = r.items.length ? r.color : "#abb9c6";
    const button = enabled && r.items.length > 0;
    return `<g data-host="${r.key}" font-family="Arial,sans-serif"${button ? ` role="button" tabindex="0" aria-haspopup="dialog" aria-label="${title}"` : ""}>
      <title>${title}</title>
      <g transform="translate(${x} ${y})">
        <rect width="${width}" height="${compact?21:32}" rx="6" fill="#121b25" stroke="${ink}" stroke-opacity=".38"/>
        ${compact?"":`<path transform="translate(10 6)" d="${icon}" fill="none" stroke="${ink}" stroke-linejoin="round" stroke-width="1.6"/>`}
        <g font-size="${compact?11:14}" font-weight="600" fill="${ink}">
          <text x="${compact?7:37}" y="${compact?15:21}">${label}</text>
          <text x="${width-(compact?7:button?24:12)}" y="${compact?15:21}" text-anchor="end">${r.items.length}</text>
        </g>
        ${button && !compact?`<path d="M159 12l4 4-4 4" fill="none" stroke="${ink}" stroke-width="1.5"/>`:""}
      </g>
      ${r.area ? servicePanel(r,opts) : ""}
    </g>`;
  }).join("");
}

function serverFace(box, opts, detail, color) {
  const {node, w, inset} = box;
  const finish = faceColor(node, opts);
  const h = box.h - 2 * inset;
  const units = node.size_u || 1;
  const bays = Number.isInteger(node.drive_bays) && node.drive_bays >= 0 && node.drive_bays <= 16
    ? node.drive_bays : 8;
  const compact = units === 1;
  const {roles,drives,columns,mid} = serverLayout(node,opts,w,h,bays);
  const html = hostPanel(roles,w,mid,compact,opts);
  const trays = drives ? driveLayout(bays,units,drives.w,drives.h,columns)
    .map(slot => driveTray(slot,opts,node.id)).join("") : "";
  const labelWidth = compact ? (roles.length ? 126 : 240) : w-144-roles.length*184;
  const ears = [0,1].map(side => {
    const x = side ? w - 18 : 18;
    return `<g transform="translate(${x} 0)">
      <rect x="-15" y="3" width="30" height="${h - 6}" rx="3" fill="#1d242d" stroke="#11171e"/>
      ${[12,h-12].map(y => `<circle cy="${y}" r="4" fill="#0d1117" stroke="#505966"/><path d="M-2 ${y}h4" stroke="#838c95"/>`).join("")}
      ${box.cableSides?.has(side) ? `<rect x="-9" y="${h/2-8}" width="18" height="16" rx="2" stroke="${color}" stroke-width="2" fill="#0a1017"/>` : ""}
    </g>`;
  }).join("");
  return `<svg class="tg-server" y="${box.y + inset}" width="${w}" height="${h}" overflow="hidden">
    <rect x="1" y="1" width="${w-2}" height="${h-2}" rx="5" fill="${finish || "url(#tg-dark)"}" stroke="${color}" stroke-opacity=".65" stroke-width="1.5" stroke-dasharray="${box.suggested ? "6 4" : "none"}"/>
    ${ears}
    ${drives ? `<rect x="${drives.x-4}" y="${drives.y-4}" width="${drives.w+8}" height="${drives.h+8}" rx="4" fill="url(#tg-mesh)" stroke="#414b55"/>
    <g transform="translate(${drives.x} ${drives.y})">${trays}</g>` : ""}
    ${rackIcon(node, 49, mid - 12, faceInk(finish), opts)}
    ${rackLabels(node, 84, mid, labelWidth, opts, false, detail, true)}
    ${html}
  </svg>`;
}

function isServerBox(box) {
  return !box.cells.length && deviceType(box.node) === "server";
}

function rackBoxMarkup(box, opts, preview = false) {
  const { node: n, x, y, w, h, cy, cells } = box;
  const server = isServerBox(box);
  const finish = faceColor(n, opts), ink = faceInk(finish);
  const color = STATUS_COLOR[n.status] || STATUS_FALLBACK;
  const grid = cells
    .map((c) => {
      const info = n.ports?.[c.label];
      const lit = c.links.length > 0 || info?.up != null || info?.wan;
      const label = c.short;
      const active = info?.up ?? c.links.some(n => n.status === "up");
      const stroke = info?.wan ? "#40d7ff" : active ? STATUS_COLOR.up : lit ? STATUS_COLOR[c.links[0]?.status] || STATUS_FALLBACK :
        ink === "#ffffff" ? "#8493a3" : "#52606d";
      const title = [c.label,info?.wan && (info.name || "WAN"),portStatus(info,opts.nb),poeLabel(info,opts.nb),...c.links.map(n=>n.name || n.ip)].filter(Boolean).join(" · ");
      const action = opts.editCables && !preview ? portAction(n.id,c.label,title) : "";
      return `<g data-socket="${esc(c.links.map(n => n.id).join(" "))}"${action}><title>${esc(title)}</title>
      <rect x="${c.x - c.width / 2}" y="${c.y - 8}" width="${c.width}" height="16" rx="1" fill="#17202b" stroke="${stroke}" stroke-width="${lit ? 2 : 1}"/>
      <path d="M${c.x - 4} ${c.y - 5}h8" stroke="${active ? "#63ee8a" : "#525c64"}" stroke-width="2"/>
      <text x="${c.x}" y="${c.y + (c.bottom ? 17 : -10)}" fill="${ink || "#162632"}" font-size="9" text-anchor="middle">${esc(label)}</text>
      ${preview ? poeFrame(n,c) : ""}</g>`;
    })
    .join("");
  const clickable = n.role === "Switch" && !opts.edit && opts.tap_action !== "none";
  const total = n.children?.filter(c=>!c.portMarker).length || 0;
  const detail = n.pending ? (opts.nb ? "Henter portdata…" : "Loading ports…") :
    needsPortAccess(n) ? (opts.nb ? "Porter krever SNMP" : "Ports require SNMP") :
    clickable ? total + (opts.nb ? (total === 1 ? " enhet · Vis" : " enheter · Se alle") :
    (total === 1 ? " device · View" : " devices · View")) : "";
  const face = server ? serverFace(box, opts, detail, color) : `
    <rect x="0" y="${y + box.inset}" width="${w}" height="${h - box.inset * 2}" rx="4" stroke="${color}" stroke-width="1.5" stroke-dasharray="${box.suggested ? "6 4" : "none"}" fill="${finish || "url(#tg-silver)"}"/>
    <rect x="10" y="${cy - 13}" width="4" height="26" rx="2" fill="${color}"/>
    ${rackIcon(n, 18, cy - 12, ink || "#175373", opts)}
    ${rackLabels(n, 47, cy, 120, opts, true, detail)}
    ${opts.show_ports ? grid : ""}`;
  const action = clickable ? ' role="button" tabindex="0" aria-haspopup="dialog"' : linkAction(n,opts);
  const attrs = preview ? "" : ` data-id="${esc(n.id)}"${action}`;
  return `<g class="tg-rackdev"${attrs}>${deviceTitle(n,opts)}${face}</g>`;
}

// Drawn after the cables so the frame stays whole on an occupied socket.
function poeFrame(node, cell) {
  if (!(node.ports?.[cell.label]?.poe ?? cell.links.some(n => n.poe))) return "";
  return `<rect class="tg-poe" x="${cell.x-cell.width/2}" y="${cell.y-8}" width="${cell.width}" height="16" rx="1.5" fill="none" stroke="${POE_COLOR}" stroke-width="2.4" pointer-events="none"/>`;
}

const PORT_HINT_H = 22;

function apPortRow(b, port, index, opts) {
  const n = b.node, info = n.ports[port];
  const label = opts.nb ? "Ingen MAC" : "No MAC";
  const title = [n.name,port,portStatus(info,opts.nb),info.speed,poeLabel(info,opts.nb),label].filter(Boolean).join(" · ");
  const action = opts.editCables ? portAction(n.id,port,title) : "";
  const speed = String(info.speed || "").replace(/bps$/i,"");
  const line = [port,speed || portStatus(info,opts.nb),poeLabel(info,opts.nb)].filter(Boolean).join(" · ");
  const y = b.y + FLANK_H + index * PORT_HINT_H;
  return `<g transform="translate(${b.x+4} ${y})"${action}><title>${esc(title)}</title>
    <rect width="${b.w-8}" height="19" rx="4" fill="#112a36"/>
    <path d="M10 5h12v7h-3v2h-6v-2h-3zM13 5v3m3-3v3m3-3v3" stroke="#55d6ef" fill="none"/>
    <text x="29" y="14" fill="#b9e6f2" font-size="12">${clipped(line,Math.floor((b.w-105)/7))}</text>
    <text x="${b.w-15}" y="14" text-anchor="end" fill="#a4bcc9" font-size="11">${label}</text></g>`;
}

function flankCardMarkup(b, opts) {
  if (isWanEnd(b.node)) {
    return wanEndpoint(b.node,opts,b.side ? b.x+25 : b.x+b.w-25,b.cy,b.side,b.w);
  }
  const finish = faceColor(b.node, opts);
  const n = b.node,
    stroke = b.conflict || b.overflow ? "#ffc442" : STATUS_COLOR[n.status] || STATUS_FALLBACK;
  const detail = b.overflow ? "U" + n.rack_unit + (opts.nb ? " · utenfor rack" : " · outside rack") :
    b.conflict ? "U" + n.rack_unit + (opts.nb ? " · konflikt" : " · conflict") :
    n.access_driver ? "● " + n.access_driver + " · login" :
    n.wanLabel ? [n.wanLabel,n.port].join(" · ") : "";
  const action = n.portMarker ? (opts.editCables ? portAction(n.parent,n.port,n.name) : "") :
    ` data-id="${esc(n.id)}"${linkAction(n,opts)}`;
  const cy = n.portHints?.length ? b.y + FLANK_H / 2 : b.cy;
  return `<g class="tg-node"${action}>${deviceTitle(n,opts)}
    <rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" rx="8" fill="${finish || "#191d23"}" stroke="${stroke}" stroke-width="1.6"/>
    ${rackIcon(n.wanLabel && !n.icon && !n.device_type ? {...n,icon:"cloud"} : n, b.x + 10, cy - 12, faceInk(finish), opts)}
    ${rackLabels(b.h < 50 ? {...n, port:null, speed:null, band:null, link_type:null, location:null} : n, b.x + 43, cy, b.w - 48, opts, false, detail)}
    ${(n.portHints || []).map((port,i)=>apPortRow(b,port,i,opts)).join("")}</g>`;
}

function editableCable({node}) {
  return !!node.port && ["eth","fiber"].includes(node.link_type) && node.discovery !== "stale";
}

function cableEnds({node,parent,linkIds},nb) {
  const name = n => n.entityName || n.name || n.model || n.ip || n.id;
  const shared = linkIds?.length > 1;
  return [name(parent), node.port, shared
    ? linkIds.length + (nb ? " enheter via porten" : " devices via port")
    : name(node), shared ? "" : node.peer_port || ""];
}

// Transparent hit areas overlap on a dense switch. Use the actual distance
// to each segment rather than the order of the SVG elements.
function nearbyCables(cables,x,y,radius) {
  const hits = [];
  cables.forEach((wire,index) => {
    if (!editableCable(wire)) return;
    let distance = Infinity;
    for (const points of [wire.points,...(wire.branches || [])]) {
      for (let i=1;i<points.length;i++) {
        const [a,b] = points[i-1], [c,d] = points[i];
        const dx = c-a, dy = d-b;
        const u = Math.max(0,Math.min(1,((x-a)*dx+(y-b)*dy)/(dx*dx+dy*dy || 1)));
        distance = Math.min(distance,Math.hypot(x-a-u*dx,y-b-u*dy));
      }
    }
    if (distance <= radius) hits.push({index,distance});
  });
  return hits.sort((a,b)=>a.distance-b.distance).map(hit=>hit.index);
}

function renderRack(tree, opts, layout = computeRack(tree, opts)) {
  const { rack: r, rackBoxes, flankBoxes, cables, bbox, bundles } = layout;
  const empty = !rackBoxes.length && !flankBoxes.length;
  const neighbors = renderNeighbors(layout.unlocated, opts, empty);
  if (empty && neighbors && !opts.edit) return neighbors;
  const width = bbox.maxX - bbox.minX,
    height = bbox.maxY - bbox.minY;
  const rows = Array.from(
    { length: r.totalU },
    (_, i) => `<g>
    <rect x="0" y="${i * r.pitch}" width="${r.w}" height="${r.pitch}" fill="none" stroke="#252c36"/>
    <text x="-16" y="${(i + .5) * r.pitch + 4}" fill="#98a9bb" text-anchor="middle" font-size="13">${i + 1}</text>
    <rect x="${r.w + 11}" y="${(i + .5) * r.pitch - 5}" width="9" height="12" rx="2" fill="#0a0e13"/></g>`,
  ).join("");
  const releaseLabel = opts.nb ? "Frigjør" : "Release";
  const reserved = (opts.reserved || []).filter(({slot}) => opts.edit && slot.unit <= r.totalU)
    .map(({id,slot,label}) => `<g class="tg-reservation" data-reservation="${esc(id)}" role="button" tabindex="0"
      aria-haspopup="dialog" aria-label="${releaseLabel} ${esc(label)}" transform="translate(0 ${(slot.unit - 1) * r.pitch})">
      <rect x="8" y="12" width="${r.w - 16}" height="${Math.min(slot.height, r.totalU - slot.unit + 1) * r.pitch - 24}"
        rx="6" fill="#27251e" stroke="#b79a61" stroke-dasharray="3 5"/>
      <text x="30" y="${r.pitch / 2 + 5}" font-size="16" fill="#f4cd88">${clipped(label, 62)}</text>
      <rect x="${r.w - 145}" y="${r.pitch / 2 - 20}" width="116" height="40" rx="6" fill="#443822" stroke="#b79a61"/>
      <text x="${r.w - 87}" y="${r.pitch / 2 + 6}" text-anchor="middle" font-size="16" font-weight="600" fill="#ffe1a1">${releaseLabel}</text>
    </g>`).join("");
  const wires = cables
    .map((wire,index) => {
      const { node, parent, lane, points, linkIds = [], branches = [] } = wire;
      const s = edgeStyle(node, lane, opts);
      const line = points.map((p) => p.join(",")).join(" ");
      const paths = branches.map(path => "M" + path.map(p => p.join(",")).join(" L")).join(" ");
      const fan = paths ? `<path class="tg-branches" d="${paths}" stroke="${esc(s.color)}" stroke-dasharray="3 3" stroke-width="1.6" fill="none"/>` : "";
      const label = node.link_type === "unknown" ? (opts.nb ? "Ukjent port" : "Unknown port") :
        linkIds.length ? linkIds.length + (opts.nb ? " enheter via porten" : " devices via port") : node.name;
      const interactive = opts.editCables && editableCable(wire);
      const title = cableEnds(wire,opts.nb).filter(Boolean).join(" · ");
      const action = interactive ? ` data-wire="${index}" role="button" tabindex="0" aria-haspopup="dialog" aria-label="${opts.nb ? "Rediger kabel" : "Edit cable"} · ${esc(title)}"` : "";
      const plugs = isWanEnd(node) ? [points[0]] : [points[0], points.at(-1)];
      return `<g class="tg-wire" data-from="${esc(parent.id)}" data-to="${esc(node.id)}" data-members="${esc(linkIds.join(" "))}"${action}>
      ${fan}
      <title>${esc([parent.name, node.port, poeLabel(parent.ports?.[node.port],opts.nb), label, mediumLabel(cableMedium(node),opts.nb), node.manual_link && !linkIds.length ? "Manual" : ""].filter(Boolean).join(" · "))}</title>
      <polyline points="${line}" stroke="#11151b" stroke-width="${s.width+2}" fill="none"/>
      <polyline points="${line}" stroke="${esc(s.color)}" stroke-width="${Math.max(2.2,s.width)}" fill="none" stroke-linejoin="round" stroke-dasharray="${s.dash || "none"}"/>
      ${plugs.map(([x, y]) => `<rect x="${x - 4}" y="${y - 4}" width="8" height="8" fill="${esc(s.color)}" stroke="#11151b"/>`).join("")}
      ${node.manual_link ? `<circle cx="${points[0][0]}" cy="${points[0][1]}" r="7" fill="none" stroke="white" stroke-width="1.6"/>` : ""}
      ${interactive ? `<path class="tg-hit" d="M${points.map(p=>p.join(",")).join(" L")} ${paths}" vector-effect="non-scaling-stroke"/>` : ""}</g>`;
    })
    .join("");
  return `<svg class="tg-svg tg-elevation ${opts.edit ? "tg-edit" : ""}" viewBox="${bbox.minX} ${bbox.minY} ${width} ${height}" style="min-width:${Math.round(width * 0.73)}px">
    <defs>
      <linearGradient id="tg-silver" x2="0" y2="100%"><stop stop-color="#f1f4f7"/><stop offset="1" stop-color="#bec8d2"/></linearGradient>
      <linearGradient id="tg-dark" x2="0" y2="100%"><stop stop-color="#2c323a"/><stop offset="1" stop-color="#1e242b"/></linearGradient>
      <linearGradient id="tg-tray" x2="0" y2="100%"><stop stop-color="#39434e"/><stop offset="1" stop-color="#242c35"/></linearGradient>
      <pattern id="tg-vent" width="10" height="8" patternUnits="userSpaceOnUse"><rect width="10" height="8" fill="#222b33"/><path d="M1 2h3m2 4h3" stroke="#0c1116" stroke-width="2.6" stroke-linecap="round"/></pattern>
      <pattern id="tg-mesh" width="8" height="8" patternUnits="userSpaceOnUse"><rect width="8" height="8" fill="#192128"/><circle cx="2" cy="2" r="1.5" fill="#090e13"/><circle cx="6" cy="6" r="1.5" fill="#090e13"/></pattern>
    </defs>
    <g class="tg-rack" data-totalu="${r.totalU}">
      <rect class="tg-rail" x="-32" y="-12" width="${r.w + 64}" height="${r.h + 24}" rx="6" fill="#1b222b" stroke="#46505d"/>
      <rect width="${r.w}" height="${r.h}" fill="#0e1217"/>
      ${rows}
      ${reserved}
    </g>
    ${rackBoxes.map((b) => rackBoxMarkup(b, opts)).join("")}
    <g class="tg-cables">${wires}</g>
    ${opts.show_ports ? rackBoxes.map(b => b.cells.map(c => poeFrame(b.node,c)).join("")).join("") : ""}
    ${bundles.map(({x,cy,w,cell,groups,key,expanded}) => `
      <g class="tg-bundle" data-bundle="${esc(key)}" data-socket="${esc(groups.map(g => g.node.id).join(" "))}" role="button" tabindex="0" aria-expanded="${expanded ? "true" : "false"}">
        <title>${esc(groups.map(({node:n}) => [n.name || n.mac, n.ip].filter(Boolean).join(" · ")).join("\n"))}</title>
        <rect x="${x}" y="${cy-26}" width="${w}" height="52" fill="#202933" stroke="#7997ad" rx="8"/>
        <text x="${x+13}" y="${cy-4}" font-size="14" font-weight="700" fill="#eef7ff">${esc(cell.label)}</text>
        <text x="${x+13}" y="${cy+14}" font-size="12" fill="#b7cbe1">${groups.length} ${opts.nb ? "enheter via porten" : "devices via port"}</text>
        <text x="${x+w-25}" y="${cy+6}" font-size="21" fill="#5ddaf7">${expanded ? "−" : "+"}</text>
      </g>`).join("")}
    ${flankBoxes.map((b) => flankCardMarkup(b, opts)).join("")}
    <g class="tg-guide" pointer-events="none"></g>
  </svg>${neighbors}`;
}

// Docker often embeds the four IPv4 octets after 02:42. Never filter by
// subnet alone, and never remove a parent with visible downstream devices.
function dockerMatch(node, peers) {
  const octets = String(node.ip || node.last_ip || "").split(".");
  if (octets.length !== 4 || !octets.every((v) => /^\d{1,3}$/.test(v) && Number(v) <= 255)) return false;
  const encoded = octets.map((v) => Number(v).toString(16).padStart(2, "0")).join(":");
  const mac = String(node.mac || "").toLowerCase().replaceAll("-", ":");
  if (mac === "02:42:" + encoded) return true;
  // A cached address may have changed since the container was created.
  const prefix = "02:42:" + encoded.slice(0, 9);
  if (!mac.startsWith(prefix) || !/^[0-9a-f]{2}$/.test(mac.slice(prefix.length)) ||
      node.rack_unit || !node.observed_via?.length ||
      !node.observed_via.every(v => ["ARP", "Router ARP", "Lease"].includes(v))) return false;
  if ((!node.parent || node.parent === "wan") && node.link_type === "unknown" && !node.port) return true;
  // For a measured port require multiple exact Docker matches on that very
  // port and prefix. Never infer a container from a shared jack alone.
  if (!peers || !node.port || node.link_type !== "eth" || node.role ||
      (node.name && node.name !== node.mac && node.name !== node.ip)) return false;
  const matches = new Set();
  for (const peer of peers) {
    if (peer === node || peer.port !== node.port || peer.link_type !== "eth" ||
        peer.is_vm != null || peer.manual_link || peer.access_driver || peer.children?.length) continue;
    const other = String(peer.mac || "").toLowerCase().replaceAll("-", ":");
    if (other !== mac && other.startsWith(prefix) && dockerMatch(peer)) matches.add(other);
    if (matches.size >= 2) return true;
  }
  return false;
}

// Switch forwarding tables report VM NICs as Ethernet. Use known virtual
// NIC prefixes, never a shared switch port, hostname or local bit alone.
const VM_PREFIXES = new Set([
  "525400", "000c29", "005056", "001c14", "000569", "00155d", "080027", "00163e",
]);

function vmMatch(node) {
  if (node.guestKind === "docker") return false;
  if (node.link_type === "virt") return true;
  if (node.is_vm != null) return node.is_vm;
  if (node.manual_link || node.access_driver || node.pending || node.children?.length ||
      ["Switch", "Router", "Access point"].includes(node.role)) return false;
  const mac = String(node.mac || "").replace(/[:.-]/g, "").toLowerCase();
  return /^[0-9a-f]{12}$/.test(mac) && VM_PREFIXES.has(mac.slice(0, 6));
}

function editorFields(node, {mounted, vm, manual, kind, hasGrid}) {
  const draft = {
    ...node,
    manual_link: manual,
    is_vm: vm === undefined ? node.is_vm : vm ? vm === "yes" : null,
    link_type: manual ? kind : node.link_type,
  };
  const suggested = suggestedType(draft);
  const type = iconKey(node.device_type) || suggested;
  const virtual = !!node.guestKind || vmMatch(draft) || type === "vm";
  const network = ["switch","router","ap"].includes(type) ||
    (type === "unknown" && (!!node.port_count || !!node.children?.some(c => c.port && ["eth","fiber"].includes(c.link_type))));
  const inRack = mounted && !virtual;
  return {
    suggested, type,
    entity: node.role !== "Switch" && Object.hasOwn(ENTITY_DOMAINS,type),
    inRack, canMount: !virtual,
    location: !virtual && LOCATION_TYPES.has(type),
    hosts: type === "server" && !node.guestKind,
    bays: inRack && type === "server" && !hasGrid,
    color: !virtual && (inRack || network || type === "server" || !!node.face_color),
    count: inRack && network,
    wired: manual && ["eth","fiber"].includes(kind),
  };
}

function assignableGuest(node, hostId) {
  return node.id !== hostId && !node.children?.length && !node.manual_link && !node.pending &&
    !node.access_driver && !node.vm_host && !node.docker_host && node.link_type !== "virt" &&
    !["Switch","Router","Access point"].includes(node.role);
}

// Build choices from the complete subscription, before either visibility filter.
function guestChoices(tree, hostId, links) {
  const entries = flatten(tree,true);
  const host = entries.find(e => e.node.id === hostId);
  const saved = links[hostId] || {};
  const owners = new Map();
  for (const [owner,items] of Object.entries(links)) {
    for (const id of Object.keys(items)) owners.set(id,owner);
  }
  const choices = new Map();
  for (const {node,parent} of entries) {
    const id = node.id;
    const detected = node.link_type === "virt" && parent.id === hostId;
    const owner = owners.get(id);
    if (!detected && !saved[id] && (!assignableGuest(node,hostId) || links[id])) continue;
    const guess = detected || vmMatch(node) || node.device_type === "vm" ? "vm" :
      node.is_vm == null && dockerMatch(node,parent.children) ? "docker" : null;
    const shared = !!node.port && parent === host?.parent && node.port === host.node.port;
    const name = node.name === node.mac && node.ip ? node.ip : node.name || node.ip || node.mac || id;
    const detail = [node.ip || node.last_ip,node.mac].filter(v => v && v !== name).join(" · ");
    const other = owner && owner !== hostId ? entries.find(e => e.node.id === owner)?.node.name || owner : null;
    choices.set(id,{id,name,detail,guess,shared,detected,manual:node.manual_link,other});
  }
  for (const id of Object.keys(saved)) {
    if (!choices.has(id)) choices.set(id,{id,name:id,missing:true});
  }
  return [...choices.values()].sort((a,b) => Number(!!b.shared)-Number(!!a.shared) || a.name.localeCompare(b.name));
}

function setupDockerLogin(ssh, hass, node, entryId, t) {
  const get = query => ssh.querySelector(query);
  const auto = get("[data-auto]"), manual = get("section"), status = get("[role=status]");
  const user = get("[data-login]"), port = get("[data-ssh-port]");
  const verify = get("[data-verify]"), confirm = get("[data-confirm]");
  const auth = get("[data-auth]"), password = get("[data-password]");
  const messages = {
    connected:t("Verten er allerede tilkoblet. Den eksisterende nøkkelen er beholdt.","Already connected. The current key was kept."),
    auth:t("SSH avviste innloggingen. Kontroller brukernavn og passord eller bruk manuelt oppsett.","SSH rejected the login. Check your credentials or use manual setup."),
    username:t("Kontroller SSH-brukernavnet.","Check the SSH username."),
    expired:t("Hent fingeravtrykket på nytt.","Get the fingerprint again."),
    host_changed:t("Verten er endret. Kontroller serveren før du prøver igjen.","The host changed. Check the server before retrying."),
    docker_access:t("Brukeren må kunne kjøre Docker og xargs uten sudo.","This account needs access to Docker and xargs without sudo."),
    sftp:t("Kunne ikke skrive nøkkelen via SFTP. Sjekk tilgang eller bruk manuelt oppsett.","Unable to write the key via SFTP. Check permissions or use manual setup."),
    unsafe_file:t("Kontroller .ssh og authorized_keys på serveren.","Check .ssh and authorized_keys on the server."),
    key_conflict:t("Nøkkelen finnes med andre rettigheter. Kontroller authorized_keys.","Key already present with different permissions. Check authorized_keys."),
    verify:t("Nøkkeltesten feilet. Kontroller SSH- og Docker-tilgangen.","Key verification failed. Check SSH and Docker access."),
    check_keys:t("Kontroller authorized_keys på serveren. Endringen kunne ikke bekreftes.","Check authorized_keys on the server. The change could not be verified."),
    save:t("Kunne ikke lagre tilkoblingen.","Could not save the connection.")
  };
  let challenge, generation = 0;
  function reset() {
    generation++;
    challenge = null;
    password.value = "";
    verify.hidden = auth.hidden = true;
    confirm.checked = false;
  }
  user.oninput = port.oninput = reset;
  confirm.onchange = () => {
    auth.hidden = !confirm.checked;
    if (!confirm.checked) password.value = "";
    else password.focus();
  };
  for (const details of [ssh, ssh.closest("[data-guests]")]) {
    details.addEventListener("toggle", () => { if (!details.open) reset(); });
  }
  ssh.addEventListener("keydown", ev => {
    if (ev.key === "Enter" && ev.target.tagName === "INPUT") ev.preventDefault();
  });
  return async action => {
    if (action === "prepare") {
      auto.hidden = true;
      reset();
      return false;
    }
    if (!["password","probe","install"].includes(action)) return false;
    manual.hidden = true;
    if (!window.isSecureContext) {
      status.textContent = t("Åpne Home Assistant via HTTPS for å bruke passord, eller velg manuelt oppsett.","Open Home Assistant over HTTPS to use a password, or use manual setup.");
      return true;
    }
    if (action === "password") {
      reset();
      auto.hidden = false;
      status.textContent = "";
      user.focus();
      return true;
    }
    const data = {action,node_id:node.id};
    if (entryId) data.entry_id = entryId;
    if (action === "probe") {
      reset();
      data.username = user.value.trim();
      data.port = Number(port.value);
      if (!data.username || !Number.isInteger(data.port) || data.port < 1 || data.port > 65535) {
        status.textContent = t("Kontroller brukernavn og port.","Check username and port.");
        return true;
      }
    } else {
      if (!challenge || !confirm.checked || !password.value) {
        status.textContent = t("Bekreft fingeravtrykket og skriv inn passordet.","Verify the fingerprint and enter your password.");
        return true;
      }
      Object.assign(data,{challenge,confirmed:true,password:password.value});
      reset();
    }
    const request = generation;
    user.disabled = port.disabled = true;
    try {
      const result = await hass.callApi("POST","topograph/docker_setup",data);
      if (request !== generation) return true;
      if (result.error) {
        status.textContent = messages[result.error] || t("Kontroller SSH-adresse og port.","Check the SSH host and port.");
      } else if (action === "probe") {
        challenge = result.challenge;
        get("[data-target]").textContent = data.username+"@"+result.ip+" · "+data.port;
        get("[data-fingerprint]").textContent = result.algorithm+" · "+result.fingerprint;
        const keyType = ({"ssh-ed25519":"ed25519","ssh-rsa":"rsa"})[result.algorithm] ||
          (result.algorithm.startsWith("ecdsa-") ? "ecdsa" : "*");
        get("[data-how]").textContent = "ssh-keygen -lf /etc/ssh/ssh_host_"+keyType+"_key.pub";
        status.textContent = "";
        verify.hidden = false;
      } else {
        auto.hidden = true;
        status.textContent = t("Tilkoblet","Connected")+" · "+result.endpoints+" IPv4";
      }
    } finally {
      delete data.password;
      user.disabled = port.disabled = false;
    }
    return true;
  };
}

function guestEditor(form, tree, hostId, links, nb, refresh) {
  const t = (no,en) => nb ? no : en;
  const saved = links?.[hostId] || {};
  const draft = new Map(Object.entries(saved));
  const sections = [...form.querySelectorAll("[data-guests]")];
  let choices;
  function paint(section) {
    const kind = section.dataset.guests;
    const query = section.querySelector("input[type=search]").value.toLowerCase().trim();
    const all = section.querySelector("[data-all]").checked;
    const list = section.querySelector("[data-list]");
    const rows = [];
    let total = 0;
    for (const c of choices) {
      const assigned = c.detected ? "vm" : draft.get(c.id);
      if (assigned && assigned !== kind) continue;
      if (assigned) total++;
      if (!assigned && !all && !query && c.guess !== kind) continue;
      if (query && ![c.name,c.detail,c.id].join(" ").toLowerCase().includes(query)) continue;
      const note = c.detected ? (c.manual ? t("Manuell kabling","Manual cable") : t("Automatisk","Automatic")) :
        c.missing ? t("Ikke sett i siste søk","Not seen in latest scan") :
        c.other ? t("Tildelt ","Assigned to ") + c.other :
        c.shared ? t("Samme switchport","Same switch port") : "";
      const label = [c.detail,note].filter(Boolean).join(" · ");
      rows.push(`<label class="tg-pin"><input type="checkbox" data-guest="${esc(c.id)}"
        ${assigned ? "checked" : ""} ${c.detected || c.other ? "disabled" : ""}/>
        <span>${esc(c.name)}${label ? `<small>${esc(label)}</small>` : ""}</span></label>`);
    }
    section.querySelector("summary span").textContent = String(total);
    list.innerHTML = rows.join("") || `<small>${t("Ingen treff. Søk eller vis andre enheter.","No matches. Search or show other devices.")}</small>`;
  }
  for (const section of sections) {
    const search = section.querySelector("input[type=search]");
    search.oninput = () => paint(section);
    search.onkeydown = ev => { if (ev.key === "Enter") ev.preventDefault(); };
    section.onchange = ev => {
      const id = ev.target.dataset.guest;
      if (!id) { if (ev.target.hasAttribute("data-all")) paint(section); return; }
      if (ev.target.checked) draft.set(id,section.dataset.guests);
      else draft.delete(id);
      refresh();
      for (const s of sections) if (!s.hidden) paint(s);
      const next = [...section.querySelectorAll("[data-guest]")].find(el => el.dataset.guest === id);
      (next || search).focus({preventScroll:true});
    };
  }
  return {
    get assignments() { return Object.fromEntries(draft); },
    update(enabled) {
      for (const section of sections) {
        const active = enabled && !!links && form.elements[section.dataset.guests+"_host"].checked;
        if (active && section.hidden) {
          choices ??= guestChoices(tree,hostId,links);
          paint(section);
        }
        section.hidden = !active;
      }
    },
    changes() {
      const patch = Object.create(null);
      for (const id of new Set([...Object.keys(saved),...draft.keys()])) {
        const kind = draft.get(id);
        if (kind !== saved[id] && (!kind || form.elements[kind+"_host"].matches(":enabled:checked"))) {
          patch[id] = kind || null;
        }
      }
      return patch;
    },
  };
}

// Reparent on a display copy. The source tree keeps the measured port for
// editing, unplugged hosts and removal of an assignment.
function withGuests(tree, links, preview) {
  if (!links || !Object.keys(links).length) return tree;
  const index = new Map();
  function clone(node, parent) {
    const copy = {...node};
    index.set(copy.id,{node:copy,parent});
    copy.children = (node.children || []).map(child => clone(child,copy));
    return copy;
  }
  const root = clone(tree);
  for (const [hostId,guests] of Object.entries(links)) {
    const host = index.get(hostId)?.node;
    if (host && preview?.id === hostId) Object.assign(host,preview);
    if (!host || deviceType(host) !== "server") continue;
    for (const [id,kind] of Object.entries(guests)) {
      const entry = index.get(id);
      if (!entry && host[kind+"_host"]) {
        (host.missingGuests ??= []).push({id,guestKind:kind,missing:true});
        continue;
      }
      if (!host[kind+"_host"] || !entry?.parent || !assignableGuest(entry.node,hostId)) continue;
      const {node,parent} = entry;
      parent.children = parent.children.filter(n => n !== node);
      Object.assign(node,{parent:hostId,port:null,peer_port:null,speed:null,rack_unit:null,
        link_type:"virt",guestKind:kind});
      host.children.push(node);
    }
  }
  return root;
}

function portAction(owner,port,title) {
  return ` data-jack="${esc(port)}" data-owner="${esc(owner)}" role="button" tabindex="0" aria-haspopup="dialog" aria-label="${esc(title)}"`;
}

function portStatus(info,nb) {
  if (info?.up === true) return nb ? "Link oppe" : "Link up";
  if (info?.up === false) return nb ? "Link nede" : "Link down";
  return info?.route ? (nb ? "Aktiv rute" : "Active route") : "";
}

function poeNumber(watts,nb) {
  return watts.toLocaleString(nb ? "nb-NO" : "en",{maximumFractionDigits:1});
}

function poeLabel(info,nb) {
  if (info?.poe !== true) return "";
  return Number.isFinite(info.poe_watts) ? "PoE " + poeNumber(info.poe_watts,nb) + " W" : "PoE";
}

function portMarkers(node,nb,portHints) {
  const markers = [];
  const ap = node.role === "Access point" || deviceType(node) === "ap";
  for (const [port,info] of Object.entries(node.ports || {})) {
    const matches = p => p === port || (info.slot && p === info.slot);
    if (info.logical || (!info.wan && (!info.up || info.learned)) || matches(node.peer_port) ||
        node.children?.some(c=>matches(c.port) && c.link_type !== "wifi" && c.link_type !== "virt")) continue;
    // A live AP jack may be the uplink itself. Only annotate distinct ports.
    if (ap && !info.wan) {
      if (node.peer_port || node.link_type === "wifi") portHints.push(port);
      continue;
    }
    const label = info.wan ? info.name || (nb ? "Internett" : "Internet") : (nb ? "Ukjent enhet" : "Unknown device");
    const speed = String(info.speed || "").replace(/bps$/i,"");
    markers.push({id:`:port:${node.id}/${port}`, parent:node.id,port,portMarker:true,
      name:label,device_type:info.wan ? "cloud" : "unknown",icon:info.wan ? "cloud" : "unknown",
      model:[info.wan && "WAN",info.vlan && "VLAN "+info.vlan,portStatus(info,nb),poeLabel(info,nb)].filter(Boolean).join(" · "),
      link_type:"eth",medium:info.medium,medium_override:info.medium_override,speed,
      status:info.up === false ? "down" : info.up || info.route ? "up" : null,children:[]});
  }
  return markers;
}

function visibleTree(tree, opts) {
  let docker = 0, vms = 0;
  function visit(node) {
    const children = [];
    for (const child of node.children || []) {
      if (!opts.show_docker && child.guestKind === "docker") {
        docker++;
        continue;
      }
      if (!opts.show_virtual && vmMatch(child) && (child.link_type === "virt" || !child.children?.length)) {
        vms++;
        continue;
      }
      const item = visit(child);
      if (!opts.show_docker && item.is_vm == null && item.link_type !== "virt" &&
          !item.children.length && !item.manual_link && !item.access_driver && dockerMatch(item, node.children)) {
        docker++;
        continue;
      }
      if (!opts.show_unconfirmed && item.status !== "up" && !item.port && !item.pending &&
          !item.manual_link && !item.rack_unit && !item.children.length &&
          (item.link_type === "unknown" || item.discovery === "stale")) continue;
      children.push(item);
    }
    const copy = { ...node, children };
    if (node.ports) {
      for (const c of children) {
        const info = node.ports[c.port];
        if (info?.wan && ["eth","fiber"].includes(c.link_type) && c.discovery !== "stale") {
          c.wanLabel = info.name || "WAN";
        }
        // A shared port does not show which of its devices draws the power.
        if (info?.poe && ["eth","fiber"].includes(c.link_type) && c.discovery !== "stale" &&
            node.children.filter(d => d.port === c.port).length === 1) {
          c.poeLabel = poeLabel(info,opts.nb);
        }
      }
      const portHints = [];
      children.push(...portMarkers(node,opts.nb,portHints));
      if (portHints.length) copy.portHints = portHints;
    }
    // Localize only the rendering copy. Preserve the discovered name for
    // diagnostics and never save the translation as a manual override.
    if (node.product === "verisure-cu2" && node.name_from_vendor && deviceType(node) === "alarm") {
      copy.hostname = node.name;
      copy.name = opts.nb ? "Verisure alarmsentral" : "Verisure alarm panel";
    }
    // Keep host inventory separate from independently filtered map nodes.
    const guests = (node.children || []).filter(c => c.link_type === "virt");
    if (guests.length || node.missingGuests) copy.hostGuests = guests.concat(node.missingGuests || []);
    if (node.children?.some(c => c.link_type === "virt" && !c.manual_link && !c.guestKind)) {
      copy.autoHost = true;
    }
    return copy;
  }
  return { tree: visit(withGuests(tree,opts.guestLinks,opts.hostPreview)), docker, vms };
}

function renderGraph(tree, opts) {
  const view = visibleTree(tree, opts).tree;
  return opts.layout === "rack" ? renderRack(view, opts) : renderTopology(view, opts);
}

function wanSummary(nodes,opts) {
  const nb = opts.nb;
  const items = [];
  for (const n of nodes) {
    for (const [port,info] of Object.entries(n.ports || {})) {
      if (!info.wan && !(info.egress && !info.mode) && !(opts.edit && info.mode)) continue;
      if (info.wan && n.children?.some(child => child.port === port && isWanEnd(child))) continue;
      const label = info.wan ? info.name || (nb ? "Internett" : "Internet") :
        info.mode === "lan" ? "LAN" : (nb ? "Rute ut" : "Egress");
      const origin = [n.name || n.model || n.ip || n.id,port,info.vlan && "VLAN "+info.vlan].filter(Boolean).join(" · ");
      const status = portStatus(info,nb) || (nb ? "Ukjent status" : "Status unknown");
      const color = info.up === false ? STATUS_COLOR.down : info.up || info.route ? STATUS_COLOR.up : STATUS_FALLBACK;
      const cloud = info.wan ? `<svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24">${iconPath("cloud",0,0)}</svg>` : "";
      items.push(`<button type="button" ${opts.editCables ? `data-owner="${esc(n.id)}" data-jack="${esc(port)}"` : "disabled"}>
        ${cloud}<b>${esc(label)}</b><span>${esc(origin)}</span><i style="background:${color}"></i><span>${status}</span></button>`);
    }
  }
  if (opts.editCables && opts.edit && nodes.length) items.push(`<button type="button" data-add-wan>+ WAN</button>`);
  return items.length ? `<div class="tg-wan">${items.join("")}</div>` : "";
}

function rackLegend(opts) {
  if (!opts.show_legend) return "";
  const t = (no,en) => opts.nb ? no : en;
  const item = (symbol,label) => `<span><svg aria-hidden="true" width="28" height="14" viewBox="0 0 28 14">${symbol}</svg>${label}</span>`;
  const frame = (color,label) => item(`<rect x="5" y="1.5" width="18" height="11" rx="3" fill="none" stroke="${color}" stroke-width="2"/>`,label);
  const line = (style,label) => item(`<path d="M0 7H28" stroke="${esc(style.color)}" stroke-width="${style.width}" stroke-dasharray="${style.dash || "none"}"/>`,label);
  const palette = (colors,label) => {
    const sample = colors.slice(0,6);
    const width = 28 / sample.length;
    return item(sample.map((color,i) => `<rect x="${i*width}" y="5.5" width="${width}" height="3" fill="${esc(color)}"/>`).join(""),label);
  };
  const status = [
    frame(STATUS_COLOR.up,t("Aktiv","Online")),
    frame(STATUS_COLOR.down,t("Frakoblet","Offline")),
    frame(STATUS_COLOR.warn,t("Sist sett","Last seen")),
    frame(STATUS_FALLBACK,t("Ukjent","Unknown")),
  ];
  const links = [];
  let color = null;
  if (opts.cable_style === "status") {
    links.push(palette([STATUS_COLOR.up,STATUS_COLOR.down,STATUS_COLOR.warn,STATUS_FALLBACK],t("Følger status","By status")));
    color = "currentColor";
  } else if (opts.cable_style === "per-device") {
    links.push(palette(DEVICE_PALETTE,t("Farge per enhet","Colour per device")));
    color = "currentColor";
  }
  const colors = ethernetColors(opts);
  links.push(color ? line({color,width:2},"Ethernet") :
    palette(colors,colors.length > 1 ? t("Ethernet · vekslende","Ethernet · alternating") : "Ethernet"));
  for (const [kind,label] of [["fiber","Fiber"],["dac","DAC"],["wifi","Wi-Fi"],["virt",t("Virtuell","Virtual")]]) {
    const style = LINK_STYLE[kind];
    links.push(line({...style,color:color || style.color},label));
  }
  links.push(
    ...(!color ? [line(LINK_STYLE.unspecified,mediumLabel("unknown",opts.nb))] : []),
    line(LAST_PORT_STYLE,t("Siste kjente port","Last known port")),
    line(INFERRED_STYLE,t("Antatt, ukjent port","Inferred, unknown port")),
    item('<circle cx="14" cy="7" r="5" fill="none" stroke="currentColor" stroke-width="1.6"/>',t("Manuell","Manual")),
    ...(opts.layout === "rack" && opts.show_ports ? [item(`<rect x="2" y="1.5" width="11" height="11" rx="1.5" fill="#17202b" stroke="${POE_COLOR}" stroke-width="2.4"/><path transform="translate(22 7)" d="${POE_BOLT}" fill="${POE_COLOR}"/>`,t("Gir strøm (PoE)","Delivers power (PoE)"))] : []),
  );
  return `<div class="tg-key" role="group" aria-label="${t("Tegnforklaring","Legend")}">
    <div><strong>${t("Rammer","Borders")}</strong>${status.join("")}</div>
    <div><strong>${t("Forbindelser","Connections")}</strong>${links.join("")}</div>
  </div>`;
}

function mapSummary(mapped, {unlocated, docker, vms, suggested, canEdit, edit, nb, placementHint}) {
  const t = (no, en) => nb ? no : en;
  const online = mapped.filter(n => n.status === "up").length;
  const wired = mapped.filter(n => n.port && ["eth","fiber"].includes(n.link_type) && n.discovery !== "stale").length;
  const hidden = [
    docker && `<span title="${t("Mulige Docker-containere", "Likely Docker containers")}"><b>${docker}</b> Docker</span>`,
    vms && `<span><b>${vms}</b> ${vms === 1 ? "VM" : t("VM-er", "VMs")}</span>`,
  ].filter(Boolean).join(" · ");
  const tips = [
    suggested && `<span class="tg-proposal">${t("Foreslått", "Suggested")}<span> ${t("plassering", "placement")}</span></span>`,
    edit && canEdit && !placementHint && `<span>${t("Dra for å flytte · Trykk for å redigere", "Drag to move · Tap to edit")}</span>`,
  ].filter(Boolean).join("");
  const action = edit ? t("Ferdig", "Done") : t("Rediger rack", "Edit rack");
  return `<div class="tg-counts">
      <span><b>${mapped.length}</b> ${t("på kartet", "on map")}</span>
      <span class="tg-online"><b>${online}</b> ${t("aktive", "online")}</span>
      <span><b>${wired}</b> ${t("med port", "with port")}</span>
      ${unlocated ? `<span><b>${unlocated}</b> ${t("uten kjent tilkobling", "connection unknown")}</span>` : ""}
      ${hidden ? `<span class="tg-hidden-count">${t("Skjult", "Hidden")} ${hidden}</span>` : ""}
    </div>
    ${tips ? `<div class="tg-tips">${tips}</div>` : ""}
    ${canEdit ? `<button type="button" data-toggle>
      <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" stroke-linecap="round">
        <path d="${edit ? "M4 12l5 5L20 6" : "M4 16 16 4l4 4L8 20H4z M13 7l4 4"}"/>
      </svg>${action}</button>` : ""}`;
}

const STYLES = `
  :host { display: block; }
  ha-card { padding: 8px 8px 4px; overflow: hidden; }
  .tg-wrap { width: 100%; }
  .tg-neighbors { padding: 6px; }
  .tg-neighbors summary { font-size: 14px; cursor: pointer; padding: 8px 4px; }
  .tg-neighbors .tg-hint { padding: 0 4px 12px; }
  .tg-grid { display: grid; gap: 8px; grid-template-columns: repeat(auto-fit,minmax(min(175px,100%),1fr)); }
  .tg-neighbor { border: 1px solid var(--divider-color,#80808055); border-radius: 10px;
    padding: 10px 12px; font-size: 13px; line-height: 1.5; overflow-wrap: anywhere; }
  .tg-neighbor strong { display: block; margin: 5px 0; font-size: 15px; }
  .tg-meta { display: flex; justify-content: space-between; color: var(--primary-color,#2699cf); }
  .tg-meta, .tg-neighbor small { font-size: 12px; }
  .tg-neighbor strong svg { vertical-align:middle; margin-right:6px; }
  .tg-neighbor small { color: var(--secondary-text-color,#9aa0a6); }
  .tg-svg { width: 100%; height: auto; display: block; }
  .tg-name { fill: var(--primary-text-color,#e8eaed); font-size: 13px; font-weight: 600; }
  .tg-sub { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-legend { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-devname { fill: var(--primary-text-color,#e8eaed); font-size: 13px; font-weight: 600; }
  .tg-devsub { fill: var(--secondary-text-color,#9aa0a6); font-size: 11px; }
  .tg-ulabel { fill: var(--secondary-text-color,#9aa0a6); font-size: 9px; }
  .tg-wrap { overflow: auto; }
  .tg-wrap.rack { background: #191c20; color: #c1d0dc; border-radius: 9px; }
  .tg-edit [data-id] { touch-action: none; user-select: none; -webkit-user-select: none; }
  .tg-cables { pointer-events:none; }
  .tg-elevation .tg-wan-end { --primary-text-color:#eff7ff; --secondary-text-color:#b1c6d9; }
  .tg-wan-end:is(:hover,:focus-visible) .tg-cloud { stroke:#c1f3ff; fill:#18526a; }
  [data-jack] { cursor:pointer; }
  g[data-jack]:is(:hover,:focus-visible) > rect:first-of-type { stroke:#65e8ff; stroke-width:2.5; }
  .tg-wan { display:flex; flex-wrap:wrap; gap:6px; margin:6px 0; }
  .tg-wan button { display:flex; align-items:center; gap:5px 10px; flex-wrap:wrap; font-size:12px;
    background:#17242f; border:1px solid #354857; padding:7px 10px; color:#b9cad9; max-width:100%; overflow-wrap:anywhere; }
  .tg-wan button:enabled:hover { border-color:#40d7ff; }
  .tg-wan button:disabled { cursor:default; }
  .tg-wan i { width:8px; height:8px; border-radius:50%; }
  .tg-wan b, .tg-wan [data-add-wan] { color:#75e1ff; }
  .tg-wire-editor .tg-port-field { display:grid; grid-template-columns:minmax(0,1fr); border:0; padding:0; gap:5px; margin-top:14px; cursor:default; background:none; }
  .tg-wire-editor .tg-port-field[hidden] { display:none; }
  .tg-port-field :is(input,select) { box-sizing:border-box; margin:0; width:100%; max-width:none; padding:10px; }
  .tg-port-readout { margin:14px 0; padding:12px; background:#111a23; border-radius:9px; color:#bfeaff;
    overflow-wrap:anywhere; line-height:1.55; }
  .tg-hit { fill:none; stroke:transparent; stroke-width:13; pointer-events:stroke; cursor:pointer; }
  @media (pointer:coarse) { .tg-hit { stroke-width:23; } }
  .tg-wire:is(.tg-selected,:focus-visible) { outline:none; }
  .tg-wire:is(.tg-selected,:focus-visible) rect { stroke:#fff; stroke-width:1.5; }
  .tg-wire:is(.tg-selected,:focus-visible) polyline:nth-of-type(2) { stroke-width:4; }
  .tg-key { display:flex; flex-wrap:wrap; gap:7px 28px; margin:4px 0; padding:10px 14px;
    color:#e3ebf3; background:#1c232c; border-radius:8px; font-size:13px; line-height:1.4; }
  .tg-key div,.tg-key span { display:flex; align-items:center; gap:6px; }
  .tg-key div { flex-wrap:wrap; gap:6px 16px; }
  .tg-key strong { color:#b3c3d4; font-weight:600; min-width:90px; }
  .tg-key svg { flex:none; }
  @container (max-width:650px) {
    .tg-key { gap:10px; padding:10px; font-size:12px; }
    .tg-key strong { flex-basis:100%; }
    .tg-key div { gap:5px 12px; }
  }
  .tg-status, .tg-loading, .tg-hint, .tg-access details, .tg-access .tg-port-info { font-size:13px; padding:6px 10px; line-height:1.6; }
  .tg-status:empty, .tg-loading:empty {display:none;}
  .tg-access summary { cursor:pointer; }
  .tg-access a { color:var(--primary-color,#2a98c0); }
  dialog { width:min(880px,85vw); max-height:80vh; background:var(--card-background-color,#1b222b);
    color:var(--primary-text-color,#eff4fb); border:1px solid var(--divider-color,#52606d); border-radius:14px; padding:20px; }
  dialog::backdrop { background:#0009; }
  dialog h3 { margin:4px 0 14px; overflow-wrap:anywhere; }
  dialog.tg-inv {
    --accent:var(--primary-color,#39c5ef);
    --muted:var(--secondary-text-color,#abbbcb);
    --surface:var(--card-background-color,#1b222b);
    --line:color-mix(in srgb,currentColor 11%,transparent);
    --tint:color-mix(in srgb,var(--accent) 11%,transparent);
    width:min(990px,95vw); max-width:none; max-height:90vh; max-height:90dvh;
    box-sizing:border-box; padding:0; border:1px solid var(--line); border-radius:18px;
    background:var(--surface); box-shadow:0 22px 90px #0007; font-size:14px; line-height:1.4;
    overflow:auto; overscroll-behavior:contain; container-type:inline-size;
  }
  .tg-inv[open] { display:flex; flex-direction:column; }
  .tg-inv::backdrop { background:#040914a8; }
  .tg-inv :is(header,.tg-inv-tools,.tg-find,[role=group],.tg-device>div) { display:flex; align-items:center; gap:12px; }
  .tg-inv header { padding:20px 22px 16px; flex:none; }
  .tg-inv header div { flex:1; min-width:0; overflow-wrap:anywhere; }
  .tg-inv h3 { font-size:19px; font-weight:600; margin:0; line-height:1.25; }
  .tg-inv small { display:block; font-size:12px; color:var(--muted); margin-top:2px; }
  .tg-inv header small { font-size:13px; margin-top:4px; }
  .tg-inv-icon { background:var(--tint); color:var(--accent); width:25px; height:25px; padding:10px; border-radius:13px; flex:none; }
  .tg-inv form { flex:none; margin:0; }
  .tg-inv button { max-width:none; color:inherit; background:none; border:0; font-size:13px; font-weight:500; }
  .tg-inv form button { display:grid; place-items:center; width:36px; height:36px; border-radius:50%; color:var(--muted); }
  .tg-inv button:hover { background:var(--line); }
  .tg-inv :is(form,.tg-find) svg { width:19px; height:19px; fill:none; stroke:currentColor; stroke-width:1.8; stroke-linecap:round; flex:none; }
  .tg-inv-hint { margin:0 22px 12px; padding:8px 12px; font-size:13px; background:var(--tint); border-radius:8px; }
  .tg-inv .tg-inv-tools { padding:0 22px 16px; justify-content:space-between; flex-wrap:wrap; flex:none; }
  .tg-inv-tools strong { font-size:14px; font-weight:600; }
  .tg-inv [role=group] { padding:3px; gap:2px; background:color-mix(in srgb,currentColor 5%,transparent); border-radius:10px; }
  .tg-inv [role=group] button { padding:7px 12px; border-radius:7px; white-space:nowrap; }
  .tg-inv [role=group] b { color:var(--muted); font-size:12px; margin-left:4px; font-variant-numeric:tabular-nums; }
  .tg-inv button[aria-pressed=true] { background:color-mix(in srgb,var(--accent) 19%,var(--surface)); color:inherit; }
  .tg-inv button[aria-pressed=true] b { color:inherit; }
  .tg-inv .tg-find { box-sizing:border-box; gap:9px; padding:0 12px; width: min(365px,100%); height:40px;
    border:1px solid color-mix(in srgb,currentColor 18%,transparent); border-radius:10px; color:var(--muted); }
  .tg-inv .tg-find:focus-within { border-color:var(--accent); box-shadow:0 0 0 2px var(--tint); }
  .tg-inv .tg-find input { flex:1; min-width:0; max-width:none; padding:0; height:100%; font-size:14px;
    color:var(--primary-text-color,#eff4fb); outline:none; background:none; border:0; }
  .tg-inv input::placeholder { color:var(--muted); opacity:1; }
  .tg-find output { font-size:12px; font-variant-numeric:tabular-nums; }
  .tg-inv-scroll { min-height:88px; overflow:auto; overscroll-behavior:contain; scrollbar-width:thin;
    scrollbar-color:color-mix(in srgb,var(--muted) 45%,transparent) transparent; }
  .tg-inv-scroll:focus-visible { outline:2px solid var(--accent); outline-offset:-2px; }
  .tg-inv table { width:100%; table-layout:fixed; border-spacing:0; text-align:left; color:inherit; font:inherit; }
  .tg-inv th { position:sticky; top:0; z-index:1; background:color-mix(in srgb,var(--surface) 94%,var(--primary-text-color,#eff4fb));
    font-weight:600; color:var(--muted); font-size:12px; border-block:1px solid var(--line); padding:9px 10px; }
  .tg-inv td { padding:8px 10px; overflow-wrap:anywhere; }
  .tg-inv :is(td,th):first-child { padding-left:22px; width:26%; }
  .tg-inv :is(td,th):last-child { padding-right:18px; width:15%; }
  .tg-inv th:nth-child(2) { width:13%; }
  .tg-switch-list th:nth-child(3),.tg-server-list th:nth-child(4) { width:19%; }
  .tg-inv tr+tr td { border-top:1px solid color-mix(in srgb,var(--primary-text-color,#eff4fb) 11%,transparent); }
  .tg-inv tbody tr:hover { background:color-mix(in srgb,var(--accent) 5%,transparent); }
  .tg-inv .tg-device>div { gap:10px; }
  .tg-inv .tg-device svg { width:22px; height:22px; flex:none; color:var(--accent); }
  .tg-device strong,.tg-port b { font-weight:600; }
  .tg-inv .tg-port b { font:600 13px ui-monospace,monospace; }
  .tg-inv :is(.tg-address,.tg-mac) { font-family:ui-monospace,monospace; font-size:13px; letter-spacing:-.2px; }
  .tg-inv .tg-mac,.tg-inv .tg-vendor { font-size:12px; color:var(--muted); }
  .tg-kind span { display:inline-block; border-radius:5px; padding:3px 8px; font-size:12px; font-weight:500; background:var(--tint); }
  .tg-kind [data-kind=vm] { background:#a382ff2b; }
  .tg-state span { display:inline-flex; align-items:center; gap:7px; font-size:13px; }
  .tg-state span::before { content:""; width:7px; height:7px; flex:none; border-radius:50%; background:var(--muted); }
  .tg-state [data-state=up]::before { background:#2ac782; }
  .tg-state [data-state=down]::before { background:#ff626c; }
  .tg-state [data-state=seen]::before { background:#eeac42; }
  .tg-state :is([data-state=unknown],[data-state=missing]) { color:var(--muted); }
  .tg-inv p { padding:20px; margin:0; text-align:center; color:var(--muted); }
  @container (max-width:840px) {
    .tg-inv table,.tg-inv tbody { display:block; }
    .tg-inv thead { position:absolute; clip-path:inset(50%); height:1px; width:1px; overflow:hidden; }
    .tg-inv tbody tr:not([hidden]) { display:grid; grid-template-columns:minmax(0,1fr) auto;
      gap:4px 10px; align-items:center; padding:13px 18px; border-top:1px solid var(--line); }
    .tg-inv tbody tr td:is(:first-child,:last-child),.tg-inv tbody tr td { width:auto; padding:0; border:0; }
    .tg-inv .tg-state { grid-row:1; grid-column:2; text-align:right; }
    .tg-inv :is(.tg-port,.tg-kind) { grid-row:2; grid-column:2; text-align:right; max-width:135px; }
    .tg-inv .tg-address { grid-row:2; grid-column:1; }
    .tg-inv .tg-vendor { grid-column:1 / -1; }
    .tg-inv .tg-server-list .tg-mac { grid-row:3; grid-column:1 / -1; }
    .tg-inv .tg-state small { font-size:11px; max-width:105px; }
    .tg-inv .tg-inv-tools { gap:9px; }
    .tg-inv .tg-find { flex:1 1 270px; }
  }
  @container (max-width:560px) {
    .tg-inv header { padding:14px; gap:9px; }
    .tg-inv .tg-inv-tools { padding:0 14px 12px; }
    .tg-inv .tg-inv-hint { margin:0 14px 12px; }
    .tg-inv h3 { font-size:16px; }
    .tg-inv-icon { width:21px; height:21px; padding:7px; }
    .tg-inv [role=group] { flex:1 1 100%; }
    .tg-inv [role=group] button { flex:1; padding:7px 3px; }
    .tg-inv .tg-find input { font-size:16px; }
    .tg-inv .tg-find input::placeholder { font-size:13px; }
    .tg-inv .tg-inv-tools strong { font-size:12px; color:var(--muted); }
    .tg-inv tbody tr:not([hidden]) { padding:12px 14px; grid-template-columns:minmax(0,1fr) minmax(0,32%); }
  }
  dialog.tg-release { width:min(430px,80vw); overflow-wrap:anywhere; }
  .tg-release form { display:flex; gap:8px; }
  .tg-release button[value="confirm"] { background:var(--primary-color,#007da5); color:var(--text-primary-color,#fff); }
  .tg-release button.tg-forget[value="confirm"] { background:var(--error-color,#b63737); color:white; }
  .tg-release p { line-height:1.5; }
  .tg-last-link { padding:12px; border-radius:8px; background:var(--secondary-background-color,#111820); }
  .tg-last-link span { display:block; font-size:13px; color:var(--secondary-text-color,#b8c6d3); }
  dialog.tg-release div { overflow:auto; margin-top:10px; max-height:50vh; }
  dialog.tg-wire-editor { width:min(430px,94vw); max-height:92dvh; box-sizing:border-box; font-size:14px;
    --accent:var(--primary-color,#2dc2e7); --edge:var(--divider-color,#455565); }
  .tg-wire-editor header,.tg-wire-editor footer,.tg-wire-editor label { display:flex; gap:10px; align-items:center; }
  .tg-wire-editor h3 { margin:0; flex:1; font-size:18px; }
  .tg-wire-editor header button { border:none; background:transparent; font-size:22px; line-height:1; }
  .tg-wire-editor select { width:100%; max-width:none; margin:6px 0 0; text-overflow:ellipsis; }
  .tg-wire-editor small { display:block; color:var(--secondary-text-color,#b4c3d2); line-height:1.5; margin-top:8px; font-size:13px; }
  .tg-wire-editor section { padding:12px; margin:14px 0; border-radius:10px; background:#111a23; color:#ecf6ff; }
  .tg-wire-editor section div { display:flex; align-items:center; gap:10px; overflow-wrap:anywhere; }
  .tg-wire-editor section b { flex:1; min-width:0; font-weight:500; }
  .tg-wire-editor code { max-width:45%; padding:4px 6px; border-radius:5px; background:#263644; color:#bfeaff; }
  .tg-wire-editor section div::before { content:""; height:8px; width:8px; flex:none; border:2px solid #40cbea; border-radius:3px; }
  .tg-wire-editor section div+div { margin-top:14px; position:relative; }
  .tg-wire-editor section div+div::after { content:""; position:absolute; bottom:calc(50% + 6px); left:5px; height:19px; background:#40cbea; width:2px; }
  .tg-wire-editor label { border:1px solid var(--edge); border-radius:8px; padding:10px; cursor:pointer; margin-top:6px; }
  .tg-wire-editor label:has(:checked) { border-color:var(--accent); background:color-mix(in srgb,var(--accent) 9%,transparent); }
  .tg-wire-editor input { accent-color:var(--accent); margin:0; }
  .tg-wire-editor label svg { margin-left:auto; flex:none; }
  .tg-wire-editor footer { justify-content:flex-end; margin-top:16px; }
  .tg-wire-editor footer button { padding:9px 16px; }
  .tg-wire-editor [type=submit] { background:var(--accent); border-color:transparent; color:var(--text-primary-color,#fff); }
  .tg-wire-editor [role=status]:not(:empty) { margin-top:10px; color:var(--error-color,#ff968f); }
  dialog.tg-editbar { container-type:inline-size; --accent:var(--primary-color,#03a9d6);
    --edge:var(--divider-color,#52606c); --muted:var(--secondary-text-color,#a6b5c4);
    padding:0; overflow:hidden; width:min(760px,94vw); max-width:none; max-height:92vh; max-height:92dvh;
    box-sizing:border-box; box-shadow:0 22px 80px #0006; border-color:var(--edge); }
  .tg-editbar:has(form[data-placed=yes]) { width:min(1100px,94vw); }
  .tg-editbar::backdrop { background:#060b12a8; }
  .tg-editbar [hidden] { display:none !important; }
  .tg-editbar form { margin:0; font-size:14px; color:var(--primary-text-color,#eef3f8);
    display:flex; flex-direction:column; max-height:calc(92vh - 2px); max-height:calc(92dvh - 2px); }
  .tg-editbar header,.tg-actions,.tg-identity,.tg-group-title,.tg-finish { display:flex; align-items:center; gap:10px; }
  .tg-editbar header { flex:none; padding:14px 18px; justify-content:space-between; border-bottom:1px solid var(--edge);
    background:color-mix(in srgb,var(--accent) 5%,transparent); }
  .tg-identity { min-width:0; }
  .tg-identity svg { flex:none; padding:8px; border-radius:10px; background:color-mix(in srgb,var(--accent) 13%,transparent); }
  .tg-identity div { min-width:0; }
  .tg-identity :is(strong,small) { display:block; text-overflow:ellipsis; overflow:hidden; white-space:nowrap; }
  .tg-identity strong { font-size:17px; font-weight:600; }
  .tg-editbar small { display:block; font-size:13px; color:var(--muted); line-height:1.5; overflow-wrap:anywhere; }
  .tg-editbar .tg-sections { display:grid; grid-template-columns:repeat(auto-fit,minmax(265px,1fr)); padding:18px 0;
    overflow:auto; min-height:0; overscroll-behavior:contain; }
  .tg-preview { background:#10151b; padding:8px; border-radius:8px; }
  .tg-preview:empty { display:none; }
  .tg-preview > svg { display:block; width:100%; max-height:24vh; }
  .tg-preview .tg-rackdev { cursor:default; }
  .tg-editbar section { min-width:0; padding:0 20px; display:grid; gap:13px; align-content:start; }
  .tg-editbar section+section { border-left:1px solid var(--edge); }
  .tg-group-title { min-height:24px; justify-content:space-between; font-weight:600; }
  .tg-editbar label { display:grid; min-width:0; gap:6px; font-size:12px; color:var(--muted); }
  .tg-editbar input,.tg-editbar select { width:100%; max-width:none; min-width:0; height:38px;
    box-sizing:border-box; padding:7px 10px; font-size:14px; border-radius:8px; }
  .tg-editbar :is(input,select,button):focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  .tg-editbar fieldset,.tg-pair { border:0; padding:0; margin:0; display:grid; min-width:0; gap:12px; }
  .tg-pair { grid-template-columns:repeat(2,minmax(0,1fr)); }
  .tg-editbar .tg-finish { display:flex; align-items:end; gap:6px; }
  .tg-icon-field { color:var(--muted); font-size:12px; container-type:inline-size; }
  .tg-icons { margin-top:6px; border:1px solid var(--edge); border-radius:8px;
    color:var(--primary-text-color,#eef3f8); background:var(--secondary-background-color,#262e35); }
  .tg-icons summary { display:flex; align-items:center; gap:10px; min-height:36px; padding:0 11px;
    list-style:none; font-size:14px; cursor:pointer; }
  .tg-icons summary::-webkit-details-marker { display:none; }
  .tg-icons summary svg { color:var(--accent); flex:none; }
  .tg-icons summary::after { content:""; width:6px; height:6px; margin-left:auto;
    border-right:1.5px solid; border-bottom:1.5px solid; transform:rotate(45deg); }
  .tg-icons[open] summary::after { transform:rotate(225deg); }
  .tg-editbar .tg-icons fieldset { padding:8px; gap:4px; border-top:1px solid var(--edge);
    grid-template-columns:repeat(8,minmax(0,1fr)); }
  @container (max-width:370px) {
    .tg-editbar .tg-icons fieldset { grid-template-columns:repeat(6,minmax(0,1fr)); }
  }
  @container (max-width:278px) {
    .tg-editbar .tg-icons fieldset { grid-template-columns:repeat(4,minmax(0,1fr)); }
  }
  .tg-editbar .tg-icons label { display:flex; align-items:center; justify-content:center; min-height:40px;
    border:1px solid transparent; border-radius:7px; cursor:pointer; position:relative; color:inherit; }
  .tg-icons label:first-child { grid-column:1 / -1; font-size:13px; }
  .tg-icons label:hover,.tg-icons label:has(:checked) { color:var(--accent);
    background:color-mix(in srgb,var(--accent) 12%,transparent); }
  .tg-icons label:has(:checked) { border-color:var(--accent); }
  .tg-icons label:has(:focus-visible) { outline:2px solid var(--accent); }
  .tg-editbar .tg-icons input { position:absolute; inset:0; margin:0; height:100%; opacity:0; cursor:pointer; }
  .tg-advanced { border-top:1px solid var(--edge); padding-top:10px; }
  .tg-advanced summary { cursor:pointer; color:var(--muted); font-size:13px; }
  .tg-advanced label { margin-top:10px; }
  .tg-editbar .tg-pin { display:flex; gap:8px; align-items:center; }
  .tg-editbar .tg-pin input { width:16px; height:16px; margin:0; accent-color:var(--accent); }
  .tg-editbar .tg-hosts { display:flex; flex-wrap:wrap; gap:8px; }
  .tg-editbar [data-guests] { min-width:0; border:1px solid var(--edge); border-radius:9px; padding:10px; }
  .tg-ssh { margin:10px 0; }
  .tg-ssh small { display:block; margin:8px 0; }
  .tg-ssh label { margin:10px 0; }
  .tg-ssh strong { display:block; margin-bottom:8px; overflow-wrap:anywhere; }
  .tg-ssh input[type=password] { margin:2px 0; }
  .tg-ssh [data-auto] { padding:0 0 10px; border-bottom:1px solid var(--edge); }
  .tg-ssh .tg-login { display:grid; grid-template-columns:minmax(0,1fr) 72px; gap:10px; }
  .tg-ssh input:not([type=checkbox]) { display:block; width:100%; box-sizing:border-box; max-width:none; }
  .tg-ssh code { display:block; padding:8px; border-radius:6px; font-size:12px; overflow-wrap:anywhere; background:var(--secondary-background-color,#262e35); }
  .tg-ssh button { margin:5px 4px 5px 0; }
  .tg-ssh [data-verify] { padding:10px 0; }
  .tg-ssh [data-ssh=install] { background:var(--primary-color,#007da5); color:var(--text-primary-color,#fff); }
  .tg-ssh[data-busy] button { pointer-events:none; opacity:.6; }
  .tg-ssh textarea { display:block; box-sizing:border-box; width:100%; padding:6px; color:inherit;
    font:12px monospace; background:var(--secondary-background-color,#262e35); border:1px solid var(--edge); }
  [data-guests] summary { cursor:pointer; font-weight:600; }
  [data-guests] summary span { color:var(--accent); float:right; }
  [data-guests] input[type=search] { margin:10px 0; }
  [data-guests] [data-list] { max-height:215px; overflow:auto; margin-top:6px; }
  .tg-editbar [data-list] label { padding:7px 0; border-top:1px solid var(--edge); overflow-wrap:anywhere; }
  .tg-editbar [data-list] span { min-width:0; color:var(--primary-text-color,#eef3f8); font-size:13px; }
  .tg-editbar [data-list] small { font-size:11px; }
  .tg-editbar [data-list] input { flex:none; }
  .tg-editbar :is(.tg-entity,.tg-bays) { gap:6px; }
  :is(.tg-entity,.tg-bays) legend { color:var(--muted); font-size:12px; padding:0 0 6px; }
  :is(.tg-entity,.tg-bays) select { text-overflow:ellipsis; }
  .tg-slots { display:grid; grid-template-columns:repeat(auto-fit,minmax(36px,1fr)); gap:5px; }
  .tg-editbar .tg-slots button { padding:0; height:36px; position:relative; font-variant-numeric:tabular-nums; }
  .tg-slots button[data-linked]::after { content:""; position:absolute; bottom:3px; left:calc(50% - 6px);
    width:12px; height:3px; border-radius:3px; background:var(--accent); }
  .tg-slots button[aria-pressed=true] { border-color:var(--accent);
    background:color-mix(in srgb,var(--accent) 20%,transparent); }
  [data-bay][role=button] { cursor:pointer; }
  [data-bay][role=button]:is(:hover,:focus-visible) > rect:first-of-type { stroke:#6ce4ff; }
  .tg-hosts legend { padding:0 0 6px; font-size:12px; color:var(--muted); }
  .tg-hosts .tg-pin { flex:1 0 auto; cursor:pointer; padding:9px 10px; color:inherit;
    border:1px solid var(--edge); border-radius:8px; font-size:13px; }
  .tg-hosts .tg-pin:has(:checked) { border-color:var(--accent); background:color-mix(in srgb,var(--accent) 9%,transparent); }
  .tg-finish label { flex:1; }
  .tg-finish input[type=color] { width:42px; padding:3px; cursor:pointer; }
  .tg-editbar button { padding:9px 15px; border-radius:8px; font-weight:500; white-space:nowrap; }
  .tg-editbar button[type=submit] { color:var(--text-primary-color,#fff); background:var(--accent); border-color:transparent; }
  .tg-editbar button[data-dismiss] { display:grid; place-items:center; flex:none; background:none; border:0;
    width:38px; height:38px; padding:0; border-radius:50%; color:var(--muted); }
  .tg-editbar button[data-dismiss]:hover { color:inherit; background:var(--secondary-background-color,#262e35); }
  .tg-editbar footer { flex:none; padding:12px 18px; border-top:1px solid var(--edge); }
  .tg-actions { flex-wrap:wrap; justify-content:flex-end; }
  .tg-actions button[data-forget] { margin-right:auto; color:var(--error-color,#ff8079); background:transparent; border-color:currentColor; }
  .tg-form-status:not(:empty) { font-size:13px; padding:0 0 10px; overflow-wrap:anywhere; max-height:15vh; overflow:auto; color:var(--error-color,#ff9696); }
  [aria-busy=true] .tg-form-status { color:var(--muted); }
  .tg-editbar form[aria-busy=true] button { opacity:.65; }
  .tg-editbar .tg-link { border:none; background:transparent; padding:4px 0; font-size:13px; color:var(--accent); }
  .tg-editbar .tg-link:hover { text-decoration:underline; }
  .tg-modes { display:flex; padding:3px; gap:4px; border:1px solid var(--edge); border-radius:10px; }
  .tg-modes button { flex:1; max-width:none; border:none; background:transparent; padding:7px; color:var(--muted); }
  .tg-modes button[aria-pressed=true] { background:color-mix(in srgb,var(--accent) 17%,transparent); color:var(--primary-text-color,#fff); }
  .tg-route { border-left:2px solid var(--accent); padding:1px 10px; overflow-wrap:anywhere; }
  @container (max-width: 880px) {
    .tg-editbar [data-placed=yes] .tg-sections { grid-template-columns:repeat(2,minmax(0,1fr)); }
    .tg-editbar [data-placed=yes] .tg-sections > section:last-child { grid-column:1/-1; border:0; padding-top:18px; }
  }
  @container (max-width: 620px) {
    .tg-editbar form[data-placed] .tg-sections { grid-template-columns:1fr; padding:0 16px; }
    .tg-editbar section { padding:14px 0; }
    .tg-editbar section+section { border-left:0; border-top:1px solid var(--edge); }
    .tg-editbar header { padding:12px 16px; }
    .tg-editbar footer { padding:10px 12px max(10px,env(safe-area-inset-bottom)); }
  }
  @container (max-width: 490px) {
    .tg-actions { gap:7px; }
    .tg-editbar .tg-actions button { padding:10px; flex:1; }
    .tg-editbar .tg-pair { gap:8px; }
  }
  @media (max-width:640px) {
    dialog.tg-editbar, dialog.tg-editbar:has(form[data-placed=yes]) {
      width:100%; height:100vh; height:100dvh; max-height:none; border:0; border-radius:0; margin:0; }
    .tg-editbar form { height:100%; max-height:none; }
    .tg-editbar .tg-sections { flex:1; align-content:start; }
    .tg-editbar header { padding-top:max(12px,env(safe-area-inset-top)); }
    .tg-editbar input,.tg-editbar select { font-size:16px; }
  }
  input, select, button { background:var(--secondary-background-color,#262e35); border:1px solid var(--divider-color,#7a889a); color:var(--primary-text-color,#eff4fb); font:inherit; max-width:240px; border-radius:6px; padding:7px; }
  button { cursor:pointer; }
  button:hover {border-color:var(--primary-color,#2a98c0);}
  .tg-rackdev { cursor: pointer; }
  .tg-reservation { cursor:pointer; }
  .tg-reservation:hover rect, .tg-reservation:focus-visible rect { stroke:#ffe1a1; stroke-width:2; }
  .tg-rackdev:hover rect:first-of-type { filter: brightness(1.2); }
  [data-host][role=button]:is(:hover,:focus-visible) > g > rect:first-child { stroke:#95cfff; }
  .tg-edit .tg-node, .tg-edit .tg-rackdev { cursor: grab; }
  .tg-edit .tg-node:active, .tg-edit .tg-rackdev:active { cursor: grabbing; }
  .tg-node, .tg-bundle { cursor: pointer; }
  .tg-node:hover rect { filter: brightness(1.25); }
  .tg-empty { padding: 24px; text-align: center; color: var(--secondary-text-color,#9aa0a6); }
  .tg-summary:not(:empty) { display:grid; grid-template-columns:1fr auto auto; align-items:center;
    gap:6px 16px; padding:6px; font-size:13px; line-height:1.45; color:var(--secondary-text-color,#a6b5c4); }
  .tg-counts, .tg-tips { display:flex; flex-wrap:wrap; align-items:center; gap:3px 16px; }
  .tg-counts b { color:var(--primary-text-color,#edf3fa); font-weight:600; font-variant-numeric:tabular-nums; }
  .tg-online::before, .tg-proposal::before { content:""; display:inline-block; vertical-align:middle;
    width:7px; height:7px; margin:0 6px 2px 0; border-radius:50%; background:#2ed573; }
  .tg-proposal::before { width:14px; height:9px; border:1px dashed currentColor; border-radius:3px; background:none; }
  .tg-hidden-count { border-left:1px solid var(--divider-color,#455262); padding-left:14px; }
  .tg-tips { font-size:12px; }
  .tg-summary button { grid-column:3; grid-row:1; display:flex; gap:6px; align-items:center;
    white-space:nowrap; padding:7px 12px; border-radius:8px; font-weight:500; --accent:var(--primary-color,#22b3da);
    border-color:color-mix(in srgb,var(--accent) 42%,transparent); background:color-mix(in srgb,var(--accent) 10%,transparent); }
  .tg-summary button svg { color:var(--accent); }
  .tg-summary button:hover { background:color-mix(in srgb,var(--accent) 20%,transparent); }
  .tg-summary button:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  .tg-placement { font-size:13px; padding:6px 10px; border-left:3px solid #e9a72b; }
  .tg-footer { container-type:inline-size; }
  @container (max-width:1080px) {
    .tg-summary:not(:empty) { grid-template-columns:1fr auto; gap:4px 10px; }
    .tg-summary button { grid-column:2; }
    .tg-tips { grid-column:1 / -1; }
  }
  @container (max-width:650px) {
    .tg-counts { font-size:12px; gap:2px 10px; }
    .tg-hidden-count { flex-basis:100%; border:0; padding:0; }
    .tg-summary button { padding:9px; }
    .tg-tips { column-gap:12px; }
    .tg-proposal span { display:none; }
  }
  @container (max-width:390px) {
    .tg-summary button svg { display:none; }
    .tg-summary button { padding:9px 7px; font-size:12px; }
  }`;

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
    this._expanded = new Set();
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
    // Editing is local to this view, even on dashboards saved with edit: true.
    this._edit = false;
    if (this._built) this._render(true);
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
    if (this._hass && !this._subscribing && !this._unsub) this._subscribe();
    this._render();
  }

  disconnectedCallback() {
    this._drag = null;
    if (this._wireEditor?.open) this._wireEditor.close();
    if (this._bar?.open) this._closeEditor(false);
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
        this._entityLinks = payload.entity_links;
        this._bayLinks = payload.bay_links;
        this._guestLinks = payload.guest_links;
        this._reservations = payload.reservations;
        this._forgettable = payload.forgettable;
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
    this._forgettable = null;
    const sensor = this._resolveSensor();
    const state = sensor && this._hass.states[sensor];
    if (state && state.attributes && state.attributes.tree) {
      this._tree = state.attributes.tree;
      this._summary = state.attributes.summary || null;
    }
  }

  _ensureShell() {
    if (this._built) return;
    this.shadowRoot.innerHTML = `<style>${STYLES}</style><ha-card>
      <div class="tg-summary"></div><div class="tg-loading" role="status"></div><div class="tg-access"></div>
      <div class="tg-wrap"></div><div role="status" class="tg-status"></div>
      <div class="tg-footer"></div></ha-card>
      <dialog class="tg-inv" aria-labelledby="tg-switch-title"></dialog>
      <dialog class="tg-editbar" aria-labelledby="tg-edit-title"></dialog>
      <dialog class="tg-wire-editor" aria-labelledby="tg-cable-title"></dialog>
      <dialog class="tg-release" aria-labelledby="tg-release-title"></dialog>`;
    const root = this.shadowRoot;
    this._summaryBar = root.querySelector(".tg-summary");
    this._footer = root.querySelector(".tg-footer");
    this._wrap = root.querySelector(".tg-wrap");
    this._bar = root.querySelector(".tg-editbar");
    this._wireEditor = root.querySelector(".tg-wire-editor");
    this._notice = root.querySelector(".tg-status");
    root.addEventListener("click", (ev) => this._onClick(ev));
    root.addEventListener("keydown", (ev) => {
      if (ev.target.closest("[data-bundle], [aria-haspopup=dialog]") && ["Enter", " "].includes(ev.key)) {
        ev.preventDefault();
        this._onClick(ev);
      }
    });
    this._bar.addEventListener("submit", (ev) => this._saveForm(ev));
    this._bar.addEventListener("cancel", ev => {
      ev.preventDefault();
      if (!this._bar.querySelector("form[aria-busy=true]")) this._closeEditor();
    });
    this._wrap.addEventListener("pointerdown", (ev) => this._onPointerDown(ev));
    this._wrap.addEventListener("pointermove", ev => {
      if (this._drag) return this._onPointerMove(ev);
      const wire = ev.target.closest("[data-wire]");
      if (wire && ev.pointerType !== "touch") this._highlightCable(this._cableHits(ev,wire)[0]);
    });
    this._wrap.addEventListener("pointerup", (ev) => this._finish(ev));
    for (const event of ["pointercancel", "lostpointercapture"]) {
      this._wrap.addEventListener(event, (ev) => this._finish(ev, true));
    }
    this._wrap.addEventListener("pointerover", (ev) => {
      const id = ev.target.closest("[data-endpoint]")?.dataset.endpoint || ev.target.closest("[data-id]")?.dataset.id;
      const socket = ev.target.closest("[data-socket]")?.dataset.socket;
      const target = socket ? socket.split(" ") : null;
      if ((!id && !target) || this._drag) return;
      for (const wire of this._wrap.querySelectorAll(".tg-wire")) {
        const endpoints = [wire.dataset.to, ...(wire.dataset.members || "").split(" ")];
        wire.style.opacity = (target ? target.some(key => endpoints.includes(key)) :
          wire.dataset.from === id || endpoints.includes(id)) ? 1 : 0.13;
      }
    });
    this._wrap.addEventListener("pointerout", (ev) => {
      if (ev.target.closest("[data-wire]") && !this._wireEditor.open) this._highlightCable(null);
      if (ev.target.closest("[data-id], [data-bundle], [data-endpoint]"))
        for (const wire of this._wrap.querySelectorAll(".tg-wire")) wire.style.opacity = "";
    });
    this._built = true;
  }

  _nb() {
    return /^(nb|nn|no)/.test(this._hass?.language || "");
  }
  _t(no, en) {
    return this._nb() ? no : en;
  }
  _editing() {
    return this._config?.layout === "rack" && this._edit === true;
  }

  _onClick(ev) {
    const wire = ev.target.closest("[data-wire]");
    let jack = ev.target.closest("[data-jack],[data-add-wan]");
    if (wire && ev.type === "click" && ev.detail) {
      jack = this.shadowRoot.elementsFromPoint(ev.clientX,ev.clientY)
        .map(el => el.closest("[data-socket][data-jack]")).find(Boolean);
    }
    if (jack && !this._drag && this._hass?.user?.is_admin) {
      return this._editPort(jack.dataset.owner,jack.dataset.jack);
    }
    if (wire && !this._drag && this._hass?.user?.is_admin) {
      return this._editCable(this._cableHits(ev,wire));
    }
    const reservedId = ev.target.closest("[data-reservation]")?.dataset.reservation;
    if (reservedId) {
      if (this._editing() && !this._drag && Date.now() >= (this._suppressClick || 0)) {
        return this._clearReservation(reservedId);
      }
      return;
    }
    const bundle = ev.target.closest("[data-bundle]")?.dataset.bundle;
    if (bundle) {
      if (!this._expanded.delete(bundle)) this._expanded.add(bundle);
      this._render(true);
      return;
    }
    if (ev.target.closest("[data-toggle]")) {
      this._suppressClick = 0;
      this._edit = !this._editing();
      if (this._bar.open) this._closeEditor(false);
      this._notice.textContent = "";
      this._render(true);
      return;
    }
    if (this._bar.contains(ev.target)) {
      if (ev.target.closest("[data-close],[data-dismiss]")) return this._closeEditor();
      const slot = Number(ev.target.closest("[data-bay]")?.dataset.bay);
      if (slot) this._bar.querySelector("form").bayEditor.focus(slot);
      return;
    }
    const id = ev.target.closest("[data-id]")?.dataset.id;
    if (!id || this._drag || (ev.type === "click" && Date.now() < this._suppressClick)) return;
    const slot = Number(ev.target.closest("[data-bay]")?.dataset.bay);
    if (this._editing()) return this._inspect(id,slot);
    if (this._config.tap_action !== "none") {
      const item = flatten(this._visibleTree, true).find(e => e.node.id === id);
      const entityId = slot ? this._bayLinks?.[id]?.[slot] : item?.node.linkedEntity;
      const host = ev.target.closest("[data-host][role=button]");
      if (item && (host || item.node.role === "Switch")) {
        const dialog = this.shadowRoot.querySelector(".tg-inv");
        dialog.style.height = "";
        const show = (key,query="") => {
          dialog.innerHTML = host ? guestDetails(item.node,key,this._nb()) :
            switchDetails(item.node,item.parent,this._nb(),this._hass?.user?.is_admin !== false);
          const search = dialog.querySelector("input");
          search.value = query;
          // Keep the search field under the pointer as rows disappear.
          search.oninput = () => {
            if (!search.value.trim()) dialog.style.height = "";
            else if (!dialog.style.height) dialog.style.height = dialog.offsetHeight+"px";
            filterInventory(dialog,search.value);
          };
          if (query) filterInventory(dialog,query);
          for (const button of dialog.querySelectorAll("[data-group]")) {
            button.onclick = () => {
              show(button.dataset.group,search.value);
              dialog.querySelector("[aria-pressed=true]").focus({preventScroll:true});
            };
          }
        };
        show(host?.dataset.host || "");
        dialog.showModal();
      } else if (entityId && this._hass?.states?.[entityId]) {
        this.dispatchEvent(new CustomEvent("hass-more-info", {
          detail:{entityId}, bubbles:true, composed:true,
        }));
      }
      this.dispatchEvent(
        new CustomEvent("topograph-node-selected", { detail: { id }, bubbles: true, composed: true }),
      );
    }
  }

  _cableHits(ev,wire) {
    const index = Number(wire.dataset.wire);
    if (ev.type === "keydown" || ev.detail === 0) return [index];
    const matrix = wire.getScreenCTM();
    if (!matrix) return [index];
    const point = new DOMPoint(ev.clientX,ev.clientY).matrixTransform(matrix.inverse());
    const radius = (ev.pointerType === "touch" ? 12 : 6.5) / Math.hypot(matrix.a,matrix.b);
    const hits = nearbyCables(this._layout.cables,point.x,point.y,radius);
    return hits.length ? hits : [index];
  }

  _highlightCable(index) {
    if (index != null && this._highlighted === index) return;
    this._highlighted = index;
    for (const wire of this._wrap.querySelectorAll(".tg-wire")) {
      const selected = index != null && wire.dataset.wire === String(index);
      wire.style.opacity = index == null || selected ? "" : "0.15";
      wire.classList.toggle("tg-selected",selected);
    }
  }

  _editPort(owner,initial) {
    const dialog = this._wireEditor, nb = this._nb(), t = (no,en) => nb ? no : en;
    if (dialog.open) return;
    const nodes = flatten(this._visibleTree,true).map(e=>e.node).filter(n =>
      !n.portMarker && n!==this._visibleTree && !n.guestKind && n.link_type !== "virt");
    nodes.sort((a,b)=>Number(!!b.ports || !!b.port_count)-Number(!!a.ports || !!a.port_count));
    if (!nodes.length) return;
    const name = n=>n.name || n.model || n.ip || n.id;
    dialog.innerHTML = `<form>
      <header><h3 id="tg-cable-title">${t("Port og internett","Port and internet")}</h3>
        <button type="button" autofocus aria-label="${t("Lukk","Close")}">×</button></header>
      <label class="tg-port-field">${t("Enhet","Device")}
        <select name="owner">${nodes.map(n=>`<option value="${esc(n.id)}" ${n.id===owner?"selected":""}>${esc([name(n),n.ip!==name(n)&&n.ip].filter(Boolean).join(" · "))}</option>`).join("")}</select></label>
      <label class="tg-port-field">Port<input name="jack" required maxlength="255" autocomplete="off" list="tg-ports" placeholder="${t("Velg eller skriv portnavn","Choose or enter port name")}"/></label>
      <datalist id="tg-ports"></datalist>
      <div class="tg-port-readout"></div>
      <label class="tg-port-field">${t("Portrolle","Port role")}<select name="mode">
        <option value="auto">${t("Automatisk","Automatic")}</option>
        <option value="wan">${t("Internett (WAN)","Internet (WAN)")}</option>
        <option value="lan">${t("Lokalt nett (LAN)","Local network (LAN)")}</option>
      </select></label>
      <label class="tg-port-field">${t("Navn på forbindelsen","Connection name")}<input name="wanName" maxlength="64" placeholder="${t("Internett","Internet")}"/></label>
      <label class="tg-port-field">${t("Kabeltype","Cable medium")}<select name="medium">
        <option value="">${t("Automatisk","Automatic")}</option>
        ${["copper","fiber","dac","unknown"].map(k=>`<option value="${k}">${mediumLabel(k,nb)}</option>`).join("")}</select></label>
      <small>${t("Gjelder kun kartet. Linkstatus viser den fysiske forbindelsen. Internett testes ikke.",
        "Map only. Link status is physical. Internet reachability is not tested.")}</small>
      <div role="status"></div><footer><button type="button">${t("Avbryt","Cancel")}</button>
        <button type="submit">${t("Lagre","Save")}</button></footer>
    </form>`;
    const form = dialog.querySelector("form"), f = form.elements;
    const notice = form.querySelector("[role=status]");
    let device, original;
    const modeChanged = () => { f.wanName.parentElement.hidden = f.mode.value !== "wan"; };
    const read = () => {
      const port = f.jack.value.trim();
      const facts = Object.hasOwn(device.ports || {},port) ? device.ports[port] : {};
      const peers = device.children.filter(c=>!c.portMarker && c.port===port && ["eth","fiber"].includes(c.link_type));
      const via = nodes.find(n=>n.id===facts.via);
      const source = facts.wan==="gateway" ? t("Gateway via switch","Gateway via switch") :
        facts.wan_role || facts.wan_list ? t("WAN meldt av utstyret","Device reports WAN") :
        facts.route ? t("Standardrute","Default route") : "";
      form.querySelector(".tg-port-readout").textContent = [
        portStatus(facts,nb),facts.speed,poeLabel(facts,nb),source,via && name(via),facts.vlan && "VLAN "+facts.vlan,
        peers.length===1 ? name(peers[0]) : peers.length ? peers.length+t(" enheter"," devices") : ""
      ].filter(Boolean).join(" · ") || t("Ingen portstatus rapportert","No link status reported");
      f.mode.value = facts.mode || (owner || facts.wan ? "auto" : "wan");
      f.wanName.value = facts.name || "";
      original = f.medium.value = facts.medium_override || "";
      f.medium.options[0].textContent = [t("Automatisk","Automatic"),mediumLabel(facts.medium,nb)].filter(Boolean).join(" · ");
      f.medium.parentElement.hidden = !!peers.length || port===device.peer_port || !!facts.logical;
      notice.textContent = "";
      modeChanged();
    };
    const choose = () => {
      device = nodes.find(n=>n.id===f.owner.value);
      const grid = this._layout.rackBoxes.find(b=>b.node.id===device.id)?.cells || [];
      const ports = new Set([...grid.map(c=>c.label),...Object.keys(device.ports || {}),
        ...device.children.filter(c=>c.port && c.link_type==="eth").map(c=>c.port)]);
      form.querySelector("datalist").innerHTML = [...ports].map(p=>`<option value="${esc(p)}"></option>`).join("");
      f.jack.value = device.id === owner ? initial || "" : "";
      read();
    };
    f.owner.onchange = choose;
    f.jack.oninput = read;
    f.mode.onchange = modeChanged;
    choose();
    for (const button of form.querySelectorAll("[type=button]")) button.onclick = () => dialog.close();
    dialog.oncancel = ev => { if (form.inert) ev.preventDefault(); };
    dialog.onclose = () => {
      if (dialog.open) return;
      dialog.replaceChildren();
      dialog.onclose = dialog.oncancel = null;
      this._highlightCable(null);
      if (this.isConnected) this._render(true);
    };
    form.onsubmit = async ev => {
      ev.preventDefault();
      if (form.inert || !this._hass?.user?.is_admin) return;
      const wan_port = {port:f.jack.value.trim(),mode:f.mode.value};
      if (wan_port.mode==="wan") wan_port.name = f.wanName.value.trim();
      if (!f.medium.parentElement.hidden && f.medium.value !== original) wan_port.medium = f.medium.value || null;
      const msg = {type:"topograph/set_placement",node_id:device.id,wan_port};
      if (this._config.entry_id) msg.entry_id = this._config.entry_id;
      form.inert = true;
      notice.textContent = t("Lagrer…","Saving…");
      try {
        await this._hass.connection.sendMessagePromise(msg);
        if (dialog.contains(form)) dialog.close();
      } catch {
        form.inert = false;
        notice.textContent = t("Kunne ikke lagre porten. Kontroller portnavnet.","Could not save. Check the port name.");
      }
    };
    dialog.showModal();
  }

  _editCable(indices) {
    const dialog = this._wireEditor;
    const nb = this._nb(), t = (no,en) => nb ? no : en;
    if (dialog.open) return;
    const choices = indices.map(index => {
      const wire = this._layout.cables[index];
      return {wire,index,ends:cableEnds(wire,nb)};
    });
    dialog.innerHTML = `<form>
      <header><h3 id="tg-cable-title">${t("Rediger kabel","Edit cable")}</h3>
        <button type="button" autofocus aria-label="${t("Lukk","Close")}">×</button></header>
      ${choices.length > 1 ? `<small>${t("Flere kabler her. Velg forbindelse.","Nearby cables. Choose a connection.")}</small>
        <select name="wire" aria-label="${t("Velg kabel","Select cable")}">${choices.map(({ends},i) =>
          `<option value="${i}">${esc(ends.filter(Boolean).join(" · "))}</option>`).join("")}</select>` : ""}
      <section></section>
      <div class="tg-media"></div>
      <small data-scope></small>
      <div role="status"></div>
      <footer><button type="button">${t("Avbryt","Cancel")}</button>
        <button type="submit">${t("Lagre","Save")}</button></footer>
    </form>`;
    const form = dialog.querySelector("form");
    const notice = form.querySelector("[role=status]");
    let current;
    const select = () => {
      current = choices[Number(form.elements.wire?.value || 0)];
      const {wire:{node},ends:[from,port,to,peer]} = current;
      this._highlightCable(current.index);
      notice.textContent = "";
      form.querySelector("[data-scope]").textContent = t(
        `Lagres på ${from} · ${port}. Portkartleggingen fortsetter som før.`,
        `Saved on ${from} · ${port}. Port discovery is unchanged.`);
      form.querySelector("section").innerHTML = [[from,port],[to,peer]].map(([name,jack]) =>
        `<div><b>${esc(name)}</b>${jack ? `<code>${esc(jack)}</code>` : ""}</div>`).join("");
      const saved = node.medium_override || (node.link_type === "fiber" ? "fiber" : "");
      const auto = t("Automatisk","Automatic") + " · " + (mediumLabel(node.medium,nb) || t("Ikke rapportert","Not reported"));
      form.querySelector(".tg-media").innerHTML = ["","copper","fiber","dac","unknown"].map(medium => {
        const style = edgeStyle({...node,link_type:"eth",medium_override:medium},current.wire.lane,
          {...this._config,cable_style:"alternating"});
        return `<label><input type="radio" name="medium" value="${medium}" ${saved===medium?"checked":""}/>
          ${medium ? mediumLabel(medium,nb) : auto}
          <svg width="44" height="10" aria-hidden="true"><path d="M0 5h44" stroke="${esc(style.color)}"
            stroke-width="${style.width}" stroke-dasharray="${style.dash || "none"}"/></svg></label>`;
      }).join("");
    };
    if (form.elements.wire) form.elements.wire.onchange = select;
    select();
    for (const button of form.querySelectorAll("[type=button]")) button.onclick = () => dialog.close();
    dialog.oncancel = ev => { if (form.inert) ev.preventDefault(); };
    dialog.onclose = () => {
      if (dialog.open) return; // A new cable may already be open when the close event arrives.
      dialog.replaceChildren();
      dialog.onclose = dialog.oncancel = null;
      this._highlightCable(null);
      if (!this.isConnected) return;
      this._render(true);
      const {parent,node} = current.wire;
      const index = this._layout?.cables?.findIndex(w => w.parent.id===parent.id && w.node.port===node.port);
      this._wrap.querySelector(`[data-wire="${index}"]`)?.focus({preventScroll:true});
    };
    form.onsubmit = async ev => {
      ev.preventDefault();
      if (form.inert || !this._hass?.user?.is_admin) return;
      const {node,parent} = current.wire;
      const cable = {port:node.port,peer:node.id,peer_port:node.peer_port || null,medium:form.elements.medium.value || null};
      const msg = {type:"topograph/set_placement",node_id:parent.id};
      if (node.portMarker) {
        const info = parent.ports[node.port];
        msg.wan_port = {port:node.port,mode:info.mode || "auto",name:info.name || "",medium:cable.medium};
      } else msg.cable = cable;
      if (this._config.entry_id) msg.entry_id = this._config.entry_id;
      form.inert = true;
      notice.textContent = t("Lagrer…","Saving…");
      try {
        await this._hass.connection.sendMessagePromise(msg);
        if (dialog.contains(form)) dialog.close();
      } catch (e) {
        form.inert = false;
        notice.textContent = e.message === "Cable endpoints changed"
          ? t("Forbindelsen har endret seg. Lukk og velg kabelen på nytt.","Connection changed. Close and select the cable again.")
          : t("Kunne ikke lagre kabeltypen. Prøv igjen.","Could not save cable type. Try again.");
      }
    };
    dialog.showModal();
  }

  _closeEditor(refresh = true) {
    const id = this._item?.id;
    this._bar.close();
    this._bar.replaceChildren();
    this._item = null;
    if (!refresh) return;
    this._render(true);
    const origin = [...this._wrap.querySelectorAll("[data-id]")].find(el => el.dataset.id === id);
    (origin || this.shadowRoot.querySelector("[data-toggle]"))?.focus({preventScroll:true});
  }

  _inspect(id,slot) {
    if (this._bar.open) return;
    const t = (no, en) => this._t(no, en);
    const entries = flatten(this._visibleTree, true);
    const item = entries.find((e) => e.node.id === id);
    if (!item) return;
    const n = item.node;
    const exclude = new Set(
      flatten(n, true)
        .map((e) => e.node.id)
        .concat(id),
    );
    const parent = item.parent !== this._visibleTree ? item.parent.id : "";
    const targets = entries
      .map((e) => e.node)
      .filter((v) => !exclude.has(v.id) && !v.portMarker)
      .sort((a, b) => (a.rack_unit || 99) - (b.rack_unit || 99));
    const label = (v) => [v.name, v.ip !== v.name ? v.ip : null].filter(Boolean).join(" · ") || v.id;
    const presets = [
      ["", t("Automatisk","Automatic")], [GRAPHITE,t("Grafitt","Graphite")],
      ["#17191d",t("Svart","Black")], ["#c6cdd4",t("Sølv","Silver")],
      ["#fafafa",t("Hvit","White")], ["#1b3959",t("Mørkeblå","Navy")],
      ["custom",t("Egen farge","Custom")],
    ];
    const savedColor = validFaceColor(n.face_color);
    const preset = !savedColor ? "" : presets.some(([v])=>v===savedColor) ? savedColor : "custom";
    const rackBox = this._layout.rackBoxes.find(b => b.node.id === id);
    const defaultColor = faceColor({...n, face_color:null}) ||
      (rackBox && !isServerBox(rackBox) ? "#d8dee5" : "#232a32");
    const total = this._layout.rack.totalU;
    const shownUnit = rackBox ? Math.round(rackBox.y / this._layout.rack.pitch) + 1 : null;
    const address = [...new Set([n.ip || n.mac,n.hostname,n.vendor,n.model].filter(v=>v && v!==(n.name || n.ip || n.id)))].join(" · ");
    const kindNames = [["eth",t("Kablet","Wired")],["wifi","Wi-Fi"],["virt","VM"]];
    const wired = parent && ["eth", "fiber"].includes(n.link_type);
    const detected = !n.manual_link && parent ? label(item.parent) : null;
    const signal = [n.guestKind === "docker" ? "Docker" : wired ? mediumLabel(cableMedium(n),this._nb()) || "Ethernet" : kindNames.find(([k])=>k===n.link_type)?.[1],
      n.link_type === "wifi" ? (n.band && n.band + " GHz") : n.port && "Port " + n.port,
      n.speed, seenLabel(n,this._nb())].filter(Boolean).join(" · ");
    this._bar.innerHTML = `<form>
      <header>
        <div class="tg-identity"><svg width="24" height="24" aria-hidden="true">${rackIcon(n,0,0)}</svg>
          <div><strong id="tg-edit-title">${esc(n.name || n.ip || n.id)}</strong>${address ? `<small title="${esc(address)}">${esc(address)}</small>` : ""}</div>
        </div>
        <button autofocus type="button" data-dismiss aria-label="${t("Lukk","Close")}">
          <svg aria-hidden="true" width="22" height="22" viewBox="0 0 24 24"><path d="M6 6l12 12M6 18 18 6" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>
        </button>
      </header>
      <div class="tg-sections">
      <section>
      <div class="tg-group-title">${t("Enhet","Device")}
        <button type="button" class="tg-link" data-mount>+ ${t("Plasser i rack","Place in rack")}</button>
      </div>
      <label>${t("Navn", "Name")}<input name="name" maxlength="96" value="${esc(n.name)}"/></label>
      ${typePicker(n,this._nb())}
      <fieldset class="tg-entity">
        <legend>${t("Home Assistant-entitet","Home Assistant entity")}</legend>
        <input type="search" autocomplete="off" data-filter placeholder="${t("Søk etter navn eller entitets-ID","Search by name or entity ID")}" aria-label="${t("Søk etter entitet","Search entities")}"/>
        <select name="linked_entity" aria-label="${t("Home Assistant-entitet","Home Assistant entity")}"></select>
        <small data-entity-hint></small>
      </fieldset>
      <fieldset class="tg-hosts">
        <legend>${t("Serverroller","Server roles")}</legend>
        ${HOST_ROLES.map(r => `<label class="tg-pin"><input type="checkbox" name="${r.key}" ${n[r.key] ? "checked" : ""}/>${t(r.nb,r.en)}</label>`).join("")}
      </fieldset>
      ${n.autoHost ? `<small data-auto-host>${t("Virtuelle gjester er oppdaget på denne verten. Velg VM-vert for å se listen.","Virtual guests detected on this host. Select VM host to view them.")}</small>` : ""}
      ${["vm","docker"].map(kind => `<details data-guests="${kind}" hidden>
        <summary>${kind==="vm" ? t("Virtuelle maskiner","Virtual machines") : t("Docker-containere","Docker containers")} <span></span></summary>
        ${kind==="docker" && this._hass?.user?.is_admin ? (n.docker_host ?
          `<details class="tg-ssh">
            <summary>${t("Docker-tilgang","Docker access")}</summary>
            <small>${t("Direkte SSH til valgt vert","Direct SSH to selected host")} · ${esc(n.ip || "—")}</small>
            <button type="button" data-ssh="password">${t("Sett opp med passord","Set up with password")}</button>
            <div data-auto hidden>
              <small>${t("Passordet brukes én gang for å legge inn en begrenset nøkkel. Det lagres ikke.","Use your password once to install a restricted key. It is not stored.")}</small>
              <div class="tg-login">
                <label>${t("SSH-bruker","SSH user")}<input data-login autocomplete="off" maxlength="64"></label>
                <label>${t("Port","Port")}<input data-ssh-port inputmode="numeric" value="22" maxlength="5"></label>
              </div>
              <button type="button" data-ssh="probe">${t("Hent fingeravtrykk","Get fingerprint")}</button>
              <div data-verify hidden>
                <strong data-target></strong>
                <code data-fingerprint></code>
                <small>${t("Sammenlign med fingeravtrykket fra serverens konsoll.","Compare this with the fingerprint on the server console.")}</small>
                <code data-how></code>
                <label class="tg-pin"><input type="checkbox" data-confirm/>${t("Fingeravtrykket stemmer","Fingerprint matches")}</label>
                <div data-auth hidden>
                  <label>${t("SSH-passord","SSH password")}<input type="password" data-password autocomplete="off" maxlength="4096"></label>
                  <button type="button" data-ssh="install">${t("Installer og test nøkkel","Install and test key")}</button>
                </div>
              </div>
            </div>
            <button type="button" data-ssh="prepare">${t("Manuelt oppsett","Manual setup")}</button>
            <section hidden>
              <label>${t("Legg hele linjen i authorized_keys på serveren.","Add this entire line to authorized_keys on the server.")}
                <textarea readonly rows="4" data-key></textarea>
              </label>
              <label>${t("Brukernavn","Username")}<input data-user autocomplete="off" maxlength="64"></label>
              <label>${t("SSH-port","SSH port")}<input data-port inputmode="numeric" maxlength="5"></label>
              <label>${t("Serverens offentlige SSH-nøkkel","Server SSH public host key")}
                <textarea data-pin rows="3" spellcheck="false" placeholder="ssh-ed25519 …"></textarea>
              </label>
              <small>${t("Hent den fra serveren, f.eks. /etc/ssh/ssh_host_ed25519_key.pub. Bruk aldri en privat nøkkel.","Read it on the server, e.g. /etc/ssh/ssh_host_ed25519_key.pub. Never enter a private key.")}</small>
              <button type="button" data-ssh="enable">${t("Bekreft og koble til","Verify and connect")}</button>
              <button type="button" data-ssh="forget">${t("Koble fra","Disconnect")}</button>
            </section>
            <small role="status"></small>
          </details>` : `<small>${t("Lagre Docker-verten først for å konfigurere SSH.","Save the Docker host first to configure SSH.")}</small>`) : ""}
        <input type="search" autocomplete="off" aria-label="${t("Søk i alle enheter","Search all devices")}" placeholder="${t("Søk etter navn, IP eller MAC","Search by name, IP or MAC")}"/>
        <label class="tg-pin"><input type="checkbox" data-all/>${t("Vis også andre enheter","Include other devices")}</label>
        <div data-list></div>
      </details>`).join("")}
      ${iconPicker(n,this._nb())}
      <label>${t("Rom eller plassering","Room or location")}<input name="location" maxlength="48" value="${esc(n.location)}"/></label>
      <fieldset class="tg-finish">
        <label>${t("Frontfarge","Faceplate color")}<select name="finish">
          ${presets.map(([v,title])=>`<option value="${v}" ${v===preset ? "selected" : ""}>${title}</option>`).join("")}
        </select></label>
        <input type="color" name="paint" aria-label="${t("Egen frontfarge","Custom faceplate color")}" value="${savedColor || defaultColor}"/>
      </fieldset>
      ${!n.children?.length && n.link_type !== "virt" && !n.access_driver && !n.pending && !["Switch", "Router", "Access point"].includes(n.role) ?
        `<details class="tg-advanced"><summary>${t("Avansert","Advanced")}</summary>
        <label>${t("VM-filter", "VM filter")}<select name="vm">
          <option value="">${t("Automatisk", "Automatic")}${vmMatch({...n,is_vm:null}) ? " (VM)" : ""}</option>
          <option value="yes" ${n.is_vm === true ? "selected" : ""}>${t("Virtuell maskin (VM)", "Virtual machine (VM)")}</option>
          <option value="no" ${n.is_vm === false ? "selected" : ""}>${t("Fysisk enhet", "Physical device")}</option>
        </select></label></details>` : ""}
      </section>
      <section data-rack>
      <div class="tg-group-title">${t("Rackplassering","Rack position")}
        <button type="button" class="tg-link" data-unmount>${t("Ta ut av rack","Remove from rack")}</button>
      </div>
      <div class="tg-preview"></div>
      <fieldset class="tg-pair">
        <label>${t("Plass (U)", "Rack U")}<input name="unit" type="number" required min="1" max="${total}" value="${shownUnit || ""}"/></label>
        <label>${t("Høyde (U)", "Height (U)")}<input name="size" type="number" required min="1" max="60" value="${n.size_u || 1}"/></label>
      </fieldset>
      <label>${t("Antall porter", "Port count")}<input name="count" type="number" min="1" max="96" placeholder="Auto" value="${n.port_count || ""}"/></label>
      <label>${t("Diskplasser på fronten","Front drive bays")}<input name="drive_bays" type="number" min="0" max="16" placeholder="8" value="${n.drive_bays ?? ""}"/>
        <small>${t("Velg 0 for en front uten diskskuffer. Tomt felt gir 8.","Enter 0 for a front without drive trays. Leave blank for 8.")}</small>
      </label>
      <label>${t("Diskoppsett · kolonner × rader","Drive layout · columns × rows")}
        <select name="drive_columns"></select>
      </label>
      <label>${t("Plassering av VM-er og containere","VM and container placement")}
        <select name="guest_position">
          ${[["",t("Automatisk","Automatic")],["left",t("Til venstre for diskene","Left of drives")],
             ["right",t("Til høyre for diskene","Right of drives")],["above",t("Over diskene","Above drives")],
             ["below",t("Under diskene","Below drives")]].map(([value,label]) =>
            `<option value="${value}" ${n.guest_position===value?"selected":""}>${label}</option>`).join("")}
        </select>
      </label>
      ${HOST_ROLES.map(({kind}) => `<label>${kind==="vm" ? t("VM-er på fronten","VMs on front") : t("Docker på fronten","Docker on front")}
        <select name="${kind}_display">
          ${[["",t("Automatisk","Automatic")],
             ["icons",t("Store ikoner","Large icons")],
             ["count",t("Bare antall","Count only")],
             ["names",t("Flere navn","More names")],
             ["details",t("Navn og IP-adresser","Names and IP addresses")],
             ["hidden",t("Skjul på fronten","Hide on front")]].map(([value,label]) =>
            `<option value="${value}" ${n[kind+"_display"]===value?"selected":""}>${label}</option>`).join("")}
        </select>
      </label>`).join("")}
      <small data-host-hint>${t("På 1U vises bare antall. På større fronter tilpasses listen til ledig plass.","1U servers show counts only. Taller servers fit the list to the available space.")}</small>
      <fieldset class="tg-bays" data-bay-picker hidden>
        <legend></legend>
        <div class="tg-slots" data-slots></div>
        <input type="search" autocomplete="off" placeholder="${t("Søk etter navn eller entitets-ID","Search by name or entity ID")}" aria-label="${t("Søk etter diskentitet","Search drive entities")}"/>
        <select></select>
        <small>${t("Velg en diskplass og en entitet. En strek under nummeret viser en kobling.","Choose a slot and an entity. Underlined numbers have links.")}</small>
      </fieldset>
      ${rackBox?.suggested ? `<label class="tg-pin"><input type="checkbox" name="pin"/>${t("Fest foreslått plassering","Pin suggested position")}</label>` : ""}
      </section>
      <section>
      <div class="tg-group-title">${t("Tilkobling","Connection")}</div>
      ${n.guestKind ? `<small>${t("Endre tildelingen på verten.","Change this assignment on the host.")}</small>` : ""}
      <div class="tg-modes" role="group" ${targets.length && !n.guestKind ? "" : "hidden"} aria-label="${t("Tilkobling","Connection")}">
        <button type="button" data-mode="auto">${t("Automatisk","Automatic")}</button>
        <button type="button" data-mode="manual">${t("Manuell","Manual")}</button>
      </div>
      <div class="tg-route">${detected ? `${esc(detected)}<small>${esc(signal)}</small>` :
        `<small>${n.manual_link ? t("Lagre for å bruke automatisk kartlegging.","Save to restore automatic mapping.") :
          t("Ingen kjent tilkobling ennå.","No known connection yet.")}</small>`}</div>
      <fieldset data-manual>
        <label>${t("Koblet til", "Connected to")}<select name="parent" required>
          <option value="">${t("Velg enhet","Select device")}</option>
          ${targets.map((v) => `<option value="${esc(v.id)}" ${v.id === parent ? "selected" : ""}>${esc(label(v))}</option>`).join("")}
        </select></label>
        <label>${t("Type","Type")}<select name="kind">${kindNames.map(([k,v])=>
          `<option value="${k}" ${n.link_type === k ? "selected" : ""}>${v}</option>`).join("")}</select></label>
        <fieldset class="tg-pair" data-ports>
          <label>${t("Port på valgt enhet", "Upstream port")}<input name="port" required maxlength="40" value="${esc(wired ? n.port : "")}" placeholder="ether1"/></label>
          <label>${t("Egen port", "Local port")}<input name="peer" maxlength="40" value="${esc(wired ? n.peer_port : "")}"/></label>
        </fieldset>
      </fieldset>
      <small data-medium>${t("Trykk på kabelen i kartet for å endre kabeltype.","Select the cable on the map to change its medium.")}</small>
      </section>
      </div>
      <footer>
        <div class="tg-form-status" role="status"></div>
        <div class="tg-actions">
          <button type="button" data-forget hidden>${t("Glem enhet","Forget device")}</button>
          <button type="button" data-close>${t("Avbryt","Cancel")}</button>
          <button type="submit">${t("Lagre","Save")}</button>
        </div>
      </footer>
    </form>`;
    this._item = n;
    this._notice.textContent = "";
    const form = this._bar.querySelector("form");
    const forget = form.querySelector("[data-forget]");
    forget.hidden = !this._canForget(n);
    forget.onclick = () => this._forgetDevice(n,form);
    const {finish, paint, vm, kind, unit, count, port, device_type: type} = form.elements;
    const {drive_bays:bays, drive_columns:columns, guest_position:position, location:room, size} = form.elements;
    let preferredColumns = n.drive_columns || "";
    const ssh = form.querySelector(".tg-ssh");
    const login = ssh && setupDockerLogin(ssh,this._hass,n,this._config.entry_id,t);
    if (ssh) ssh.onclick = async ev => {
      const action = ev.target.dataset.ssh;
      if (!action || ssh.dataset.busy) return;
      const msg = {type:"topograph/docker_ssh", node_id:id, action};
      if (this._config.entry_id) msg.entry_id = this._config.entry_id;
      const status = ssh.querySelector("[role=status]");
      const user = ssh.querySelector("[data-user]"), port = ssh.querySelector("[data-port]");
      const key = ssh.querySelector("[data-key]"), pin = ssh.querySelector("[data-pin]");
      if (action === "enable") {
        Object.assign(msg,{username:user.value.trim(),port:Number(port.value),server_key:pin.value.trim()});
        if (!msg.username || !Number.isInteger(msg.port) || msg.port<1 || msg.port>65535 ||
            !/^(ssh-|ecdsa-)/.test(msg.server_key)) {
          status.textContent = t("Kontroller brukernavn, port og offentlig vertsnøkkel.","Check username, port and public host key.");
          return;
        }
      }
      if (action === "forget" && !window.confirm(t("Slette den lokale nøkkelen for denne verten? Fjern også linjen i authorized_keys på serveren.","Delete this host's local key? Also remove the authorized_keys line on the server."))) return;
      ssh.dataset.busy = "true";
      status.textContent = t("Venter…","Please wait…");
      try {
        if (await login(action)) return;
        const answer = await this._hass.connection.sendMessagePromise(msg);
        if (action === "prepare") {
          ssh.querySelector("section").hidden = false;
          key.value = answer.authorized_key;
          user.value = answer.username;
          port.value = answer.port;
          key.select();
          status.textContent = answer.enabled ? t("Tilkoblet","Connected") : "";
        } else {
          ssh.querySelector("section").hidden = true;
          key.value = pin.value = "";
          status.textContent = answer.enabled ? t("Tilkoblet","Connected") + " · " + answer.endpoints + " IPv4" : t("Koblet fra","Disconnected");
        }
      } catch {
        status.textContent = t("Kontroller SSH-tilgang, vertsnøkkel og Docker-rettigheter.","Check SSH access, host key and Docker permissions.");
      } finally {
        delete ssh.dataset.busy;
      }
    };
    form.guests = guestEditor(form,this._tree,id,this._guestLinks,this._nb(),() => this._render(true));
    form.bayEditor = bayEditor(form.querySelector("[data-bay-picker]"), this._bayLinks?.[id] || {},
      this._hass?.states || {},this._nb(),() => this._render(true));
    const entityField = form.elements.linked_entity.closest("fieldset");
    const entity = form.elements.linked_entity;
    const search = entityField.querySelector("[data-filter]");
    const hint = entityField.querySelector("[data-entity-hint]");
    const savedEntity = this._entityLinks?.[id] || "";
    entity.dataset.original = savedEntity;
    let entityType, choices = [];
    const updateEntities = (fields) => {
      const enabled = fields.entity && this._entityLinks != null;
      entityField.hidden = entityField.disabled = !enabled;
      if (!enabled) return;
      if (entityType !== fields.type) {
        const selected = entityType === undefined || (entity.value && !matchesEntity(fields.type,entity.value))
          ? savedEntity : entity.value;
        entityType = fields.type;
        choices = entityChoices(this._hass?.states || {},entityType);
        search.value = "";
        search.hidden = choices.length <= 10;
        entity.innerHTML = entityOptions(choices,selected,"",this._nb());
      }
      const current = entity.value && choices.find(c => c.id === entity.value);
      hint.textContent = entity.value && !current
        ? t("Koblingen er utilgjengelig for denne typen. Velg en annen entitet eller fjern koblingen.",
            "This link is unavailable for this type. Select another entity or remove the link.")
        : choices.length ? t("Trykk på enheten utenfor redigering for å åpne entiteten.","Tap the device outside edit mode to open the entity.")
          : t("Ingen tilgjengelige entiteter av denne typen.","No entities available for this type.");
    };
    search.oninput = () => {
      entity.innerHTML = entityOptions(choices,entity.value,search.value,this._nb());
    };
    search.onkeydown = ev => {
      if (ev.key === "Enter") { ev.preventDefault(); entity.focus(); }
    };
    let mounted = !!rackBox, manual = !!n.manual_link;
    const picker = form.querySelector(".tg-icons");
    const previewIcon = (suggested,draft) => {
      const selected = form.elements.icon.value;
      const auto = type.value || suggested, key = selected || auto;
      const name = k => typeName(k,this._nb());
      type.options[0].textContent = t("Automatisk","Automatic") + " · " + suggestionLabel(draft,suggested,this._nb());
      const autoLabel = t("Følg enhetstype","Match device type") + " · " + name(auto);
      const reset = picker.querySelector("label");
      reset.title = autoLabel;
      reset.querySelector("span").textContent = autoLabel;
      reset.querySelector("input").setAttribute("aria-label",autoLabel);
      reset.querySelector("svg").innerHTML = iconPath(auto,0,0,"currentColor");
      picker.querySelector("summary span").textContent = selected ? name(key) : autoLabel;
      picker.querySelector("summary svg").innerHTML = iconPath(key,0,0,"currentColor");
      form.querySelector(".tg-identity svg").innerHTML = iconPath(key,0,0,"currentColor");
      picker.dataset.preview = key;
      this._render(true);
    };
    const update = () => {
      const draft = {...n, name:form.elements.namedItem("name").value.trim(), device_type:type.value};
      if (draft.name !== n.name) draft.name_from_vendor = false;
      const fields = editorFields(draft,{mounted,manual,vm:vm?.value,kind:kind.value,
        hasGrid:!!rackBox?.cells.length && (rackBox.requiresGrid || type.value !== "server")});
      const show = (el, active) => {
        el.hidden = !active;
        if ("disabled" in el) el.disabled = !active;
      };
      show(form.querySelector("[data-mount]"), fields.canMount && !mounted);
      show(form.querySelector("[data-rack]"), fields.inRack);
      show(unit.closest("fieldset"), fields.inRack);
      for (const [input, active] of [[count,fields.count],[bays,fields.bays],[room,fields.location]]) {
        show(input.parentElement, active);
        input.disabled = !active;
      }
      show(form.querySelector(".tg-finish"), fields.color);
      show(form.querySelector(".tg-hosts"), fields.hosts);
      let hostVisible = false;
      let hasPanel = false;
      for (const {kind,key} of HOST_ROLES) {
        const select = form.elements[kind+"_display"];
        const active = fields.bays && (form.elements[key].checked || (kind==="vm" && n.autoHost));
        show(select.parentElement,active);
        select.disabled = !active;
        hostVisible ||= active;
        hasPanel ||= active && !["count","hidden"].includes(select.value);
      }
      show(form.querySelector("[data-host-hint]"),hostVisible);
      const autoHostHint = form.querySelector("[data-auto-host]");
      if (autoHostHint) show(autoHostHint,fields.hosts && !form.elements.vm_host.checked);
      form.guests.update(fields.hosts);
      const slots = bays.value === "" ? 8 : bays.valueAsNumber;
      const units = size.validity.valid ? size.valueAsNumber : n.size_u || 1;
      const grid = fields.bays && bays.validity.valid && slots>0;
      if (grid && columns.dataset.grid !== slots+"-"+units) {
        columns.dataset.grid = slots+"-"+units;
        const auto = driveColumns(slots,units);
        const layouts = Array.from({length:slots},(_,i)=>i+1).filter(c=>driveColumns(slots,units,c)===c && slots%c===0);
        columns.innerHTML = `<option value="">${t("Automatisk","Automatic")} · ${auto} × ${Math.ceil(slots/auto)}</option>` +
          layouts.map(c=>`<option value="${c}">${c} × ${slots/c}</option>`).join("");
        columns.value = layouts.includes(+preferredColumns) ? preferredColumns : "";
      }
      columns.disabled = !grid || units===1 || slots===1;
      show(columns.parentElement,!columns.disabled);
      position.disabled = !grid || !hasPanel || units===1;
      show(position.parentElement,!position.disabled);
      const slotGrid = form.querySelector("[data-slots]");
      const across = driveColumns(slots,units,+columns.value);
      slotGrid.style.gridTemplateColumns = grid && across<=6 ? `repeat(${across},minmax(0,1fr))` : "";
      form.bayEditor.setCount(fields.bays && this._bayLinks && bays.validity.valid ? slots : 0);
      updateEntities(fields);
      show(form.querySelector(".tg-route"), !manual);
      show(form.querySelector("[data-manual]"), manual);
      show(form.querySelector("[data-ports]"), fields.wired && !!form.elements.parent.value);
      show(form.querySelector("[data-medium]"), editableCable({node:n}) && (manual ? fields.wired : wired));
      for (const btn of form.querySelectorAll("[data-mode]")) {
        btn.setAttribute("aria-pressed",String((btn.dataset.mode==="manual") === manual));
      }
      form.dataset.placed = mounted ? "yes" : "no";
      previewIcon(fields.suggested,draft);
    };
    picker.onchange = update;
    entity.onchange = update;
    type.onchange = update;
    form.querySelector(".tg-hosts").onchange = ev => {
      update();
      const details = form.querySelector('[data-guests="'+ev.target.name.split("_")[0]+'"]');
      if (details && ev.target.checked) details.open = true;
    };
    for (const input of [room,bays,count,size]) input.oninput = update;
    columns.onchange = () => { preferredColumns = columns.value; update(); };
    position.onchange = update;
    for (const {kind} of HOST_ROLES) form.elements[kind+"_display"].onchange = update;
    form.elements.namedItem("name").oninput = update;
    form.querySelector("[data-mount]").onclick = () => {
      mounted = true;
      update();
      unit.focus();
    };
    form.querySelector("[data-unmount]").onclick = () => { mounted = false; update(); };
    for (const btn of form.querySelectorAll("[data-mode]")) {
      btn.onclick = () => { manual = btn.dataset.mode === "manual"; update(); };
    }
    if (vm) vm.onchange = update;
    kind.onchange = update;
    form.elements.parent.onchange = () => {
      port.value = wired && form.elements.parent.value === parent ? n.port || "" : "";
      update();
    };
    finish.onchange = () => {
      if (finish.value !== "custom") paint.value = finish.value || defaultColor;
      this._render(true);
    };
    paint.oninput = () => {
      finish.value = "custom";
      this._render(true);
    };
    this._initialRackUnit = shownUnit;
    update();
    this._bar.showModal();
    if (slot && form.bayEditor.active) return form.bayEditor.focus(slot);
  }

  _saveForm(ev) {
    ev.preventDefault();
    const f = Object.fromEntries(new FormData(ev.target)),
      n = this._item;
    const patch = {};
    const guests = ev.target.guests.changes();
    if (Object.keys(guests).length) patch.guest_links = guests;
    if (f.linked_entity !== undefined && f.linked_entity !== ev.target.elements.linked_entity.dataset.original) {
      patch.linked_entity = f.linked_entity || null;
    }
    if (f.device_type !== undefined && f.device_type !== iconKey(n.device_type)) patch.device_type = f.device_type || null;
    for (const {key,kind} of HOST_ROLES) {
      const input = ev.target.elements[key];
      if (!input.matches(":disabled") && input.checked !== !!n[key]) patch[key] = input.checked || null;
      const display = kind+"_display";
      if (f[display] !== undefined && f[display] !== (n[display] || "")) patch[display] = f[display] || null;
    }
    if (f.location !== undefined && f.location.trim() !== (n.location || "")) patch.location = f.location.trim() || null;
    if (f.drive_bays !== undefined) {
      const bays = f.drive_bays === "" ? null : Number(f.drive_bays);
      if (bays !== (n.drive_bays ?? null)) patch.drive_bays = bays;
      if (f.drive_columns !== undefined && (+f.drive_columns || null) !== (n.drive_columns ?? null))
        patch.drive_columns = +f.drive_columns || null;
      if (f.guest_position !== undefined && f.guest_position !== (n.guest_position || ""))
        patch.guest_position = f.guest_position || null;
      const edits = ev.target.bayEditor.changes();
      if (Object.keys(edits).length) patch.bay_links = edits;
    }
    if (f.icon !== undefined && f.icon !== iconKey(n.icon)) patch.icon = f.icon || null;
    const unit = +f.unit || null, size = +f.size, count = +f.count || null;
    const finish = f.finish ? f.paint : null;
    if (f.finish !== undefined && finish !== validFaceColor(n.face_color)) patch.face_color = finish;
    if (f.count !== undefined && count !== (n.port_count || null)) patch.port_count = count;
    if (ev.target.dataset.placed === "no" && this._initialRackUnit) {
      patch.rack_unit = null;
      patch.rack_hidden = true;
    } else if (f.unit !== undefined &&
        (f.pin || unit !== this._initialRackUnit || size !== (n.size_u || 1))) {
      if (unit && unit + size - 1 > this._layout.rack.totalU) {
        ev.target.querySelector(".tg-form-status").textContent = this._t("Enheten får ikke plass i racket.", "The device extends beyond the rack.");
        return;
      }
      patch.rack_unit = unit;
      patch.size_u = size;
    }
    if (patch.rack_unit) patch.rack_hidden = null;
    if (f.vm !== undefined) {
      const vm = f.vm ? f.vm === "yes" : null;
      if (vm !== (n.is_vm ?? null)) patch.is_vm = vm;
    }
    if (f.name.trim() !== (n.name || "")) patch.name = f.name.trim() || null;
    if (f.parent) {
      if (n.manual_link && n.link_type === "fiber" && f.kind === "eth" && f.parent === n.parent &&
          f.port?.trim() === n.port && (f.peer?.trim() || "") === (n.peer_port || "")) f.kind = "fiber";
      const wired = ["eth", "fiber"].includes(f.kind);
      const port = wired ? f.port?.trim() : "", peer = wired ? f.peer?.trim() : "";
      if (!port && wired) {
        ev.target.querySelector(".tg-form-status").textContent = this._t(
          "Oppgi port på valgt enhet.",
          "Enter a port on the selected device.",
        );
        return;
      }
      if (!n.manual_link || f.parent !== n.parent || f.kind !== n.link_type ||
          (wired && (port !== (n.port || "") || peer !== (n.peer_port || "")))) {
        patch.link = { parent: f.parent, type: f.kind };
        if (port) patch.link.port = port;
        if (peer) patch.link.peer_port = peer;
      }
    } else if (n.manual_link) patch.link = null;
    if (!Object.keys(patch).length) {
      return this._closeEditor();
    }
    this._sendPlacement(n.id, patch, ev.target);
  }

  _onPointerDown(ev) {
    if (ev.target.closest("[data-jack]")) return;
    if (!this._editing() || this._drag || ev.button !== 0 || ev.isPrimary === false) return;
    const group = ev.target.closest("[data-id]");
    if (!group) return;
    const id = group.dataset.id;
    const box = this._boxes.find((b) => b.node.id === id);
    if (!box || box.node.guestKind) return;
    ev.stopPropagation();
    ev.preventDefault();
    const slot = Number(ev.target.closest("[data-bay]")?.dataset.bay);
    this._drag = { id, box, slot, pointer: ev.pointerId, x: ev.clientX, y: ev.clientY };
    this._wrap.setPointerCapture(ev.pointerId);
  }

  _onPointerMove(ev) {
    const d = this._drag;
    if (!d || ev.pointerId !== d.pointer) return;
    if (!d.moved && Math.hypot(ev.clientX - d.x, ev.clientY - d.y) < 5) return;
    d.moved = true;
    const svg = this._wrap.querySelector(".tg-elevation");
    const p = new DOMPoint(ev.clientX, ev.clientY).matrixTransform(svg.getScreenCTM().inverse());
    const size = d.box.node.size_u || 1;
    const pitch = this._layout.rack.pitch;
    const unit = Math.floor(p.y / pitch) + 1;
    const inside = p.x >= 0 && p.x <= RACK_W && unit >= 1 && unit <= this._layout.rack.totalU;
    d.unit = inside ? unit : null;
    d.tooTall = inside && unit + size - 1 > this._layout.rack.totalU;
    d.blocked =
      inside &&
      (d.tooTall ||
        this._layout.rackBoxes.some(
          (b) =>
            b.node.id !== d.id &&
            !b.suggested &&
            unit < b.node.rack_unit + (b.node.size_u || 1) &&
            unit + size > b.node.rack_unit,
        ));
    const color = d.blocked ? "#ff725f" : "#40d9ba";
    const text = d.tooTall ? this._t("For høy", "Too tall") : d.blocked
      ? this._t("Opptatt", "Occupied")
      : inside
        ? "U" + unit
        : d.box.rack
          ? this._t("Ta ut av racket", "Remove from rack")
          : this._t("Dra til racket", "Drag onto rack");
    svg.querySelector(".tg-guide").innerHTML =
      (inside
        ? `<rect x="0" y="${(unit - 1) * pitch}" width="${RACK_W}" height="${size * pitch}" fill="${color}" fill-opacity=".22" stroke="${color}" stroke-width="3"/>`
        : "") +
      `<g transform="translate(${p.x - 91} ${p.y - 46})"><rect width="182" height="40" fill="#10171e" stroke="${color}" rx="6"/>
        <text x="91" y="16" fill="#fff" text-anchor="middle" font-size="13">${clipped(d.box.node.name || d.id, 21)}</text>
        <text x="91" y="32" fill="${color}" text-anchor="middle" font-size="12">${text}</text></g>`;
  }

  _finish(ev, cancel = false) {
    const d = this._drag;
    if (!d || ev.pointerId !== d.pointer) return;
    if (!cancel) this._onPointerMove(ev);
    this._drag = null;
    this._suppressClick = Date.now() + 250;
    this._render(true);
    if (cancel) return;
    if (!d.moved) return this._inspect(d.id,d.slot);
    if (d.blocked) {
      this._notice.textContent = d.tooTall ?
        this._t("Enheten får ikke plass i racket.", "The device extends beyond the rack.") : this._t(
        "Plassen er opptatt. Velg en ledig rad.",
        "Occupied. Choose a free row.",
      );
      return;
    }
    if (!d.box.rack && d.unit === null) return;
    if (d.box.suggested || d.unit !== (d.box.node.rack_unit || null))
      this._sendPlacement(d.id, { rack_unit: d.unit, rack_hidden: d.unit ? null : true });
  }

  async _clearReservation(id) {
    const item = this._reserved.find(c => c.id === id);
    if (!item || !await this._confirmRelease(null, item.slot.unit, [item])) return;
    return this._sendPlacement(id, {clear_reservation: item.slot});
  }

  _canForget(node) {
    return this._hass?.user?.is_admin === true && node?.discovery === "stale" &&
      !!node.last_seen && this._forgettable?.[node.id] === node.last_seen;
  }

  _editorBusy(form, busy) {
    form.setAttribute("aria-busy", String(busy));
    for (const el of form.querySelectorAll("header, .tg-sections, .tg-actions")) el.inert = busy;
  }

  async _forgetDevice(node, form) {
    if (!this._canForget(node)) return;
    const t = (no,en) => this._t(no,en);
    const title = t("Glem enhet?", "Forget device?");
    const address = [node.ip || node.last_ip,node.mac].filter(Boolean).join(" · ");
    const detail = [node.port,seenLabel(node,this._nb())].filter(Boolean).join(" · ");
    const content = `<p class="tg-last-link"><strong>${esc(node.name || node.id)}</strong>
      <span>${esc(address)}</span><span>${esc(detail)}</span></p>
      <p>${t("Sletter siste kjente tilkobling fra kartet. Lagrede innstillinger beholdes. Enheten vises igjen hvis den oppdages på nytt.",
        "Remove the last known connection from the map. Saved settings are kept. The device will reappear if detected again.")}</p>`;
    if (!await this._confirmAction(title,content,t("Glem enhet","Forget device"),true)) return;
    const changed = t("Enheten er oppdatert. Ingen historikk ble slettet.","The device changed. No history was deleted.");
    if (!this._bar.contains(form)) return;
    const notice = form.querySelector(".tg-form-status");
    if (!this._canForget(node)) {
      notice.textContent = changed;
      return;
    }
    const msg = {type:"topograph/forget_device",node_id:node.id,last_seen:node.last_seen};
    if (this._config.entry_id) msg.entry_id = this._config.entry_id;
    this._editorBusy(form,true);
    notice.textContent = t("Fjerner siste tilkobling…","Removing last connection…");
    try {
      await this._hass.connection.sendMessagePromise(msg);
      if (this._bar.contains(form)) this._closeEditor();
      this._notice.textContent = t("Siste tilkobling er fjernet. Enheten kan oppdages på nytt.",
        "Last connection removed. The device can be discovered again.");
    } catch (e) {
      this._editorBusy(form,false);
      notice.textContent = e.code === "device_changed" ? changed :
        t("Kunne ikke glemme enheten. Prøv igjen.","Could not forget the device. Try again.");
    }
  }

  async _confirmRelease(node, unit, conflicts) {
    const t = (no, en) => this._t(no, en);
    const title = node
      ? `${t("Flytt", "Move")} ${node.name || node.ip || node.id} ${t("til", "to")} U${unit}?`
      : t("Frigjør rackplass?", "Release rack position?");
    const action = node ? t("Frigjør og flytt", "Release and move") : t("Frigjør plass", "Release position");
    const content = `<ul>${conflicts.map(c => `<li>${esc(c.label)}</li>`).join("")}</ul>
      <p>${t("Bare rackplasseringen ovenfor fjernes. Enheter, kabling og andre innstillinger beholdes.",
        "Only the listed rack positions will be cleared. Devices, cabling and other settings are kept.")}</p>`;
    return this._confirmAction(title,content,action);
  }

  async _confirmAction(title,content,action,forget=false) {
    const dialog = this.shadowRoot.querySelector(".tg-release");
    if (dialog.open) return false;
    const t = (no, en) => this._t(no, en);
    dialog.returnValue = "";
    dialog.innerHTML = `<h3 id="tg-release-title">${esc(title)}</h3>${content}
      <form method="dialog"><button autofocus value="cancel">${t("Avbryt", "Cancel")}</button>
        <button value="confirm" class="${forget?"tg-forget":""}">${esc(action)}</button></form>`;
    const closed = new Promise(resolve => dialog.addEventListener("close", resolve, {once:true}));
    dialog.showModal();
    await closed;
    return dialog.returnValue === "confirm";
  }

  async _sendPlacement(id, patch, form = null) {
    const msg = { type: "topograph/set_placement", node_id: id, ...patch };
    if (this._config.entry_id) msg.entry_id = this._config.entry_id;
    if (patch.rack_unit && this._reserved?.length) {
      const node = this._boxes.find(b => b.node.id === id)?.node;
      if (!node) return;
      const end = patch.rack_unit + (patch.size_u || node.size_u || 1);
      const conflicts = this._reserved.filter(({slot}) =>
        slot.unit < end && patch.rack_unit < slot.unit + slot.height);
      if (conflicts.length) {
        if (!await this._confirmRelease(node, patch.rack_unit, conflicts)) return;
        msg.release = Object.fromEntries(conflicts.map(c => [c.id, c.slot]));
      }
    }
    if (form && !this._bar.contains(form)) return;
    const notice = form ? form.querySelector(".tg-form-status") : this._notice;
    if (form) this._editorBusy(form,true);
    notice.textContent = this._t("Lagrer…", "Saving…");
    try {
      await this._hass.connection.sendMessagePromise(msg);
      this._notice.textContent = patch.clear_reservation
        ? this._t("Rackplassen er frigjort.", "Rack position released.") : this._t("Lagret", "Saved");
      if (form && this._bar.contains(form)) this._closeEditor();
    } catch (e) {
      if (form) this._editorBusy(form,false);
      const occupied = /^U(\d+) is occupied$/.exec(e.message);
      const reason = occupied ? this._t(`U${occupied[1]} er opptatt.`, e.message) :
        e.message === "Rack positions changed" ? this._t("Rackplasseringene er endret. Prøv igjen.", e.message) :
          e.message || e.code || "";
      notice.textContent = this._t("Kunne ikke lagre. ", "Save failed. ") + reason;
    }
  }

  _render(force = false) {
    this._ensureShell();
    if (this._drag || this._wireEditor.open || !this._config) return;
    if (!this._tree) {
      this._wrap.textContent = this._t("Venter på nettverkskart…", "Waiting for topology…");
      return;
    }
    const cfg = { ...this._config, edit: this._editing(), expanded: this._expanded, nb: this._nb(),
      neighborsOpen: this._wrap.querySelector(".tg-neighbors")?.open };
    const rack = cfg.layout === "rack";
    cfg.editCables = rack && !!this._hass?.user?.is_admin && (cfg.edit || cfg.tap_action !== "none");
    if (!cfg.edit && this._bar.open) this._closeEditor(false);
    const form = this._bar.querySelector("form");
    const fields = form?.elements;
    if (form) form.querySelector("[data-forget]").hidden = !this._canForget(this._item);
    cfg.guestLinks = this._guestLinks;
    const stamp = [this._tree, this._config, cfg.edit, this._hass?.language, this._entityLinks, this._bayLinks, this._guestLinks];
    if (rack && this._bayLinks) {
      cfg.bayLinks = this._bayLinks;
      cfg.bayStates = this._hass?.states;
      if (cfg.edit && form?.bayEditor?.active) {
        cfg.bayLinks = {...cfg.bayLinks,[this._item.id]:form.bayEditor.draft};
        cfg.bayFocus = {id:this._item.id,slot:form.bayEditor.active};
      }
      for (const slots of Object.values(cfg.bayLinks)) {
        for (const id of Object.values(slots)) stamp.push(cfg.bayStates?.[id]);
      }
    }
    for (const id of Object.values(this._entityLinks || {})) {
      const state = this._hass?.states?.[id];
      stamp.push(state ? state.attributes?.friendly_name || id : null);
    }
    if (!force && stamp.length === this._stamp?.length && stamp.every((v, i) => v === this._stamp[i])) return;
    this._stamp = stamp;
    if (rack && cfg.edit && fields?.icon) {
      cfg.iconPreview = {id:this._item.id, key:this._bar.querySelector(".tg-icons").dataset.preview};
      if (this._guestLinks && !fields.vm_host.matches(":disabled")) {
        cfg.guestLinks = {...this._guestLinks,[this._item.id]:form.guests.assignments};
        cfg.hostPreview = {id:this._item.id,device_type:"server",
          vm_host:fields.vm_host.checked,docker_host:fields.docker_host.checked};
      }
    }
    if (rack && cfg.edit && fields?.finish && !fields.finish.matches(":disabled")) {
      cfg.preview = {id:this._item.id, color:fields.finish.value ? fields.paint.value : null};
    }
    const t = (no, en) => this._t(no, en);
    const { tree, docker, vms } = visibleTree(this._tree, cfg);
    this._reserved = cfg.reserved = rack && cfg.edit
      ? hiddenReservations(this._tree, tree, this._reservations, cfg.nb) : [];
    this._visibleTree = tree;
    const all = flatten(tree, true).map((e) => e.node);
    // Only edit the disposable rendering copy. Discovery and filtering keep the original data.
    if (cfg.iconPreview) {
      const draft = all.find(n => n.id === cfg.iconPreview.id);
      if (draft) {
        draft.device_type = fields.device_type.value || null;
        const name = fields.namedItem("name").value.trim();
        if (name && name !== draft.name) {
          draft.name_from_vendor = false;
          delete draft.hostname;
        }
        draft.name = name || draft.name;
        for (const {key,kind} of HOST_ROLES) {
          draft[key] = fields[key].checked || null;
          draft[kind+"_display"] = fields[kind+"_display"].value || null;
        }
        if (!fields.location.disabled) draft.location = fields.location.value.trim();
        if (!fields.drive_bays.disabled) {
          draft.drive_bays = fields.drive_bays.value === "" ? null : fields.drive_bays.valueAsNumber;
          draft.drive_columns = +fields.drive_columns.value || null;
          draft.guest_position = fields.guest_position.value || null;
          if (fields.size.validity.valid) draft.size_u = fields.size.valueAsNumber;
        }
        if (!fields.count.disabled) draft.port_count = +fields.count.value || null;
      }
    }
    for (const node of all) {
      const editing = cfg.iconPreview && cfg.iconPreview.id === node.id;
      const id = editing && !fields.linked_entity.matches(":disabled") ? fields.linked_entity.value : this._entityLinks?.[node.id];
      if (id) bindEntity(node,id,this._hass?.states);
      if (editing) this._bar.querySelector(".tg-identity strong").textContent = node.entityName || node.name || node.ip || node.id;
    }
    const waiting = all.filter(n => n.pending).map(n => n.model || n.name || n.ip || n.id);
    this.shadowRoot.querySelector(".tg-loading").textContent = waiting.length
      ? t("Henter nettverksdata fra ", "Loading network data from ") + waiting.join(", ") + "…"
      : "";
    const pending = all.filter((n) => n.access_driver);
    this._layout = rack ? computeRack(tree, cfg) : null;
    const unlocated = this._layout?.unlocated ?? tree.children.filter(n => n.link_type === "unknown" && !n.children.length);
    const mapped = all.filter(n => !n.portMarker && !unlocated.includes(n));
    const access = this.shadowRoot.querySelector(".tg-access");
    if (this._hass?.user?.is_admin !== false && pending.length) {
      const open = access.querySelector("details")?.open;
      const notices = pending.filter(needsPortAccess).map(n =>
        `<div class="tg-port-info"><strong>${esc(n.name || n.model)} · ${esc(n.ip)}</strong> — ${t("For å finne portene trenger Topograph SNMP-lesetilgang.", "Topograph needs SNMP read access to identify ports.")}
        <a href="/config/integrations">${t("Konfigurer under Oppdaget", "Configure under Discovered")}</a></div>`).join("");
      access.innerHTML = notices + `<details ${open ? "open" : ""}><summary>${pending.length} ${pending.length === 1 ? t("enhet kan gi port- eller Wi-Fi-data", "device may provide port or Wi-Fi data") : t("enheter kan gi port- eller Wi-Fi-data", "devices may provide port or Wi-Fi data")}</summary>
        ${pending.map((n) => `<div>${esc(n.name)} · ${esc(n.ip)} · ${esc(n.access_driver)}</div>`).join("")}
        <a href="/config/integrations">${t("Gi lesetilgang under Oppdaget i Home Assistant", "Grant read access under Discovered in Home Assistant")}</a></details>`;
    } else access.replaceChildren();
    this._boxes = rack ? [...this._layout.rackBoxes, ...this._layout.flankBoxes,
      ...unlocated.map(node => ({node}))] : [];
    if (form) {
      // Keep the dashboard still while the dialog previews the edited face.
      const box = this._layout.rackBoxes.find(b => b.node.id === this._item.id);
      const preview = form.querySelector(".tg-preview");
      preview.innerHTML = box && form.dataset.placed === "yes"
        ? `<svg viewBox="-2 ${box.y+box.inset-2} ${box.w+4} ${box.h-2*box.inset+4}">${rackBoxMarkup(box,cfg,true)}</svg>` : "";
      return;
    }
    const conflicts = this._layout?.conflicts.size;
    const overflow = this._layout?.overflow.size;
    const outside = overflow ? t(
      "Lagrede plasseringer utenfor racket vises på siden. Øk rackhøyden eller flytt enhetene.",
      "Saved positions outside the rack appear at the side. Increase the rack height or move the devices.",
    ) : "";
    const hint = conflicts
      ? t(
          "Flere enheter har samme plass. Flytt de gule kortene til ledige rader.",
          "Conflicting placements. Move the amber cards to free rows.",
        )
      : this._reserved.length
        ? t("Trykk på en gul rad for å frigjøre den, eller dra en enhet dit.", "Select an amber row to release it, or drag a device onto it.")
        : "";
    this._wrap.classList.toggle("rack", rack);
    this._highlighted = null;
    this._wrap.innerHTML = rack ? renderRack(tree, cfg, this._layout) : renderTopology(tree, cfg);
    const summary = mapSummary(mapped, {
      unlocated:unlocated.length, docker, vms, nb:cfg.nb, edit:cfg.edit, placementHint:hint,
      suggested:this._layout?.rackBoxes.some(b => b.suggested),
      canEdit:rack && this._hass?.user?.is_admin !== false,
    });
    this._summaryBar.innerHTML = rack ? "" : summary;
    this._footer.innerHTML = rack
      ? wanSummary(mapped,cfg) + rackLegend(cfg) +
        (outside || hint ? `<div class="tg-placement">${[outside,hint].filter(Boolean).join(" ")}</div>` : "") +
        `<div class="tg-summary">${summary}</div>`
      : "";
  }
}

// Visual config editor (layout + options).
// ---------------------------------------------------------------------------
const BOOL_OPTS = [
  ["auto_rack", "Suggest rack positions for network equipment and servers", "Foreslå plassering for nettverksutstyr og servere"],
  ["show_legend", "Show legend", "Vis tegnforklaring"],
  ["show_ports", "Show port grid (rack)", "Vis porter i racket"],
  ["show_docker", "Show likely Docker containers", "Vis antatte Docker-containere"],
  ["show_virtual", "Show virtual machines (VMs)", "Vis virtuelle maskiner (VM)"],
  ["show_unconfirmed", "Show unconfirmed devices without a port", "Vis ubekreftede enheter uten port"],
  ["multiline_labels", "Multi-line labels", "Vis etiketter over flere linjer"],
];

class TopographCardEditor extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
  }

  setConfig(config) {
    this._config = { ...config };
    delete this._config.edit;
    this._render();
  }

  set hass(hass) {
    const changed = this._hass?.language !== hass?.language;
    this._hass = hass;
    if (changed) this._render();
  }

  _emit(patch) {
    this._config = { ...this._config, ...patch };
    this.dispatchEvent(
      new CustomEvent("config-changed", {
        detail: { config: this._config },
        bubbles: true,
        composed: true,
      }),
    );
  }

  _render() {
    const c = { ...DEFAULTS, ...this._config };
    const norwegian = /^(nb|nn|no)/.test(this._hass?.language || "");
    const t = (no,en) => norwegian ? no : en;
    const bools = BOOL_OPTS.map(
      ([key, label, nb]) => `
      <div class="row">
        <label for="tg-${key}">${norwegian && nb ? nb : label}</label>
        <input id="tg-${key}" type="checkbox" data-key="${key}" ${c[key] ? "checked" : ""} />
      </div>`,
    ).join("");
    this.shadowRoot.innerHTML = `
      <style>${EDITOR_STYLES}</style>
      <div class="row">
        <label for="tg-layout">${t("Visning","Layout")}</label>
        <select id="tg-layout" data-key="layout">
          <option value="rack" ${c.layout === "rack" ? "selected" : ""}>Rack</option>
          <option value="topology" ${c.layout === "topology" ? "selected" : ""}>${t("Topologi","Topology")}</option>
        </select>
      </div>
      <div class="row">
        <label for="tg-style">${t("Kabelfarge","Cable style")}</label>
        <select id="tg-style" data-key="cable_style">
          ${[["alternating",t("Vekslende","Alternating")], ["per-device",t("Per enhet","Per device")], ["status","Status"]]
            .map(([v,label]) => `<option value="${v}" ${c.cable_style === v ? "selected" : ""}>${label}</option>`)
            .join("")}
        </select>
      </div>
      <div class="row"><label for="tg-units">${t("Rackhøyde (U)", "Rack height (U)")}</label>
        <input id="tg-units" type="number" min="1" max="60" value="${rackUnits(c.rack_units)}" /></div>
      ${bools}
      <div class="hint">${t("Rackhøyden angir antall rader. Enheter som ikke får plass, vises ved siden av racket. Lagrede plasseringer beholdes.", "Rack height sets the exact row count. Devices that do not fit appear beside the rack. Saved positions are kept.")}</div>`;

    this.shadowRoot.querySelector('input[type="number"]').addEventListener("change", (e) => {
      const units = rackUnits(e.target.value || DEFAULTS.rack_units);
      e.target.value = units;
      this._emit({ rack_units: units });
    });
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

console.info(
  `%c TOPOGRAPH-CARD %c ${CARD_VERSION} `,
  "color:#1c1f26;background:#38d6ff;font-weight:700;border-radius:3px 0 0 3px;padding:2px 6px",
  "color:#38d6ff;background:#1c1f26;border-radius:0 3px 3px 0;padding:2px 6px",
);
