#@category KS
#@runtime Jython
from __future__ import unicode_literals
import os, io, json
from jarray import array

from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor

OUT = "."
if len(getScriptArgs()) > 0:
    OUT = getScriptArgs()[0]
if not os.path.isdir(OUT):
    os.makedirs(OUT)

KEYWORDS = [
    "check_cached_verification",
    "fetch_verification_config",
    "submit_sponsor_code",
    "clear_verification_ticket",
    "save_verification_ticket",
    "normalize_verification_code",
    "ack_first_run",
    "upload_steam_data_after_gate",
    "verification.cache",
    "verification_ticket",
    "device_secret",
    "shiki.kodo",
    "key.steamofl.com",
    "check_kernel_update",
    "check_update",
    "list_kernels",
    "switch_kernel",
    "prepare_gbe",
    "generate_gbe",
    "install_online_fix_patch",
    "shiki_bundle",
    "refresh_shiki_bundle",
    "verify_update_package",
    "download_update_package",
]

mem = currentProgram.getMemory()
monitor = ConsoleTaskMonitor()
refMgr = currentProgram.getReferenceManager()
addrFactory = currentProgram.getAddressFactory()
defaultSpace = addrFactory.getDefaultAddressSpace()

hits = {}
for kw in KEYWORDS:
    b = kw.encode("utf-8")
    pat = array('b', b)
    found = []
    for block in mem.getBlocks():
        if not block.isInitialized():
            continue
        start = block.getStart()
        end = block.getEnd()
        cur = start
        while cur is not None and cur.compareTo(end) <= 0:
            try:
                a = mem.findBytes(cur, pat, None, True, monitor)
            except Exception as e:
                print("findBytes error %s: %s" % (kw, e))
                break
            if a is None or a.compareTo(end) > 0:
                break
            found.append(a.getOffset())
            cur = a.add(1)
            if len(found) > 80:
                break
    hits[kw] = found
    print("KW %s -> %d hits" % (kw, len(found)))

matches = {}
for kw in KEYWORDS:
    kwlen = len(kw.encode("utf-8"))
    cand = []
    for hit in hits[kw]:
        seen = set()
        for off in range(hit - 160, hit + kwlen + 17):
            addr = defaultSpace.getAddress(off)
            try:
                for r in refMgr.getReferencesTo(addr):
                    frm = r.getFromAddress()
                    if frm is None:
                        continue
                    key = (frm.getOffset(), off)
                    if key in seen:
                        continue
                    seen.add(key)
                    cand.append((hit, off, frm.getOffset()))
            except Exception:
                pass
    matches[kw] = cand
    print("KW %s -> %d refs" % (kw, len(cand)))

decomp = DecompInterface()
decomp.openProgram(currentProgram)
fm = currentProgram.getFunctionManager()
funcs = {}
for kw in KEYWORDS:
    for (hit, to, frm) in matches[kw]:
        addr = defaultSpace.getAddress(frm)
        f = fm.getFunctionContaining(addr)
        if f is not None:
            funcs.setdefault(f.getEntryPoint().getOffset(), (f, []))[1].append((kw, hit, to, frm))

outdir = os.path.join(OUT, "decomp")
if not os.path.isdir(outdir):
    os.makedirs(outdir)

summary = []
for entry, (f, why) in funcs.items():
    try:
        res = decomp.decompileFunction(f, 90, monitor)
        code = res.getDecompiledFunction().getC() if res and res.getDecompiledFunction() else "// decompile failed"
    except Exception as e:
        code = "// exception: %s" % e
    fn = os.path.join(outdir, "%x.txt" % entry)
    with io.open(fn, "w", encoding="utf-8") as fh:
        fh.write("// function: %s @ %x\n" % (f.getName(), entry))
        for (kw, hit, to, frm) in why:
            fh.write("// kw=%s hit=%x ref_to=%x from=%x\n" % (kw, hit, to, frm))
        fh.write(code)
    summary.append({"entry": "%x" % entry, "name": f.getName(),
                    "why": [{"kw": k, "hit": "%x" % h, "to": "%x" % t, "from": "%x" % fr} for (k, h, t, fr) in why]})
    print("decompiled %s @ %x (%d reasons)" % (f.getName(), entry, len(why)))

with io.open(os.path.join(OUT, "verify_funcs.json"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"keywords": {k: ["%x" % x for x in v] for k, v in hits.items()},
                         "matches": {k: [["%x" % a, "%x" % b, "%x" % c] for (a, b, c) in v] for k, v in matches.items()},
                         "functions": summary}, ensure_ascii=False, indent=1))
print("DONE, functions decompiled: %d" % len(summary))
