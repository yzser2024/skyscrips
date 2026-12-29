#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json

from ghidra.util.task import ConsoleTaskMonitor

args = getScriptArgs()
OUT = args[0] if len(args) > 0 else "."
if not os.path.isdir(OUT):
    os.makedirs(OUT)
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)

fm = currentProgram.getFunctionManager()
af = currentProgram.getAddressFactory()
space = af.getDefaultAddressSpace()
monitor = ConsoleTaskMonitor()

# 1) full function inventory
rows = []
for f in fm.getFunctions(True):
    try:
        ep = f.getEntryPoint()
        body = f.getBody()
        size = body.getNumAddresses() if body is not None else 0
        rows.append("%x,%s,%d,%d" % (ep.getOffset(), f.getName().replace(",", "_"), size, 1 if f.isExternal() else 0))
    except Exception:
        pass
with io.open(os.path.join(OUT, "functions.csv"), "w", encoding="utf-8") as fh:
    fh.write("entry,name,size,external\n")
    fh.write("\n".join(rows))
print("functions inventory: %d" % len(rows))

# 2) call-graph closure from verification-related roots
ROOTS = [0x140812638, 0x1407adf7d, 0x1407af678, 0x1407a2c20, 0x1407af9e9,
         0x1407b0072, 0x1407838ef, 0x14080c20a, 0x14080c2da, 0x14080c3a4,
         0x14080c4fe, 0x14080c5c8, 0x14080c692, 0x14080c75c, 0x14080c826,
         0x14080c983, 0x14080cb33, 0x14080cc90, 0x14080cded, 0x14080d2ef,
         0x14080d62e, 0x14080df96, 0x14080c140, 0x14080bf14, 0x14080baa9,
         0x14080b444, 0x14080c076, 0x14080a6d9, 0x14080b1dd, 0x14080a835,
         0x14080a3b0, 0x14080aacb, 0x14080a8ff, 0x14080a087, 0x14080aeb4]
MAX_FUNCS = 500
MAX_DEPTH = 3
visited = {}
queue = []
for r in ROOTS:
    try:
        f = fm.getFunctionAt(space.getAddress(r))
        if f is not None:
            visited[f.getEntryPoint().getOffset()] = 0
            queue.append(f)
    except Exception:
        pass
while queue and len(visited) <= MAX_FUNCS:
    f = queue.pop(0)
    d = visited[f.getEntryPoint().getOffset()]
    if d >= MAX_DEPTH:
        continue
    try:
        for callee in f.getCalledFunctions(monitor):
            ep = callee.getEntryPoint().getOffset()
            if ep not in visited:
                visited[ep] = d + 1
                queue.append(callee)
    except Exception:
        pass
print("chain functions: %d" % len(visited))

from ghidra.app.decompiler import DecompInterface
decomp = DecompInterface()
decomp.openProgram(currentProgram)
chain = []
for ep in sorted(visited.keys()):
    f = fm.getFunctionAt(space.getAddress(ep))
    if f is None:
        continue
    fn = os.path.join(outdir, "%x.txt" % ep)
    if os.path.exists(fn):
        chain.append({"entry": "%x" % ep, "name": f.getName(), "depth": visited[ep], "file": "decomp/%x.txt" % ep})
        continue
    try:
        res = decomp.decompileFunction(f, 120, monitor)
        code = res.getDecompiledFunction().getC() if res and res.getDecompiledFunction() else "// decompile failed"
    except Exception as e:
        code = "// exception: %s" % e
    with io.open(fn, "w", encoding="utf-8") as fh:
        fh.write("// function: %s @ %x depth=%d\n" % (f.getName(), ep, visited[ep]))
        fh.write(code)
    chain.append({"entry": "%x" % ep, "name": f.getName(), "depth": visited[ep], "file": "decomp/%x.txt" % ep})
with io.open(os.path.join(OUT, "chain.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps(chain, ensure_ascii=False, indent=1))
print("DONE DumpVerifyChain, functions: %d" % len(chain))
