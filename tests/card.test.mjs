// Pure-renderer tests for topograph-card (topology + rack layouts).
// Run with: node tests/card.test.mjs
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import vm from "node:vm";
import assert from "node:assert/strict";

const here = path.dirname(fileURLToPath(import.meta.url));
const cardPath = path.join(
  here,
  "..",
  "custom_components",
  "topograph",
  "www",
  "topograph-card.js"
);
const src = readFileSync(cardPath, "utf8");
const patched =
  src +
  "\n;globalThis.__tg = { renderTopology, computeLayout, edgeStyle, renderRack, computeRack, renderGraph };";

const sandbox = {
  HTMLElement: class {},
  customElements: { get: () => undefined, define: () => {} },
  window: {},
  console: { info() {}, warn() {} },
  Math,
  Number,
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(patched, sandbox);
const T = sandbox.__tg;

const OPTS = {
  layout: "topology",
  cable_colors: ["#38d6ff", "#ff6ab0"],
  show_legend: true,
  multiline_labels: true,
  show_virtual: true,
  show_ports: true,
};

function tagsBalanced(svg, tag) {
  const open = (svg.match(new RegExp(`<${tag}[\\s>]`, "g")) || []).length;
  const close = (svg.match(new RegExp(`</${tag}>`, "g")) || []).length;
  return open === close;
}

const topoTree = {
  id: "wan", name: "Internett",
  children: [{
    id: "src", name: "Router", ip: "192.0.2.1", status: "up",
    children: [
      { id: "a", name: "nas", ip: "192.0.2.50", port: "e2", link_type: "eth", status: "up" },
      { id: "b", name: "edge", ip: "192.0.2.12", port: "sfp1", link_type: "fiber", status: "up",
        children: [{ id: "vm", name: "HA", link_type: "virt", status: "up" }] },
      { id: "c", name: "tablet", port: "wlan1", link_type: "wifi", band: "2.4",
        status: "stale", discovery: "stale" },
    ],
  }],
};

// -- topology -------------------------------------------------------------
let tests = 0;
function check(name, fn) {
  fn();
  tests += 1;
}

check("topology layout counts + finite coords", () => {
  const L = T.computeLayout(topoTree, OPTS);
  // wan + src + a + b + vm + c = 6 nodes; every non-root node has one edge.
  assert.equal(L.nodes.length, 6);
  assert.equal(L.edges.length, 5);
  assert.ok(L.nodes.every((n) => Number.isFinite(n.x) && Number.isFinite(n.y)));
});

check("edge styling by link type (alternating)", () => {
  assert.equal(T.edgeStyle({ link_type: "fiber" }, 0, OPTS).color, "#ff9f43");
  assert.equal(T.edgeStyle({ link_type: "wifi" }, 0, OPTS).dash, "6 5");
  assert.equal(T.edgeStyle({ link_type: "virt" }, 0, OPTS).dash, "2 5");
  assert.equal(T.edgeStyle({ link_type: "eth" }, 0, OPTS).color, "#38d6ff");
  assert.equal(T.edgeStyle({ link_type: "eth" }, 1, OPTS).color, "#ff6ab0");
});

check("cable_style: status and per-device", () => {
  const statusOpts = { ...OPTS, cable_style: "status" };
  assert.equal(
    T.edgeStyle({ link_type: "eth", status: "down" }, 0, statusOpts).color,
    "#ff4757"
  );
  // Typed links keep their dash under status styling.
  assert.equal(
    T.edgeStyle({ link_type: "wifi", status: "up" }, 0, statusOpts).dash,
    "6 5"
  );
  // per-device: same id -> same colour, regardless of lane index.
  const devOpts = { ...OPTS, cable_style: "per-device" };
  const a = T.edgeStyle({ link_type: "eth", id: "nodeA" }, 0, devOpts).color;
  const b = T.edgeStyle({ link_type: "eth", id: "nodeA" }, 9, devOpts).color;
  assert.equal(a, b);
});

check("topology svg well-formed + stale faded", () => {
  const svg = T.renderTopology(topoTree, OPTS);
  assert.ok(svg.includes("<svg"));
  assert.ok(svg.includes('opacity="0.55"'));
  assert.ok(tagsBalanced(svg, "svg") && tagsBalanced(svg, "g"));
});

check("show_virtual:false hides vm", () => {
  assert.equal(T.computeLayout(topoTree, { ...OPTS, show_virtual: false }).nodes.length, 5);
});

// -- rack -----------------------------------------------------------------
const rackTree = {
  id: "wan", name: "Internett",
  children: [{
    id: "core", name: "Core switch", ip: "192.0.2.2", rack_unit: 1, size_u: 1, status: "up",
    children: [
      { id: "ap", name: "Lab AP", port: "ether6", poe: true, link_type: "eth", status: "up",
        children: [{ id: "tab", name: "Tablet", link_type: "wifi", band: "2.4", status: "up" }] },
      { id: "server", name: "Example server", port: "8", rack_unit: 8, size_u: 4, status: "up" },
    ],
  }],
};

check("rack placement + port cells + PoE", () => {
  const L = T.computeRack(rackTree, { ...OPTS, layout: "rack" });
  assert.equal(L.rackBoxes.length, 2); // core + server
  const server = L.rackBoxes.find((b) => b.node.id === "server");
  assert.equal(Math.round(server.h / 30), 4);
  const core = L.rackBoxes.find((b) => b.node.id === "core");
  assert.ok(core.ports["ap"]);
  assert.ok(L.rack.totalU >= 11);
  const svg = T.renderRack(rackTree, { ...OPTS, layout: "rack" });
  assert.ok(/<circle[^>]*#ffd32a/.test(svg)); // PoE dot
  assert.ok(tagsBalanced(svg, "svg") && tagsBalanced(svg, "g"));
});

check("empty rack degrades to flanks", () => {
  const flat = {
    id: "wan", name: "Internett",
    children: [{ id: "r", name: "Router", status: "up",
      children: [{ id: "d", name: "dev", port: "e1", link_type: "eth", status: "up" }] }],
  };
  const L = T.computeRack(flat, { ...OPTS, layout: "rack" });
  assert.equal(L.rackBoxes.length, 0);
  assert.equal(L.flankBoxes.length, 2);
  assert.equal(L.rack.totalU, 8);
});

check("dispatcher picks layout", () => {
  assert.ok(T.renderGraph(rackTree, { ...OPTS, layout: "rack" }).includes("tg-rail"));
  assert.ok(!T.renderGraph(topoTree, { ...OPTS, layout: "topology" }).includes("tg-rail"));
});

check("unlocated discoveries are readable and never drawn as wired links", () => {
  const child = {id:"p", name:"Lab <printer>", role:"Printer", ip:"192.0.2.8",
    link_type:"unknown", discovery:"inferred", observed_via:["mDNS", "ARP"]};
  const list = T.renderGraph({id:"wan", children:[child]}, OPTS);
  assert.ok(list.includes("Lab &lt;printer&gt;") && list.includes("mDNS · ARP"));
  assert.ok(!list.includes("<line") && !list.includes("<printer>"));
  const mixed = T.renderGraph({...topoTree, children:[...topoTree.children, child]}, OPTS);
  assert.ok(mixed.includes("tg-edges") && mixed.includes("tg-neighbors"));
});

console.log(`card.test.mjs: ${tests} checks passed`);
