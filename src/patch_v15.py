#!/usr/bin/env python3
"""patch_v15.py <in> <out> [--dry-run]

v15 = "start Unity without UIScene" (Phigros 4.2.0 and later).

Why: from 4.2.0 the app declares UIApplicationSceneManifest with a
PhigrosSceneDelegate, and -[UnityAppController application:
didFinishLaunchingWithOptions:] no longer initialises Unity.  Everything
(window, Unity view, createUI, startUnity:) moved into
-[UnityAppController phigrosInitUnityWithScene:], which only the iOS 13
scene callbacks call.  iOS 12 has no scenes, so nothing ever calls it: the app
launches into a black screen with no Unity graphics initialisation at all.

The scene argument is used for exactly two things there: a nil check and
-[UIWindow initWithWindowScene:], which the converter's window shim already
turns into the pre-13 -initWithFrame:[UIScreen mainScreen].bounds.  The
method also guards itself with a one-shot flag.

Patch (only when the image has -phigrosInitUnityWithScene:):
  * entry of didFinishLaunching: `stp x22,x21,[sp,#-0x30]!` -> `b cave_a`;
    cave_a repeats that store, keeps self in x22 (callee-saved, saved by
    that very instruction and otherwise unused in the method) and jumps back.
  * the method's `mov w0,#1` before its epilogue -> `bl cave_b`;
    cave_b calls [self phigrosInitUnityWithScene:self] through the image's
    own objc_msgSend$phigrosInitUnityWithScene: stub and returns YES.
port_to_ios12.py also drops UIApplicationSceneManifest from Info.plist so
iOS 13+ takes the same app-delegate path instead of waiting for a scene.
"""
import struct
import sys

import chained2dyld as C
from clsprobe import Img
from imp_rev import collect
from patch_v14 import find_zero_run

OWNER = "UnityAppController"
LAUNCH_SEL = "application:didFinishLaunchingWithOptions:"
INIT_SEL = "phigrosInitUnityWithScene:"

STP_X22_X21_PRE = 0xA9BD57F6     # stp x22, x21, [sp, #-0x30]!
MOV_W0_1 = 0x52800020            # mov w0, #1
LDP_FP_LR_20 = 0xA9427BFD        # ldp x29, x30, [sp, #0x20]
RET = 0xD65F03C0
STP_FP_LR_PRE16 = 0xA9BF7BFD     # stp x29, x30, [sp, #-0x10]!
LDP_FP_LR_POST16 = 0xA8C17BFD    # ldp x29, x30, [sp], #0x10
MOV_FP_SP = 0x910003FD           # mov x29, sp
MOV_X22_X0 = 0xAA0003F6          # mov x22, x0
MOV_X0_X22 = 0xAA1603E0          # mov x0, x22
MOV_X2_X22 = 0xAA1603E2          # mov x2, x22


def b(pc, target, link=False):
    d = target - pc
    assert d % 4 == 0 and -(1 << 27) <= d < (1 << 27), "branch out of range"
    return (0x94000000 if link else 0x14000000) | ((d >> 2) & 0x3FFFFFF)


def uses_x22(w):
    """Conservative: any 5-bit register field equal to 22 counts as a use."""
    return any((w >> s) & 31 == 22 for s in (0, 5, 10, 16))


def find_method(path, owner, sel):
    hits = [imp for imp, kind, o, s, _t, _eo in collect(Img(path))
            if kind == "class" and o == owner and s == sel]
    return hits[0] if len(hits) == 1 else None


def find_selector_stub(m, buf, sel):
    secs = {s["name"]: s for s in m.sections}
    names = set()
    mn = secs["__objc_methname"]
    data = buf[m.foff(mn["addr"]):m.foff(mn["addr"]) + mn["size"]]
    i = data.find(sel.encode() + b"\0")
    while i >= 0:
        if i == 0 or data[i - 1] == 0:
            names.add(mn["addr"] + i)
        i = data.find(sel.encode() + b"\0", i + 1)
    sr = secs["__objc_selrefs"]
    refs = {sr["addr"] + o for o in range(0, sr["size"], 8)
            if struct.unpack_from("<Q", buf, m.foff(sr["addr"]) + o)[0] in names}
    st = secs.get("__objc_stubs")
    found = []
    if st:
        fo = m.foff(st["addr"])
        for o in range(0, st["size"] - 0x14, 4):
            w0, w1 = struct.unpack_from("<II", buf, fo + o)
            pc = st["addr"] + o
            if w0 & 0x9F00001F == 0x90000001 and w1 & 0xFFC003FF == 0xF9400021:
                if C._dec_adrp(w0, pc) + ((w1 >> 10) & 0xFFF) * 8 in refs:
                    found.append(pc)
    return found[0] if len(found) == 1 else None


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    dry = "--dry-run" in argv
    if len(args) != 2:
        print(__doc__)
        return 2
    src, dst = args
    buf = bytearray(open(src, "rb").read())
    m = C.MachO(bytes(buf))

    init_imp = find_method(src, OWNER, INIT_SEL)
    if init_imp is None:
        open(dst, "wb").write(bytes(buf))
        print("scene bootstrap: no -[%s %s]; nothing to do" % (OWNER, INIT_SEL))
        return 0
    launch = find_method(src, OWNER, LAUNCH_SEL)
    stub = find_selector_stub(m, buf, INIT_SEL)
    if launch is None or stub is None:
        raise SystemExit("scene bootstrap: launch method or %s stub not found" % INIT_SEL)

    def rdw(va):
        return struct.unpack_from("<I", buf, m.foff(va))[0]

    if rdw(launch) != STP_X22_X21_PRE:
        raise SystemExit("scene bootstrap: unexpected prologue at 0x%X" % launch)
    # walk to the first ret; find `mov w0,#1 ; ldp x29,x30,[sp,#0x20]` before it
    # and make sure x22 is only touched by the prologue/epilogue pair.
    pc, ret_site = launch + 4, None
    for _ in range(256):
        w = rdw(pc)
        if w == RET:
            break
        if w == MOV_W0_1 and rdw(pc + 4) == LDP_FP_LR_20:
            ret_site = pc
        elif uses_x22(w) and w != 0xA8C357F6:     # ldp x22, x21, [sp], #0x30
            raise SystemExit("scene bootstrap: x22 is used at 0x%X" % pc)
        pc += 4
    else:
        raise SystemExit("scene bootstrap: no ret in launch method")
    if ret_site is None:
        raise SystemExit("scene bootstrap: no `mov w0,#1` return site")

    cave = find_zero_run(m, C.text_code_va(m, buf), 0x40)
    cave_a, cave_b = cave, cave + 0x10
    code_a = [STP_X22_X21_PRE, MOV_X22_X0, b(cave_a + 8, launch + 4)]
    code_b = [STP_FP_LR_PRE16, MOV_FP_SP, MOV_X0_X22, MOV_X2_X22,
              b(cave_b + 16, stub, link=True),
              LDP_FP_LR_POST16, MOV_W0_1, RET]
    patches = [(cave_a, code_a, "cave_a: save self in x22"),
               (cave_b, code_b, "cave_b: [self %s self]" % INIT_SEL),
               (launch, [b(launch, cave_a)], "launch entry -> cave_a"),
               (ret_site, [b(ret_site, cave_b, link=True)], "return YES -> cave_b")]
    for va, words, what in patches:
        fo = m.foff(va)
        data = b"".join(struct.pack("<I", w) for w in words)
        print("  0x%08X  %-28s %s -> %s" % (va, what, bytes(buf[fo:fo + len(data)]).hex(), data.hex()))
        buf[fo:fo + len(data)] = data
    print("scene bootstrap: launch 0x%X, init 0x%X, stub 0x%X, cave 0x%X" % (launch, init_imp, stub, cave))
    if dry:
        return 0
    open(dst, "wb").write(bytes(buf))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
