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

# String VAs to find references to (ticket error messages and error codes)
TARGETS = [
    0x1412497C1, 0x1412502A9, 0x14125FADC, 0x14169D890, 0x141743F5B, 0x1417B1B02,
    0x14169FBF8, 0x14169FC0D, 0x14169FC1B, 0x14169FC27,
    0x1417B03B4, 0x1417B1BF0,
]

START = time.time()
fm = currentProgram.getFunctionManager()
mem = currentProgram.getMemory()
refMgr = currentProgram.getReferenceManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

funcs = {}
detail = []

def add_func(f, why):
    if f is None:
        return
    ep = f.getEntryPoint().getOffset()
    if ep not in funcs:
        funcs[ep] = (f, [])
    funcs[ep][1].append(why)

# 1) direct references to string bytes
for t in TARGETS:
    for delta in range(0, 96):
        addr = space.getAddress(t + delta)
        try:
            rarr = refMgr.getReferencesTo(addr)
            ri = 0
            while ri < len(rarr):
                r = rarr[ri]; ri += 1
                frm = r.getFromAddress()
                f = fm.getFunctionContaining(frm)
                if f is not None:
                    add_func(f, "str %x from %x" % (t, frm.getOffset()))
                    detail.append({"target": "%x" % t, "from": "%x" % frm.getOffset(), "entry": "%x" % f.getEntryPoint().getOffset()})
        except Exception:
            pass

# 2) pointer tables in .rdata referencing the string VAs, then code refs to those table slots
try:
    data = currentProgram.getMemory()
    for t in TARGETS:
        pat = t.to_bytes(8, 'little')
        # search all initialized memory for the 8-byte pointer
        for block in mem.getBlocks():
            if not block.isInitialized():
                continue
            if block.getName() not in (".rdata", ".data", "_RDATA", ".text"):
                continue
            start = block.getStart()
            end = block.getEnd()
            cur = start
            while cur is not None and cur.compareTo(end) < 0:
                try:
                    a = mem.findBytes(cur, pat, None, True, monitor)
                except Exception:
                    break
                if a is None or a.compareTo(end) >= 0:
                    break
                # find refs to this slot
                rarr = refMgr.getReferencesTo(a)
                ri = 0
                while ri < len(rarr):
                    r = rarr[ri]; ri += 1
                    frm = r.getFromAddress()
                    f = fm.getFunctionContaining(frm)
                    if f is not None:
                        add_func(f, "ptr-slot %x (str %x) from %x" % (a.getOffset(), t, frm.getOffset()))
                        detail.append({"target": "%x" % t, "slot": "%x" % a.getOffset(), "from": "%x" % frm.getOffset(), "entry": "%x" % f.getEntryPoint().getOffset()})
                cur = a.add(1)
except Exception:
    print("ERR pointer scan:\n" + traceback.format_exc())

print("functions found: %d" % len(funcs))

result = []
for ep, (f, why) in funcs.items():
    fn = os.path.join(outdir, "%x.txt" % ep)
    if not os.path.exists(fn):
        try:
            res = decomp.decompileFunction(f, 120, monitor)
            df = res.getDecompiledFunction() if res else None
            code = str(df.getC()) if df else "// decompile failed"
        except Exception as e:
            code = "// exception: %s" % e
        with io.open(fn, "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), ep))
            fh.write("// refs: %s\n" % "; ".join(why))
            fh.write(code)
    result.append({"entry": "%x" % ep, "name": str(f.getName()), "why": why, "file": "decomp/%x.txt" % ep})
    print("decompiled %s @ %x (%d refs)" % (str(f.getName()), ep, len(why)))

with io.open(os.path.join(OUT, "find_refs.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"functions": result, "detail": detail, "elapsed": time.time() - START}, ensure_ascii=False, indent=1))
print("DONE FindRefsToStrings, funcs: %d, elapsed %.1fs" % (len(result), time.time() - START))
