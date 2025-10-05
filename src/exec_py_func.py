# exec_py_func.py
import argparse, base64, importlib.util, io, json, os, pickle, sys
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
