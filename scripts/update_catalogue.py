"""Edit src/protean/catalogue.json on a local page. Run it by hand before a release:

    uv run python scripts/update_catalogue.py

It reads the file as it is and pulls models.dev, then opens a page in your browser that shows what
the catalogue has, what is new and what has changed or gone. You add, edit, delete and update models
there and pick the preferred model of each provider. Nothing is written until you press Save, which
writes exactly what the page shows. Stop it with Ctrl+C.
"""

import argparse
import json
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import httpx2

from protean.providers.catalogue import Catalogue

SOURCE = "https://models.dev/api.json"
PROVIDERS = ("anthropic", "openai", "google")
OUT = Path(__file__).resolve().parents[1] / "src" / "protean" / "catalogue.json"


def model(m: dict) -> dict:
    """One model as the catalogue has it. A key models.dev has no value for is left out."""
    limit = m.get("limit") or {}
    cost = m.get("cost") or {}
    modalities = m.get("modalities") or {}
    out: dict = {
        "name": m.get("name"),
        "tools": bool(m.get("tool_call")),
        "reasoning": bool(m.get("reasoning")),
        "modalities": {
            "input": modalities.get("input") or [],
            "output": modalities.get("output") or [],
        },
        "limit": {k: limit[k] for k in ("context", "input", "output") if limit.get(k)},
    }
    prices = {
        ours: cost[theirs]
        for theirs, ours in (
            ("input", "input"),
            ("output", "output"),
            ("cache_read", "cacheRead"),
            ("cache_write", "cacheWrite"),
        )
        if cost.get(theirs) is not None
    }
    if prices:
        out["cost"] = prices
    if m.get("release_date"):
        out["released"] = m["release_date"]
    if m.get("status") == "deprecated":
        out["deprecated"] = True
    return out


def offered(source: dict) -> dict:
    """The chat models models.dev has for the providers Protean supports."""
    return {
        provider: {
            "name": source[provider]["name"],
            # models.dev leaves the type of a chat model out, and gives the others one
            "models": {
                mid: model(m)
                for mid, m in source[provider]["models"].items()
                if m.get("type") in (None, "chat")
            },
        }
        for provider in PROVIDERS
    }


def current() -> dict:
    """The catalogue as it is, with an empty entry for a provider it does not have yet."""
    found = json.loads(OUT.read_text(encoding="utf-8")) if OUT.is_file() else {}
    return {
        p: found.get(p) or {"name": p.capitalize(), "models": {}} for p in PROVIDERS
    }


def save(catalogue: dict) -> None:
    """Write the catalogue, newest model first. ValueError, saying why, when it is not one."""
    if set(catalogue) != set(PROVIDERS):
        raise ValueError(f"The providers must be {', '.join(PROVIDERS)}.")
    checked = Catalogue.model_validate(catalogue)
    for provider, found in checked.root.items():
        chosen = [m for m in found.models.values() if m.preferred]
        if len(chosen) != 1:
            raise ValueError(f"{found.name}: pick exactly one preferred model.")
        if chosen[0].deprecated:
            raise ValueError(f"{found.name}: the preferred model is deprecated.")
    ordered = {}
    for provider in PROVIDERS:
        # by id first, so that models of one day keep a fixed order, then newest first
        models = sorted(catalogue[provider]["models"].items())
        models.sort(key=lambda item: item[1].get("released") or "", reverse=True)
        ordered[provider] = {
            "name": catalogue[provider]["name"],
            "models": {
                mid: {
                    k: v
                    for k, v in m.items()
                    if not (k in ("deprecated", "preferred") and not v)
                }
                for mid, m in models
            },
        }
    OUT.write_text(
        json.dumps(ordered, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Model catalogue</title>
<style>
  body { margin: 0; background: #0b0b0d; color: #e8e8ea; font: 14px system-ui, sans-serif; }
  header { position: sticky; top: 0; z-index: 1; background: #0b0b0d; border-bottom: 1px solid #26262b; padding: 14px 24px; display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  h1 { font-size: 16px; margin: 0 16px 0 0; }
  main { padding: 16px 24px 60px; }
  button { background: #17171b; color: inherit; border: 1px solid #33333a; border-radius: 7px; padding: 6px 12px; cursor: pointer; font: inherit; }
  button:hover { border-color: #666; }
  button.primary { background: #fff; color: #000; border-color: #fff; }
  button.on { border-color: #fff; }
  button.small { padding: 3px 9px; font-size: 12.5px; }
  h2 { font-size: 12px; text-transform: uppercase; letter-spacing: .08em; color: #999; margin: 24px 0 8px; }
  table { border-collapse: collapse; width: 100%; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #1f1f24; vertical-align: top; }
  th { color: #888; font-weight: 500; font-size: 12px; }
  th.sort { cursor: pointer; user-select: none; white-space: nowrap; }
  th.sort:hover, th.sorted { color: #fff; }
  input[type=radio] { width: 22px; height: 22px; margin: 0; accent-color: #4df0a8; cursor: pointer; }
  input[type=radio]:disabled { cursor: not-allowed; }
  label.pick { flex-direction: row; justify-content: center; padding: 4px 0; cursor: pointer; }
  td.num { font-variant-numeric: tabular-nums; white-space: nowrap; }
  td.act { text-align: right; white-space: nowrap; }
  td.act button { margin-left: 6px; }
  .id { font-family: ui-monospace, monospace; }
  .sub { color: #888; font-size: 12px; }
  .tag { display: inline-block; border: 1px solid #44444c; border-radius: 20px; padding: 0 8px; margin-left: 6px; font-size: 11.5px; color: #bbb; }
  .tag.warn { border-color: #8a7330; color: #ffcf5c; }
  .tag.new { border-color: #2f7a55; color: #4df0a8; }
  #msg { margin-left: auto; }
  .bad { color: #ff8585; white-space: pre-wrap; } .good { color: #4df0a8; }
  dialog { background: #131317; color: inherit; border: 1px solid #33333a; border-radius: 12px; padding: 22px; width: 520px; }
  dialog::backdrop { background: rgba(0,0,0,.7); }
  .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px 14px; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #999; }
  input:not([type=checkbox]):not([type=radio]) { background: #0b0b0d; color: #e8e8ea; border: 1px solid #33333a; border-radius: 6px; padding: 7px 9px; font: inherit; }
  fieldset { border: 0; padding: 0; margin: 12px 0 0; display: flex; gap: 14px; flex-wrap: wrap; }
  legend { font-size: 12px; color: #999; margin-bottom: 6px; }
  fieldset label { flex-direction: row; align-items: center; color: #ddd; font-size: 13px; }
  .actions { display: flex; justify-content: flex-end; gap: 8px; margin-top: 18px; }
</style></head><body>
<header><h1>Model catalogue</h1><span id="tabs"></span>
  <span id="msg"></span><button id="add">Add model</button><button id="save" class="primary">Save</button></header>
<main id="main">Pulling models.dev…</main>
<dialog id="dialog"><form id="form">
  <h1 id="title"></h1>
  <div class="grid">
    <label>Model id (what the API takes)<input name="id" required></label>
    <label>Name<input name="name" required></label>
    <label>Context window (tokens)<input name="context" type="number" min="1" required></label>
    <label>Max output (tokens)<input name="output" type="number" min="1" required></label>
    <label>Max input (only if it has its own)<input name="input" type="number" min="1"></label>
    <label>Released<input name="released" type="date"></label>
    <label>Price in, $ per 1M<input name="c_input" type="number" min="0" step="any"></label>
    <label>Price out, $ per 1M<input name="c_output" type="number" min="0" step="any"></label>
    <label>Cache read, $ per 1M<input name="c_cacheRead" type="number" min="0" step="any"></label>
    <label>Cache write, $ per 1M<input name="c_cacheWrite" type="number" min="0" step="any"></label>
  </div>
  <fieldset id="flags"><legend>Model</legend></fieldset>
  <fieldset id="in"><legend>Takes</legend></fieldset>
  <fieldset id="out"><legend>Gives</legend></fieldset>
  <p class="bad" id="formError"></p>
  <div class="actions"><button type="button" id="cancel">Cancel</button><button class="primary">Done</button></div>
</form></dialog>
<script>
"use strict";
const KINDS = ["text", "image", "pdf", "audio", "video"];
const $ = (id) => document.getElementById(id);
let catalogue, source, tab, editing = null, dirty = false;
let deleted = {}; // provider -> the models deleted since the last save, to undo
const order = { new: { key: "released", down: true }, mine: { key: "released", down: true }, deleted: { key: "released", down: true } };

// every value goes in as text, never as markup: the names come from another site
function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  Object.assign(node, props);
  node.append(...children.filter((c) => c !== null && c !== ""));
  return node;
}
const tag = (text, kind = "") => el("span", { className: "tag " + kind, textContent: text });
const button = (text, onclick, extra = "") => el("button", { type: "button", className: "small " + extra, textContent: text, onclick });
const tokens = (n) => (n ? n.toLocaleString("en") : "–");
const price = (n) => (n === undefined ? "–" : `$${n}`);
const stable = (v) => JSON.stringify(v, (k, x) => (x && typeof x === "object" && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).sort()) : x));
function differences(mine, theirs) {
  const keys = new Set([...Object.keys(mine), ...Object.keys(theirs)]);
  keys.delete("preferred"); // ours, models.dev has no such thing
  return [...keys].filter((k) => stable(mine[k] || null) !== stable(theirs[k] || null));
}
const retiring = (id, m) => !!(m.deprecated || source[tab].models[id]?.deprecated);
// the columns that can be sorted: what each row is compared by
const COLUMNS = {
  preferred: ["Preferred", (id, m) => (m.preferred ? 1 : 0)],
  model: ["Model", (id) => id],
  context: ["Context", (id, m) => m.limit.context],
  output: ["Max output", (id, m) => m.limit.output],
  priceIn: ["Price in", (id, m) => m.cost?.input],
  priceOut: ["Price out", (id, m) => m.cost?.output],
  released: ["Released", (id, m) => m.released],
};
function sorted(rows, kind) {
  const { key, down } = order[kind];
  const value = COLUMNS[key][1];
  return [...rows].sort((a, b) => {
    const x = value(...a), y = value(...b);
    if (x === y) return a[0].localeCompare(b[0]);
    if (x === undefined || y === undefined) return x === undefined ? 1 : -1; // no value: last, either way
    return (typeof x === "string" ? x.localeCompare(y) : x - y) * (down ? -1 : 1);
  });
}
function sortBy(kind, key) {
  const was = order[kind];
  // ids read from a to z; for the rest the largest or newest come first
  order[kind] = { key, down: was.key === key ? !was.down : key !== "model" };
  render();
}

function say(text, kind) { $("msg").textContent = text; $("msg").className = kind || ""; }
function changed() { dirty = true; say("Not saved yet"); render(); }
function replace(id, m) {
  const keep = catalogue[tab].models[id]?.preferred;
  catalogue[tab].models[id] = keep ? { ...m, preferred: true } : { ...m };
}

function remove(id) {
  (deleted[tab] ??= {})[id] = catalogue[tab].models[id];
  delete catalogue[tab].models[id];
  changed();
}
function restore(id) {
  const m = { ...deleted[tab][id] };
  if (Object.values(catalogue[tab].models).some((other) => other.preferred)) delete m.preferred;
  catalogue[tab].models[id] = m;
  changed();
}

function row(id, m, kind) {
  const mine = kind === "mine";
  const theirs = source[tab].models[id];
  const diff = mine && theirs ? differences(m, theirs) : [];
  const badges = [
    m.deprecated ? tag("deprecated", "warn") : theirs?.deprecated ? tag("deprecated on models.dev", "warn") : null,
    theirs ? null : tag("not on models.dev", "warn"),
    diff.length ? tag("differs: " + diff.join(", ")) : null,
  ];
  const radio = el("input", {
    type: "radio", name: "preferred", checked: !!m.preferred, disabled: !!m.deprecated,
    onchange: () => { for (const other of Object.values(catalogue[tab].models)) delete other.preferred; m.preferred = true; changed(); },
  });
  const actions = {
    new: () => [button("Add", () => { replace(id, m); changed(); }), button("Edit & add", () => open(id, m))],
    deleted: () => [button("Undo", () => restore(id))],
    mine: () => [diff.length ? button("Update", () => { replace(id, theirs); if (theirs.deprecated) delete catalogue[tab].models[id].preferred; changed(); }) : null,
                 button("Edit", () => open(id, m)),
                 button("Delete", () => remove(id))],
  }[kind]();
  return el("tr", {},
    mine ? el("td", {}, el("label", { className: "pick" }, radio)) : "",
    el("td", {}, el("span", { className: "id", textContent: id }), ...badges.filter(Boolean), el("div", { className: "sub", textContent: m.name })),
    el("td", { className: "num", textContent: tokens(m.limit.context) }),
    el("td", { className: "num", textContent: tokens(m.limit.output) }),
    el("td", { className: "num", textContent: price(m.cost?.input) }),
    el("td", { className: "num", textContent: price(m.cost?.output) }),
    el("td", { className: "num", textContent: m.released || "–" }),
    el("td", { className: "act" }, ...actions.filter(Boolean)));
}

function table(rows, kind) {
  if (!rows.length) return el("p", { className: "sub", textContent: "None." });
  const keys = Object.keys(COLUMNS).filter((k) => kind === "mine" || k !== "preferred");
  const head = keys.map((k) => {
    const on = order[kind].key === k;
    return el("th", {
      className: on ? "sort sorted" : "sort",
      textContent: COLUMNS[k][0] + (on ? (order[kind].down ? " ↓" : " ↑") : ""),
      onclick: () => sortBy(kind, k),
    });
  });
  return el("table", {}, el("tr", {}, ...head, el("th")), ...sorted(rows, kind).map(([id, m]) => row(id, m, kind)));
}

function render() {
  $("tabs").replaceChildren(...Object.entries(catalogue).map(([p, found]) =>
    el("button", { className: p === tab ? "on" : "", textContent: `${found.name} (${Object.keys(found.models).length})`, onclick: () => { tab = p; render(); } })));
  const mine = Object.entries(catalogue[tab].models);
  const gone = Object.entries(deleted[tab] || {}).filter(([id]) => !(id in catalogue[tab].models));
  const fresh = Object.entries(source[tab].models).filter(([id]) => !(id in catalogue[tab].models) && !(id in (deleted[tab] || {})));
  const differing = mine.filter(([id, m]) => source[tab].models[id] && differences(m, source[tab].models[id]).length);
  const missing = mine.filter(([id]) => !source[tab].models[id]);
  const retired = mine.filter(([id, m]) => retiring(id, m));
  const summary = `${fresh.length} new · ${mine.length} in the catalogue · ${retired.length} deprecated · ${missing.length} not on models.dev · ${differing.length} differ`;
  $("main").replaceChildren(
    el("p", { className: "sub", textContent: summary }),
    el("h2", { textContent: "New: on models.dev, not in the catalogue" }),
    table(fresh, "new"),
    el("h2", { textContent: "In the catalogue" }),
    differing.length ? button(`Update all ${differing.length} from models.dev`, () => {
      for (const [id] of differing) {
        replace(id, source[tab].models[id]);
        if (source[tab].models[id].deprecated) delete catalogue[tab].models[id].preferred;
      }
      changed();
    }) : "",
    table(mine, "mine"),
    ...(gone.length ? [el("h2", { textContent: "Deleted, not saved yet" }), table(gone, "deleted")] : []));
}

const check = (name, label) => el("label", {}, el("input", { type: "checkbox", name }), label);
$("flags").append(check("tools", "Calls tools"), check("reasoning", "Reasons"), check("deprecated", "Deprecated"));
for (const kind of KINDS) { $("in").append(check("in_" + kind, kind)); $("out").append(check("out_" + kind, kind)); }

function open(id, m) {
  const f = $("form"), e = f.elements;
  f.reset(); $("formError").textContent = "";
  editing = id && id in catalogue[tab].models ? id : null;
  $("title").textContent = `${editing ? "Edit" : "Add"} a model of ${catalogue[tab].name}`;
  if (m) {
    e.id.value = id; e.name.value = m.name ?? ""; e.released.value = m.released ?? "";
    for (const k of ["context", "output", "input"]) e[k].value = m.limit[k] ?? "";
    for (const k of ["input", "output", "cacheRead", "cacheWrite"]) e["c_" + k].value = m.cost?.[k] ?? "";
    for (const k of ["tools", "reasoning", "deprecated"]) e[k].checked = !!m[k];
    for (const k of KINDS) { e["in_" + k].checked = m.modalities.input.includes(k); e["out_" + k].checked = m.modalities.output.includes(k); }
  } else {
    e.tools.checked = e.in_text.checked = e.out_text.checked = true;
  }
  $("dialog").showModal();
}

$("form").onsubmit = (event) => {
  event.preventDefault();
  const e = $("form").elements;
  const id = e.id.value.trim();
  if (!id || !e.name.value.trim()) { $("formError").textContent = "The id and the name must not be blank."; return; }
  if (id !== editing && id in catalogue[tab].models) { $("formError").textContent = "The catalogue already has this id."; return; }
  const numbers = (keys, prefix) => Object.fromEntries(keys.filter((k) => e[prefix + k].value !== "").map((k) => [k, Number(e[prefix + k].value)]));
  const m = {
    name: e.name.value.trim(), tools: e.tools.checked, reasoning: e.reasoning.checked,
    modalities: { input: KINDS.filter((k) => e["in_" + k].checked), output: KINDS.filter((k) => e["out_" + k].checked) },
    limit: numbers(["context", "input", "output"], ""),
  };
  const cost = numbers(["input", "output", "cacheRead", "cacheWrite"], "c_");
  if (Object.keys(cost).length) m.cost = cost;
  if (e.released.value) m.released = e.released.value;
  if (e.deprecated.checked) m.deprecated = true;
  const preferred = editing && catalogue[tab].models[editing].preferred && !m.deprecated;
  if (editing) delete catalogue[tab].models[editing];
  catalogue[tab].models[id] = preferred ? { ...m, preferred: true } : m;
  $("dialog").close();
  changed();
};

$("cancel").onclick = () => $("dialog").close();
$("add").onclick = () => open("", null);
$("save").onclick = async () => {
  const answer = await fetch("/save", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(catalogue) })
    .then(async (r) => (r.ok ? null : await r.text()), (e) => String(e));
  if (answer) { say(answer, "bad"); return; }
  dirty = false; deleted = {}; say("Saved to catalogue.json", "good"); render();
};
window.onbeforeunload = (e) => { if (dirty) e.preventDefault(); };

fetch("/data").then(async (r) => {
  if (!r.ok) throw new Error(await r.text());
  ({ catalogue, source } = await r.json());
  tab = Object.keys(catalogue)[0];
  render();
}).catch((e) => { $("main").textContent = e.message; });
</script></body></html>
"""


class Page(BaseHTTPRequestHandler):
    """The page, its data and Save, for this machine only."""

    source: ClassVar[
        dict
    ] = {}  # what models.dev answered, asked once when the script starts

    def answer(self, status: int, body: str, kind: str = "text/plain") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def local(self) -> str | None:
        """The address of this server, if the request was really sent to it (not to a name that
        another site has pointed at this machine)."""
        host = f"127.0.0.1:{self.server.server_port}"  # ty: ignore[unresolved-attribute]
        return host if self.headers.get("Host") == host else None

    def do_GET(self) -> None:
        if not self.local():
            self.answer(403, "Not allowed.")
        elif self.path == "/":
            self.answer(200, PAGE, "text/html")
        elif self.path == "/data":
            data = {"catalogue": current(), "source": self.source}
            self.answer(200, json.dumps(data), "application/json")
        else:
            self.answer(404, "Not found.")

    def do_POST(self) -> None:
        host = self.local()
        # only this page may save: another site cannot send this Origin
        if not host or self.headers.get("Origin") != f"http://{host}":
            self.answer(403, "Not allowed.")
            return
        if self.path != "/save":
            self.answer(404, "Not found.")
            return
        try:
            save(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.answer(422, str(exc))
            return
        print(f"Saved {OUT}")
        self.answer(200, "Saved.")

    def log_message(self, format: str, *args: object) -> None:
        pass  # the requests of one page are not worth a line each


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Edit catalogue.json on a local page.")
    parser.add_argument("--port", type=int, default=0, help="default: any free one")
    parser.add_argument(
        "--no-browser", action="store_true", help="only print the address"
    )
    args = parser.parse_args(argv)
    print(f"Pulling {SOURCE} ...")
    answer = httpx2.get(SOURCE, timeout=180, follow_redirects=True)
    answer.raise_for_status()
    Page.source = offered(answer.json())
    with ThreadingHTTPServer(("127.0.0.1", args.port), Page) as server:
        address = f"http://127.0.0.1:{server.server_address[1]}/"
        print(f"Open {address} (Ctrl+C to stop)", flush=True)
        if not args.no_browser:
            webbrowser.open(address)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()


if __name__ == "__main__":
    main()
