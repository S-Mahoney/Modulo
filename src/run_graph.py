# run_graph.py
import argparse, json, os, shutil, subprocess, sys, tempfile
from collections import defaultdict, deque
from pathlib import Path

HERE = Path(__file__).resolve().parent

def err(msg): print(f"[runner] {msg}", file=sys.stderr)

def write_sources(tempdir: Path, sources):
    id_to_path = {}
    for s in sources:
        filename = s.get("filename") or f"{s['id']}.py"
        safe = "".join(ch for ch in filename if ch.isalnum() or ch in "._-")
        p = tempdir / safe
        p.write_text(s["text"], encoding="utf-8")
        id_to_path[s["id"]] = str(p)
    return id_to_path

def topo_sort(nodes, edges):
    node_type = {n["id"]: n["type"] for n in nodes}
    adj, indeg = defaultdict(list), defaultdict(int)
    for e in edges:
        u = e["from"]["node"]; v = e["to"]["node"]
        if node_type.get(v) in ("func","display"):
            adj[u].append(v); indeg[v]+=1
        if u not in indeg: indeg[u]=indeg[u]
    q=deque([nid for nid in indeg if indeg[nid]==0]); order=[]; seen=set()
    while q:
        u=q.popleft()
        if u in seen: continue
        seen.add(u); order.append(u)
        for v in adj[u]:
            indeg[v]-=1
            if indeg[v]==0: q.append(v)
    for n in node_type:
        if n not in seen: order.append(n)
    return order

def build_incoming(edges):
    inc=defaultdict(dict)
    for e in edges:
        inc[e["to"]["node"]][e["to"]["port"]] = (e["from"]["node"], e["from"]["port"])
    return inc

def run_func_node(venv_python, exec_script, module_path, func_name, kwargs, tempdir: Path):
    in_file = tempdir / f"in_{os.getpid()}_{func_name}.json"
    with open(in_file, "w", encoding="utf-8") as f:
        json.dump(kwargs, f)
    cmd=[venv_python, str(exec_script), "--module-path", module_path, "--func-name", func_name, "--inputs-json", str(in_file)]
    proc=subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode!=0:
        err(f"Function {func_name} failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        raise RuntimeError(f"Node execution failed for {func_name}")
    try:
        data=json.loads(proc.stdout)
    except Exception as e:
        err(f"Invalid JSON from exec_py_func.py: {e}\nRaw:\n{proc.stdout}")
        raise
    return data

def unwrap_for_child(val):
    if isinstance(val, dict) and val.get("type")=="json":
        return val.get("value")
    return val

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("manifest")
    ap.add_argument("--results", default="results.json")
    args=ap.parse_args()

    with open(args.manifest, "r", encoding="utf-8") as f:
        manifest=json.load(f)

    nodes={n["id"]: n for n in manifest["nodes"]}
    edges=manifest["edges"]
    venvs={v["id"]: v for v in manifest.get("venvs", [])}
    node_results={}
    tmp=Path(tempfile.mkdtemp(prefix="bp_run_"))
    try:
        id_to_srcpath=write_sources(tmp, manifest.get("sources", []))
        exec_script = HERE / "exec_py_func.py"
        if not exec_script.exists():
            err("exec_py_func.py not found next to run_graph.py"); sys.exit(2)
        incoming=build_incoming(edges)
        order=topo_sort(list(nodes.values()), edges)
        values=defaultdict(dict)

        for nid in order:
            n=nodes[nid]; ntype=n["type"]
            if ntype=="input":
                v=n.get("value", None)
                values[nid]["value"]={"type":"json","value":v}
                node_results[nid]={"outputs":{"value":{"type":"json","value":v}}}
                continue
            if ntype=="display":
                node_results.setdefault(nid, {"outputs":{}})
                continue
            if ntype=="func":
                if n.get("language")!="python":
                    err(f"Skipping non-Python node {nid} ({n.get('language')})")
                    node_results[nid]={"outputs":{"return":{"type":"json","value":None}}}
                    continue
                venv_id=n.get("venvId")
                if not venv_id or venv_id not in venvs or not venvs[venv_id].get("pythonPath"):
                    raise RuntimeError(f"Node {nid} requires a Python venv with an interpreter path set.")
                venv_python=venvs[venv_id]["pythonPath"]
                src_path=id_to_srcpath[n["sourceId"]]
                func_name=n["funcName"]
                kwargs={}
                for port in n.get("inputs", []):
                    src = incoming.get(nid, {}).get(port)
                    if not src: kwargs[port]=None; continue
                    src_node, src_port = src
                    val = values[src_node].get(src_port) or values[src_node].get("return")
                    if val is None: raise RuntimeError(f"Missing value for {src_node}:{src_port} feeding {nid}:{port}")
                    kwargs[port]=unwrap_for_child(val)
                result = run_func_node(venv_python, exec_script, src_path, func_name, kwargs, tmp)
                outs = result.get("outputs", {})
                values[nid].update(outs)
                node_results[nid]={"outputs":outs}
                continue
            err(f"Unknown node type: {ntype}"); node_results[nid]={"outputs":{}}

        out={"node_results": node_results}
        with open(args.results, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2)
        print(f"[runner] Wrote {args.results}")
    finally:
        try: shutil.rmtree(tmp)
        except Exception: pass

if __name__=="__main__":
    main()
