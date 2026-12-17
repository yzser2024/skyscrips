#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, traceback
from ghidra.app.decompiler import DecompInterface, DecompileOptions
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)
fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
decomp = DecompInterface()
opts = DecompileOptions()
opts.setTimeout(600)
try:
    opts.setEliminateUnreachable(False)
except Exception:
    pass
decomp.setOptions(opts)
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

ADDRS = ["140285588","1402879d9","1402915f5","140281e01","14029820e"]
result = []
for a in ADDRS:
    try:
        f = fm.getFunctionContaining(space.getAddress(int(a, 16)))
        if f is None:
            print("no func " + a); continue
        ep = "%x" % f.getEntryPoint().getOffset()
        res = decomp.decompileFunction(f, 600, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else "// decompile failed"
        with io.open(os.path.join(outdir, ep + ".txt"), "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %s\n" % (str(f.getName()), ep))
            fh.write(code)
        result.append({"entry": ep, "len": len(code)})
        print("OK %s len=%d" % (ep, len(code)))
    except Exception:
        print("ERR %s\n%s" % (a, traceback.format_exc()))

with io.open(os.path.join(OUT, "decompile_failed.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result}, ensure_ascii=False, indent=1))
print("DONE")
