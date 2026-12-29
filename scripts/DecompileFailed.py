#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor
from ghidra.app.cmd.disassemble import DisassembleCommand

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)
fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
listing = currentProgram.getListing()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()

# (outer_instruction_start, inner_overlapping_address) pairs from decompile errors
OVERLAPS = [
    (0x14029c592, 0x14029c593),
    (0x1402aa087, 0x1402aa088),
    (0x1402999f7, 0x1402999f8),
    (0x1402b030b, 0x1402b030c),
]
NOCODE = [0x14029c610]

def clear(addr):
    try:
        listing.clearCodeUnits(space.getAddress(addr), space.getAddress(addr), False)
    except Exception:
        print("clear ERR %x\n%s" % (addr, traceback.format_exc()))

for outer, inner in OVERLAPS:
    try:
        clear(inner)
        cmd = DisassembleCommand(space.getAddress(outer), None, True)
        cmd.applyTo(currentProgram, monitor)
        print("fixed overlap outer=%x inner=%x -> %s" % (outer, inner, listing.getInstructionAt(space.getAddress(outer))))
    except Exception:
        print("overlap ERR %x\n%s" % (outer, traceback.format_exc()))

for a in NOCODE:
    try:
        clear(a)
        cmd = DisassembleCommand(space.getAddress(a), None, True)
        cmd.applyTo(currentProgram, monitor)
        print("fixed nocode %x -> %s" % (a, listing.getInstructionAt(space.getAddress(a))))
    except Exception:
        print("nocode ERR %x\n%s" % (a, traceback.format_exc()))

TARGETS = ["140285588","1402879d9","1402915f5","140281e01","14029820e"]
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
        result.append({"entry": ep, "len": len(code), "err": (str(res.getErrorMessage()) if res else "nores")[:400]})
        print("OK %s len=%d" % (ep, len(code)))
    except Exception:
        print("ERR %s\n%s" % (a, traceback.format_exc()))

with io.open(os.path.join(OUT, "decompile_failed.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"results": result}, ensure_ascii=False, indent=1))
print("DONE")
