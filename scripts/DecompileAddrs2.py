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
    "14080b044", "14080aeb4", "14080c2da", "14080c20a", "14072b274", "14072b1bf",
    "1407a36d2", "1407a35b2", "1407a82c1", "1407ae6e3", "1407a2c20",
    "1407af678", "1407b0072", "1407a305b", "1407a2c20", "1407adf7d",
    "140807270", "140807420", "1408075e2", "14080a6d9",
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

# find functions that reference the asset table VA 0x14169cc70 or CSP hash strings
try:
    targets = [0x14169cc70, 0x14169b670, 0x14169b798]
    refMgr = currentProgram.getReferenceManager()
    seen = set()
    for t in targets:
        addr = currentProgram.getAddressFactory().getDefaultAddressSpace().getAddress(t)
        rit = refMgr.getReferencesTo(addr)
        ri = 0
        while ri < len(rit):
            r = rit[ri]; ri += 1
            frm = r.getFromAddress()
            f = fm.getFunctionContaining(frm)
            if f is not None and f.getEntryPoint().getOffset() not in seen:
                seen.add(f.getEntryPoint().getOffset())
                print("ref to %x from %s @ %x" % (t, str(f.getName()), f.getEntryPoint().getOffset()))
                ep = f.getEntryPoint().getOffset()
                fn = os.path.join(outdir, "%x.txt" % ep)
                if not os.path.exists(fn):
                    res = decomp.decompileFunction(f, 120, monitor)
                    df = res.getDecompiledFunction() if res else None
                    code = str(df.getC()) if df else "// decompile failed"
                    with io.open(fn, "w", encoding="utf-8") as fh:
                        fh.write("// function: %s @ %x (asset-table ref)\n" % (str(f.getName()), ep))
                        fh.write(code)
                result.append({"addr": "%x" % t, "entry": "%x" % ep, "name": str(f.getName()), "file": "decomp/%x.txt" % ep, "reason": "asset_table_ref"})
except Exception:
    print("ERR asset refs:\n%s" % traceback.format_exc())

with io.open(os.path.join(OUT, "decompile_addrs.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result, "elapsed": time.time() - START}, ensure_ascii=False, indent=1))
print("DONE DecompileAddrs2 elapsed %.1fs" % (time.time() - START))
