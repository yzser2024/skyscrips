#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io

from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

args = getScriptArgs()
OUT = args[0] if len(args) > 0 else "."
ADDRS = args[1].split(",") if len(args) > 1 else []

if not os.path.isdir(OUT):
    os.makedirs(OUT)
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)

fm = currentProgram.getFunctionManager()
af = currentProgram.getAddressFactory()
space = af.getDefaultAddressSpace()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

for a in ADDRS:
    a = a.strip()
    if not a:
        continue
    try:
        addr = space.getAddress(int(a, 16))
        f = fm.getFunctionAt(addr)
        if f is None:
            f = fm.getFunctionContaining(addr)
        if f is None:
            print("no function at %s" % a)
            continue
        res = decomp.decompileFunction(f, 120, monitor)
        code = res.getDecompiledFunction().getC() if res and res.getDecompiledFunction() else "// decompile failed"
        fn = os.path.join(outdir, "%x.txt" % f.getEntryPoint().getOffset())
        with io.open(fn, "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (f.getName(), f.getEntryPoint().getOffset()))
            fh.write(code)
        print("decompiled %s @ %x" % (f.getName(), f.getEntryPoint().getOffset()))
    except Exception as e:
        print("error %s: %s" % (a, e))
print("DONE DecompileAddrs")
