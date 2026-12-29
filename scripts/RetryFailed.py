#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
BUDGET_MIN = 40.0
if len(getScriptArgs()) > 1:
    try:
        BUDGET_MIN = float(getScriptArgs()[1])
    except Exception:
        pass
TIMEOUT = 180
if len(getScriptArgs()) > 2:
    try:
        TIMEOUT = int(getScriptArgs()[2])
    except Exception:
        pass

srcdir = os.path.join(OUT, "decomp")
outdir = os.path.join(OUT, "retry_decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)
statefile = os.path.join(OUT, "retry_state.json")
retry_map = {}
if os.path.exists(statefile):
    try:
        retry_map = json.load(io.open(statefile, "r", encoding="utf-8"))
    except Exception:
        retry_map = {}

fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()
START = time.time()
DEADLINE = START + BUDGET_MIN * 60.0

failed = []
for fn in sorted(os.listdir(srcdir)):
    if not fn.endswith(".c"):
        continue
    ep = fn[:-2]
    if ep in retry_map:
        continue
    try:
        t = io.open(os.path.join(srcdir, fn), "r", encoding="utf-8", errors="replace").read()
    except Exception:
        continue
    if "// decompile failed" in t or "// exception:" in t:
        failed.append(ep)

print("PENDING %d (already done %d)" % (len(failed), len(retry_map)))
done = 0
for ep in failed:
    if time.time() > DEADLINE:
        print("deadline reached")
        break
    addr = space.getAddress(int(ep, 16))
    f = fm.getFunctionContaining(addr)
    if f is None:
        retry_map[ep] = {"status": "nofunc"}
        continue
    entry = f.getEntryPoint().getOffset()
    t0 = time.time()
    try:
        res = decomp.decompileFunction(f, TIMEOUT, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else None
        err = (str(res.getErrorMessage()) if res else "nores")[:500]
    except Exception as e:
        code = None
        err = "EXC " + str(e)[:500]
    sec = round(time.time() - t0, 1)
    if code:
        with io.open(os.path.join(outdir, "%x.c" % entry), "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), entry))
            fh.write(code)
        retry_map[ep] = {"status": "ok", "len": len(code), "sec": sec}
    else:
        retry_map[ep] = {"status": "fail", "err": err.replace("\n", " "), "sec": sec}
    done += 1
    if done % 10 == 0:
        with io.open(statefile, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(retry_map, ensure_ascii=False, indent=0))
        print("PROGRESS done=%d elapsed=%.1fs last=%s status=%s sec=%.1f" % (done, time.time() - START, ep, retry_map[ep]["status"], sec))
    if retry_map[ep]["status"] == "fail":
        print("FAIL %s sec=%.1f err=%s" % (ep, sec, retry_map[ep]["err"][:200]))

with io.open(statefile, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(retry_map, ensure_ascii=False, indent=0))
ok = sum(1 for v in retry_map.values() if v.get("status") == "ok")
fail = sum(1 for v in retry_map.values() if v.get("status") == "fail")
print("DONE retry ok=%d fail=%d total=%d elapsed=%.1fs" % (ok, fail, len(retry_map), time.time() - START))

