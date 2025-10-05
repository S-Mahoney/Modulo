#!/usr/bin/env python3
# Minimal local HTTP runner for the Blueprint UI
# Start:  python run_local_runner.py --port 8765

from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json, sys, argparse, tempfile, os, shutil, subprocess
from pathlib import Path
from collections import defaultdict, deque

def cors_headers(handler):
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Headers", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")

def topo_sort(nodes, edges):
    node_type = {n["id"]: n["type"] for n in nodes}
    adj, indeg = defaultdict(list), defaultdict(int)
    for e in edges:
        u = e["from"]["node"]; v = e["to"]["node"]
        if node_type.get(v) in ("func","display"):
            adj[u].append(v); indeg[v] += 1
        if u not in indeg:
            indeg[u] = indeg[u]
    q = deque([nid for nid in indeg if indeg[nid] == 0])
    order, seen = [], set()
    while q:
        u = q.popleft()
        if u in seen:
            continue
        seen.add(u); order.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    for n in node_type:
        if n not in seen:
            order.append(n)
    return order

def write_sources(tempdir: Path, sources):
    id_to_path = {}
    for s in sources:
        filename = s.get("filename") or f"{s['id']}.py"
        safe = "".join(ch for ch in filename if ch.isalnum() or ch in "._-")
        p = tempdir / safe
        p.write_text(s["text"], encoding="utf-8")
        id_to_path[s["id"]] = str(p)
    return id_to_path

# Embedded exec helper (no templating needed)
EXEC_PY_FUNC = r"""import argparse, base64, importlib.util, json, os, pickle, sys
from types import ModuleType

def load_module_from_path(path: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location("bp_mod", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load module from {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bp_mod"] = mod
    spec.loader.exec_module(mod)  # type: ignore[attr-defined]
    return mod

def decode_value(v):
    if isinstance(v, dict):
        t = v.get("type")
        if t == "pickle":
            b = base64.b64decode(v["b64"])
            return pickle.loads(b)
        if t == "json":
            return v.get("value")
    return v

def encode_result(obj):
    try:
        json.dumps(obj)
        return {"type":"json", "value": obj}
    except Exception:
        preview = None
        try:
            import numpy as np
            if isinstance(obj, np.ndarray):
                sample = obj
                max_elems = 4096
                if obj.size > max_elems:
                    sample = obj.reshape(-1)[:min(max_elems, obj.size)]
                preview = {"kind":"ndarray", "shape": list(obj.shape), "sample": sample.reshape(-1).tolist()}
        except Exception:
            pass
        try:
            import pandas as pd  # noqa
            if str(type(obj)).startswith("<class 'pandas.core.frame.DataFrame'>"):
                df = obj
                preview = {"kind":"dataframe", "head": df.head(200).to_dict(orient="records")}
        except Exception:
            pass
        try:
            b = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
            return {"type":"pickle", "b64": base64.b64encode(b).decode("ascii"), "preview": preview}
        except Exception:
            return {"type":"json", "value": repr(obj)}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--module-path", required=True)
    ap.add_argument("--func-name", required=True)
    ap.add_argument("--inputs-json", required=True)
    args = ap.parse_args()

    mod_dir = os.path.dirname(os.path.abspath(args.module_path))
    if mod_dir not in sys.path: sys.path.insert(0, mod_dir)

    with open(args.inputs_json, "r", encoding="utf-8") as f:
        raw_inputs = json.load(f)
    kwargs = {k: decode_value(v) for k,v in raw_inputs.items()}

    mod = load_module_from_path(args.module_path)
    fn = getattr(mod, args.func_name, None)
    if fn is None:
        raise AttributeError(f"Function {args.func_name} not found in module {args.module_path}")

    result = fn(**kwargs)
    encoded = encode_result(result)
    out = {"outputs": {"return": encoded}}
    print(json.dumps(out))

if __name__ == "__main__":
    main()
"""

def write_exec_helper(tempdir: Path):
    (tempdir / "exec_py_func.py").write_text(EXEC_PY_FUNC, encoding="utf-8")

def unwrap_for_child(val):
    if isinstance(val, dict) and val.get("type") == "json":
        return val.get("value")
    return val

def run_graph(manifest):
    nodes  = {n["id"]: n for n in manifest["nodes"]}
    edges  = manifest["edges"]
    venvs  = {v["id"]: v for v in manifest.get("venvs", [])}
    node_results = {}

    tmp = Path(tempfile.mkdtemp(prefix="bp_srv_"))
    try:
        id_to_srcpath = write_sources(tmp, manifest.get("sources", []))
        write_exec_helper(tmp)

        incoming = defaultdict(dict)
        for e in edges:
            incoming[e["to"]["node"]][e["to"]["port"]] = (e["from"]["node"], e["from"]["port"])

        order  = topo_sort(list(nodes.values()), edges)
        values = defaultdict(dict)

        for nid in order:
            n = nodes[nid]; ntype = n["type"]
            if ntype == "input":
                v = n.get("value", None)
                values[nid]["value"] = {"type":"json","value":v}
                node_results[nid] = {"outputs":{"value":{"type":"json","value":v}}}
                continue
            if ntype == "display":
                node_results.setdefault(nid, {"outputs":{}})
                continue
            if ntype == "func":
                if n.get("language") != "python":
                    node_results[nid] = {"outputs":{"return":{"type":"json","value":None}}}
                    continue
                venv_id = n.get("venvId")
                if not venv_id or venv_id not in venvs or not venvs[venv_id].get("pythonPath"):
                    raise RuntimeError(f"Node {nid} requires a Python venv with an interpreter path set.")
                venv_python = venvs[venv_id]["pythonPath"]
                src_path    = id_to_srcpath[n["sourceId"]]
                func_name   = n["funcName"]

                kwargs = {}
                for port in n.get("inputs", []):
                    src = incoming.get(nid, {}).get(port)
                    if not src:
                        kwargs[port] = None
                        continue
                    src_node, src_port = src
                    val = values[src_node].get(src_port) or values[src_node].get("return")
                    if val is None:
                        raise RuntimeError(f"Missing value for {src_node}:{src_port} feeding {nid}:{port}")
                    kwargs[port] = unwrap_for_child(val)

                in_file = tmp / f"in_{os.getpid()}_{func_name}.json"
                in_file.write_text(json.dumps(kwargs), encoding="utf-8")
                cmd = [venv_python, str(tmp/"exec_py_func.py"),
                       "--module-path", src_path,
                       "--func-name",   func_name,
                       "--inputs-json", str(in_file)]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0:
                    raise RuntimeError(f"Node {nid} failed:\n{proc.stderr or proc.stdout}")
                data = json.loads(proc.stdout)
                outs = data.get("outputs", {})
                values[nid].update(outs)
                node_results[nid] = {"outputs": outs}
                continue
    finally:
        try: shutil.rmtree(tmp)
        except Exception: pass

    return {"node_results": node_results}

class Handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self.send_response(204); cors_headers(self); self.end_headers()
    def do_GET(self):
        if self.path.startswith("/healthz"):
            self.send_response(200); cors_headers(self); self.send_header("Content-Type","text/plain"); self.end_headers(); self.wfile.write(b"ok"); return
        self.send_response(404); cors_headers(self); self.end_headers()
    def do_POST(self):
        if self.path.startswith("/run"):
            try:
                ln = int(self.headers.get("Content-Length","0"))
                raw = self.rfile.read(ln)
                payload = json.loads(raw.decode("utf-8"))
                manifest = payload.get("manifest") or {}
                res = run_graph(manifest)
                out = json.dumps(res).encode("utf-8")
                self.send_response(200); cors_headers(self)
                self.send_header("Content-Type","application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers(); self.wfile.write(out)
            except Exception as e:
                msg = str(e).encode("utf-8")
                self.send_response(500); cors_headers(self)
                self.send_header("Content-Type","text/plain")
                self.send_header("Content-Length", str(len(msg)))
                self.end_headers(); self.wfile.write(msg)
            return
        self.send_response(404); cors_headers(self); self.end_headers()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"[runner] listening on http://127.0.0.1:{args.port}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
