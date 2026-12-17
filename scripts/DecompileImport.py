#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback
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

ADDRS = [
    "1404dd3d1", "1404de616", "14079d7d6", "14079d8c8", "14079e410",
    "14027bb4a", "1402b3768", "1402f7736", "1407ada2f", "1407a36d2",
    "1407a2eeb", "14080c2da", "14080c20a", "14080aeb4", "14072b274",
    "14072b1bf", "14080a6d9", "14080a3b0", "14080a087", "14080a835",
    "14080a8ff", "14080aacb", "14080b1dd", "14080b444", "14080baa9",
    "14080bf14", "14080c076", "14080c140", "14080c3a4", "14080c4fe",
    "14080c5c8", "14080c692", "14080c75c", "14080c826", "14080c983",
    "14080cb33", "14080cc90", "14080cded", "14080d2ef", "14080d62e",
    "14080df96",
]
result = []
seen = set()
for a in ADDRS:
    try:
        addr = space.getAddress(int(a, 16))
        f = fm.getFunctionContaining(addr)
        if f is None:
            print("no function for %s" % a)
            continue
        ep = f.getEntryPoint()
        key = "%x" % ep.getOffset()
        if key in seen:
            continue
        seen.add(key)
        fn = os.path.join(outdir, "%s.txt" % key)
        res = decomp.decompileFunction(f, 120, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else "// decompile failed"
        with io.open(fn, "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), ep.getOffset()))
            fh.write(code)
        result.append({"addr": a, "entry": key, "name": str(f.getName()), "file": "decomp/%s.txt" % key})
        print("decompiled %s @ %s" % (str(f.getName()), key))
    except Exception:
        print("ERR %s:\n%s" % (a, traceback.format_exc()))

with io.open(os.path.join(OUT, "decompile_import.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result}, ensure_ascii=False, indent=1))
print("DONE DecompileImport %d" % len(result))
