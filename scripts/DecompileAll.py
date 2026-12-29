#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
args = getScriptArgs()
if len(args) > 0:
    OUT = str(args[0])
BUDGET_MIN = 45.0
if len(args) > 1:
    try:
        BUDGET_MIN = float(args[1])
    except Exception:
        pass
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)

fm = currentProgram.getFunctionManager()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()
START = time.time()
DEADLINE = START + BUDGET_MIN * 60.0

entries = []
fit = fm.getFunctions(True)
while fit.hasNext():
    f = fit.next()
    try:
        if f.isExternal() or f.isThunk():
            continue
        entries.append((f.getEntryPoint().getOffset(), f))
    except Exception:
        pass
entries.sort(key=lambda x: x[0])
total = len(entries)

done = 0
skipped = 0
failed = 0
last_ep = None
t0 = time.time()
for ep, f in entries:
    if time.time() > DEADLINE:
        break
    fn = os.path.join(outdir, "%x.c" % ep)
    if os.path.exists(fn):
        skipped += 1
        continue
    last_ep = ep
    try:
        res = decomp.decompileFunction(f, 30, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else "// decompile failed"
    except Exception as e:
        code = "// exception: %s" % e
        failed += 1
    try:
        with io.open(fn, "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), ep))
            fh.write(code)
    except Exception:
        failed += 1
        continue
    done += 1
    if done % 500 == 0:
        print("PROGRESS done=%d skipped=%d elapsed=%.1fs" % (done, skipped, time.time() - t0))

progress = {
    "total": total,
    "done_this_run": done,
    "skipped_prev": skipped,
    "failed": failed,
    "last_ep": ("%x" % last_ep) if last_ep else None,
    "elapsed_sec": round(time.time() - START, 1),
    "budget_min": BUDGET_MIN,
    "finished_all": (done + skipped) >= total,
}
with io.open(os.path.join(OUT, "progress.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps(progress, ensure_ascii=False, indent=1))
print("DONE DecompileAll %s" % json.dumps(progress))
