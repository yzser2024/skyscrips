#@category KS
#@runtime PyGhidra
from __future__ import unicode_literals
import os, io, json, time, traceback

from ghidra.app.decompiler import DecompInterface
from ghidra.util.task import ConsoleTaskMonitor


def run():
    OUT = "."
    if len(getScriptArgs()) > 0:
        OUT = str(getScriptArgs()[0])
    if not os.path.isdir(OUT):
        os.makedirs(OUT)
    outdir = os.path.join(OUT, "decomp")
    if not os.path.isdir(outdir):
        os.makedirs(outdir)

    def mark(name, text):
        try:
            with io.open(os.path.join(OUT, name), "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception:
            pass

    mark("script_started.txt", time.strftime("%Y-%m-%d %H:%M:%S"))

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

    START = time.time()
    DEADLINE = START + 5400  # 90 minutes

    def time_left():
        return time.time() < DEADLINE

    mem = currentProgram.getMemory()
    monitor = ConsoleTaskMonitor()
    refMgr = currentProgram.getReferenceManager()
    addrFactory = currentProgram.getAddressFactory()
    defaultSpace = addrFactory.getDefaultAddressSpace()
    fm = currentProgram.getFunctionManager()

    # ---------- 1) keyword hits ----------
    hits = {}
    try:
        for kw in KEYWORDS:
            pat = kw.encode("utf-8")
            found = []
            for block in mem.getBlocks():
                try:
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
                except Exception as e:
                    print("block error %s: %s" % (kw, e))
            hits[kw] = found
            print("KW %s -> %d hits" % (kw, len(found)))
    except Exception:
        mark("script_error_hits.txt", traceback.format_exc())
        print("HITS_EXCEPTION:\n" + traceback.format_exc())

    mark("keyword_hits.json", json.dumps({k: ["%x" % x for x in v] for k, v in hits.items()}, indent=1))

    # ---------- 2) references near each hit ----------
    matches = {}
    try:
        for kw in KEYWORDS:
            kwlen = len(kw.encode("utf-8"))
            cand = []
            for hit in hits.get(kw, []):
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
    except Exception:
        mark("script_error_refs.txt", traceback.format_exc())
        print("REFS_EXCEPTION:\n" + traceback.format_exc())

    # ---------- 3) decompile keyword-related functions ----------
    decomp = DecompInterface()
    decomp.openProgram(currentProgram)
    summary = []
    try:
        funcs = {}
        for kw in KEYWORDS:
            for (hit, to, frm) in matches.get(kw, []):
                addr = defaultSpace.getAddress(frm)
                f = fm.getFunctionContaining(addr)
                if f is not None:
                    funcs.setdefault(f.getEntryPoint().getOffset(), (f, []))[1].append((kw, hit, to, frm))
        for entry, (f, why) in funcs.items():
            if not time_left():
                print("deadline reached in keyword decompile")
                break
            try:
                res = decomp.decompileFunction(f, 60, monitor)
                df = res.getDecompiledFunction() if res else None
                code = str(df.getC()) if df else "// decompile failed"
            except Exception as e:
                code = "// exception: %s" % e
            fn = os.path.join(outdir, "%x.txt" % entry)
            with io.open(fn, "w", encoding="utf-8") as fh:
                fh.write("// function: %s @ %x\n" % (str(f.getName()), entry))
                for (kw, hit, to, frm) in why:
                    fh.write("// kw=%s hit=%x ref_to=%x from=%x\n" % (kw, hit, to, frm))
                fh.write(code)
            summary.append({"entry": "%x" % entry, "name": str(f.getName()),
                            "why": [{"kw": k, "hit": "%x" % h, "to": "%x" % t, "from": "%x" % fr} for (k, h, t, fr) in why]})
            print("decompiled %s @ %x (%d reasons)" % (str(f.getName()), entry, len(why)))
    except Exception:
        mark("script_error_decomp.txt", traceback.format_exc())
        print("DECOMP_EXCEPTION:\n" + traceback.format_exc())

    mark("verify_funcs.json", json.dumps({"keywords": {k: ["%x" % x for x in v] for k, v in hits.items()},
                                          "matches": {k: [["%x" % a, "%x" % b, "%x" % c] for (a, b, c) in v] for k, v in matches.items()},
                                          "functions": summary}, ensure_ascii=False, indent=1))
    print("DONE, keyword functions decompiled: %d" % len(summary))

    # ---------- 4) full function inventory ----------
    rows = []
    try:
        fit = fm.getFunctions(True)
        while fit.hasNext():
            f = fit.next()
            try:
                ep = f.getEntryPoint()
                body = f.getBody()
                size = body.getNumAddresses() if body is not None else 0
                rows.append("%x,%s,%d,%d" % (ep.getOffset(), str(f.getName()).replace(",", "_"), size, 1 if f.isExternal() else 0))
            except Exception:
                pass
    except Exception:
        mark("script_error_inventory.txt", traceback.format_exc())
        print("INVENTORY_EXCEPTION:\n" + traceback.format_exc())
    with io.open(os.path.join(OUT, "functions.csv"), "w", encoding="utf-8") as fh:
        fh.write("entry,name,size,external\n")
        fh.write("\n".join(rows))
    print("functions inventory: %d" % len(rows))

    # ---------- 5) call-graph closure from verification roots ----------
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
    chain = []
    try:
        for r in ROOTS:
            try:
                f = fm.getFunctionAt(defaultSpace.getAddress(r))
                if f is not None:
                    ep = f.getEntryPoint().getOffset()
                    visited[ep] = 0
                    queue.append((ep, f))
            except Exception:
                pass
        while queue and len(visited) < MAX_FUNCS:
            ep0, f = queue.pop(0)
            d = visited[ep0]
            if d >= MAX_DEPTH:
                continue
            try:
                cit = f.getCalledFunctions(monitor).iterator()
                while cit.hasNext():
                    callee = cit.next()
                    ep = callee.getEntryPoint().getOffset()
                    if ep not in visited:
                        visited[ep] = d + 1
                        queue.append((ep, callee))
            except Exception:
                pass
        print("chain functions: %d" % len(visited))

        for ep in sorted(visited.keys()):
            if not time_left():
                print("deadline reached in chain decompile")
                break
            f = fm.getFunctionAt(defaultSpace.getAddress(ep))
            if f is None:
                continue
            fn = os.path.join(outdir, "%x.txt" % ep)
            if not os.path.exists(fn):
                try:
                    res = decomp.decompileFunction(f, 60, monitor)
                    df = res.getDecompiledFunction() if res else None
                    code = str(df.getC()) if df else "// decompile failed"
                except Exception as e:
                    code = "// exception: %s" % e
                with io.open(fn, "w", encoding="utf-8") as fh:
                    fh.write("// function: %s @ %x depth=%d\n" % (str(f.getName()), ep, visited[ep]))
                    fh.write(code)
            chain.append({"entry": "%x" % ep, "name": str(f.getName()), "depth": visited[ep], "file": "decomp/%x.txt" % ep})
    except Exception:
        mark("script_error_chain.txt", traceback.format_exc())
        print("CHAIN_EXCEPTION:\n" + traceback.format_exc())

    with io.open(os.path.join(OUT, "chain.json"), "w", encoding="utf-8") as fh:
        fh.write(json.dumps(chain, ensure_ascii=False, indent=1))
    mark("script_done.txt", "done elapsed=%.1fs chain=%d\n" % (time.time() - START, len(chain)))
    print("DONE AnalyzeAll, chain functions: %d, elapsed: %.1fs" % (len(chain), time.time() - START))


try:
    run()
except Exception:
    tb = traceback.format_exc()
    print("SCRIPT_EXCEPTION:\n" + tb)
    try:
        OUT = "."
        if len(getScriptArgs()) > 0:
            OUT = str(getScriptArgs()[0])
        if not os.path.isdir(OUT):
            os.makedirs(OUT)
        with io.open(os.path.join(OUT, "script_error.txt"), "w", encoding="utf-8") as fh:
            fh.write(tb)
    except Exception:
        pass
