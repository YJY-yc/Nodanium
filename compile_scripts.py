import argparse
import glob
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(ROOT, "scripts")
OUT = os.path.join(ROOT, "NodaniumLauncher.dist", "scripts")


def ext_suffix():
    import importlib.machinery
    try:
        return importlib.machinery.EXTENSION_SUFFIXES[0]
    except Exception:
        return ".so"


def compile_one(py_path: str, out_dir: str) -> str:
    name = os.path.splitext(os.path.basename(py_path))[0]
    work = os.path.join(out_dir, ".build_" + name)
    os.makedirs(work, exist_ok=True)
    cmd = [sys.executable, "-m", "nuitka", "--mode=module", "--output-dir=" + work,
           "--remove-output", "--no-progress", "--quiet", py_path]
    env = dict(os.environ, CCACHE_DISABLE="1")
    proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, timeout=900)
    built = glob.glob(os.path.join(work, name + "*.so")) + glob.glob(os.path.join(work, name + "*.pyd"))
    if proc.returncode != 0 or not built:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError(f"{name}: {(proc.stdout or '').strip()[-400:]}")
    dest = os.path.join(out_dir, os.path.basename(built[0]))
    shutil.move(built[0], dest)
    shutil.rmtree(work, ignore_errors=True)
    return dest


def main() -> int:
    ap = argparse.ArgumentParser(description="将 scripts/*.py 编译为 .so/.pyd 到 dist/scripts")
    ap.add_argument("--scripts-dir", default=SCRIPTS)
    ap.add_argument("--out-dir", default=OUT)
    ap.add_argument("--only", default="")
    args = ap.parse_args()
    src = args.scripts_dir
    out = args.out_dir
    os.makedirs(out, exist_ok=True)
    names = sorted(fn for fn in os.listdir(src) if fn.endswith(".py") and not fn.startswith("_"))
    if args.only:
        want = {x.strip() for x in args.only.split(",") if x.strip()}
        names = [fn for fn in names if fn[:-3] in want]
    if not names:
        print("没有可编译的脚本")
        return 0
    failed = 0
    for fn in names:
        py = os.path.join(src, fn)
        try:
            dest = compile_one(py, out)
            print(f"[OK] {fn} -> {os.path.basename(dest)}")
            if os.path.isfile(py):
                shutil.copy2(py, os.path.join(out, fn))
        except Exception as e:
            failed += 1
            print(f"[FAIL] {fn}: {e}")
    print(f"完成: 编译 {len(names) - failed}/{len(names)}，失败 {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
