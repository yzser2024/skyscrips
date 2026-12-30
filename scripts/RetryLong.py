#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
TIMEOUT = 900
if len(getScriptArgs()) > 1:
    try:
        TIMEOUT = int(getScriptArgs()[1])
    except Exception:
        pass

# the four functions that did NOT fail because of overlapping instructions:
# 1405ad759 (252KB, key.steamofl.com core), 1406ba7c8 (dispatcher),
# 140740e97 / 140b4ab97 (PTRSUB pcode error)
TARGETS = ["1405ad759", "1406ba7c8", "140740e97", "140b4ab97"]

outdir = os.path.join(OUT, "long_decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)
statefile = os.path.join(OUT, "long_state.json")
lmap = {}
if os.path.exists(statefile):
    try:
        lmap = json.load(io.open(statefile, "r", encoding="utf-8"))
    except Exception:
        lmap = {}

fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

for a in TARGETS:
    if a in lmap and lmap[a].get("status") == "ok":
        continue
    t0 = time.time()
    try:
        f = fm.getFunctionContaining(space.getAddress(int(a, 16)))
        if f is None:
            lmap[a] = {"status": "nofunc"}
            continue
        ep = "%x" % f.getEntryPoint().getOffset()
        res = decomp.decompileFunction(f, TIMEOUT, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else None
        err = (str(res.getErrorMessage()) if res else "nores")[:400]
        if code:
            with io.open(os.path.join(outdir, ep + ".c"), "w", encoding="utf-8") as fh:
                fh.write("// function: %s @ %s\n" % (str(f.getName()), ep))
                fh.write(code)
            lmap[a] = {"status": "ok", "len": len(code), "sec": round(time.time() - t0, 1)}
        else:
            lmap[a] = {"status": "fail", "err": err.replace("\n", " "), "sec": round(time.time() - t0, 1)}
    except Exception:
        lmap[a] = {"status": "exc", "err": traceback.format_exc()[-300:]}
    print("LONG %s -> %s sec=%.1f" % (a, lmap[a].get("status"), time.time() - t0))
    with io.open(statefile, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(lmap, ensure_ascii=False, indent=1))

ok = sum(1 for v in lmap.values() if v.get("status") == "ok")
print("DONE long ok=%d total=%d" % (ok, len(lmap)))
