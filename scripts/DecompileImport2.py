#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, traceback
from ghidra.app.decompiler import DecompInterface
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
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()
ADDRS = ["1402915f5","140285588","1402879d9","14066f87a","1404de616","1404dd3d1"]
for a in ADDRS:
    try:
        f = fm.getFunctionContaining(space.getAddress(int(a, 16)))
        if f is None:
            print("no func " + a); continue
        ep = "%x" % f.getEntryPoint().getOffset()
        res = decomp.decompileFunction(f, 180, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else "// decompile failed"
        with io.open(os.path.join(outdir, ep + ".txt"), "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %s\n" % (str(f.getName()), ep))
            fh.write(code)
        print("OK %s" % ep)
    except Exception:
        print("ERR %s\n%s" % (a, traceback.format_exc()))
print("DONE")