#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, re, traceback
from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor
from ghidra.app.cmd.disassemble import DisassembleCommand

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = str(getScriptArgs()[0])
BUDGET_MIN = 40.0
if len(getScriptArgs()) > 1:
    try:
        BUDGET_MIN = float(getScriptArgs()[1])
    except Exception:
        pass
TIMEOUT = 60
if len(getScriptArgs()) > 2:
    try:
        TIMEOUT = int(getScriptArgs()[2])
    except Exception:
        pass

outdir = os.path.join(OUT, "repair_decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)
statefile = os.path.join(OUT, "repair_state.json")
rmap = {}
if os.path.exists(statefile):
    try:
        rmap = json.load(io.open(statefile, "r", encoding="utf-8"))
    except Exception:
        rmap = {}

fm = currentProgram.getFunctionManager()
space = currentProgram.getAddressFactory().getDefaultAddressSpace()
listing = currentProgram.getListing()
decomp = DecompInterface()
decomp.openProgram(currentProgram)
monitor = ConsoleTaskMonitor()
START = time.time()
DEADLINE = START + BUDGET_MIN * 60.0

ADDR_RE = re.compile(r"0x000140[0-9a-fA-F]+|r0x000140[0-9a-fA-F]+")

pending = []# candidate list: every function whose out/decomp/<ep>.c still says decompile failed
srcdir = os.path.join(OUT, "decomp")
for fn in sorted(os.listdir(srcdir)):
    if not fn.endswith(".c"):
        continue
    ep = fn[:-2]
    if ep in rmap:
        continue
    try:
        t = io.open(os.path.join(srcdir, fn), "r", encoding="utf-8", errors="replace").read()
    except Exception:
        continue
    if "// decompile failed" in t or "// exception:" in t:
        pending.append(ep)

print("PENDING %d (done %d)" % (len(pending), len(rmap)))
done = 0
for ep in pending:
    if time.time() > DEADLINE:
        print("deadline reached")
        break
    addr = space.getAddress(int(ep, 16))
    f = fm.getFunctionContaining(addr)
    if f is None:
        rmap[ep] = {"status": "nofunc"}
        continue
    entry = f.getEntryPoint()
    body = f.getBody()
    t0 = time.time()
    try:
        if body is not None and not body.isEmpty():
            listing.clearCodeUnits(body.getMinAddress(), body.getMaxAddress(), False)
        DisassembleCommand(entry, None, True).applyTo(currentProgram, monitor)
    except Exception as e:
        print("clear/disasm ERR %s %s" % (ep, e))
    try:
        res = decomp.decompileFunction(f, TIMEOUT, monitor)
        df = res.getDecompiledFunction() if res else None
        code = str(df.getC()) if df else None
        err = (str(res.getErrorMessage()) if res else "nores")[:400]
    except Exception as e:
        code = None
        err = "EXC " + str(e)[:400]
    sec = round(time.time() - t0, 1)
    if code:
        with io.open(os.path.join(outdir, "%x.c" % entry.getOffset()), "w", encoding="utf-8") as fh:
            fh.write("// function: %s @ %x\n" % (str(f.getName()), entry.getOffset()))
            fh.write(code)
        rmap[ep] = {"status": "ok", "len": len(code), "sec": sec}
    else:
        rmap[ep] = {"status": "fail", "err": err.replace("\n", " "), "sec": sec}
    done += 1
    if done % 10 == 0:
        with io.open(statefile, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(rmap, ensure_ascii=False, indent=0))
        print("PROGRESS done=%d elapsed=%.1fs last=%s status=%s" % (done, time.time() - START, ep, rmap[ep]["status"]))

with io.open(statefile, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(rmap, ensure_ascii=False, indent=0))
ok = sum(1 for v in rmap.values() if v.get("status") == "ok")
fail = sum(1 for v in rmap.values() if v.get("status") == "fail")
print("DONE repair ok=%d fail=%d total=%d elapsed=%.1fs" % (ok, fail, len(rmap), time.time() - START))
