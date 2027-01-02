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
  "\n;globalThis.__tg = { wanSummary, serviceGrid, serverLayout, mapSummary, rackLegend, nearbyCables, renderTopology, computeLayout, edgeStyle, renderRack, computeRack, renderGraph, switchDetails, guestDetails, filterInventory, visibleTree, hiddenReservations, editorFields, suggestedType, deviceType, typePicker, iconPicker, driveLayout, entityChoices, entityOptions, bindEntity, TopographCard, DEFAULTS };";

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
  show_unconfirmed: true,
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

check("forget is only available for the selected administrator history snapshot", () => {
  const card=Object.create(T.TopographCard.prototype);
  const client={id:"watch",discovery:"stale",last_seen:123};
  card._hass={user:{is_admin:true}};
  assert.ok(!card._canForget(client));
  card._forgettable={watch:123};
  assert.ok(card._canForget(client));
  assert.ok(!card._canForget({...client,discovery:"resolved"}));
  assert.ok(!card._canForget({...client,id:"other"}));
  card._forgettable.watch++;
  assert.ok(!card._canForget(client));
  card._hass.user.is_admin=false;
  assert.ok(!card._canForget({...client,last_seen:124}));
});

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
  const opts = { ...OPTS, layout: "rack", rack_units: 11 };
  const L = T.computeRack(rackTree, opts);
  assert.equal(L.rackBoxes.length, 2); // core + server
  const server = L.rackBoxes.find((b) => b.node.id === "server");
  assert.equal(server.h / L.rack.h * L.rack.totalU, 4);
  const core = L.rackBoxes.find((b) => b.node.id === "core");
  assert.ok(core.ports["ap"]);
  assert.equal(L.rack.totalU, 11);
  const svg = T.renderRack(rackTree, opts);
  assert.ok(/class="tg-poe"/.test(svg)); // PoE frame
  assert.ok(tagsBalanced(svg, "svg") && tagsBalanced(svg, "g"));
});

check("PoE follows the port, with watts only when reported", () => {
  const opts = {...OPTS,layout:"rack",rack_units:3,nb:true};
  const render = (ports,children=[],extra={}) => {
    const raw = {id:"wan",children:[{id:"sw",name:"Switch",role:"Switch",rack_unit:1,port_count:8,ports,children}]};
    return T.renderRack(T.visibleTree(raw,{...opts,...extra}).tree,{...opts,...extra});
  };
  const dot = /class="tg-poe"/;
  const bare = render({"1":{up:false,poe:true,poe_watts:6.2}});
  assert.match(bare,dot); // no client on the port
  assert.match(bare,/PoE 6,2 W/);
  assert.doesNotMatch(render({"1":{poe:true}},[],{show_ports:false}),dot);
  assert.match(render({"1":{poe:true,poe_watts:6.2}},[],{nb:false}),/PoE 6\.2 W/);
  const plain = render({"1":{poe:true}});
  assert.match(plain,dot);
  assert.match(plain,/PoE/);
  assert.doesNotMatch(plain,/PoE \d/);
  for (const facts of [{up:true,learned:true},{up:true,learned:true,poe:false}]) {
    assert.doesNotMatch(render({"1":facts}),dot);
    assert.doesNotMatch(render({"1":facts}),/PoE/);
  }
  const client = id => ({id,name:id,port:"1",link_type:"eth",status:"up",poe:true});
  const label = children => T.visibleTree({id:"wan",children:[{id:"sw",children,
    ports:{"1":{up:true,poe:true,poe_watts:6.2}}}]},opts).tree.children[0].children[0].poeLabel;
  assert.equal(label([client("a")]),"PoE 6,2 W");
  assert.equal(label([client("a"),client("b")]),undefined); // shared port
  const wired = render({"1":{up:true,poe:true,poe_watts:6.2}},[client("a")]);
  assert.ok(wired.indexOf('class="tg-poe"') > wired.indexOf('class="tg-wire"')); // above the cable
  assert.match(wired,/>6,2 W<\/text>/); // on the device
  assert.doesNotMatch(render({"1":{up:true,poe:true,poe_watts:6.2}},[client("a"),client("b")]),/>6,2 W<\/text>/);
  const details = T.switchDetails({id:"sw",children:[client("a")],
    ports:{"1":{poe:true,poe_watts:6.2},"2":{poe:true,poe_watts:2.3},"3":{poe:false}}},null,true,false);
  assert.match(details,/PoE totalt 8,5 W/);
  assert.match(details,/<small>[^<]*PoE 6,2 W<\/small>/);
});

check("icons use equipment roles and descriptive hints without guessing from a port", () => {
  for (const [node, expected] of [
    [{role:"Switch",name:"Camera network"},"switch"], [{role:"Access point"},"ap"],
    [{name:"Kamera demo"},"camera"], [{model:"Philips hue bridge"},"bridge"],
    [{name:"GardenA hub"},"sprinkler"], [{name:"Lab printer"},"printer"],
    [{name:"Office TV",role:"Media player"},"tv"], [{name:"Google-Home-Mini"},"speaker"],
    [{name:"HomeAssistant"},"home"], [{is_vm:true},"vm"], [{id:"wan"},"cloud"],
    [{mac:"00:00:5e:00:53:04",port:"7",ip:"192.0.2.1"},"unknown"],
  ]) assert.equal(T.suggestedType(node), expected);
  const picker = T.iconPicker({name:"Camera",icon:"printer"},true);
  assert.ok(picker.includes("Følg enhetstype · Kamera") && picker.includes('aria-label="Skriver" checked'));
  assert.equal((picker.match(/name="icon"/g)||[]).length,(T.typePicker({},true).match(/<option /g)||[]).length);
});

check("TV names, model numbers and Android TV announcements outrank weak vendor hints", () => {
  for (const node of [
    {name:"StudioTV"}, {name:"GuestRoomTV.local"}, {name:"SmartTV"},
    {model:"Philips 55PUS1234/12"}, {model:"65OLED805/12"}, {role:"Android TV"},
  ]) assert.equal(T.suggestedType(node),"tv");
  assert.equal(T.suggestedType({name:"CCTV"}),"camera");
  assert.equal(T.suggestedType({name:"tvomanager"}),"unknown");
  const unit={id:"display",name:"TPVision 5301",vendor:"TPVision Europe B.V",name_from_vendor:true,
    link_type:"eth",port:"7",mac:"00:00:5e:00:53:01"};
  const sw={id:"sw",role:"Switch",rack_unit:1,children:[unit]};
  const tree={id:"wan",children:[sw]};
  const svg=()=>T.renderGraph(tree,{...OPTS,layout:"rack",nb:true});
  assert.equal(T.suggestedType(unit),"tv");
  assert.ok(svg().includes('data-icon="tv"') && svg().includes("Antatt TV"));
  assert.ok(T.typePicker(unit,false).includes("Automatic · Likely TV"));
  assert.ok(T.switchDetails(sw,tree,true,false).includes("Antatt TV"));
  assert.ok(T.editorFields(unit,{mounted:false}).entity);
  assert.equal(T.suggestedType({...unit,vendor:"Philips"}),"unknown");
  assert.equal(T.suggestedType({...unit,model:"Soundbar"}),"speaker");
  assert.equal(T.suggestedType({...unit,model:"Other"}),"unknown");
  assert.equal(T.suggestedType({...unit,role:"Switch"}),"switch");
  assert.equal(T.suggestedType({...unit,name:"Kitchen",name_from_vendor:false}),"unknown");
  unit.role="Android TV";
  assert.ok(svg().includes('data-icon="tv"') && !svg().includes("Antatt TV"));
  unit.role=null;
  unit.device_type="speaker";
  assert.ok(svg().includes('data-icon="speaker"') && !svg().includes("Antatt TV"));
});

check("alarm panels have a shield, a localized product name and an optional HA link", () => {
  const device={id:"unit",name:"cu2-lab",product:"verisure-cu2",name_from_vendor:true,port:"8",link_type:"eth"};
  const source={id:"wan",children:[{id:"edge",role:"Switch",rack_unit:1,children:[device]}]};
  const render=nb=>T.visibleTree(source,{...OPTS,nb}).tree.children[0].children[0];
  assert.equal(render(true).name,"Verisure alarmsentral");
  assert.equal(render(false).name,"Verisure alarm panel");
  assert.equal(device.name,"cu2-lab");
  const svg=T.renderGraph(source,{...OPTS,layout:"rack",nb:true});
  assert.ok(svg.includes('data-icon="alarm"') && svg.includes("cu2-lab"));
  assert.ok(svg.includes(">Verisure alarmsentral</text>"));
  assert.ok(T.typePicker(device,true).includes("Automatisk · Alarm"));
  assert.ok(T.iconPicker(device,true).includes("Følg enhetstype · Alarm"));
  assert.equal(T.suggestedType({name:"cu2-lab"}),"unknown");
  assert.equal(T.suggestedType({vendor:"Securitas Direct AB"}),"unknown");
  const manual={id:"custom",name:"Studio",device_type:"alarm"};
  assert.ok(T.typePicker(manual,true).includes('value="alarm" selected>Alarm'));
  const states={"alarm_control_panel.lab":{attributes:{friendly_name:"Lab"}},"sensor.lab":{}};
  assert.deepEqual(Array.from(T.entityChoices(states,"alarm"),c=>c.id),["alarm_control_panel.lab"]);
  T.bindEntity(manual,"alarm_control_panel.lab",states);
  assert.equal(manual.linkedEntity,"alarm_control_panel.lab");
  assert.ok(!manual.entityName);
  Object.assign(device,{name:"Studio",name_from_vendor:false,icon:"sensor"});
  assert.equal(render(true).name,"Studio");
  assert.equal(T.deviceType(device),"alarm");
  assert.ok(T.renderGraph(source,{...OPTS,layout:"rack"}).includes('data-icon="sensor"'));
  device.device_type="camera";
  assert.equal(T.deviceType(device),"camera");
});

check("heat pumps have a selectable icon and climate link without guessing from the vendor", () => {
  for (const name of ["Varmepumpe stue","varmepumpen","Heat-Pump_2","heatpump01"]) {
    assert.equal(T.suggestedType({name}),"heat-pump");
  }
  assert.equal(T.suggestedType({model:"Heat Pump"}),"heat-pump");
  const device={id:"unit",name:"HMS",name_from_vendor:true};
  assert.equal(T.suggestedType(device),"unknown");
  device.device_type="heat-pump";
  assert.ok(T.typePicker(device,true).includes('value="heat-pump" selected>Varmepumpe'));
  assert.ok(T.typePicker(device,false).includes('value="heat-pump" selected>Heat pump'));
  assert.ok(T.iconPicker(device,true).includes("Følg enhetstype · Varmepumpe"));
  const fields=T.editorFields(device,{mounted:false});
  assert.ok(fields.entity && !fields.location && !fields.bays && !fields.hosts);
  const states={"climate.demo":{attributes:{friendly_name:"Lab heating"}},"sensor.temperature":{}};
  const options=T.entityChoices(states,"heat-pump");
  assert.equal(options.length,1);
  assert.equal(options[0].id,"climate.demo");
  T.bindEntity(device,"climate.demo",states);
  assert.equal(device.entityName,"Lab heating");
  assert.ok(T.renderRack({id:"wan",children:[device]},OPTS).includes('data-icon="heat-pump"'));
});

check("smartwatch detection keeps ordinary watches and manual overrides separate", () => {
  for (const name of ["SM-R940","sm_r940","Samsung SM-R940","Galaxy Watch6","AppleWatch","Pixel-Watch","Smartklokke"]) {
    assert.equal(T.suggestedType({name}),"smartwatch");
  }
  assert.equal(T.suggestedType({model:"SM-R940"}),"smartwatch");
  assert.equal(T.suggestedType({name:"SM-R9400"}),"unknown");
  assert.equal(T.suggestedType({name:"Desk watch"}),"watch");
  const device={id:"wearable",name:"SM-R940",port:"Lab",link_type:"wifi"};
  assert.ok(T.typePicker(device,true).includes("Automatisk · Smartklokke"));
  assert.ok(T.iconPicker(device,true).includes("Følg enhetstype · Smartklokke"));
  const render=()=>T.renderRack({id:"wan",children:[device]},OPTS);
  assert.ok(render().includes('data-icon="smartwatch"'));
  const states={"device_tracker.demo":{},"sensor.demo":{}};
  assert.deepEqual(Array.from(T.entityChoices(states,"smartwatch"),c=>c.id),["device_tracker.demo"]);
  device.device_type="watch";
  assert.equal(T.deviceType(device),"watch");
  Object.assign(device,{device_type:"smartwatch",icon:"phone",name:"Example"});
  assert.ok(T.typePicker(device,false).includes('value="smartwatch" selected>Smartwatch'));
  assert.ok(render().includes('data-icon="phone"'));
});

check("every suggested category is selectable by name, including tablets", () => {
  const n = {name:"Office tablet"};
  for (const nb of [true,false]) {
    const menu = T.typePicker(n,nb);
    assert.ok(menu.includes(nb ? "Automatisk · Nettbrett" : "Automatic · Tablet"));
    const choices = html => [...html.matchAll(/value="([^"]*)"/g)].map(m=>m[1]).sort();
    assert.deepEqual(choices(menu),choices(T.iconPicker(n,nb)));
    for (const key of choices(menu).filter(Boolean)) {
      const custom = {...n,device_type:key};
      assert.equal(T.deviceType(custom),key);
      assert.ok(T.typePicker(custom,nb).includes('value="'+key+'" selected'));
    }
  }
});

check("a saved category controls the default icon while preserving separate custom icons", () => {
  const n = {id:"client",name:"Studio Camera",device_type:"tablet",link_type:"eth",port:"7"};
  const sw = {id:"edge",role:"Switch",rack_unit:1,children:[n]};
  const tree = {id:"wan",children:[sw]};
  assert.ok(T.typePicker(n,true).includes('value="tablet" selected>Nettbrett'));
  assert.ok(T.renderRack(tree,OPTS).includes('data-icon="tablet"'));
  n.icon = "phone";
  assert.ok(T.renderRack(tree,OPTS).includes('data-icon="phone"'));
  assert.ok(T.switchDetails(sw,tree,true,true).includes("<small>Nettbrett</small>"));
  assert.equal(T.suggestedType(n),"camera");
  assert.equal(T.visibleTree(tree,{...OPTS,show_virtual:false}).vms,0);
  assert.equal(T.deviceType({...n, device_type:null}),"camera");
});

check("preview, manual icon and automatic fallback stay local to the chosen device", () => {
  const endpoint = {id:"test",name:"Demo camera",link_type:"eth",port:"2",icon:"bridge"};
  const tree = {id:"wan",children:[{id:"sw",role:"Switch",rack_unit:1,children:[endpoint]}]};
  const opts = {...OPTS,layout:"rack"};
  assert.ok(T.renderTopology(tree,OPTS).includes('data-icon="bridge"'));
  const preview = T.renderRack(tree,{...opts,iconPreview:{id:"test",key:"sensor"}});
  assert.ok(preview.includes('data-icon="sensor"') && preview.includes('data-icon="switch"'));
  assert.ok(!preview.includes('data-icon="bridge"'));
  assert.ok(T.renderRack(tree,opts).includes('data-icon="bridge"'));
  endpoint.icon = 'bad" onload="alert(1)';
  const html = T.renderRack(tree,opts);
  assert.ok(!html.includes("onload=") && html.includes('data-icon="camera"'));
  endpoint.icon = "mdi:printer";
  assert.ok(T.renderRack(tree,opts).includes('data-icon="printer"'));
});

check("face colors follow the selected device and preserve port and status colors", () => {
  const hp = {id:"hp",name:"Switch",model:"HP 1810-48G",rack_unit:1,role:"Switch",
    status:"up",port_count:48,children:[{id:"client",port:"2",link_type:"eth",status:"up"}]};
  const tree = {id:"wan",children:[hp,{id:"gw",name:"Router",role:"Router",rack_unit:2,port_count:8}]};
  const render = preview => T.renderRack(tree,{...OPTS,preview});
  const auto = render();
  assert.ok(auto.includes('fill="#343c45"') && auto.includes('fill="url(#tg-silver)"'));
  assert.ok(auto.includes('fill="#ffffff">HP 1810-48G</text>'));
  assert.ok(auto.includes('fill="#ffffff" font-size="9"'));
  const preview = render({id:"hp",color:"#fffdd0"});
  assert.ok(preview.includes('fill="#fffdd0"') && preview.includes('fill="#000000">HP 1810-48G</text>'));
  assert.ok(preview.includes('fill="#000000" font-size="9"'));
  assert.equal(render(),auto);
  hp.face_color="#FFFDD0";
  assert.equal(render(),preview);
  assert.equal(render({id:"hp",color:null}),auto);
  assert.equal((preview.match(/stroke="#2ed573"/g)||[]).length,(auto.match(/stroke="#2ed573"/g)||[]).length);
  hp.face_color='red" onclick="bad';
  assert.equal(render(),auto);
});

check("numbered trays fit every rack height and bay count without overlap", () => {
  for (let units=1; units<=60; units++) for (const pitch of [98,156]) {
    const w=512, h=42+(units-1)*pitch;
    for (let count=1; count<=16; count++) {
      const layout = T.driveLayout(count,units,w,h);
      assert.equal(layout.length,count);
      for (const [i,slot] of layout.entries()) {
        assert.equal(slot.number,i+1);
        assert.ok(slot.w>=26 && slot.h>=40 && slot.h<=Math.min(256,Math.max(104,slot.w*1.5)));
        assert.ok(slot.x>=0 && slot.y>=0 && slot.x+slot.w<=w+1e-6 && slot.y+slot.h<=h+1e-6);
        for (const prior of layout.slice(0,i)) {
          assert.ok(slot.x>=prior.x+prior.w || slot.y>=prior.y+prior.h);
        }
      }
    }
  }
});

check("4U storage shows two columns of four numbered trays and reflects edits", () => {
  const storage = {id:"lab",name:"Storage",role:"File server",size_u:4,rack_unit:1,drive_bays:8};
  const render = () => T.renderRack({id:"wan",children:[storage]}, {...OPTS,nb:true,rack_units:4});
  const layout = T.driveLayout(8,4,512,450);
  assert.equal(new Set(layout.map(b=>b.x)).size,2);
  assert.equal(new Set(layout.map(b=>b.y)).size,4);
  for (const count of [8,1,7,12,16]) {
    storage.drive_bays=count;
    const html=render();
    assert.ok(!html.includes("4U ·") && !html.includes("diskplasser"));
    assert.equal((html.match(/data-bay=/g)||[]).length,count);
    for (let i=1;i<=count;i++) assert.ok(html.includes(`>${String(i).padStart(2,"0")}</text>`));
  }
  storage.device_type="tablet";
  assert.ok(!render().includes("data-bay="));
});

check("zero front bays keeps the server face while clearing restores eight trays", () => {
  for (const size_u of [1,4]) {
    const server = {id:"lab",device_type:"server",size_u,rack_unit:1,drive_bays:0};
    const render = () => T.renderRack({id:"wan",children:[server]}, {...OPTS,rack_units:4});
    const face = render();
    assert.ok(face.includes('class="tg-server"') && face.includes('fill="url(#tg-mesh)"'));
    assert.ok(!/data-bay=|0 drive bays|NaN|Infinity/.test(face));
    server.drive_bays = null;
    assert.equal((render().match(/data-bay=/g)||[]).length,8);
  }
});

check("select the nearest live wired path and offer other cables in reach", () => {
  const wire = (y,extra={})=>({points:[[0,y],[50,y]],node:{link_type:"eth",port:"1",...extra}});
  const cables=[wire(0),wire(4),wire(3,{link_type:"wifi"}),wire(3,{discovery:"stale"}),wire(2,{port:null})];
  assert.deepEqual([...T.nearbyCables(cables,12,3,6)],[1,0]);
  assert.deepEqual([...T.nearbyCables(cables,60,3,6)],[]);
  cables[0].branches=[[[50,0],[50,30]]];
  assert.deepEqual([...T.nearbyCables(cables,52,25,4)],[0]);
});

check("rack cable editing is explicitly enabled and names both ports", () => {
  const tree={id:"wan",children:[{id:"core",rack_unit:1,children:[
    {id:"edge",link_type:"eth",port:"sfp1",peer_port:"51",rack_unit:2},
    {id:"phone",link_type:"wifi",port:"radio"}
  ]}]};
  assert.ok(!T.renderRack(tree,OPTS).includes("data-wire="));
  const svg=T.renderRack(tree,{...OPTS,editCables:true,nb:true});
  assert.equal(svg.match(/data-wire=/g).length,1);
  assert.match(svg,/Rediger kabel · core · sfp1 · edge · 51/);
});

check("physical media supplement Ethernet without changing wireless or historical links", () => {
  const node = {id:"edge",link_type:"eth",medium:"fiber",port:"sfp1",peer_port:"51"};
  const style = edits => T.edgeStyle({...node,...edits},0,OPTS);
  assert.equal(style({}).color,"#ff9f43");
  assert.equal(style({medium_override:"copper"}).color,OPTS.cable_colors[0]);
  assert.equal(style({medium_override:"unknown"}).color,"#a4adb8");
  assert.equal(style({medium:"dac"}).color,"#36cec4");
  assert.equal(style({link_type:"wifi",medium_override:"fiber"}).color,"#2ed573");
  assert.equal(style({discovery:"stale",last_seen:1}).color,"#747d8c");
  const details = T.switchDetails({id:"core",children:[{...node,medium_override:"dac"}]},null,true,true);
  assert.match(details,/DAC · valgt/);
  assert.match(T.rackLegend({...T.DEFAULTS,nb:true}),/DAC.*Ukjent kabeltype/);
});

check("rack legend distinguishes borders and connections in view and edit mode", () => {
  const opts = {...T.DEFAULTS,nb:true,cable_colors:["#112233","#446688"]};
  const key = T.rackLegend(opts);
  assert.match(key,/Rammer.*Aktiv.*Frakoblet.*Sist sett.*Ukjent/);
  assert.match(key,/Forbindelser.*#112233.*#446688.*Ethernet.*Fiber.*Wi-Fi.*Virtuell/);
  for (const link_type of ["fiber","wifi","virt"]) {
    const style = T.edgeStyle({link_type},0,opts);
    assert.ok(key.includes(`stroke="${style.color}" stroke-width="${style.width}" stroke-dasharray="${style.dash || "none"}"`));
  }
  assert.equal(T.rackLegend({...opts,edit:true}),key);
  assert.equal(T.rackLegend({...opts,show_legend:false}),"");
});

check("rack legend follows the selected cable colour mode", () => {
  for (const [cable_style,label] of [["status","By status"],["per-device","Colour per device"]]) {
    const key = T.rackLegend({...T.DEFAULTS,cable_style});
    assert.ok(key.includes(label) && !key.includes("alternating"));
    assert.ok(key.includes("Last known port") && key.includes("Inferred, unknown port"));
  }
  assert.doesNotMatch(T.rackLegend({...T.DEFAULTS,cable_colors:['"><script>']}),/<script>/);
});

check("editing is temporary even on dashboards that saved edit: true", () => {
  const config = Object.freeze({layout:"rack",edit:true});
  const card = Object.assign(Object.create(T.TopographCard.prototype), {
    _render(){}, _bar:{open:false}, _notice:{},
  });
  const toggle = () => card._onClick({target:{closest:s=>s === "[data-toggle]" ? {} : null}});
  card.setConfig(config);
  assert.equal(card._editing(),false);
  toggle();
  assert.equal(card._editing(),true);
  toggle();
  assert.equal(card._editing(),false);
  toggle();
  card.setConfig(config);
  assert.equal(card._editing(),false);
  card.setConfig({layout:"rack"});
  assert.equal(card._editing(),false);
});

check("rack and side devices can open the editor by keyboard even with tap actions off", () => {
  const tree = {id:"wan",children:[{id:"rack",rack_unit:1,children:[{id:"client",port:"1"}]}]};
  const svg = T.renderRack(tree,{...OPTS,edit:true,tap_action:"none"});
  for (const id of ["rack","client"]) {
    assert.ok(svg.includes(`data-id="${id}" role="button" tabindex="0" aria-haspopup="dialog"`));
  }
});

{
  const status = {}, actions = {};
  const form = {
    querySelector:selector=>selector === ".tg-form-status" ? status : null,
    querySelectorAll:()=>[actions],
    setAttribute(key,value){ this[key]=value; },
  };
  let closed = 0;
  const card = Object.assign(Object.create(T.TopographCard.prototype), {
    _hass:{language:"nb",connection:{async sendMessagePromise(){ throw new Error("U7 is occupied"); }}},
    _config:{}, _notice:{}, _bar:{contains:f=>f === form}, _closeEditor(){ closed++; },
  });
  await card._sendPlacement("server",{rack_unit:7},form);
  check("a failed save keeps the dialog editable and shows the error inside it", () => {
    assert.equal(closed,0);
    assert.match(status.textContent,/U7 er opptatt/);
    assert.equal(actions.inert,false);
    assert.equal(form["aria-busy"],"false");
    assert.equal(card._notice.textContent,undefined);
  });
  card._hass.connection.sendMessagePromise = async()=>{};
  const retry = card._sendPlacement("server",{rack_unit:8},form);
  assert.equal(actions.inert,true);
  await retry;
  check("the editor closes after a successful retry", () => {
    assert.equal(closed,1);
    assert.equal(card._notice.textContent,"Lagret");
  });
}

check("disk entity values stay on the right server and slot, with escaped labels", () => {
  const tree={id:"wan",children:[1,2].map(i=>({
    id:"storage"+i,rack_unit:i*4-3,size_u:4,device_type:"server",drive_bays:16,
  }))};
  const opts={...OPTS,rack_units:8,bayLinks:{storage2:{"3":"sensor.temp","16":"sensor.gone"}},
    bayStates:{"sensor.temp":{state:"35",attributes:{friendly_name:"Disk <3>",unit_of_measurement:"°C"}}}};
  const svg=T.renderRack(tree,opts);
  assert.equal((svg.match(/Disk &lt;3&gt;/g)||[]).length,2);
  assert.ok(!svg.includes("Disk <3>") && svg.includes(">35 °C</text>"));
  assert.ok(svg.includes('aria-label="Drive bay 3 · Disk &lt;3&gt; · sensor.temp · 35 °C"'));
  assert.ok(svg.includes("Drive bay 16 · sensor.gone · Missing"));
  assert.equal((svg.match(/aria-haspopup="dialog"/g)||[]).length,1);
  assert.ok(!T.renderRack(tree,{...opts,tap_action:"none"}).includes('aria-haspopup="dialog"'));
  tree.children[1].drive_bays=2;
  assert.ok(!T.renderRack(tree,opts).includes("sensor.temp"));
});

check("bay readings use the reported unit, a localized label and the original sensor details", () => {
  const tree={id:"wan",children:[{id:"lab",device_type:"server",rack_unit:1,size_u:4,drive_bays:16}]};
  const read = (value,unit,name,nb=true) => {
    const state = {state:value,attributes:{friendly_name:name,unit_of_measurement:unit},
      last_updated:"2026-05-12T08:00:00Z"};
    const svg=T.renderRack(tree,{...OPTS,nb,rack_units:4,bayLinks:{lab:{1:"sensor.drive"}},
      bayStates:{"sensor.drive":state}});
    return svg.match(/<g data-bay="1"[\s\S]*?<\/g>/)[0];
  };
  const tray=read("123456.789123","MB","Ledig diskplass /mnt/disk1");
  assert.match(tray,/>Ledig<\/text>/);
  assert.match(tray,/>123,5 GB<\/text>/);
  assert.match(tray,/<title>[^<]*123456.789123 MB · Oppdatert /);
  assert.doesNotMatch(tray,/…/);
  assert.match(read("1536","MiB","Free space",false),/>1.5 GiB<\/text>/);
  assert.match(read("3500000000000","B","Disk used",false),/3.5 TB used/);
  assert.match(read("0.125","GB","Ledig plass"),/>125 MB<\/text>/);
  assert.match(read("0","GB","Free space"),/>0 GB<\/text>/);
  assert.match(read("999.99","GB","Kapasitet"),/>1 TB<\/text>/);
  assert.match(read("29.554","°C","Temperature"),/>29,6 °C<\/text>/);
  assert.match(read("72.11","%","Usage"),/>72,1 %<\/text>/);
  assert.match(read("1200","MB/s","Rate"),/>1200 MB\/s<\/text>/);
  assert.match(read("unavailable","MB","Free space"),/>Ingen data<\/text>/);
  assert.match(read("unknown","MB","Free space",false),/>Unknown<\/text>/);
  assert.doesNotMatch(read("360","GB","Disk"),/Ledig|Brukt|Kapasitet/);
});

check("a storage helper can show free space and a separate temperature on one tray", () => {
  const server = {id:"store",device_type:"server",rack_unit:1,size_u:4,drive_bays:16};
  const read = (state,nb=true) => {
    const svg = T.renderRack({id:"wan",children:[server]},{...OPTS,rack_units:4,nb,
      bayLinks:{store:{1:"sensor.summary"}},bayStates:{"sensor.summary":{state,attributes:{}}}});
    return svg.match(/<g data-bay="1"[\s\S]*?<\/g>/)[0];
  };
  for (const count of [16,4]) {
    server.drive_bays = count;
    const tray = read("123,4 GB ledig · 32 °C");
    assert.match(tray,/>123,4 GB<\/text>/);
    assert.match(tray,/>32 °C<\/text>/);
    assert.match(tray,/123,4 GB ledig · 32 °C/);
    assert.doesNotMatch(tray,/…/);
    assert.match(read("123,4 GB ledig · – °C",false),/123.4 GB free · – °C/);
    assert.match(read("– GB ledig · 31,5 °C"),/>31,5 °C<\/text>/);
    assert.match(read("1.5 TiB free · 99 °F"),/>1,5 TiB<\/text>/);
    assert.doesNotMatch(read("1 GB free · <script> °C"),/<script>/);
  }
});

check("server panels stay inside the faceplate even with wide cable lanes", () => {
  for (const size of [1, 2, 4]) {
    const storage = {id:"storage", name:"Example storage server", ip:"192.0.2.4",
      role:"File server", rack_unit:2, size_u:size, link_type:"eth", port:"11"};
    const clients = Array.from({length:10},(_,i)=>({
      id:"c"+i, link_type:"eth", port:String(i*2+1),
    })).filter(c=>c.port!=="11");
    const tree = {id:"wan",children:[{id:"sw", rack_unit:1, role:"Switch", port_count:48,
      children:[storage,...clients]}]};
    const opts = {...OPTS, layout:"rack", rack_units:1+size};
    const layout = T.computeRack(tree,opts);
    assert.ok(layout.rack.pitch > 120);
    const box = layout.rackBoxes.find(b=>b.node===storage);
    const face = T.renderRack(tree,opts,layout);
    assert.ok(face.includes(`class="tg-server" y="${box.y+box.inset}" width="${box.w}" height="${box.h-2*box.inset}" overflow="hidden"`));
    assert.ok(face.includes(">Example storage server</text>") && face.includes("Port 11</text>"));
    assert.equal((face.match(/fill="url\(#tg-vent\)"/g)||[]).length,8);
    const wire = layout.cables.find(c=>c.node===storage);
    assert.equal(wire.points.at(-1)[0],18);
    assert.equal(wire.points.at(-1)[1],box.cy);
    assert.ok(box.cableSides.has(0));
    assert.ok(!face.includes("NaN") && tagsBalanced(face,"svg"));
  }
});

check("rack height is exact, with reversible saved positions and tall side columns", () => {
  const storage = {id:"storage",rack_unit:5,link_type:"eth",port:"2"};
  const clients = Array.from({length:32},(_,i)=>({id:"c"+i,link_type:"eth",port:String(i+3)}));
  const tree = {id:"wan",children:[{id:"sw",rack_unit:1,children:[storage,...clients]}]};
  for (const rack_units of [4,5,1,60,4]) {
    const opts = {...OPTS, rack_units, auto_rack:true, nb:true};
    const layout = T.computeRack(tree,opts);
    assert.equal(layout.rack.totalU,rack_units);
    assert.equal(layout.rack.h,rack_units*layout.rack.pitch);
    assert.equal(layout.overflow.has("storage"),rack_units<5);
    assert.equal(layout.conflicts.size,0);
    assert.equal(layout.rackBoxes.length,rack_units<5 ? 1 : 2);
    assert.equal(layout.cables.length,33);
    assert.equal(storage.rack_unit,5);
    const svg=T.renderRack(tree,opts,layout);
    assert.ok(svg.includes('data-totalu="'+rack_units+'"'));
    assert.equal(svg.includes("U5 · utenfor rack"),rack_units<5);
    assert.equal((svg.match(/data-id="storage"/g)||[]).length,1);
  }
});

check("side columns follow the source device, independent of unused rack space", () => {
  const make = (id, unit, role) => ({id, rack_unit:unit, role, port_count:8,
    children:[1,2,3,8].map(port=>({id:id+port,port:String(port),link_type:"eth"}))});
  const tree = {id:"wan",children:[make("sw",1,"Switch"),make("gw",6,"Router")]};
  const render = rack_units => T.computeRack(tree,{...OPTS,rack_units});
  const l = render(12);
  for (const src of l.rackBoxes) {
    for (const side of [0,1]) {
      const boxes = l.flankBoxes.filter(b=>b.side===side && src.node.children.includes(b.node));
      assert.ok(boxes.length);
      const halfHeight = (boxes.at(-1).cy - boxes[0].cy + boxes[0].h + 5)/2;
      assert.equal((boxes[0].cy + boxes.at(-1).cy)/2,Math.max(src.cy,halfHeight));
    }
  }
  assert.equal(Math.min(...l.flankBoxes.map(b=>b.y)),2.5);
  assert.deepEqual(l.flankBoxes.map(b=>b.cy),render(60).flankBoxes.map(b=>b.cy));
  tree.children[1].rack_unit=7;
  const moved = render(12);
  for (const box of l.flankBoxes) {
    const other = moved.flankBoxes.find(b=>b.node===box.node);
    assert.equal(other.cy-box.cy,box.node.id.startsWith("gw") ? l.rack.pitch : 0);
  }
});

check("U1 stays at the top with asymmetric banks, shared ports and long Wi-Fi lists", () => {
  const make = (id,rack_unit,ports) => ({id,rack_unit,role:"Switch",port_count:48,
    children:ports.map((p,i)=>({id:id+i,parent:id,port:"ether"+p,link_type:"eth"}))});
  const core = make("a",1,[1,5,9,2,4,10,18,18,18,20,22,24,26,28,30,32,34,36,38,40]);
  const lower = make("b",3,[5,15,17,19,21,25,25,25,25,25,25]);
  const ap = core.children[4];
  ap.role = "Access point";
  ap.children = Array.from({length:20},(_,i)=>({id:"client"+i,link_type:"wifi"}));
  const tree = {id:"wan",children:[core,lower]};
  for (const expanded of [new Set(),new Set(["b/ether25"])]) {
    const layout = T.computeRack(tree,{...OPTS,expanded});
    assert.equal(layout.bbox.minY,-24);
    assert.ok(layout.bbox.maxY>layout.rack.h);
    assert.ok(layout.flankBoxes.every(b=>b.y>=0 && b.y+b.h<layout.bbox.maxY));
    assert.ok(layout.bundles.every(b=>b.cy>=28));
    for (const cable of layout.cables.filter(c=>c.parent===core)) {
      const cell = layout.rackBoxes[0].ports[cable.node.id];
      if (!cell.bottom) continue;
      assert.ok(cable.points.at(-1)[1]>cell.exitY);
      for (const target of cable.members || []) assert.ok(target.cy>cell.exitY);
    }
  }
});

check("crowded rack sources stay ordered and Wi-Fi groups have independent space", () => {
  const make = (id, rack_unit) => ({id,rack_unit,role:"Switch",port_count:24,
    children:Array.from({length:6},(_,i)=>({id:id+i,port:String(i+1),link_type:"eth"}))});
  const tree = {id:"wan",children:[make("a",1),make("b",2),make("c",3)]};
  const before = T.computeRack(tree,OPTS);
  const aps = tree.children[0].children.slice(0,2);
  aps.forEach((ap,i)=>{
    ap.role = "Access point";
    ap.children = Array.from({length:i ? 9 : 7},(_,j)=>({id:ap.id+"wifi"+j,link_type:"wifi"}));
  });
  const layout = T.computeRack(tree,OPTS);
  for (const box of before.flankBoxes) {
    assert.equal(layout.flankBoxes.find(b=>b.node===box.node).cy,box.cy);
  }
  const parent = new Map([...tree.children,...aps].flatMap(p=>p.children.map(n=>[n,p])));
  const separated = new Set();
  for (const x of new Set(layout.flankBoxes.map(b=>b.x))) {
    const boxes = layout.flankBoxes.filter(b=>b.x===x);
    boxes.forEach((b,i)=>{
      if (i) {
        const prev = boxes[i-1];
        const gap = b.y - (prev.y + prev.h);
        if (parent.get(prev.node) === parent.get(b.node)) {
          assert.ok(Math.abs(gap-5)<0.01);
        } else {
          assert.ok(gap>=22);
          separated.add(parent.get(b.node).role);
        }
      }
      assert.ok(b.y >= layout.bbox.minY && b.y+b.h <= layout.bbox.maxY);
    });
  }
  assert.deepEqual(separated,new Set(["Switch","Access point"]));
  const trunks = aps.map(ap=>layout.cables.find(c=>c.parent===ap).points[1][0]);
  assert.notEqual(trunks[0],trunks[1]);
});

check("suggestions only fill available rows, skipping oversized devices", () => {
  const tree={id:"wan", children:[
    {id:"base",rack_unit:1,size_u:3}, {id:"large",role:"Switch",size_u:2},
    {id:"small",role:"Router"}, {id:"extra",role:"File server"},
    {id:"partial",rack_unit:4,size_u:2},
  ]};
  const layout=T.computeRack(tree,{...OPTS,auto_rack:true,rack_units:4});
  assert.equal(layout.rackBoxes.map(b=>b.node.id).join(","),"base,small");
  assert.equal(layout.flankBoxes.length,3);
  assert.ok(layout.overflow.has("partial"));
  assert.equal(layout.rackBoxes[1].y,layout.rack.pitch*3);
  assert.equal(T.computeRack(tree,{...OPTS,rack_units:100}).rack.totalU,60);
  assert.equal(T.computeRack(tree,{...OPTS,rack_units:0}).rack.totalU,1);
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

check("48 ports, distinct cable endpoints and no rollover", () => {
  const clients = Array.from({length:48}, (_,i)=>({id:"dev"+i,port:"ether"+(i+1),link_type:"eth"}));
  const sw = {id:"switch",rack_unit:1,children:clients};
  const layout=T.computeRack({id:"wan",children:[sw]},OPTS);
  assert.equal(layout.cables.length,48);
  assert.equal(layout.rackBoxes[0].cells.length,48);
  assert.equal(layout.rackBoxes[0].ports.dev47.label,"ether48");
  assert.ok(layout.cables.every(c=>c.points.every(([x,y])=>Number.isFinite(x)&&Number.isFinite(y))));
});
check("conflicting placements return to sides, unknown links remain unwired",()=>{
  const tree={id:"wan",children:[{id:"a",rack_unit:1,size_u:4},{id:"b",rack_unit:3},{id:"c",rack_unit:1}]};
  const layout=T.computeRack(tree,OPTS);
  assert.equal(layout.rackBoxes.length,1);
  assert.equal(layout.conflicts.size,2);
  assert.equal(layout.flankBoxes.length,2);
  assert.equal(layout.cables.length,0);
});

check("auto placement is only a preview and respects opt out",()=>{
  const sw={id:"demo",role:"Switch"};
  const tree={id:"wan",children:[sw,{id:"nas",role:"File server",rack_hidden:true}]};
  const layout=T.computeRack(tree,{...OPTS,auto_rack:true});
  assert.equal(layout.rackBoxes.length,1);
  assert.ok(layout.rackBoxes[0].suggested);
  assert.equal(sw.rack_unit,undefined);
  assert.equal(layout.flankBoxes[0].node.id,"nas");
});

check("Docker filter applies to both layouts, independent of virtual machines", () => {
  const tree={id:"wan",children:[
    {id:"container", name:"AutoContainer", ip:"192.0.2.42",mac:"02:42:C0:00:02:2A",link_type:"unknown",rack_unit:1},
    {id:"device", name:"Physical",ip:"192.0.2.41",mac:"02:42:c0:00:02:01",link_type:"unknown"},
    {id:"vm", name:"Guest",link_type:"virt"},
  ]};
  for (const layout of ["rack","topology"]) {
    const hidden=T.renderGraph(tree,{...OPTS,layout});
    assert.ok(!hidden.includes("AutoContainer") && hidden.includes("Physical") && hidden.includes("Guest"));
    assert.ok(T.renderGraph(tree,{...OPTS,layout,show_docker:true}).includes("AutoContainer"));
  }
  assert.equal(tree.children.length,3);
});

check("hide VM NICs before counting and routing a shared switch port", () => {
  const client = {parent:"edge", port:"7", link_type:"eth", discovery:"resolved"};
  const host = {...client, id:"host", name:"Storage", mac:"02:00:c0:00:02:01"};
  const children = [host, ...["52:54:00","00:0C:29","00:15:5D","08:00:27"].map((oui,i) =>
    ({...client, id:"vm"+i, mac:oui+":00:00:0"+i, name:"Guest"+i})),
    {...client,id:"docker",mac:"02:42:c0:00:02:07",ip:"192.0.2.7"}];
  const tree = {id:"wan",children:[{id:"edge",role:"Switch",rack_unit:1,children}]};
  for (const layout of ["rack","topology"]) {
    const opts = {...T.DEFAULTS, layout};
    const {tree:view,vms,docker} = T.visibleTree(tree,opts);
    assert.equal(vms,4);
    assert.equal(docker,1);
    assert.equal(view.children[0].children.length,1);
    const html = T.renderGraph(tree,opts);
    assert.ok(html.includes('data-id="host"') && !html.includes('data-id="vm0"'));
    assert.ok(!html.includes('data-bundle='));
    if (layout==="rack") assert.equal(T.computeRack(view,opts).cables.length,1);
    const guests = T.renderGraph(tree,{...opts,show_virtual:true});
    assert.ok(guests.includes('data-id="vm0"') && !guests.includes('data-id="docker"'));
    const containers = T.renderGraph(tree,{...opts,show_docker:true});
    assert.ok(containers.includes('data-id="docker"') && !containers.includes('data-id="vm0"'));
  }
  assert.equal(children.length,6);
});

check("VM overrides and protected devices survive automatic filtering", () => {
  const vm = {mac:"52-54-00-00-00-01",link_type:"eth"};
  const tree = {id:"wan",children:[
    {...vm,id:"physical",is_vm:false}, {...vm,id:"manual",manual_link:true},
    {...vm,id:"infra",role:"Switch"}, {...vm,id:"managed",access_driver:"snmp"},
    {...vm,id:"parent",children:[{id:"guest",link_type:"virt"}]},
    {id:"override",is_vm:true}, {id:"ordinary",name:"QEMU/KVM"},
  ]};
  const view = T.visibleTree(tree,T.DEFAULTS);
  assert.equal(view.vms,2);
  assert.equal(view.tree.children.map(n=>n.id).join(","),"physical,manual,infra,managed,parent,ordinary");
  assert.equal(T.visibleTree(tree,{show_virtual:true}).vms,0);
});

check("four port quadrants, no lane reuse, independent of discovery order", () => {
  const clients = Array.from({length:48}, (_,i) => ({
    id:"p"+i, port:"ether"+(i+1), link_type:"eth",
  }));
  const layout = children => T.computeRack({id:"wan", children:[
    {id:"core", rack_unit:1, children},
  ]}, OPTS);
  const first = layout(clients), shuffled = layout([...clients].reverse());
  const horizontal = new Set(), vertical = new Set();
  for (const {node,points} of first.cables) {
    const number = Number(node.port.slice(5));
    const side = Number(number > 24);
    const [start,bend,turn] = points;
    assert.equal(first.flankBoxes.find(b=>b.node===node).side, side);
    assert.equal(bend[1] < start[1], number % 2 === 1);
    assert.equal(turn[0] > start[0], !!side);
    horizontal.add(side + "/" + bend[1]);
    vertical.add(turn[0]);
    assert.deepEqual(shuffled.cables.find(c=>c.node===node).points,points);
  }
  assert.equal(horizontal.size,48);
  assert.equal(vertical.size,48);
});

check("shared SFP port expands without duplicating a cable or mixing copper banks", () => {
  const children = Array.from({length:12}, (_,i) => ({
    id:"leaf"+i, parent:"core", port:"sfp-sfpplus3", link_type:"eth",
  }));
  const tree={id:"wan",children:[{id:"core",rack_unit:1,port_count:49,
    model:"CRS354-48P-4S+2Q+",children}]};
  const layout = T.computeRack(tree,OPTS);
  assert.equal(layout.rackBoxes[0].cells.length,55);
  assert.equal(layout.rackBoxes[0].ports.leaf0.short,"+3");
  assert.equal(layout.rackBoxes[0].ports.leaf0.bottom,false);
  assert.equal(layout.cables.length,1);
  assert.equal(layout.flankBoxes.length,0);
  assert.ok(T.renderRack(tree,OPTS,layout).includes("12 devices via port"));
  const expanded = T.computeRack(tree,{...OPTS,expanded:new Set([layout.bundles[0].key])});
  assert.equal(expanded.flankBoxes.length,12);
  assert.equal(expanded.cables.length,1);
  assert.equal(expanded.cables[0].members.length,12);
});

check("one SFP cable spans fixed, suggested and grouped destinations", () => {
  const clients = Array.from({length:6}, (_,i) => ({
    id:"guest"+i, parent:"core", port:"sfp-sfpplus3", link_type:"eth",
  }));
  const fixed = {...clients[0],id:"storage",rack_unit:3,peer_port:"ether1"};
  const suggested = {...clients[0],id:"backup",role:"File server"};
  const opts = {...OPTS,auto_rack:true};
  for (const children of [[fixed,...clients,suggested],[...clients,suggested,fixed],[suggested,fixed,...clients]]) {
    const tree = {id:"wan",children:[{id:"core",rack_unit:1,port_count:48,children}]};
    const [group] = T.computeRack(tree,opts).bundles;
    for (const open of [true,false]) {
      const cfg = {...opts,expanded:new Set(open ? [group.key] : [])};
      const layout = T.computeRack(tree,cfg);
      assert.equal(layout.rackBoxes.length,3);
      assert.equal(layout.cables.length,1);
      const [c] = layout.cables;
      assert.equal(c.linkIds.length,8);
      assert.equal(c.members.length,open ? 8 : 3);
      const socket=layout.rackBoxes[0].ports.storage;
      assert.equal(c.points[0][0],socket.x);
      assert.equal(c.points[0][1],socket.y);
      assert.ok(c.branches.every(path=>path[0][0] > layout.rack.w));
      const peer=layout.rackBoxes.find(b=>b.node===fixed).ports.storage;
      assert.ok(c.branches.some(path=>path.at(-1)[0]===peer.x && path.at(-1)[1]===peer.y));
      const svg=T.renderRack(tree,cfg,layout);
      assert.equal(svg.match(/class="tg-wire"/g).length,1);
      assert.ok(svg.includes('class="tg-branches"') && !/NaN|undefined/.test(svg));
    }
  }
});

check("two adjacent rack links on one outlet share the same exit, independent ports do not merge", () => {
  const make=(id,unit,port)=>({id,rack_unit:unit,port,peer_port:"ether1",link_type:"eth"});
  const tree={id:"wan",children:[{id:"sw",rack_unit:1,port_count:24,children:[
    make("a",2,"ether2"),make("b",3,"ether2"),make("c",4,"ether4")
  ]}]};
  for (const show_ports of [true,false]) {
    const layout=T.computeRack(tree,{...OPTS,show_ports});
    assert.equal(layout.cables.length,2);
    const shared=layout.cables.find(c=>c.linkIds?.length===2);
    assert.ok(shared.branches.every(path=>path[0][0]<0));
  }
});

check("unlocated clients stay off the rack, manual and placed nodes stay visible", () => {
  const pending = {id:"pending",name:"Cached phone",observed_via:["Lease"],link_type:"unknown"};
  const ssdp = {id:"ssdp",name:"Media",observed_via:["SSDP"],status:"up",link_type:"unknown"};
  const tree = {id:"wan",children:[pending,ssdp,{...pending,id:"placed",rack_unit:2},
    {id:"src",rack_unit:1,children:[{id:"manual",manual_link:true,port:"ether3",link_type:"eth"}]}]};
  const opts = {...OPTS,layout:"rack",nb:true};
  const layout = T.computeRack(tree,opts);
  assert.equal(layout.unlocated.length,2);
  assert.equal(layout.rackBoxes.length,2);
  assert.equal(layout.flankBoxes.length,1);
  assert.equal(layout.cables.length,1);
  const html = T.renderGraph(tree,opts);
  assert.ok(!html.split('<details')[0].includes('data-id="pending"'));
  assert.ok(html.includes('Uten kjent tilkobling · 2') && html.includes("Annonsert") && html.includes("Ubekreftet"));
  assert.ok(!html.includes('class="tg-neighbors" open'));
  assert.ok(T.renderGraph({id:"wan",children:[pending]},opts).includes('class="tg-neighbors" open'));
});

check("only active or located clients show by default, historical ports are marked", () => {
  const cached = {id:"cached", name:"Cached", link_type:"unknown", observed_via:["Router ARP"]};
  const prior = {id:"prior", name:"Guest", port:"7", link_type:"eth", discovery:"stale",
    last_seen:Math.floor(Date.now()/1000)-86400};
  const sw = {id:"edge",role:"Switch",rack_unit:1,children:[prior]};
  const tree = {id:"wan",children:[sw,cached,{...cached,id:"down",status:"down"},
    {...cached,id:"ssdp",status:"up",observed_via:["SSDP"]}]};
  for (const layout of ["rack","topology"]) {
    const cfg = {...T.DEFAULTS, layout, nb:true};
    const html = T.renderGraph(tree,cfg);
    assert.ok(!html.includes('data-id="cached"') && !html.includes('data-id="down"'));
    assert.ok(html.includes("Uten kjent tilkobling · 1") && html.includes('data-id="ssdp"'));
    assert.ok(html.includes('data-id="prior"') && html.includes("Sist sett") && html.includes('stroke-dasharray="3 5"'));
    assert.ok(T.renderGraph(tree,{...cfg,show_unconfirmed:true}).includes("Uten kjent tilkobling · 3"));
    assert.ok(!T.renderGraph({id:"wan",children:[cached]},cfg).includes("Uten kjent tilkobling"));
  }
  assert.ok(T.switchDetails(sw,tree,true,true).includes("Sist sett"));
});

check("a last known IP is distinct from a new ARP observation", () => {
  const client = {id:"client", name:"Lab", status:"up", link_type:"eth", port:"7",
    last_ip:"192.0.2.41", last_ip_seen:1700000000};
  const sw = {id:"edge", role:"Switch", rack_unit:1, children:[client]};
  const tree = {id:"wan", children:[sw]};
  const opts = {...OPTS, nb:true};
  assert.ok(T.switchDetails(sw,tree,true,true).includes("Sist 192.0.2.41"));
  assert.ok(T.renderRack(tree,opts).includes(">Sist 192.0.2.41</text>"));
  client.ip = "192.0.2.42";
  client.observed_via = ["ARP broadcast"];
  const svg = T.renderRack(tree,opts);
  assert.ok(svg.includes("ARP fra enheten") && svg.includes(">192.0.2.42</text>"));
  assert.ok(!svg.includes("192.0.2.41"));
});

check("only passive Docker prefix matches with changed addresses are hidden", () => {
  const item = {id:"cached",ip:"192.0.2.21",mac:"02:42:c0:00:02:18",link_type:"unknown",observed_via:["Router ARP"]};
  const tree = {id:"wan",children:[item,{...item,id:"other",mac:"02:42:c0:00:03:18"},
    {...item,id:"announced",observed_via:["mDNS"]},{...item,id:"fixed",rack_unit:3}]};
  for (const layout of ["rack","topology"]) {
    const html = T.renderGraph(tree,{...OPTS,layout});
    assert.ok(!html.includes('data-id="cached"'));
    for (const id of ["other","announced","fixed"]) assert.ok(html.includes('data-id="'+id+'"'));
    assert.ok(T.renderGraph(tree,{...OPTS,layout,show_docker:true}).includes('data-id="cached"'));
  }
});

check("a changed Docker address on a switch needs matching peers on the same port", () => {
  const endpoint = {id:"cached",parent:"sw",port:"7",link_type:"eth",observed_via:["Router ARP"],
    mac:"02:42:c0:00:02:0c",ip:"192.0.2.21"};
  const peers = [1,2].map(i => ({...endpoint,id:"p"+i,ip:"192.0.2."+i,mac:"02:42:c0:00:02:0"+i}));
  function visible(changes, others, opts={}) {
    const tree = {id:"sw",children:[{...endpoint,...changes},...others]};
    return T.visibleTree(tree,opts).tree.children.some(c => c.id==="cached");
  }
  assert.ok(!visible({},peers));
  assert.ok(visible({},peers,{show_docker:true}));
  assert.ok(visible({},[peers[0],{...peers[1],port:"8"}]));
  assert.ok(visible({},[peers[0],peers[0]]));
  for (const attrs of [{manual_link:true},{name:"Storage"},{rack_unit:2},{is_vm:false},
    {observed_via:["mDNS"]},{mac:"02:00:c0:00:02:0c"}]) assert.ok(visible(attrs,peers));
});

check("advertised switch shows all downstream addresses without inventing sockets", () => {
  const children = Array.from({length:13}, (_,i) => ({
    id:"host"+i, name:"Office <"+i+">", ip:"192.0.2."+(10+i), mac:"00:00:5e:00:53:"+(10+i),
    status:"up", parent:"hp",link_type:"unknown",discovery:"inferred",
  }));
  const hp = {id:"hp",name:"HP 1810-48G",model:"HP 1810-48G",role:"Switch",port_count:48,
    access_driver:"snmp",parent:"core",port:"sfp-sfpplus3",link_type:"eth",children};
  const core = {id:"core",name:"Core",role:"Switch",model:"CRS354-48P-4S+2Q+",children:[hp]};
  const tree = {id:"wan",children:[core,{id:"gw",role:"Router"}]};
  const opts = {...OPTS,layout:"rack",auto_rack:true,nb:true};
  const layout = T.computeRack(tree,opts);
  const box = layout.rackBoxes[2];
  assert.equal(box.node.id,"hp");
  assert.equal(box.cells.length,52);
  assert.ok(box.cells.every(c => !c.links.length));
  assert.equal(layout.bundles.length,0);
  assert.equal(layout.flankBoxes.length,13);
  assert.equal(layout.cables.filter(c => c.parent === core).length,1);
  assert.equal(layout.cables.find(c => c.parent === hp).linkIds.length,13);
  const html = T.renderRack(tree,opts,layout);
  assert.ok(html.includes("Porter krever SNMP") && html.includes('stroke-dasharray="3 4"'));
  assert.ok(T.renderRack(tree,{...opts,edit:true}).includes("Porter krever SNMP"));
  hp.pending = true;
  assert.ok(T.renderRack(tree,{...opts,edit:true}).includes("Henter portdata"));
  delete hp.pending;
  const info = T.switchDetails(hp,core,true,true);
  assert.ok(info.includes("SNMP") && info.includes("Ukjent") && info.includes("Office &lt;0&gt;"));
  for (const c of children) assert.ok(info.includes(c.ip) && info.includes(c.mac) && html.includes(c.ip));
  hp.peer_port = "port51";
  Object.assign(children[0], {port:"port8",discovery:"resolved",link_type:"eth"});
  const updated = T.computeRack(tree,opts).rackBoxes[2];
  assert.equal(updated.cells.length,52);
  assert.equal(updated.cells[50].links[0],hp);
  assert.equal(updated.cells[7].links[0],children[0]);
  assert.equal(updated.downstream.links.length,12);
});

check("small measured groups show their clients on one cable by default", () => {
  const children = Array.from({length:5}, (_, i) => ({id:"guest"+i, parent:"edge",
    port:"7", discovery:"resolved", link_type:"eth"}));
  const tree = {id:"wan",children:[{id:"edge",role:"Switch",rack_unit:1,children}]};
  const layout = T.computeRack(tree,OPTS);
  assert.equal(layout.flankBoxes.length,5);
  assert.equal(layout.cables.length,1);
  const closed = T.computeRack(tree,{...OPTS,expanded:new Set([layout.bundles[0].key])});
  assert.equal(closed.flankBoxes.length,0);
  assert.equal(closed.cables.length,1);
});

check("last measured port is visibly historical", () => {
  const child={id:"phone",name:"Phone",port:"ether3",discovery:"stale",status:"warn",link_type:"eth"};
  const tree={id:"wan",children:[{id:"src",rack_unit:1,children:[child]}]};
  const html=T.renderRack(tree,{...OPTS,nb:true});
  assert.ok(html.includes("Sist sett") && html.includes('stroke-dasharray="3 5"'));
});

{
  const nas = {id:"nas", name:"Storage", rack_unit:8};
  const tree = {id:"wan", children:[
    {id:"guest", name:"<test>", ip:"192.0.2.3", mac:"02:42:c0:00:02:03", rack_unit:7},
    {id:"vm", is_vm:true, rack_unit:2}, nas,
  ]};
  const opts = {...T.DEFAULTS, rack_units:9, nb:true, edit:true, show_virtual:false, show_docker:false};
  const slots = {guest:{unit:7,height:1,present:true}, ip_192_0_2_1:{unit:9,height:1,present:false},
    vm:{unit:2,height:1,present:true}, nas:{unit:8,height:1,present:true}};
  const view = T.visibleTree(tree,opts).tree;
  const reserved = T.hiddenReservations(tree,view,slots,true);
  check("edit view identifies saved positions omitted from the filtered tree", () => {
    assert.equal(reserved.length,3);
    const html = T.renderRack(view,{...opts,reserved});
    assert.ok(html.includes("U7 · Skjult Docker-container · &lt;test&gt;"));
    assert.ok(html.includes("U9 · Tidligere plassering · 192.0.2.1"));
    assert.ok(html.includes("U2 · Skjult VM"));
    assert.ok(html.includes('data-reservation="guest" role="button" tabindex="0"'));
    assert.ok(html.includes('aria-label="Frigjør U9'));
    assert.ok(!T.renderRack(view,{...opts,reserved,edit:false}).includes("data-reservation"));
    assert.ok(!T.renderRack(view,opts).includes("Tidligere plassering"));
    assert.equal(T.hiddenReservations(tree,tree,slots,true).length,1);
  });
  const sent = [];
  const card = Object.assign(Object.create(T.TopographCard.prototype), {
    _reserved:reserved, _boxes:[{node:nas}], _config:opts, _notice:{}, _bar:{replaceChildren(){}},
    _hass:{language:"nb", connection:{async sendMessagePromise(msg) { sent.push(msg); }}},
    _confirmRelease:async()=>false,
  });
  await card._sendPlacement("nas",{rack_unit:7});
  await card._clearReservation("guest");
  assert.equal(sent.length,0);
  card._confirmRelease = async()=>true;
  await card._sendPlacement("nas",{rack_unit:7});
  await card._sendPlacement("nas",{rack_unit:9});
  await card._sendPlacement("nas",{rack_unit:6});
  check("cancel does not save and confirmation releases only overlapping rows", () => {
    assert.equal(sent.length,3);
    assert.deepEqual(Object.keys(sent[0].release),["guest"]);
    assert.deepEqual(Object.keys(sent[1].release),["ip_192_0_2_1"]);
    assert.ok(!sent[2].release);
  });
  sent.length = 0;
  await card._clearReservation("nas");
  await card._clearReservation("guest");
  await card._clearReservation("ip_192_0_2_1");
  check("a standalone release only sends the selected reservation", () => {
    assert.equal(sent.length,2);
    for (const [i,key] of ["guest","ip_192_0_2_1"].entries()) {
      assert.equal(sent[i].node_id,key);
      assert.equal(sent[i].clear_reservation,slots[key]);
      assert.ok(!("rack_unit" in sent[i]));
    }
  });
}

check("rack controls reflect the displayed position, including suggestions and overflow", () => {
  const hidden = T.editorFields({rack_unit:14,role:"Switch"},{mounted:false});
  assert.ok(!hidden.inRack && !hidden.count && hidden.color && hidden.canMount);
  const suggested = T.editorFields({role:"Router"},{mounted:true});
  assert.ok(suggested.inRack && suggested.count && suggested.color);
  const client = T.editorFields({role:"Printer"},{mounted:false});
  assert.ok(!client.inRack && !client.count && !client.color && client.canMount);
  const server = T.editorFields({role:"File server"},{mounted:true});
  assert.ok(server.inRack && !server.count && server.color);
});

check("editor controls follow suggested and selected categories, independent of icon", () => {
  for (const type of ["tablet","camera","ap","router","switch","server","printer","vm"]) {
    const n = {device_type:type,icon:"camera"};
    for (const mounted of [true,false]) {
      const f = T.editorFields(n,{mounted});
      assert.equal(f.count,mounted && ["switch","router","ap"].includes(type));
      assert.equal(f.bays,mounted && type==="server");
      assert.equal(f.location,["tablet","ap"].includes(type));
    }
  }
  assert.ok(T.editorFields({name:"Office tablet"},{}).location);
  assert.ok(!T.editorFields({name:"Office tablet",device_type:"printer"},{}).location);
  assert.ok(!T.editorFields({device_type:"server"},{mounted:true,hasGrid:true}).bays);
});

check("camera links replace room settings and list only compatible entities", () => {
  const states = {
    "camera.studio":{attributes:{friendly_name:"Studio <A>"}},
    "camera.entry":{}, "sensor.studio":{}, "light.studio":{}, "media_player.tv":{}, "vacuum.robot":{},
  };
  const fields = T.editorFields({name:"Office camera"},{});
  assert.ok(fields.entity && !fields.location);
  const options = T.entityChoices(states,"camera");
  assert.equal(options.length,2);
  const html = T.entityOptions(options,"camera.studio","studio",true);
  assert.ok(html.includes('value="camera.studio" selected') && html.includes("Studio &lt;A&gt;"));
  assert.ok(!html.includes("camera.entry") && !html.includes("sensor.studio"));
  assert.ok(T.entityOptions(options,"camera.old","",true).includes("Inaktiv kobling"));
  for (const [type,id] of [["speaker","media_player.tv"],["tv","media_player.tv"],
    ["bulb","light.studio"],["vacuum","vacuum.robot"],["sensor","sensor.studio"]]) {
    assert.equal(T.entityChoices(states,type)[0].id,id);
  }
});

check("entity shortcuts preserve network identity, connectivity and custom names", () => {
  const id="camera.lab", states={[id]:{state:"unavailable",attributes:{friendly_name:"Lab <camera>"}}};
  const mac="00:00:5e:00:53:04";
  const n={id:"client",name:mac,mac,port:"5",link_type:"eth",status:"up",device_type:"camera",location:"Old room"};
  const tree={id:"wan",children:[{id:"sw",rack_unit:1,children:[n]}]};
  T.bindEntity(n,id,{});
  assert.ok(!n.linkedEntity);
  T.bindEntity(n,id,states);
  assert.ok(n.linkedEntity===id && n.name===mac && n.port==="5" && n.status==="up");
  for (const render of [T.renderRack,T.renderTopology]) {
    const svg=render(tree,OPTS);
    assert.ok(svg.includes("Lab &lt;camera&gt;") && !svg.includes("Old room"));
    assert.ok(svg.includes('data-id="client" role="button"') && !svg.includes("<camera>"));
    assert.ok(!render(tree,{...OPTS,tap_action:"none"}).includes('data-id="client" role="button"'));
  }
  const fallback={id:"lab",name:"Demo A1B2",name_from_vendor:true,vendor:"Demo Industrial",device_type:"camera"};
  T.bindEntity(fallback,id,states);
  assert.equal(fallback.entityName,n.entityName);
  assert.ok(T.renderRack({id:"wan",children:[fallback]},OPTS).includes("Demo Industrial"));
  const renamed={name:"Manual label",device_type:"camera"};
  T.bindEntity(renamed,id,states);
  assert.ok(!renamed.entityName && renamed.linkedEntity===id);
  const incompatible={device_type:"vacuum"};
  T.bindEntity(incompatible,id,states);
  assert.ok(!incompatible.linkedEntity);
});

check("assigned guests use separate visibility filters and keep measured data intact", () => {
  const host={id:"lab",rack_unit:2,port:"4",device_type:"server",vm_host:true,docker_host:true};
  const sw={id:"edge",rack_unit:1,role:"Switch",port_count:8,children:[host,
    {id:"app",port:"4",link_type:"eth"}, {id:"db",port:"4",link_type:"eth"}]};
  const tree={id:"wan",children:[sw]};
  const before=JSON.stringify(tree);
  for (const vm of [true,false]) for (const docker of [true,false]) {
    const opts={...OPTS,rack_units:3,guestLinks:{lab:{app:"docker",db:"vm"}},
      show_virtual:vm,show_docker:docker};
    const view=T.visibleTree(tree,opts);
    assert.equal(view.vms,vm?0:1);
    assert.equal(view.docker,docker?0:1);
    const guests=view.tree.children[0].children[0].children;
    assert.equal(guests.length,Number(vm)+Number(docker));
    assert.ok(guests.every(g=>g.parent==="lab" && g.link_type==="virt" && !g.port));
    const rack=T.computeRack(view.tree,opts);
    assert.equal(rack.cables.filter(c=>c.parent.id==="lab").length,guests.length);
    assert.equal(T.computeLayout(view.tree,opts).nodes.length,3+guests.length);
  }
  assert.equal(JSON.stringify(tree),before);
  assert.equal(T.visibleTree(tree,OPTS).tree.children[0].children[1].port,"4");
});

check("rack host lists assigned and detected guests even with both filters off", () => {
  const host={id:"lab",device_type:"server",vm_host:true,docker_host:true,rack_unit:1,size_u:4,
    children:[{id:"detected",name:"Compute",link_type:"virt"}]};
  const tree={id:"wan",children:[host,
    {id:"vm",name:"Lab <VM>",ip:"192.0.2.40"},{id:"app",name:"Gallery",ip:"192.0.2.41"}]};
  const before=JSON.stringify(tree);
  const opts={...OPTS,rack_units:4,show_virtual:false,show_docker:false,guestLinks:{lab:{vm:"vm",app:"docker"}}};
  const view=T.visibleTree(tree,opts);
  assert.equal(view.vms,2);
  assert.equal(view.docker,1);
  assert.equal(view.tree.children[0].children.length,0);
  const svg=T.renderRack(view.tree,opts);
  assert.ok(svg.includes("VM host · 2") && svg.includes("Docker host · 1"));
  assert.ok(svg.includes("Gallery") && svg.includes("Compute") && svg.includes("Lab &lt;VM&gt;"));
  assert.ok(svg.includes("192.0.2.40") && svg.includes("192.0.2.41"));
  assert.ok(!svg.includes('data-id="vm"') && !svg.includes('data-id="app"') && !svg.includes("<VM>"));
  assert.ok(svg.includes('data-panel="vm"') && tagsBalanced(svg,"svg"));
  assert.ok(!T.renderRack(view.tree,{...opts,tap_action:"none"}).includes('aria-haspopup="dialog"'));
  assert.equal(JSON.stringify(tree),before);
});

check("a host with no guests uses the full drive area and keeps its empty role in the header", () => {
  const server={id:"store",device_type:"server",rack_unit:1,size_u:4,drive_bays:16};
  const opts={...OPTS,rack_units:4,bayLinks:{store:{16:"sensor.capacity"}},
    bayStates:{"sensor.capacity":{state:"128",attributes:{unit_of_measurement:"GB"}}}};
  const render=()=>T.renderRack({id:"wan",children:[server]},opts);
  const trays=svg=>svg.match(/<g data-bay="[0-9]+"[\s\S]*?<\/g>/g);
  const plain=trays(render());
  server.docker_host=true;
  const svg=render();
  assert.equal(plain.length,16);
  assert.deepEqual(trays(svg),plain);
  assert.ok(svg.includes(">128 GB</text>") && !svg.includes("data-host-list"));
  assert.ok(svg.includes('data-host="docker_host"') && svg.includes("Docker host · 0"));
  assert.equal((svg.match(/aria-haspopup="dialog"/g)||[]).length,1);
});

check("uneven inventories have separate previews and independent counts", () => {
  const server={id:"lab",device_type:"server",vm_host:true,docker_host:true,rack_unit:1,size_u:4,
    hostGuests:Array.from({length:45},(_,i)=>({id:"g"+i,guestKind:i<3?"vm":"docker",
      name:(i<3?"Machine ":"Service ")+i,ip:"192.0.2."+(i+1)}))};
  const render=()=>T.renderRack({id:"wan",children:[server]},{...OPTS,rack_units:4});
  const svg=render();
  assert.ok(svg.includes(">Machine 2</text>") && svg.includes(">Service 5</text>"));
  assert.ok(!svg.includes(">Service 44</text>") && />\+\d+<\/text>/.test(svg));
  assert.ok(svg.includes("VM host · 3") && svg.includes("Docker host · 42"));
  assert.doesNotMatch(svg,/View all 45|45 guests|data-host-list/);
  server.vm_display="details";
  server.docker_display="count";
  const mixed=render();
  assert.ok(mixed.includes(">192.0.2.3</text>") && mixed.includes("Docker host · 42"));
  assert.ok(!mixed.includes("Service 3") && mixed.includes('data-panel="vm"'));
  server.docker_display="hidden";
  assert.ok(!render().includes("docker_host") && render().includes("VM host · 3"));
  assert.ok(!T.guestDetails(server,"",false).includes("Service 3"));
  server.docker_display="names";
  assert.ok(render().includes(">Service 8</text>"));
  server.size_u=2;
  assert.ok(render().includes(">Service 3</text>") && render().includes(">192.0.2.1</text>"));
});

check("all VM and Docker display combinations keep disk links and fit the faceplate", () => {
  const modes=[null,"count","names","details","icons","hidden"];
  const hostGuests=Array.from({length:60},(_,i)=>({id:"g"+i,guestKind:i%2?"vm":"docker",
    name:"Service "+i,ip:"192.0.2."+(i+1)}));
  for (const size_u of [1,2,3,4,8]) for (const drive_bays of [0,4,16]) {
    for (const vm_display of modes) for (const docker_display of modes) {
      const server={id:"lab",device_type:"server",rack_unit:1,size_u,drive_bays,
        vm_host:true,docker_host:true,vm_display,docker_display,hostGuests};
      const svg=T.renderRack({id:"wan",children:[server]}, {...OPTS,rack_units:8,bayLinks:{lab:{1:"sensor.first"}}});
      assert.equal(svg.includes('data-host="vm_host"'),vm_display!=="hidden");
      assert.equal(svg.includes('data-host="docker_host"'),docker_display!=="hidden");
      assert.equal(svg.includes("sensor.first"),drive_bays>0);
      assert.equal((svg.match(/data-bay=/g)||[]).length,drive_bays);
      assert.doesNotMatch(svg,/NaN|Infinity|height="-/);
      const h=Number(svg.match(/class="tg-server"[^>]* height="([\d.]+)"/)[1]);
      const layout=T.serverLayout(server,OPTS,900,h,drive_bays);
      const boxes=[layout.drives,...layout.roles.map(r=>r.area)].filter(Boolean);
      for (const [i,b] of boxes.entries()) {
        assert.ok(b.x>=0 && b.y>=0 && b.w>0 && b.h>0 && b.x+b.w<=900 && b.y+b.h<=h);
        for (const a of boxes.slice(0,i)) {
          assert.ok(a.x+a.w<=b.x || b.x+b.w<=a.x || a.y+a.h<=b.y || b.y+b.h<=a.y);
        }
      }
      if (!drive_bays && layout.roles.some(r=>r.area)) assert.ok(!svg.includes("url(#tg-mesh)"));
    }
  }
});

check("drive orientation and guest placement change independently without moving entity links", () => {
  const server={id:"lab",device_type:"server",vm_host:true,rack_unit:1,size_u:4,drive_bays:4,
    hostGuests:[{id:"app",name:"Home Assistant",guestKind:"vm"}]};
  for (const cols of [1,2,4]) for (const position of ["above","below","left","right"]) {
    Object.assign(server,{drive_columns:cols,guest_position:position});
    const {drives,roles,columns}=T.serverLayout(server,OPTS,900,356,4);
    const area=roles[0].area;
    assert.ok(({left:area.x+area.w<drives.x,right:area.x>drives.x+drives.w,
      above:area.y+area.h<drives.y,below:area.y>drives.y+drives.h})[position]);
    const slots=T.driveLayout(4,4,drives.w,drives.h,columns);
    assert.equal(new Set(slots.map(s=>s.x)).size,cols);
    assert.equal(new Set(slots.map(s=>s.y)).size,4/cols);
    const svg=T.renderRack({id:"wan",children:[server]}, {...OPTS,rack_units:4,bayLinks:{lab:{4:"sensor.disk"}}});
    assert.match(svg,/Drive bay 4 · sensor.disk/);
  }
});

check("three VM details fill three rows next to a 2 by 2 drive bank", () => {
  const server={id:"lab",device_type:"server",vm_host:true,vm_display:"details",rack_unit:1,
    size_u:4,drive_bays:4,drive_columns:2,
    hostGuests:[1,2,3].map(i=>({id:"g"+i,name:"Machine "+i,ip:"192.0.2."+i,guestKind:"vm"}))};
  for (const pitch of [98,146,156]) {
    const {drives,roles}=T.serverLayout(server,OPTS,900,62+3*pitch,4);
    const trays=T.driveLayout(4,4,drives.w,drives.h,2);
    assert.ok(trays[0].y===0 && trays[3].y+trays[3].h===drives.h);
    const {w,h}=roles[0].area;
    const {slots,more}=T.serviceGrid(3,w,h,false,false,true);
    assert.equal(more,0);
    assert.equal(slots.length,3);
    assert.equal(new Set(slots.map(s=>s.x)).size,1);
    assert.equal(new Set(slots.map(s=>s.y)).size,3);
  }
  const svg=T.renderRack({id:"wan",children:[server]}, {...OPTS,rack_units:4,
    bayLinks:{lab:{4:"sensor.temp"}},bayStates:{"sensor.temp":{state:"33",attributes:{unit_of_measurement:"°C"}}}});
  assert.ok(svg.includes(">33 °C</text>") && svg.includes(">192.0.2.3</text>"));
});

check("uneven service rows fill the panel and count overflow once", () => {
  for (const icons of [true,false]) for (const h of [72,144,298,432]) for (const n of [1,3,5,7,11,42]) {
    const {slots,more}=T.serviceGrid(n,416,h,icons,false,!icons);
    assert.equal(slots.length+(more?more-1:0),n);
    for (const y of new Set(slots.map(s=>s.y))) {
      const row=slots.filter(s=>s.y===y);
      assert.equal(row[0].x,9);
      assert.ok(Math.abs(row.at(-1).x+row.at(-1).w-413)<1e-6);
      assert.ok(row.every(s=>s.y>=0 && s.y+s.h<=h && s.h>0));
    }
  }
});

check("diskless hosts use the full face for local icons and escape unrecognized services", () => {
  const server={id:"lab",device_type:"server",docker_host:true,rack_unit:1,size_u:4,drive_bays:0,
    docker_display:"icons",hostGuests:["Sonarr","<img src=x>","Home Assistant"].map((name,i)=>
      ({id:"g"+i,name,guestKind:"docker"}))};
  const svg=T.renderRack({id:"wan",children:[server]}, {...OPTS,rack_units:4});
  assert.doesNotMatch(svg,/<img |<image |url\(#tg-mesh\)|data-bay=/);
  assert.ok(svg.includes("&lt;img") && svg.includes("#14c6fb") && svg.includes("#25bdee"));
  const layout=T.serverLayout(server,OPTS,900,356,0);
  assert.equal(layout.drives,null);
  assert.equal(layout.roles[0].area.h,288);
});

check("compact hosts show counters and dense lists fit the chassis", () => {
  const host={id:"lab",device_type:"server",vm_host:true,rack_unit:1,
    children:Array.from({length:25},(_,i)=>({id:"g"+i,link_type:"virt",name:"Lab "+i}))};
  for (const size_u of [1,2,4]) {
    const cfg={...OPTS,rack_units:4,show_virtual:false};
    const view=T.visibleTree({id:"wan",children:[{...host,size_u}]},cfg);
    const svg=T.renderRack(view.tree,cfg);
    assert.ok(svg.includes("VM host · 25") && svg.includes('aria-haspopup="dialog"'));
    assert.equal(svg.includes("data-panel="),size_u>1);
    assert.equal(svg.includes("Lab 0"),size_u>1);
    assert.ok(!svg.includes("Lab 24") && !svg.includes("NaN"));
    if (size_u===4) assert.match(svg,/>\+\d+<\/text>/);
  }
});

check("guest lists keep roles separate, fall back to IP, and show MAC only in details", () => {
  const mac="02:42:c0:00:02:41";
  const host={id:"lab",device_type:"server",vm_host:true,docker_host:true,rack_unit:1,size_u:4,
    hostGuests:[{id:"vm1",name:"Mail <VM>",guestKind:"vm"},
      {id:"app",name:mac,mac,ip:"192.0.2.65",guestKind:"docker"},
      {id:"web",name:"Web & API",ip:"192.0.2.99",guestKind:"docker"}]};
  const svg=T.renderRack({id:"wan",children:[host]},{...OPTS,rack_units:4});
  assert.ok(svg.includes("Web &amp; API") && svg.includes("Mail &lt;VM&gt;"));
  assert.ok(svg.includes(">192.0.2.65</text>") && !svg.includes(">"+mac+"</text>"));
  const html=T.guestDetails(host,"docker_host",true);
  assert.ok(html.includes(mac) && html.includes('type="search"') && !html.includes("Mail"));
  const rows=[{textContent:"Web & API"},{textContent:mac}];
  const fields={output:{},p:{},".tg-inv-scroll":{scrollTop:42}};
  const dialog={querySelectorAll:()=>rows,querySelector:key=>fields[key]};
  T.filterInventory(dialog,"  WEB ");
  assert.ok(!rows[0].hidden && rows[1].hidden && fields.p.hidden);
  assert.equal(fields[".tg-inv-scroll"].scrollTop, 0);
  T.filterInventory(dialog,"nothing");
  assert.equal(fields.output.textContent,"0 / 2");
  assert.ok(!fields.p.hidden);
  T.filterInventory(dialog,"");
  assert.ok(rows.every(r=>!r.hidden));
  assert.equal(fields.output.textContent,"");
});

check("switch details keep port, addresses and status together and escape the inventory", () => {
  const sw = {name:"Lab <switch>",role:"Switch",port:"ether1",children:[
    {id:"a",name:"Lab <one>",port:"ether10",device_type:"camera",status:"up",vendor:"A & B"},
    {id:"b",name:"Lab two",port:"ether2",link_type:"eth",speed:"1G",medium:"copper",
      ip:"192.0.2.35",mac:"00:00:5e:00:53:23",last_seen:1700000000},
    {id:"c",name:"Unknown",port:"ether3"}
  ]};
  const html=T.switchDetails(sw,null,true,false);
  for (const value of ['type="search"','data-state="up"','data-state="unknown"','data-state="seen"',
    'Lab &lt;switch&gt;','A &amp; B','Lab &lt;one&gt;','data-icon="camera"','Kobber · 1G',
    '192.0.2.35','00:00:5e:00:53:23','3 enheter']) assert.ok(html.includes(value),value);
  assert.ok(html.indexOf("Lab two") < html.indexOf("Lab &lt;one&gt;"));
  assert.equal((html.match(/<th scope="col">/g)||[]).length,5);
  assert.match(T.switchDetails({},null,false,false),/No devices to display/);
});

check("server inventory filters have counts and selected state, missing guests remain distinct", () => {
  const host={name:"Lab",vm_host:true,docker_host:true,hostGuests:[
    {id:"guest1",name:"Office",guestKind:"vm",status:"up"},
    {id:"guest2",name:"Web",guestKind:"docker",missing:true},
    {id:"guest3",name:"Media",guestKind:"docker",status:"down"}]};
  const html=T.guestDetails(host,"docker_host",false);
  assert.match(html,/data-group="" aria-pressed="false">All <b>3/);
  assert.match(html,/data-group="docker_host" aria-pressed="true">Docker <b>2/);
  assert.doesNotMatch(html,/Office/);
  assert.match(html,/data-state="missing">Not seen/);
  assert.match(html,/data-state="down">Offline/);
  assert.match(T.guestDetails(host,"",true),/Office/);
  host.docker_display="hidden";
  assert.doesNotMatch(T.guestDetails(host,"",true),/data-group=|Media/);
});

check("automatic VM ownership and manual wiring take priority over old assignments", () => {
  const tree={id:"wan",children:[
    {id:"auto",children:[{id:"vm",link_type:"virt"}]},
    {id:"saved",device_type:"server",vm_host:true},
    {id:"wired",link_type:"eth",port:"2",manual_link:true},
  ]};
  const opts={...OPTS,guestLinks:{saved:{vm:"vm",wired:"vm"}}};
  const [auto,saved,wired]=T.visibleTree(tree,opts).tree.children;
  assert.equal(auto.children[0].id,"vm");
  assert.equal(saved.children.length,0);
  assert.equal(wired.port,"2");
  const hidden=T.visibleTree(tree,{...opts,show_virtual:false}).tree.children[0];
  assert.equal(T.deviceType(hidden),"server");
});

check("both host roles are available on servers without changing guest filters", () => {
  const server = {id:"lab",name:"Storage",role:"File server",rack_unit:2,port:"2",link_type:"eth",
    children:[{id:"guest",name:"Guest",link_type:"virt"}]};
  const sw = {id:"edge",role:"Switch",rack_unit:1,children:[server]};
  const tree = {id:"wan",children:[sw]};
  const opts = {...OPTS,nb:true,show_virtual:false,show_docker:false,rack_units:5};
  assert.ok(T.editorFields(server,{mounted:false}).hosts);
  assert.ok(T.editorFields({device_type:"server"},{mounted:true,hasGrid:true}).hosts);
  assert.ok(!T.editorFields({device_type:"vm"},{mounted:false}).hosts);
  for (const size of [1,4]) for (const vm of [true,false]) for (const docker of [true,false]) {
    Object.assign(server,{size_u:size,vm_host:vm,docker_host:docker});
    const view = T.visibleTree(tree,opts);
    assert.equal(view.vms,1);
    assert.equal(view.docker,0);
    const svg = T.renderRack(view.tree,opts);
    assert.ok(svg.includes('data-id="lab"') && !svg.includes('data-id="guest"'));
    assert.equal(svg.includes('data-host="vm_host"'),vm);
    assert.equal(svg.includes('data-host="docker_host"'),docker);
    assert.equal(svg.includes("VM-vert"),vm);
    assert.equal(svg.includes("Docker-vert"),docker);
    const details = T.switchDetails(sw,tree,false,true);
    assert.equal(details.includes("VM host"),vm);
    assert.equal(details.includes("Docker host"),docker);
  }
  Object.assign(server,{vm_host:true,docker_host:true,device_type:"tablet"});
  assert.ok(!T.editorFields(server,{mounted:true}).hosts);
  assert.ok(!T.renderRack(tree,opts).includes("data-host="));
  assert.ok(!T.switchDetails(sw,tree,false,true).includes("Docker host"));
});

check("server bays and room names use only settings for the current type", () => {
  const client = {id:"demo",name:"Demo",rack_unit:1,device_type:"server",drive_bays:12,
    location:"Room <2>",port_count:8};
  const tree = {id:"wan",children:[client]};
  const html = () => T.renderRack(tree,OPTS);
  assert.equal((html().match(/fill="url\(#tg-tray\)"/g)||[]).length,12);
  assert.ok(!html().includes("Room"));
  client.device_type = "switch";
  assert.equal((html().match(/data-socket=/g)||[]).length,8);
  client.device_type = "tablet";
  assert.ok(html().includes("Room &lt;2&gt;") && !html().includes("Room <2>"));
  client.device_type = "server";
  client.children = [{id:"host",port:"2",link_type:"eth"}];
  assert.ok(!html().includes('class="tg-server"') && html().includes('data-socket="host"'));
});

check("only manual physical links have editable ports and VMs have no rack controls", () => {
  for (const kind of ["eth","fiber","wifi","virt"]) {
    assert.ok(!T.editorFields({}, {manual:false,kind}).wired);
    const fields = T.editorFields({}, {mounted:true,manual:true,kind});
    assert.equal(fields.wired,["eth","fiber"].includes(kind));
    assert.equal(fields.inRack,kind!=="virt");
  }
  assert.ok(!T.editorFields({}, {mounted:true,vm:"yes"}).canMount);
  assert.ok(T.editorFields({is_vm:true}, {mounted:true,vm:"no"}).inRack);
});

check("rack summary counts current wired links separately from past links and hidden guests", () => {
  const summary = T.mapSummary([
    {status:"up", link_type:"fiber", port:"1"},
    {status:"up", link_type:"wifi", port:"AP"},
    {discovery:"stale", link_type:"eth", port:"2"},
  ], {nb:true, docker:3, vms:1, unlocated:2, canEdit:true, edit:true, suggested:true});
  for (const part of ["3</b> på kartet","2</b> aktive","1</b> med port","2</b> uten kjent tilkobling",
    "3</b> Docker","1</b> VM","tg-proposal","Dra for å flytte","Ferdig"]) assert.ok(summary.includes(part), part);
});

check("rack edit controls and hints follow permissions, mode and placement warnings", () => {
  const view = T.mapSummary([], {canEdit:true});
  assert.match(view, /Edit rack/);
  assert.doesNotMatch(view, /Drag to move|tg-proposal|Hidden/);
  const conflict = T.mapSummary([], {canEdit:true, edit:true, placementHint:"Conflict"});
  assert.match(conflict, /Done/);
  assert.doesNotMatch(conflict, /Drag to move/);
  assert.doesNotMatch(T.mapSummary([], {edit:true, canEdit:false}), /data-toggle|Drag to move/);
});

check("WAN and live jacks are map annotations, not extra discovered devices", () => {
  const opts = {...OPTS,layout:"rack",editCables:true,nb:true,rack_units:3};
  const sw = {id:"sw",name:"Switch",role:"Switch",rack_unit:1,port_count:8,
    ports:{outside:{wan:"route",slot:"ether7",up:true,speed:"1Gbps"},
      1:{up:true},2:{up:false},3:{up:true,learned:true},4:{up:true},5:{up:true},
      6:{wan:"manual",name:"Backup",up:false},bridge:{logical:true,up:true}},
    peer_port:"5",children:[{id:"pc",name:"PC",port:"4",link_type:"eth"}]};
  const {tree} = T.visibleTree({id:"wan",children:[sw]},opts);
  const node = tree.children[0];
  assert.equal(sw.children.length,1);
  assert.equal(node.children.length,4);
  assert.equal(node.children.find(n=>n.port==="6").status,"down");
  assert.equal(node.children.find(n=>n.port==="outside").icon,"cloud");
  const layout = T.computeRack(tree,opts);
  assert.equal(layout.rackBoxes[0].cells[6].label,"outside");
  const svg = T.renderRack(tree,opts);
  assert.match(svg,/Internett/);
  assert.match(svg,/Ukjent enhet/);
  assert.match(svg,/data-jack="outside"/);
  assert.doesNotMatch(T.renderRack(tree,{...opts,editCables:false}),/data-jack=/);
  assert.doesNotMatch(T.switchDetails(node,tree,true,true),/Ukjent enhet|Backup/);
});

check("An AP reports a spare live jack on its own card without adding a client or cable", () => {
  const opts = {...OPTS,layout:"rack",editCables:true,nb:true,rack_units:3};
  const ap = {id:"ap",name:"Lab AP",role:"Access point",port:"ether6",peer_port:"ether1",link_type:"eth",
    ports:{uplink:{slot:"ether1",up:true},ether2:{up:true,speed:"10Mbps"},ether3:{up:false},ether4:{up:true,learned:true}},
    children:[{id:"phone",name:"Phone",port:"wlan",link_type:"wifi"}]};
  const raw = {id:"wan",children:[{id:"sw",role:"Switch",rack_unit:1,port_count:8,children:[ap]}]};
  const render = () => T.visibleTree(raw,opts).tree;
  const tree = render(), node = tree.children[0].children[0];
  assert.equal(node.children.length,1);
  assert.equal(node.children[0].id,"phone");
  assert.equal(ap.portHints,undefined);
  assert.deepEqual([...node.portHints],["ether2"]);
  const svg = T.renderRack(tree,opts);
  assert.doesNotMatch(svg,/Ukjent enhet|:port:ap/);
  assert.doesNotMatch(T.renderTopology(tree,opts),/Ukjent enhet|:port:ap/);
  assert.match(svg,/data-jack="ether2" data-owner="ap"/);
  assert.match(svg,/ether2 · 10M<\/text>/);
  assert.match(svg,/Ingen MAC/);
  assert.doesNotMatch(T.renderRack(tree,{...opts,editCables:false}),/data-jack="ether2"/);
  ap.children.push({id:"pc",name:"PC",port:"ether2",link_type:"eth"});
  const wired = T.renderRack(render(),opts);
  assert.match(wired,/data-id="pc"/);
  assert.doesNotMatch(wired,/Ingen MAC|Ukjent enhet/);
  ap.children.pop();
  ap.peer_port = null;
  assert.doesNotMatch(T.renderRack(render(),opts),/Ingen MAC|Ukjent enhet/);
  ap.ports.ether2.wan = "manual";
  assert.match(T.renderRack(render(),opts),/class="tg-wan-end"/);
});

check("WAN ends use a standalone cloud with a port action in the rack and no device actions", () => {
  const router = {id:"r",name:"Router",role:"Router",rack_unit:1,port_count:8,
    ports:{ether1:{up:true,wan:"route",speed:"1Gbps"},8:{up:false,wan:"manual",name:"DSL <B>"}},
    children:[{id:"client",port:"ether2",name:"Laptop",link_type:"eth"}]};
  const opts = {...OPTS,nb:true,rack_units:2};
  const {tree} = T.visibleTree({id:"wan",children:[router]},opts);
  const rack = T.renderRack(tree,{...opts,editCables:true});
  const graph = T.renderTopology(tree,opts);
  for (const svg of [rack,graph]) {
    assert.equal(svg.match(/class="tg-wan-end"/g).length,2);
    assert.doesNotMatch(svg,/data-id=":port:/);
    assert.match(svg,/data-id="client"/);
    assert.match(svg,/ether1 · 1G/);
    assert.match(svg,/DSL &lt;B&gt;/);
    assert.match(svg,/Port 8/);
    assert.match(svg,/Link nede/);
  }
  assert.match(rack,/class="tg-wan-end"[^>]+data-jack="ether1"[^>]+role="button"/);
  assert.match(rack,/data-to=":port:r\/ether1"[^>]+data-wire=/);
  assert.doesNotMatch(graph,/data-jack=/);
  assert.doesNotMatch(T.renderRack(tree,opts),/data-jack=/);
});

check("the footer only lists WAN ports without a cloud, including in edit mode", () => {
  const router = {id:"gw",ports:{
    ether1:{wan:"route",egress:true,up:true},
    ether2:{wan:"manual",mode:"wan",name:"Backup",up:false},
  }};
  const {tree} = T.visibleTree({id:"wan",children:[router]},OPTS);
  assert.equal(T.wanSummary(tree.children,OPTS),"");
  const edit = T.wanSummary(tree.children,{edit:true,editCables:true});
  assert.match(edit,/data-add-wan/);
  assert.doesNotMatch(edit,/ether1|ether2|Backup|Internet/);
  const second = {id:"edge",ports:{ether1:{wan:"manual",name:"Other"}},peer_port:"ether1"};
  const mixed = T.wanSummary([...tree.children,second],{editCables:true});
  assert.match(mixed,/data-owner="edge" data-jack="ether1"/);
  assert.doesNotMatch(mixed,/data-owner="gw"/);
});

check("a known peer keeps its one cable and a WAN badge names the physical ingress", () => {
  const sw = {id:"edge",ports:{"17":{wan:"gateway",name:"ISP <test>",up:true,vlan:70}},
    children:[{id:"terminal",link_type:"eth",port:"17"}]};
  const {tree} = T.visibleTree({id:"wan",children:[sw]},OPTS);
  assert.equal(tree.children[0].children.length,1);
  const badge = T.wanSummary([sw],{nb:true,edit:true,editCables:true});
  for (const label of ["VLAN 70","Link oppe","ISP &lt;test&gt;","data-add-wan"]) assert.ok(badge.includes(label));
  assert.doesNotMatch(T.wanSummary([sw],{}),/data-jack|data-add-wan/);
  assert.equal(T.wanSummary([{ports:{1:{mode:"lan",egress:true}}}],{}),"");
});

check("distinct stack ports with the same number never share a socket", () => {
  const sw = {id:"edge",role:"Switch",rack_unit:1,ports:{"Gi1/0/1":{up:true},"Gi2/0/1":{up:true}}};
  const {tree} = T.visibleTree({id:"wan",children:[sw]},OPTS);
  const box = T.computeRack(tree,{...OPTS,rack_units:2}).rackBoxes[0];
  assert.equal(box.cells.length,2);
  assert.ok(box.cells.every(c=>c.links.length===1));
});

console.log(`card.test.mjs: ${tests} checks passed`);
