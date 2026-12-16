#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback

from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
if not os.path.isdir(OUT):
    os.makedirs(OUT)
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)

ADDRS = [
    "1405c22ef", "1405c2f00", "1405c3000",
]
# Expand to all functions in the range containing the integrity strings
for a in getScriptArgs()[1:]:
    ADDRS.append(str(a))

START = time.time()
fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

result = []
for a in ADDRS:
    try:
        addr = space.getAddress(int(a, 16))
        f = fm.getFunctionContaining(addr)
        if f is None:
            print("no function for %s" % a)
            continue
        ep = f.getEntryPoint()
        fn = os.path.join(outdir, "%x.txt" % ep.getOffset())
        res = decomp.decompileFunction(f, 120, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else "// decompile failed"
        with io.open(fn, "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), ep.getOffset()))
            fh.write(code)
        result.append({"addr": a, "entry": "%x" % ep.getOffset(), "name": str(f.getName()), "file": "decomp/%x.txt" % ep.getOffset()})
        print("decompiled %s @ %x" % (str(f.getName()), ep.getOffset()))
    except Exception:
        print("ERR %s:\n%s" % (a, traceback.format_exc()))

# Also: dump all functions whose body overlaps the address ranges of the integrity check code
# (1405c2000..1405c4000) so we can see the whole integrity module.
try:
    fit = fm.getFunctions(True)
    extra = []
    while fit.hasNext():
        f = fit.next()
        ep = f.getEntryPoint().getOffset()
        if 0x1405c0000 <= ep < 0x1405c5000:
            extra.append((ep, f))
            if not os.path.exists(os.path.join(outdir, "%x.txt" % ep)):
                res = decomp.decompileFunction(f, 120, monitor)
                df = res.getDecompiledFunction() if res else None
                code = str(df.getC()) if df else "// decompile failed"
                with io.open(os.path.join(outdir, "%x.txt" % ep), "w", encoding="utf-8") as fh:
                    fh.write("// function: %s @ %x\n" % (str(f.getName()), ep))
                    fh.write(code)
    print("extra module functions: %d" % len(extra))
    result.append({"module_functions": ["%x" % ep for ep, f in extra]})
except Exception:
    print("ERR module scan:\n%s" % traceback.format_exc())

with io.open(os.path.join(OUT, "decompile_addrs.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result, "elapsed": time.time() - START}, ensure_ascii=False, indent=1))
print("DONE DecompileAddrs2 elapsed %.1fs" % (time.time() - START))
