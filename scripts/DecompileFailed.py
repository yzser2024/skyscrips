#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor
from ghidra.app.cmd.disassemble import DisassembleCommand
from ghidra.app.cmd.function import CreateFunctionCmd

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

TARGETS = ["140285588","1402879d9","1402915f5","140281e01","14029820e"]
BAD = [0x14029c5a3,0x14029c610,0x1402aa0a9,0x1402a7e50,0x140298059,0x1402af879]

for bad in BAD:
    try:
        a = space.getAddress(bad)
        if fm.getFunctionContaining(a) is None:
            cmd = DisassembleCommand(a, None, True)
            cmd.applyTo(currentProgram, monitor)
            f = fm.getFunctionContaining(a)
            if f is None:
                CreateFunctionCmd(a).applyTo(currentProgram, monitor)
            print("prepared %x -> %s" % (bad, str(fm.getFunctionContaining(a))))
    except Exception:
        print("prepare ERR %x\n%s" % (bad, traceback.format_exc()))

result = []
for a in TARGETS:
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
        result.append({"entry": ep, "len": len(code), "err": str(res.getErrorMessage()) if res else "nores"})
        print("OK %s len=%d err=%s" % (ep, len(code), (str(res.getErrorMessage()) if res else "nores")[:120]))
    except Exception:
        print("ERR %s\n%s" % (a, traceback.format_exc()))

with io.open(os.path.join(OUT, "decompile_failed.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result}, ensure_ascii=False, indent=1))
print("DONE")
