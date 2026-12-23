#!/usr/bin/env python3
"""
dol2c.py - stage 1 of a static recompiler for Wii / GameCube games.

Reads main.dol (the game's program file, pulled from your own copy of the
game with Dolphin) and translates its PowerPC machine code into C, one C
function per game function. The output compiles against runtime.h, but it
has no graphics, sound or input, so it does not play the game. It is for
learning how a recomp is put together and for exploring the game's code.

Usage:
    python dol2c.py main.dol            show the file's sections
    python dol2c.py main.dol -o out     write C files into the folder "out"
"""
import argparse
import collections
import os
import re
import struct
import sys

# ------------------------------------------------------------------ DOL file

class Section:
    def __init__(self, name, kind, addr, data):
        self.name, self.kind, self.addr, self.data = name, kind, addr, data
        self.end = addr + len(data)

    def contains(self, addr):
        return self.addr <= addr < self.end

    def words(self):
        for off in range(0, len(self.data) - 3, 4):
            yield self.addr + off, struct.unpack_from(">I", self.data, off)[0]


class Dol:
    """The DOL header is 0x100 bytes: 18 file offsets, 18 load addresses and
    18 sizes (7 code sections then 11 data sections), then BSS and entry."""

    def __init__(self, data):
        if len(data) < 0x100:
            raise ValueError("file is too small to be a DOL")
        words = struct.unpack(">54I", data[:0xD8])
        offsets, addrs, sizes = words[0:18], words[18:36], words[36:54]
        self.bss_addr, self.bss_size, self.entry = struct.unpack(">3I", data[0xD8:0xE4])
        self.sections = []
        for i in range(18):
            if sizes[i] == 0:
                continue
            if offsets[i] + sizes[i] > len(data):
                raise ValueError(f"section {i} runs past the end of the file - is this really a main.dol?")
            kind = "text" if i < 7 else "data"
            name = f"{kind}{i if i < 7 else i - 7}"
            self.sections.append(Section(name, kind, addrs[i], data[offsets[i]:offsets[i] + sizes[i]]))
        if not any(s.contains(self.entry) for s in self.text_sections()):
            raise ValueError(f"entry point {self.entry:08X} is not inside any code section")

    def text_sections(self):
        return [s for s in self.sections if s.kind == "text"]

# ------------------------------------------------------------------ helpers

def s16(v):
    return v - 0x10000 if v & 0x8000 else v


def branch_target(pc, w):
    op = w >> 26
    if op == 18:
        li = w & 0x03FFFFFC
        if li & 0x02000000:
            li -= 0x04000000
    elif op == 16:
        li = w & 0xFFFC
        if li & 0x8000:
            li -= 0x10000
    else:
        return None
    return (li if w & 2 else pc + li) & 0xFFFFFFFF


def rlw_mask(mb, me):
    m, i = 0, mb
    while True:
        m |= 1 << (31 - i)
        if i == me:
            return m
        i = (i + 1) & 31


def R(n):
    return f"ctx->r[{n}]"


def F(n):
    return f"ctx->f[{n}]"


def P1(n):
    """Second half of a paired-single register."""
    return f"ctx->ps1[{n}]"


def plus(expr, n):
    return expr if n == 0 else (f"{expr} + {n}" if n > 0 else f"{expr} - {-n}")


def ea_d(a, disp):
    """Effective address for 'disp(rA)' style loads and stores."""
    return f"0x{disp & 0xFFFFFFFF:08X}u" if a == 0 else plus(R(a), disp)


def ea_x(a, b):
    """Effective address for 'rA + rB' style loads and stores."""
    return R(b) if a == 0 else f"{R(a)} + {R(b)}"


def cr0(dest):
    return f" ctx->cr[0] = cmp_s((int32_t){dest}, 0);"


def cond_expr(bo, bi):
    parts = []
    if not bo & 0x04:  # decrement CTR first
        parts.append("--ctx->ctr == 0" if bo & 0x02 else "--ctx->ctr != 0")
    if not bo & 0x10:  # test a condition register bit
        test = f"(ctx->cr[{bi >> 2}] & CR_{['LT', 'GT', 'EQ', 'SO'][bi & 3]})"
        parts.append(test if bo & 0x08 else f"!{test}")
    return " && ".join(parts)

# ------------------------------------------------------------ instruction tables

INT_LOADS = {  # opcode: (reader, cast, update form)
    32: ("MEM_READ32", "", False), 33: ("MEM_READ32", "", True),
    34: ("MEM_READ8", "", False), 35: ("MEM_READ8", "", True),
    40: ("MEM_READ16", "", False), 41: ("MEM_READ16", "", True),
    42: ("MEM_READ16", "(uint32_t)(int32_t)(int16_t)", False),
    43: ("MEM_READ16", "(uint32_t)(int32_t)(int16_t)", True),
}
INT_STORES = {
    36: ("MEM_WRITE32", False), 37: ("MEM_WRITE32", True),
    38: ("MEM_WRITE8", False), 39: ("MEM_WRITE8", True),
    44: ("MEM_WRITE16", False), 45: ("MEM_WRITE16", True),
}
FP_LOADS = {48: ("mem_read_f32", False), 49: ("mem_read_f32", True),
            50: ("mem_read_f64", False), 51: ("mem_read_f64", True)}
FP_STORES = {52: ("mem_write_f32", False), 53: ("mem_write_f32", True),
             54: ("mem_write_f64", False), 55: ("mem_write_f64", True)}

# opcode 31, arithmetic (dest rD); low 9 bits of the sub-opcode, ignoring the overflow flag
X_ARITH = {
    266: "{d} = {a} + {b};",
    40: "{d} = {b} - {a};",
    104: "{d} = 0u - {a};",
    235: "{d} = {a} * {b};",
    75: "{d} = (uint32_t)(((int64_t)(int32_t){a} * (int32_t){b}) >> 32);",
    11: "{d} = (uint32_t)(((uint64_t){a} * {b}) >> 32);",
    491: "{d} = div_s({a}, {b});",
    459: "{d} = {b} ? {a} / {b} : 0;",
}
# opcode 31, logic and shifts (dest rA, source rS)
X_LOGIC = {
    28: "{a} = {s} & {b};",
    60: "{a} = {s} & ~{b};",
    444: "{a} = {s} | {b};",
    412: "{a} = {s} | ~{b};",
    124: "{a} = ~({s} | {b});",
    316: "{a} = {s} ^ {b};",
    284: "{a} = ~({s} ^ {b});",
    476: "{a} = ~({s} & {b});",
    24: "{a} = ({b} & 0x20) ? 0 : {s} << ({b} & 0x1F);",
    536: "{a} = ({b} & 0x20) ? 0 : {s} >> ({b} & 0x1F);",
    792: "{a} = sra_carry(ctx, {s}, {b} & 0x3F);",
    824: "{a} = sra_carry(ctx, {s}, {sh});",
    922: "{a} = (uint32_t)(int32_t)(int16_t){s};",
    954: "{a} = (uint32_t)(int32_t)(int8_t){s};",
    26: "{a} = clz32({s});",
}
# opcode 31, carry arithmetic (low 9 bits of the sub-opcode)
X_CARRY = {
    10: "{d} = add_carry(ctx, {a}, {b}, 0);",                        # addc
    138: "{d} = add_carry(ctx, {a}, {b}, get_ca(ctx));",             # adde
    202: "{d} = add_carry(ctx, {a}, 0, get_ca(ctx));",               # addze
    234: "{d} = add_carry(ctx, {a}, 0xFFFFFFFFu, get_ca(ctx));",     # addme
    8: "{d} = add_carry(ctx, ~{a}, {b}, 1);",                        # subfc
    136: "{d} = add_carry(ctx, ~{a}, {b}, get_ca(ctx));",            # subfe
    200: "{d} = add_carry(ctx, ~{a}, 0, get_ca(ctx));",              # subfze
    232: "{d} = add_carry(ctx, ~{a}, 0xFFFFFFFFu, get_ca(ctx));",    # subfme
}
# opcode 31, indexed loads/stores that also update rA
X_LOADS_U = {55: ("MEM_READ32", ""), 119: ("MEM_READ8", ""), 311: ("MEM_READ16", ""),
             375: ("MEM_READ16", "(uint32_t)(int32_t)(int16_t)")}
X_STORES_U = {183: "MEM_WRITE32", 247: "MEM_WRITE8", 439: "MEM_WRITE16"}
X_FP_LOADS_U = {567: "mem_read_f32", 631: "mem_read_f64"}
X_FP_STORES_U = {695: "mem_write_f32", 759: "mem_write_f64"}
X_LOADS = {23: ("MEM_READ32", ""), 87: ("MEM_READ8", ""), 279: ("MEM_READ16", ""),
           343: ("MEM_READ16", "(uint32_t)(int32_t)(int16_t)")}
X_STORES = {151: "MEM_WRITE32", 215: "MEM_WRITE8", 407: "MEM_WRITE16"}
X_FP_LOADS = {535: "mem_read_f32", 599: "mem_read_f64"}
X_FP_STORES = {663: "mem_write_f32", 727: "mem_write_f64"}
CACHE_OPS = {86: "dcbf", 54: "dcbst", 470: "dcbi", 246: "dcbtst", 278: "dcbt", 982: "icbi", 598: "sync", 854: "eieio"}
CR_LOGIC = {257: "&", 449: "|", 193: "^"}
# Paired singles: each float register holds two floats (ps0, ps1).
# Fields: {a0} {a1} {b0} {b1} {c0} {c1}; True = round the result to single precision.
PS_A = {  # opcode 4, sub-opcode in 5 bits
    18: ("(double)((float){a0} / (float){b0})", "(double)((float){a1} / (float){b1})", False, "ps_div"),
    20: ("(double)((float){a0} - (float){b0})", "(double)((float){a1} - (float){b1})", False, "ps_sub"),
    21: ("(double)((float){a0} + (float){b0})", "(double)((float){a1} + (float){b1})", False, "ps_add"),
    23: ("{a0} >= 0.0 ? {c0} : {b0}", "{a1} >= 0.0 ? {c1} : {b1}", False, "ps_sel"),
    24: ("1.0 / {b0}", "1.0 / {b1}", True, "ps_res"),
    25: ("(double)((float){a0} * (float){c0})", "(double)((float){a1} * (float){c1})", False, "ps_mul"),
    26: ("1.0 / sqrt({b0})", "1.0 / sqrt({b1})", True, "ps_rsqrte"),
    28: ("(double)MSUBS_F({a0}, {c0}, {b0})", "(double)MSUBS_F({a1}, {c1}, {b1})", False, "ps_msub"),
    29: ("(double)MADDS_F({a0}, {c0}, {b0})", "(double)MADDS_F({a1}, {c1}, {b1})", False, "ps_madd"),
    30: ("(double)NMSUBS_F({a0}, {c0}, {b0})", "(double)NMSUBS_F({a1}, {c1}, {b1})", False, "ps_nmsub"),
    31: ("(double)NMADDS_F({a0}, {c0}, {b0})", "(double)NMADDS_F({a1}, {c1}, {b1})", False, "ps_nmadd"),
    10: ("{a0} + {b1}", "{c1}", True, "ps_sum0"),
    11: ("{c0}", "{a0} + {b1}", True, "ps_sum1"),
    12: ("(double)((float){a0} * (float){c0})", "(double)((float){a1} * (float){c0})", False, "ps_muls0"),
    13: ("(double)((float){a0} * (float){c1})", "(double)((float){a1} * (float){c1})", False, "ps_muls1"),
    14: ("(double)MADDS_F({a0}, {c0}, {b0})", "(double)MADDS_F({a1}, {c0}, {b1})", False, "ps_madds0"),
    15: ("(double)MADDS_F({a0}, {c1}, {b0})", "(double)MADDS_F({a1}, {c1}, {b1})", False, "ps_madds1"),
}
PS_X = {  # opcode 4, sub-opcode in 10 bits
    40: ("-{b0}", "-{b1}", "ps_neg"), 72: ("{b0}", "{b1}", "ps_mr"),
    136: ("-fabs({b0})", "-fabs({b1})", "ps_nabs"), 264: ("fabs({b0})", "fabs({b1})", "ps_abs"),
    528: ("{a0}", "{b0}", "ps_merge00"), 560: ("{a0}", "{b1}", "ps_merge01"),
    592: ("{a1}", "{b0}", "ps_merge10"), 624: ("{a1}", "{b1}", "ps_merge11"),
}
PS_CMP = {0: 0, 32: 0, 64: 1, 96: 1}  # ps_cmpu0 ps_cmpo0 ps_cmpu1 ps_cmpo1 -> which half

FP_X = {  # opcode 63, sub-opcode in 10 bits
    72: "{d} = {b};", 40: "{d} = -{b};", 264: "{d} = fabs({b});",
    136: "{d} = -fabs({b});", 12: "{d} = {p} = (double)(float){b};",
    14: "{d} = fctiw({b});", 15: "{d} = fctiwz({b});",
    583: "{d} = 0.0;  /* mffs: FPSCR not tracked */",
    711: "/* mtfsf: FPSCR not tracked */", 70: "/* mtfsb0 */", 38: "/* mtfsb1 */", 134: "/* mtfsfi */",
}
FP_A = {  # opcodes 59 and 63, sub-opcode in 5 bits
    21: "{a} + {b}", 20: "{a} - {b}", 25: "{a} * {c}", 18: "{a} / {b}",
    29: "{a} * {c} + {b}", 28: "{a} * {c} - {b}",
    31: "-({a} * {c} + {b})", 30: "-({a} * {c} - {b})",
    23: "{a} >= 0.0 ? {c} : {b}", 24: "1.0 / {b}", 26: "1.0 / sqrt({b})",
}

# ------------------------------------------------------------------ translator

class Translator:
    def __init__(self, func_starts, save_ctx=(), load_ctx=()):
        self.func_starts = func_starts
        self.save_ctx, self.load_ctx = set(save_ctx), set(load_ctx)   # OSSaveContext / OSLoadContext
        self.local_targets = []   # pointer targets inside the function being translated
        self.suffix, self.region, self.region_starts = "", None, set()   # set while translating a module

    def name(self, addr):
        return f"fn_{addr:08X}{self.suffix}"

    def known(self, target):
        if self.region is not None:
            return self.region[0] <= target < self.region[1] and target in self.region_starts
        return target in self.func_starts

    def call(self, target):
        if self.known(target):
            return f"{self.name(target)}(ctx);"
        return f"call_indirect(ctx, 0x{target:08X});"

    def branch(self, pc, w, fstart, fend):
        op = w >> 26
        lk = w & 1
        nxt = (pc + 4) & 0xFFFFFFFF
        target = branch_target(pc, w)
        local = fstart <= target < fend and not lk
        poll = "RT_POLL(ctx); " if local and target <= pc else ""   # loops: let interrupts in
        if op == 18:
            if lk and target in self.save_ctx:
                # Saving a thread's state: remember this spot so loading that state later comes back here.
                return (f"ctx->lr = 0x{nxt:08X}; if (!RT_SETJMP(rt_savepoint(ctx, ctx->r[3], 0x{nxt:08X}u))) "
                        f"{self.call(target)}  /* save thread state */"), False
            if lk:
                return f"ctx->lr = 0x{nxt:08X}; {self.call(target)}", False
            if local:
                return f"{poll}goto L_{target:08X};", True
            return f"{self.call(target)} return;  /* tail call */", True
        bo, bi = (w >> 21) & 31, (w >> 16) & 31
        cond = cond_expr(bo, bi)
        if lk:
            body = f"{{ ctx->lr = 0x{nxt:08X}; {self.call(target)} }}"
        elif local:
            body = f"{{ {poll}goto L_{target:08X}; }}" if poll else f"goto L_{target:08X};"
        else:
            body = f"{{ {self.call(target)} return; }}"
        return (f"if ({cond}) {body}" if cond else body), not cond and not lk

    def paired(self, w, d, a, b, rc):
        """Opcode 4: the Wii's paired-single maths (two floats per register)."""
        xo5, xo6, xo10 = (w >> 1) & 0x1F, (w >> 1) & 0x3F, (w >> 1) & 0x3FF
        c = (w >> 6) & 31
        names = {"a0": F(a), "a1": P1(a), "b0": F(b), "b1": P1(b), "c0": F(c), "c1": P1(c)}
        note = "  /* cr1 flags not tracked */" if rc else ""
        if xo5 in PS_A:
            e0, e1, single, name = PS_A[xo5]
            e0, e1 = e0.format(**names), e1.format(**names)
            if single:
                e0, e1 = f"(double)(float)({e0})", f"(double)(float)({e1})"
            return (f"{{ double t0 = {e0}; double t1 = {e1}; {F(d)} = t0; {P1(d)} = t1; }}  /* {name} */{note}",
                    True, False)
        if xo6 in (6, 7, 38, 39):  # psq_lx psq_stx psq_lux psq_stux
            wbit, i = (w >> 10) & 1, (w >> 7) & 7
            fn = "rt_psq_load" if xo6 in (6, 38) else "rt_psq_store"
            if xo6 in (38, 39):
                return f"{{ uint32_t ea = {R(a)} + {R(b)}; {fn}(ctx, {d}, ea, {wbit}, {i}); {R(a)} = ea; }}", True, False
            return f"{fn}(ctx, {d}, {ea_x(a, b)}, {wbit}, {i});", True, False
        if xo10 in PS_X:
            e0, e1, name = PS_X[xo10]
            return (f"{{ double t0 = {e0.format(**names)}; double t1 = {e1.format(**names)}; "
                    f"{F(d)} = t0; {P1(d)} = t1; }}  /* {name} */{note}", True, False)
        if xo10 in PS_CMP:
            half = PS_CMP[xo10]
            x, y = (F(a), F(b)) if half == 0 else (P1(a), P1(b))
            return f"ctx->cr[{d >> 2}] = fcmp({x}, {y});  /* ps_cmp{'u' if xo10 in (0, 64) else 'o'}{half} */", True, False
        if xo10 == 1014:
            return f"mem_clear(({ea_x(a, b)}) & ~31u, 32);  /* dcbz_l: clear a locked-cache line */", True, False
        return f"paired-single maths, sub-opcode {xo10}", False, False

    def translate(self, pc, w, fstart, fend):
        """Return (C code, handled?, ends the block?)."""
        op = w >> 26
        d, a, b = (w >> 21) & 31, (w >> 16) & 31, (w >> 11) & 31
        simm, uimm, rc = s16(w & 0xFFFF), w & 0xFFFF, w & 1
        nxt = (pc + 4) & 0xFFFFFFFF

        if op in (16, 18):
            code, ends = self.branch(pc, w, fstart, fend)
            return code, True, ends
        if op == 14:
            if a == 0:
                return f"{R(d)} = (uint32_t){simm};  /* li */", True, False
            return f"{R(d)} = {plus(R(a), simm)};", True, False
        if op == 15:
            if a == 0:
                return f"{R(d)} = 0x{uimm << 16:08X}u;  /* lis */", True, False
            return f"{R(d)} = {R(a)} + 0x{uimm << 16:08X}u;", True, False
        if op in (12, 13):  # addic, addic.
            code = f"{R(d)} = add_carry(ctx, {R(a)}, (uint32_t){simm}, 0);"
            return code + (cr0(R(d)) if op == 13 else ""), True, False
        if op == 8:  # subfic
            return f"{R(d)} = add_carry(ctx, ~{R(a)}, (uint32_t){simm}, 1);", True, False
        if op == 7:
            return f"{R(d)} = {R(a)} * (uint32_t){simm};", True, False
        if op == 10:
            return f"ctx->cr[{d >> 2}] = cmp_u({R(a)}, 0x{uimm:X}u);", True, False
        if op == 11:
            return f"ctx->cr[{d >> 2}] = cmp_s((int32_t){R(a)}, {simm});", True, False
        if op in (24, 25, 26, 27, 28, 29):  # ori oris xori xoris andi. andis.
            if w == 0x60000000:
                return "/* nop */", True, False
            imm = uimm << 16 if op in (25, 27, 29) else uimm
            sym = {24: "|", 25: "|", 26: "^", 27: "^", 28: "&", 29: "&"}[op]
            code = f"{R(a)} = {R(d)} {sym} 0x{imm:X}u;"
            return code + (cr0(R(a)) if op in (28, 29) else ""), True, False
        if op in (20, 21, 23):  # rlwimi rlwinm rlwnm
            mb, me = (w >> 6) & 31, (w >> 1) & 31
            m = rlw_mask(mb, me)
            rot = f"rotl32({R(d)}, {R(b)} & 31)" if op == 23 else (R(d) if b == 0 else f"rotl32({R(d)}, {b})")
            if op == 20:
                code = f"{R(a)} = ({rot} & 0x{m:08X}u) | ({R(a)} & 0x{~m & 0xFFFFFFFF:08X}u);"
            else:
                code = f"{R(a)} = {rot} & 0x{m:08X}u;"
            return code + (cr0(R(a)) if rc else ""), True, False
        if op in INT_LOADS:
            fn, cast, upd = INT_LOADS[op]
            if upd:
                return f"{{ uint32_t ea = {plus(R(a), simm)}; {R(d)} = {cast}{fn}(ea); {R(a)} = ea; }}", True, False
            note = f" rt_sp_load(ctx, 0x{pc:08X}u);" if op == 32 and d == 1 and a != 1 else ""
            return f"{R(d)} = {cast}{fn}({ea_d(a, simm)});{note}", True, False
        if op in INT_STORES:
            fn, upd = INT_STORES[op]
            if upd:
                return f"{{ uint32_t ea = {plus(R(a), simm)}; {fn}(ea, {R(d)}); {R(a)} = ea; }}", True, False
            return f"{fn}({ea_d(a, simm)}, {R(d)});", True, False
        if op in FP_LOADS:
            fn, upd = FP_LOADS[op]
            both = f" {P1(d)} = {F(d)};" if fn == "mem_read_f32" else ""  # lfs fills both halves
            if upd:
                return f"{{ uint32_t ea = {plus(R(a), simm)}; {F(d)} = {fn}(ea);{both} {R(a)} = ea; }}", True, False
            return f"{F(d)} = {fn}({ea_d(a, simm)});{both}", True, False
        if op in (56, 57, 60, 61):  # psq_l psq_lu psq_st psq_stu: scaled paired loads/stores
            disp = w & 0xFFF
            if disp & 0x800:
                disp -= 0x1000
            wbit, i = (w >> 15) & 1, (w >> 12) & 7
            fn = "rt_psq_load" if op in (56, 57) else "rt_psq_store"
            if op in (57, 61):
                return f"{{ uint32_t ea = {plus(R(a), disp)}; {fn}(ctx, {d}, ea, {wbit}, {i}); {R(a)} = ea; }}", True, False
            return f"{fn}(ctx, {d}, {ea_d(a, disp)}, {wbit}, {i});", True, False
        if op == 4:
            return self.paired(w, d, a, b, rc)
        if op in FP_STORES:
            fn, upd = FP_STORES[op]
            if upd:
                return f"{{ uint32_t ea = {plus(R(a), simm)}; {fn}(ea, {F(d)}); {R(a)} = ea; }}", True, False
            return f"{fn}({ea_d(a, simm)}, {F(d)});", True, False
        if op == 46:
            return f"{{ uint32_t ea = {ea_d(a, simm)}; for (int i = {d}; i < 32; i++, ea += 4) ctx->r[i] = MEM_READ32(ea); }}  /* lmw */", True, False
        if op == 47:
            return f"{{ uint32_t ea = {ea_d(a, simm)}; for (int i = {d}; i < 32; i++, ea += 4) MEM_WRITE32(ea, ctx->r[i]); }}  /* stmw */", True, False
        if op == 19:
            xo = (w >> 1) & 0x3FF
            bo, bi = d, a
            if xo in (16, 528):  # bclr, bcctr
                cond = cond_expr(bo, bi)
                if xo == 16:
                    if w & 1:
                        body = f"{{ uint32_t t = ctx->lr; ctx->lr = 0x{nxt:08X}; call_indirect(ctx, t); }}"
                    else:
                        body = "return;"
                elif w & 1:
                    body = f"{{ ctx->lr = 0x{nxt:08X}; call_indirect(ctx, ctx->ctr); }}"
                elif self.local_targets:
                    # bctr: usually a switch jump table - jump to the case inside this function
                    cases = " ".join(f"case 0x{t:08X}u: goto L_{t:08X};" for t in self.local_targets)
                    body = f"{{ switch (ctx->ctr) {{ {cases} }} call_indirect(ctx, ctx->ctr); return; }}"
                else:
                    body = "{ call_indirect(ctx, ctx->ctr); return; }"
                ends = not cond and not (w & 1)
                return (f"if ({cond}) {body}" if cond else body), True, ends
            if xo == 50:
                # rfi: continue at SRR0 with MSR = SRR1. Going back to our caller is a
                # return; anything else (e.g. RealMode's jump to a setup function) a call.
                return ("{ uint32_t t = rt_rfi(ctx); if (t == ctx->lr) return; "
                        "call_indirect(ctx, t); return; }  /* rfi */"), True, True
            if xo == 150:
                return "/* isync */", True, False
            if xo in CR_LOGIC:
                return f"CR_SET(ctx, {d}, CR_GET(ctx, {a}) {CR_LOGIC[xo]} CR_GET(ctx, {b}));", True, False
            if xo == 33:
                return f"CR_SET(ctx, {d}, !(CR_GET(ctx, {a}) | CR_GET(ctx, {b})));", True, False
            if xo == 289:
                return f"CR_SET(ctx, {d}, !(CR_GET(ctx, {a}) ^ CR_GET(ctx, {b})));", True, False
            if xo == 0:
                return f"ctx->cr[{d >> 2}] = ctx->cr[{a >> 2}];", True, False
        if op == 31:
            xo = (w >> 1) & 0x3FF
            names = {"d": R(d), "a": R(a), "b": R(b), "s": R(d), "sh": b}
            if (xo & 0x1FF) in X_CARRY:
                return X_CARRY[xo & 0x1FF].format(**names) + (cr0(R(d)) if rc else ""), True, False
            if xo in X_LOADS_U:
                fn, cast = X_LOADS_U[xo]
                return f"{{ uint32_t ea = {R(a)} + {R(b)}; {R(d)} = {cast}{fn}(ea); {R(a)} = ea; }}", True, False
            if xo in X_STORES_U:
                return f"{{ uint32_t ea = {R(a)} + {R(b)}; {X_STORES_U[xo]}(ea, {R(d)}); {R(a)} = ea; }}", True, False
            if xo in X_FP_LOADS_U:
                fn = X_FP_LOADS_U[xo]
                both = f" {P1(d)} = {F(d)};" if fn == "mem_read_f32" else ""
                return f"{{ uint32_t ea = {R(a)} + {R(b)}; {F(d)} = {fn}(ea);{both} {R(a)} = ea; }}", True, False
            if xo in X_FP_STORES_U:
                return f"{{ uint32_t ea = {R(a)} + {R(b)}; {X_FP_STORES_U[xo]}(ea, {F(d)}); {R(a)} = ea; }}", True, False
            if xo == 534:
                return f"{R(d)} = bswap32(MEM_READ32({ea_x(a, b)}));  /* lwbrx */", True, False
            if xo == 790:
                return f"{R(d)} = bswap16(MEM_READ16({ea_x(a, b)}));  /* lhbrx */", True, False
            if xo == 662:
                return f"MEM_WRITE32({ea_x(a, b)}, bswap32({R(d)}));  /* stwbrx */", True, False
            if xo == 918:
                return f"MEM_WRITE16({ea_x(a, b)}, bswap16({R(d)}));  /* sthbrx */", True, False
            if xo == 983:
                return f"MEM_WRITE32({ea_x(a, b)}, (uint32_t)double_bits({F(d)}));  /* stfiwx */", True, False
            if xo == 144:  # mtcrf
                crm = (w >> 12) & 0xFF
                parts = [f"ctx->cr[{i}] = ({R(d)} >> {28 - 4 * i}) & 0xF;" for i in range(8) if crm & (0x80 >> i)]
                return "{ " + " ".join(parts) + " }  /* mtcrf */", True, False
            if xo in (597, 725):  # lswi, stswi
                n = b or 32
                fn = "rt_lswi" if xo == 597 else "rt_stswi"
                base = "0u" if a == 0 else R(a)
                return f"{fn}(ctx, {d}, {base}, {n});", True, False
            if xo == 512:  # mcrxr
                return (f"ctx->cr[{d >> 2}] = (uint8_t)(ctx->xer >> 28); ctx->xer &= 0x0FFFFFFFu;  /* mcrxr */"), True, False
            if (xo & 0x1FF) in X_ARITH:
                return X_ARITH[xo & 0x1FF].format(**names) + (cr0(R(d)) if rc else ""), True, False
            if xo in X_LOGIC:
                if xo == 444 and d == b:
                    code = f"{R(a)} = {R(d)};  /* mr */"
                else:
                    code = X_LOGIC[xo].format(**names)
                return code + (cr0(R(a)) if rc else ""), True, False
            if xo in (0, 32):
                fn = "cmp_s((int32_t){}, (int32_t){})" if xo == 0 else "cmp_u({}, {})"
                return f"ctx->cr[{d >> 2}] = {fn.format(R(a), R(b))};", True, False
            if xo in X_LOADS:
                fn, cast = X_LOADS[xo]
                return f"{R(d)} = {cast}{fn}({ea_x(a, b)});", True, False
            if xo in X_STORES:
                return f"{X_STORES[xo]}({ea_x(a, b)}, {R(d)});", True, False
            if xo in X_FP_LOADS:
                both = f" {P1(d)} = {F(d)};" if X_FP_LOADS[xo] == "mem_read_f32" else ""
                return f"{F(d)} = {X_FP_LOADS[xo]}({ea_x(a, b)});{both}", True, False
            if xo in X_FP_STORES:
                return f"{X_FP_STORES[xo]}({ea_x(a, b)}, {F(d)});", True, False
            if xo in (339, 467):  # mfspr, mtspr
                spr = a | (b << 5)
                reg = {8: "ctx->lr", 9: "ctx->ctr", 1: "ctx->xer"}.get(spr)
                if reg:
                    return (f"{R(d)} = {reg};" if xo == 339 else f"{reg} = {R(d)};"), True, False
                if xo == 339:
                    return f"{R(d)} = rt_mfspr(ctx, {spr});", True, False
                return f"rt_mtspr(ctx, {spr}, {R(d)});", True, False
            if xo == 83:
                return f"{R(d)} = ctx->msr;  /* mfmsr */", True, False
            if xo == 146:
                return f"ctx->msr = {R(d)};  /* mtmsr */", True, False
            if xo == 371:
                return f"{R(d)} = rt_mftb({a | (b << 5)});  /* mftb */", True, False
            if xo == 19:
                return f"{R(d)} = CR_PACK(ctx);  /* mfcr */", True, False
            if xo == 1014:
                return f"mem_clear(({ea_x(a, b)}) & ~31u, 32);  /* dcbz */", True, False
            if xo in CACHE_OPS:
                return f"/* {CACHE_OPS[xo]}: cache control, nothing to do on PC */", True, False
        if op in (59, 63):
            xo10, xo5 = (w >> 1) & 0x3FF, (w >> 1) & 0x1F
            c = (w >> 6) & 31
            if op == 63 and xo10 in FP_X:
                return FP_X[xo10].format(d=F(d), b=F(b), p=P1(d)), True, False
            if op == 63 and xo10 in (0, 32):
                return f"ctx->cr[{d >> 2}] = fcmp({F(a)}, {F(b)});", True, False
            if xo5 in FP_A:
                expr = FP_A[xo5].format(a=F(a), b=F(b), c=F(c))
                if op == 59 and xo5 in (28, 29, 30, 31):
                    nm = {28: "MSUBS", 29: "MADDS", 30: "NMSUBS", 31: "NMADDS"}[xo5]
                    return f"{F(d)} = {P1(d)} = {nm}({F(a)}, {F(c)}, {F(b)});", True, False
                if op == 59:  # single precision: result goes in both halves
                    return f"{F(d)} = {P1(d)} = (double)(float)({expr});", True, False
                return f"{F(d)} = {expr};", True, False
        # Not translated: the text below becomes the reason in the stop report.
        if op == 17:
            # The SDK's system-call handler (copied to 0x80000C00 at run time) only
            # toggles a cache setting in HID0 to sync the CPU: nothing to do on a PC.
            return "rt_syscall(ctx);  /* sc */", True, False
        if op in (31, 59, 63):
            return f"opcode {op}, sub-opcode {(w >> 1) & 0x3FF}", False, False
        return f"opcode {op}", False, False

# ------------------------------------------------------------------ functions

def after_the_end(sec, any_word=False):
    """Addresses right behind the end of a function (a return or a plain jump, then maybe zeros as filling)
    that look like the start of the next one: it makes room on the stack first (stwu r1,-n(r1)). With
    any_word every instruction behind a return counts: for code the game loads, where nothing else may
    show that a function starts there."""
    found, ended = [], 0
    for pc, w in sec.words():
        if w == 0 and ended:
            continue
        if ended and (w & 0xFFFF8000 == 0x94218000 or (any_word and ended == 2 and w >> 26 not in (0, 1, 2, 5, 6))):
            found.append(pc)
        ended = 2 if w == 0x4E800020 else 1 if w == 0x4E800420 or w == 0x4C000064 or (w >> 26 == 18 and not w & 1) else 0
    return found


def find_functions(dol):
    """A function starts at the entry point, at the start of each code
    section, at every address that a 'bl' (call) instruction jumps to, and
    where one clearly begins behind the end of another."""
    texts = dol.text_sections()
    starts = {dol.entry} | {s.addr for s in texts} | {a for s in texts for a in after_the_end(s)}
    for s in texts:
        for pc, w in s.words():
            if w >> 26 == 18 and w & 1:
                t = branch_target(pc, w)
                if any(x.contains(t) for x in texts):
                    starts.add(t)
    funcs = []
    for s in texts:
        local = sorted(x for x in starts if s.contains(x))
        for i, start in enumerate(local):
            end = local[i + 1] if i + 1 < len(local) else s.end
            funcs.append((start, end, s))
    return funcs


def find_code_pointers(dol, funcs, extra=()):
    """Addresses of code stored in the game's data: callbacks, C++ virtual
    function tables and switch jump tables. Returns {function start: [targets
    inside that function]} for the ones that aren't already a function start."""
    texts = dol.text_sections()
    starts = {f[0] for f in funcs}
    targets = set()
    for sec in dol.sections:
        if sec.kind != "data":
            continue
        for _, w in sec.words():
            if w & 3 == 0 and w not in starts and any(t.contains(w) for t in texts):
                targets.add(w)
    for sec in texts:   # code that builds an address: lis rX,hi then addi/ori rY,rX,lo
        hi = {}
        for _, w in sec.words():
            op, d, a = w >> 26, (w >> 21) & 31, (w >> 16) & 31
            if op == 15 and a == 0:
                hi[d] = (w & 0xFFFF) << 16
            elif op == 14 and a in hi:
                v = (hi[a] + s16(w & 0xFFFF)) & 0xFFFFFFFF
                if v & 3 == 0 and v not in starts and any(t.contains(v) for t in texts):
                    targets.add(v)
            elif op == 24 and d in hi:
                v = hi[d] | (w & 0xFFFF)
                if v & 3 == 0 and v not in starts and any(t.contains(v) for t in texts):
                    targets.add(v)
    import bisect
    ordered = sorted(funcs)
    keys = [f[0] for f in ordered]
    for start, end, sec in ordered:   # plain jumps out of a function (tail calls) into the middle of another
        for pc in range(start, end - 3, 4):
            w = struct.unpack_from(">I", sec.data, pc - sec.addr)[0]
            if w >> 26 not in (16, 18):
                continue
            t = branch_target(pc, w)
            if (t < start or t >= end or w & 1) and t not in starts and any(x.contains(t) for x in texts):
                targets.add(t)
    for v in extra:     # addresses the native runtime found the game jumping to
        if v & 3 == 0 and v not in starts and any(t.contains(v) for t in texts):
            targets.add(v)
    inner = collections.defaultdict(list)
    for t in sorted(targets):
        i = bisect.bisect_right(keys, t) - 1
        if i >= 0 and ordered[i][0] < t < ordered[i][1]:
            inner[ordered[i][0]].append(t)
    return inner


# ------------------------------------------------- registers as local variables
# The plain translation reads and writes every register in the CPUContext, in memory. Inside one
# function they can live in local variables instead, which the C compiler keeps in the PC's own
# registers. Wherever other code can look (a call, a return, an interrupt) the changed ones are
# written back first, and what is needed afterwards is read again.
KEEP_IN_LOCALS = True
_TOK = re.compile(r"ctx->(?:(r|f|ps1|cr)\[(\d+)\]|(lr|ctr|xer)\b)")
_KIND = {"r": 0, "f": 32, "ps1": 64, "cr": 96, "lr": 104, "ctr": 105, "xer": 106}
_LNAME = ([f"r{i}" for i in range(32)] + [f"f{i}" for i in range(32)] + [f"p{i}" for i in range(32)]
          + [f"c{i}" for i in range(8)] + ["lr", "ctr", "xer"])
_CNAME = ([f"ctx->r[{i}]" for i in range(32)] + [f"ctx->f[{i}]" for i in range(32)] + [f"ctx->ps1[{i}]" for i in range(32)]
          + [f"ctx->cr[{i}]" for i in range(8)] + ["ctx->lr", "ctx->ctr", "ctx->xer"])
_LTYPE = ["uint32_t"] * 32 + ["double"] * 64 + ["uint8_t"] * 8 + ["uint32_t"] * 3
_MEMFN = re.compile(r"\b(MEM_READ8|MEM_READ16|MEM_READ32|MEM_WRITE8|MEM_WRITE16|MEM_WRITE32|mem_read_f32|mem_read_f64|mem_write_f32|mem_write_f64|rt_psq_load|rt_psq_store)\(")
_PSQ = re.compile(r"rt_psq_(load|store)\(ctx, (\d+), (.*), ([01]), (\d)\);")


def _idx(m):
    return _KIND[m.group(1)] + int(m.group(2)) if m.group(1) else _KIND[m.group(3)]


def _bits(mask):
    i = 0
    while mask:
        if mask & 1:
            yield i
        mask >>= 1
        i += 1


def _flush(mask):
    return " ".join(f"{_CNAME[i]} = {_LNAME[i]};" for i in _bits(mask))


def _load(mask):
    return " ".join(f"{_LNAME[i]} = {_CNAME[i]};" for i in _bits(mask))


def _local_text(code):
    """One instruction's C text with local variables; None if it needs the whole context."""
    code = code.replace("add_carry(ctx, ", "add_carry_x(&ctx->xer, ").replace("sra_carry(ctx, ", "sra_carry_x(&ctx->xer, ")
    code = code.replace("get_ca(ctx)", "((ctx->xer >> 29) & 1u)")
    code = re.sub(r"CR_GET\(ctx, (\d+)\)", lambda m: f"((ctx->cr[{int(m[1]) >> 2}] >> {3 - (int(m[1]) & 3)}) & 1)", code)
    code = re.sub(r"CR_SET\(ctx, (\d+), (.*)\);", lambda m: f"ctx->cr[{int(m[1]) >> 2}] = CR_WITH(ctx->cr[{int(m[1]) >> 2}], {3 - (int(m[1]) & 3)}, {m[2]});", code)
    m = _PSQ.search(code)
    if m:
        d, ea, w, i = int(m[2]), m[3], m[4], m[5]
        if m[1] == "load":
            new = f"{{ float pq_; float pa_ = psq_get(@PC@, {i}, {ea}, {w}, &pq_); ctx->f[{d}] = pa_; ctx->ps1[{d}] = pq_; }}"
        else:
            new = f"psq_put(@PC@, {i}, {ea}, {w}, ctx->f[{d}], ctx->ps1[{d}]);"
        code = code[:m.start()] + new + code[m.end():]
    rest = _TOK.sub("", re.sub(r"/\*.*?\*/", "", code))
    if re.search(r"\bctx\b", rest) or re.search(r"\b(if|for|while|switch)\b", rest):
        return None
    return code


def _uses_defs(code):
    """Registers read before they are written, and registers written (bit masks)."""
    uses = defs = 0
    for st in re.sub(r"/\*.*?\*/", "", code).split(";"):
        d = 0
        for m in _TOK.finditer(st):
            b, after, before = 1 << _idx(m), st[m.end():], st[:m.start()]
            if re.match(r"\s=(?!=)", after):
                d |= b
                continue
            if before.endswith("&") and not before.endswith("&&"):      # add_carry_x(&xer, ...): changed too
                d |= b
            if before.endswith("--") or re.match(r"\s[&|]=", after):
                d |= b
            if not defs & b:
                uses |= b
        defs |= d
    return uses, defs


_FMA = re.compile(r"\b(N?M(?:ADD|SUB)S)\(")
_FTOK = re.compile(r"ctx->(f|ps1)\[(\d+)\]")


def _single_after(code, single):
    """Which float registers surely hold a single-precision value after this instruction."""
    temps = set()
    for st in re.sub(r"/\*.*?\*/", "", code).replace("{", ";").replace("}", ";").split(";"):
        parts = [x.strip() for x in re.split(r"(?<![=!<>])=(?!=)", st)]
        if len(parts) < 2:
            continue
        rhs = parts[-1]
        regs = [1 << ((32 if m[1] == "f" else 64) + int(m[2])) for m in _FTOK.finditer(rhs)]
        if rhs.startswith(("(double)", "mem_read_f32(", "MADDS(", "MSUBS(", "NMADDS(", "NMSUBS(")) or rhs in ("pa_", "pq_", "0.0"):
            ok = True
        elif rhs in ("t0", "t1"):
            ok = rhs in temps
        else:                                     # moved, sign changed or chosen: as single as what it came from
            left = re.sub(r"fabs|0\.0|>=|[-?:()\s]", "", _FTOK.sub("", rhs))
            ok = bool(regs) and not left and all(single & b for b in regs)
        for lhs in parts[:-1]:
            m = _FTOK.fullmatch(lhs)
            if m:
                b = 1 << ((32 if m[1] == "f" else 64) + int(m[2]))
                single = single | b if ok else single & ~b
            elif lhs.startswith("double t"):
                (temps.add if ok else temps.discard)(lhs.split()[-1])
    return single


def _to_local(code):
    return _TOK.sub(lambda m: _LNAME[_idx(m)], code)


def emit_with_locals(tr, start, end, words, labels, extra, stats):
    """The body of one function with its registers in local variables; None: use the plain way."""
    n = len(words)
    ins = []          # (pc, word, kind, data...)
    ends = False
    missing = []
    for pc, w in words:
        if w == 0 and ends and pc not in labels:
            ins.append((pc, w, "skip"))
            continue
        op, lk = w >> 26, w & 1
        bo, bi = (w >> 21) & 31, (w >> 16) & 31
        xo = (w >> 1) & 0x3FF
        nxt = (pc + 4) & 0xFFFFFFFF
        if op in (16, 18):
            t = branch_target(pc, w)
            if op == 18 and lk and t in tr.save_ctx:
                return None                       # a thread's spot is remembered here (setjmp)
            cond = cond_expr(bo, bi) if op == 16 else ""
            local = start <= t < end and not lk
            ends = not lk and not cond
            ins.append((pc, w, "br", cond, "goto" if local else "call" if lk else "tail", t, nxt))
            continue
        if op == 19 and xo in (16, 528):
            cond = cond_expr(bo, bi)
            ends = not lk and not cond
            if xo == 16:
                ins.append((pc, w, "br", cond, "icall_lr" if lk else "ret", 0, nxt))
            else:
                ins.append((pc, w, "br", cond, "icall_ctr" if lk else "jump_ctr", 0, nxt))
            continue
        if op == 19 and xo == 50:
            return None                           # return from interrupt
        code, ok, ends = tr.translate(pc, w, start, end)
        if not ok:
            missing.append(op)
            ins.append((pc, w, "whole", f'UNIMPLEMENTED(ctx, 0x{pc:08X}u, 0x{w:08X}u, "{code}");'))
            continue
        loc = _local_text(code)
        if loc is None:
            if _MEMFN.search(code) or "rt_lswi" in code or "rt_stswi" in code:
                code = f"g_pc = 0x{pc:08X}u; {code}"
            ins.append((pc, w, "whole", code))
        else:
            u, d = _uses_defs(loc)
            ins.append((pc, w, "plain", loc, u, d))
    falls_off = not ends

    # blocks
    starts_at = {0}
    for k, i in enumerate(ins):
        if i[0] in labels:
            starts_at.add(k)
        if i[2] == "br" and k + 1 < n:
            starts_at.add(k + 1)
    order = sorted(starts_at)
    bend = {b: (order[j + 1] if j + 1 < len(order) else n) for j, b in enumerate(order)}
    block_at = {ins[b][0]: b for b in order}
    END = n                                       # what comes after the last instruction
    extra = list(extra)

    def edges(b):
        last = ins[bend[b] - 1]
        nx = bend[b]
        if last[2] != "br":
            return [nx]
        out = []
        cond, kind, t = last[3], last[4], last[5]
        if kind == "goto":
            out.append(block_at[t])
        elif kind == "jump_ctr":
            out += [block_at[x] for x in tr.local_targets]
        if cond or kind in ("call", "icall_lr", "icall_ctr"):
            out.append(nx)
        return out

    succ = {b: edges(b) for b in order}

    # which float registers surely hold singles: there a multiply-add needs no detour over double precision
    def singles(b, v, fix=False):
        for k in range(b, bend[b]):
            i = ins[k]
            if i[2] == "plain":
                after = _single_after(i[3], v) if "ctx->f[" in i[3] or "ctx->ps1[" in i[3] else v
                if fix:
                    loc, m = i[3], _FMA.search(i[3])
                    if m and all(v >> ((32 if t[1] == "f" else 64) + int(t[2])) & 1 for t in _FTOK.finditer(loc[m.end():])):
                        loc = _FMA.sub(lambda x: f"{x[1]}_F(", loc)
                    loc = _to_local(loc).replace("@PC@", f"0x{i[0]:08X}u")
                    loc = _MEMFN.sub(lambda m: f"P_{m[1]}(0x{i[0]:08X}u, ", loc)
                    ins[k] = (i[0], i[1], "plain", loc, i[4], i[5])
                v = after
            elif i[2] == "whole" or (i[2] == "br" and i[4] in ("call", "icall_lr", "icall_ctr")):
                v = 0
        return v
    sin = {b: 0 if b == 0 or ins[b][0] in extra else -1 for b in order}
    work = True
    while work:
        work = False
        for b in order:
            v = singles(b, sin[b])
            for s in succ[b]:
                if s != END and sin[s] & v != sin[s]:
                    sin[s] &= v
                    work = True
    for b in order:
        singles(b, sin[b], True)
    CTR, LR = 1 << 105, 1 << 104

    def cond_ud(cond):
        u = d = 0
        if cond:
            for m in _TOK.finditer(cond):
                u |= 1 << _idx(m)
            if "ctx->ctr" in cond:
                d = CTR
        return u, d

    # which registers are read later before anything else replaces them (a call replaces everything)
    live_in = {b: 0 for b in order}
    live_in[END] = 0

    def live_before(b):
        live = 0
        for s in succ[b]:
            live |= live_in[s]
        for k in range(bend[b] - 1, b - 1, -1):
            i = ins[k]
            if i[2] == "plain":
                live = (live & ~i[5]) | i[4]
            elif i[2] == "whole":
                live = 0
            elif i[2] == "br":
                cond, kind = i[3], i[4]
                if not cond and kind in ("call", "tail", "ret", "icall_lr", "icall_ctr"):
                    live = 0
                if kind == "icall_lr":
                    live |= LR
                if kind in ("icall_ctr", "jump_ctr"):
                    live |= CTR
                u, d = cond_ud(cond)
                live = (live & ~d) | u
        return live
    work = True
    while work:
        work = False
        for b in reversed(order):
            v = live_before(b)
            if v != live_in[b]:
                live_in[b] = v
                work = True

    # live after each conditional call (what must be read again)
    def live_after(b):
        v = 0
        for s in succ[b]:
            v |= live_in[s]
        return v

    def run(b, valid, dirty, out=None):
        """Walks through a block; returns the state at its end. With out: also writes the C text."""
        def say(x):
            if out is not None and x:
                out.append("    " + x)
        for k in range(b, bend[b]):
            i = ins[k]
            tag = f"/* {i[0]:08X} {i[1]:08X} */ "
            if i[2] == "skip":
                continue
            if i[2] == "plain":
                need = i[4] & ~valid
                say(tag + (_load(need) + " " if need else "") + i[3])
                valid |= i[4] | i[5]
                dirty |= i[5]
            elif i[2] == "whole":
                say(tag + (_flush(dirty) + " " if dirty else "") + i[3])
                valid = dirty = 0
            else:
                _, _, _, cond, kind, t, nxt = i
                u, d = cond_ud(cond)
                if kind == "icall_lr":
                    u |= LR
                if kind in ("icall_ctr", "jump_ctr"):
                    u |= CTR
                pre = _load(u & ~valid)
                valid |= u
                dirty |= d
                if out is None:
                    if kind in ("call", "icall_lr", "icall_ctr"):
                        if cond:
                            valid = dirty | (valid & live_after(b))
                        else:
                            valid = dirty = 0
                    continue
                c = _to_local(cond)
                if kind == "goto":
                    tb = block_at[t]
                    body = ""
                    v2, d2 = valid, dirty
                    if t <= i[0]:
                        keep = dirty | (valid & vin[tb])
                        body = (f"if (RT_DUE) {{ {_flush(dirty)} rt_irq_check(ctx); {_load(keep)} }} ")
                        v2 = keep
                    body += edge(v2, d2, tb) + f"goto L_{t:08X};"
                    say(tag + pre + (f" if ({c}) {{ {body} }}" if cond else f" {body}"))
                elif kind in ("call", "icall_lr", "icall_ctr"):
                    tgt = {"call": "", "icall_lr": "uint32_t t_ = lr; ", "icall_ctr": "uint32_t t_ = ctr; "}[kind]
                    do = tr.call(t) if kind == "call" else "call_indirect(ctx, t_);"
                    body = f"{tgt}{_flush(dirty & ~LR)} ctx->lr = 0x{nxt:08X}u; {do}"
                    if cond:
                        keep = dirty | (valid & live_after(b))
                        say(tag + pre + f" if ({c}) {{ {body} {_load(keep)} }}")
                        valid = keep
                    else:
                        say(tag + pre + f" {{ {body} }}")
                        valid = dirty = 0
                elif kind in ("ret", "tail"):
                    body = f"{_flush(dirty)} " + ("return;" if kind == "ret" else tr.call(t) + " return;")
                    say(tag + pre + (f" if ({c}) {{ {body} }}" if cond else f" {{ {body} }}"))
                else:                                 # jump_ctr
                    cases = ""
                    if tr.local_targets:
                        cases = "switch (ctr) { " + " ".join(
                            f"case 0x{x:08X}u: {edge(valid, dirty, block_at[x])}goto L_{x:08X};" for x in tr.local_targets) + " } "
                    body = f"{cases}{{ uint32_t t_ = ctr; {_flush(dirty)} call_indirect(ctx, t_); return; }}"
                    say(tag + pre + (f" if ({c}) {{ {body} }}" if cond else f" {{ {body} }}"))
        return valid, dirty

    # what is in the local variables at each block's start: everything some way in has ready and that is
    # still needed (the other ways read it on their way in), and everything changed but not written back
    vin = {b: 0 for b in order}
    din = {b: 0 for b in order}
    vin[END] = din[END] = 0

    def edge(valid, dirty, to):
        lost = dirty & ~vin[to]
        need = vin[to] & ~valid
        x = " ".join(p for p in (_flush(lost), _load(need)) if p)
        return x + " " if x else ""

    work = True
    while work:
        work = False
        for b in order:
            v, d = run(b, vin[b], din[b])
            for s in succ[b]:
                if s == END:
                    continue
                nv, nd = vin[s] | d | (v & live_in[s]), din[s] | d
                if nv != vin[s] or nd != din[s]:
                    vin[s], din[s] = nv, nd
                    work = True
    used = 0
    body = []
    if extra:
        body.append("    switch (entry) {")
        body += [f"    case 0x{t:08X}u: {edge(0, 0, block_at[t])}goto L_{t:08X};" for t in extra]
        body += ["    default: break;", "    }"]
    if vin[0]:
        body.append("    " + _load(vin[0]))
    for b in order:
        if ins[b][0] in labels:
            body.append(f"L_{ins[b][0]:08X}:;")
        v, d = run(b, vin[b], din[b], body)
        if bend[b] in succ[b]:                    # runs on into the next block
            x = edge(v, d, bend[b]).strip()
            if x:
                body.append("    " + x)
    if falls_off and tr.known(end):
        body.append(f"    {tr.name(end)}(ctx);  /* runs on into the next function */")
    names = set(re.findall(r"\b(?:[rfp]\d\d?|c\d|lr|ctr|xer)\b", re.sub(r"/\*.*?\*/|ctx->\w+", "", "\n".join(body))))
    decl = []
    for ty in ("uint32_t", "double", "uint8_t"):
        mine = [nm for nm, t in zip(_LNAME, _LTYPE) if t == ty and nm in names]
        if mine:
            decl.append(f"    {ty} {', '.join(mine)};")
    stats["total"] += sum(1 for i in ins if i[2] != "skip")
    stats["ok"] += sum(1 for i in ins if i[2] != "skip") - len(missing)
    for op in missing:
        stats["missing"][op] += 1
    return decl, body


# Five of this game's functions that the runtime watches: its look at the motion sensors (the gestures are
# added right after it) and the per-frame update of each saber lock screen.
GAME_HOOKS = {0x80203BEC: None, 0x8029D4CC: 1, 0x8029FD3C: 2, 0x802A10E8: 3, 0x802F8904: 4}


def hook_game(text, start, log=print):
    head = "void fn_%08X(CPUContext *ctx)\n{" % start
    kind = GAME_HOOKS[start]
    one = "void fn_%08X(CPUContext *ctx) { body_%08X(ctx, 0x%08Xu); }" % (start, start, start)
    if one in text and kind is not None:      # a function with more than one way in: watch the front door
        return text.replace(one, "void fn_%08X(CPUContext *ctx) { rt_lock_update(%d); body_%08X(ctx, 0x%08Xu); }" % (start, kind, start, start), 1)
    if head not in text:
        log("Note: couldn't watch function %08X (saber lock controls)" % start)
        return text
    text = text.replace(head, "static void game_%08X(CPUContext *ctx)\n{" % start, 1)
    kind = GAME_HOOKS[start]
    if kind is None:
        call = "uint32_t dev = ctx->r[3];\n    game_%08X(ctx);\n    rt_gestures(ctx, dev);" % start
    else:
        call = "rt_lock_update(%d);\n    game_%08X(ctx);" % (kind, start)
    return text + "void fn_%08X(CPUContext *ctx)\n{\n    %s\n}\n" % (start, call)


def emit_function(tr, start, end, sec, stats, extra=()):
    """extra: addresses inside this function that code pointers lead to. They
    become labels, and each gets its own fn_ entry that jumps straight there."""
    words = [(pc, struct.unpack_from(">I", sec.data, pc - sec.addr)[0]) for pc in range(start, end - 3, 4)]
    hle = None
    if start in tr.save_ctx:
        hle = "rt_save_context(ctx);  /* OSSaveContext, done by the runtime */"
    elif start in tr.load_ctx:
        hle = "rt_load_context(ctx);  /* OSLoadContext: switch thread / return from interrupt */"
    if hle:
        hle = f"void {tr.name(start)}(CPUContext *ctx)\n{{\n    TRACE_FN(0x{start:08X}u);\n    {hle}\n}}"
    if hle and not extra:
        stats["total"] += len(words)
        stats["ok"] += len(words)
        return hle + "\n"
    tr.local_targets = list(extra)
    labels = set(extra)
    for pc, w in words:
        op = w >> 26
        if op in (16, 18) and not w & 1:
            t = branch_target(pc, w)
            if start <= t < end:
                labels.add(t)
    better = emit_with_locals(tr, start, end, words, labels, extra, stats) if KEEP_IN_LOCALS else None
    if better:
        decl, body = better
        if extra:
            out = [f"static void body_{start:08X}{tr.suffix}(CPUContext *ctx, uint32_t entry)", "{", *decl, "    TRACE_FN(entry);"]
        else:
            out = [f"void {tr.name(start)}(CPUContext *ctx)", "{", *decl, f"    TRACE_FN(0x{start:08X}u);"]
        out += ["    RT_POLL(ctx);", *body]
    elif extra:
        out = [f"static void body_{start:08X}{tr.suffix}(CPUContext *ctx, uint32_t entry)", "{",
               "    TRACE_FN(entry);",
               "    RT_POLL(ctx);",
               "    switch (entry) {"]
        out += [f"    case 0x{t:08X}u: goto L_{t:08X};" for t in extra]
        out += ["    default: break;", "    }"]
    else:
        out = [f"void {tr.name(start)}(CPUContext *ctx)", "{", f"    TRACE_FN(0x{start:08X}u);", "    RT_POLL(ctx);"]
    ends = False
    for pc, w in () if better else words:
        if w == 0 and ends and pc not in labels:
            continue  # zero padding after a return: not code
        if pc in labels:
            out.append(f"L_{pc:08X}:;")
        code, ok, ends = tr.translate(pc, w, start, end)
        stats["total"] += 1
        if not ok:
            stats["missing"][w >> 26] += 1
            code = f'UNIMPLEMENTED(ctx, 0x{pc:08X}u, 0x{w:08X}u, "{code}");'
        else:
            stats["ok"] += 1
        if ok and any(k in code for k in ("MEM_", "mem_", "rt_psq", "rt_lswi", "rt_stswi")):
            code = f"g_pc = 0x{pc:08X}u; {code}"
        out.append(f"    /* {pc:08X} {w:08X} */ {code}")
    if not better and not ends and tr.known(end):
        out.append(f"    {tr.name(end)}(ctx);  /* runs on into the next function */")
    out.append("}")
    if extra:
        for t in (start, *extra):
            if t == start and hle:
                out.append(hle)   # the runtime does this one; the other entries keep their code
            else:
                out.append(f"void {tr.name(t)}(CPUContext *ctx) {{ body_{start:08X}{tr.suffix}(ctx, 0x{t:08X}u); }}")
    tr.local_targets = []
    return "\n".join(out) + "\n"


def write_file(path, text):
    """Write only if the content changed, so unchanged files keep their compiled copy."""
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            if fh.read() == text:
                return False
    except OSError:
        pass
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    return True


def fingerprint():
    """Changes whenever the translator or the runtime it writes changes.
    (marshal turns code into stable bytes; repr() of code would include memory
    addresses that differ on every start.)"""
    import hashlib
    import marshal
    import types
    h = hashlib.sha1()
    g = globals()
    for name in sorted(g):
        v = g[name]
        if name.startswith("__"):
            continue
        if isinstance(v, types.FunctionType):
            h.update(name.encode() + marshal.dumps(v.__code__))
        elif isinstance(v, type) and v.__module__ == __name__:
            for k in sorted(vars(v)):
                f = vars(v)[k]
                if isinstance(f, types.FunctionType):
                    h.update(k.encode() + marshal.dumps(f.__code__))
        elif isinstance(v, (str, dict, int, tuple, list)):
            h.update(name.encode() + repr(v).encode())
    return h.hexdigest()


def find_context_functions(funcs):
    """The OS's two thread-switch functions, recognised by their first moves:
    saving starts with stmw r13,0x34(r3) (registers into the thread's state
    block); loading has lmw r13,0x34(r3) and ends with rfi."""
    save, load = set(), set()
    for start, end, sec in funcs:
        ws = [struct.unpack_from(">I", sec.data, pc - sec.addr)[0] for pc in range(start, min(end, start + 0x400) - 3, 4)]
        if ws and ws[0] == 0xBDA30034 and 0x4C000064 not in ws:
            save.add(start)
        if 0xB9A30034 in ws and 0x4C000064 in ws:
            load.add(start)
    return save, load


class ModuleImage:
    """Code the game loaded while running, saved by the runtime. It is looked at
    both as code and as data (its pointer tables sit next to its code)."""

    def __init__(self, addr, data, tag):
        self.tag, self.entry = tag, addr
        self.sections = [Section("mod_" + tag, "text", addr, data), Section("mod_data_" + tag, "data", addr, data)]

    def text_sections(self):
        return self.sections[:1]


def module_plan(mod, extra):
    """Functions of one module: its start, the learned addresses inside it and
    every call target inside it."""
    sec = mod.sections[0]
    mod.entry = sec.addr
    funcs = find_functions(mod)
    starts = {f[0] for f in funcs}
    mine = [a for a in extra if sec.contains(a)]
    for a in mine:
        if a not in starts:   # learned addresses start their own function
            starts.add(a)
    local = sorted(starts)
    funcs = [(st, local[i + 1] if i + 1 < len(local) else sec.end, sec) for i, st in enumerate(local)]
    inner = find_code_pointers(mod, funcs, mine + after_the_end(sec, True))
    entries = sorted(starts | {t for ts in inner.values() for t in ts})
    return funcs, inner, entries


def write_output(dol, outdir, per_file=400, log=print, extra=(), progress=None, modules=()):
    """modules: (address, bytes, tag) for code the game loaded while running."""
    newer = newer_self(log)
    if newer:
        return newer.write_output(dol, outdir, per_file, log, extra, progress, modules)
    os.makedirs(outdir, exist_ok=True)
    funcs = find_functions(dol)
    inner = find_code_pointers(dol, funcs, extra)
    entries = sorted({f[0] for f in funcs} | {t for ts in inner.values() for t in ts})
    mods = []
    for addr, data, tag in modules:
        m = ModuleImage(addr, data, tag)
        mods.append((m, *module_plan(m, extra)))
    save_ctx, load_ctx = find_context_functions(funcs)
    if save_ctx or load_ctx:
        log("Thread switching:    save state at " + (", ".join(f"{a:08X}" for a in sorted(save_ctx)) or "-")
            + "; load state at " + (", ".join(f"{a:08X}" for a in sorted(load_ctx)) or "-"))
    tr = Translator(set(entries), save_ctx, load_ctx)
    stats = {"total": 0, "ok": 0, "missing": collections.Counter()}
    files = {"runtime.h": RUNTIME_H, "runtime_main.c": RUNTIME_MAIN_C.replace("@@SELF_SUM@@", "%08X" % SELF_SUM).replace("@@GPU_API@@", GPU_API),
             "recomp_gpu.c": GPU_C.replace("@@GPU_API@@", GPU_API)}

    funcs_h = ['#pragma once\n#include "runtime.h"\n\n'
               'void rt_gestures(CPUContext *ctx, uint32_t dev);\nvoid rt_lock_update(int kind);\n']
    funcs_h += [f"void fn_{start:08X}(CPUContext *ctx);\n" for start in entries]
    table = [(start, f"fn_{start:08X}", -1) for start in entries]
    chk = []
    for m, mfuncs, minner, mentries in mods:
        sec = m.sections[0]
        for start in mentries:
            nm = f"fn_{start:08X}_{m.tag}"
            funcs_h.append(f"void {nm}(CPUContext *ctx);\n")
            off = start - sec.addr
            words = [struct.unpack_from(">I", sec.data, off + 4 * i)[0] if off + 4 * i + 4 <= len(sec.data) else 0
                     for i in range(4)]
            table.append((start, nm, len(chk)))
            chk += words
    files["funcs.h"] = "".join(funcs_h)
    table.sort(key=lambda e: (e[0], e[2]))

    disp = ['#include <stdio.h>\n#include <stdlib.h>\n#include "funcs.h"\n\n',
            "typedef struct { uint32_t addr; void (*fn)(CPUContext *); int32_t chk; } FuncEntry;\n\n",
            "static const FuncEntry g_funcs[] = {\n"]
    disp += [f"    {{0x{a:08X}u, {nm}, {c}}},\n" for a, nm, c in table]
    disp += ["};\n\n", "static const uint32_t g_chk[] = {\n"]
    disp += ["    " + ", ".join(f"0x{w:08X}u" for w in chk[i:i + 8]) + ",\n" for i in range(0, len(chk), 8)]
    disp += ["    0\n};\n\n", "const uint32_t g_text[][2] = {\n"]
    disp += [f"    {{0x{s.addr:08X}u, 0x{s.end:08X}u}},\n" for s in dol.text_sections()]
    disp += ["};\n", f"const unsigned g_text_n = {len(dol.text_sections())}u;\n",
             f"const uint32_t g_entry_point = 0x{dol.entry:08X}u;\n",
             f"const uint32_t g_func_count = {len(table)}u;\n\n", DISPATCH_C]
    files["dispatch.c"] = "".join(disp)

    probe = dol.text_sections()
    def word(a):
        for s_ in probe:
            if s_.addr <= a < s_.end - 3:
                return struct.unpack_from(">I", s_.data, a - s_.addr)[0]
        return 0
    ours = word(0x80203C74) == 0xC0030228 and word(0x80203C8C) == 0xD003022C   # this game's gesture list
    jobs = [(None, f) for f in funcs] + [(m, f) for m, mfuncs, _, _ in mods for f in mfuncs]
    minfo = {id(m): (mi, set(me)) for m, _, mi, me in mods}
    total = (len(jobs) + per_file - 1) // per_file
    for n in range(0, len(jobs), per_file):
        parts = ['#include "funcs.h"\n\n']
        for m, (start, end, sec) in jobs[n:n + per_file]:
            if m is None:
                tr.suffix, tr.region, tr.region_starts = "", None, set()
                ex = inner.get(start, ())
            else:
                mi, me = minfo[id(m)]
                tr.suffix, tr.region, tr.region_starts = "_" + m.tag, (sec.addr, sec.end), me
                ex = mi.get(start, ())
            text = emit_function(tr, start, end, sec, stats, ex)
            if m is None and start in GAME_HOOKS and ours:
                text = hook_game(text, start, log)
            parts.append(text)
            parts.append("\n")
        tr.suffix, tr.region, tr.region_starts = "", None, set()
        files[f"recomp_{n // per_file:03d}.c"] = "".join(parts)
        if progress:
            progress(n // per_file + 1, total)

    changed = sum(write_file(os.path.join(outdir, name), text) for name, text in files.items())
    for name in os.listdir(outdir):   # old pieces from a bigger earlier run would clash when linking
        if name.startswith("recomp_") and name.endswith(".c") and name not in files:
            os.remove(os.path.join(outdir, name))

    pct = 100.0 * stats["ok"] / max(stats["total"], 1)
    log(f"Functions found:     {len(funcs)}"
        + (f" (plus {sum(len(x[1]) for x in mods)} in {len(mods)} module(s) the game loaded while running)" if mods else ""))
    log(f"Entered by pointer:  {len(entries) - len(funcs)} more entry points (callbacks, switch tables)")
    log(f"Instructions:        {stats['total']}")
    log(f"Translated to C:     {stats['ok']} ({pct:.1f}%)")
    if stats["missing"]:
        log("Most common instructions not translated yet (by opcode):")
        for op, count in stats["missing"].most_common(8):
            log(f"    opcode {op:2d}: {count}")
    log(f"C files: {len(files)}, changed this time: {changed}  ({os.path.abspath(outdir)})")
    return stats


def print_info(dol, log=print):
    log(f"Entry point: {dol.entry:08X}")
    log(f"BSS:         {dol.bss_addr:08X} ({dol.bss_size} bytes)")
    for s in dol.sections:
        log(f"  {s.name:6s} {s.addr:08X}-{s.end:08X}  {len(s.data):9d} bytes")

# ------------------------------------------------------------------ C support files

RUNTIME_H = r"""#pragma once
/* Support code for the generated C. runtime_main.c provides the memory,
   the hardware log and the stop report. */
#include <stdint.h>
#include <string.h>
#include <math.h>
#include <setjmp.h>
#include <immintrin.h>
#include <math.h>

typedef struct CPUContext {
    uint32_t r[32];   /* general registers */
    double   f[32];   /* floating-point registers (paired singles: first half) */
    double   ps1[32]; /* paired singles: second half */
    uint8_t  cr[8];   /* condition register fields */
    uint32_t lr, ctr, xer, msr;
} CPUContext;

/* ---- provided by runtime_main.c ---- */
uint32_t rt_hw_read(uint32_t addr, int bits);
void rt_hw_write(uint32_t addr, uint32_t value, int bits);
uint32_t rt_mfspr(CPUContext *ctx, int spr);
void rt_mtspr(CPUContext *ctx, int spr, uint32_t value);
uint32_t rt_mftb(int which);
void rt_syscall(CPUContext *ctx);
uint32_t rt_rfi(CPUContext *ctx);
/* Interrupts come in at safe points: function starts and loop jumps. */
extern volatile int g_irq_pending;
extern int g_poll_count;
void rt_irq_check(CPUContext *ctx);
/* Pending interrupt, or time to look at the clock (video frames, timer). */
#define RT_POLL(ctx) do { if (g_irq_pending | (--g_poll_count < 0)) rt_irq_check(ctx); } while (0)
/* Threads: saving a thread's state marks the spot; loading it comes back there. */
void *rt_savepoint(CPUContext *ctx, uint32_t context_addr, uint32_t resume_pc);
/* Windows' own setjmp, without stack unwinding (fast, and safe across fibers;
   __builtin_setjmp gives wrong results on Windows). */
#define RT_SETJMP(b) _setjmp(*(jmp_buf *)(b), NULL)
void rt_save_context(CPUContext *ctx);
void rt_load_context(CPUContext *ctx);
int rt_has_function(uint32_t addr);
void rt_psq_load_int(CPUContext *ctx, int fd, uint32_t ea, int w, int i);
void rt_psq_store_int(CPUContext *ctx, int fs, uint32_t ea, int w, int i);
extern uint32_t g_spr[1024];
void rt_unimplemented(CPUContext *ctx, uint32_t pc, uint32_t word, const char *what);
#define TRACE_N 256u
extern uint32_t g_trace[TRACE_N], g_trace_sp[TRACE_N];   /* function, and the stack pointer it started with */
extern uint8_t mem1[];
void rt_sp_odd(CPUContext *ctx, uint32_t fn);
void rt_sp_load(CPUContext *ctx, uint32_t pc);
extern uint32_t g_pc;           /* address of the last memory instruction, for reports */
extern uint32_t g_trace_pos;
extern uint8_t g_seen[];

/* Every function notes itself: the last 256 for the report, and a bit per address to count
   how much of the game's code has run. It also looks at the game's stack: the word at the
   stack pointer is the link to the caller's part and must be an address itself. */
extern volatile uint32_t g_watch_lo, g_watch_len;         /* names of screens: who gets them? (native_screens.txt) */
void rt_watch(CPUContext *ctx, uint32_t fn);
static inline void rt_trace(CPUContext *ctx, uint32_t a)
{
    uint32_t wl = g_watch_lo, wn = g_watch_len;
    if (__builtin_expect((ctx->r[3] - wl < wn) | (ctx->r[4] - wl < wn) | (ctx->r[5] - wl < wn) | (ctx->r[6] - wl < wn), 0)) rt_watch(ctx, a);
    uint32_t k = g_trace_pos++ & (TRACE_N - 1u), sp = ctx->r[1], o = sp - 0x80000000u;
    g_trace[k] = a; g_trace_sp[k] = sp;
    g_seen[(a & 0x01FFFFFFu) >> 5] |= (uint8_t)(1u << ((a >> 2) & 7));
    if (o < 0x01800000u && mem1[o] - 0x80u < 0x20u) return;
    rt_sp_odd(ctx, a);
}
#define TRACE_FN(a) rt_trace(ctx, a)
#define UNIMPLEMENTED(ctx, pc, w, what) rt_unimplemented(ctx, pc, w, what)
/* 0xCC000000-0xCDFFFFFF is the Wii's hardware, not memory. */
#define IS_HW(a) (((a) & 0xFE000000u) == 0xCC000000u)

#define CR_LT 8
#define CR_GT 4
#define CR_EQ 2
#define CR_SO 1
#define CR_GET(ctx, bit) (((ctx)->cr[(bit) >> 2] >> (3 - ((bit) & 3))) & 1)
#define CR_SET(ctx, bit, v) ((ctx)->cr[(bit) >> 2] = (uint8_t)(((ctx)->cr[(bit) >> 2] \
    & ~(1u << (3 - ((bit) & 3)))) | (((unsigned)(v) & 1u) << (3 - ((bit) & 3)))))

uint8_t *mem_ptr(uint32_t addr);
void call_indirect(CPUContext *ctx, uint32_t addr);
void rt_missing_function(CPUContext *ctx, uint32_t addr);
extern const uint32_t g_text[][2];
extern const unsigned g_text_n;

static inline uint32_t CR_PACK(const CPUContext *c) {
    uint32_t v = 0;
    for (int i = 0; i < 8; i++) v = (v << 4) | c->cr[i];
    return v;
}
/* Most of what the game touches is in the first 24 MB: straight there. Everything else (the
   second memory, the hardware, the locked cache, bad addresses) is sorted out by the runtime. */
uint32_t rt_far_read(uint32_t a, int bits);
void rt_far_write(uint32_t a, uint32_t v, int bits);
#define RT_NEAR(a) __builtin_expect(((a) & 0x3FFFFFFFu) < 0x01800000u, 1)
#define RT_M1(a) (mem1 + ((a) & 0x3FFFFFFFu))
static inline uint8_t MEM_READ8(uint32_t a) { return RT_NEAR(a) ? *RT_M1(a) : (uint8_t)rt_far_read(a, 8); }
static inline uint16_t MEM_READ16(uint32_t a) {
    if (RT_NEAR(a)) { uint16_t v; memcpy(&v, RT_M1(a), 2); return __builtin_bswap16(v); }
    return (uint16_t)rt_far_read(a, 16);
}
static inline uint32_t MEM_READ32(uint32_t a) {
    if (RT_NEAR(a)) { uint32_t v; memcpy(&v, RT_M1(a), 4); return __builtin_bswap32(v); }
    return rt_far_read(a, 32);
}
static inline void MEM_WRITE8(uint32_t a, uint32_t v) { if (RT_NEAR(a)) *RT_M1(a) = (uint8_t)v; else rt_far_write(a, v, 8); }
static inline void MEM_WRITE16(uint32_t a, uint32_t v) {
    if (RT_NEAR(a)) { uint16_t b = __builtin_bswap16((uint16_t)v); memcpy(RT_M1(a), &b, 2); } else rt_far_write(a, v, 16);
}
static inline void MEM_WRITE32(uint32_t a, uint32_t v) {
    if (RT_NEAR(a)) { uint32_t b = __builtin_bswap32(v); memcpy(RT_M1(a), &b, 4); } else rt_far_write(a, v, 32);
}
#ifdef NAN_SAME                                           /* (for tests) "not a number" always looks the same in memory */
#define NAN_FIX(d) ((d) != (d) ? (double)__builtin_nanf("") : (d))
#else
#define NAN_FIX(d) (d)
#endif
static inline double mem_read_f32(uint32_t a) { uint32_t v = MEM_READ32(a); float f; memcpy(&f, &v, 4); return f; }
static inline double mem_read_f64(uint32_t a) {
    uint64_t v = (uint64_t)MEM_READ32(a) << 32 | MEM_READ32(a + 4); double d; memcpy(&d, &v, 8); return d;
}
static inline void mem_write_f32(uint32_t a, double d) { float f = (float)NAN_FIX(d); uint32_t v; memcpy(&v, &f, 4); MEM_WRITE32(a, v); }
static inline void mem_write_f64(uint32_t a, double d) {
    d = NAN_FIX(d); uint64_t v; memcpy(&v, &d, 8); MEM_WRITE32(a, (uint32_t)(v >> 32)); MEM_WRITE32(a + 4, (uint32_t)v);
}
/* psq_l / psq_st: nearly always plain floats (types 0-3 in the GQR register) */
static inline void rt_psq_load(CPUContext *ctx, int fd, uint32_t ea, int w, int i) {
    if (g_spr[912 + i] & 0x40000u) { rt_psq_load_int(ctx, fd, ea, w, i); return; }
    double v0 = mem_read_f32(ea), v1 = w ? 1.0 : mem_read_f32(ea + 4);
    ctx->f[fd] = v0; ctx->ps1[fd] = v1;
}
static inline void rt_psq_store(CPUContext *ctx, int fs, uint32_t ea, int w, int i) {
    if (g_spr[912 + i] & 4u) { rt_psq_store_int(ctx, fs, ea, w, i); return; }
    mem_write_f32(ea, ctx->f[fs]);
    if (!w) mem_write_f32(ea + 4, ctx->ps1[fs]);
}
/* The same for the translated code: only an access outside the first memory notes where it is (g_pc). */
static inline uint8_t P_MEM_READ8(uint32_t pc, uint32_t a) { if (RT_NEAR(a)) return *RT_M1(a); g_pc = pc; return (uint8_t)rt_far_read(a, 8); }
static inline uint16_t P_MEM_READ16(uint32_t pc, uint32_t a) {
    if (RT_NEAR(a)) { uint16_t v; memcpy(&v, RT_M1(a), 2); return __builtin_bswap16(v); }
    g_pc = pc; return (uint16_t)rt_far_read(a, 16);
}
static inline uint32_t P_MEM_READ32(uint32_t pc, uint32_t a) {
    if (RT_NEAR(a)) { uint32_t v; memcpy(&v, RT_M1(a), 4); return __builtin_bswap32(v); }
    g_pc = pc; return rt_far_read(a, 32);
}
static inline void P_MEM_WRITE8(uint32_t pc, uint32_t a, uint32_t v) { if (RT_NEAR(a)) *RT_M1(a) = (uint8_t)v; else { g_pc = pc; rt_far_write(a, v, 8); } }
static inline void P_MEM_WRITE16(uint32_t pc, uint32_t a, uint32_t v) {
    if (RT_NEAR(a)) { uint16_t b = __builtin_bswap16((uint16_t)v); memcpy(RT_M1(a), &b, 2); } else { g_pc = pc; rt_far_write(a, v, 16); }
}
static inline void P_MEM_WRITE32(uint32_t pc, uint32_t a, uint32_t v) {
    if (RT_NEAR(a)) { uint32_t b = __builtin_bswap32(v); memcpy(RT_M1(a), &b, 4); } else { g_pc = pc; rt_far_write(a, v, 32); }
}
static inline double P_mem_read_f32(uint32_t pc, uint32_t a) { uint32_t v = P_MEM_READ32(pc, a); float f; memcpy(&f, &v, 4); return f; }
static inline double P_mem_read_f64(uint32_t pc, uint32_t a) {
    uint64_t v = (uint64_t)P_MEM_READ32(pc, a) << 32 | P_MEM_READ32(pc, a + 4); double d; memcpy(&d, &v, 8); return d;
}
static inline void P_mem_write_f32(uint32_t pc, uint32_t a, double d) { float f = (float)NAN_FIX(d); uint32_t v; memcpy(&v, &f, 4); P_MEM_WRITE32(pc, a, v); }
static inline void P_mem_write_f64(uint32_t pc, uint32_t a, double d) {
    d = NAN_FIX(d); uint64_t v; memcpy(&v, &d, 8); P_MEM_WRITE32(pc, a, (uint32_t)(v >> 32)); P_MEM_WRITE32(pc, a + 4, (uint32_t)v);
}
float rt_psq_get_int(uint32_t ea, int w, int i, float *second);
void rt_psq_put_int(uint32_t ea, int w, int i, double a, double b);
static inline float psq_get(uint32_t pc, int i, uint32_t ea, int w, float *second) {   /* (bytes and shorts fit a float exactly) */
    if (__builtin_expect(g_spr[912 + i] & 0x40000u, 0)) { g_pc = pc; return rt_psq_get_int(ea, w, i, second); }
    float v = (float)P_mem_read_f32(pc, ea);
    *second = w ? 1.0f : (float)P_mem_read_f32(pc, ea + 4);
    return v;
}
static inline void psq_put(uint32_t pc, int i, uint32_t ea, int w, double a, double b) {
    if (__builtin_expect(g_spr[912 + i] & 4u, 0)) { g_pc = pc; rt_psq_put_int(ea, w, i, a, b); return; }
    P_mem_write_f32(pc, ea, a);
    if (!w) P_mem_write_f32(pc, ea + 4, b);
}
/* Multiply-add in single precision. The plain ones calculate in double precision and round at the end; the _F
   ones are for values that are singles themselves: one step, rounded once, like the Wii's processor. */
#ifdef FMA_OLD_WAY                                        /* (for comparing) */
#define FMA_F(a, c, b) ((float)((double)(float)(a) * (double)(float)(c) + (double)(float)(b)))
#else
static inline float FMA_F(float a, float c, float b) { return _mm_cvtss_f32(_mm_fmadd_ss(_mm_set_ss(a), _mm_set_ss(c), _mm_set_ss(b))); }
#endif
#define MADDS(a, c, b) ((double)(float)((a) * (c) + (b)))
#define MSUBS(a, c, b) ((double)(float)((a) * (c) - (b)))
#define NMADDS(a, c, b) ((double)(float)(-((a) * (c) + (b))))
#define NMSUBS(a, c, b) ((double)(float)(-((a) * (c) - (b))))
#define MADDS_F(a, c, b) ((double)FMA_F((float)(a), (float)(c), (float)(b)))
#define MSUBS_F(a, c, b) ((double)FMA_F((float)(a), (float)(c), -(float)(b)))
#define NMADDS_F(a, c, b) (-(double)FMA_F((float)(a), (float)(c), (float)(b)))
#define NMSUBS_F(a, c, b) (-(double)FMA_F((float)(a), (float)(c), -(float)(b)))
#define RT_DUE __builtin_expect(g_irq_pending | (--g_poll_count < 0), 0)
#define CR_WITH(c, sh, v) ((uint8_t)(((c) & ~(1u << (sh))) | (((unsigned)(v) & 1u) << (sh))))
static inline void mem_clear(uint32_t a, uint32_t n) { for (uint32_t i = 0; i < n; i++) MEM_WRITE8(a + i, 0); }
static inline uint8_t cmp_s(int32_t a, int32_t b) { return a < b ? CR_LT : a > b ? CR_GT : CR_EQ; }
static inline uint8_t cmp_u(uint32_t a, uint32_t b) { return a < b ? CR_LT : a > b ? CR_GT : CR_EQ; }
static inline uint8_t fcmp(double a, double b) { return a < b ? CR_LT : a > b ? CR_GT : a == b ? CR_EQ : CR_SO; }
static inline uint32_t div_s(uint32_t a, uint32_t b) { return !b ? 0 : b == 0xFFFFFFFFu ? 0u - a : (uint32_t)((int32_t)a / (int32_t)b); }   /* (-2^31 / -1 would crash a PC) */
static inline double bits_to_double(uint64_t v) { double d; memcpy(&d, &v, 8); return d; }
static inline uint64_t double_bits(double d) { uint64_t v; memcpy(&v, &d, 8); return v; }
static inline uint32_t bswap32(uint32_t v) { return v >> 24 | (v >> 8 & 0xFF00u) | (v << 8 & 0xFF0000u) | v << 24; }
static inline uint32_t bswap16(uint32_t v) { return ((v >> 8) & 0xFF) | ((v & 0xFF) << 8); }

/* Carry flag (XER[CA]): used for 64-bit maths done in two 32-bit halves. */
#define XER_CA 0x20000000u
static inline uint32_t get_ca(const CPUContext *c) { return (c->xer >> 29) & 1u; }
static inline void set_ca(CPUContext *c, uint32_t ca) { c->xer = (c->xer & ~XER_CA) | (ca ? XER_CA : 0u); }
static inline uint32_t add_carry(CPUContext *c, uint32_t a, uint32_t b, uint32_t cin) {
    uint64_t sum = (uint64_t)a + b + cin; set_ca(c, (uint32_t)(sum >> 32)); return (uint32_t)sum;
}
/* Arithmetic shift right; carry = negative and some 1 bits were shifted out. */
static inline uint32_t sra_carry(CPUContext *c, uint32_t v, uint32_t n) {
    if (n >= 32) { set_ca(c, v >> 31); return (int32_t)v < 0 ? 0xFFFFFFFFu : 0u; }
    set_ca(c, ((int32_t)v < 0) && n && (v & ((1u << n) - 1u)));
    return (uint32_t)((int32_t)v >> n);
}
static inline uint32_t add_carry_x(uint32_t *x, uint32_t a, uint32_t b, uint32_t cin) {
    uint64_t sum = (uint64_t)a + b + cin; *x = (*x & ~XER_CA) | (sum >> 32 ? XER_CA : 0u); return (uint32_t)sum;
}
static inline uint32_t sra_carry_x(uint32_t *x, uint32_t v, uint32_t n) {
    const uint32_t ca = n >= 32 ? v >> 31 : ((int32_t)v < 0) && n && (v & ((1u << n) - 1u));
    *x = (*x & ~XER_CA) | (ca ? XER_CA : 0u);
    return n >= 32 ? ((int32_t)v < 0 ? 0xFFFFFFFFu : 0u) : (uint32_t)((int32_t)v >> n);
}
void rt_lswi(CPUContext *ctx, int rd, uint32_t ea, int n);
void rt_stswi(CPUContext *ctx, int rs, uint32_t ea, int n);
static inline double fctiw_from(double v, int round_nearest) {
    if (v != v) return bits_to_double(0xFFF8000080000000ull);
    if (round_nearest) v = nearbyint(v);
    int32_t i = v >= 2147483647.0 ? INT32_MAX : v <= -2147483648.0 ? INT32_MIN : (int32_t)v;
    return bits_to_double(0xFFF8000000000000ull | (uint32_t)i);
}
static inline double fctiw(double v) { return fctiw_from(v, 1); }
static inline double fctiwz(double v) { return fctiw_from(v, 0); }
static inline uint32_t rotl32(uint32_t v, unsigned n) { n &= 31; return n ? (v << n) | (v >> (32 - n)) : v; }
static inline uint32_t clz32(uint32_t v) { uint32_t n = 0; if (!v) return 32; while (!(v & 0x80000000u)) { v <<= 1; n++; } return n; }
"""

DISPATCH_C = r"""/* Jumps through function pointers (bctrl, blrl) land here: look the
   address up in the sorted table above and call the matching C function. */
/* Code the game loaded while running can be replaced by other code at the
   same address, so those functions are only used if their first words
   still match what was translated. */
static int func_matches(const FuncEntry *e)
{
    if (e->chk < 0) return 1;
    for (int i = 0; i < 4; i++) if (MEM_READ32(e->addr + 4u * (uint32_t)i) != g_chk[e->chk + i]) return 0;
    return 1;
}

void call_indirect(CPUContext *ctx, uint32_t addr)
{
    size_t lo = 0, hi = sizeof g_funcs / sizeof g_funcs[0];
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        if (g_funcs[mid].addr == addr) {
            while (mid > 0 && g_funcs[mid - 1].addr == addr) mid--;
            for (; mid < sizeof g_funcs / sizeof g_funcs[0] && g_funcs[mid].addr == addr; mid++)
                if (func_matches(&g_funcs[mid])) { g_funcs[mid].fn(ctx); return; }
            break;
        }
        if (g_funcs[mid].addr < addr) lo = mid + 1; else hi = mid;
    }
    rt_missing_function(ctx, addr);
}

/* Which game function's code is closest before this place in the program? (for the crash report) */
uint32_t rt_nearest_function(const void *at, uintptr_t *off)
{
    uint32_t best = 0;
    *off = ~(uintptr_t)0;
    for (size_t i = 0; i < sizeof g_funcs / sizeof g_funcs[0]; i++) {
        uintptr_t d = (uintptr_t)at - (uintptr_t)g_funcs[i].fn;
        if ((uintptr_t)at >= (uintptr_t)g_funcs[i].fn && d < *off) { *off = d; best = g_funcs[i].addr; }
    }
    return best;
}

int rt_has_function(uint32_t addr)
{
    size_t lo = 0, hi = sizeof g_funcs / sizeof g_funcs[0];
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        if (g_funcs[mid].addr == addr) return 1;
        if (g_funcs[mid].addr < addr) lo = mid + 1; else hi = mid;
    }
    return 0;
}
"""

def self_fingerprint():
    """FNV-1a over this translator's file: the game checks the update folder against it."""
    h = 0x811C9DC5
    try:
        with open(os.path.abspath(__file__), "rb") as f:
            for b in f.read():
                h = ((h ^ b) * 0x01000193) & 0xFFFFFFFF
    except OSError:
        return 0
    return h


SELF_SUM = self_fingerprint()   # taken when this code was loaded: the file may be replaced later


def newer_self(log=print):
    """The launcher keeps one loaded translator through all its rebuild rounds. If the file was
    replaced since then, load the new one (None: no newer one, or it doesn't load)."""
    if self_fingerprint() in (0, SELF_SUM):
        return None
    import importlib.util
    try:
        spec = importlib.util.spec_from_file_location("dol2c_newer", os.path.abspath(__file__))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.write_output, mod.Dol
    except Exception as e:
        log(f"A newer translator is there but doesn't load ({type(e).__name__}: {e}); using the previous one.")
        return None
    log("A newer translator arrived: using it from this build on.")
    return mod


GPU_API = r"""/* ---- drawing with the graphics card: the few calls between the runtime and recomp_gpu.c ---- */
typedef struct {                                          /* what one draw needs to know; goes to the card as it is */
    float vp0[4], vp1[4];                                 /* width, height, x, y of the view; depth range */
    int32_t m0[4], m1[4];                                 /* stages, alpha test; references, fixed alpha */
    int32_t reg[4][4];                                    /* the colour registers at the start */
    float ts[8][4];                                       /* per texture: part of the picture that is used */
    int32_t st[32][4];                                    /* two rows per colour stage */
} GpuDraw;
typedef struct { void *view; int wrap_s, wrap_t, smooth, mips; } GpuTex;
typedef struct { uint32_t dst; int x0, y0, w, h, W, H, half, fmt, pixfmt, inten, filt[3]; float gamma; } GpuCopy;
extern int gpu_chip;                                      /* 1: the Intel chip (and no other), 0: a card with its own memory */
int gpu_suits(unsigned vendor, unsigned flags, unsigned long long own_mem, int chip);   /* 0: not this one; more is better */
extern int gpu_soft;                                      /* 1: Windows' own software renderer instead of a card (for tests) */
int gpu_start(int scale, char *note, size_t n);           /* 1: the card is ready; note: its name, or why not */
int gpu_begin(int nv, int ntri, void **verts, uint32_t **index);   /* places for this picture's points and triangles */
void gpu_ready(void);                                     /* ... they are filled */
void gpu_state(const GpuDraw *d, const GpuTex *tex, int blend, int depth, const int *box);
void gpu_draw(int first_tri, int n);
void gpu_clear(int x0, int y0, int w, int h, uint32_t colour, uint32_t keep, int depth_too, uint32_t z);
void gpu_copy(const GpuCopy *c);
void *gpu_copied(uint32_t at, int *W, int *H, int *fmt);  /* the picture that was copied to this address */
void *gpu_tex_find(uint64_t key);
void *gpu_tex_make(uint64_t key, int w, int h, const uint32_t *px);
int gpu_show(int x0, int y0, int w, int h, uint32_t *small, int bw, int bh, uint32_t *big);   /* 0: the card is gone */
int gpu_peek(uint32_t *colour, uint32_t *z);              /* (for tests) */
extern unsigned long long gpu_made, gpu_bytes;
"""

GPU_C = r"""/* recomp_gpu.c - draws the recorded pictures with the graphics card (Direct3D 11; generated by dol2c).
   The runtime hands over the same list of jobs that its own drawing threads work through. One
   big pixel program follows the Wii chip's colour stages with whole numbers, so nothing has to
   be built while the game runs. If anything is missing here, the runtime draws by itself. */
#include <stdint.h>
#include <stddef.h>
@@GPU_API@@
unsigned long long gpu_made, gpu_bytes;
int gpu_soft, gpu_chip;
int gpu_suits(unsigned vendor, unsigned flags, unsigned long long own_mem, int chip)
{
    if (flags & 2) return 0;                              /* Windows' software renderer */
    if (chip) return vendor == 0x8086;
    return own_mem > 1ull << 30 ? vendor == 0x10DE ? 2 : vendor == 0x1002 : 0;
}
#if defined(__has_include)
#if __has_include(<d3d11.h>) && __has_include(<d3dcompiler.h>)
#define GPU_HAVE 1
#endif
#endif
#ifndef GPU_HAVE
#include <stdio.h>
int gpu_start(int scale, char *note, size_t n) { snprintf(note, n, "built without the DirectX headers"); return 0; }
int gpu_begin(int nv, int ntri, void **verts, uint32_t **index) { return 0; }
void gpu_ready(void) {}
void gpu_state(const GpuDraw *d, const GpuTex *tex, int blend, int depth, const int *box) {}
void gpu_draw(int first_tri, int n) {}
void gpu_clear(int x0, int y0, int w, int h, uint32_t colour, uint32_t keep, int depth_too, uint32_t z) {}
void gpu_copy(const GpuCopy *c) {}
void *gpu_copied(uint32_t at, int *W, int *H, int *fmt) { return NULL; }
void *gpu_tex_find(uint64_t key) { return NULL; }
void *gpu_tex_make(uint64_t key, int w, int h, const uint32_t *px) { return NULL; }
int gpu_show(int x0, int y0, int w, int h, uint32_t *small_px, int bw, int bh, uint32_t *big) { return 0; }
int gpu_peek(uint32_t *colour, uint32_t *z) { return 0; }
#else
#define COBJMACROS
#define INITGUID
#include <windows.h>
#include <d3d11.h>
#include <dxgi.h>
#include <d3dcompiler.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define EW 640
#define EH 528
#define VERT 148                                          /* one point: place 4, colours 2 x 4, texture places 8 x 3, a mark */
static const char hlsl_draw[] =
"cbuffer C : register(b0) { float4 vp0, vp1; int4 m0, m1; int4 reg[4]; float4 ts[8]; int4 st[32]; };\n"
"struct VI { float4 p:P; float4 c0:C0; float4 c1:C1; float3 t0:T0; float3 t1:T1; float3 t2:T2; float3 t3:T3; float3 t4:T4; float3 t5:T5; float3 t6:T6; float3 t7:T7; };\n"
"struct VO { float4 p:SV_Position; float4 c0:C0; float4 c1:C1; float3 t0:T0; float3 t1:T1; float3 t2:T2; float3 t3:T3; float3 t4:T4; float3 t5:T5; float3 t6:T6; float3 t7:T7; };\n"
"VO vs(VI v) { VO o; float w = v.p.w; float sx = v.p.x * vp0.x + vp0.z * w, sy = v.p.y * vp0.y + vp0.w * w;\n"
" o.p = float4(sx * (2.0 / 640.0) - w, w - sy * (2.0 / 528.0), (v.p.z * vp1.x + vp1.y * w) / 16777215.0, w);\n"
" o.c0 = v.c0; o.c1 = v.c1; o.t0 = v.t0; o.t1 = v.t1; o.t2 = v.t2; o.t3 = v.t3; o.t4 = v.t4; o.t5 = v.t5; o.t6 = v.t6; o.t7 = v.t7; return o; }\n"
"Texture2D T0:register(t0); Texture2D T1:register(t1); Texture2D T2:register(t2); Texture2D T3:register(t3); Texture2D T4:register(t4); Texture2D T5:register(t5); Texture2D T6:register(t6); Texture2D T7:register(t7);\n"
"SamplerState S0:register(s0); SamplerState S1:register(s1); SamplerState S2:register(s2); SamplerState S3:register(s3); SamplerState S4:register(s4); SamplerState S5:register(s5); SamplerState S6:register(s6); SamplerState S7:register(s7);\n"
"float4 tx(int m, float2 u, float2 a, float2 b) { u *= ts[m].xy; a *= ts[m].xy; b *= ts[m].xy; [branch] switch (m) {\n"
" case 0: return T0.SampleGrad(S0, u, a, b); case 1: return T1.SampleGrad(S1, u, a, b); case 2: return T2.SampleGrad(S2, u, a, b); case 3: return T3.SampleGrad(S3, u, a, b);\n"
" case 4: return T4.SampleGrad(S4, u, a, b); case 5: return T5.SampleGrad(S5, u, a, b); case 6: return T6.SampleGrad(S6, u, a, b); default: return T7.SampleGrad(S7, u, a, b); } }\n"
"int4 fin(int4 v, int clampit) { return clampit ? clamp(v, 0, 255) : clamp(v, -1024, 1023); }\n"
"int4 tev(int4 a, int4 b, int4 c, int4 d, int bias, int sub, int scale, int clampit) { a &= 255; b &= 255; c &= 255; c += c >> 7;\n"
" int4 l = (a * (256 - c) + b * c) >> 8; int4 v = sub ? d - l : d + l; v += bias == 1 ? 128 : bias == 2 ? -128 : 0;\n"
" v = scale == 1 ? v * 2 : scale == 2 ? v * 4 : scale == 3 ? (v + (v < 0 ? 1 : 0)) >> 1 : v; return fin(v, clampit); }\n"
"bool cmpf(int v, int r, int f) { switch (f) { case 0: return false; case 1: return v < r; case 2: return v == r; case 3: return v <= r; case 4: return v > r; case 5: return v != r; case 6: return v >= r; default: return true; } }\n"
"int4 pick(int4 v, int s) { return int4(v[s & 3], v[(s >> 2) & 3], v[(s >> 4) & 3], v[(s >> 6) & 3]); }\n"
"struct PO { float4 c:SV_Target0; float4 a:SV_Target1; };\n"
"PO ps(VO i) {\n"
" float3 q[8] = { i.t0, i.t1, i.t2, i.t3, i.t4, i.t5, i.t6, i.t7 }; float2 uv[8], du[8], dv[8]; int n;\n"
" [unroll] for (n = 0; n < 8; n++) { float z = q[n].z == 0 ? 1 : q[n].z; uv[n] = q[n].xy / z; du[n] = ddx(uv[n]); dv[n] = ddy(uv[n]); }\n"
" int4 ras[2] = { int4(floor(saturate(i.c0) * 255.0 + 0.5)), int4(floor(saturate(i.c1) * 255.0 + 0.5)) };\n"
" int4 V[10]; V[0] = reg[0]; V[1] = reg[1]; V[2] = reg[2]; V[3] = reg[3]; V[4] = 255; V[5] = 0; V[6] = 0; V[7] = 255; V[8] = 128; V[9] = 0;\n"
" [loop] for (n = 0; n < m0.x; n++) {\n"
"  int4 A = st[n * 2]; int w = A.w, o = A.z;\n"
"  V[4] = 255; V[5] = 0; V[6] = st[n * 2 + 1];\n"
"  [branch] if (w & 1) { int m = (w >> 1) & 7, k = (w >> 4) & 7; V[4] = pick(int4(round(tx(m, uv[k], du[k], dv[k]) * 255.0)), w >> 17); }\n"
"  int ch = (w >> 7) & 3; if (ch < 2) V[5] = pick(ras[ch & 1], w >> 9);\n"
"  int4 ca = V[A.x & 15], cb = V[(A.x >> 4) & 15], cc = V[(A.x >> 8) & 15], cd = V[(A.x >> 12) & 15];\n"
"  if (A.x & 0x10000) ca = ca.aaaa; if (A.x & 0x20000) cb = cb.aaaa; if (A.x & 0x40000) cc = cc.aaaa; if (A.x & 0x80000) cd = cd.aaaa;\n"
"  int aa = V[A.y & 15].a, ab = V[(A.y >> 4) & 15].a, ac = V[(A.y >> 8) & 15].a, ad = V[(A.y >> 12) & 15].a;\n"
"  int bias = o & 3, sub = (o >> 2) & 1, cl = (o >> 3) & 1, sc = (o >> 4) & 3, cdst = (o >> 6) & 3; int4 r;\n"
"  int3 xa = ca.rgb & 255, xb = cb.rgb & 255; int md, va, vb; bool hit;\n"
"  [branch] if (bias != 3) r = tev(ca, cb, cc, cd, bias, sub, sc, cl);\n"
"  else { md = sc * 2 + sub; int3 c3 = cc.rgb & 255, h3;\n"
"   if (md < 6) { va = xa.r; vb = xb.r; if (md >= 2) { va |= xa.g << 8; vb |= xb.g << 8; } if (md >= 4) { va |= xa.b << 16; vb |= xb.b << 16; } hit = (md & 1) ? va == vb : va > vb; h3 = hit ? 1 : 0; }\n"
"   else h3 = (md & 1) ? (xa == xb ? int3(1, 1, 1) : int3(0, 0, 0)) : (xa > xb ? int3(1, 1, 1) : int3(0, 0, 0));\n"
"   r = fin(int4(cd.rgb + h3 * c3, 0), cl); }\n"
"  o >>= 8; int abias = o & 3, asub = (o >> 2) & 1, acl = (o >> 3) & 1, asc = (o >> 4) & 3, adst = (o >> 6) & 3, ra;\n"
"  [branch] if (abias != 3) ra = tev(aa.xxxx, ab.xxxx, ac.xxxx, ad.xxxx, abias, asub, asc, acl).x;\n"
"  else { md = asc * 2 + asub; va = aa & 255; vb = ab & 255;\n"
"   if (md < 6) { va = xa.r; vb = xb.r; if (md >= 2) { va |= xa.g << 8; vb |= xb.g << 8; } if (md >= 4) { va |= xa.b << 16; vb |= xb.b << 16; } }\n"
"   hit = (md & 1) ? va == vb : va > vb; ra = fin(int4(ad + (hit ? (ac & 255) : 0), 0, 0, 0), acl).x; }\n"
"  V[cdst] = int4(r.rgb, V[cdst].a); V[adst] = int4(V[adst].rgb, ra);\n"
" }\n"
" int4 e = clamp(V[0], 0, 255); bool p0 = cmpf(e.a, m1.x, m0.z), p1 = cmpf(e.a, m1.y, m0.w);\n"
" bool ok = m0.y == 0 ? p0 && p1 : m0.y == 1 ? p0 || p1 : m0.y == 2 ? p0 != p1 : p0 == p1; if (!ok) discard;\n"
" PO o2; o2.c = float4(e.rgb, m1.z >= 0 ? m1.z : e.a) / 255.0; o2.a = (e.a / 255.0).xxxx; return o2; }\n";
static const char hlsl_rest[] =
/* k0: x0 y0 (inner pixels), scale, half; k1: filter x3, kind of source; k2: format, brightness, W, H; k3: gamma, or a colour, or a part of the picture */
"cbuffer K : register(b1) { int4 k0, k1, k2; float4 k3; };\n"
"Texture2D A:register(t0); Texture2D<float> Z:register(t1); SamplerState L:register(s0);\n"
"struct Q { float4 p:SV_Position; float4 c:C0; };\n"
"Q vq(uint i:SV_VertexID) { Q o; float2 p = float2((i << 1) & 2, i & 2); o.c = k3; o.p = float4(p * float2(2, -2) + float2(-1, 1), k2.x == -1 ? k1.x / 16777215.0 : 0, 1); return o; }\n"
"float4 pc(Q i) : SV_Target { return i.c; }\n"
"int4 at(int2 q) { int2 lim = int2(640, 528) * k0.z - 1; q = clamp(q, 0, lim);\n"
" if (k1.w == 3) { int z = int(round(Z.Load(int3(q, 0)) * 16777215.0)); return int4((z >> 16) & 255, (z >> 8) & 255, z & 255, 255); }\n"
" int4 v = int4(round(A.Load(int3(q, 0)) * 255.0)); int al = k1.w == 1 ? v.a : 255;\n"
" if (k1.x != 0 || k1.y != 64 || k1.z != 0) { int4 u = int4(round(A.Load(int3(clamp(q - int2(0, k0.z), 0, lim), 0)) * 255.0)), d = int4(round(A.Load(int3(clamp(q + int2(0, k0.z), 0, lim), 0)) * 255.0));\n"
"  v = min((u * k1.x + v * k1.y + d * k1.z) >> 6, 255); } return int4(v.rgb, al); }\n"
"int x4(int v) { return v * 17; } int x5(int v) { return (v << 3) | (v >> 2); } int x6(int v) { return (v << 2) | (v >> 4); } int x3(int v) { return (v << 5) | (v << 2) | (v >> 1); }\n"
"float4 pk(Q i) : SV_Target { int2 o = int2(i.p.xy); int4 v;\n"
" if (k0.w) { int2 q = k0.xy + o * 2; v = (at(q) + at(q + int2(1, 0)) + at(q + int2(0, 1)) + at(q + int2(1, 1)) + 2) >> 2; } else v = at(k0.xy + o);\n"
" if (k3.x != 1) v.rgb = int3(floor(pow(v.rgb / 255.0, 1.0 / k3.x) * 255.0 + 0.5));\n"
" if (k2.y) v.r = min((66 * v.r + 129 * v.g + 25 * v.b + 128) / 256 + 16, 255);\n"
" int4 r; switch (k2.x) {\n"
" case 0: r = x4(v.r >> 4).xxxx; break; case 1: case 8: r = v.rrrr; break; case 2: r = int4(x4(v.r >> 4).xxx, x4(v.a >> 4)); break; case 3: r = int4(v.rrr, v.a); break;\n"
" case 4: r = int4(x5(v.r >> 3), x6(v.g >> 2), x5(v.b >> 3), 255); break;\n"
" case 5: r = (v.a >> 5) == 7 ? int4(x5(v.r >> 3), x5(v.g >> 3), x5(v.b >> 3), 255) : int4(x4(v.r >> 4), x4(v.g >> 4), x4(v.b >> 4), x3(v.a >> 5)); break;\n"
" case 6: r = v; break; case 7: r = v.aaaa; break; case 9: r = v.gggg; break; case 10: r = v.bbbb; break; case 11: r = int4(v.ggg, v.r); break; default: r = int4(v.bbb, v.g); break; }\n"
" return r / 255.0; }\n"
/* the way to the window: each new pixel is the average of what it covers (four soft looks) */
"float4 pw(Q i) : SV_Target { float2 step = k3.zw / float2(k2.zw), c = k3.xy + i.p.xy * step, d = step >= 2 ? step * 0.25 : max(step - 1, 0) * 0.5; float2 m = float2(640, 528) * k0.z;\n"
" return float4((A.SampleLevel(L, (c + float2(-d.x, -d.y)) / m, 0) + A.SampleLevel(L, (c + float2(d.x, -d.y)) / m, 0) + A.SampleLevel(L, (c + float2(-d.x, d.y)) / m, 0) + A.SampleLevel(L, (c + d) / m, 0)).rgb * 0.25, 1); }\n";

typedef struct { uint64_t key; ID3D11ShaderResourceView *v; uint32_t used, size; } Kept;
typedef struct { uint32_t at; int W, H, fmt; ID3D11Texture2D *t; ID3D11ShaderResourceView *v; ID3D11RenderTargetView *r; uint32_t used; } Copied;
typedef struct { int w, h; ID3D11Texture2D *t, *back; ID3D11RenderTargetView *r; } Out;
static ID3D11Device *D;
static ID3D11DeviceContext *X;
static int S = 1, lost;
static uint32_t turn = 1;
static ID3D11Texture2D *ec, *ez;
static ID3D11RenderTargetView *ec_r;
static ID3D11ShaderResourceView *ec_v, *ez_v;
static ID3D11DepthStencilView *ez_d;
static ID3D11VertexShader *vs_draw, *vs_quad;
static ID3D11PixelShader *ps_draw, *ps_fill, *ps_copy, *ps_show;
static ID3D11InputLayout *layout;
static ID3D11Buffer *cb_draw, *cb_rest, *vb, *ib;
static size_t vb_n, ib_n;
static ID3D11RasterizerState *rast, *rast_box;
static ID3D11BlendState *blends[4096], *masks[16];
static ID3D11DepthStencilState *depths[32];
static ID3D11SamplerState *samplers[36], *soft;
#define KEPT 8192
static Kept kept[KEPT];
#define COPIES 128
static Copied copies[COPIES];
static Out outs[2];
static int wrong(HRESULT h) { if (FAILED(h)) { lost = 1; return 1; } return 0; }
#define RES(x) ((ID3D11Resource *)(x))

static int make_tex(int w, int h, int mips, DXGI_FORMAT f, int use, int bind, ID3D11Texture2D **t)
{
    D3D11_TEXTURE2D_DESC d;
    memset(&d, 0, sizeof d);
    d.Width = (UINT)w; d.Height = (UINT)h; d.MipLevels = (UINT)mips; d.ArraySize = 1; d.Format = f; d.SampleDesc.Count = 1;
    d.Usage = (D3D11_USAGE)use; d.BindFlags = (UINT)bind;
    if (use == D3D11_USAGE_STAGING) d.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    else if (mips == 0) d.MiscFlags = D3D11_RESOURCE_MISC_GENERATE_MIPS;
    return !wrong(ID3D11Device_CreateTexture2D(D, &d, NULL, t));
}
static int make_buf(size_t n, int bind, ID3D11Buffer **b)
{
    D3D11_BUFFER_DESC d;
    memset(&d, 0, sizeof d);
    d.ByteWidth = (UINT)n; d.Usage = D3D11_USAGE_DYNAMIC; d.BindFlags = (UINT)bind; d.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
    return !wrong(ID3D11Device_CreateBuffer(D, &d, NULL, b));
}
static void fill(ID3D11Buffer *b, const void *p, size_t n)
{
    D3D11_MAPPED_SUBRESOURCE m;
    if (wrong(ID3D11DeviceContext_Map(X, RES(b), 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) return;
    memcpy(m.pData, p, n);
    ID3D11DeviceContext_Unmap(X, RES(b), 0);
}
static ID3DBlob *build(pD3DCompile comp, const char *src, const char *name, const char *kind, char *note, size_t n)
{
    ID3DBlob *b = NULL, *e = NULL;
    if (FAILED(comp(src, strlen(src), NULL, NULL, NULL, name, kind, D3DCOMPILE_OPTIMIZATION_LEVEL1, 0, &b, &e))) {
        snprintf(note, n, "the program \"%s\" for the card could not be built: %.300s", name, e ? (const char *)ID3D10Blob_GetBufferPointer(e) : "?");
        return NULL;
    }
    return b;
}
int gpu_start(int scale, char *note, size_t n)
{
    HMODULE dx = LoadLibraryA("d3d11.dll"), dg = LoadLibraryA("dxgi.dll"), dc = LoadLibraryA("d3dcompiler_47.dll");
    if (!dx || !dg || !dc) { snprintf(note, n, "DirectX 11 is not complete on this PC"); return 0; }
    HRESULT (WINAPI *factory)(REFIID, void **) = (HRESULT (WINAPI *)(REFIID, void **))(void *)GetProcAddress(dg, "CreateDXGIFactory1");
    PFN_D3D11_CREATE_DEVICE create = (PFN_D3D11_CREATE_DEVICE)(void *)GetProcAddress(dx, "D3D11CreateDevice");
    pD3DCompile comp = (pD3DCompile)(void *)GetProcAddress(dc, "D3DCompile");
    IDXGIFactory1 *f = NULL;
    if (!factory || !create || !comp || FAILED(factory(&IID_IDXGIFactory1, (void **)&f))) { snprintf(note, n, "DirectX 11 did not start"); return 0; }
    IDXGIAdapter1 *a, *best = NULL;
    DXGI_ADAPTER_DESC1 d, bd;
    memset(&bd, 0, sizeof bd);
    for (UINT i = 0; !gpu_soft && IDXGIFactory1_EnumAdapters1(f, i, &a) == S_OK; i++) {   /* a card with its own memory: NVIDIA first, then AMD */
        IDXGIAdapter1_GetDesc1(a, &d);
        int good = gpu_suits(d.VendorId, d.Flags, d.DedicatedVideoMemory, gpu_chip);
        if (good && (!best || good > gpu_suits(bd.VendorId, bd.Flags, bd.DedicatedVideoMemory, gpu_chip))) { if (best) IDXGIAdapter1_Release(best); best = a; bd = d; }
        else IDXGIAdapter1_Release(a);
    }
    if (gpu_soft) wcscpy(bd.Description, L"software renderer");
    if (!best && !gpu_soft) { snprintf(note, n, gpu_chip ? "no Intel graphics chip found" : "no NVIDIA or AMD graphics card found"); return 0; }
    D3D_FEATURE_LEVEL fl = D3D_FEATURE_LEVEL_11_0;
    HRESULT h = create((IDXGIAdapter *)best, gpu_soft ? D3D_DRIVER_TYPE_WARP : D3D_DRIVER_TYPE_UNKNOWN, NULL, D3D11_CREATE_DEVICE_SINGLETHREADED, &fl, 1, D3D11_SDK_VERSION, &D, NULL, &X);
    if (FAILED(h)) { snprintf(note, n, "%ls did not start (%08lX)", bd.Description, (unsigned long)h); return 0; }
    S = scale;
    ID3DBlob *v1 = build(comp, hlsl_draw, "vs", "vs_5_0", note, n), *p1 = v1 ? build(comp, hlsl_draw, "ps", "ps_5_0", note, n) : NULL;
    ID3DBlob *v2 = p1 ? build(comp, hlsl_rest, "vq", "vs_5_0", note, n) : NULL, *p2 = v2 ? build(comp, hlsl_rest, "pc", "ps_5_0", note, n) : NULL;
    ID3DBlob *p3 = p2 ? build(comp, hlsl_rest, "pk", "ps_5_0", note, n) : NULL, *p4 = p3 ? build(comp, hlsl_rest, "pw", "ps_5_0", note, n) : NULL;
    if (!p4) return 0;
    snprintf(note, n, "%ls: a part could not be set up", bd.Description);
#define P(b) ID3D10Blob_GetBufferPointer(b)
#define N(b) ID3D10Blob_GetBufferSize(b)
    if (FAILED(ID3D11Device_CreateVertexShader(D, P(v1), N(v1), NULL, &vs_draw)) || FAILED(ID3D11Device_CreatePixelShader(D, P(p1), N(p1), NULL, &ps_draw)) ||
        FAILED(ID3D11Device_CreateVertexShader(D, P(v2), N(v2), NULL, &vs_quad)) || FAILED(ID3D11Device_CreatePixelShader(D, P(p2), N(p2), NULL, &ps_fill)) ||
        FAILED(ID3D11Device_CreatePixelShader(D, P(p3), N(p3), NULL, &ps_copy)) || FAILED(ID3D11Device_CreatePixelShader(D, P(p4), N(p4), NULL, &ps_show))) return 0;
    D3D11_INPUT_ELEMENT_DESC ie[11] = {{"P", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 0}, {"C", 0, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 16}, {"C", 1, DXGI_FORMAT_R32G32B32A32_FLOAT, 0, 32}};
    for (int i = 0; i < 8; i++) { D3D11_INPUT_ELEMENT_DESC e = {"T", (UINT)i, DXGI_FORMAT_R32G32B32_FLOAT, 0, 48 + 12 * (UINT)i}; ie[3 + i] = e; }
    if (FAILED(ID3D11Device_CreateInputLayout(D, ie, 11, P(v1), N(v1), &layout))) return 0;
#undef P
#undef N
    ID3D10Blob_Release(v1); ID3D10Blob_Release(p1); ID3D10Blob_Release(v2); ID3D10Blob_Release(p2); ID3D10Blob_Release(p3); ID3D10Blob_Release(p4);
    if (!make_tex(EW * S, EH * S, 1, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, &ec) ||
        !make_tex(EW * S, EH * S, 1, DXGI_FORMAT_R24G8_TYPELESS, D3D11_USAGE_DEFAULT, D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE, &ez)) return 0;
    D3D11_DEPTH_STENCIL_VIEW_DESC zd;
    memset(&zd, 0, sizeof zd);
    zd.Format = DXGI_FORMAT_D24_UNORM_S8_UINT; zd.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
    D3D11_SHADER_RESOURCE_VIEW_DESC zv;
    memset(&zv, 0, sizeof zv);
    zv.Format = DXGI_FORMAT_R24_UNORM_X8_TYPELESS; zv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D; zv.Texture2D.MipLevels = 1;
    if (FAILED(ID3D11Device_CreateRenderTargetView(D, RES(ec), NULL, &ec_r)) || FAILED(ID3D11Device_CreateShaderResourceView(D, RES(ec), NULL, &ec_v)) ||
        FAILED(ID3D11Device_CreateDepthStencilView(D, RES(ez), &zd, &ez_d)) || FAILED(ID3D11Device_CreateShaderResourceView(D, RES(ez), &zv, &ez_v))) return 0;
    if (!make_buf(sizeof(GpuDraw), D3D11_BIND_CONSTANT_BUFFER, &cb_draw) || !make_buf(64, D3D11_BIND_CONSTANT_BUFFER, &cb_rest)) return 0;
    D3D11_RASTERIZER_DESC rd;
    memset(&rd, 0, sizeof rd);
    rd.FillMode = D3D11_FILL_SOLID; rd.CullMode = D3D11_CULL_NONE;
    if (FAILED(ID3D11Device_CreateRasterizerState(D, &rd, &rast))) return 0;
    rd.ScissorEnable = TRUE;
    if (FAILED(ID3D11Device_CreateRasterizerState(D, &rd, &rast_box))) return 0;
    float black[4] = {0, 0, 0, 0};
    ID3D11DeviceContext_ClearRenderTargetView(X, ec_r, black);
    ID3D11DeviceContext_ClearDepthStencilView(X, ez_d, D3D11_CLEAR_DEPTH, 0, 0);
    snprintf(note, n, "%ls", bd.Description);
    return 1;
}
static ID3D11BlendState *blend_of(int b)                  /* 1 on, 2 subtract, 4 colour, 8 alpha, 16 has see-through, 32 fixed alpha, 64.. source factor, 512.. target factor */
{
    b &= 4095;
    if (blends[b]) return blends[b];
    static const int sf[8] = {D3D11_BLEND_ZERO, D3D11_BLEND_ONE, D3D11_BLEND_DEST_COLOR, D3D11_BLEND_INV_DEST_COLOR, D3D11_BLEND_SRC1_ALPHA, D3D11_BLEND_INV_SRC1_ALPHA, D3D11_BLEND_DEST_ALPHA, D3D11_BLEND_INV_DEST_ALPHA};
    static const int df[8] = {D3D11_BLEND_ZERO, D3D11_BLEND_ONE, D3D11_BLEND_SRC_COLOR, D3D11_BLEND_INV_SRC_COLOR, D3D11_BLEND_SRC1_ALPHA, D3D11_BLEND_INV_SRC1_ALPHA, D3D11_BLEND_DEST_ALPHA, D3D11_BLEND_INV_DEST_ALPHA};
    int s = sf[b >> 6 & 7], d = df[b >> 9 & 7], seen = b & 16;
    if (!seen) {                                          /* a picture without see-through counts as solid */
        s = s == D3D11_BLEND_DEST_ALPHA ? D3D11_BLEND_ONE : s == D3D11_BLEND_INV_DEST_ALPHA ? D3D11_BLEND_ZERO : s;
        d = d == D3D11_BLEND_DEST_ALPHA ? D3D11_BLEND_ONE : d == D3D11_BLEND_INV_DEST_ALPHA ? D3D11_BLEND_ZERO : d;
    }
    int sa = s == D3D11_BLEND_DEST_COLOR ? (seen ? D3D11_BLEND_DEST_ALPHA : D3D11_BLEND_ONE) : s == D3D11_BLEND_INV_DEST_COLOR ? (seen ? D3D11_BLEND_INV_DEST_ALPHA : D3D11_BLEND_ZERO) : s;
    int da = d == D3D11_BLEND_SRC_COLOR ? D3D11_BLEND_SRC1_ALPHA : d == D3D11_BLEND_INV_SRC_COLOR ? D3D11_BLEND_INV_SRC1_ALPHA : d;
    int op = D3D11_BLEND_OP_ADD, opa = op;
    if (b & 2) { s = d = sa = da = D3D11_BLEND_ONE; op = opa = D3D11_BLEND_OP_REV_SUBTRACT; }
    if (b & 32) { sa = D3D11_BLEND_ONE; da = D3D11_BLEND_ZERO; opa = D3D11_BLEND_OP_ADD; }
    D3D11_BLEND_DESC bd;
    memset(&bd, 0, sizeof bd);
    bd.RenderTarget[0].BlendEnable = b & 1;
    bd.RenderTarget[0].SrcBlend = s; bd.RenderTarget[0].DestBlend = d; bd.RenderTarget[0].BlendOp = op;
    bd.RenderTarget[0].SrcBlendAlpha = sa; bd.RenderTarget[0].DestBlendAlpha = da; bd.RenderTarget[0].BlendOpAlpha = opa;
    bd.RenderTarget[0].RenderTargetWriteMask = (UINT8)((b & 4 ? 7 : 0) | (b & 8));
    wrong(ID3D11Device_CreateBlendState(D, &bd, &blends[b]));
    return blends[b];
}
static ID3D11BlendState *mask_of(int m)                   /* no mixing, only some of the parts */
{
    if (!masks[m]) {
        D3D11_BLEND_DESC bd;
        memset(&bd, 0, sizeof bd);
        bd.RenderTarget[0].SrcBlend = bd.RenderTarget[0].SrcBlendAlpha = D3D11_BLEND_ONE;
        bd.RenderTarget[0].DestBlend = bd.RenderTarget[0].DestBlendAlpha = D3D11_BLEND_ZERO;
        bd.RenderTarget[0].BlendOp = bd.RenderTarget[0].BlendOpAlpha = D3D11_BLEND_OP_ADD;
        bd.RenderTarget[0].RenderTargetWriteMask = (UINT8)m;
        wrong(ID3D11Device_CreateBlendState(D, &bd, &masks[m]));
    }
    return masks[m];
}
static ID3D11DepthStencilState *depth_of(int z)           /* 1 on, 2.. how to compare, 16 write */
{
    z &= 31;
    if (!(z & 1)) z = 0;
    if (depths[z]) return depths[z];
    D3D11_DEPTH_STENCIL_DESC d;
    memset(&d, 0, sizeof d);
    d.DepthEnable = z & 1;
    d.DepthFunc = (D3D11_COMPARISON_FUNC)(1 + (z >> 1 & 7));   /* both count: never, less, equal, less-equal, greater, not-equal, greater-equal, always */
    d.DepthWriteMask = z & 16 ? D3D11_DEPTH_WRITE_MASK_ALL : D3D11_DEPTH_WRITE_MASK_ZERO;
    wrong(ID3D11Device_CreateDepthStencilState(D, &d, &depths[z]));
    return depths[z];
}
static ID3D11SamplerState *sampler_of(const GpuTex *t)
{
    int ws = t->wrap_s % 3, wt = t->wrap_t % 3, k = (t->smooth ? (t->mips ? 3 : 2) : t->mips ? 1 : 0) * 9 + ws * 3 + wt;
    if (samplers[k]) return samplers[k];
    static const D3D11_TEXTURE_ADDRESS_MODE am[3] = {D3D11_TEXTURE_ADDRESS_CLAMP, D3D11_TEXTURE_ADDRESS_WRAP, D3D11_TEXTURE_ADDRESS_MIRROR};
    D3D11_SAMPLER_DESC d;
    memset(&d, 0, sizeof d);
    d.Filter = t->smooth ? (t->mips ? D3D11_FILTER_ANISOTROPIC : D3D11_FILTER_MIN_MAG_LINEAR_MIP_POINT) : D3D11_FILTER_MIN_MAG_MIP_POINT;
    d.MaxAnisotropy = t->smooth && t->mips ? 8 : 1;
    d.AddressU = am[ws]; d.AddressV = am[wt]; d.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
    d.ComparisonFunc = D3D11_COMPARISON_NEVER;
    d.MaxLOD = t->mips ? 20.f : 0.f;
    wrong(ID3D11Device_CreateSamplerState(D, &d, &samplers[k]));
    return samplers[k];
}
static void view(int w, int h)
{
    D3D11_VIEWPORT v = {0, 0, (float)w, (float)h, 0, 1};
    ID3D11DeviceContext_RSSetViewports(X, 1, &v);
}
static int quad_on;                                       /* the card is set up for a clear, copy or show, not for the game's triangles */
static void to_draw(void)
{
    if (!quad_on) return;
    ID3D11ShaderResourceView *none[2] = {NULL, NULL};
    ID3D11DeviceContext_PSSetShaderResources(X, 0, 2, none);
    UINT stride = VERT, off = 0;
    ID3D11DeviceContext_OMSetRenderTargets(X, 1, &ec_r, ez_d);
    view(EW * S, EH * S);
    ID3D11DeviceContext_IASetInputLayout(X, layout);
    ID3D11DeviceContext_IASetPrimitiveTopology(X, D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    if (vb) ID3D11DeviceContext_IASetVertexBuffers(X, 0, 1, &vb, &stride, &off);
    if (ib) ID3D11DeviceContext_IASetIndexBuffer(X, ib, DXGI_FORMAT_R32_UINT, 0);
    ID3D11DeviceContext_VSSetShader(X, vs_draw, NULL, 0);
    ID3D11DeviceContext_PSSetShader(X, ps_draw, NULL, 0);
    ID3D11DeviceContext_VSSetConstantBuffers(X, 0, 1, &cb_draw);
    ID3D11DeviceContext_PSSetConstantBuffers(X, 0, 1, &cb_draw);
    ID3D11DeviceContext_RSSetState(X, rast_box);
    quad_on = 0;
}
static int32_t rest[16];
static void to_quad(ID3D11PixelShader *ps, int scissor)
{
    fill(cb_rest, rest, sizeof rest);
    ID3D11DeviceContext_IASetInputLayout(X, NULL);
    ID3D11DeviceContext_IASetPrimitiveTopology(X, D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    ID3D11DeviceContext_VSSetShader(X, vs_quad, NULL, 0);
    ID3D11DeviceContext_PSSetShader(X, ps, NULL, 0);
    ID3D11DeviceContext_VSSetConstantBuffers(X, 1, 1, &cb_rest);
    ID3D11DeviceContext_PSSetConstantBuffers(X, 1, 1, &cb_rest);
    ID3D11DeviceContext_RSSetState(X, scissor ? rast_box : rast);
    quad_on = 1;
}
int gpu_begin(int nv, int ntri, void **verts, uint32_t **index)
{
    D3D11_MAPPED_SUBRESOURCE m;
    size_t a = (size_t)(nv < 1 ? 1 : nv) * VERT, b = (size_t)(ntri < 1 ? 1 : ntri) * 12;
    turn++;
    if (a > vb_n) {
        if (vb) ID3D11Buffer_Release(vb);
        vb = NULL; vb_n = a + a / 2;
        if (vb_n < (1u << 21)) vb_n = 1u << 21;
        if (!make_buf(vb_n, D3D11_BIND_VERTEX_BUFFER, &vb)) return 0;
    }
    if (b > ib_n) {
        if (ib) ID3D11Buffer_Release(ib);
        ib = NULL; ib_n = b + b / 2;
        if (ib_n < (1u << 18)) ib_n = 1u << 18;
        if (!make_buf(ib_n, D3D11_BIND_INDEX_BUFFER, &ib)) return 0;
    }
    if (wrong(ID3D11DeviceContext_Map(X, RES(vb), 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) return 0;
    *verts = m.pData;
    if (wrong(ID3D11DeviceContext_Map(X, RES(ib), 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) return 0;
    *index = m.pData;
    return !lost;
}
void gpu_ready(void)
{
    ID3D11DeviceContext_Unmap(X, RES(vb), 0);
    ID3D11DeviceContext_Unmap(X, RES(ib), 0);
    quad_on = 1;
    to_draw();
}
void gpu_state(const GpuDraw *d, const GpuTex *tex, int blend, int depth, const int *box)
{
    to_draw();
    fill(cb_draw, d, sizeof *d);
    ID3D11ShaderResourceView *v[8];
    ID3D11SamplerState *s[8];
    for (int i = 0; i < 8; i++) { v[i] = tex[i].view; s[i] = v[i] ? sampler_of(&tex[i]) : NULL; }
    ID3D11DeviceContext_PSSetShaderResources(X, 0, 8, v);
    ID3D11DeviceContext_PSSetSamplers(X, 0, 8, s);
    ID3D11DeviceContext_OMSetBlendState(X, blend_of(blend), NULL, 0xFFFFFFFFu);
    ID3D11DeviceContext_OMSetDepthStencilState(X, depth_of(depth), 0);
    D3D11_RECT r = {box[0] * S, box[1] * S, (box[2] + 1) * S, (box[3] + 1) * S};
    ID3D11DeviceContext_RSSetScissorRects(X, 1, &r);
}
void gpu_draw(int first_tri, int n) { ID3D11DeviceContext_DrawIndexed(X, (UINT)n * 3, (UINT)first_tri * 3, 0); }
void gpu_clear(int x0, int y0, int w, int h, uint32_t colour, uint32_t keep, int depth_too, uint32_t z)
{
    float *c = (float *)&rest[12];
    memset(rest, 0, sizeof rest);
    rest[8] = -1; rest[4] = (int32_t)(z & 0xFFFFFFu);
    c[0] = (float)(colour >> 16 & 255) / 255.f; c[1] = (float)(colour >> 8 & 255) / 255.f; c[2] = (float)(colour & 255) / 255.f; c[3] = (float)(colour >> 24) / 255.f;
    to_draw();
    to_quad(ps_fill, 1);
    D3D11_RECT r = {x0 * S, y0 * S, (x0 + w) * S, (y0 + h) * S};
    ID3D11DeviceContext_RSSetScissorRects(X, 1, &r);
    ID3D11DeviceContext_OMSetBlendState(X, mask_of((keep & 0xFFFFFFu ? 0 : 7) | (keep >> 24 ? 0 : 8)), NULL, 0xFFFFFFFFu);
    ID3D11DeviceContext_OMSetDepthStencilState(X, depth_of(depth_too ? 1 | 7 << 1 | 16 : 0), 0);
    ID3D11DeviceContext_Draw(X, 3, 0);
}
void *gpu_copied(uint32_t at, int *W, int *H, int *fmt)
{
    for (int i = 0; i < COPIES; i++) if (copies[i].v && copies[i].at == at) {
        copies[i].used = turn; *W = copies[i].W; *H = copies[i].H; *fmt = copies[i].fmt;
        return copies[i].v;
    }
    return NULL;
}
void gpu_copy(const GpuCopy *k)
{
    Copied *c = NULL, *old = &copies[0];
    for (int i = 0; i < COPIES; i++) {
        if (copies[i].v && copies[i].at == k->dst) c = &copies[i];
        if (old->v && (!copies[i].v || copies[i].used < old->used)) old = &copies[i];
    }
    if (!c) c = old;
    ID3D11ShaderResourceView *none[8] = {NULL};
    ID3D11DeviceContext_PSSetShaderResources(X, 0, 8, none);
    if (c->v && (c->W != k->W || c->H != k->H)) {
        ID3D11ShaderResourceView_Release(c->v); ID3D11RenderTargetView_Release(c->r); ID3D11Texture2D_Release(c->t);
        memset(c, 0, sizeof *c);
    }
    if (!c->v) {
        c->W = k->W; c->H = k->H;
        if (!make_tex(k->W * S, k->H * S, 1, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET | D3D11_BIND_SHADER_RESOURCE, &c->t)) return;
        if (wrong(ID3D11Device_CreateShaderResourceView(D, RES(c->t), NULL, &c->v)) || wrong(ID3D11Device_CreateRenderTargetView(D, RES(c->t), NULL, &c->r))) { c->v = NULL; return; }
    }
    c->at = k->dst; c->fmt = k->fmt; c->used = turn;
    memset(rest, 0, sizeof rest);
    rest[0] = k->x0 * S; rest[1] = k->y0 * S; rest[2] = S; rest[3] = k->half;
    rest[4] = k->filt[0]; rest[5] = k->filt[1]; rest[6] = k->filt[2]; rest[7] = k->pixfmt;
    rest[8] = k->fmt; rest[9] = k->inten; rest[10] = k->W; rest[11] = k->H;
    ((float *)rest)[12] = k->gamma;
    to_quad(ps_copy, 0);
    ID3D11DeviceContext_OMSetRenderTargets(X, 1, &c->r, NULL);
    ID3D11ShaderResourceView *in[2] = {ec_v, ez_v};
    ID3D11DeviceContext_PSSetShaderResources(X, 0, 2, in);
    ID3D11DeviceContext_OMSetBlendState(X, mask_of(15), NULL, 0xFFFFFFFFu);
    ID3D11DeviceContext_OMSetDepthStencilState(X, depth_of(0), 0);
    view(k->W * S, k->H * S);
    ID3D11DeviceContext_Draw(X, 3, 0);
}
static Kept *place(uint64_t key)
{
    Kept *old = NULL;
    for (uint32_t i = 0, h = (uint32_t)((key * 0x9E3779B97F4A7C15ull) >> 51); i < 24; i++) {
        Kept *k = &kept[(h + i) % KEPT];
        if (k->v && k->key == key) return k;
        if (!old || (old->v && (!k->v || k->used < old->used))) old = k;
    }
    return old;
}
static void forget(Kept *k) { ID3D11ShaderResourceView_Release(k->v); gpu_bytes -= k->size; memset(k, 0, sizeof *k); }
void *gpu_tex_find(uint64_t key)
{
    Kept *k = place(key);
    if (!k->v || k->key != key) return NULL;
    k->used = turn;
    return k->v;
}
void *gpu_tex_make(uint64_t key, int w, int h, const uint32_t *px)
{
    Kept *k = place(key);
    ID3D11Texture2D *t = NULL;
    if (k->v) forget(k);
    if (gpu_bytes > ((unsigned long long)1500 << 20)) for (int i = 0; i < KEPT; i++) if (kept[i].v && kept[i].used + 300 < turn) forget(&kept[i]);
    if (!make_tex(w, h, 0, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_RENDER_TARGET, &t)) return NULL;
    ID3D11DeviceContext_UpdateSubresource(X, RES(t), 0, NULL, px, (UINT)w * 4, 0);
    if (wrong(ID3D11Device_CreateShaderResourceView(D, RES(t), NULL, &k->v))) { k->v = NULL; ID3D11Texture2D_Release(t); return NULL; }
    ID3D11DeviceContext_GenerateMips(X, k->v);
    ID3D11Texture2D_Release(t);
    k->key = key; k->used = turn; k->size = (uint32_t)(w * h * 4 / 3 * 4);
    gpu_made++; gpu_bytes += k->size;
    return k->v;
}
static int out_make(Out *o, int w, int h)
{
    if (o->t && o->w == w && o->h == h) return 1;
    if (o->t) { ID3D11Texture2D_Release(o->t); ID3D11Texture2D_Release(o->back); ID3D11RenderTargetView_Release(o->r); memset(o, 0, sizeof *o); }
    if (!make_tex(w, h, 1, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET, &o->t) ||
        !make_tex(w, h, 1, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_STAGING, 0, &o->back) || wrong(ID3D11Device_CreateRenderTargetView(D, RES(o->t), NULL, &o->r))) return 0;
    o->w = w; o->h = h;
    return 1;
}
static int read_back(ID3D11Texture2D *t, int w, int h, uint32_t *to)
{
    D3D11_MAPPED_SUBRESOURCE m;
    if (wrong(ID3D11DeviceContext_Map(X, RES(t), 0, D3D11_MAP_READ, 0, &m))) return 0;
    for (int y = 0; y < h; y++) memcpy(to + (size_t)y * (size_t)w, (const char *)m.pData + (size_t)y * m.RowPitch, (size_t)w * 4);
    ID3D11DeviceContext_Unmap(X, RES(t), 0);
    return 1;
}
int gpu_show(int x0, int y0, int w, int h, uint32_t *small_px, int bw, int bh, uint32_t *big)
{
    if (!soft) {
        D3D11_SAMPLER_DESC d;
        memset(&d, 0, sizeof d);
        d.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR; d.AddressU = d.AddressV = d.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
        d.ComparisonFunc = D3D11_COMPARISON_NEVER; d.MaxAnisotropy = 1;
        if (wrong(ID3D11Device_CreateSamplerState(D, &d, &soft))) return 0;
    }
    ID3D11ShaderResourceView *none[8] = {NULL};
    ID3D11DeviceContext_PSSetShaderResources(X, 0, 8, none);
    for (int i = 0; i < 2; i++) {
        int tw = i ? bw : w, th = i ? bh : h;
        if (i && !big) break;
        if (!out_make(&outs[i], tw, th)) return 0;
        memset(rest, 0, sizeof rest);
        rest[2] = S; rest[10] = tw; rest[11] = th;
        float *c = (float *)&rest[12];
        c[0] = (float)(x0 * S); c[1] = (float)(y0 * S); c[2] = (float)(w * S); c[3] = (float)(h * S);
        to_quad(ps_show, 0);
        ID3D11DeviceContext_OMSetRenderTargets(X, 1, &outs[i].r, NULL);
        ID3D11DeviceContext_PSSetShaderResources(X, 0, 1, &ec_v);
        ID3D11DeviceContext_PSSetSamplers(X, 0, 1, &soft);
        ID3D11DeviceContext_OMSetBlendState(X, mask_of(15), NULL, 0xFFFFFFFFu);
        ID3D11DeviceContext_OMSetDepthStencilState(X, depth_of(0), 0);
        view(tw, th);
        ID3D11DeviceContext_Draw(X, 3, 0);
        ID3D11DeviceContext_CopyResource(X, RES(outs[i].back), RES(outs[i].t));
    }
    ID3D11DeviceContext_Flush(X);
    if (!read_back(outs[0].back, w, h, small_px)) return 0;
    if (big && !read_back(outs[1].back, bw, bh, big)) return 0;
    return !lost;
}
int gpu_peek(uint32_t *colour, uint32_t *z)
{
    ID3D11Texture2D *t;
    if (!make_tex(EW * S, EH * S, 1, DXGI_FORMAT_B8G8R8A8_UNORM, D3D11_USAGE_STAGING, 0, &t)) return 0;
    ID3D11DeviceContext_CopyResource(X, RES(t), RES(ec));
    int ok = read_back(t, EW * S, EH * S, colour);
    ID3D11Texture2D_Release(t);
    if (!ok || !make_tex(EW * S, EH * S, 1, DXGI_FORMAT_R24G8_TYPELESS, D3D11_USAGE_STAGING, 0, &t)) return 0;
    ID3D11DeviceContext_CopyResource(X, RES(t), RES(ez));
    ok = read_back(t, EW * S, EH * S, z);
    ID3D11Texture2D_Release(t);
    return ok && !lost;
}
#endif
"""

RUNTIME_MAIN_C = r"""/* runtime_main.c - the native port's runtime (generated by dol2c).

   Loads the game's main.dol into memory laid out like a Wii's, then runs the
   recompiled code directly on the PC - no emulator. When the code reaches
   something that isn't built yet (Wii hardware, an untranslated instruction)
   it stops and writes native_report.txt: that report is the to-do list.

   The exe this builds contains code translated from YOUR game files.
   Keep it for yourself; don't share it. */
#include <stdio.h>
#include <stdlib.h>
#include <stdarg.h>
#include <signal.h>
#include <time.h>
#include <direct.h>
#include <io.h>
#include <sys/stat.h>
#include "funcs.h"

#define MEM1_SIZE 0x01800000u   /* 24 MB */
#define MEM2_SIZE 0x04000000u   /* 64 MB */
uint8_t mem1[MEM1_SIZE + 16];                             /* (+16: a read across the very end stays inside) */
static uint8_t mem2[MEM2_SIZE + 16];
uint32_t g_trace[TRACE_N], g_trace_sp[TRACE_N];
uint32_t g_trace_pos;
uint32_t g_pc;
static unsigned hic_n, hic_max, hic_job[6];
static void hic_note(int job, uint64_t ticks) { unsigned t = (unsigned)(ticks / 6075u); if (t > hic_job[job]) hic_job[job] = t; }
static volatile int g_phase;                              /* what the game's thread is doing: see the speed log */
static CPUContext *g_ctx;
uint8_t g_seen[0x02000000u >> 5];
extern const uint32_t g_entry_point;
extern const uint32_t g_func_count;

static char g_report_path[1024] = "native_report.txt";
static char g_learned_path[1024] = "native_learned.txt";
static FILE *g_report;

static void out(const char *fmt, ...)
{
    va_list ap, ap2;
    va_start(ap, fmt);
    va_copy(ap2, ap);
    vprintf(fmt, ap);
    if (g_report) vfprintf(g_report, fmt, ap2);
    va_end(ap2);
    va_end(ap);
}

/* ------------------------------------------------------------ hardware log */

typedef struct { uint32_t addr, value, order; unsigned long long reads, writes, spin; } HwReg;
#define HW_SLOTS 4096
static HwReg hw[HW_SLOTS];
static uint32_t hw_order[HW_SLOTS];
static unsigned hw_used;
static unsigned long long gx_fifo_bytes;
static void rt_stop(const char *fmt, ...);
static __thread int g_snap;                              /* 1: write the report but keep the game running */
static __thread const char *thr_name = "the game's own code";   /* for the crash report */
static char g_update_path[1100];                         /* the launcher's update folder: a newer translator waits there */
static time_t g_started;
/* Stuck on a screen with nobody playing: a fresh start gets further than waiting, because the dead
   end is remembered and something else is tried. The first process only watches: it starts the game as
   a second one and starts it again when that ends with the number below. */
#define FRESH_CODE 75
#define FRESH_MAX 60
#define LEARN_CODE 76                                    /* closed because it learned new code */
static int g_exit_code = 1;
static uint32_t g_exe_size;
static void crash_lines(void);
__declspec(dllimport) unsigned long __stdcall GetCurrentThreadId(void);
__declspec(dllimport) void *__stdcall GetCurrentProcess(void);
__declspec(dllimport) int __stdcall TerminateProcess(void *h, unsigned code);
__declspec(dllimport) void *__stdcall AddVectoredExceptionHandler(unsigned long first, long (__stdcall *fn)(void **));
__declspec(dllimport) void *__stdcall SetUnhandledExceptionFilter(long (__stdcall *fn)(void **));
__declspec(dllimport) unsigned short __stdcall RtlCaptureStackBackTrace(unsigned long skip, unsigned long n, void **to, unsigned long *hash);
static int g_fresh_round = -1;                           /* -1: not started by the watching process: never restarts */
static int fresh_due(uint64_t quiet, int playing, int stuck)
{
    if (g_fresh_round < 0 || g_fresh_round >= FRESH_MAX || playing || !stuck || quiet < 480ull * 60750000u) return 0;
    FILE *f = g_update_path[0] ? fopen(g_update_path, "rb") : NULL;   /* only in the keep-testing setup */
    if (!f) return 0;
    fclose(f);
    return 1;
}
__declspec(dllimport) int __stdcall CreateProcessA(const char *app, char *cmd, void *sa1, void *sa2, int inherit, unsigned long flags, void *env, const char *dir, void *si, void *pi);
__declspec(dllimport) char *__stdcall GetCommandLineA(void);
__declspec(dllimport) unsigned long __stdcall GetModuleFileNameA(void *mod, char *buf, unsigned long n);
__declspec(dllimport) int __stdcall GetExitCodeProcess(void *h, unsigned long *code);
__declspec(dllimport) int __stdcall CloseHandle(void *h);
__declspec(dllimport) unsigned long __stdcall ResumeThread(void *h);
__declspec(dllimport) void *__stdcall CreateJobObjectA(void *sa, const char *name);
__declspec(dllimport) int __stdcall SetInformationJobObject(void *job, int cls, void *info, unsigned long n);
__declspec(dllimport) int __stdcall AssignProcessToJobObject(void *job, void *process);
__declspec(dllimport) int __stdcall SetEnvironmentVariableA(const char *name, const char *value);
__declspec(dllimport) unsigned long __stdcall WaitForSingleObject(void *h, unsigned long ms);
static void fresh_ctrl_c(int sig) { signal(sig, fresh_ctrl_c); }   /* the game answers Ctrl+C, the watcher waits for it */
/* The game is gone and left no final report: the watcher writes down at least how it ended. */
static int fresh_note(const char *exe, unsigned long code, time_t from)
{
    char path[1300];
    const char *slash = strrchr(exe, '\\');
    snprintf(path, sizeof path, "%.*s/native_report.txt", slash ? (int)(slash - exe) : 1, slash ? exe : ".");
    struct stat st;
    int fresh = stat(path, &st) == 0 && st.st_mtime >= from;
    char *old = NULL;
    size_t n = 0;
    FILE *f = fresh ? fopen(path, "rb") : NULL;
    if (f) {
        old = malloc(1 << 20);
        if (old) n = fread(old, 1, (1 << 20) - 1, f);
        fclose(f);
        if (old) old[n] = 0;
        if (old && strstr(old, "native port stopped")) { free(old); return 0; }
    }
    f = fopen(path, "wb");
    if (!f) { free(old); return 0; }
    const char *why = code == 0xC0000005u ? "bad memory access" : code == 0xC00000FDu ? "stack full" : code == 0xC0000374u ? "memory lists damaged" :
                      code == 0xC0000409u ? "safety check failed" : code == 0xC000013Au ? "closed with Ctrl+C or the window" : "no name for it";
    fprintf(f, "\n=============== native port stopped ===============\n"
               "Why: the game ended without saying why (Windows end code %08lX: %s).\n\n%s%s", code, why,
            n ? "The last report it wrote while still running:\n" : "", n ? old : "");
    fclose(f);
    free(old);
    printf("\nThe game ended without saying why (Windows end code %08lX: %s). Noted in native_report.txt\n", code, why);
    fflush(stdout);
    return 1;
}
static int fresh_watch(int *code)                         /* 1: the game ran in a second process and is over */
{
    const char *e = getenv("LSD_FRESH_ROUND");
    if (e) { g_fresh_round = atoi(e); SetEnvironmentVariableA("LSD_FRESH_ROUND", NULL); return 0; }
    char exe[1100], num[16];
    unsigned long n = GetModuleFileNameA(NULL, exe, sizeof exe), done = 1;
    if (!n || n >= sizeof exe) return 0;
    void *job = CreateJobObjectA(NULL, NULL);             /* the game never outlives the watcher */
    uint64_t lim[18] = {0};
    ((uint32_t *)lim)[4] = 0x2000;                        /* kill on job close */
    if (job) SetInformationJobObject(job, 9, lim, sizeof lim);
    signal(SIGINT, fresh_ctrl_c);
    for (int round = 0; ; round++) {
        uint64_t si[13] = {0};                            /* STARTUPINFOA: only its size is set */
        struct { void *process, *thread; unsigned long pid, tid; } pi = {0};
        *(uint32_t *)si = sizeof si;
        char *cmd = _strdup(GetCommandLineA());
        snprintf(num, sizeof num, "%d", round);
        SetEnvironmentVariableA("LSD_FRESH_ROUND", num);
        int ok = cmd && CreateProcessA(exe, cmd, NULL, NULL, 1, 4, NULL, NULL, si, &pi);   /* 4: waits until it is in the job */
        SetEnvironmentVariableA("LSD_FRESH_ROUND", NULL);
        free(cmd);
        if (!ok) {
            if (round) { *code = 1; return 1; }
            signal(SIGINT, SIG_DFL);
            return 0;                                     /* no second process: play in this one */
        }
        if (job) AssignProcessToJobObject(job, pi.process);
        time_t from = time(NULL);
        ResumeThread(pi.thread);
        WaitForSingleObject(pi.process, 0xFFFFFFFFu);
        GetExitCodeProcess(pi.process, &done);
        CloseHandle(pi.thread); CloseHandle(pi.process);
        if (done == LEARN_CODE && !getenv("NATIVE_LAUNCHER") && g_update_path[0]) {   /* started without the launcher: it learns all the same */
            char lau[1200], *cut;
            snprintf(lau, sizeof lau, "%s", g_update_path);
            if ((cut = strstr(lau, "_update/dol2c.py")) != NULL) {
                strcpy(cut, ".exe");
                uint64_t si2[13] = {0};
                struct { void *process, *thread; unsigned long pid, tid; } pi2 = {0};
                *(uint32_t *)si2 = sizeof si2;
                char cmd2[1300];
                snprintf(cmd2, sizeof cmd2, "\"%s\" --play", lau);
                if (CreateProcessA(lau, cmd2, NULL, NULL, 0, 0x10, NULL, NULL, si2, &pi2)) {   /* 0x10: its own window */
                    printf("\nLearned new code: the launcher builds it in and starts the game again.\n");
                    fflush(stdout);
                    CloseHandle(pi2.thread); CloseHandle(pi2.process);
                }
            }
        }
        if (done != FRESH_CODE) { fresh_note(exe, done, from); *code = (int)done; return 1; }
        printf("\n=== Stuck with nobody playing: fresh start %d ===\n\n", round + 1);
        fflush(stdout);
    }
}
static const uint32_t g_self_sum = 0x@@SELF_SUM@@u;     /* fingerprint of the translator this game was built with */
/* is a different translator waiting in the update folder than the one this game was built with? */
static int update_waiting(void)
{
    if (!g_update_path[0]) return 0;
    FILE *f = fopen(g_update_path, "rb");
    if (!f) return 0;
    uint32_t h = 0x811C9DC5u;
    int c;
    while ((c = getc(f)) != EOF) h = (h ^ (uint32_t)c) * 0x01000193u;
    fclose(f);
    if (h == g_self_sum) return 0;
    char seen[1200];                                       /* restarted for this one before? then never again */
    snprintf(seen, sizeof seen, "%s.seen", g_update_path);
    unsigned prev = 0;
    FILE *m = fopen(seen, "r");
    if (m) { if (fscanf(m, "%x", &prev) != 1) prev = 0; fclose(m); }
    if (prev == h) return 0;
    m = fopen(seen, "w");
    if (m) { fprintf(m, "%08X\n", h); fclose(m); }
    return 1;
}

/* on a quiet screen: look for a newer version every 30 s (it may arrive long after the screen went quiet) */
static int update_due(uint64_t now, int playing)
{
    static uint64_t last;
    if (playing || (last && now - last < 30ull * 60750000u)) return 0;
    last = now ? now : 1;
    return update_waiting();
}

/* buttons were pressed in this run, and the last one not long ago */
static int still_playing(uint64_t now, unsigned long long presses, uint64_t last)
{
    return presses > 0 && (last > now || now - last < 15ull * 60 * 60750000u);
}
static const char *hw_block(uint32_t a)
{
    uint32_t p = a & 0x00FFFFFFu;
    int wii = (a >> 24) == 0xCD;
    if (p >= 0x800000) return "Hollywood: console chipset registers";
    if (wii && p < 0x1000) return "IPC: messages to IOS, the console's own system (disc, saves, controllers)";
    switch (p & 0xFC00u) {
    case 0x0000: return "CP: graphics command processor";
    case 0x1000: return "PE: graphics pixel engine";
    case 0x2000: return "VI: video output";
    case 0x3000: return "PI: interrupts and reset";
    case 0x4000: return "MI: memory controller";
    case 0x5000: return "DSP: audio processor";
    case 0x6000: return "DI: disc drive";
    case 0x6400: return "SI: serial ports (GameCube controllers)";
    case 0x6800: return "EXI: memory card, clock, other devices";
    case 0x6C00: return "AI: audio output";
    case 0x8000: return "GX FIFO: graphics commands";
    }
    return "unknown hardware";
}

static HwReg *hw_reg(uint32_t a)
{
    uint32_t h = ((a * 2654435761u) >> 20) & (HW_SLOTS - 1);
    while (hw[h].addr && hw[h].addr != a) h = (h + 1) & (HW_SLOTS - 1);
    if (!hw[h].addr) {
        if (hw_used >= HW_SLOTS - 1) rt_stop("too many different hardware registers");
        hw[h].addr = a;
        hw[h].order = hw_used;
        hw_order[hw_used++] = h;
        out("  hardware: first use of %08X  (%s)\n", a, hw_block(a));
    }
    return &hw[h];
}

static int is_fifo(uint32_t a) { return (a & 0x00FFFFFFu) >= 0x8000 && (a & 0x00FFFFFFu) < 0x8020 && (a >> 24) == 0xCC; }

/* ------------------------------------------------------------ EXI
   Three serial channels. Channel 0, device 1 is the "IPL" chip: the real-time
   clock, 64 bytes of console settings (SRAM) and a debug text port (UART)
   where developer builds print messages. Memory cards (channel 0/1, device 0)
   are reported as not inserted. */

typedef struct { uint32_t csr, mar, len, cr, data; } ExiChan;
static ExiChan exi[3];
static struct { uint32_t cmd; int cmd_bytes; uint32_t pos; } ipl;
static uint8_t sram[64];
static char uart_line[256];
static int uart_len;
#define GAME_LINES 12
static char game_lines[GAME_LINES][256];
static unsigned game_line_count;

static int is_exi(uint32_t a) { uint32_t p = a & 0x00FFFFFFu; return p >= 0x6800 && p < 0x6800 + 3 * 0x14; }

static void uart_flush(void)
{
    if (!uart_len) return;
    uart_line[uart_len] = 0;
    printf("  game says: %s\n", uart_line);
    snprintf(game_lines[game_line_count++ % GAME_LINES], 256, "%s", uart_line);
    uart_len = 0;
}

static void uart_putc(uint8_t ch)
{
    if (ch == '\n' || ch == '\r') { uart_flush(); return; }
    if (ch == 0) return;
    if (uart_len < (int)sizeof uart_line - 1) uart_line[uart_len++] = (char)ch;
    else uart_flush();
}

static void sram_init(void)
{
    /* Bytes 0x0C-0x13 (clock offset, screen, language, flags) are covered by
       two checksums the OS checks: a sum of the 16-bit words and of their inverses. */
    memset(sram, 0, sizeof sram);
    uint16_t sum = 0, inv = 0;
    for (int i = 0x0C; i < 0x14; i += 2) {
        uint16_t w = (uint16_t)(sram[i] << 8 | sram[i + 1]);
        sum = (uint16_t)(sum + w);
        inv = (uint16_t)(inv + (uint16_t)~w);
    }
    sram[0] = (uint8_t)(sum >> 8); sram[1] = (uint8_t)sum;
    sram[2] = (uint8_t)(inv >> 8); sram[3] = (uint8_t)inv;
}

static uint32_t rtc_now(void) { return (uint32_t)(time(NULL) - 946684800); }  /* seconds since 1 Jan 2000 */

/* One byte through the IPL chip. The first 4 bytes after selecting it are a
   command: bit 31 = write, the rest says where (clock, SRAM + offset<<6, UART). */
static uint8_t ipl_byte(uint8_t in, int cpu_sends)
{
    if (ipl.cmd_bytes < 4) { ipl.cmd = ipl.cmd << 8 | in; ipl.cmd_bytes++; return 0; }
    uint32_t raw = ipl.cmd & 0x7FFFFFFFu, pos = ipl.pos++;
    int write = (int)(ipl.cmd >> 31) && cpu_sends;
    if (raw < 0x20000000u) return 0;                                   /* boot ROM (fonts): not loaded yet */
    if (raw < 0x20000100u) { uint32_t t = rtc_now(); return pos < 4 ? (uint8_t)(t >> (24 - 8 * pos)) : 0; }
    if (raw < 0x20000100u + (64u << 6)) {
        uint32_t off = ((raw - 0x20000100u) >> 6) + pos;
        if (off >= 64) return 0;
        if (write) sram[off] = in;
        return sram[off];
    }
    if ((raw & 0x7FFFFF00u) == 0x20010000u) { if (write) uart_putc(in); return 0; }
    return 0;
}

static uint8_t exi_byte(int ch, uint8_t in, int cpu_sends)
{
    uint32_t cs = (exi[ch].csr >> 7) & 7;
    if (ch == 0 && cs == 2) return ipl_byte(in, cpu_sends);
    return 0;   /* nothing connected */
}

static void exi_transfer(int ch)
{
    ExiChan *c = &exi[ch];
    int dma = (c->cr >> 1) & 1, rw = (c->cr >> 2) & 3;   /* rw: 0 read, 1 write, 2 both */
    if (!dma) {
        int n = (int)((c->cr >> 4) & 3) + 1;
        uint32_t answer = 0;
        for (int i = 0; i < n; i++) {
            uint8_t b = exi_byte(ch, (uint8_t)(c->data >> (24 - 8 * i)), rw != 0);
            answer |= (uint32_t)b << (24 - 8 * i);
        }
        if (rw != 1) c->data = answer;
    } else {
        for (uint32_t i = 0; i < c->len; i++) {
            uint32_t a = (c->mar & 0x03FFFFE0u) + i;
            if (rw == 0) MEM_WRITE8(a, exi_byte(ch, 0, 0));
            else exi_byte(ch, MEM_READ8(a), 1);
        }
    }
    c->cr &= ~1u;     /* TSTART clears: transfer done */
    c->csr |= 0x8u;   /* TCINT: transfer-complete flag */
}

static uint32_t exi_read(uint32_t addr)
{
    uint32_t off = (addr & 0xFFFFu) - 0x6800u;
    ExiChan *c = &exi[off / 0x14];
    switch (off % 0x14) {
    case 0x00: return c->csr;
    case 0x04: return c->mar;
    case 0x08: return c->len;
    case 0x0C: return c->cr;
    default:   return c->data;
    }
}

static void exi_write(uint32_t addr, uint32_t v)
{
    uint32_t off = (addr & 0xFFFFu) - 0x6800u;
    int ch = (int)(off / 0x14);
    ExiChan *c = &exi[ch];
    switch (off % 0x14) {
    case 0x00: {
        uint32_t flags = 0x80Au;                       /* EXIINT, TCINT, EXTINT: write 1 to clear */
        uint32_t old_cs = (c->csr >> 7) & 7, new_cs = (v >> 7) & 7;
        c->csr = (v & ~flags) | (c->csr & flags & ~v);
        c->csr &= ~0x1000u;                            /* EXT: no memory card inserted */
        if (ch == 0 && old_cs != new_cs) { ipl.cmd = 0; ipl.cmd_bytes = 0; ipl.pos = 0; uart_flush(); }
        break;
    }
    case 0x04: c->mar = v; break;
    case 0x08: c->len = v; break;
    case 0x0C: c->cr = v; if (v & 1) exi_transfer(ch); break;
    default:   c->data = v; break;
    }
}

/* ------------------------------------------------------------ DSP
   The audio processor, as far as the startup code sees it: two mailboxes,
   a control/status register and DMA to "audio memory" (on the Wii that
   memory is the start of MEM2, as in Dolphin). Registers are 16-bit. */

static uint16_t dsp16[0x40 / 2];
static uint64_t aid_next, aid_period;                     /* audio DMA: next buffer start, buffer length */
static uint64_t tb_now(void);
static uint32_t dsp_mail[16];
static unsigned dsp_mail_head, dsp_mail_count;
#define DSP_CSR 5   /* index of CC00500A */

static int is_dsp(uint32_t a) { return (a & 0xFFFFFFC0u) == 0xCC005000u; }
static void irq_update(void);

/* irq: the DSP also raises its interrupt (DSPINT), as its programs do;
   the boot ROM's hello doesn't. */
static void dsp_push_mail(uint32_t m, int irq)
{
    if (dsp_mail_count < 16) dsp_mail[(dsp_mail_head + dsp_mail_count++) % 16] = m;
    if (irq) dsp16[DSP_CSR] |= 0x80;
    irq_update();
}

/* Mail the game sends to the DSP. The DSP library boots a program ("task")
   with 0x80F3xxxx mails; then the audio program (AX) gets one command list
   per audio frame: 0xBABE0000 | size, then its address. The answers are the
   ones a real audio program gives; no sound is mixed yet. */
/* ---- the audio program (AX), worked out here: the game sends one command list per 3 ms
   (96 sound frames at 32 kHz). Voices are read from memory (ADPCM, 16-bit or 8-bit), resampled,
   faded and added into left/right/surround; OUTPUT writes the result where the audio DMA plays it.
   Effects (aux sends, compressor, controller speaker) are not mixed yet. */
static const uint8_t *gx_phys(uint32_t ph, uint32_t n);
static int ax_style = -1;                                 /* -1 not known yet, 0 newer lists, 1 older lists */
static unsigned long long ax_lists, ax_voices, ax_bad;
static int32_t ax_L[96], ax_R[96], ax_S[96];
static int32_t ax_aux[3][3][96];                          /* effect sends A, B, C: left, right, surround */
static uint32_t ax_aux_vol[3] = {0x8000, 0x8000, 0x8000};
/* the 12 places a voice can go: main L R S, then aux A, B, C L R S; where its volume sits in the
   record, and which bits of mixer_control switch it on and let its volume glide */
static const int ax_ch_off[12] = {20, 24, 52, 28, 32, 56, 36, 40, 60, 44, 48, 64};
static const uint32_t ax_ch_on[12] = {0x1, 0x2, 0x8, 0x10000, 0x20000, 0x80000, 0x200000, 0x400000, 0x1000000,
                                      0x4000000, 0x8000000, 0x20000000};
static const uint32_t ax_ch_ramp[12] = {0x4, 0x4, 0x10, 0x40000, 0x40000, 0x100000, 0x800000, 0x800000, 0x2000000,
                                        0x10000000, 0x10000000, 0x40000000};
static int32_t *ax_ch_buf(int c) { return c == 0 ? ax_L : c == 1 ? ax_R : c == 2 ? ax_S : ax_aux[(c - 3) / 3][(c - 3) % 3]; }
static uint32_t ax_out_vol = 0x8000;
static uint32_t ax_pb_list;                               /* older lists: voice list set by its own command */

static uint32_t ax_rd16(uint32_t a) { const uint8_t *p = gx_phys(a, 2); return p ? (uint32_t)p[0] << 8 | p[1] : 0; }
static uint32_t ax_rd32(uint32_t a) { return ax_rd16(a) << 16 | ax_rd16(a + 2); }
static void ax_wr16(uint32_t a, uint32_t v) { uint8_t *p = (uint8_t *)gx_phys(a, 2); if (p) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; } }
static int32_t ax_clamp16(int64_t v) { return v < -32768 ? -32768 : v > 32767 ? 32767 : (int32_t)v; }

/* how many words follow each command; -1 = end of list */
static const int ax_args_new[16] = {2, 2, 2, 2, 2, 5, 5, 5, 13, 13, 4, 5, 5, 8, -1, 0};
static const int ax_args_old[16] = {2, 2, 2, 2, 2, 0, 5, 5, 5, 13, 13, 4, 4, 4, 8, -1};

/* does the list read cleanly as this style? 2 = ends right where it should, 1 = ends, 0 = no */
static int ax_fits(uint32_t a, uint32_t words, int old)
{
    const int *n = old ? ax_args_old : ax_args_new;
    uint32_t i = 0;
    while (i < words + 4) {
        uint32_t c = ax_rd16(a + 2 * i);
        if (c > 15) return 0;
        if (n[c] < 0) return i + 1 >= words - 2 && i + 1 <= words + 2 ? 2 : 1;
        i += 1 + (uint32_t)n[c];
    }
    return 0;
}

/* One voice record (parameter block). With 'updates' the fields from 106 on sit 10 bytes later. */
static void ax_voice(uint32_t pb)
{
    int shift = 0;
    uint32_t f1 = ax_rd16(pb + 122), l1 = ax_rd16(pb + 120), f2 = ax_rd16(pb + 112), l2 = ax_rd16(pb + 110);
    int ok1 = (f1 == 0 || f1 == 0x0A || f1 == 0x19) && l1 <= 1, ok2 = (f2 == 0 || f2 == 0x0A || f2 == 0x19) && l2 <= 1;
    if (!ok1 && ok2) shift = -10;
    else if (!ok1) { ax_bad++; return; }
    if (ax_rd16(pb + 16) != 1) return;                    /* not playing */
#define O(x) (pb + (uint32_t)((x) >= 106 ? (x) + shift : (x)))
    ax_voices++;
    uint32_t mc = ax_rd32(O(12));
    int stream = ax_rd16(O(18)) == 1;
    uint32_t vol[12], dvol[12];
    for (int k = 0; k < 12; k++) { vol[k] = ax_rd16(O(ax_ch_off[k])); dvol[k] = ax_rd16(O(ax_ch_off[k] + 2)); }
    uint32_t env = ax_rd16(O(116)); int32_t denv = (int16_t)ax_rd16(O(118));
    int looping = ax_rd16(O(120)) == 1;
    uint32_t fmt = ax_rd16(O(122)), loop = ax_rd32(O(124)), end = ax_rd32(O(128)), cur = ax_rd32(O(132));
    int32_t coef[16];
    for (int i = 0; i < 16; i++) coef[i] = (int16_t)ax_rd16(O(136 + 2 * i));
    int32_t gain = (int32_t)ax_rd16(O(168));
    uint32_t ps = ax_rd16(O(170));
    int32_t yn1 = (int16_t)ax_rd16(O(172)), yn2 = (int16_t)ax_rd16(O(174));
    uint32_t ratio = ax_rd32(O(176)), frac = ax_rd16(O(180));
    int32_t hist[4];
    for (int i = 0; i < 4; i++) hist[i] = (int16_t)ax_rd16(O(182 + 2 * i));
    uint32_t lps = ax_rd16(O(190)); int32_t lyn1 = (int16_t)ax_rd16(O(192)), lyn2 = (int16_t)ax_rd16(O(194));
    int lpf = ax_rd16(O(196)) != 0; int32_t lpf_y = (int16_t)ax_rd16(O(198)), lpf_a = (int16_t)ax_rd16(O(200)), lpf_b = (int16_t)ax_rd16(O(202));
    int running = 1;
    if (ratio > 0x40000) ratio = 0x40000;
    if (ax_rd16(O(8)) == 2) ratio = 0x10000;              /* "nearest": no rate change */
    int gshift = ((fmt >> 4) & 3) == 1 ? 0 : ((fmt >> 4) & 3) == 2 ? 16 : 11;

    for (int n = 0; n < 96; n++) {
        frac += ratio;
        while (frac >= 0x10000 && running) {             /* the next input sample */
            frac -= 0x10000;
            int32_t s;
            if ((fmt & 3) == 0) {                         /* ADPCM: addresses count half-bytes */
                if ((cur & 15) == 0) { const uint8_t *h = gx_phys(cur >> 1, 1); ps = h ? *h : 0; cur += 2; }
                const uint8_t *q = gx_phys(cur >> 1, 1);
                int nib = q ? ((cur & 1) ? *q & 15 : *q >> 4) : 0;
                if (nib >= 8) nib -= 16;
                int ci = (int)(ps >> 4) & 7;
                s = ax_clamp16((int64_t)nib * (1 << (ps & 15)) + ((0x400 + (int64_t)coef[2 * ci] * yn1 + (int64_t)coef[2 * ci + 1] * yn2) >> 11));
            } else {
                int32_t raw;
                if ((fmt & 3) == 2) raw = (int16_t)ax_rd16(cur * 2);
                else { const uint8_t *q = gx_phys(cur, 1); raw = q ? (int8_t)*q : 0; }
                int ci = (int)(ps >> 4) & 7;
                s = ax_clamp16(((int64_t)gain * raw >> gshift) + ((int64_t)coef[2 * ci] * yn1 >> gshift) + ((int64_t)coef[2 * ci + 1] * yn2 >> gshift));
            }
            yn2 = yn1; yn1 = s;
            hist[0] = hist[1]; hist[1] = hist[2]; hist[2] = hist[3]; hist[3] = s;
            cur++;
            if (cur > end) {                              /* the end of the sound */
                if (looping) { cur = loop; ps = lps; if (!stream) { yn1 = lyn1; yn2 = lyn2; } }
                else running = 0;
            }
        }
        int32_t x = frac ? (int32_t)(((int64_t)hist[2] * (0x10000 - frac) + (int64_t)hist[3] * frac) >> 16) : hist[2];
        if (!running && n > 0) x = 0;
        x = ax_clamp16((int64_t)x * env >> 15);
        env = (env + (uint32_t)denv) & 0xFFFF;
        if (lpf) { x = ax_clamp16(((int64_t)lpf_a * x + (int64_t)lpf_b * lpf_y) >> 15); lpf_y = x; }
        for (int k = 0; k < 12; k++) {
            if (!(mc & ax_ch_on[k])) continue;
            ax_ch_buf(k)[n] += ax_clamp16((int64_t)x * vol[k] >> 15);
            if (mc & ax_ch_ramp[k]) vol[k] = (vol[k] + dvol[k]) & 0xFFFF;
        }
        if (!running) { frac = 0; }
    }
    /* what the game reads back: where the voice is, the decoder state, volumes, still playing */
    for (int k = 0; k < 12; k++) if (mc & ax_ch_ramp[k]) ax_wr16(O(ax_ch_off[k]), vol[k]);
    ax_wr16(O(116), env);
    ax_wr16(O(132), cur >> 16); ax_wr16(O(134), cur);
    ax_wr16(O(170), ps); ax_wr16(O(172), (uint32_t)yn1); ax_wr16(O(174), (uint32_t)yn2);
    ax_wr16(O(180), frac);
    for (int i = 0; i < 4; i++) ax_wr16(O(182 + 2 * i), (uint32_t)hist[i]);
    if (lpf) ax_wr16(O(198), (uint32_t)lpf_y);
    if (!running) ax_wr16(O(16), 0);
#undef O
}

static void ax_process(uint32_t head)
{
    uint32_t seen[256];
    int n = 0;
    for (uint32_t pb = head & 0x3FFFFFFFu; pb && n < 256; n++) {
        for (int k = 0; k < n; k++) if (seen[k] == pb) return;   /* a list that goes round in a circle */
        seen[n] = pb;
        if (!gx_phys(pb, 0x140)) { ax_bad++; return; }
        ax_voice(pb);
        pb = ax_rd32(pb) & 0x3FFFFFFFu;
    }
}

static void ax_output(uint32_t surround, uint32_t lr, uint32_t newvol)
{
    uint8_t *o = (uint8_t *)gx_phys(lr & 0x3FFFFFFFu, 384);
    for (int n = 0; n < 96; n++) {
        int64_t v = (int64_t)ax_out_vol + ((int64_t)newvol - (int64_t)ax_out_vol) * n / 96;
        int32_t r = ax_clamp16((int64_t)ax_R[n] * v >> 15), l = ax_clamp16((int64_t)ax_L[n] * v >> 15);
        if (o) { o[4 * n] = (uint8_t)(r >> 8); o[4 * n + 1] = (uint8_t)r; o[4 * n + 2] = (uint8_t)(l >> 8); o[4 * n + 3] = (uint8_t)l; }
    }
    ax_out_vol = newvol;
    uint8_t *s = surround ? (uint8_t *)gx_phys(surround & 0x3FFFFFFFu, 384) : NULL;
    if (s) for (int n = 0; n < 96; n++) { uint32_t v = (uint32_t)ax_S[n]; s[4 * n] = (uint8_t)(v >> 24); s[4 * n + 1] = (uint8_t)(v >> 16); s[4 * n + 2] = (uint8_t)(v >> 8); s[4 * n + 3] = (uint8_t)v; }
}

/* one command list: a = its address, words = its length from the 0xBABE mail */
static void ax_list(uint32_t a, uint32_t words)
{
    a &= 0x3FFFFFFFu;
    if (ax_style < 0) {
        int nw = ax_fits(a, words, 0), od = ax_fits(a, words, 1);
        if (nw != od) ax_style = od > nw;                  /* decided once, for good */
    }
    int old = ax_style == 1;
    const int *args = old ? ax_args_old : ax_args_new;
    ax_lists++;
    memset(ax_L, 0, sizeof ax_L); memset(ax_R, 0, sizeof ax_R); memset(ax_S, 0, sizeof ax_S); memset(ax_aux, 0, sizeof ax_aux);
    uint32_t i = 0;
    for (int guard = 0; guard < 512 && i < words + 4; guard++) {
        uint32_t c = ax_rd16(a + 2 * i), p = a + 2 * i + 2;
        if (c > 15) { i++; continue; }
        if (args[c] < 0) break;
        if (c == 0) {                                     /* SETUP: starting values of left, right, surround */
            uint32_t t = ax_rd32(p) & 0x3FFFFFFFu;
            int32_t *buf[3] = {ax_L, ax_R, ax_S};
            for (int k = 0; k < 3; k++) {
                int32_t v = (int32_t)ax_rd32(t + 6 * k), d = (int16_t)ax_rd16(t + 6 * k + 4);
                for (int j = 0; j < 96; j++) buf[k][j] = v ? v + j * d : 0;
            }
        } else if (c >= 1 && c <= 3) {                    /* sound the game worked out itself, added in */
            uint32_t t = ax_rd32(p) & 0x3FFFFFFFu;
            for (int j = 0; j < 96; j++) {
                int32_t v = (int32_t)ax_rd32(t + 4 * j);
                if (c == 1) { ax_L[j] += v; ax_R[j] += v; }
                else if (c == 2) { ax_L[j] -= v; ax_R[j] += v; }
                else { ax_L[j] += v; ax_R[j] -= (int32_t)ax_rd32(t + 384 + 4 * j); }
            }
        } else if (old ? (c >= 6 && c <= 8) : (c >= 5 && c <= 7)) {   /* an effect send: out to the game, its result back in */
            int x = (int)c - (old ? 6 : 5);
            uint32_t v = ax_rd16(p), wa = ax_rd32(p + 2) & 0x3FFFFFFFu, ra = ax_rd32(p + 6) & 0x3FFFFFFFu;
            uint8_t *w = wa ? (uint8_t *)gx_phys(wa, 3 * 384) : NULL;
            if (w) for (int ch = 0; ch < 3; ch++) for (int j = 0; j < 96; j++) {
                uint32_t q = (uint32_t)ax_aux[x][ch][j]; uint8_t *o = w + ch * 384 + 4 * j;
                o[0] = (uint8_t)(q >> 24); o[1] = (uint8_t)(q >> 16); o[2] = (uint8_t)(q >> 8); o[3] = (uint8_t)q;
            }
            if (ra && gx_phys(ra, 3 * 384)) {
                int32_t *dst[3] = {ax_L, ax_R, ax_S};
                for (int j = 0; j < 96; j++) {
                    int64_t g = (int64_t)ax_aux_vol[x] + ((int64_t)v - (int64_t)ax_aux_vol[x]) * j / 96;
                    for (int ch = 0; ch < 3; ch++) dst[ch][j] += (int32_t)((int64_t)(int32_t)ax_rd32(ra + (uint32_t)ch * 384 + 4 * (uint32_t)j) * g >> 15);
                }
            }
            ax_aux_vol[x] = v;
        } else if (old && c == 4) ax_pb_list = ax_rd32(p);
        else if ((old && c == 5) || (!old && c == 4)) ax_process(old ? ax_pb_list : ax_rd32(p));
        else if (old ? (c == 0x0C || c == 0x0D) : (c == 0x0B || c == 0x0C)) {
            if (old) ax_output(ax_rd32(p), ax_rd32(p + 4), 0x8000);
            else ax_output(ax_rd32(p + 2), ax_rd32(p + 6), ax_rd16(p));
        } else if (old ? c == 0x0E : c == 0x0D) {         /* controller speakers: silence for now */
            for (int k = 0; k < 4; k++) { uint8_t *w = (uint8_t *)gx_phys(ax_rd32(p + 4 * k) & 0x3FFFFFFFu, 36); if (w) memset(w, 0, 36); }
        }
        i += 1 + (uint32_t)args[c];
    }
}

static int dsp_boot_next, dsp_list_next;
static uint32_t dsp_list_words;
static unsigned long long dsp_tasks, dsp_lists, aid_buffers;
static uint32_t dsp_seen[24];
static unsigned dsp_seen_n;

static void dsp_cpu_mail(uint32_t m)
{
    if (dsp_seen_n < 24 && !dsp_boot_next && !dsp_list_next) {
        int dup = 0;
        for (unsigned i = 0; i < dsp_seen_n; i++) dup |= dsp_seen[i] == m;
        if (!dup) dsp_seen[dsp_seen_n++] = m;
    }
    if (dsp_boot_next) {                                  /* the start address: the program runs */
        dsp_boot_next = 0;
        dsp_tasks++;
        dsp_push_mail(0xDCD10000u, 1);                    /* "initialised" */
        return;
    }
    if (dsp_list_next) {                                  /* a command list's address */
        dsp_list_next = 0;
        dsp_lists++;
        { int was = g_phase; g_phase = 2; uint64_t t0 = tb_now(); ax_list(m, dsp_list_words); hic_note(2, tb_now() - t0); g_phase = was; }   /* mix this frame's sound */
        dsp_push_mail(0xDCD10002u, 1);                    /* "done with this frame" */
        return;
    }
    if (m == 0x80F3D001u) { dsp_boot_next = 1; return; }
    if ((m >> 16) == 0xBABEu) { dsp_list_next = 1; dsp_list_words = m & 0xFFFFu; return; }
    if (m == 0xCDD10000u) dsp_push_mail(0xDCD10001u, 1);  /* resume */
}

static void aram_dma(void)
{
    uint32_t mm = ((uint32_t)dsp16[0x20 / 2] << 16 | dsp16[0x22 / 2]) & 0x1FFFFFE0u;   /* (the Wii's second memory too) */
    uint32_t ar = ((uint32_t)dsp16[0x24 / 2] << 16 | dsp16[0x26 / 2]) & 0x03FFFFE0u;
    uint32_t cnt = (uint32_t)dsp16[0x28 / 2] << 16 | dsp16[0x2A / 2];
    uint32_t len = cnt & 0x7FFFFFE0u;
    int to_mem = (int)(cnt >> 31);
    for (uint32_t i = 0; i < len; i++) {
        uint32_t m = 0x80000000u | (mm + i), r = 0x90000000u | ((ar + i) & 0x03FFFFFFu);
        if (to_mem) MEM_WRITE8(m, MEM_READ8(r));
        else MEM_WRITE8(r, MEM_READ8(m));
    }
    dsp16[DSP_CSR] |= 0x20;   /* ARINT: transfer finished */
}

static uint32_t dsp_read16(uint32_t a)
{
    unsigned i = (a & 0x3Eu) / 2;
    switch (i) {
    case 0: return dsp16[0] & 0x7FFFu;                 /* CPU->DSP mail: already picked up */
    case 2: return dsp_mail_count ? dsp_mail[dsp_mail_head] >> 16 : 0;
    case 3:
        if (!dsp_mail_count) return 0;
        {
            uint32_t m = dsp_mail[dsp_mail_head];
            dsp_mail_head = (dsp_mail_head + 1) % 16;
            dsp_mail_count--;
            return m & 0xFFFFu;
        }
    case DSP_CSR: return dsp16[DSP_CSR] & ~0x0E03u;     /* reset, busy and init all finished */
    case 0x3A / 2: {                                     /* audio DMA: blocks still to play */
        uint64_t now = tb_now();
        uint32_t blocks = dsp16[0x36 / 2] & 0x7FFFu;
        if (!(dsp16[0x36 / 2] & 0x8000) || !aid_next || !aid_period || now >= aid_next) return 0;
        return (uint32_t)((aid_next - now) * blocks / aid_period);
    }
    }
    return dsp16[i];
}

static void dsp_write16(uint32_t a, uint32_t v)
{
    unsigned i = (a & 0x3Eu) / 2;
    v &= 0xFFFFu;
    if (i == DSP_CSR) {
        uint32_t flags = 0xA8u;                         /* AIDINT, ARINT, DSPINT: write 1 to clear */
        uint32_t old = dsp16[DSP_CSR];
        dsp16[DSP_CSR] = (uint16_t)((v & ~flags) | (old & flags & ~v));
        if (v & 1) {                                    /* reset: mailboxes empty, reset done */
            dsp_mail_head = dsp_mail_count = 0;
            dsp16[DSP_CSR] &= (uint16_t)~1u;
        }
        if ((old & 4) && !(v & 4) && !(v & 1))          /* halt released: its program starts and says hello */
            dsp_push_mail(0x8071FEEDu, 0);
        irq_update();
        return;
    }
    dsp16[i] = (uint16_t)v;
    if (i == 1) dsp_cpu_mail((uint32_t)dsp16[0] << 16 | v);   /* low half written: the mail is sent */
    if (i == 0x2A / 2) aram_dma();                      /* writing the length's low half starts it */
    if (i == 0x36 / 2 && !(v & 0x8000)) aid_next = 0;   /* audio DMA stopped */
    irq_update();
}

static uint32_t dsp_read(uint32_t a, int bits)
{
    if (bits == 32) return dsp_read16(a) << 16 | dsp_read16(a + 2);
    if (bits == 8) return (dsp_read16(a & ~1u) >> ((a & 1) ? 0 : 8)) & 0xFF;
    return dsp_read16(a);
}

static void dsp_write(uint32_t a, uint32_t v, int bits)
{
    if (bits == 32) { dsp_write16(a, v >> 16); dsp_write16(a + 2, v); }
    else dsp_write16(a, v);
}

/* ------------------------------------------------------------ IPC + IOS
   The game talks to IOS (the Wii's own OS on its second processor) through
   two registers: it puts a request's address in PPCMSG and sets "go" in
   PPCCTRL. IOS acknowledges, works, then puts the answer's address in ARMMSG,
   each time raising an interrupt. Here the IOS side is answered by the
   runtime, the way Dolphin does it ("high-level emulation"). */

volatile int g_irq_pending;
int g_poll_count;
static uint32_t pi_mask;                                  /* CC003004 */

__declspec(dllimport) int __stdcall QueryPerformanceCounter(long long *count);
__declspec(dllimport) int __stdcall QueryPerformanceFrequency(long long *freq);
/* The Wii's time base runs at 243 MHz / 4. */
static uint64_t tb_now(void)
{
    /* the PC's steady counter: the date-and-time clock can be set back while the game runs */
    static long long c0, f;
    long long c;
    if (!f) { QueryPerformanceCounter(&c0); QueryPerformanceFrequency(&f); }
    QueryPerformanceCounter(&c);
    uint64_t d = (uint64_t)(c - c0), q = (uint64_t)f;
    return d / q * 60750000u + d % q * 60750000u / q;
}

/* Video: the display interrupts DI0-DI3 (CC002030-3F). Bit 28 = enabled,
   bit 31 = happened. Here they happen once per frame, 60 times a second. */
static uint32_t vi_di[4];
static uint64_t vi_frame;
static unsigned long long vi_frames;
static int is_vi_di(uint32_t a) { return (a & 0xFFFFFFF0u) == 0xCC002030u; }
static int vi_irq(void)
{
    for (int i = 0; i < 4; i++) if ((vi_di[i] & 0x90000000u) == 0x90000000u) return 1;
    return 0;
}
static uint32_t vi_read(uint32_t a, int bits)
{
    uint32_t v = vi_di[(a >> 2) & 3];
    if (bits == 32) return v;
    return (a & 2) ? (v & 0xFFFFu) : (v >> 16);
}
static void vi_write(uint32_t a, uint32_t v, int bits)
{
    uint32_t *r = &vi_di[(a >> 2) & 3];
    if (bits == 32) *r = v;
    else if (a & 2) *r = (*r & 0xFFFF0000u) | (v & 0xFFFFu);
    else *r = (*r & 0xFFFFu) | (v << 16);
}

/* Timer: the CPU's decrementer (SPR 22) counts down with the time base and
   raises its own exception when it passes zero. The OS's alarms use it. */
static uint64_t dec_deadline;
static int dec_armed, dec_pending;
static unsigned long long dec_fires;
static uint64_t dec_set_v, dec_late_max;                  /* what the game set last; the latest a timer ever came */
static unsigned long long dec_long_n;                     /* times a wait of over 20 s ran to its end */

/* ------------------------------------------------------------ graphics
   The game streams graphics commands to CC008000. Nothing is drawn yet, but
   the runtime reads the stream: that is how it knows when the game asks the
   graphics chip "tell me when you're done" (pixel engine interrupts). */
static void irq_update(void);
static uint8_t *gx_buf;
static size_t gx_len, gx_cap;
static uint32_t cp_reg[256];                  /* vertex formats live here */
static uint16_t pe_ctrl, pe_token;            /* CC00100A, CC00100E */
/* The graphics chip on a thread of its own, like on the real console: it reads the game's commands from
   the ring while the game works on. It tells the game through the same signals the chip has (token,
   finished, breakpoint); the game's thread picks them up at its next check. Without the thread (tests)
   the game's thread reads the commands itself. */
static int chip_on, chip_hold, chip_busy, chip_asleep, chip_event, chip_frame, chip_phase;
static void *chip_bell;
static void irq_update(void);
static void chip_signal(void)                             /* something the game may be waiting for has happened */
{
    if (!chip_on) { irq_update(); return; }
    __atomic_store_n(&chip_event, 1, __ATOMIC_SEQ_CST);
    __atomic_fetch_or(&g_irq_pending, 4, __ATOMIC_SEQ_CST);   /* "look": the game's thread works out the rest */
}
static unsigned long long gx_draws, gx_done, gx_tokens, gx_frames, gx_unknown, gx_dlists, gx_lost;

static uint32_t gx_be32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
static int gx_comp(int fmt) { static const int s[8] = {1, 1, 2, 2, 4, 0, 0, 0}; return s[fmt & 7]; }
static int gx_index(int mode) { return mode == 2 ? 1 : mode == 3 ? 2 : 0; }

/* Bytes per vertex for vertex format f: which parts are present (VCD) and in
   what number format (VAT). */
static int gx_vertex_size(int f)
{
    uint32_t lo = cp_reg[0x50], hi = cp_reg[0x60], a = cp_reg[0x70 + f], b = cp_reg[0x80 + f], c = cp_reg[0x90 + f];
    int size = 0, m;
    for (int i = 0; i <= 8; i++) size += (lo >> i) & 1;           /* matrix indices */
    m = (lo >> 9) & 3;                                            /* position */
    size += m == 1 ? ((a & 1) ? 3 : 2) * gx_comp((a >> 1) & 7) : gx_index(m);
    m = (lo >> 11) & 3;                                           /* normal (or normal+binormal+tangent) */
    if (m == 1) size += (((a >> 9) & 1) ? 9 : 3) * gx_comp((a >> 10) & 7);
    else size += gx_index(m) * ((((a >> 9) & 1) && (a >> 31)) ? 3 : 1);
    static const int csz[8] = {2, 3, 4, 2, 3, 4, 4, 4};
    for (int k = 0; k < 2; k++) {                                 /* colours */
        m = (lo >> (13 + 2 * k)) & 3;
        size += m == 1 ? csz[(a >> (14 + 4 * k)) & 7] : gx_index(m);
    }
    int cnt[8] = {(int)(a >> 21) & 1, (int)b & 1, (int)(b >> 9) & 1, (int)(b >> 18) & 1,
                  (int)(b >> 27) & 1, (int)(c >> 5) & 1, (int)(c >> 14) & 1, (int)(c >> 23) & 1};
    int fmt[8] = {(int)(a >> 22) & 7, (int)(b >> 1) & 7, (int)(b >> 10) & 7, (int)(b >> 19) & 7,
                  (int)(b >> 28) & 7, (int)(c >> 6) & 7, (int)(c >> 15) & 7, (int)(c >> 24) & 7};
    for (int t = 0; t < 8; t++) {                                 /* texture coordinates */
        m = (hi >> (2 * t)) & 3;
        size += m == 1 ? (cnt[t] ? 2 : 1) * gx_comp(fmt[t]) : gx_index(m);
    }
    return size;
}

@@GPU_API@@
/* ---- the picture: a small software copy of the Wii's graphics chip ----
   It follows the chip's own steps: vertices go through the matrices the game
   loaded (XF), become pixels, get coloured by the texture stages (TEV) and are
   blended into a 640x528 picture (the EFB). Each time the game copies that
   picture to the screen, it is shown in a window. */
#define EFB_W 640
#define EFB_H 528
static uint32_t xf_raw[0x1000], xf_reg[0x100], bp_reg[256], bp_mask = 0xFFFFFFu;
static uint8_t tmem[0x100000];
static uint32_t efb_c[EFB_W * EFB_H], efb_z[EFB_W * EFB_H];
static uint32_t gx_shown[EFB_W * EFB_H];
static int gx_shown_w, gx_shown_h;
/* A fingerprint of each shown picture: 32 x 24 cells of brightness. The button tester
   compares them to see whether a press changed the screen (e.g. moved a menu cursor). */
static uint8_t gx_sig[2][768];
static int gx_sig_cur;
static unsigned long long gx_sig_n;
static void gx_make_sig(void)
{
    int w = gx_shown_w, h = gx_shown_h;
    if (w < 32 || h < 24) return;
    uint8_t *o = gx_sig[gx_sig_cur ^ 1];
    for (int cy = 0; cy < 24; cy++)
        for (int cx = 0; cx < 32; cx++) {
            unsigned sum = 0;
            for (int sy = 0; sy < 4; sy++)
                for (int sx = 0; sx < 4; sx++) {
                    int x = (cx * 4 + sx) * w / 128, y = (cy * 4 + sy) * h / 96;
                    uint32_t p = gx_shown[(size_t)y * (size_t)w + (size_t)x];
                    sum += ((p >> 16 & 255u) * 3u + (p >> 8 & 255u) * 6u + (p & 255u)) / 10u;
                }
            o[cy * 32 + cx] = (uint8_t)(sum / 16u);
        }
    __atomic_store_n(&gx_sig_cur, gx_sig_cur ^ 1, __ATOMIC_RELEASE);
    __atomic_add_fetch(&gx_sig_n, 1, __ATOMIC_RELEASE);
}
static int gx_sig_cells(const uint8_t *a, const uint8_t *b)   /* how many cells clearly differ */
{
    int n = 0;
    for (int i = 0; i < 768; i++) n += abs((int)a[i] - (int)b[i]) > 24;
    return n;
}
static int tev_reg[4][4], tev_k[4][4];            /* PREV, C0, C1, C2 and the 4 constant colours */
static int gx_show;                               /* main() turns the window on */
static void *gx_hwnd;
static unsigned long long gx_tris, gx_pixels, gx_tex_copies, gx_tex_fmts, gx_lines, gx_render_us, gx_presents, gx_skipped;
static int gx_skip;                               /* this picture isn't drawn: drawing is too slow to draw every one */
static uint64_t gx_frame_us, gx_next_draw;
static void gx_window_show(void);
static void gx_pump(void);
static void gx_window_open(void);
static void hint_say(int which, int press);
enum { HINT_NONE, HINT_CLICK, HINT_POINT, HINT_MENU, HINT_FIGHT, HINT_PAD_POINT, HINT_PAD_MENU, HINT_PAD_FIGHT,
       HINT_PS_POINT, HINT_PS_MENU, HINT_PS_FIGHT, HINT_SW_POINT, HINT_SW_MENU, HINT_SW_FIGHT,
       HINT_Q_DIR, HINT_Q_SHAKE, HINT_Q_PRS, HINT_QP_DIR, HINT_QP_SHAKE, HINT_QP_PRS,
       HINT_F6_OFF, HINT_F6_BODY, HINT_F6_ALL, HINT_F6_NO, HINT_P2_IN, HINT_P2_OUT, HINT_N };
static int hint_mode;                                     /* help bar: 0 by itself, 1 always, 2 never (F1) */
static int shape_mode;                                    /* F7: 0 as the game draws, 1 always 4:3, 2 always 16:9 */
static int pic_nice = 1;                                  /* smooth and sharp picture; F9 switches it off and on */
static void gx_window_blit(void);
static void pic_hand_over(void);
static _Thread_local uint8_t *tmem_cur = tmem;            /* each drawing thread has its own copy */
static _Thread_local int gx_band_id, gx_band_n;           /* which rows this thread draws */
static _Thread_local unsigned long long gx_px_local;
static int gx_nw;                                         /* drawing threads (0 = draw at once) */
static void gx_save_screen(void);

__declspec(dllimport) int __stdcall QueryPerformanceCounter(long long *count);
__declspec(dllimport) int __stdcall QueryPerformanceFrequency(long long *freq);
static uint64_t host_us(void)
{
    static long long f;
    long long c;
    if (!f) QueryPerformanceFrequency(&f);
    QueryPerformanceCounter(&c);
    return f ? (uint64_t)(c / f) * 1000000u + (uint64_t)(c % f) * 1000000u / (uint64_t)f : 0;
}

static float f_of(uint32_t u) { float f; memcpy(&f, &u, 4); return f; }
/* Which shape does the game draw for, 4:3 or 16:9? Its own camera tells: how much wider than high it looks.
   Counted in triangles: [0] 4:3, [1] 16:9, [2] can't tell (flat pictures, small side views). */
static unsigned shape_tris[3];
static float shape_more = 1;                              /* below 1: the camera sees more to both sides (F7 on 16:9, the game drawing for 4:3) */
static int shape_now = 2, shape_wide;                     /* shape_wide: what the window shows */
static float shape_ratio;                                 /* the last one measured */
static int gx_shown_h;
static float xff(unsigned a) { return f_of(a < 0x1000 ? xf_raw[a] : xf_reg[(a - 0x1000) & 0xFF]); }
static const uint8_t *gx_phys(uint32_t ph, uint32_t n)   /* where a graphics address is, or NULL */
{
    ph &= 0x3FFFFFFFu;
    if (ph < MEM1_SIZE && n <= MEM1_SIZE - ph) return mem1 + ph;
    if (ph >= 0x10000000u && ph < 0x10000000u + MEM2_SIZE && n <= 0x10000000u + MEM2_SIZE - ph) return mem2 + (ph - 0x10000000u);
    return NULL;
}
/* Pictures the game copies from the screen into textures. The drawing threads make them a
   little later than the real chip would, and by then the game may use that memory for
   something else. So they go into private memory (same offsets as the console's memory), and
   at the moment of the copy the game's memory only gets a mark that says where to look. Once
   the game writes something else there the mark is gone, and its memory counts again. */
static uint8_t gx_own1[MEM1_SIZE], gx_own2[MEM2_SIZE];
#define GX_MARK1 0x5EFBC0B1u
#define GX_MARK2 0x9D37E6A5u
static uint8_t *gx_own(uint32_t ph, uint32_t n)
{
    ph &= 0x3FFFFFFFu;
    if (ph < MEM1_SIZE && n <= MEM1_SIZE - ph) return gx_own1 + ph;
    if (ph >= 0x10000000u && ph < 0x10000000u + MEM2_SIZE && n <= 0x10000000u + MEM2_SIZE - ph) return gx_own2 + (ph - 0x10000000u);
    return NULL;
}
static void gx_mark32(uint8_t *p, uint32_t v) { p[0] = (uint8_t)(v >> 24); p[1] = (uint8_t)(v >> 16); p[2] = (uint8_t)(v >> 8); p[3] = (uint8_t)v; }
static uint32_t gx_get32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }
static void gx_mark(uint32_t ph, uint32_t n)              /* every 32 bytes: the mark and the address, twice */
{
    uint8_t *p = (uint8_t *)gx_phys(ph, n);
    if (!p) return;
    for (uint32_t i = 0; i + 32 <= n; i += 32)
        for (uint32_t j = 0; j < 32; j += 16) {
            gx_mark32(p + i + j, GX_MARK1); gx_mark32(p + i + j + 4, ph + i);
            gx_mark32(p + i + j + 8, GX_MARK2); gx_mark32(p + i + j + 12, ~(ph + i));
        }
}
/* Where a texture's bytes are: the game's memory, or the private copy behind a mark
   (also when the game moved the marked bytes somewhere else). */
static const uint8_t *gx_tex_mem(uint32_t ph, uint32_t n, int *copied)
{
    const uint8_t *p = gx_phys(ph, n);
    *copied = 0;
    if (!p || n < 32 || gx_get32(p) != GX_MARK1 || gx_get32(p + 8) != GX_MARK2) return p;
    uint32_t at = gx_get32(p + 4);
    if (gx_get32(p + 12) != ~at || memcmp(p, p + 16, 16)) return p;
    const uint8_t *q = gx_own(at, n);
    if (!q) return p;
    *copied = 1;
    return q;
}
/* Games send thousands of tiny draw commands a picture with the same settings. The set-up is
   only worked out (and handed to the helpers) again after a setting really changed. */
static int gx_dirty = 1;
static int gx_drop;                                       /* this picture will not be drawn: don't record it */
static void xf_write(uint32_t a, uint32_t v)
{
    if (a < 0x1000) xf_raw[a] = v;                        /* matrices and lights: read fresh for every vertex */
    else if (a < 0x1100 && xf_reg[a - 0x1000] != v) { xf_reg[a - 0x1000] = v; gx_dirty = 1; }
}
static void xf_load(const uint8_t *p)
{
    uint32_t h = gx_be32(p + 1), a = h & 0xFFFFu, n = ((h >> 16) & 0xFFFFu) + 1;
    for (uint32_t i = 0; i < n; i++) xf_write(a + i, gx_be32(p + 5 + 4 * i));
}
static void xf_load_indexed(const uint8_t *p)    /* matrices fetched from a table in memory */
{
    uint32_t v = gx_be32(p + 1), arr = 12 + ((p[0] >> 3) & 3);
    uint32_t idx = v >> 16, n = ((v >> 12) & 15) + 1, a = v & 0xFFF;
    const uint8_t *q = gx_phys(cp_reg[0xA0 + arr] + idx * (cp_reg[0xB0 + arr] & 0xFF), n * 4);
    if (q) for (uint32_t i = 0; i < n; i++) xf_write(a + i, gx_be32(q + 4 * i));
}

/* ---- vertices ---- */
typedef struct { float p[4]; float c[2][4]; float t[8][3]; int kept; } GxVert;   /* kept: its number (from 1) in the recorded picture, triangles can point to it; 0: not stored yet */

static float gx_rd(const uint8_t *q, int fmt, float scale, int k)
{
    switch (fmt) {
    case 0: return (float)q[k] * scale;
    case 1: return (float)(int8_t)q[k] * scale;
    case 2: return (float)(uint16_t)(q[2 * k] << 8 | q[2 * k + 1]) * scale;
    case 3: return (float)(int16_t)(q[2 * k] << 8 | q[2 * k + 1]) * scale;
    default: return f_of(gx_be32(q + 4 * k));
    }
}
static void gx_vcolor(const uint8_t *q, int fmt, float *c)
{
    unsigned r = 255, g = 255, b = 255, a = 255;
    if (q) switch (fmt) {
    case 0: { unsigned v = (unsigned)q[0] << 8 | q[1]; r = (v >> 11) * 255 / 31; g = ((v >> 5) & 63) * 255 / 63; b = (v & 31) * 255 / 31; break; }
    case 1: case 2: r = q[0]; g = q[1]; b = q[2]; break;
    case 3: { unsigned v = (unsigned)q[0] << 8 | q[1]; r = (v >> 12) * 17; g = ((v >> 8) & 15) * 17; b = ((v >> 4) & 15) * 17; a = (v & 15) * 17; break; }
    case 4: { unsigned v = (unsigned)q[0] << 16 | (unsigned)q[1] << 8 | q[2];
              r = (v >> 18) * 255 / 63; g = ((v >> 12) & 63) * 255 / 63; b = ((v >> 6) & 63) * 255 / 63; a = (v & 63) * 255 / 63; break; }
    default: r = q[0]; g = q[1]; b = q[2]; a = q[3]; break;
    }
    c[0] = (float)r / 255.f; c[1] = (float)g / 255.f; c[2] = (float)b / 255.f; c[3] = (float)a / 255.f;
}
static float gx_clamp1(float v) { return v < 0 ? 0 : v > 1 ? 1 : v; }

/* The game's lights (up to 8, kept at 0x600 in the transform unit, 16 words each: colour, angle fade
   a0 a1 a2, distance fade k0 k1 k2, position, direction), added onto the ambient like the chip does.
   ctl: one channel's settings; alpha: 0 = add to red/green/blue, 1 = add to alpha. */
static void gx_lights(uint32_t ctl, const float *pos, const float *n, float *acc, int alpha)
{
    uint32_t mask = ((ctl >> 2) & 15) | ((ctl >> 7) & 0xF0);
    if (!(ctl & 2) || !mask) return;
    int dif = (ctl >> 7) & 3, att = (ctl >> 9) & 3;
    for (int i = 0; i < 8; i++) {
        if (!(mask >> i & 1)) continue;
        unsigned b = 0x600 + (unsigned)i * 16;
        uint32_t col = xf_raw[b + 3];
        float L[3] = {xff(b + 10) - pos[0], xff(b + 11) - pos[1], xff(b + 12) - pos[2]};
        float D[3] = {xff(b + 13), xff(b + 14), xff(b + 15)};
        float d2 = L[0] * L[0] + L[1] * L[1] + L[2] * L[2], d = sqrtf(d2), a = 1;
        if (d > 0) { L[0] /= d; L[1] /= d; L[2] /= d; } else { L[0] = n[0]; L[1] = n[1]; L[2] = n[2]; }
        float nl = L[0] * n[0] + L[1] * n[1] + L[2] * n[2];
        if (att == 1) {                                   /* shiny highlight */
            float h = nl >= 0 ? D[0] * n[0] + D[1] * n[1] + D[2] * n[2] : 0;
            if (h < 0) h = 0;
            float k0 = xff(b + 7), k1 = xff(b + 8), k2 = xff(b + 9);
            if (dif) { float kl = sqrtf(k0 * k0 + k1 * k1 + k2 * k2); if (kl > 0) { k0 /= kl; k1 /= kl; k2 /= kl; } }
            float top = xff(b + 4) + xff(b + 5) * h + xff(b + 6) * h * h, bot = k0 + k1 * h + k2 * h * h;
            a = top <= 0 || bot == 0 ? 0 : top / bot;
        } else if (att == 3) {                            /* spot light with distance fade */
            float c = L[0] * D[0] + L[1] * D[1] + L[2] * D[2];
            if (c < 0) c = 0;
            float top = xff(b + 4) + xff(b + 5) * c + xff(b + 6) * c * c, bot = xff(b + 7) + xff(b + 8) * d + xff(b + 9) * d2;
            a = top <= 0 || bot == 0 ? 0 : top / bot;
        }
        if (dif == 1) a *= nl;
        else if (dif == 2) a *= nl > 0 ? nl : 0;
        if (alpha) acc[3] += a * (float)(col & 255) / 255.f;
        else for (int c2 = 0; c2 < 3; c2++) acc[c2] += a * (float)((col >> (24 - 8 * c2)) & 255) / 255.f;
    }
}

/* One vertex: read it, move it through the matrices, work out its colours and texture coordinates. */
static int gx_need_ras[2], gx_need_tc[8];                 /* what the stages of this draw read (set by gx_setup) */
/* How the points of this draw are laid out: worked out once, kept until the game changes a
   vertex setting (it draws thousands of tiny strips with the same one). */
typedef struct { int mode, fmt, nc, size; uint32_t stride, count; const uint8_t *base; float sc; } GxAttr;
static struct { int ok, f, bytes, mtx, pm, tm[8], has_nrm; GxAttr pos, nrm, col[2], tex[8]; } gx_pl;
static uint32_t gx_vc_new = 1;                            /* goes up when the same point data may mean something else */
static void gx_plan_attr(GxAttr *a, int mode, int arr, int size, int fmt, int nc, float sc)
{
    a->mode = mode; a->fmt = fmt; a->nc = nc; a->size = size; a->sc = sc;
    a->base = NULL; a->count = 0;
    if (mode < 2) return;
    uint32_t ph = cp_reg[0xA0 + arr] & 0x3FFFFFFFu, left = 0;
    if (ph < MEM1_SIZE) { a->base = mem1 + ph; left = MEM1_SIZE - ph; }
    else if (ph >= 0x10000000u && ph < 0x10000000u + MEM2_SIZE) { a->base = mem2 + (ph - 0x10000000u); left = 0x10000000u + MEM2_SIZE - ph; }
    a->stride = cp_reg[0xB0 + arr] & 0xFF;
    if (a->base && left >= (uint32_t)size) a->count = a->stride ? (left - (uint32_t)size) / a->stride + 1 : 65536;   /* indexes below this stay inside */
}
static int gx_vertex_size(int f);
static void gx_plan_make(int f)
{
    if (gx_pl.ok && gx_pl.f == f) return;
    uint32_t lo = cp_reg[0x50], hi = cp_reg[0x60], A = cp_reg[0x70 + f], B = cp_reg[0x80 + f], C = cp_reg[0x90 + f];
    uint32_t ma = cp_reg[0x30], mb = cp_reg[0x40];
    gx_pl.ok = 1; gx_pl.f = f; gx_pl.bytes = gx_vertex_size(f);
    gx_vc_new++;
    gx_pl.mtx = (int)(lo & 0x1FF);
    gx_pl.pm = (int)(ma & 63);
    for (int t = 0; t < 4; t++) { gx_pl.tm[t] = (int)(ma >> (6 + 6 * t)) & 63; gx_pl.tm[4 + t] = (int)(mb >> (6 * t)) & 63; }
    int fmt = (A >> 1) & 7, n3 = (A & 1) ? 3 : 2;
    gx_plan_attr(&gx_pl.pos, (lo >> 9) & 3, 0, n3 * gx_comp(fmt), fmt, n3, 1.0f / (float)(1u << ((A >> 4) & 31)));
    /* normal (for lights); binormal and tangent are skipped */
    int m = (lo >> 11) & 3, nbt = (A >> 9) & 1, nf = (A >> 10) & 7, sep = nbt && (A >> 31) && m != 1;
    gx_plan_attr(&gx_pl.nrm, m, 1, (nbt && !sep ? 9 : 3) * gx_comp(nf), nf, sep ? 2 * gx_index(m) : 0, nf == 1 || nf == 0 ? 1.0f / 64 : nf == 2 || nf == 3 ? 1.0f / 16384 : 1.0f);
    static const int csz[8] = {2, 3, 4, 2, 3, 4, 4, 4};
    for (int k = 0; k < 2; k++) { int cf = (A >> (14 + 4 * k)) & 7; gx_plan_attr(&gx_pl.col[k], (lo >> (13 + 2 * k)) & 3, 2 + k, csz[cf], cf, 4, 1); }
    int cnt[8] = {(int)(A >> 21) & 1, (int)B & 1, (int)(B >> 9) & 1, (int)(B >> 18) & 1,
                  (int)(B >> 27) & 1, (int)(C >> 5) & 1, (int)(C >> 14) & 1, (int)(C >> 23) & 1};
    int tf[8] = {(int)(A >> 22) & 7, (int)(B >> 1) & 7, (int)(B >> 10) & 7, (int)(B >> 19) & 7,
                 (int)(B >> 28) & 7, (int)(C >> 6) & 7, (int)(C >> 15) & 7, (int)(C >> 24) & 7};
    int ts[8] = {(int)(A >> 25) & 31, (int)(B >> 4) & 31, (int)(B >> 13) & 31, (int)(B >> 22) & 31,
                 (int)C & 31, (int)(C >> 9) & 31, (int)(C >> 18) & 31, (int)(C >> 27) & 31};
    for (int t = 0; t < 8; t++) gx_plan_attr(&gx_pl.tex[t], (hi >> (2 * t)) & 3, 4 + t, (cnt[t] ? 2 : 1) * gx_comp(tf[t]), tf[t], cnt[t] ? 2 : 1, 1.0f / (float)(1u << ts[t]));
}
static inline const uint8_t *gx_at(const GxAttr *a, const uint8_t **pp)   /* where this point's value is, or NULL */
{
    const uint8_t *p = *pp;
    if (a->mode == 1) { *pp += a->size; return p; }
    uint32_t idx;
    if (a->mode == 2) { idx = p[0]; *pp += 1; } else { idx = (uint32_t)p[0] << 8 | p[1]; *pp += 2; }
    return idx < a->count ? a->base + idx * a->stride : NULL;
}
static void gx_decode(const uint8_t *p, GxVert *v)
{
    int pm = gx_pl.pm, tm[8];
    memcpy(tm, gx_pl.tm, sizeof tm);
    if (gx_pl.mtx) {                                      /* the point names its own matrices */
        if (gx_pl.mtx & 1) pm = *p++ & 63;
        for (int t = 0; t < 8; t++) if ((gx_pl.mtx >> (1 + t)) & 1) tm[t] = *p++ & 63;
    }
    float pos[3] = {0, 0, 0}, nrm[3] = {0, 0, 1}, vc[2][4], tc[8][2];
    int has_nrm = 0;
    if (gx_pl.pos.mode) {
        const uint8_t *q = gx_at(&gx_pl.pos, &p);
        if (q) for (int k = 0; k < gx_pl.pos.nc; k++) pos[k] = gx_rd(q, gx_pl.pos.fmt, gx_pl.pos.sc, k);
    }
    if (gx_pl.nrm.mode) {
        const uint8_t *q = gx_at(&gx_pl.nrm, &p);
        p += gx_pl.nrm.nc;
        if (q) { for (int k = 0; k < 3; k++) nrm[k] = gx_rd(q, gx_pl.nrm.fmt, gx_pl.nrm.sc, k); has_nrm = 1; }
    }
    for (int k = 0; k < 2; k++) {
        if (gx_pl.col[k].mode) gx_vcolor(gx_at(&gx_pl.col[k], &p), gx_pl.col[k].fmt, vc[k]);
        else vc[k][0] = vc[k][1] = vc[k][2] = vc[k][3] = 1;
    }
    for (int t = 0; t < 8; t++) {
        const GxAttr *a = &gx_pl.tex[t];
        tc[t][0] = tc[t][1] = 0;
        if (!a->mode) continue;
        const uint8_t *q = gx_at(a, &p);
        if (q) { tc[t][0] = gx_rd(q, a->fmt, a->sc, 0); if (a->nc == 2) tc[t][1] = gx_rd(q, a->fmt, a->sc, 1); }
    }

    unsigned b = (unsigned)pm * 4;                        /* model -> view */
    float vx = xff(b) * pos[0] + xff(b + 1) * pos[1] + xff(b + 2) * pos[2] + xff(b + 3);
    float vy = xff(b + 4) * pos[0] + xff(b + 5) * pos[1] + xff(b + 6) * pos[2] + xff(b + 7);
    float vz = xff(b + 8) * pos[0] + xff(b + 9) * pos[1] + xff(b + 10) * pos[2] + xff(b + 11);
    float P[6];
    for (int i = 0; i < 6; i++) P[i] = f_of(xf_reg[0x20 + i]);
    if (xf_reg[0x26] == 0) {                              /* perspective */
        v->p[0] = (P[0] * vx + P[1] * vz) * shape_more; v->p[1] = P[2] * vy + P[3] * vz;
        v->p[2] = P[4] * vz + P[5];      v->p[3] = -vz;
    } else {                                              /* flat (menus, 2D) */
        v->p[0] = P[0] * vx + P[1]; v->p[1] = P[2] * vy + P[3];
        v->p[2] = P[4] * vz + P[5]; v->p[3] = 1;
    }

    float vn[3] = {0, 0, 1};                              /* the normal, turned like the model */
    if (has_nrm) {
        unsigned nb = 0x400 + (unsigned)(pm & 31) * 3;
        for (int r = 0; r < 3; r++) vn[r] = xff(nb + r * 3) * nrm[0] + xff(nb + r * 3 + 1) * nrm[1] + xff(nb + r * 3 + 2) * nrm[2];
        float l = sqrtf(vn[0] * vn[0] + vn[1] * vn[1] + vn[2] * vn[2]);
        if (l > 0) { vn[0] /= l; vn[1] /= l; vn[2] /= l; }
    }
    float vpos[3] = {vx, vy, vz};
    for (int k = 0; k < 2; k++) {                         /* colour channels: material x (ambient + lights) */
        if (!gx_need_ras[k]) continue;
        uint32_t cc = xf_reg[0x0E + k], ac = xf_reg[0x10 + k], mat = xf_reg[0x0C + k], amb = xf_reg[0x0A + k];
        float mc[4] = {(float)(mat >> 24) / 255.f, (float)((mat >> 16) & 255) / 255.f, (float)((mat >> 8) & 255) / 255.f, (float)(mat & 255) / 255.f};
        float am[4] = {(float)(amb >> 24) / 255.f, (float)((amb >> 16) & 255) / 255.f, (float)((amb >> 8) & 255) / 255.f, (float)(amb & 255) / 255.f};
        float lit[4];
        for (int i = 0; i < 4; i++) lit[i] = (((i < 3 ? cc : ac) >> 6) & 1) ? vc[k][i] : am[i];
        gx_lights(cc, vpos, vn, lit, 0);
        gx_lights(ac, vpos, vn, lit, 1);
        for (int i = 0; i < 3; i++) {
            float base = (cc & 1) ? vc[k][i] : mc[i];
            if (cc & 2) base *= gx_clamp1(lit[i]);
            v->c[k][i] = base;
        }
        float a = (ac & 1) ? vc[k][3] : mc[3];
        if (ac & 2) a *= gx_clamp1(lit[3]);
        v->c[k][3] = a;
    }

    int dual = xf_reg[0x12] & 1;
    for (int t = 0; t < 8; t++) {                         /* texture coordinates */
        if (!gx_need_tc[t]) continue;
        uint32_t g = xf_reg[0x40 + t];
        int row = (g >> 7) & 31;
        float in[4] = {0, 0, 1, 1};
        if (row == 0) { in[0] = pos[0]; in[1] = pos[1]; in[2] = pos[2]; }
        else if (row == 1) { in[0] = nrm[0]; in[1] = nrm[1]; in[2] = nrm[2]; }   /* shiny "environment" maps */
        else if (row >= 5 && row <= 12) { in[0] = tc[row - 5][0]; in[1] = tc[row - 5][1]; }
        if (!((g >> 2) & 1)) in[2] = 1;
        unsigned mt = (unsigned)tm[t] * 4;
        float s = xff(mt) * in[0] + xff(mt + 1) * in[1] + xff(mt + 2) * in[2] + xff(mt + 3) * in[3];
        float u = xff(mt + 4) * in[0] + xff(mt + 5) * in[1] + xff(mt + 6) * in[2] + xff(mt + 7) * in[3];
        float q = 1;
        if ((g >> 1) & 1) q = xff(mt + 8) * in[0] + xff(mt + 9) * in[1] + xff(mt + 10) * in[2] + xff(mt + 11) * in[3];
        if (((g >> 4) & 7) != 0) { s = in[0]; u = in[1]; q = 1; }
        if (dual) {
            uint32_t d = xf_reg[0x50 + t];
            unsigned pb = 0x500 + (d & 63) * 4;
            if ((d >> 8) & 1) { float l = sqrtf(s * s + u * u + q * q); if (l > 0) { s /= l; u /= l; q /= l; } }
            float s2 = xff(pb) * s + xff(pb + 1) * u + xff(pb + 2) * q + xff(pb + 3);
            float u2 = xff(pb + 4) * s + xff(pb + 5) * u + xff(pb + 6) * q + xff(pb + 7);
            float q2 = xff(pb + 8) * s + xff(pb + 9) * u + xff(pb + 10) * q + xff(pb + 11);
            s = s2; u = u2; q = (g >> 1) & 1 ? q2 : 1;
        }
        v->t[t][0] = s; v->t[t][1] = u; v->t[t][2] = q;
    }
}

/* ---- textures ---- */
typedef struct { int fmt, w, h, bw, bh, bb, bpr, ws, wt, palfmt; const uint8_t *data; uint32_t pal_off;
                 const uint32_t *rep; int rw, rh;          /* rep: your own picture in its place (texture pack) */
                 uint32_t *px; uint8_t *done; const uint8_t *raw;
                 uint64_t id; uint32_t own, mode; int copied, blade; } GxTex;     /* px: ready-made pixels (see gx_tc_find); done: which 8x8 pieces are ready */

static int c5(unsigned v) { return (int)((v << 3) | (v >> 2)); }
static int c6(unsigned v) { return (int)((v << 2) | (v >> 4)); }
static int c4(unsigned v) { return (int)(v * 17); }
static int c3(unsigned v) { return (int)((v << 5) | (v << 2) | (v >> 1)); }
static void gx_565(unsigned v, int *c) { c[0] = c5(v >> 11); c[1] = c6((v >> 5) & 63); c[2] = c5(v & 31); c[3] = 255; }
static void gx_5a3(unsigned v, int *c)
{
    if (v & 0x8000) { c[0] = c5((v >> 10) & 31); c[1] = c5((v >> 5) & 31); c[2] = c5(v & 31); c[3] = 255; }
    else { c[0] = c4((v >> 8) & 15); c[1] = c4((v >> 4) & 15); c[2] = c4(v & 15); c[3] = c3((v >> 12) & 7); }
}

/* ---- texture packs: your own pictures in place of the game's (like Dolphin's) ----
   If the folder LightsaberDuelsPC_textures/dump exists next to the report, every picture
   the game uses is saved there once, as tex_<w>x<h>_<fingerprint>_<format>.bmp.
   A .bmp with the same name in LightsaberDuelsPC_textures itself is shown instead
   (any size; 32-bit with see-through, or 24-bit). */
__declspec(dllimport) unsigned long __stdcall GetFileAttributesA(const char *name);
static void gx_put32(uint8_t *p, uint32_t v);
static int gx_pack_state;                                 /* 0 not checked, 1 off, 2 on */
static int gx_pack_dump;
static char gx_pack_dir[1100];
static unsigned long long gx_pack_dumped, gx_pack_used;
typedef struct { const uint8_t *data; uint32_t size, pal_off; int fmt, w, h; uint64_t quick, hash; const uint32_t *rep; int rw, rh, used, qte, blade; } GxPackEnt;
#define GX_PACK_MAX 8192
static GxPackEnt *gx_pack;
static int gx_pack_n;
static uint64_t gx_fnv(const uint8_t *p, size_t n, uint64_t h)
{
    for (size_t i = 0; i < n; i++) { h ^= p[i]; h *= 0x100000001B3ull; }
    return h;
}
static void gx_pack_init(void)
{
    gx_pack_state = 1;
    snprintf(gx_pack_dir, sizeof gx_pack_dir, "%s", g_report_path);
    char *a = strrchr(gx_pack_dir, '/'), *b = strrchr(gx_pack_dir, '\\');
    if (!a || (b && b > a)) a = b;
    size_t at = a ? (size_t)(a + 1 - gx_pack_dir) : 0;
    snprintf(gx_pack_dir + at, sizeof gx_pack_dir - at, "LightsaberDuelsPC_textures");
    unsigned long f = GetFileAttributesA(gx_pack_dir);
    if (f != 0xFFFFFFFFu && (f & 0x10)) {
        char d[1200];
        snprintf(d, sizeof d, "%s/dump", gx_pack_dir);
        f = GetFileAttributesA(d);
        gx_pack_dump = f != 0xFFFFFFFFu && (f & 0x10);
    }
    gx_pack = calloc(GX_PACK_MAX, sizeof *gx_pack);
    if (gx_pack) gx_pack_state = 2;
}
static uint32_t *gx_bmp_load(const char *path, int *w, int *h)  /* 24- or 32-bit .bmp -> ARGB, top row first */
{
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    uint8_t hd[54];
    uint32_t *img = NULL;
    if (fread(hd, 1, 54, f) == 54 && hd[0] == 'B' && hd[1] == 'M') {
        uint32_t off = hd[10] | hd[11] << 8 | hd[12] << 16 | (uint32_t)hd[13] << 24;
        int32_t bw = (int32_t)(hd[18] | hd[19] << 8 | hd[20] << 16 | (uint32_t)hd[21] << 24);
        int32_t bh = (int32_t)(hd[22] | hd[23] << 8 | hd[24] << 16 | (uint32_t)hd[25] << 24);
        int bpp = hd[28] | hd[29] << 8, comp = hd[30];
        int top_down = bh < 0;
        if (bh < 0) bh = -bh;
        if ((bpp == 24 || bpp == 32) && (comp == 0 || comp == 3) && bw > 0 && bh > 0 && bw <= 4096 && bh <= 4096) {
            size_t row = ((size_t)bw * (size_t)(bpp / 8) + 3) & ~(size_t)3;
            uint8_t *line = malloc(row);
            img = malloc((size_t)bw * (size_t)bh * 4);
            int any_alpha = 0;
            if (line && img && fseek(f, (long)off, SEEK_SET) == 0) {
                for (int y = 0; y < bh; y++) {
                    if (fread(line, 1, row, f) != row) { free(img); img = NULL; break; }
                    uint32_t *o = img + (size_t)(top_down ? y : bh - 1 - y) * (size_t)bw;
                    for (int x = 0; x < bw; x++) {
                        const uint8_t *q = line + (size_t)x * (size_t)(bpp / 8);
                        uint32_t al = bpp == 32 ? q[3] : 255;
                        any_alpha |= al != 0;
                        o[x] = al << 24 | (uint32_t)q[2] << 16 | (uint32_t)q[1] << 8 | q[0];
                    }
                }
                if (img && !any_alpha) for (size_t i = 0; i < (size_t)bw * (size_t)bh; i++) img[i] |= 0xFF000000u;   /* no see-through saved */
            } else { free(img); img = NULL; }
            free(line);
            if (img) { *w = bw; *h = bh; }
        }
    }
    fclose(f);
    return img;
}
static void gx_texel(const GxTex *t, int x, int y, int *c);
static void gx_bmp_save(const char *path, const GxTex *t)  /* 32-bit .bmp with see-through, top row first */
{
    FILE *f = fopen(path, "wb");
    if (!f) return;
    uint32_t n = (uint32_t)t->w * (uint32_t)t->h * 4;
    uint8_t hd[122];
    memset(hd, 0, sizeof hd);
    hd[0] = 'B'; hd[1] = 'M';
    gx_put32(hd + 2, 122 + n); gx_put32(hd + 10, 122); gx_put32(hd + 14, 108);
    gx_put32(hd + 18, (uint32_t)t->w); gx_put32(hd + 22, (uint32_t)-t->h); hd[26] = 1; hd[28] = 32; hd[30] = 3;
    gx_put32(hd + 34, n);
    gx_put32(hd + 54, 0x00FF0000u); gx_put32(hd + 58, 0x0000FF00u); gx_put32(hd + 62, 0x000000FFu); gx_put32(hd + 66, 0xFF000000u);
    hd[70] = 'B'; hd[71] = 'G'; hd[72] = 'R'; hd[73] = 's';   /* sRGB */
    fwrite(hd, 1, sizeof hd, f);
    GxTex plain = *t;
    plain.rep = NULL;
    for (int y = 0; y < t->h; y++)
        for (int x = 0; x < t->w; x++) {
            int c[4];
            gx_texel(&plain, x, y, c);
            uint8_t px[4] = {(uint8_t)c[2], (uint8_t)c[1], (uint8_t)c[0], (uint8_t)c[3]};
            fwrite(px, 1, 4, f);
        }
    fclose(f);
}
static const uint32_t *qte_icon(int idx);                 /* further down: button icons for the saber locks */
static const uint32_t *pc_art(int id, const GxTex *t, int *rw, int *rh);   /* ... and the other Wii pictures */
static uint64_t pc_hash(int id, int w, int h, int fmt);
static const uint64_t qte_hashes[7] = {0x834F694C84702321ull, 0x782880B8D95D0DC4ull, 0x85FCB9B9759D1EB6ull, 0x91905ADF4560D92Full,
                                       0xB98B4382F0FDE9BBull, 0x1E49D274660BB1E8ull, 0x22CB0C005B7833E7ull};
/* The lightsaber's textures (its blade, its glow, the trail): white or grey, the colour comes
   from elsewhere. Known by a fingerprint of their contents. */
static const uint64_t saber_tex[3] = {0xEC8C7B3A078A9F6Dull, 0x8B860F69077A8D79ull, 0x63F7089C0B6B8B43ull};
static void gx_pack_find(GxTex *t, uint32_t size)
{
    t->rep = NULL;
    t->blade = 0;
    if (gx_pack_state == 0) gx_pack_init();
    if (gx_pack_state != 2 || !t->data || !size) return;
    uint64_t quick = gx_fnv(t->data, size < 64 ? size : 64, 0xCBF29CE484222325ull);
    if (size > 128) quick = gx_fnv(t->data + size - 64, 64, quick);
    if (size > 256) quick = gx_fnv(t->data + size / 2, 64, quick);
    uint32_t slot = (uint32_t)(((uintptr_t)t->data >> 5) ^ (uint32_t)t->fmt * 977u ^ (uint32_t)t->w * 131u ^ (uint32_t)t->h) % GX_PACK_MAX;
    for (int probe = 0; probe < 32; probe++, slot = (slot + 1) % GX_PACK_MAX) {
        GxPackEnt *e = &gx_pack[slot];
        if (!e->used) break;
        if (e->data == t->data && e->size == size && e->fmt == t->fmt && e->w == t->w && e->h == t->h &&
            e->pal_off == t->pal_off && e->quick == quick) {
            t->blade = e->blade;
            if (e->qte > 7) { int rw, rh; const uint32_t *q = pc_art(e->qte - 8, t, &rw, &rh); if (q) { t->rep = q; t->rw = rw; t->rh = rh; } }
            else if (e->qte) { const uint32_t *q = qte_icon(e->qte - 1); if (q) { t->rep = q; t->rw = 256; t->rh = 256; } }
            else if (e->rep) { t->rep = e->rep; t->rw = e->rw; t->rh = e->rh; }
            return;
        }
    }
    if (gx_pack_n >= GX_PACK_MAX * 3 / 4) {              /* table nearly full (a video makes a new entry every frame): */
        static unsigned fresh;                            /* start it afresh; the pictures themselves stay cached */
        memset(gx_pack, 0, sizeof *gx_pack * GX_PACK_MAX);
        gx_pack_n = 0;
        if (!fresh++) { printf("Texture table full (videos): started afresh\n"); fflush(stdout); }
        slot = (uint32_t)(((uintptr_t)t->data >> 5) ^ (uint32_t)t->fmt * 977u ^ (uint32_t)t->w * 131u ^ (uint32_t)t->h) % GX_PACK_MAX;
    }
    uint64_t h = gx_fnv(t->data, size, 0xCBF29CE484222325ull);
    if (t->fmt >= 8 && t->fmt <= 10) {                   /* colour-table textures: the table is part of the look */
        uint32_t pn = (t->fmt == 8 ? 16 : 256) * 2;
        if (t->pal_off + pn <= sizeof tmem) h = gx_fnv(tmem + t->pal_off, pn, h);
    }
    char name[96], path[1300];
    snprintf(name, sizeof name, "tex_%dx%d_%016llX_%d.bmp", t->w, t->h, (unsigned long long)h, t->fmt);
    GxPackEnt *e = &gx_pack[slot];
    if (e->used) {                                       /* no free slot nearby: find one */
        for (int i = 0; i < GX_PACK_MAX && e->used; i++) e = &gx_pack[(slot + (uint32_t)i) % GX_PACK_MAX];
        if (e->used) return;
    }
    e->used = 1; e->data = t->data; e->size = size; e->fmt = t->fmt; e->w = t->w; e->h = t->h; e->pal_off = t->pal_off;
    e->quick = quick; e->hash = h; e->rep = NULL; e->qte = 0;
    e->blade = h == saber_tex[0] || h == saber_tex[1] || h == saber_tex[2];
    t->blade = e->blade;
    gx_pack_n++;
    snprintf(path, sizeof path, "%s/%s", gx_pack_dir, name);
    /* The game makes the same picture again for each screen (a new place in memory), and a video a new one
       every frame: the pictures that are there are read once per fingerprint and kept, also when the
       table starts afresh (an HD pack would otherwise be read again, and kept again, after each video). */
    typedef struct { uint64_t h; int fmt, w, h2, rw, rh; uint32_t *img; } PackPic;
    static PackPic *seen;
    static int nseen, cap;
    int si = -1;
    for (int i = 0; i < nseen; i++)
        if (seen[i].h == h && seen[i].fmt == t->fmt && seen[i].w == t->w && seen[i].h2 == t->h) { si = i; break; }
    if (si < 0) {
        PackPic q = {h, t->fmt, t->w, t->h, 0, 0, NULL};
        q.img = gx_bmp_load(path, &q.rw, &q.rh);
        if (q.img) {
            if (nseen == cap) {
                PackPic *g = realloc(seen, sizeof *seen * (size_t)(cap ? cap * 2 : 256));
                if (g) { seen = g; cap = cap ? cap * 2 : 256; }
            }
            if (nseen < cap) { seen[si = nseen++] = q; printf("Texture pack: %s used\n", name); fflush(stdout); }
            else free(q.img);
        }
    }
    int rw = si >= 0 ? seen[si].rw : 0, rh = si >= 0 ? seen[si].rh : 0;
    uint32_t *img = si >= 0 ? seen[si].img : NULL;
    if (img) { e->rep = img; e->rw = rw; e->rh = rh; t->rep = img; t->rw = rw; t->rh = rh; gx_pack_used++; }
    else {                                                /* one of the Wii's pictures? (your own picture of it wins) */
        if (t->w == 128 && t->h == 128 && t->fmt == 6)
            for (int i = 0; i < 7; i++)
                if (h == qte_hashes[i]) {
                    e->qte = i + 1;
                    const uint32_t *q = qte_icon(i);
                    if (q) { t->rep = q; t->rw = 256; t->rh = 256; }
                }
        for (int i = 0; i < 6; i++)
            if (h == pc_hash(i, t->w, t->h, t->fmt)) {
                e->qte = i + 8;
                int prw, prh;
                const uint32_t *q = pc_art(i, t, &prw, &prh);
                if (q) { t->rep = q; t->rw = prw; t->rh = prh; }
            }
    }
    if (gx_pack_dump) {
        snprintf(path, sizeof path, "%s/dump/%s", gx_pack_dir, name);
        if (GetFileAttributesA(path) == 0xFFFFFFFFu) { gx_bmp_save(path, t); gx_pack_dumped++; }
    }
}
/* ---- ready-made textures ----
   The game's packed textures are unpacked into plain pixels once and kept. The unpacking is
   done by the drawing threads, 8 x 8 pixels at a time, the first time a piece is needed (two
   threads doing the same piece write the same thing). Once a picture, and after
   each "textures changed" command, the game's memory is checked against a fingerprint; a changed texture gets a new place, and the old one is only
   given back when no thread can still be reading it. */
typedef struct { const uint8_t *data; uint32_t size, sum, seen, used; int fmt, w, h; uint32_t *px; uint8_t *raw; uint64_t id; } GxTc;
#define GX_TC_N 2048
static GxTc gx_tc[GX_TC_N];
static uint32_t gx_seq = 2;                               /* pictures handed to the drawing threads */
static uint32_t gx_tc_epoch = 1;                          /* goes up with every picture and every "textures changed" command */
static size_t gx_tc_bytes;
static unsigned long long gx_tc_made;
typedef struct { void *p; uint32_t at; size_t n; } GxOld;
static GxOld gx_old[4096];
static int gx_old_n;
static void gx_tc_drop(GxTc *e)
{
    if (e->px) {
        size_t n = ((size_t)e->w * (size_t)e->h) * 4 + (size_t)((e->w + 7) / 8) * (size_t)((e->h + 7) / 8) + e->size;
        if (gx_old_n < 4096) { gx_old[gx_old_n].p = e->px; gx_old[gx_old_n].at = gx_seq; gx_old[gx_old_n++].n = n; }   /* (full: rather lose it than risk it) */
        gx_tc_bytes -= n;
    }
    memset(e, 0, sizeof *e);
}
static void gx_tc_tidy(void)                              /* called when a picture goes out: the ones before the last two are finished */
{
    int k = 0;
    for (int i = 0; i < gx_old_n; i++) if (gx_old[i].at + 3 <= gx_seq) free(gx_old[i].p); else gx_old[k++] = gx_old[i];
    gx_old_n = k;
    if (gx_tc_bytes < ((size_t)320 << 20)) return;
    for (int i = 0; i < GX_TC_N; i++) if (gx_tc[i].px && gx_tc[i].used + 120 < gx_seq) gx_tc_drop(&gx_tc[i]);   /* not used for a while */
}
static uint32_t gx_tc_sum(const uint8_t *d, uint32_t n)   /* every byte counts: even one changed letter must be seen */
{
    uint64_t h[4] = {n, 1, 2, 3}, v[4];
    for (uint32_t i = 0; i + 32 <= n; i += 32) {          /* (sizes are always whole 32-byte blocks) */
        memcpy(v, d + i, 32);
        for (int k = 0; k < 4; k++) { h[k] = (h[k] ^ v[k]) * 0xFF51AFD7ED558CCDull; h[k] ^= h[k] >> 32; }
    }
    uint64_t x = (h[0] ^ (h[1] << 7 | h[1] >> 57)) * 0xC4CEB9FE1A85EC53ull ^ (h[2] << 19 | h[2] >> 45) ^ (h[3] << 37 | h[3] >> 27);
    return (uint32_t)(x ^ x >> 32);
}
static void gx_tc_find(GxTex *t, uint32_t size)
{
    t->px = NULL; t->done = NULL;
    if (!t->data || t->rep || size < 32 || (t->fmt >= 8 && t->fmt <= 10)) return;   /* colour-table ones depend on the table: not kept */
    uint32_t h = (uint32_t)(((uintptr_t)t->data >> 5) * 2654435761u) ^ (uint32_t)(t->fmt * 977 + t->w * 131 + t->h);
    GxTc *e = NULL, *oldest = NULL;
    for (uint32_t k = 0; k < 16; k++) {
        GxTc *c = &gx_tc[(h + k) % GX_TC_N];
        if (c->px && c->data == t->data && c->size == size && c->fmt == t->fmt && c->w == t->w && c->h == t->h) { e = c; break; }
        if (!oldest || (oldest->px && (!c->px || c->used < oldest->used))) oldest = c;
    }
    if (e && e->seen != gx_tc_epoch) { if (gx_tc_sum(t->data, size) != e->sum) { gx_tc_drop(e); oldest = e; e = NULL; } else e->seen = gx_tc_epoch; }
    if (!e) {
        size_t n = (size_t)t->w * (size_t)t->h, nd = (size_t)((t->w + 7) / 8) * (size_t)((t->h + 7) / 8);
        e = oldest;
        gx_tc_drop(e);
        e->px = calloc(1, n * 4 + nd + size);
        if (!e->px) return;
        e->raw = (uint8_t *)(e->px + n) + nd;             /* its own copy of the packed picture: a film may overwrite the game's before we draw */
        memcpy(e->raw, t->data, size);
        e->data = t->data; e->size = size; e->fmt = t->fmt; e->w = t->w; e->h = t->h; e->seen = gx_tc_epoch; e->sum = gx_tc_sum(e->raw, size);
        gx_tc_bytes += n * 4 + nd + size;
        e->id = ++gx_tc_made;
    }
    e->used = gx_seq;
    t->id = e->id;
    t->raw = e->raw;
    t->px = e->px; t->done = (uint8_t *)(e->px + (size_t)t->w * (size_t)t->h);
}
static void gx_texel(const GxTex *t, int x, int y, int *c);
static void gx_tc_piece(const GxTex *t, int x, int y)     /* unpack the 8 x 8 pixels around x, y */
{
    int x0 = x & ~7, y0 = y & ~7, x1 = x0 + 8 < t->w ? x0 + 8 : t->w, y1 = y0 + 8 < t->h ? y0 + 8 : t->h, c[4];
    GxTex u = *t;
    u.data = t->raw;
    for (int j = y0; j < y1; j++) for (int i = x0; i < x1; i++) {
        gx_texel(&u, i, j, c);
        t->px[(size_t)j * (size_t)t->w + (size_t)i] = (uint32_t)c[3] << 24 | (uint32_t)c[0] << 16 | (uint32_t)c[1] << 8 | (uint32_t)c[2];
    }
    __atomic_store_n(&t->done[(size_t)(y >> 3) * (size_t)((t->w + 7) >> 3) + (size_t)(x >> 3)], 1, __ATOMIC_RELEASE);
}
static inline uint32_t gx_tc_get(const GxTex *t, int x, int y)
{
    if (!__atomic_load_n(&t->done[(size_t)(y >> 3) * (size_t)((t->w + 7) >> 3) + (size_t)(x >> 3)], __ATOMIC_ACQUIRE)) gx_tc_piece(t, x, y);
    return t->px[(size_t)y * (size_t)t->w + (size_t)x];
}
static void gx_texinfo(int m, GxTex *t)
{
    uint32_t mode0 = bp_reg[m < 4 ? 0x80 + m : 0xA0 + m - 4], img0 = bp_reg[m < 4 ? 0x88 + m : 0xA8 + m - 4];
    uint32_t img3 = bp_reg[m < 4 ? 0x94 + m : 0xB4 + m - 4], tl = bp_reg[m < 4 ? 0x98 + m : 0xB8 + m - 4];
    t->w = (int)(img0 & 0x3FF) + 1; t->h = (int)((img0 >> 10) & 0x3FF) + 1; t->fmt = (int)(img0 >> 20) & 15;
    t->ws = (int)mode0 & 3; t->wt = (int)(mode0 >> 2) & 3;
    t->bw = 4; t->bh = 4; t->bb = 32;
    if (t->fmt == 0 || t->fmt == 8 || t->fmt == 14) t->bw = t->bh = 8;
    else if (t->fmt == 1 || t->fmt == 2 || t->fmt == 9) t->bw = 8;
    else if (t->fmt == 6) t->bb = 64;
    t->bpr = (t->w + t->bw - 1) / t->bw;
    uint32_t size = (uint32_t)t->bpr * (uint32_t)((t->h + t->bh - 1) / t->bh) * (uint32_t)t->bb;
    int copied;
    t->data = gx_tex_mem((img3 & 0xFFFFFFu) << 5, size, &copied);
    t->copied = copied; t->mode = mode0;
    t->own = !copied ? 0 : t->data >= gx_own1 && t->data < gx_own1 + MEM1_SIZE ? (uint32_t)(t->data - gx_own1) : 0x10000000u + (uint32_t)(t->data - gx_own2);
    t->rep = NULL;
    t->pal_off = ((tl & 0x3FFu) << 9) & 0x7FFFFu;
    t->palfmt = (int)(tl >> 10) & 3;
    gx_tex_fmts |= 1ull << t->fmt;
    t->px = NULL; t->done = NULL;
    if (!copied) { gx_pack_find(t, size); gx_tc_find(t, size); }   /* a copied picture changes all the time: not kept */
}
static void gx_pal(const GxTex *t, unsigned i, int *c)
{
    const uint8_t *e = tmem_cur + t->pal_off + 2 * (i & 0x3FFF);
    unsigned v = (unsigned)e[0] << 8 | e[1];
    if (t->palfmt == 0) { c[3] = (int)(v >> 8); c[0] = c[1] = c[2] = (int)(v & 255); }
    else if (t->palfmt == 1) gx_565(v, c);
    else gx_5a3(v, c);
}
static void gx_texel(const GxTex *t, int x, int y, int *c)
{
    if (t->rep) {                                         /* your picture, stretched to the game's size */
        int rx = (int)((long long)x * t->rw / t->w), ry = (int)((long long)y * t->rh / t->h);
        uint32_t p = t->rep[(size_t)ry * (size_t)t->rw + (size_t)rx];
        c[0] = (int)(p >> 16) & 255; c[1] = (int)(p >> 8) & 255; c[2] = (int)p & 255; c[3] = (int)(p >> 24);
        return;
    }
    if (!t->data) { c[0] = c[1] = c[2] = c[3] = 255; return; }
    int sw = t->bw == 8 ? 3 : 2, sh = t->bh == 8 ? 3 : 2;
    const uint8_t *b = t->data + ((size_t)(y >> sh) * (size_t)t->bpr + (size_t)(x >> sw)) * (size_t)t->bb;
    int bx = x & (t->bw - 1), by = y & (t->bh - 1);
    switch (t->fmt) {
    case 0: { unsigned v = b[by * 4 + bx / 2]; v = (bx & 1) ? v & 15 : v >> 4; c[0] = c[1] = c[2] = c[3] = c4(v); break; }
    case 1: c[0] = c[1] = c[2] = c[3] = b[by * 8 + bx]; break;
    case 2: { unsigned v = b[by * 8 + bx]; c[0] = c[1] = c[2] = c4(v & 15); c[3] = c4(v >> 4); break; }
    case 3: { const uint8_t *q = b + (by * 4 + bx) * 2; c[3] = q[0]; c[0] = c[1] = c[2] = q[1]; break; }
    case 4: { const uint8_t *q = b + (by * 4 + bx) * 2; gx_565((unsigned)q[0] << 8 | q[1], c); break; }
    case 5: { const uint8_t *q = b + (by * 4 + bx) * 2; gx_5a3((unsigned)q[0] << 8 | q[1], c); break; }
    case 6: { int i = by * 4 + bx; c[3] = b[2 * i]; c[0] = b[2 * i + 1]; c[1] = b[32 + 2 * i]; c[2] = b[33 + 2 * i]; break; }
    case 8: { unsigned v = b[by * 4 + bx / 2]; gx_pal(t, (bx & 1) ? v & 15 : v >> 4, c); break; }
    case 9: gx_pal(t, b[by * 8 + bx], c); break;
    case 10: { const uint8_t *q = b + (by * 4 + bx) * 2; gx_pal(t, ((unsigned)q[0] << 8 | q[1]) & 0x3FFF, c); break; }
    case 14: {
        const uint8_t *q = b + ((by / 4) * 2 + bx / 4) * 8;
        int sel = (q[4 + (by & 3)] >> (6 - 2 * (bx & 3))) & 3;
        /* the block's 4 colours depend only on its first 4 bytes: keep recently worked-out
           sets per drawing thread (looked up by those bytes, so always right) */
        static _Thread_local struct { uint64_t tag; uint8_t pal[4][4]; } cache[64];
        uint32_t key = (uint32_t)q[0] << 24 | (uint32_t)q[1] << 16 | (uint32_t)q[2] << 8 | q[3];
        uint64_t tag = (uint64_t)key | 1ull << 32;
        unsigned slot = (key * 2654435761u) >> 26;
        if (cache[slot].tag != tag) {
            unsigned c0 = key >> 16, c1 = key & 0xFFFFu;
            int p0[4], p1[4];
            gx_565(c0, p0); gx_565(c1, p1);
            for (int i = 0; i < 3; i++) {
                cache[slot].pal[0][i] = (uint8_t)p0[i]; cache[slot].pal[1][i] = (uint8_t)p1[i];
                cache[slot].pal[2][i] = (uint8_t)(c0 > c1 ? (2 * p0[i] + p1[i]) / 3 : (p0[i] + p1[i]) / 2);
                cache[slot].pal[3][i] = (uint8_t)(c0 > c1 ? (p0[i] + 2 * p1[i]) / 3 : 0);
            }
            cache[slot].pal[0][3] = cache[slot].pal[1][3] = cache[slot].pal[2][3] = 255;
            cache[slot].pal[3][3] = c0 > c1 ? 255 : 0;
            cache[slot].tag = tag;
        }
        const uint8_t *e = cache[slot].pal[sel];
        c[0] = e[0]; c[1] = e[1]; c[2] = e[2]; c[3] = e[3];
        break;
    }
    default: c[0] = 255; c[1] = 0; c[2] = 255; c[3] = 255; break;    /* a format not known: pink */
    }
}
static int gx_wrap(int i, int n, int mode)
{
    if (mode == 1 && !(n & (n - 1))) return i & (n - 1);   /* repeat, size a power of two */
    if (mode == 1) { i %= n; if (i < 0) i += n; }
    else if (mode == 2) { int p = 2 * n; i %= p; if (i < 0) i += p; if (i >= n) i = p - 1 - i; }
    else { if (i < 0) i = 0; if (i >= n) i = n - 1; }
    return i;
}

/* ---- the pixel side: texture stages, alpha test, depth, blending ---- */
typedef struct {
    int tex_on, map, coord, chan, kc, ka, rswap, tswap;
    int ca, cb, cc, cd, cbias, csub, cclamp, cscale, cdest;
    int aa, ab, ac, ad, abias, asub, aclamp, ascale, adest;
    int ci[4][3], ai[4], kv[4];   /* worked out once per draw: where inputs a b c d come from, the konst values */
} GxStage;
typedef struct {
    int nst, coord_used[8], need_ras[2], swap[4][4], k[4][4], reg[4][4];
    GxStage st[16];
    GxTex tex[8];
    int aref0, aref1, acomp0, acomp1, alogic, zon, zfunc, zupd;
    int blend, sfac, dfac, bsub, cupd, aupd, dst_alpha, const_alpha, cull;
    int x0, y0, x1, y1;
    float wd, ht, zr, xo, yo, fz, offx, offy;
    int eight, blade;                                     /* blade: a lightsaber is drawn (see saber_tint); 8 pixels at once: yes/no (not for the compare modes) */
    int fast, sf0, sf1, df0, df1;                         /* fast lane: yes/no; blend factors as f0 + f1 * source alpha */
} GxState;
static _Thread_local GxState G;

static int gx_konst(int sel, int comp, int s);
static void gx_setup(void)
{
    uint32_t gen = bp_reg[0];
    int tex_done[8] = {0};
    G.nst = (int)((gen >> 10) & 15) + 1;
    G.cull = (int)(gen >> 14) & 3;                        /* 1 = leave out backs, 2 = fronts, 3 = all */
    memset(G.coord_used, 0, sizeof G.coord_used);
    G.need_ras[0] = G.need_ras[1] = 0;
    for (int s = 0; s < G.nst; s++) {
        GxStage *st = &G.st[s];
        uint32_t o = bp_reg[0x28 + s / 2] >> (s & 1 ? 12 : 0);
        st->map = (int)o & 7; st->coord = (int)(o >> 3) & 7; st->tex_on = (int)(o >> 6) & 1; st->chan = (int)(o >> 7) & 7;
        uint32_t c = bp_reg[0xC0 + 2 * s], a = bp_reg[0xC1 + 2 * s];
        st->cd = (int)c & 15; st->cc = (int)(c >> 4) & 15; st->cb = (int)(c >> 8) & 15; st->ca = (int)(c >> 12) & 15;
        st->cbias = (int)(c >> 16) & 3; st->csub = (int)(c >> 18) & 1; st->cclamp = (int)(c >> 19) & 1;
        st->cscale = (int)(c >> 20) & 3; st->cdest = (int)(c >> 22) & 3;
        st->rswap = (int)a & 3; st->tswap = (int)(a >> 2) & 3;
        st->ad = (int)(a >> 4) & 7; st->ac = (int)(a >> 7) & 7; st->ab = (int)(a >> 10) & 7; st->aa = (int)(a >> 13) & 7;
        st->abias = (int)(a >> 16) & 3; st->asub = (int)(a >> 18) & 1; st->aclamp = (int)(a >> 19) & 1;
        st->ascale = (int)(a >> 20) & 3; st->adest = (int)(a >> 22) & 3;
        uint32_t ks = bp_reg[0xF6 + s / 2];
        if (s & 1) { st->kc = (int)(ks >> 14) & 31; st->ka = (int)(ks >> 19) & 31; }
        else { st->kc = (int)(ks >> 4) & 31; st->ka = (int)(ks >> 9) & 31; }
        if (st->chan <= 1) G.need_ras[st->chan] = 1;
        if (st->tex_on) {
            if (!tex_done[st->map]) { gx_texinfo(st->map, &G.tex[st->map]); tex_done[st->map] = 1; }
            G.coord_used[st->coord] = 1;
        }
    }
    memcpy(gx_need_ras, G.need_ras, sizeof gx_need_ras); memcpy(gx_need_tc, G.coord_used, sizeof gx_need_tc);
    for (int n = 0; n < 4; n++) {
        uint32_t k0 = bp_reg[0xF6 + 2 * n], k1 = bp_reg[0xF7 + 2 * n];
        G.swap[n][0] = (int)k0 & 3; G.swap[n][1] = (int)(k0 >> 2) & 3; G.swap[n][2] = (int)k1 & 3; G.swap[n][3] = (int)(k1 >> 2) & 3;
    }
    memcpy(G.reg, tev_reg, sizeof G.reg);
    memcpy(G.k, tev_k, sizeof G.k);
    uint32_t af = bp_reg[0xF3];
    G.aref0 = (int)af & 255; G.aref1 = (int)(af >> 8) & 255; G.acomp0 = (int)(af >> 16) & 7; G.acomp1 = (int)(af >> 19) & 7; G.alogic = (int)(af >> 22) & 3;
    uint32_t zm = bp_reg[0x40];
    G.zon = (int)zm & 1; G.zfunc = (int)(zm >> 1) & 7; G.zupd = (int)(zm >> 4) & 1;
    uint32_t cm = bp_reg[0x41];
    G.blend = (int)cm & 1; G.cupd = (int)(cm >> 3) & 1; G.aupd = (int)(cm >> 4) & 1;
    G.dfac = (int)(cm >> 5) & 7; G.sfac = (int)(cm >> 8) & 7; G.bsub = (int)(cm >> 11) & 1;
    G.const_alpha = (bp_reg[0x42] & 0x100) ? (int)(bp_reg[0x42] & 255) : -1;
    G.dst_alpha = (bp_reg[0x43] & 7) == 1;
    uint32_t s0 = bp_reg[0x20], s1 = bp_reg[0x21];
    if (!s1) { G.x0 = 0; G.y0 = 0; G.x1 = EFB_W - 1; G.y1 = EFB_H - 1; }
    else {
        G.x0 = (int)((s0 >> 12) & 0x7FF) - 342; G.y0 = (int)(s0 & 0x7FF) - 342;
        G.x1 = (int)((s1 >> 12) & 0x7FF) - 342; G.y1 = (int)(s1 & 0x7FF) - 342;
    }
    if (G.x0 < 0) G.x0 = 0;
    if (G.y0 < 0) G.y0 = 0;
    if (G.x1 > EFB_W - 1) G.x1 = EFB_W - 1;
    if (G.y1 > EFB_H - 1) G.y1 = EFB_H - 1;
    G.wd = xff(0x101A); G.ht = xff(0x101B); G.zr = xff(0x101C); G.xo = xff(0x101D); G.yo = xff(0x101E); G.fz = xff(0x101F);
    {
        float vw = (G.wd < 0 ? -G.wd : G.wd) * 2, vh = (G.ht < 0 ? -G.ht : G.ht) * 2, p0 = xff(0x1020), p2 = xff(0x1022);
        shape_now = 2; shape_more = 1;
        if (xf_reg[0x26] == 0 && vw >= 600 && vh >= 380 && p0 != 0) {
            float a = p2 / p0 * vh / vw * 640.f / (gx_shown_h >= 400 ? (float)gx_shown_h : 480.f);   /* ... of the whole picture */
            if (a < 0) a = -a;
            if (a > 1.1f && a < 2.2f) { shape_now = a > 1.55f; shape_ratio = a; if (!shape_now && shape_mode == 2) shape_more = a * 9 / 16; }
        }
    }
    uint32_t so = bp_reg[0x59];
    G.offx = so ? (float)((so & 0x3FF) * 2) : 342.f;
    G.offy = so ? (float)(((so >> 10) & 0x3FF) * 2) : 342.f;
    /* each stage's inputs as places in the pixel's value table: rows 0-3 the registers (0 = PREV),
       4 texture, 5 light colour, 6 konst, 7 all 255, 8 all 128, 9 all 0 */
    static const int crow[16] = {0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 7, 8, 6, 9};
    static const int arow[8] = {0, 1, 2, 3, 4, 5, 6, 9};
    for (int s = 0; s < G.nst; s++) {
        GxStage *st = &G.st[s];
        int cs[4] = {st->ca, st->cb, st->cc, st->cd}, as[4] = {st->aa, st->ab, st->ac, st->ad};
        for (int j = 0; j < 4; j++) {
            int alpha_only = cs[j] < 12 && (cs[j] & 1);   /* APREV, A0, A1, A2, TEXA, RASA: the alpha in all three */
            for (int i = 0; i < 3; i++) st->ci[j][i] = crow[cs[j]] * 4 + (alpha_only ? 3 : i);
            st->ai[j] = arow[as[j]] * 4 + 3;
        }
        for (int i = 0; i < 3; i++) st->kv[i] = gx_konst(st->kc, i, s);
        st->kv[3] = gx_konst(st->ka, 3, s);
    }
    G.blade = 0;
    for (int i = 0; i < G.nst; i++) if (G.st[i].tex_on && G.tex[G.st[i].map].blade) G.blade = 1;
    G.eight = 1;
    for (int i = 0; i < G.nst; i++) if (G.st[i].cbias == 3 || G.st[i].abias == 3) G.eight = 0;
    /* The fast lane: one stage, texture x light colour (x 1, 2 or 4), for colour and alpha - nearly
       everything this game draws. The pixels come out the same as on the slow lane (apart from
       rounding at the edge between two texture points). */
    static const int f0[8] = {0, 255, 0, 0, 0, 255, 0, 0}, f1[8] = {0, 0, 0, 0, 1, -1, 0, 0};
    const GxStage *one = &G.st[0];
    G.sf0 = f0[G.sfac]; G.sf1 = f1[G.sfac]; G.df0 = f0[G.dfac]; G.df1 = f1[G.dfac];
    G.fast = G.nst == 1 && one->tex_on && one->chan <= 1 && G.tex[one->map].px
        && one->ca == 15 && one->cd == 15 && ((one->cb == 8 && one->cc == 10) || (one->cb == 10 && one->cc == 8))
        && one->aa == 7 && one->ad == 7 && ((one->ab == 4 && one->ac == 5) || (one->ab == 5 && one->ac == 4))
        && !one->cbias && !one->csub && one->cscale < 3 && one->cclamp && !one->cdest && !one->abias && !one->asub && one->ascale < 3 && one->aclamp && !one->adest
        && G.cupd && (!G.blend || (!G.bsub && G.sfac != 2 && G.sfac != 3 && G.sfac < 6 && G.dfac != 2 && G.dfac != 3 && G.dfac < 6));
    for (int i = 0; i < 4; i++) if (G.swap[one->rswap][i] != i || G.swap[one->tswap][i] != i) G.fast = 0;
}

static int gx_konst(int sel, int comp, int s)
{
    static const int frac[8] = {255, 223, 191, 159, 128, 96, 64, 32};
    (void)s;
    if (sel < 8) return frac[sel];
    if (sel >= 12 && sel < 16) return G.k[sel - 12][comp];
    if (sel >= 16) return G.k[(sel - 16) & 3][(sel - 16) >> 2];
    return 0;
}
static int tev_cin(int sel, int r[4][4], const int *tex, const int *ras, const int *k, int i)
{
    switch (sel) {
    case 0: return r[0][i];  case 1: return r[0][3];
    case 2: return r[1][i];  case 3: return r[1][3];
    case 4: return r[2][i];  case 5: return r[2][3];
    case 6: return r[3][i];  case 7: return r[3][3];
    case 8: return tex[i];   case 9: return tex[3];
    case 10: return ras[i];  case 11: return ras[3];
    case 12: return 255;     case 13: return 128;
    case 14: return k[i];    default: return 0;
    }
}
static int tev_ain(int sel, int r[4][4], const int *tex, const int *ras, const int *k)
{
    switch (sel) {
    case 0: return r[0][3]; case 1: return r[1][3]; case 2: return r[2][3]; case 3: return r[3][3];
    case 4: return tex[3];  case 5: return ras[3];  case 6: return k[3];    default: return 0;
    }
}
static int tev_fin(int v, int clamp)
{
    if (clamp) return v < 0 ? 0 : v > 255 ? 255 : v;
    return v < -1024 ? -1024 : v > 1023 ? 1023 : v;
}
static int tev_math(int a, int b, int c, int d, int bias, int sub, int scale, int clamp)
{
    a &= 255; b &= 255; c &= 255; c += c >> 7;
    int l = (a * (256 - c) + b * c) >> 8;
    int v = sub ? d - l : d + l;
    v += bias == 1 ? 128 : bias == 2 ? -128 : 0;
    v = scale == 1 ? v * 2 : scale == 2 ? v * 4 : scale == 3 ? v / 2 : v;
    return tev_fin(v, clamp);
}
static int gx_cmpf(int v, int ref, int f)
{
    switch (f) {
    case 0: return 0;         case 1: return v < ref;  case 2: return v == ref; case 3: return v <= ref;
    case 4: return v > ref;   case 5: return v != ref; case 6: return v >= ref; default: return 1;
    }
}

/* the last step for every pixel: alpha test, depth, blending, into the picture */
static inline void gx_finish(int x, int y, uint32_t z, int sr, int sg, int sb, int sa)
{
    int p0 = gx_cmpf(sa, G.aref0, G.acomp0), p1 = gx_cmpf(sa, G.aref1, G.acomp1);
    int pass = G.alogic == 0 ? p0 && p1 : G.alogic == 1 ? p0 || p1 : G.alogic == 2 ? p0 != p1 : p0 == p1;
    if (!pass) return;
    size_t at = (size_t)y * EFB_W + (size_t)x;
    if (G.zon && G.zupd) efb_z[at] = z;
    uint32_t d = efb_c[at];
    int dr = (int)(d >> 16) & 255, dg = (int)(d >> 8) & 255, db = (int)d & 255, da = G.dst_alpha ? (int)(d >> 24) : 255;
    int o[4] = {sr, sg, sb, sa};
    if (G.blend) {
        int src[4] = {sr, sg, sb, sa}, dst[4] = {dr, dg, db, da};
        /* the factors that are the same for all four parts, worked out once */
        int sf_all = G.sfac == 0 ? 0 : G.sfac == 1 ? 255 : G.sfac == 4 ? sa : G.sfac == 5 ? 255 - sa : G.sfac == 6 ? da : G.sfac == 7 ? 255 - da : -1;
        int df_all = G.dfac == 0 ? 0 : G.dfac == 1 ? 255 : G.dfac == 4 ? sa : G.dfac == 5 ? 255 - sa : G.dfac == 6 ? da : G.dfac == 7 ? 255 - da : -1;
        for (int i = 0; i < 4; i++) {
            if (G.bsub) { o[i] = dst[i] - src[i]; if (o[i] < 0) o[i] = 0; continue; }
            int sf = sf_all >= 0 ? sf_all : G.sfac == 2 ? dst[i] : 255 - dst[i];
            int df = df_all >= 0 ? df_all : G.dfac == 2 ? src[i] : 255 - src[i];
            int v = src[i] * sf + dst[i] * df + 128;
            v = (v + (v >> 8)) >> 8;                      /* the same as dividing by 255, rounded */
            o[i] = v > 255 ? 255 : v;
        }
    }
    if (G.const_alpha >= 0) o[3] = G.const_alpha;
    uint32_t rgb = G.cupd ? (uint32_t)o[0] << 16 | (uint32_t)o[1] << 8 | (uint32_t)o[2] : d & 0xFFFFFFu;
    uint32_t a = G.aupd ? (uint32_t)o[3] << 24 : d & 0xFF000000u;
    efb_c[at] = a | rgb;
    gx_px_local++;
}

/* ---- smooth enlarging of the game's own copied pictures ----
   Glows are made by copying the picture into a small texture and stretching that over the screen. The
   game asks for it to be read smoothly (bit 4 of the texture's mode); read one texel at a time it shows
   as squares around the characters. Only copied pictures are smoothed here: they are what gets stretched,
   and four reads for every texel of every texture would cost too much. F9 switches it off. */
static inline int gx_soft_tex(const GxTex *t) { return t->copied && (t->mode & 0x10) && pic_nice; }
static void gx_texel_soft(const GxTex *t, float u, float v, int *c)   /* u v: in texels */
{
    u = u > 1e6f ? 1e6f : u > -1e6f ? u : -1e6f;
    v = v > 1e6f ? 1e6f : v > -1e6f ? v : -1e6f;
    const int x = (int)floorf(u * 256.f) - 128, y = (int)floorf(v * 256.f) - 128;   /* from the texels' middles, in 256ths */
    const int fx = x & 255, fy = y & 255;
    const int x0 = gx_wrap(x >> 8, t->w, t->ws), y0 = gx_wrap(y >> 8, t->h, t->wt);
    if (!fx && !fy) { gx_texel(t, x0, y0, c); return; }   /* right on a texel's middle (drawn 1 : 1) */
    const int x1 = gx_wrap((x >> 8) + 1, t->w, t->ws), y1 = gx_wrap((y >> 8) + 1, t->h, t->wt);
    int a[4], b[4], d[4], e[4];
    gx_texel(t, x0, y0, a); gx_texel(t, x1, y0, b);
    gx_texel(t, x0, y1, d); gx_texel(t, x1, y1, e);
    for (int i = 0; i < 4; i++)
        c[i] = ((a[i] * (256 - fx) + b[i] * fx) * (256 - fy) + (d[i] * (256 - fx) + e[i] * fx) * fy + 32768) >> 16;
}
/* ---- lightsaber colours ----
   The blade keeps its brightness and its white core; only the colour around it changes. By what it
   was: "blue = purple" in native_sabers.txt, or F5 for all blades at once (one colour after another). */
enum { SC_RED, SC_ORANGE, SC_YELLOW, SC_GREEN, SC_CYAN, SC_BLUE, SC_PURPLE, SC_PINK, SC_WHITE, SC_N };
static const char *const saber_name[SC_N] = {"red", "orange", "yellow", "green", "cyan", "blue", "purple", "pink", "white"};
static const int saber_hue[SC_N] = {0, 28, 52, 120, 180, 215, 275, 320, -1};
static volatile int saber_map[SC_N] = {-1, -1, -1, -1, -1, -1, -1, -1, -1};   /* from native_sabers.txt; -1: as it is */
static volatile int saber_all = -1;                         /* F5: every blade this colour (-1: off) */
static volatile int saber_any;                              /* native_sabers.txt changes some colour */
static unsigned long long saber_px;
static void saber_tint(int *r, int *g, int *b)
{
    const int mx = *r > *g ? (*r > *b ? *r : *b) : (*g > *b ? *g : *b), mn = *r < *g ? (*r < *b ? *r : *b) : (*g < *b ? *g : *b);
    if (mx < 12 || (mx - mn) * 100 < mx * 12) return;          /* black, or the white core */
    float h;
    const float d = (float)(mx - mn);
    if (mx == *r) h = 60.f * (float)(*g - *b) / d; else if (mx == *g) h = 120.f + 60.f * (float)(*b - *r) / d; else h = 240.f + 60.f * (float)(*r - *g) / d;
    if (h < 0) h += 360.f;
    int to = saber_all;
    if (to < 0) {                                              /* the nearest colour by name, and what you made of it */
        int best = -1; float bd = 40.f;
        for (int c = 0; c < SC_WHITE; c++) { float e = fabsf(h - (float)saber_hue[c]); if (e > 180.f) e = 360.f - e; if (e < bd) { bd = e; best = c; } }
        if (best < 0 || saber_map[best] < 0 || saber_map[best] == best) return;
        to = saber_map[best];
    }
    saber_px++;
    if (to == SC_WHITE) { int v = (*r + *g + *b + mx * 3) / 6; *r = *g = *b = v; return; }
    const float s = d / (float)mx, v = (float)mx, nh = (float)saber_hue[to] / 60.f;   /* same strength and brightness, other colour */
    const int i = (int)nh % 6;
    const float f = nh - floorf(nh), p_ = v * (1 - s), q = v * (1 - s * f), t = v * (1 - s * (1 - f));
    float rr, gg, bb;
    switch (i) { case 0: rr = v; gg = t; bb = p_; break; case 1: rr = q; gg = v; bb = p_; break; case 2: rr = p_; gg = v; bb = t; break;
                 case 3: rr = p_; gg = q; bb = v; break; case 4: rr = t; gg = p_; bb = v; break; default: rr = v; gg = p_; bb = q; break; }
    *r = (int)(rr + 0.5f); *g = (int)(gg + 0.5f); *b = (int)(bb + 0.5f);
}
static void gx_shade(int x, int y, uint32_t z, const int ras[2][4], float tc[8][3])
{
    int V[10][4];                                         /* the pixel's value table (see gx_setup) */
    memcpy(V, G.reg, sizeof G.reg);
    for (int i = 0; i < 4; i++) { V[7][i] = 255; V[8][i] = 128; V[9][i] = 0; }
    const int *Vf = &V[0][0];
    for (int s = 0; s < G.nst; s++) {
        const GxStage *st = &G.st[s];
        int *tex = V[4], *rc = V[5], raw[4];
        tex[0] = tex[1] = tex[2] = tex[3] = 255; rc[0] = rc[1] = rc[2] = rc[3] = 0;
        memcpy(V[6], st->kv, sizeof st->kv);
        if (st->tex_on) {
            const GxTex *t = &G.tex[st->map];
            float q = tc[st->coord][2];
            if (q == 0) q = 1;
            float u = tc[st->coord][0] / q * (float)t->w, v = tc[st->coord][1] / q * (float)t->h;
            u = u > 1e7f ? 1e7f : u < -1e7f ? -1e7f : u;
            v = v > 1e7f ? 1e7f : v < -1e7f ? -1e7f : v;
            int tx = gx_wrap((int)floorf(u), t->w, t->ws), ty = gx_wrap((int)floorf(v), t->h, t->wt);
            if (t->px) { uint32_t p = gx_tc_get(t, tx, ty); raw[0] = (int)(p >> 16) & 255; raw[1] = (int)(p >> 8) & 255; raw[2] = (int)p & 255; raw[3] = (int)(p >> 24); }
            else if (gx_soft_tex(t)) gx_texel_soft(t, u, v, raw);
            else gx_texel(t, tx, ty, raw);
            for (int i = 0; i < 4; i++) tex[i] = raw[G.swap[st->tswap][i]];
        }
        if (st->chan <= 1) for (int i = 0; i < 4; i++) rc[i] = ras[st->chan][G.swap[st->rswap][i]];
        int ca[3], cb[3], out[4], cmp_c[3];
        for (int i = 0; i < 3; i++) {
            ca[i] = Vf[st->ci[0][i]]; cb[i] = Vf[st->ci[1][i]];
            int cc = Vf[st->ci[2][i]], cd = Vf[st->ci[3][i]];
            if (st->cbias != 3) out[i] = tev_math(ca[i], cb[i], cc, cd, st->cbias, st->csub, st->cscale, st->cclamp);
            else out[i] = cd;
            if (st->cbias == 3) ca[i] &= 255, cb[i] &= 255, cmp_c[i] = cc & 255;  /* compare mode, finished below */
        }
        if (st->cbias == 3) {
            int mode = st->cscale * 2 + st->csub, hit;
            unsigned va = 0, vb = 0;
            if (mode < 6) {
                int n = mode / 2 + 1;
                for (int j = n - 1; j >= 0; j--) { va = va << 8 | (unsigned)ca[j]; vb = vb << 8 | (unsigned)cb[j]; }
                hit = (mode & 1) ? va == vb : va > vb;
                for (int i = 0; i < 3; i++) out[i] = tev_fin(out[i] + (hit ? cmp_c[i] : 0), st->cclamp);
            } else
                for (int i = 0; i < 3; i++) {
                    hit = (mode & 1) ? ca[i] == cb[i] : ca[i] > cb[i];
                    out[i] = tev_fin(out[i] + (hit ? cmp_c[i] : 0), st->cclamp);
                }
        }
        int aa = Vf[st->ai[0]], ab = Vf[st->ai[1]], ac = Vf[st->ai[2]], ad = Vf[st->ai[3]];
        if (st->abias != 3) out[3] = tev_math(aa, ab, ac, ad, st->abias, st->asub, st->ascale, st->aclamp);
        else {
            int mode = st->ascale * 2 + st->asub, hit;
            if (mode < 6) {
                unsigned va = 0, vb = 0;
                for (int j = mode / 2; j >= 0; j--) { va = va << 8 | (unsigned)(ca[j] & 255); vb = vb << 8 | (unsigned)(cb[j] & 255); }
                hit = (mode & 1) ? va == vb : va > vb;
            } else hit = (mode & 1) ? (aa & 255) == (ab & 255) : (aa & 255) > (ab & 255);
            out[3] = tev_fin(ad + (hit ? (ac & 255) : 0), st->aclamp);
        }
        for (int i = 0; i < 3; i++) V[st->cdest][i] = out[i];
        V[st->adest][3] = out[3];
    }
    int sr = tev_fin(V[0][0], 1), sg = tev_fin(V[0][1], 1), sb = tev_fin(V[0][2], 1), sa = tev_fin(V[0][3], 1);
    if (G.blade) saber_tint(&sr, &sg, &sb);
    gx_finish(x, y, z, sr, sg, sb, sa);
}

/* ---- triangles into pixels ---- */
typedef struct { float x, y, z, iw, c[2][4], t[8][3]; } GxScr;

static int gx_no_fast;                                    /* (for tests) 1: only the slow lane, 2: not the one-stage lane, 3: only that one */
static int gx_topleft(const GxScr *a, const GxScr *b)     /* which triangle owns a shared edge */
{
    float dy = b->y - a->y, dx = b->x - a->x;
    return dy > 0 || (dy == 0 && dx < 0);
}
static inline int gx_fl(float v) { int i = (int)v; return i - ((float)i > v); }   /* round down */
/* Two A R G B pixels mixed, f/256 of the second (two channels at a time). */
static inline uint32_t gx_mix32(uint32_t a, uint32_t b, uint32_t f)
{
    const uint32_t g = 256 - f;
    const uint32_t rb = ((a & 0xFF00FFu) * g + (b & 0xFF00FFu) * f) >> 8 & 0xFF00FFu;
    const uint32_t ag = ((a >> 8 & 0xFF00FFu) * g + (b >> 8 & 0xFF00FFu) * f) & 0xFF00FF00u;
    return rb | ag;
}
/* A soft texel: the four nearest, mixed by how close they are (what the Wii's "linear" filter does). */
static inline uint32_t gx_tc_soft(const GxTex *t, float tu, float tv, int rs, int rt)
{
    tu -= 0.5f; tv -= 0.5f;
    const int iu = gx_fl(tu), iv = gx_fl(tv);
    uint32_t fx = (uint32_t)((tu - (float)iu) * 256.f), fy = (uint32_t)((tv - (float)iv) * 256.f);
    if (fx > 256) fx = 256;
    if (fy > 256) fy = 256;
    const int x0 = rs ? iu & (t->w - 1) : gx_wrap(iu, t->w, t->ws), x1 = rs ? (iu + 1) & (t->w - 1) : gx_wrap(iu + 1, t->w, t->ws);
    const int y0 = rt ? iv & (t->h - 1) : gx_wrap(iv, t->h, t->wt), y1 = rt ? (iv + 1) & (t->h - 1) : gx_wrap(iv + 1, t->h, t->wt);
    const uint32_t a = gx_tc_get(t, x0, y0), b = gx_tc_get(t, x1, y0);
    const uint32_t top = gx_mix32(a, b, fx);
    if (!fy) return top;
    return gx_mix32(top, gx_mix32(gx_tc_get(t, x0, y1), gx_tc_get(t, x1, y1), fx), fy);
}
static unsigned long long gx_soft_px;                     /* (shared, counted roughly) pixels drawn with soft textures */
/* The fast lane's pixels: rows y0..y1 of one triangle (corners v, already in order). Everything
   that runs evenly across the triangle is worked out once and stepped along the row. */
static void gx_raster_fast(const GxScr *v, float inv, int x0, int y0, int x1, int y1)
{
    const GxStage *st = &G.st[0];
    const GxTex *t = &G.tex[st->map];
    const int k = st->chan, co = st->coord, mod_b = st->cb == 8, amod_b = st->ab == 4, cs = st->cscale, as = st->ascale;   /* scale: x1, x2, x4 */
    const int rs = t->ws == 1 && !(t->w & (t->w - 1)), rt = t->wt == 1 && !(t->h & (t->h - 1));
    const float tw = (float)t->w, th = (float)t->h;
    const int tl[3] = {gx_topleft(&v[1], &v[2]), gx_topleft(&v[2], &v[0]), gx_topleft(&v[0], &v[1])};
    /* the same light colour at all three corners (the usual case): worked out once */
    int ras[4] = {0}, flat = 1;
    for (int j = 0; j < 4; j++) {
        float a = v[0].c[k][j] / v[0].iw, b = v[1].c[k][j] / v[1].iw, c = v[2].c[k][j] / v[2].iw;
        if (fabsf(a - b) > 1e-5f || fabsf(a - c) > 1e-5f) flat = 0;
        ras[j] = a <= 0 ? 0 : a >= 1 ? 255 : (int)(a * 255.f + 0.5f);
    }
    const int atest = !(G.acomp0 == 7 && G.acomp1 == 7 && G.alogic <= 1);
    const int soft = pic_nice && (t->mode & 0x10);        /* the game asks for soft textures when seen large; F9 = off */
    unsigned long long n = 0, n_soft = 0;
    for (int y = y0; y <= y1; y++) {
        if (gx_band_n > 1 && (y >> 3) % gx_band_n != gx_band_id) { y |= 7; continue; }   /* another thread's rows: on to the next band */
        const float py = (float)y + 0.5f, px0 = (float)x0 + 0.5f;
        float e[3], d[3], xl = (float)x0, xr = (float)x1 + 1.0f;
        int empty = 0;
        for (int i = 0; i < 3; i++) {
            const GxScr *a = &v[(i + 1) % 3], *b = &v[(i + 2) % 3];
            float D = b->y - a->y, K = (b->x - a->x) * (py - a->y) + D * a->x;
            if (D > 0) { float lim = K / D; if (lim < xr) xr = lim; }
            else if (D < 0) { float lim = K / D; if (lim > xl) xl = lim; }
            else if (K < 0) empty = 1;
            e[i] = (b->x - a->x) * (py - a->y); d[i] = D;
        }
        if (empty || xr < xl) continue;
        int xs = (int)floorf(xl - 0.5f) - 1, xe = (int)floorf(xr - 0.5f) + 1;
        if (xs < x0) xs = x0;
        if (xe > x1) xe = x1;
        #define GX_IN(at_) ({ float q_ = (float)(at_) + 0.5f; int in_ = 1; \
            for (int i_ = 0; i_ < 3; i_++) { float w_ = e[i_] - d[i_] * (q_ - v[(i_ + 1) % 3].x); if (w_ < 0 || (w_ == 0 && !tl[i_])) in_ = 0; } in_; })
        while (xs <= xe && !GX_IN(xs)) xs++;
        while (xe >= xs && !GX_IN(xe)) xe--;
        if (xs > xe) continue;
        /* value at x = first + (x - x0) * step, for depth, 1/w, texture and light */
        float l0 = e[0] - d[0] * (px0 - v[1].x), l1 = e[1] - d[1] * (px0 - v[2].x), l2 = e[2] - d[2] * (px0 - v[0].x);
        #define GX_RUN(name, f) const float name##0 = (l0 * v[0].f + l1 * v[1].f + l2 * v[2].f) * inv, name##d = -(d[0] * v[0].f + d[1] * v[1].f + d[2] * v[2].f) * inv
        GX_RUN(z, z); GX_RUN(s, t[co][0]); GX_RUN(u, t[co][1]); GX_RUN(q, t[co][2]); GX_RUN(w, iw);
        GX_RUN(r, c[k][0]); GX_RUN(g, c[k][1]); GX_RUN(b, c[k][2]); GX_RUN(a, c[k][3]);
        uint32_t *cp = &efb_c[(size_t)y * EFB_W], *zp = &efb_z[(size_t)y * EFB_W];
        int soft_row = 0;
        if (soft) {                                       /* only where a texel covers more than about half a pixel: far away it adds little */
            const float qx = q0 + qd * (float)(xs - x0), iq = qx != 0 ? 1.0f / qx : 1.0f;
            const float su = fabsf(sd * iq * tw), sv = fabsf(ud * iq * th);
            soft_row = su < 2.0f && sv < 2.0f;
        }
        for (int x = xs; x <= xe; x++) {
            const float dx = (float)(x - x0);
            const float zf = z0 + zd * dx;
            const uint32_t z = zf <= 0 ? 0 : zf >= 16777215.f ? 16777215u : (uint32_t)zf;
            if (G.zon && !(G.zfunc == 3 ? z <= zp[x] : gx_cmpf((int)z, (int)zp[x], G.zfunc))) continue;
            const float qv = q0 + qd * dx, iq = qv != 0 ? 1.0f / qv : 1.0f;
            float tu = (s0 + sd * dx) * iq * tw, tv = (u0 + ud * dx) * iq * th;
            tu = tu > 1e7f ? 1e7f : tu < -1e7f ? -1e7f : tu;
            tv = tv > 1e7f ? 1e7f : tv < -1e7f ? -1e7f : tv;
            uint32_t p;
            if (soft_row) { p = gx_tc_soft(t, tu, tv, rs, rt); n_soft++; }
            else {
                const int iu = gx_fl(tu), iv = gx_fl(tv);
                p = gx_tc_get(t, rs ? iu & (t->w - 1) : gx_wrap(iu, t->w, t->ws), rt ? iv & (t->h - 1) : gx_wrap(iv, t->h, t->wt));
            }
            if (!flat) {
                const float pw = 1.0f / (w0 + wd * dx), c[4] = {(r0 + rd * dx) * pw, (g0 + gd * dx) * pw, (b0 + bd * dx) * pw, (a0 + ad * dx) * pw};
                for (int j = 0; j < 4; j++) ras[j] = c[j] <= 0 ? 0 : c[j] >= 1 ? 255 : (int)(c[j] * 255.f + 0.5f);
            }
            int o[4], T[4] = {(int)(p >> 16) & 255, (int)(p >> 8) & 255, (int)p & 255, (int)(p >> 24)};
            for (int j = 0; j < 3; j++) { int m = mod_b ? T[j] : ras[j], c = mod_b ? ras[j] : T[j]; m = (m * (c + (c >> 7)) >> 8) << cs; o[j] = m > 255 ? 255 : m; }
            { int m = amod_b ? T[3] : ras[3], c = amod_b ? ras[3] : T[3]; m = (m * (c + (c >> 7)) >> 8) << as; o[3] = m > 255 ? 255 : m; }
            if (atest) {
                int p0 = gx_cmpf(o[3], G.aref0, G.acomp0), p1 = gx_cmpf(o[3], G.aref1, G.acomp1);
                if (!(G.alogic == 0 ? p0 && p1 : G.alogic == 1 ? p0 || p1 : G.alogic == 2 ? p0 != p1 : p0 == p1)) continue;
            }
            if (G.zon && G.zupd) zp[x] = z;
            const uint32_t dc = cp[x];
            if (G.blend) {
                const int sf = G.sf0 + G.sf1 * o[3], df = G.df0 + G.df1 * o[3];
                const int D[4] = {(int)(dc >> 16) & 255, (int)(dc >> 8) & 255, (int)dc & 255, G.dst_alpha ? (int)(dc >> 24) : 255};
                for (int j = 0; j < 4; j++) { int m = o[j] * sf + D[j] * df + 128; m = (m + (m >> 8)) >> 8; o[j] = m > 255 ? 255 : m; }
            }
            if (G.const_alpha >= 0) o[3] = G.const_alpha;
            cp[x] = (G.aupd ? (uint32_t)o[3] << 24 : dc & 0xFF000000u) | (uint32_t)o[0] << 16 | (uint32_t)o[1] << 8 | (uint32_t)o[2];
            n++;
        }
    }
    gx_px_local += n;
    if (n_soft) gx_soft_px += n_soft;
}
/* ---- 8 pixels at once ----
   The same sums as gx_shade, but every value is a row of 8 neighbouring pixels, so the
   processor's vector instructions do the colour stages. Made for draws with several stages
   (films: 4 stages and 3 textures for every pixel of the screen). */
typedef int V8 __attribute__((vector_size(32)));
typedef float F8 __attribute__((vector_size(32)));
static const V8 V8_COUNT = {0, 1, 2, 3, 4, 5, 6, 7};
#define GX_IL static inline __attribute__((always_inline))
GX_IL V8 v8_all(int x) { V8 v = {x, x, x, x, x, x, x, x}; return v; }
GX_IL F8 f8_all(float x) { F8 v = {x, x, x, x, x, x, x, x}; return v; }
GX_IL V8 v8_sel(V8 m, V8 a, V8 b) { return (m & a) | (~m & b); }
GX_IL V8 v8_lim(V8 v, int lo, int hi) { V8 l = v8_all(lo), h = v8_all(hi); v = v8_sel(v < l, l, v); return v8_sel(v > h, h, v); }
GX_IL F8 f8_lim(F8 v, float lo, float hi)
{
    V8 l = v < lo, h = v > hi;
    return (F8)v8_sel(h, (V8)f8_all(hi), v8_sel(l, (V8)f8_all(lo), (V8)v));
}
GX_IL V8 v8_fl(F8 v) { V8 i = __builtin_convertvector(v, V8); return i + (__builtin_convertvector(i, F8) > v); }   /* round down (yes = -1) */
GX_IL V8 tev_math8(V8 a, V8 b, V8 c, V8 d, int bias, int sub, int scale, int clamp)
{
    a &= 255; b &= 255; c &= 255; c += c >> 7;
    V8 l = (a * (256 - c) + b * c) >> 8, v = sub ? d - l : d + l;
    v += bias == 1 ? 128 : bias == 2 ? -128 : 0;
    if (scale == 3) v = (v - (v >> 31)) >> 1;             /* halved towards 0, like the slow lane */
    else if (scale) v <<= scale;
    return clamp ? v8_lim(v, 0, 255) : v8_lim(v, -1024, 1023);
}
GX_IL int v8_any(V8 m) { uint64_t q[4]; memcpy(q, &m, 32); return (q[0] | q[1] | q[2] | q[3]) != 0; }
GX_IL V8 gx_cmp8(V8 v, V8 ref, int f)
{
    switch (f) {
    case 0: return v8_all(0);  case 1: return v < ref;  case 2: return v == ref; case 3: return v <= ref;
    case 4: return v > ref;    case 5: return v != ref; case 6: return v >= ref; default: return v8_all(-1);
    }
}
GX_IL V8 gx_wrap8(V8 i, int n, int mode)
{
    if (mode == 1 && !(n & (n - 1))) return i & (n - 1);   /* repeat, size a power of two */
    if (mode != 1 && mode != 2) return v8_lim(i, 0, n - 1);
    if (mode == 2 && !(n & (n - 1))) { i &= 2 * n - 1; return v8_sel(i >= n, 2 * n - 1 - i, i); }   /* there and back */
    for (int k = 0; k < 8; k++) i[k] = gx_wrap(i[k], n, mode);
    return i;
}
GX_IL V8 gx_fac8(int f, V8 other, V8 sa, V8 da)           /* a blend factor */
{
    switch (f) {
    case 0: return v8_all(0); case 1: return v8_all(255); case 2: return other; case 3: return 255 - other;
    case 4: return sa;        case 5: return 255 - sa;    case 6: return da;    default: return 255 - da;
    }
}
/* gx_finish for 8 pixels: m = which of them are drawn, o = red green blue alpha, n = how many
   belong to this row (the rest may be another thread's pixels: never written) */
GX_IL void gx_finish8(uint32_t *cp, uint32_t *zp, int n, V8 m, V8 z, const V8 *o)
{
    if (!(G.acomp0 == 7 && G.acomp1 == 7 && G.alogic <= 1)) {
        V8 p0 = gx_cmp8(o[3], v8_all(G.aref0), G.acomp0), p1 = gx_cmp8(o[3], v8_all(G.aref1), G.acomp1);
        m &= G.alogic == 0 ? p0 & p1 : G.alogic == 1 ? p0 | p1 : G.alogic == 2 ? p0 ^ p1 : ~(p0 ^ p1);
        if (!v8_any(m)) return;
    }
    V8 d = v8_all(0), c[4] = {o[0], o[1], o[2], o[3]};
    memcpy(&d, cp, n == 8 ? 32 : (size_t)n * 4);
    if (G.blend) {
        const V8 D[4] = {d >> 16 & 255, d >> 8 & 255, d & 255, G.dst_alpha ? d >> 24 & 255 : v8_all(255)};
        for (int i = 0; i < 4; i++) {
            if (G.bsub) { c[i] = v8_lim(D[i] - o[i], 0, 255); continue; }
            V8 v = o[i] * gx_fac8(G.sfac, D[i], o[3], D[3]) + D[i] * gx_fac8(G.dfac, o[i], o[3], D[3]) + 128;
            c[i] = v8_lim((v + (v >> 8)) >> 8, 0, 255);
        }
    }
    if (G.const_alpha >= 0) c[3] = v8_all(G.const_alpha);
    V8 w = (G.cupd ? c[0] << 16 | c[1] << 8 | c[2] : d & 0xFFFFFF) | (G.aupd ? c[3] << 24 : d & (int)0xFF000000);
    w = v8_sel(m, w, d);
    memcpy(cp, &w, n == 8 ? 32 : (size_t)n * 4);
    if (G.zon && G.zupd) {
        V8 zo = v8_all(0);
        memcpy(&zo, zp, n == 8 ? 32 : (size_t)n * 4);
        zo = v8_sel(m, z, zo);
        memcpy(zp, &zo, n == 8 ? 32 : (size_t)n * 4);
    }
    V8 one = m & 1;
    gx_px_local += (unsigned)(one[0] + one[1] + one[2] + one[3] + one[4] + one[5] + one[6] + one[7]);
}
static void gx_raster_8(const GxScr *v, float inv, int x0, int y0, int x1, int y1)
{
    static const F8 count = {0, 1, 2, 3, 4, 5, 6, 7};
    const int tl[3] = {gx_topleft(&v[1], &v[2]), gx_topleft(&v[2], &v[0]), gx_topleft(&v[0], &v[1])};
    V8 fixed[40];                                         /* the value table (see gx_setup): what is the same for all pixels */
    for (int i = 0; i < 16; i++) fixed[i] = v8_all(G.reg[i >> 2][i & 3]);
    for (int i = 16; i < 28; i++) fixed[i] = v8_all(0);
    for (int i = 0; i < 4; i++) { fixed[28 + i] = v8_all(255); fixed[32 + i] = v8_all(128); fixed[36 + i] = v8_all(0); }
    for (int y = y0; y <= y1; y++) {
        if (gx_band_n > 1 && (y >> 3) % gx_band_n != gx_band_id) { y |= 7; continue; }   /* another thread's rows */
        const float py = (float)y + 0.5f, px0 = (float)x0 + 0.5f;
        float e[3], d[3], xl = (float)x0, xr = (float)x1 + 1.0f;
        int empty = 0;
        for (int i = 0; i < 3; i++) {
            const GxScr *a = &v[(i + 1) % 3], *b = &v[(i + 2) % 3];
            float D = b->y - a->y, K = (b->x - a->x) * (py - a->y) + D * a->x;
            if (D > 0) { float lim = K / D; if (lim < xr) xr = lim; }
            else if (D < 0) { float lim = K / D; if (lim > xl) xl = lim; }
            else if (K < 0) empty = 1;
            e[i] = (b->x - a->x) * (py - a->y); d[i] = D;
        }
        if (empty || xr < xl) continue;
        int xs = (int)floorf(xl - 0.5f) - 1, xe = (int)floorf(xr - 0.5f) + 1;
        if (xs < x0) xs = x0;
        if (xe > x1) xe = x1;
        while (xs <= xe && !GX_IN(xs)) xs++;
        while (xe >= xs && !GX_IN(xe)) xe--;
        if (xs > xe) continue;
        /* value at x = first + (x - x0) * step */
        const float l0 = e[0] - d[0] * (px0 - v[1].x), l1 = e[1] - d[1] * (px0 - v[2].x), l2 = e[2] - d[2] * (px0 - v[0].x);
        GX_RUN(z, z); GX_RUN(w, iw);
        float cf[2][4], cd[2][4], tf[8][3], td[8][3];
        for (int k = 0; k < 2; k++) if (G.need_ras[k]) for (int j = 0; j < 4; j++) { GX_RUN(q, c[k][j]); cf[k][j] = q0; cd[k][j] = qd; }
        for (int t = 0; t < 8; t++) if (G.coord_used[t]) for (int j = 0; j < 3; j++) { GX_RUN(q, t[t][j]); tf[t][j] = q0; td[t][j] = qd; }
        uint32_t *zp = &efb_z[(size_t)y * EFB_W], *cp = &efb_c[(size_t)y * EFB_W];
        for (int x = xs; x <= xe; x += 8) {
            const int n = xe - x + 1 < 8 ? xe - x + 1 : 8;
            const F8 dx = f8_all((float)(x - x0)) + count;
            const V8 z = __builtin_convertvector(f8_lim(z0 + zd * dx, 0, 16777215.f), V8);
            V8 on = v8_all(n) > V8_COUNT;                 /* -1 for every pixel that is drawn */
            if (G.zon) {
                V8 zo = v8_all(0);
                memcpy(&zo, zp + x, n == 8 ? 32 : (size_t)n * 4);
                on &= gx_cmp8(z, zo, G.zfunc);
                if (!v8_any(on)) continue;
            }
            V8 T[40], ras[2][4];
            memcpy(T, fixed, sizeof T);
            if (G.need_ras[0] | G.need_ras[1]) {
                const F8 pw = 1.0f / (w0 + wd * dx);
                for (int k = 0; k < 2; k++) if (G.need_ras[k]) for (int j = 0; j < 4; j++)
                    ras[k][j] = __builtin_convertvector(f8_lim((cf[k][j] + cd[k][j] * dx) * pw, 0, 1) * 255.f + 0.5f, V8);
            }
            F8 U[8], W[8];
            for (int t = 0; t < 8; t++) if (G.coord_used[t]) {
                F8 q = tf[t][2] + td[t][2] * dx;
                q = (F8)v8_sel(q == 0, (V8)f8_all(1), (V8)q);
                U[t] = (tf[t][0] + td[t][0] * dx) / q; W[t] = (tf[t][1] + td[t][1] * dx) / q;
            }
            for (int s = 0; s < G.nst; s++) {
                const GxStage *st = &G.st[s];
                if (st->tex_on) {
                    const GxTex *t = &G.tex[st->map];
                    int ix[8], iy[8], px[8] = {0}, on1[8];
                    V8 iu = gx_wrap8(v8_fl(f8_lim(U[st->coord] * (float)t->w, -1e7f, 1e7f)), t->w, t->ws);
                    V8 iv = gx_wrap8(v8_fl(f8_lim(W[st->coord] * (float)t->h, -1e7f, 1e7f)), t->h, t->wt);
                    memcpy(ix, &iu, 32); memcpy(iy, &iv, 32); memcpy(on1, &on, 32);
                    if (t->px) for (int i = 0; i < n; i++) { if (on1[i]) px[i] = (int)gx_tc_get(t, ix[i], iy[i]); }
                    else if (gx_soft_tex(t)) {
                        float fu[8], fv[8];
                        F8 su = U[st->coord] * (float)t->w, sv = W[st->coord] * (float)t->h;
                        memcpy(fu, &su, 32); memcpy(fv, &sv, 32);
                        for (int i = 0; i < n; i++) if (on1[i]) {
                            int soft[4];
                            gx_texel_soft(t, fu[i], fv[i], soft);
                            px[i] = (int)((uint32_t)soft[3] << 24 | (uint32_t)soft[0] << 16 | (uint32_t)soft[1] << 8 | (uint32_t)soft[2]);
                        }
                    } else for (int i = 0; i < n; i++) if (on1[i]) {
                        int raw[4];
                        gx_texel(t, ix[i], iy[i], raw);
                        px[i] = (int)((uint32_t)raw[3] << 24 | (uint32_t)raw[0] << 16 | (uint32_t)raw[1] << 8 | (uint32_t)raw[2]);
                    }
                    V8 p;
                    memcpy(&p, px, 32);
                    const V8 c[4] = {p >> 16 & 255, p >> 8 & 255, p & 255, p >> 24 & 255};
                    for (int i = 0; i < 4; i++) T[16 + i] = c[G.swap[st->tswap][i]];
                } else for (int i = 0; i < 4; i++) T[16 + i] = v8_all(255);
                for (int i = 0; i < 4; i++) { T[20 + i] = st->chan <= 1 ? ras[st->chan][G.swap[st->rswap][i]] : v8_all(0); T[24 + i] = v8_all(st->kv[i]); }
                V8 o[4];
                for (int i = 0; i < 3; i++)
                    o[i] = tev_math8(T[st->ci[0][i]], T[st->ci[1][i]], T[st->ci[2][i]], T[st->ci[3][i]], st->cbias, st->csub, st->cscale, st->cclamp);
                o[3] = tev_math8(T[st->ai[0]], T[st->ai[1]], T[st->ai[2]], T[st->ai[3]], st->abias, st->asub, st->ascale, st->aclamp);
                for (int i = 0; i < 3; i++) T[st->cdest * 4 + i] = o[i];
                T[st->adest * 4 + 3] = o[3];
            }
            for (int j = 0; j < 4; j++) T[j] = v8_lim(T[j], 0, 255);
            gx_finish8(cp + x, zp + x, n, on, z, T);
        }
    }
}
static void gx_raster(const GxVert *A, const GxVert *B, const GxVert *C)
{
    const GxVert *in[3] = {A, B, C};
    GxScr v[3];
    for (int i = 0; i < 3; i++) {
        float w = in[i]->p[3], iw = 1.0f / w;
        v[i].x = in[i]->p[0] * iw * G.wd + G.xo - G.offx;
        v[i].y = in[i]->p[1] * iw * G.ht + G.yo - G.offy;
        v[i].z = in[i]->p[2] * iw * G.zr + G.fz;
        v[i].iw = iw;
        for (int k = 0; k < 2; k++) for (int j = 0; j < 4; j++) v[i].c[k][j] = in[i]->c[k][j] * iw;
        for (int t = 0; t < 8; t++) if (G.coord_used[t]) for (int j = 0; j < 3; j++) v[i].t[t][j] = in[i]->t[t][j] * iw;
    }
    float area = (v[1].x - v[0].x) * (v[2].y - v[0].y) - (v[1].y - v[0].y) * (v[2].x - v[0].x);
    if (!(fabsf(area) > 1e-6f) || !isfinite(area)) return;
    if (area < 0) { GxScr t = v[1]; v[1] = v[2]; v[2] = t; area = -area; }
    float fx0 = fminf(v[0].x, fminf(v[1].x, v[2].x)), fx1 = fmaxf(v[0].x, fmaxf(v[1].x, v[2].x));
    float fy0 = fminf(v[0].y, fminf(v[1].y, v[2].y)), fy1 = fmaxf(v[0].y, fmaxf(v[1].y, v[2].y));
    if (fx1 < (float)G.x0 || fy1 < (float)G.y0 || fx0 > (float)G.x1 + 1 || fy0 > (float)G.y1 + 1) return;
    int x0 = fx0 < (float)G.x0 ? G.x0 : (int)fx0, x1 = fx1 > (float)G.x1 ? G.x1 : (int)fx1;
    int y0 = fy0 < (float)G.y0 ? G.y0 : (int)fy0, y1 = fy1 > (float)G.y1 ? G.y1 : (int)fy1;
    float inv = 1.0f / area;
    const int tint = G.blade && (saber_all >= 0 || saber_any);   /* your saber colour: drawn pixel by pixel (a blade is small) */
    if (!tint && G.fast && !gx_no_fast && (x1 - x0 < 10 || !G.eight)) { gx_raster_fast(v, inv, x0, y0, x1, y1); return; }
    if (!tint && G.fast && gx_no_fast == 3) { gx_raster_fast(v, inv, x0, y0, x1, y1); return; }
    if (!tint && G.eight && gx_no_fast != 1) { gx_raster_8(v, inv, x0, y0, x1, y1); return; }
    int tl0 = gx_topleft(&v[1], &v[2]), tl1 = gx_topleft(&v[2], &v[0]), tl2 = gx_topleft(&v[0], &v[1]);
    for (int y = y0; y <= y1; y++) {
        if (gx_band_n > 1 && (y >> 3) % gx_band_n != gx_band_id) continue;   /* another thread's rows */
        float py = (float)y + 0.5f, xl = (float)x0, xr = (float)x1 + 1.0f;
        int empty = 0;
        for (int e = 0; e < 3; e++) {                     /* where this row is inside each edge */
            const GxScr *a = &v[(e + 1) % 3], *b = &v[(e + 2) % 3];
            float D = b->y - a->y, K = (b->x - a->x) * (py - a->y) + D * a->x;
            if (D > 0) { float lim = K / D; if (lim < xr) xr = lim; }
            else if (D < 0) { float lim = K / D; if (lim > xl) xl = lim; }
            else if (K < 0) empty = 1;
        }
        if (empty || xr < xl) continue;
        int xs = (int)floorf(xl - 0.5f) - 1, xe = (int)floorf(xr - 0.5f) + 1;
        if (xs < x0) xs = x0;
        if (xe > x1) xe = x1;
        for (int x = xs; x <= xe; x++) {
            float px = (float)x + 0.5f;
            float e0 = (v[2].x - v[1].x) * (py - v[1].y) - (v[2].y - v[1].y) * (px - v[1].x);
            float e1 = (v[0].x - v[2].x) * (py - v[2].y) - (v[0].y - v[2].y) * (px - v[2].x);
            float e2 = (v[1].x - v[0].x) * (py - v[0].y) - (v[1].y - v[0].y) * (px - v[0].x);
            if (e0 < 0 || e1 < 0 || e2 < 0) continue;
            if ((e0 == 0 && !tl0) || (e1 == 0 && !tl1) || (e2 == 0 && !tl2)) continue;
            float l0 = e0 * inv, l1 = e1 * inv, l2 = e2 * inv;
            float zf = l0 * v[0].z + l1 * v[1].z + l2 * v[2].z;
            uint32_t z = zf <= 0 ? 0 : zf >= 16777215.f ? 16777215u : (uint32_t)zf;
            if (G.zon && !gx_cmpf((int)z, (int)efb_z[(size_t)y * EFB_W + (size_t)x], G.zfunc)) continue;
            float pw = 1.0f / (l0 * v[0].iw + l1 * v[1].iw + l2 * v[2].iw);
            int ras[2][4] = {{0}};
            for (int k = 0; k < 2; k++) if (G.need_ras[k]) for (int j = 0; j < 4; j++) {
                float c = (l0 * v[0].c[k][j] + l1 * v[1].c[k][j] + l2 * v[2].c[k][j]) * pw;
                ras[k][j] = c <= 0 ? 0 : c >= 1 ? 255 : (int)(c * 255.f + 0.5f);
            }
            float tc[8][3];
            for (int t = 0; t < 8; t++) if (G.coord_used[t])
                for (int j = 0; j < 3; j++) tc[t][j] = (l0 * v[0].t[t][j] + l1 * v[1].t[t][j] + l2 * v[2].t[t][j]) * pw;
            gx_shade(x, y, z, ras, tc);
        }
    }
}
static void gx_lerp(GxVert *o, const GxVert *a, const GxVert *b, float t)
{
    const float *pa = (const float *)a, *pb = (const float *)b;
    float *po = (float *)o;
    for (size_t i = 0; i < sizeof(GxVert) / sizeof(float); i++) po[i] = pa[i] + (pb[i] - pa[i]) * t;
}
/* ---- drawing on helper threads ----
   The game's thread only records what to draw (state, triangles, clears, colour tables).
   When a picture is finished it goes to the helper threads, each drawing every Nth band
   of 8 rows. If they are still busy with the last picture, the new one is dropped: the
   game never waits for the drawing. */
typedef struct { int kind, idx; short y0, y1; } GxJob;                  /* 1 state, 2 triangle, 3 clear, 4 colour table, 5 copy to texture */
typedef struct { int x0, y0, w, h, zc; uint32_t c, keep, z; } GxClear;
typedef struct { uint32_t dst, n, off; } GxTlut;
typedef struct { int x0, y0, w, h; uint32_t val, dst, stride, pixfmt; int filt[3]; } GxCopy;
typedef struct {
    GxJob *job; int nj, cj;
    GxState *st; int nst, cst;
    const GxVert *(*tri)[3]; int ntri, ctri;              /* a triangle: where its three points are */
    GxVert **vb; int nv, cvb;                             /* the points, in blocks that never move */
    GxClear *clr; int nclr, cclr;
    GxTlut *tl; int ntl, ctl;
    GxCopy *cp; int ncp, ccp;
    uint8_t *pool; size_t npool, cpool;
    int sx, sy, sw, sh;
} GxFrame;
static GxFrame gx_fr[3];                                  /* one is being recorded, one may wait, one is being drawn */
static int gx_rec, gx_busy, gx_left, gx_ren;
static int gx_ready = -1;                                 /* the picture that waits for the helpers, -1: none */
static int gx_lock;                                       /* held while busy / ready / ren change together */
static uint64_t gx_frame_t0;
static uint64_t gx_draw_last;                             /* microseconds the helpers needed for the last picture they finished */
static void *gx_go[8];
static void *gx_grow(void *p, int *cap, int need, size_t each)
{
    if (need <= *cap) return p;
    int c = *cap ? *cap : 256;
    while (c < need) c *= 2;
    void *q = realloc(p, (size_t)c * each);
    if (!q) { fprintf(stderr, "out of memory for the picture\n"); exit(1); }
    *cap = c;
    return q;
}
static void gx_job(int kind, int idx)
{
    GxFrame *f = &gx_fr[gx_rec];
    f->job = gx_grow(f->job, &f->cj, f->nj + 1, sizeof *f->job);
    f->job[f->nj].kind = kind; f->job[f->nj++].idx = idx;
}
/* A set-up is 4.3 KB, mostly 16 colour stages and 8 textures. Only the stages in use
   (nst) count: the rest are never read. */
static size_t gx_st_head(const GxState *s) { return __builtin_offsetof(GxState, st) + (size_t)(s->nst > 0 && s->nst <= 16 ? s->nst : 16) * sizeof(GxStage); }
static int gx_st_same(const GxState *a, const GxState *b)
{
    return a->nst == b->nst && !memcmp(a, b, gx_st_head(a)) && !memcmp(&a->tex, &b->tex, sizeof *a - __builtin_offsetof(GxState, tex));
}
static void gx_st_load(const GxState *s)                  /* G = *s, without the stages not in use */
{
    memcpy(&G, s, gx_st_head(s));
    memcpy(&G.tex, &s->tex, sizeof G - __builtin_offsetof(GxState, tex));
}
static unsigned long long gx_st_n, gx_st_kept;            /* set-ups the game made, of them stored */
static void gx_rec_state(void)
{
    GxFrame *f = &gx_fr[gx_rec];
    gx_st_n++;
    if (f->nst > 0 && gx_st_same(&f->st[f->nst - 1], &G)) return;   /* nothing changed: the helpers have it already */
    gx_st_kept++;
    f->st = gx_grow(f->st, &f->cst, f->nst + 1, sizeof *f->st);
    f->st[f->nst] = G;
    gx_job(1, f->nst++);
}
#define GX_VB 4096
static GxVert *gx_vnew(GxFrame *f)                        /* room for one more point */
{
    int b = f->nv / GX_VB;
    if (b >= f->cvb) {
        f->vb = realloc(f->vb, (size_t)(b + 1) * sizeof *f->vb);
        if (f->vb) f->vb[b] = malloc(GX_VB * sizeof(GxVert));
        if (!f->vb || !f->vb[b]) { fprintf(stderr, "out of memory for the picture\n"); exit(1); }
        f->cvb = b + 1;
    }
    return &f->vb[b][f->nv++ % GX_VB];
}
static void gx_rec_tri(const GxVert *a, const GxVert *b, const GxVert *c, int y0, int y1)
{
    GxFrame *f = &gx_fr[gx_rec];
    const GxVert *in[3] = {a, b, c};
    f->tri = gx_grow(f->tri, &f->ctri, f->ntri + 1, sizeof *f->tri);
    for (int i = 0; i < 3; i++) {
        if (!in[i]->kept) { GxVert *v = gx_vnew(f); *v = *in[i]; v->kept = f->nv; in[i] = v; }   /* a cut or widened one: store it now */
        f->tri[f->ntri][i] = in[i];
    }
    gx_job(2, f->ntri);
    f->job[f->nj - 1].y0 = (short)y0; f->job[f->nj - 1].y1 = (short)y1;
    f->ntri++;
}
static void gx_do_clear(const GxClear *k)
{
    for (int y = k->y0; y < k->y0 + k->h; y++) {
        if (gx_band_n > 1 && (y >> 3) % gx_band_n != gx_band_id) continue;
        for (int x = k->x0; x < k->x0 + k->w; x++) {
            size_t at = (size_t)y * EFB_W + (size_t)x;
            efb_c[at] = (efb_c[at] & k->keep) | (k->c & ~k->keep);
            if (k->zc) efb_z[at] = k->z;
        }
    }
}
static void gx_rec_clear(const GxClear *k)
{
    if (gx_drop) return;
    GxFrame *f = &gx_fr[gx_rec];
    f->clr = gx_grow(f->clr, &f->cclr, f->nclr + 1, sizeof *f->clr);
    f->clr[f->nclr] = *k;
    gx_job(3, f->nclr++);
}
static void gx_rec_tlut(uint32_t dst, const uint8_t *src, uint32_t n)
{
    GxFrame *f = &gx_fr[gx_rec];
    if (f->npool + n > f->cpool) {
        size_t c = f->cpool ? f->cpool : 65536;
        while (c < f->npool + n) c *= 2;
        uint8_t *q = realloc(f->pool, c);
        if (!q) { fprintf(stderr, "out of memory for the picture\n"); exit(1); }
        f->pool = q; f->cpool = c;
    }
    memcpy(f->pool + f->npool, src, n);
    f->tl = gx_grow(f->tl, &f->ctl, f->ntl + 1, sizeof *f->tl);
    f->tl[f->ntl].dst = dst; f->tl[f->ntl].n = n; f->tl[f->ntl].off = (uint32_t)f->npool;
    f->npool += n;
    gx_job(4, f->ntl++);
}
static void gx_frame_reset(GxFrame *f, int keep_tables)  /* a dropped picture still keeps its colour tables */
{
    int k = 0;
    if (keep_tables) for (int j = 0; j < f->nj; j++) if (f->job[j].kind == 4) f->job[k++] = f->job[j];
    f->nj = k; f->nst = 0; f->ntri = 0; f->nv = 0; f->nclr = 0; f->ncp = 0;
    gx_dirty = 1;                                         /* the new picture needs its first set-up */
    if (!keep_tables) { f->ntl = 0; f->npool = 0; }
}

/* ---- the picture copied into a texture (an "EFB copy") ----
   Games draw something (a shadow, a glow, a small picture of the scene), copy it into
   memory as a texture, then draw with that texture. The copy is written in the same
   tiled formats the texture reader understands. */
static void gx_copy_src(const GxCopy *k, int x, int y, int *c)     /* one source pixel: r g b a */
{
    if (x >= EFB_W) x = EFB_W - 1;
    if (y >= EFB_H) y = EFB_H - 1;
    size_t at = (size_t)y * EFB_W + (size_t)x;
    if (k->pixfmt == 3) {                                         /* depth picture: the 24-bit depth as bytes */
        uint32_t z = efb_z[at];
        c[0] = (int)(z >> 16) & 255; c[1] = (int)(z >> 8) & 255; c[2] = (int)z & 255; c[3] = 255;
        return;
    }
    uint32_t v = efb_c[at];
    c[3] = k->pixfmt == 1 ? (int)(v >> 24) : 255;                /* only the RGBA6 picture keeps see-through */
    if (k->filt[0] == 0 && k->filt[1] == 64 && k->filt[2] == 0) {
        c[0] = (int)(v >> 16) & 255; c[1] = (int)(v >> 8) & 255; c[2] = (int)v & 255;
        return;
    }
    /* the chip's copy filter: rows above, here and below, weighted in 64ths (games use it
       to blur, or to darken a picture they will add back on top as a glow) */
    uint32_t up = efb_c[(size_t)(y > 0 ? y - 1 : 0) * EFB_W + (size_t)x], dn = efb_c[(size_t)(y < EFB_H - 1 ? y + 1 : y) * EFB_W + (size_t)x];
    for (int i = 0; i < 3; i++) {
        int sh = 16 - 8 * i;
        int t = ((int)(up >> sh) & 255) * k->filt[0] + ((int)(v >> sh) & 255) * k->filt[1] + ((int)(dn >> sh) & 255) * k->filt[2];
        t >>= 6;
        c[i] = t > 255 ? 255 : t;
    }
}
/* The size of a copy in memory: rows of blocks, how far apart they are. */
static int gx_copy_size(const GxCopy *k, int *bx_n, int *by_n, int *bw, int *bh, int *bb, uint32_t *stride)
{
    int tp = (int)((k->val >> 3) & 15), fmt = tp / 2 + (tp & 1) * 8, half = (int)(k->val >> 9) & 1;
    int W = half ? k->w / 2 : k->w, H = half ? k->h / 2 : k->h;
    if (W <= 0 || H <= 0) return 0;
    *bw = 4; *bh = 4; *bb = 32;
    if (fmt == 0) *bw = *bh = 8;                                  /* 4 bits a pixel */
    else if (fmt == 1 || fmt == 2 || fmt == 7 || fmt == 8 || fmt == 9 || fmt == 10) *bw = 8;   /* 8 bits */
    else if (fmt == 6) *bb = 64;                                  /* 32 bits */
    else if (fmt > 12) return 0;
    *bx_n = (W + *bw - 1) / *bw; *by_n = (H + *bh - 1) / *bh;
    *stride = k->stride ? k->stride : (uint32_t)(*bx_n * *bb);
    return 1;
}
static void gx_copy_mark(const GxCopy *k)
{
    int bx_n, by_n, bw, bh, bb; uint32_t stride;
    if (!gx_copy_size(k, &bx_n, &by_n, &bw, &bh, &bb, &stride)) return;
    if (!gx_phys(k->dst, (uint32_t)(by_n - 1) * stride + (uint32_t)(bx_n * bb))) return;
    for (int by = 0; by < by_n; by++) gx_mark((k->dst + (uint32_t)by * stride) & 0x3FFFFFFFu, (uint32_t)(bx_n * bb));
}
/* one row of the screen as A R G B pixels, with the chip's copy filter (the same sums as
   gx_copy_src, for 8 pixels at once) */
static void gx_copy_line(const GxCopy *k, int x0, int y, int n, uint32_t *o)
{
    if (y >= EFB_H) y = EFB_H - 1;
    int have = x0 < EFB_W ? EFB_W - x0 : 0, i = 0;
    if (have > n) have = n;
    const size_t at = (size_t)y * EFB_W + (size_t)x0;
    const uint32_t keep = k->pixfmt == 1 ? 0 : 0xFF000000u;       /* only the RGBA6 picture keeps see-through */
    if (k->pixfmt == 3) for (; i < have; i++) o[i] = (efb_z[at + (size_t)i] & 0xFFFFFFu) | 0xFF000000u;
    else if (k->filt[0] == 0 && k->filt[1] == 64 && k->filt[2] == 0) for (; i < have; i++) o[i] = efb_c[at + (size_t)i] | keep;
    else {
        const uint32_t *v = &efb_c[at], *up = y > 0 ? v - EFB_W : v, *dn = y < EFB_H - 1 ? v + EFB_W : v;
        for (; i + 8 <= have; i += 8) {
            V8 A, B, C, sum = v8_all(0);
            memcpy(&A, up + i, 32); memcpy(&B, v + i, 32); memcpy(&C, dn + i, 32);
            for (int sh = 0; sh < 24; sh += 8)
                sum |= v8_lim(((A >> sh & 255) * k->filt[0] + (B >> sh & 255) * k->filt[1] + (C >> sh & 255) * k->filt[2]) >> 6, 0, 255) << sh;
            sum |= (B & (int)0xFF000000) | (int)keep;
            memcpy(o + i, &sum, 32);
        }
    }
    for (; i < n; i++) {                                          /* the rest, and what lies beyond the edge */
        int c[4];
        gx_copy_src(k, x0 + i, y, c);
        o[i] = (uint32_t)c[3] << 24 | (uint32_t)c[0] << 16 | (uint32_t)c[1] << 8 | (uint32_t)c[2];
    }
}
/* next: shared by all helpers, each takes the next row of blocks (NULL: one thread does it all) */
static void gx_do_copy(const GxCopy *k, int *next)
{
    int tp = (int)((k->val >> 3) & 15), fmt = tp / 2 + (tp & 1) * 8, half = (int)(k->val >> 9) & 1;
    static const float gam[4] = {1.0f, 1.7f, 2.2f, 2.2f};
    float g = gam[(k->val >> 7) & 3];
    uint8_t gtab[256];                                            /* the copy's brightness curve (gamma) */
    if (g != 1.0f) for (int i = 0; i < 256; i++) gtab[i] = (uint8_t)(int)(powf((float)i / 255.f, 1.f / g) * 255.f + 0.5f);
    int inten = (int)(k->val >> 15) & 1 && k->pixfmt != 3 && (fmt <= 3 || fmt == 8);
    int W = half ? k->w / 2 : k->w, H = half ? k->h / 2 : k->h;
    if (W <= 0 || H <= 0) return;
    int bx_n, by_n, bw, bh, bb; uint32_t stride;
    if (!gx_copy_size(k, &bx_n, &by_n, &bw, &bh, &bb, &stride)) return;
    uint32_t need = (uint32_t)(by_n - 1) * stride + (uint32_t)(bx_n * bb);
    uint8_t *dst = gx_own(k->dst, need);                          /* never the game's memory: see gx_mark */
    if (!dst) return;
    uint32_t line[1100], two[2][1100];                            /* (a copy is at most 1024 wide) */
    for (int mine = 0;;) {
        int by = next ? __atomic_fetch_add(next, 1, __ATOMIC_ACQ_REL) : mine++;
        if (by >= by_n) break;
        for (int py = 0; py < bh; py++) {
            int oy = by * bh + py;
            if (oy >= H) oy = H - 1;                              /* the edge of the last block repeats */
            if (half) {                                           /* half size: the average of 2 x 2 */
                gx_copy_line(k, k->x0, k->y0 + 2 * oy, 2 * W, two[0]); gx_copy_line(k, k->x0, k->y0 + 2 * oy + 1, 2 * W, two[1]);
                for (int x = 0; x < W; x++) {                     /* two colours at once: each has 16 bits of room */
                    const uint32_t a = two[0][2 * x], b = two[0][2 * x + 1], c = two[1][2 * x], d = two[1][2 * x + 1], m = 0x00FF00FFu;
                    const uint32_t lo = (((a & m) + (b & m) + (c & m) + (d & m) + 0x00020002u) >> 2) & m;
                    const uint32_t hi = (((a >> 8 & m) + (b >> 8 & m) + (c >> 8 & m) + (d >> 8 & m) + 0x00020002u) >> 2) & m;
                    line[x] = hi << 8 | lo;
                }
            } else gx_copy_line(k, k->x0, k->y0 + oy, W, line);
            if (g != 1.0f) for (int x = 0; x < W; x++)
                line[x] = (line[x] & 0xFF000000u) | (uint32_t)gtab[line[x] >> 16 & 255] << 16 | (uint32_t)gtab[line[x] >> 8 & 255] << 8 | gtab[line[x] & 255];
            if (inten) for (int x = 0; x < W; x++) {              /* brightness, the way the chip does it */
                uint32_t Y = (66 * (line[x] >> 16 & 255) + 129 * (line[x] >> 8 & 255) + 25 * (line[x] & 255) + 128) / 256 + 16;
                line[x] = (line[x] & 0xFF00FFFFu) | (Y > 255 ? 255 : Y) << 16;
            }
            for (int x = W; x < bx_n * bw; x++) line[x] = line[W - 1];
            const uint32_t *q = line;
            for (int bx = 0; bx < bx_n; bx++, q += bw) {
                uint8_t *b = dst + (size_t)by * stride + (size_t)bx * (size_t)bb + (fmt == 0 ? py * 4 : (fmt >= 3 && fmt <= 6) || fmt >= 11 ? py * bw * 2 : py * bw);
                #define GX_EACH(code) for (int i = 0; i < bw; i++) { const uint32_t v = q[i]; code } break
                switch (fmt) {                                    /* v = A R G B; the first value is red (or the brightness) */
                case 0: for (int i = 0; i < 8; i += 2) b[i / 2] = (uint8_t)((q[i] >> 16 & 0xF0) | (q[i + 1] >> 20 & 15)); break;
                case 1: case 8: GX_EACH(b[i] = (uint8_t)(v >> 16););
                case 2: GX_EACH(b[i] = (uint8_t)((v >> 24 & 0xF0) | (v >> 20 & 15)););
                case 3: GX_EACH(b[2 * i] = (uint8_t)(v >> 24); b[2 * i + 1] = (uint8_t)(v >> 16););
                case 4: GX_EACH(const uint32_t c = (v >> 8 & 0xF800) | (v >> 5 & 0x7E0) | (v >> 3 & 31); b[2 * i] = (uint8_t)(c >> 8); b[2 * i + 1] = (uint8_t)c;);
                case 5: GX_EACH(const uint32_t c = v >> 29 == 7 ? 0x8000u | (v >> 9 & 0x7C00) | (v >> 6 & 0x3E0) | (v >> 3 & 31)
                                                                : (v >> 29) << 12 | (v >> 12 & 0xF00) | (v >> 8 & 0xF0) | (v >> 4 & 15);
                                b[2 * i] = (uint8_t)(c >> 8); b[2 * i + 1] = (uint8_t)c;);
                case 6: GX_EACH(b[2 * i] = (uint8_t)(v >> 24); b[2 * i + 1] = (uint8_t)(v >> 16); b[32 + 2 * i] = (uint8_t)(v >> 8); b[33 + 2 * i] = (uint8_t)v;);
                case 7: GX_EACH(b[i] = (uint8_t)(v >> 24););
                case 9: GX_EACH(b[i] = (uint8_t)(v >> 8););
                case 10: GX_EACH(b[i] = (uint8_t)v;);
                case 11: GX_EACH(b[2 * i] = (uint8_t)(v >> 16); b[2 * i + 1] = (uint8_t)(v >> 8););
                case 12: GX_EACH(b[2 * i] = (uint8_t)(v >> 8); b[2 * i + 1] = (uint8_t)v;);
                }
            }
        }
    }
}
static void gx_rec_copy(const GxCopy *k)
{
    if (gx_drop) return;
    GxFrame *f = &gx_fr[gx_rec];
    f->cp = gx_grow(f->cp, &f->ccp, f->ncp + 1, sizeof *f->cp);
    f->cp[f->ncp] = *k;
    gx_job(5, f->ncp++);
}
/* All drawing threads meet here: a copy needs every band drawn before it, and every
   band drawn after it may use the copy. */
__declspec(dllimport) int __stdcall SwitchToThread(void);
static long gx_bar_count, gx_bar_gen;
#define GX_PARTS 64
static int gx_copy_next[GX_PARTS];                        /* for each copy: its next free row */
static void gx_barrier(void)
{
    if (gx_band_n <= 1) return;
    long gen = __atomic_load_n(&gx_bar_gen, __ATOMIC_ACQUIRE);
    if (__atomic_add_fetch(&gx_bar_count, 1, __ATOMIC_ACQ_REL) == gx_band_n) {
        __atomic_store_n(&gx_bar_count, 0, __ATOMIC_RELAXED);
        __atomic_add_fetch(&gx_bar_gen, 1, __ATOMIC_ACQ_REL);
    } else
        for (int spin = 0; __atomic_load_n(&gx_bar_gen, __ATOMIC_ACQUIRE) == gen; spin++) if (spin > 64) SwitchToThread();
}
static int gx_in_band(const GxJob *jb)                    /* does any of its rows belong to this helper? */
{
    int b0 = jb->y0 >> 3, b1 = jb->y1 >> 3;
    if (b1 - b0 + 1 >= gx_band_n) return 1;
    int d = (gx_band_id - b0 % gx_band_n + gx_band_n) % gx_band_n;
    return b0 + d <= b1;
}
static _Thread_local const GxState *gx_have;              /* the stored set-up this helper holds in G now */
static void gx_run_jobs(const GxFrame *f, int from, int to, const GxState *next)   /* next: the set-up to start with; only copied when it is needed */
{
    for (int j = from; j < to; j++) {
        const GxJob *jb = &f->job[j];
        switch (jb->kind) {
        case 1: next = &f->st[jb->idx]; break;
        case 2:
            if (!gx_in_band(jb)) break;
            if (next) { if (next != gx_have) { gx_st_load(next); gx_have = next; } next = NULL; }
            gx_raster(f->tri[jb->idx][0], f->tri[jb->idx][1], f->tri[jb->idx][2]); break;
        case 3: gx_do_clear(&f->clr[jb->idx]); break;
        case 4: { const GxTlut *t = &f->tl[jb->idx]; if (t->dst + t->n <= sizeof tmem) memcpy(tmem_cur + t->dst, f->pool + t->off, t->n); break; }
        case 5: gx_barrier(); if (jb->idx < GX_PARTS) gx_do_copy(&f->cp[jb->idx], &gx_copy_next[jb->idx]); else if (gx_band_id == 0) gx_do_copy(&f->cp[jb->idx], NULL); gx_barrier(); break;
        }
    }
}
/* Processors have fast and slow cores, and other programs need some too. With equal shares
   the picture waits for the slowest helper; so it is cut into many slices (every 22nd band of
   8 rows), and a helper that is done takes the next free one. A copy into a texture needs
   everything before it: there all helpers meet, then the slices start again. */
#define GX_SLICES 22
static int gx_next[GX_PARTS];                             /* the next free slice, for each part between two copies */
static int gx_equal;                                      /* (for tests) 1: equal shares, as before */
static void gx_run_frame(const GxFrame *f)
{
    gx_have = NULL;                                       /* (the list of set-ups is used again for every picture) */
    if (gx_band_n <= 1 || f->ntl || f->ncp >= GX_PARTS || gx_equal) {   /* colour tables must be loaded in order: equal shares */
        gx_run_jobs(f, 0, f->nj, NULL);
        return;
    }
    const int me = gx_band_id, all = gx_band_n;
    const GxState *first = NULL;
    for (int from = 0, part = 0;; part++) {
        const GxState *last = first;
        int to = from;
        for (; to < f->nj && f->job[to].kind != 5; to++) if (f->job[to].kind == 1) last = &f->st[f->job[to].idx];
        gx_band_n = GX_SLICES;
        while ((gx_band_id = __atomic_fetch_add(&gx_next[part], 1, __ATOMIC_ACQ_REL)) < GX_SLICES) gx_run_jobs(f, from, to, first);
        gx_band_n = all; gx_band_id = me;
        if (to >= f->nj) break;
        gx_barrier();
        gx_do_copy(&f->cp[f->job[to].idx], &gx_copy_next[f->job[to].idx]);   /* everybody helps, row by row */
        gx_barrier();
        first = last; from = to + 1;
    }
}
/* ---- the same jobs, drawn by the graphics card (see recomp_gpu.c) ----
   The card keeps its own picture, depth and copied textures, in a finer size than the Wii's. The
   game never reads any of them back, so nothing has to return but the finished picture. F8
   changes between the card and the processor; native_gpu.txt ("off") keeps the card out. */
static volatile int gpu_left_out;                         /* 1: native_gpu.txt says off; F8 starts the card all the same */
static int gpu_have, gpu_want = 1;                        /* gpu_have: 1 = the card is ready */
static int gpu_fine = 4;                                  /* inner pixels per Wii pixel, each way */
static char gpu_note[400] = "not started";
static unsigned long long gpu_pics, gpu_us, gpu_wait_us, gpu_odd[5];   /* odd: copy not known, other size, other format, colour table on a copy, no room */
static uint32_t *gpu_px;                                  /* room to unpack one texture */
static size_t gpu_px_n;
static uint32_t *pic_big(int *w, int *h);                 /* where the window-sized picture goes */
static int pic_fresh;                                     /* ... and it is the newest one */
static void gpu_switch_file(int write, const char *text, char *got, size_t n)
{
    char path[1100];
    snprintf(path, sizeof path, "%s", g_report_path);
    char *a = strrchr(path, '/'), *b = strrchr(path, '\\');
    if (!a || (b && b > a)) a = b;
    size_t at = a ? (size_t)(a + 1 - path) : 0;
    snprintf(path + at, sizeof path - at, "native_gpu.txt");
    FILE *f = fopen(path, write ? "w" : "r");
    if (!write) got[0] = 0;
    if (!f) return;
    if (write) fprintf(f, "%s\n\nThis file belongs to Lightsaber Duels PC: it says whether your graphics card draws the game.\noff = the processor draws.\nintel = the Intel graphics chip draws, in twice the size each way. The NVIDIA or AMD card is not used.\non = the NVIDIA or AMD card draws, in four times the size: only for a PC whose graphics driver is stable.\n", text);
    else if (!fgets(got, (int)n, f)) got[0] = 0;
    if (write) { fflush(f); _commit(_fileno(f)); }        /* really on the disk, even if the PC stops a moment later */
    fclose(f);
}
static int gpu_after;                                     /* what the file says after an orderly end: 2 intel, 1 on, 0 off */
static void gpu_ended_well(void)                          /* the game stopped in an orderly way */
{
    char got[64];
    gpu_switch_file(0, NULL, got, sizeof got);
    if (!strncmp(got, "drawing", 7)) gpu_switch_file(1, gpu_after == 2 ? "intel" : gpu_after ? "on" : "off", NULL, 0);
}
static unsigned long __stdcall gpu_init_thread(void *arg)
{
    char got[64], say[64];
    const int forced = arg != NULL;
    thr_name = "the start of the graphics card";
    gpu_switch_file(0, NULL, got, sizeof got);
    if (!strncmp(got, "drawing", 7) || !strncmp(got, "trying", 6)) {   /* the last run ended without a goodbye: a crash, or the whole PC stopped */
        gpu_switch_file(1, "off (the game or the PC stopped while the card was drawing)", NULL, 0);
        strcpy(got, "off (");
    }
    const int intel = !strncmp(got, "intel", 5);
    if (!forced && !intel && strncmp(got, "on", 2)) {               /* only when asked for: on this game's first PC the card's driver brought Windows down */
        if (!got[0]) gpu_switch_file(1, "off", NULL, 0);
        snprintf(gpu_note, sizeof gpu_note, "%s", !strncmp(got, "off (", 5) ? "switched off: the game or the PC stopped while the card was drawing" : "off (the processor draws; native_gpu.txt says how to change that)");
        gpu_left_out = 1;
        return 0;
    }
    (void)say;
    gpu_after = intel ? 2 : !strncmp(got, "on", 2);
    gpu_chip = gpu_after != 1;                            /* F8 on its own only ever starts the Intel chip */
    gpu_fine = gpu_chip ? 2 : 4;
    gpu_switch_file(1, "drawing", NULL, 0);               /* stays in the file if this run ends badly */
    int ok = gpu_start(gpu_fine, gpu_note, sizeof gpu_note);
    if (!ok) gpu_ended_well();
    __atomic_store_n(&gpu_have, ok, __ATOMIC_RELEASE);
    return 0;
}
__declspec(dllimport) void *__stdcall CreateThread(void *sa, size_t stack, unsigned long (__stdcall *fn)(void *), void *arg, unsigned long flags, unsigned long *id);
static void gpu_key(void)                                 /* F8 */
{
    if (gpu_left_out) { gpu_left_out = 0; gpu_want = 1; CreateThread(NULL, 0, gpu_init_thread, (void *)1, 0, NULL); }
    else gpu_want = !gpu_want;
}
static uint32_t gpu_tex_size(const GxTex *t) { return (uint32_t)t->bpr * (uint32_t)((t->h + t->bh - 1) / t->bh) * (uint32_t)t->bb; }
static void *gpu_texture(const GxTex *t, float *part)     /* the card's copy of a texture; made when it is new */
{
    part[0] = part[1] = 1;
    if (t->copied) {
        int W, H, fmt;
        static const int8_t like[13] = {0, 1, 2, 3, 4, 5, 6, 1, 1, 1, 1, 3, 3};
        void *v = gpu_copied(t->own, &W, &H, &fmt);
        if (v) {
            if (t->fmt >= 8 && t->fmt <= 10) gpu_odd[3]++;
            else if (like[fmt] != t->fmt) gpu_odd[2]++;
            if (t->w != W || t->h != H) { gpu_odd[1]++; part[0] = (float)t->w / (float)W; part[1] = (float)t->h / (float)H; }
            return v;
        }
        gpu_odd[0]++;                                     /* (made before the card took over, or a part of a bigger copy) */
    }
    uint64_t key;
    int w = t->w, h = t->h;
    if (!t->data) key = 7, w = h = 1;
    else if (t->rep) { key = 1ull << 62 | (uint64_t)(uintptr_t)t->rep; w = t->rw; h = t->rh; }
    else if (t->px) key = 1ull << 63 | t->id;
    else {
        uint32_t sum = gx_tc_sum(t->data, gpu_tex_size(t)), pal = 0;
        if (t->fmt >= 8 && t->fmt <= 10) {
            uint32_t pn = (t->fmt == 8 ? 16 : t->fmt == 9 ? 256 : 16384) * 2;
            if (t->pal_off + pn > sizeof tmem) pn = (uint32_t)(sizeof tmem - t->pal_off) & ~31u;
            pal = gx_tc_sum(tmem_cur + t->pal_off, pn) + (uint32_t)t->palfmt;
        }
        key = ((uint64_t)sum << 32 | pal) ^ ((uint64_t)(t->w * 1024 + t->h) << 20 | (uint64_t)t->fmt) * 0x9E3779B97F4A7C15ull;
        key &= (1ull << 62) - 1;
    }
    void *v = gpu_tex_find(key);
    if (v) return v;
    const uint32_t *px = t->rep;
    if (!px) {
        size_t n = (size_t)w * (size_t)h;
        if (n > gpu_px_n) { free(gpu_px); gpu_px = malloc(n * 4); gpu_px_n = gpu_px ? n : 0; }
        if (!gpu_px) { gpu_odd[4]++; return NULL; }
        for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) {
            int c[4];
            if (t->px) { gpu_px[(size_t)y * (size_t)w + (size_t)x] = gx_tc_get(t, x, y); continue; }
            gx_texel(t, x, y, c);
            gpu_px[(size_t)y * (size_t)w + (size_t)x] = (uint32_t)c[3] << 24 | (uint32_t)c[0] << 16 | (uint32_t)c[1] << 8 | (uint32_t)c[2];
        }
        px = gpu_px;
    }
    return gpu_tex_make(key, w, h, px);
}
static void gpu_apply(const GxState *g)                   /* a recorded set-up, in the card's words */
{
    static GpuDraw d;
    GpuTex tx[8];
    int tex_done[8] = {0};
    memset(tx, 0, sizeof tx);
    d.vp0[0] = g->wd; d.vp0[1] = g->ht; d.vp0[2] = g->xo - g->offx; d.vp0[3] = g->yo - g->offy;
    d.vp1[0] = g->zr; d.vp1[1] = g->fz;
    d.m0[0] = g->nst; d.m0[1] = g->alogic; d.m0[2] = g->acomp0; d.m0[3] = g->acomp1;
    d.m1[0] = g->aref0; d.m1[1] = g->aref1; d.m1[2] = g->const_alpha;
    memcpy(d.reg, g->reg, sizeof d.reg);
    for (int s = 0; s < g->nst; s++) {
        const GxStage *q = &g->st[s];
        int32_t *a = d.st[2 * s], *k = d.st[2 * s + 1], col = 0, al = 0, rs = 0, ts = 0;
        for (int j = 0; j < 4; j++) {
            col |= (q->ci[j][0] >> 2) << (4 * j) | ((q->ci[j][0] & 3) == 3) << (16 + j);
            al |= (q->ai[j] >> 2) << (4 * j);
            rs |= g->swap[q->rswap][j] << (2 * j); ts |= g->swap[q->tswap][j] << (2 * j);
        }
        a[0] = col; a[1] = al;
        a[2] = q->cbias | q->csub << 2 | q->cclamp << 3 | q->cscale << 4 | q->cdest << 6 | (q->abias | q->asub << 2 | q->aclamp << 3 | q->ascale << 4 | q->adest << 6) << 8;
        a[3] = q->tex_on | q->map << 1 | q->coord << 4 | (q->chan <= 1 ? q->chan : 2) << 7 | rs << 9 | ts << 17;
        memcpy(k, q->kv, 16);
        if (q->tex_on && !tex_done[q->map]) {
            const GxTex *t = &g->tex[q->map];
            GpuTex *o = &tx[q->map];
            tex_done[q->map] = 1;
            o->view = gpu_texture(t, d.ts[q->map]);
            o->wrap_s = t->ws; o->wrap_t = t->wt;
            o->smooth = pic_nice && (t->mode & 0x10);     /* as the game asks: soft or hard when seen large ... */
            o->mips = pic_nice && (t->mode & 0x60) && !t->copied;   /* ... and smaller versions for far away */
        }
    }
    int box[4] = {g->x0, g->y0, g->x1, g->y1};
    gpu_state(&d, tx, g->blend | (g->blend && g->bsub) << 1 | g->cupd << 2 | g->aupd << 3 | g->dst_alpha << 4 | (g->const_alpha >= 0) << 5 | g->sfac << 6 | g->dfac << 9,
              g->zon | g->zfunc << 1 | g->zupd << 4, box);
}
static void gpu_do_copy(const GxCopy *k)
{
    static const float gam[4] = {1.0f, 1.7f, 2.2f, 2.2f};
    int bx_n, by_n, bw, bh, bb, tp = (int)((k->val >> 3) & 15);
    uint32_t stride;
    if (!gx_copy_size(k, &bx_n, &by_n, &bw, &bh, &bb, &stride)) return;
    GpuCopy c = {k->dst & 0x3FFFFFFFu, k->x0, k->y0, k->w, k->h};
    c.fmt = tp / 2 + (tp & 1) * 8;
    c.half = (int)(k->val >> 9) & 1;
    c.W = c.half ? k->w / 2 : k->w; c.H = c.half ? k->h / 2 : k->h;
    c.pixfmt = (int)k->pixfmt; c.gamma = gam[(k->val >> 7) & 3];
    c.inten = (int)(k->val >> 15) & 1 && k->pixfmt != 3 && (c.fmt <= 3 || c.fmt == 8);
    memcpy(c.filt, k->filt, sizeof c.filt);
    gpu_copy(&c);
}
static int gpu_jobs(const GxFrame *f)                     /* 0: the card is gone */
{
    _Static_assert(sizeof(GxVert) == 148, "recomp_gpu.c counts on this size");
    void *v;
    uint32_t *ix;
    if (!gpu_begin(f->nv, f->ntri, &v, &ix)) return 0;
    for (int b = 0, left = f->nv; left > 0; b++, left -= GX_VB)
        memcpy((uint8_t *)v + (size_t)b * GX_VB * sizeof(GxVert), f->vb[b], (size_t)(left < GX_VB ? left : GX_VB) * sizeof(GxVert));
    for (int i = 0; i < f->ntri; i++) for (int j = 0; j < 3; j++) *ix++ = (uint32_t)(f->tri[i][j]->kept - 1);
    gpu_ready();
    const GxState *st = NULL;
    int fresh = 1;
    for (int j = 0; j < f->nj; j++) {
        const GxJob *jb = &f->job[j];
        switch (jb->kind) {
        case 1: st = &f->st[jb->idx]; fresh = 1; break;
        case 2: {
            int n = 1;
            while (j + n < f->nj && f->job[j + n].kind == 2) n++;   /* the triangles of one set-up go in one command */
            if (st && fresh) { gpu_apply(st); fresh = 0; }
            if (st) gpu_draw(jb->idx, n);
            j += n - 1;
            break;
        }
        case 3: { const GxClear *k = &f->clr[jb->idx]; gpu_clear(k->x0, k->y0, k->w, k->h, k->c, k->keep, k->zc, k->z); fresh = 1; break; }
        case 4: { const GxTlut *t = &f->tl[jb->idx]; if (t->dst + t->n <= sizeof tmem) memcpy(tmem_cur + t->dst, f->pool + t->off, t->n); fresh = 1; break; }
        case 5: gpu_do_copy(&f->cp[jb->idx]); fresh = 1; break;
        }
    }
    return 1;
}
static void gpu_frame(const GxFrame *f)                   /* one whole picture, into gx_shown and the window's buffer */
{
    uint64_t t0 = host_us();
    int bw = 0, bh = 0, ok = gpu_jobs(f);
    uint64_t t1 = host_us();
    uint32_t *big = gx_show && gx_hwnd ? pic_big(&bw, &bh) : NULL;
    if (ok) ok = gpu_show(f->sx, f->sy, f->sw, f->sh, gx_shown, bw, bh, big);
    if (!ok) {
        snprintf(gpu_note + strlen(gpu_note), sizeof gpu_note - strlen(gpu_note), " - stopped working after %llu pictures, the processor draws again", gpu_pics);
        __atomic_store_n(&gpu_have, 0, __ATOMIC_RELEASE);
        return;
    }
    pic_fresh = big != NULL;
    gx_shown_w = f->sw; gx_shown_h = f->sh;
    gx_make_sig();
    gx_presents++;
    gpu_pics++;
    gpu_us += t1 - t0; gpu_wait_us += host_us() - t1;
}
static void gpu_tables_only(const GxFrame *f)             /* the other helpers keep their colour tables up to date */
{
    for (int j = 0; j < f->nj; j++) if (f->job[j].kind == 4) {
        const GxTlut *t = &f->tl[f->job[j].idx];
        if (t->dst + t->n <= sizeof tmem) memcpy(tmem_cur + t->dst, f->pool + t->off, t->n);
    }
}
static void gx_present(int x0, int y0, int w, int h)      /* the finished picture into the window */
{
    for (int y = 0; y < h; y++) memcpy(&gx_shown[(size_t)y * (size_t)w], &efb_c[(size_t)(y0 + y) * EFB_W + (size_t)x0], (size_t)w * 4);
    gx_shown_w = w; gx_shown_h = h;
    gx_make_sig();
    gx_presents++;
}
__declspec(dllimport) void *__stdcall CreateThread(void *sa, size_t stack, unsigned long (__stdcall *fn)(void *), void *arg, unsigned long flags, unsigned long *id);
__declspec(dllimport) void __stdcall Sleep(unsigned long ms);
__declspec(dllimport) void *__stdcall CreateEventA(void *sa, int manual, int initial, const char *name);
__declspec(dllimport) int __stdcall SetEvent(void *h);
__declspec(dllimport) unsigned long __stdcall WaitForSingleObject(void *h, unsigned long ms);
__declspec(dllimport) unsigned long __stdcall GetActiveProcessorCount(unsigned short group);
__declspec(dllimport) void *__stdcall GetCurrentThread(void);
__declspec(dllimport) int __stdcall SetThreadPriority(void *thread, int priority);
static int gx_by_gpu;                                     /* this picture: the card draws it, not the helpers */
static void gx_take_lock(void) { for (int i = 0; __atomic_exchange_n(&gx_lock, 1, __ATOMIC_ACQUIRE); i++) if (i > 64) SwitchToThread(); }
static void gx_free_lock(void) { __atomic_store_n(&gx_lock, 0, __ATOMIC_RELEASE); }
static void gx_start(int i)                               /* all helpers: draw this picture (with the lock held) */
{
    __atomic_store_n(&gx_ren, i, __ATOMIC_RELEASE);
    gx_by_gpu = gpu_want && __atomic_load_n(&gpu_have, __ATOMIC_ACQUIRE);
    gx_frame_t0 = host_us();
    memset(gx_next, 0, sizeof gx_next); memset(gx_copy_next, 0, sizeof gx_copy_next);
    __atomic_store_n(&gx_left, gx_nw, __ATOMIC_RELEASE);
    __atomic_store_n(&gx_busy, 1, __ATOMIC_RELEASE);
    for (int k = 0; k < gx_nw; k++) SetEvent(gx_go[k]);
}
static unsigned long __stdcall gx_worker(void *arg)
{
    thr_name = "a drawing helper";
    SetThreadPriority(GetCurrentThread(), -1);            /* the game and its sound come first */
    gx_band_id = (int)(intptr_t)arg;
    gx_band_n = gx_nw;
    tmem_cur = calloc(1, sizeof tmem);
    if (!tmem_cur) tmem_cur = tmem;
    for (;;) {
        WaitForSingleObject(gx_go[gx_band_id], 0xFFFFFFFFu);
        const GxFrame *f = &gx_fr[__atomic_load_n(&gx_ren, __ATOMIC_ACQUIRE)];
        const int card = gx_by_gpu;
        if (!card) gx_run_frame(f); else if (gx_band_id == 0) gpu_frame(f); else if (f->ntl) gpu_tables_only(f);
        __atomic_fetch_add(&gx_pixels, gx_px_local, __ATOMIC_RELAXED);
        gx_px_local = 0;
        if (__atomic_sub_fetch(&gx_left, 1, __ATOMIC_ACQ_REL) == 0) {   /* the last one done shows it */
            if (!card) gx_present(f->sx, f->sy, f->sw, f->sh);
            if (gx_show && gx_hwnd) pic_hand_over();
            const uint64_t took = host_us() - gx_frame_t0;
            gx_render_us += took;
            gx_take_lock();
            gx_draw_last = took;
            if (gx_ready >= 0) { int next = gx_ready; gx_ready = -1; gx_start(next); }   /* straight on with the waiting one */
            else __atomic_store_n(&gx_busy, 0, __ATOMIC_RELEASE);
            gx_free_lock();
        }
    }
    return 0;
}
static unsigned long __stdcall spd_thread(void *arg);
static void spd_watch(void);
static void gx_threads_init(void)
{
    spd_watch();
    CreateThread(NULL, 0, spd_thread, NULL, 0, NULL);
    unsigned long cores = GetActiveProcessorCount(0xFFFF);
    int n = (int)cores - 2;                               /* leave room for the game and the sound */
    if (n > 8) n = 8;                                     /* gx_go has 8 places */
    if (n < 1) n = 1;
    for (int i = 0; i < n; i++) if (!(gx_go[i] = CreateEventA(NULL, 0, 0, NULL))) return;
    gx_nw = n;
    for (int i = 0; i < n; i++)
        if (!CreateThread(NULL, 0, gx_worker, (void *)(intptr_t)i, 0, NULL)) { gx_nw = 0; return; }
}
/* With the lock held and a picture waiting: will it still wait when the next one is complete? The waiting
   one starts as soon as the helpers finish the current one, and a frame lasts 16.7 ms. Only when the current
   one needs clearly longer than that is the next picture not worth recording. */
static int gx_no_room(void) { return gx_draw_last > host_us() - gx_frame_t0 + 14000; }
static void gx_dispatch(int x0, int y0, int w, int h)    /* a finished picture: draw it, let it wait, or drop it */
{
    GxFrame *f = &gx_fr[gx_rec];
    gx_tc_epoch++;                                        /* also after a dropped picture: the next one's textures may be new */
    f->sx = x0; f->sy = y0; f->sw = w; f->sh = h;
    gx_take_lock();
    int full = gx_busy && gx_ready >= 0;
    int drop_next;
    if (!gx_drop && !full) {
        if (gx_busy) gx_ready = gx_rec; else gx_start(gx_rec);
        for (int i = 0; i < 3; i++) if (i != gx_ready && i != gx_ren) { gx_rec = i; break; }
        drop_next = gx_ready >= 0 && gx_no_room();
        gx_free_lock();
        gx_seq++;
        gx_tc_tidy();
        gx_frame_reset(&gx_fr[gx_rec], 0);
    } else {
        drop_next = full && gx_no_room();
        gx_free_lock();
        gx_skipped++;
        gx_frame_reset(f, 1);
    }
    gx_drop = drop_next;                                  /* no place in sight: the next picture isn't even recorded */
    gx_vc_new++;
}

/* One triangle in front of the camera: is it visible at all? Backs (the chip tells by the
   direction of the corners on the screen: fronts run clockwise), triangles outside the picture
   and ones that cover no pixel's middle are left out here, before the helpers see them. */
#define GX_GUARD 4000.0f                                  /* pixels: farther out, the sums along the edges lose their exactness */
static unsigned long long gx_cut_near, gx_cut_wide;       /* (for the report) triangles cut at the nearest / farthest distance, and very wide ones */
static int gx_clip(GxVert *poly, int np, int plane);
static void gx_tri_front(const GxVert *a, const GxVert *b, const GxVert *c)
{
    const GxVert *in[3] = {a, b, c};
    float x[3], y[3];
    for (int i = 0; i < 3; i++) {
        float iw = 1.0f / in[i]->p[3];
        x[i] = in[i]->p[0] * iw * G.wd + G.xo - G.offx;
        y[i] = in[i]->p[1] * iw * G.ht + G.yo - G.offy;
    }
    if (!(fabsf(x[0]) <= GX_GUARD * 1.01f && fabsf(x[1]) <= GX_GUARD * 1.01f && fabsf(x[2]) <= GX_GUARD * 1.01f &&
          fabsf(y[0]) <= GX_GUARD * 1.01f && fabsf(y[1]) <= GX_GUARD * 1.01f && fabsf(y[2]) <= GX_GUARD * 1.01f)) {
        static int inside;                                /* reaches far out of the picture: cut it to size first */
        if (inside) return;
        GxVert poly[9] = {*a, *b, *c};
        for (int i = 0; i < 3; i++) poly[i].kept = 0;
        int np = 3;
        for (int plane = 3; plane < 7 && np >= 3; plane++) np = gx_clip(poly, np, plane);
        gx_cut_wide++;
        inside = 1;
        for (int k = 1; k + 1 < np; k++) gx_tri_front(&poly[0], &poly[k], &poly[k + 1]);
        inside = 0;
        return;
    }
    float area = (x[1] - x[0]) * (y[2] - y[0]) - (y[1] - y[0]) * (x[2] - x[0]);
    if ((G.cull == 1 && area < 0) || (G.cull == 2 && area > 0)) return;
    float fx0 = fminf(x[0], fminf(x[1], x[2])), fx1 = fmaxf(x[0], fmaxf(x[1], x[2]));
    float fy0 = fminf(y[0], fminf(y[1], y[2])), fy1 = fmaxf(y[0], fmaxf(y[1], y[2]));
    if (!(fx1 >= (float)G.x0 && fy1 >= (float)G.y0 && fx0 <= (float)G.x1 + 1 && fy0 <= (float)G.y1 + 1)) return;
    if (fx1 - fx0 < 1 || fy1 - fy0 < 1) {                 /* small: between two pixel middles? (a little room for rounding) */
        if (floorf(fx1 - 0.499f) < ceilf(fx0 - 0.501f) || floorf(fy1 - 0.499f) < ceilf(fy0 - 0.501f)) return;
    }
    if (!gx_nw) { gx_raster(a, b, c); return; }
    gx_rec_tri(a, b, c, fy0 < (float)G.y0 ? G.y0 : (int)fy0, fy1 > (float)G.y1 ? G.y1 : (int)fy1);
}
/* How far a point is inside one of the limits (negative: outside). The chip keeps only what lies between
   the nearest and the farthest distance of the projection: -w <= z <= 0. A little room for rounding, as
   games draw flat pictures exactly on the limit. */
static inline float gx_side(const GxVert *v, int plane)
{
    const float w = v->p[3];
    switch (plane) {
    case 0: return w - 1e-5f;                             /* behind the camera */
    case 1: return v->p[2] + w * 1.000001f + 2e-6f;       /* nearer than the nearest distance */
    case 2: return 2e-6f - v->p[2];                       /* beyond the farthest */
    case 3: return GX_GUARD * w + (v->p[0] * G.wd + (G.xo - G.offx) * w);
    case 4: return GX_GUARD * w - (v->p[0] * G.wd + (G.xo - G.offx) * w);
    case 5: return GX_GUARD * w + (v->p[1] * G.ht + (G.yo - G.offy) * w);
    default: return GX_GUARD * w - (v->p[1] * G.ht + (G.yo - G.offy) * w);
    }
}
static int gx_clip(GxVert *poly, int np, int plane)       /* cuts off what is outside; room for one point more is needed */
{
    GxVert in[9];
    float d[9];
    int out = 0, n = 0;
    for (int i = 0; i < np; i++) { d[i] = gx_side(&poly[i], plane); out += !(d[i] >= 0); }
    if (!out) return np;
    if (out == np) return 0;
    memcpy(in, poly, (size_t)np * sizeof *poly);
    for (int i = 0; i < np; i++) {
        int j = i + 1 < np ? i + 1 : 0, pin = d[i] >= 0, qin = d[j] >= 0;
        if (pin && n < 9) { poly[n] = in[i]; poly[n++].kept = 0; }
        if (pin != qin && n < 9) {                        /* always from the inside out: two neighbours get the very same point */
            if (pin) gx_lerp(&poly[n], &in[i], &in[j], d[i] / (d[i] - d[j])); else gx_lerp(&poly[n], &in[j], &in[i], d[j] / (d[j] - d[i]));
            poly[n++].kept = 0;
        }
    }
    return n;
}
static void gx_tri(const GxVert *a, const GxVert *b, const GxVert *c)
{
    if (G.cull == 3) return;
    gx_tris++;
    shape_tris[shape_now]++;
    const int planes = xf_reg[5] & 1 ? 1 : 3;             /* the game can switch the two distance limits off */
    const GxVert *in[3] = {a, b, c};
    int all = 7, any = 0;
    for (int i = 0; i < 3; i++) {
        int m = 0;
        for (int k = 0; k < planes; k++) m |= !(gx_side(in[i], k) >= 0) << k;
        all &= m; any |= m;
    }
    if (!any) { gx_tri_front(a, b, c); return; }
    if (all) return;                                      /* completely outside */
    gx_cut_near++;
    GxVert poly[9] = {*a, *b, *c};
    int np = 3;
    for (int k = 0; k < planes && np >= 3; k++) if (any >> k & 1) np = gx_clip(poly, np, k);
    for (int i = 0; i < np; i++) poly[i].kept = 0;
    for (int k = 1; k + 1 < np; k++) gx_tri_front(&poly[0], &poly[k], &poly[k + 1]);
}

/* Lines and points: the chip draws them as thin rectangles, a set number of pixels wide.
   A line that is more across than up gets its width up and down, otherwise left and right. */
static void gx_quad_px(const GxVert *a, const GxVert *b, float ax, float ay, float bx, float by)
{
    GxVert q[4] = {*a, *a, *b, *b};
    for (int i = 0; i < 4; i++) q[i].kept = 0;
    float wd = G.wd, ht = G.ht;
    if (wd == 0 || ht == 0) return;
    q[0].p[0] += ax * a->p[3] / wd; q[0].p[1] += ay * a->p[3] / ht;
    q[1].p[0] -= ax * a->p[3] / wd; q[1].p[1] -= ay * a->p[3] / ht;
    q[2].p[0] -= bx * b->p[3] / wd; q[2].p[1] -= by * b->p[3] / ht;
    q[3].p[0] += bx * b->p[3] / wd; q[3].p[1] += by * b->p[3] / ht;
    int cull = G.cull;                                            /* lines and points are never culled */
    G.cull = 0;
    gx_tri(&q[0], &q[1], &q[2]); gx_tri(&q[0], &q[2], &q[3]);
    G.cull = cull;
}
static void gx_line(const GxVert *a, const GxVert *b)
{
    gx_lines++;
    const float E = 1e-5f;
    if (!(a->p[3] > E) || !(b->p[3] > E)) return;                 /* reaches behind the camera: left out */
    float half = (float)(bp_reg[0x22] & 0xFF) / 12.0f;           /* width is in sixths of a pixel */
    if (half <= 0) return;
    float dx = (b->p[0] / b->p[3] - a->p[0] / a->p[3]) * G.wd, dy = (b->p[1] / b->p[3] - a->p[1] / a->p[3]) * G.ht;
    if (fabsf(dx) >= fabsf(dy)) gx_quad_px(a, b, 0, half, 0, half);
    else gx_quad_px(a, b, half, 0, half, 0);
}
static void gx_point(const GxVert *a)
{
    gx_lines++;
    if (!(a->p[3] > 1e-5f)) return;
    float h = (float)((bp_reg[0x22] >> 8) & 0xFF) / 12.0f;
    if (h <= 0) return;
    GxVert l = *a, r = *a;
    l.p[0] -= h * a->p[3] / G.wd; r.p[0] += h * a->p[3] / G.wd;
    gx_quad_px(&l, &r, 0, h, 0, h);
}

/* For the report: how the last shown picture was mixed - each different set-up of the
   colour stages, blending and light channels, with how many draws used it. */
typedef struct { uint32_t k[18]; unsigned draws, verts; uint32_t tex[4][2]; } GxMix;   /* tex: size/format and address of maps 0-3 */
#define GX_MIX_MAX 12
static GxMix gx_mix_cur[GX_MIX_MAX], gx_mix_last[GX_MIX_MAX];
static int gx_mix_ncur, gx_mix_nlast;
static int gx_mix_at;                                     /* where the last draw was counted; -1: nowhere */
static void gx_mix_note(unsigned n)
{
    if (!gx_dirty) { if (gx_mix_at >= 0) { gx_mix_cur[gx_mix_at].draws++; gx_mix_cur[gx_mix_at].verts += n; } return; }
    uint32_t k[18];
    memset(k, 0, sizeof k);
    int nst = (int)((bp_reg[0] >> 10) & 15) + 1;
    k[0] = bp_reg[0];
    for (int s = 0; s < 4 && s < nst; s++) { k[1 + 2 * s] = bp_reg[0xC0 + 2 * s]; k[2 + 2 * s] = bp_reg[0xC1 + 2 * s]; }
    k[9] = bp_reg[0x28]; k[10] = bp_reg[0x41]; k[11] = bp_reg[0xF6];
    k[12] = xf_reg[0x0E]; k[13] = xf_reg[0x10]; k[14] = xf_reg[0x0C]; k[15] = xf_reg[0x0A];
    k[16] = bp_reg[0x42]; k[17] = bp_reg[0x43];
    for (int i = 0; i < gx_mix_ncur; i++)
        if (!memcmp(gx_mix_cur[i].k, k, sizeof k)) { gx_mix_cur[i].draws++; gx_mix_cur[i].verts += n; gx_mix_at = i; return; }
    gx_mix_at = -1;
    if (gx_mix_ncur == GX_MIX_MAX) return;
    gx_mix_at = gx_mix_ncur;
    memcpy(gx_mix_cur[gx_mix_ncur].k, k, sizeof k);
    for (int m = 0; m < 4; m++) { gx_mix_cur[gx_mix_ncur].tex[m][0] = bp_reg[0x88 + m]; gx_mix_cur[gx_mix_ncur].tex[m][1] = bp_reg[0x94 + m]; }
    gx_mix_cur[gx_mix_ncur].draws = 1; gx_mix_cur[gx_mix_ncur].verts = n;
    gx_mix_ncur++;
}
static void gx_mix_frame(void)                            /* a picture was shown: keep its list */
{
    memcpy(gx_mix_last, gx_mix_cur, sizeof gx_mix_cur);
    gx_mix_nlast = gx_mix_ncur;
    gx_mix_ncur = 0;
    gx_dirty = 1;
}
/* What is on the screen, for the buttons tried by itself: every picture and letter drawn gives a number
   (which texture, which part of it - not where, not its colour). Numbers that are there in nearly all
   pictures of a short while are the screen's fingerprint; a film or an animation behind it never is. */
#define SCR_N 4096
typedef struct { float x0, y0, x1, y1; } ScrBox;          /* where on the screen: -1...1 from left to right, top to bottom */
static struct { uint32_t h; uint16_t n; unsigned pic; ScrBox at; } scr_tab[SCR_N];
static ScrBox scr_box;                                    /* of the one being looked at */
static int scr_on, scr_used;                              /* being collected right now */
static unsigned scr_pics = 1;
static unsigned long long scr_tris0;
static uint32_t scr_mix(uint32_t h, uint32_t v) { h = ((h << 5 | h >> 27) ^ (v * 0x85EBCA6Bu + 1u)) * 0x9E3779B1u; return h ^ h >> 15; }
static void scr_begin(void) { memset(scr_tab, 0, sizeof scr_tab); scr_used = 0; scr_pics = 1; scr_tris0 = gx_tris; scr_on = 1; }
static void scr_add(uint32_t h)
{
    if (!h) h = 1;
    for (uint32_t i = h * 2654435761u >> 20, k = 0; k < 32; k++, i = (i + 1) & (SCR_N - 1)) {
        if (scr_tab[i].h == h) { if (scr_tab[i].pic != scr_pics) { scr_tab[i].pic = scr_pics; scr_tab[i].n++; scr_tab[i].at = scr_box; } return; }
        if (!scr_tab[i].h) { if (scr_used < SCR_N / 2) { scr_used++; scr_tab[i].h = h; scr_tab[i].n = 1; scr_tab[i].pic = scr_pics; scr_tab[i].at = scr_box; } return; }
    }
}
static uint32_t scr_tex(const GxTex *t)                   /* a texture's number: its size, kind and 16 samples of it */
{
    uint32_t h = scr_mix(scr_mix((uint32_t)t->fmt + 1, (uint32_t)t->w), (uint32_t)t->h), size = (uint32_t)t->bpr * (uint32_t)((t->h + t->bh - 1) / t->bh) * (uint32_t)t->bb;
    if (!t->data) return 0;
    for (uint32_t k = 0; k < 16; k++) {
        const uint8_t *q = t->data + (size_t)((uint64_t)(size > 32 ? size - 32 : 0) * k / 15);
        for (uint32_t i = 0; i < 32 && i < size; i += 4) h = scr_mix(h, gx_be32(q + i));
    }
    return h;
}
static int scr_state;                                    /* with the chip's thread: 0 nobody asked, 1 asked for, 2 collecting, 3 ready to read */
static void scr_picture(void)                             /* the chip's thread: a picture is complete */
{
    static uint64_t t0;
    int st = __atomic_load_n(&scr_state, __ATOMIC_ACQUIRE);
    if (st == 1) { scr_begin(); t0 = tb_now(); __atomic_store_n(&scr_state, 2, __ATOMIC_RELEASE); }
    else if (st == 2) {
        if (!gx_drop) scr_pics++;
        if (scr_pics > 12 && tb_now() - t0 > 60750000u / 3) { scr_on = 0; __atomic_store_n(&scr_state, 3, __ATOMIC_RELEASE); }
    }
}
static void scr_again(void) { if (chip_on) __atomic_store_n(&scr_state, 1, __ATOMIC_RELEASE); else scr_begin(); }
static void scr_stop(void) { if (chip_on) __atomic_store_n(&scr_state, 0, __ATOMIC_RELEASE); else scr_on = 0; }
static int scr_map = -1, scr_coord;                       /* the texture of the draw being looked at */
static uint32_t scr_cur;
static void scr_draw(void)
{
    scr_map = -1;
    for (int s = 0; s < G.nst; s++) if (G.st[s].tex_on) { scr_map = G.st[s].map; scr_coord = G.st[s].coord; break; }
    scr_cur = scr_map >= 0 ? scr_tex(&G.tex[scr_map]) : 0;
}
static void scr_vert(const GxVert *v, int first, int last)   /* a picture's corners, one after another */
{
    static uint32_t h;
    static int front;
    if (!scr_cur) return;
    if (first) { front = 1; scr_box = (ScrBox){9, 9, -9, -9}; }
    if (v->p[3] > 0) {
        float w = gx_shown_w > 0 ? (float)gx_shown_w : 640.f, t = gx_shown_h > 0 ? (float)gx_shown_h : 480.f;
        float x = (v->p[0] / v->p[3] * G.wd + G.xo - G.offx) / w * 2.f - 1.f, y = (v->p[1] / v->p[3] * G.ht + G.yo - G.offy) / t * 2.f - 1.f;
        if (x < scr_box.x0) scr_box.x0 = x; if (x > scr_box.x1) scr_box.x1 = x;
        if (y < scr_box.y0) scr_box.y0 = y; if (y > scr_box.y1) scr_box.y1 = y;
    } else front = 0;
    if (first) h = (scr_mix(scr_mix(scr_cur, (uint32_t)(int)(v->t[scr_coord][0] * 256.f + 0.5f)), (uint32_t)(int)(v->t[scr_coord][1] * 256.f + 0.5f)));
    if (last) { if (!front) scr_box = (ScrBox){9, 9, -9, -9}; scr_add(h); }
}
typedef struct { uint64_t key[2]; uint32_t when; const GxVert *v; } GxSeen;
static GxSeen gx_vc[256];
static unsigned long long gx_vc_hits;
static void gx_draw(uint8_t op, const uint8_t *p, unsigned n)
{
    int f = op & 7, type = (op >> 3) & 7;               /* quads, quads, triangles, strip, fan, lines, line strip, points */
    gx_mix_note(n);
    if ((gx_skip && !gx_nw) || gx_drop) return;
    uint64_t t0 = gx_nw ? 0 : host_us();
    if (gx_dirty) {
        gx_setup();
        if (gx_nw) gx_rec_state();
        gx_dirty = 0;
    }
    const int scr_look = scr_on && scr_used < SCR_N / 2;  /* (full: a big scene, no need to look further) */
    if (scr_look) scr_draw();
    GxFrame *fr = &gx_fr[gx_rec];
    if (!gx_nw) { fr->nv = 0; gx_vc_new++; }              /* drawn at once: nothing to keep */
    gx_plan_make(f);
    const unsigned vs = gx_pl.bytes;
    const GxVert *v, *q[4] = {0};
    for (unsigned i = 0; i < n; i++, p += vs) {
        /* neighbouring strips share many points: the same bytes (with nothing else changed in
           between) give the same point */
        GxSeen *c = NULL;
        if (vs <= 16) {
            uint64_t k[2] = {0, 0};
            memcpy(k, p, vs);
            c = &gx_vc[(k[0] * 0x9E3779B97F4A7C15ull ^ k[1] * 0xC2B2AE3D27D4EB4Full) >> 56];
            if (c->when == gx_vc_new && c->key[0] == k[0] && c->key[1] == k[1]) { v = c->v; gx_vc_hits++; goto have; }
            c->key[0] = k[0]; c->key[1] = k[1]; c->when = gx_vc_new;
        }
        {
            GxVert *w = gx_vnew(fr);
            gx_decode(p, w);
            w->kept = gx_nw ? fr->nv : 0;
            v = w;
            if (c) c->v = w;
        }
    have:
        if (scr_look) { if (type < 2) scr_vert(v, (i & 3) == 0, (i & 3) == 3); else scr_vert(v, i == 0, i == n - 1); }
        switch (type) {
        case 0: case 1: q[i & 3] = v; if ((i & 3) == 3) { gx_tri(q[0], q[1], q[2]); gx_tri(q[0], q[2], q[3]); } break;
        case 2: q[i % 3] = v; if (i % 3 == 2) gx_tri(q[0], q[1], q[2]); break;
        case 3:                                           /* every second one runs the other way round */
            if (i >= 2) { if (i & 1) gx_tri(q[1], q[0], v); else gx_tri(q[0], q[1], v); q[0] = q[1]; q[1] = v; } else q[i] = v;
            break;
        case 4: if (i >= 2) gx_tri(q[0], q[1], v); if (i == 0) q[0] = v; else q[1] = v; break;
        case 5: if (i & 1) gx_line(q[0], v); else q[0] = v; break;
        case 6: if (i) gx_line(q[0], v); q[0] = v; break;
        default: gx_point(v); break;
        }
    }
    if (gx_nw) return;                                    /* the helper threads draw it later */
    gx_pixels += gx_px_local;
    gx_px_local = 0;
    uint64_t spent = host_us() - t0;
    gx_render_us += spent;
    gx_frame_us += spent;
}

/* The game copies the picture: to the screen (shown in the window), or into a texture. */
static void gx_copy(uint32_t val)
{
    if ((val >> 14) & 1) { gx_mix_frame(); if (chip_on) scr_picture(); else if (scr_on && !gx_drop) scr_pics++; }
    int *const ph = chip_on ? &chip_phase : &g_phase;
    uint32_t r0 = bp_reg[0x49], r1 = bp_reg[0x4A];
    int x0 = (int)(r0 & 0x3FF), y0 = (int)((r0 >> 10) & 0x3FF), w = (int)(r1 & 0x3FF) + 1, h = (int)((r1 >> 10) & 0x3FF) + 1;
    if (x0 >= EFB_W) x0 = EFB_W - 1;
    if (y0 >= EFB_H) y0 = EFB_H - 1;
    if (x0 + w > EFB_W) w = EFB_W - x0;
    if (y0 + h > EFB_H) h = EFB_H - y0;
    if (((val >> 14) & 1) && gx_nw) {                     /* hand the picture to the drawing threads */
        int was = *ph; *ph = 3;
        uint64_t w0 = tb_now();
        if (chip_on) __atomic_store_n(&chip_frame, 1, __ATOMIC_RELEASE);   /* the window belongs to the game's thread */
        else if (gx_show) { gx_window_open(); gx_pump(); }
        gx_dispatch(x0, y0, w, h);
        if (!chip_on) hic_note(3, tb_now() - w0);
        *ph = was;
        if (gx_presents && gx_presents % 600 == 1) gx_save_screen();
    } else if (((val >> 14) & 1) && gx_skip) {            /* not drawn: keep showing the last picture */
        gx_skipped++;
        if (gx_show && gx_hwnd) gx_pump();
    } else if ((val >> 14) & 1) {
        for (int y = 0; y < h; y++) memcpy(&gx_shown[(size_t)y * (size_t)w], &efb_c[(size_t)(y0 + y) * EFB_W + (size_t)x0], (size_t)w * 4);
        gx_shown_w = w; gx_shown_h = h;
        gx_make_sig();
        gx_presents++;
        if (gx_show) gx_window_show();
        if (gx_presents % 600 == 1) gx_save_screen();
    } else {                                              /* into a texture in memory */
        GxCopy k = {x0, y0, w, h, val, (bp_reg[0x4B] & 0xFFFFFFu) << 5, (bp_reg[0x4D] & 0x3FFu) << 5, bp_reg[0x43] & 7, {0, 64, 0}};
        uint32_t f0 = bp_reg[0x53], f1 = bp_reg[0x54];
        if (f0 || f1) {                                   /* copy filter set by the game (never set: no change) */
            k.filt[0] = (int)(f0 & 63) + (int)((f0 >> 6) & 63);
            k.filt[1] = (int)((f0 >> 12) & 63) + (int)((f0 >> 18) & 63) + (int)(f1 & 63);
            k.filt[2] = (int)((f1 >> 6) & 63) + (int)((f1 >> 12) & 63);
        }
        gx_tex_copies++;
        gx_copy_mark(&k);
        if (gx_nw) gx_rec_copy(&k); else if (!gx_skip) gx_do_copy(&k, NULL);
    }
    if (((val >> 14) & 1) && !gx_nw) {                   /* keep drawing to at most about a third of the time */
        uint64_t now = host_us();
        if (!gx_skip && gx_frame_us > 4000) gx_next_draw = now + gx_frame_us * 2;
        gx_skip = now < gx_next_draw;
        gx_frame_us = 0;
    }
    if ((val >> 11) & 1) {                                /* clear after copying */
        uint32_t ar = bp_reg[0x4F], gb = bp_reg[0x50];
        uint32_t c = (ar & 0xFF00u) << 16 | (ar & 0xFFu) << 16 | (gb & 0xFF00u) | (gb & 0xFFu), z = bp_reg[0x51] & 0xFFFFFFu;
        uint32_t cm = bp_reg[0x41], keep = (cm & 8 ? 0 : 0xFFFFFFu) | (cm & 16 ? 0 : 0xFF000000u);
        GxClear k = {x0, y0, w, h, (int)(bp_reg[0x40] >> 4) & 1, c, keep, z};
        if (gx_nw) gx_rec_clear(&k); else gx_do_clear(&k);
    }
}

/* What the picture looks like, in numbers, for the report. */
static void gx_picture_stats(double *lit, unsigned *colours)
{
    static uint8_t seen[4096 / 8];
    memset(seen, 0, sizeof seen);
    unsigned long long n = 0, on = 0;
    unsigned c = 0;
    for (int i = 0; i < gx_shown_w * gx_shown_h; i++) {
        uint32_t p = gx_shown[i] & 0xFFFFFFu, key12 = (p >> 12 & 0xF00) | (p >> 8 & 0xF0) | (p >> 4 & 0xF);
        n++;
        if (((p >> 16) & 255) + ((p >> 8) & 255) + (p & 255) > 24) on++;
        if (!(seen[key12 >> 3] & (1 << (key12 & 7)))) { seen[key12 >> 3] |= (uint8_t)(1 << (key12 & 7)); c++; }
    }
    *lit = n ? 100.0 * (double)on / (double)n : 0;
    *colours = c;
}

static void gx_bp(uint32_t v)                 /* a write to the "BP" registers (pixel side) */
{
    uint32_t reg = v >> 24, val = v & 0xFFFFFFu;
    if (reg == 0xFE) { bp_mask = val; return; }           /* the next write changes only these bits */
    uint32_t full = (bp_reg[reg] & ~bp_mask & 0xFFFFFFu) | (val & bp_mask);
    bp_mask = 0xFFFFFFu;
    /* colour registers (E0-E7) have two halves behind one number; copies, colour tables and
       "textures changed" (52, 65, 66) matter even with the same value */
    if (bp_reg[reg] != full || (reg >= 0xE0 && reg <= 0xE7) || reg == 0x52 || (reg >= 0x64 && reg <= 0x66)) gx_dirty = 1;
    bp_reg[reg] = full;
    if (reg == 0x66) gx_tc_epoch++;
    if (reg >= 0xE0 && reg <= 0xE7) {                     /* texture-stage colour registers */
        int i = (int)(reg - 0xE0) / 2, konst = (int)(full >> 23) & 1;
        int lo = (int)(full & 0x7FF), hi = (int)((full >> 12) & 0x7FF);
        if (konst) { lo &= 255; hi &= 255; } else { lo = (lo ^ 0x400) - 0x400; hi = (hi ^ 0x400) - 0x400; }
        int (*d)[4] = konst ? tev_k : tev_reg;
        if (!(reg & 1)) { d[i][0] = lo; d[i][3] = hi; } else { d[i][2] = lo; d[i][1] = hi; }
    }
    if (reg == 0x65) {                                    /* colour table into texture memory */
        uint32_t dst = (full & 0x3FF) << 9, n = ((full >> 10) & 0x7FF) * 32;
        const uint8_t *src = gx_phys((bp_reg[0x64] & 0xFFFFFFu) << 5, n);
        if (src && dst + n <= sizeof tmem) { memcpy(tmem + dst, src, n); if (gx_nw) gx_rec_tlut(dst, src, n); }
    }
    if (reg == 0x52) gx_copy(full);
    if (reg == 0x45 && (val & 0xFF) == 2) { __atomic_fetch_or(&pe_ctrl, 8, __ATOMIC_SEQ_CST); gx_done++; chip_signal(); }       /* draw done */
    else if (reg == 0x47) pe_token = (uint16_t)val;                                       /* token */
    else if (reg == 0x48) { pe_token = (uint16_t)val; __atomic_fetch_or(&pe_ctrl, 4, __ATOMIC_SEQ_CST); gx_tokens++; chip_signal(); }
    else if (reg == 0x52 && ((val >> 14) & 1)) gx_frames++;                               /* copy to the screen buffer */
}

static void gx_dlist(uint32_t addr, uint32_t size);

/* Length of the command at p (0 = not all of it has arrived yet). */
static size_t gx_cmd(const uint8_t *p, size_t n, int in_dl)
{
    uint8_t op = p[0];
    if (op == 0x00) return 1;
    if ((op & 0xC0) != 0x80) gx_vc_new++;                         /* no draw: the same bytes may mean another point from here on */
    if (op == 0x44 || op == 0x48) return 1;
    if (op == 0x08) { if (n < 6) return 0; cp_reg[p[1]] = gx_be32(p + 2); gx_pl.ok = 0; return 6; }
    if (op == 0x10) {
        if (n < 5) return 0;
        size_t sz = 5 + 4 * (((gx_be32(p + 1) >> 16) & 0xFFFFu) + 1);
        if (n < sz) return 0;
        xf_load(p);
        return sz;
    }
    if ((op & 0xE7) == 0x20) {                                    /* indexed matrix loads */
        if (n < 5) return 0;
        xf_load_indexed(p);
        return 5;
    }
    if (op == 0x40) {                                             /* call a display list in memory */
        if (n < 9) return 0;
        if (!in_dl) gx_dlist(gx_be32(p + 1), gx_be32(p + 5));
        return 9;
    }
    if (op == 0x61) { if (n < 5) return 0; gx_bp(gx_be32(p + 1)); return 5; }
    if ((op & 0xC0) == 0x80) {                                    /* draw: triangles, quads, lines, ... */
        if (n < 3) return 0;
        size_t sz = 3 + ((size_t)p[1] << 8 | p[2]) * (size_t)gx_vertex_size(op & 7);
        if (n < sz) return 0;
        gx_draws++;
        gx_draw(op, p + 3, (unsigned)((size_t)p[1] << 8 | p[2]));
        return sz;
    }
    gx_unknown++;
    return 1;
}

static void gx_dlist(uint32_t addr, uint32_t size)
{
    uint32_t a = addr | 0x80000000u, ph = a & 0x3FFFFFFFu;
    int ok = (ph < MEM1_SIZE && size <= MEM1_SIZE - ph) ||
             (ph >= 0x10000000u && ph < 0x10000000u + MEM2_SIZE && size <= 0x10000000u + MEM2_SIZE - ph);
    if (!ok) { gx_unknown++; return; }
    const uint8_t *p = mem_ptr(a);
    size_t pos = 0, c;
    while (pos < size && (c = gx_cmd(p + pos, size - pos, 1)) != 0) pos += c;
    gx_dlists++;
}

/* The graphics chip reads these bytes and acts on them. */
static void gx_feed(const uint8_t *b, size_t k)
{
    int *const ph = chip_on ? &chip_phase : &g_phase, was = *ph;
    *ph = 1;
    gx_vc_new++;                                          /* the game ran in between: its points may have moved */
    if (gx_len + k > gx_cap) {
        if (gx_cap >= (64u << 20)) { gx_lost += gx_len; gx_len = 0; }   /* lost track: start over */
        else { gx_cap = gx_cap ? gx_cap * 2 : (1u << 20); gx_buf = (uint8_t *)realloc(gx_buf, gx_cap); }
    }
    memcpy(gx_buf + gx_len, b, k);
    gx_len += k;
    size_t pos = 0, c;
    while (pos < gx_len && (c = gx_cmd(gx_buf + pos, gx_len - pos, 0)) != 0) pos += c;
    if (pos) { memmove(gx_buf, gx_buf + pos, gx_len - pos); gx_len -= pos; }
    *ph = was;
}

/* ------------------------------------------------------------ graphics FIFO
   The game's commands go through a 32-byte "write-gather pipe" into a ring
   buffer in memory (the FIFO; PI registers CC00300C/10/14 say where). The
   graphics chip (CP registers CC000020-3E) reads that ring behind the CPU.
   Games watch how far it has read: a "breakpoint" interrupt says it reached
   a point, watermark interrupts say the ring is nearly full or nearly empty. */
static uint32_t pi_fifo_base, pi_fifo_end, pi_fifo_wptr;
static uint8_t wgp[32 + 8];                              /* (+8: a write may reach past the 32) */
static unsigned wgp_n;
static uint16_t cp_ctrl;
static uint32_t cp_base, cp_end, cp_himark, cp_lomark, cp_dist, cp_wptr, cp_rptr, cp_bp;
static int cp_bp_hit;
static uint32_t cp_bp_log[8];
static unsigned cp_bp_log_n;
static unsigned long long cp_blocks, cp_bp_hits;

static int gx_mem_ok(uint32_t ph)
{
    return ph + 32 <= MEM1_SIZE || (ph >= 0x10000000u && ph + 32 <= 0x10000000u + MEM2_SIZE);
}

static int cp_irq(void)
{
    if (!(cp_ctrl & 1)) return 0;                        /* the chip isn't reading */
    return (cp_bp_hit && (cp_ctrl & 0x20))               /* reached the breakpoint */
        || ((cp_ctrl & 4) && cp_dist > cp_himark)        /* ring nearly full */
        || ((cp_ctrl & 8) && cp_dist < cp_lomark);       /* ring nearly empty */
}

static uint16_t cp_status(void)
{
    int idle = !(cp_ctrl & 1) || cp_dist < 32 || ((cp_ctrl & 2) && cp_rptr == cp_bp);
    return (uint16_t)((cp_dist > cp_himark ? 1 : 0) | (cp_dist <= cp_lomark ? 2 : 0) | (idle ? 0xC : 0)
                      | (cp_bp_hit ? 0x10 : 0));
}

__declspec(dllimport) int __stdcall SetEvent(void *h);
__declspec(dllimport) int __stdcall SwitchToThread(void);
static int cp_ready(void)                                 /* is there something the chip may read? */
{
    uint16_t c = __atomic_load_n(&cp_ctrl, __ATOMIC_RELAXED);
    return (c & 1) && __atomic_load_n(&cp_dist, __ATOMIC_ACQUIRE) >= 32 && !((c & 2) && cp_rptr == __atomic_load_n(&cp_bp, __ATOMIC_RELAXED));
}
/* (the bell is rung once for each sleep: waking takes a while, and every ring costs the game's thread time) */
static void chip_wake(void) { if (__atomic_load_n(&chip_asleep, __ATOMIC_SEQ_CST) && __atomic_exchange_n(&chip_asleep, 0, __ATOMIC_SEQ_CST)) SetEvent(chip_bell); }
static void chip_quiet(void)                              /* the chip finishes its piece and waits (until chip_free) */
{
    if (!chip_on) return;
    __atomic_fetch_add(&chip_hold, 1, __ATOMIC_SEQ_CST);
    for (int i = 0; __atomic_load_n(&chip_busy, __ATOMIC_SEQ_CST); i++) if (i > 200) SwitchToThread(); else __builtin_ia32_pause();
}
static void chip_free(void)
{
    if (!chip_on) return;
    __atomic_fetch_sub(&chip_hold, 1, __ATOMIC_SEQ_CST);
    chip_wake();
}
static int chip_step(void)                                /* the chip's thread: one piece from the ring; 0: nothing to do */
{
    uint32_t at = cp_rptr, n = 0;
    int irq = cp_irq();
    if (cp_ready()) {
        n = __atomic_load_n(&cp_dist, __ATOMIC_ACQUIRE) & ~31u;
        if (n > 512) n = 512;
        if ((cp_ctrl & 2) && cp_bp > at && n > cp_bp - at) n = cp_bp - at;      /* never past the breakpoint */
        if (at <= cp_end && n > cp_end + 32 - at) n = cp_end + 32 - at;         /* nor past the ring's end */
        if (!gx_mem_ok(at) || !gx_mem_ok(at + n - 32) || (at < 0x10000000u) != (at + n - 32 < 0x10000000u)) n = 32;
        if (gx_mem_ok(at)) gx_feed(mem_ptr(at | 0x80000000u), n);
        at += n;
        if (at - 32 == cp_end) at = cp_base;
        __atomic_store_n(&cp_rptr, at, __ATOMIC_RELEASE);
        __atomic_fetch_sub(&cp_dist, n, __ATOMIC_SEQ_CST);
        cp_blocks += n / 32;
    }
    if ((cp_ctrl & 2) && at == cp_bp && !cp_bp_hit) { __atomic_store_n(&cp_bp_hit, 1, __ATOMIC_RELEASE); cp_bp_hits++; }
    if (cp_irq() != irq) chip_signal();
    return n != 0;
}
__declspec(dllimport) unsigned long __stdcall WaitForSingleObject(void *h, unsigned long ms);
__declspec(dllimport) int __stdcall SetThreadPriority(void *t, int p);
__declspec(dllimport) void *__stdcall GetCurrentThread(void);
static unsigned long __stdcall chip_thread(void *arg)
{
    thr_name = "the graphics chip";
    (void)arg;
    SetThreadPriority(GetCurrentThread(), 1);             /* before the drawing helpers: they wait for its work */
    for (;;) {
        __atomic_store_n(&chip_busy, 1, __ATOMIC_SEQ_CST);
        if (__atomic_load_n(&chip_hold, __ATOMIC_SEQ_CST)) {
            __atomic_store_n(&chip_busy, 0, __ATOMIC_SEQ_CST);
            for (int i = 0; __atomic_load_n(&chip_hold, __ATOMIC_SEQ_CST); i++) if (i > 200) SwitchToThread(); else __builtin_ia32_pause();
            continue;
        }
        int did = chip_step();
        __atomic_store_n(&chip_busy, 0, __ATOMIC_SEQ_CST);
        if (did) continue;
        for (int i = 0; i < 2000 && !cp_ready() && !chip_hold; i++) __builtin_ia32_pause();   /* more often comes soon */
        if (cp_ready() || chip_hold) continue;
        __atomic_store_n(&chip_asleep, 1, __ATOMIC_SEQ_CST);
        if (!cp_ready() && !__atomic_load_n(&chip_hold, __ATOMIC_SEQ_CST)) WaitForSingleObject(chip_bell, 4);
        __atomic_store_n(&chip_asleep, 0, __ATOMIC_SEQ_CST);
    }
    return 0;
}
__declspec(dllimport) void *__stdcall CreateThread(void *sa, size_t stack, unsigned long (__stdcall *fn)(void *), void *arg, unsigned long flags, unsigned long *id);
__declspec(dllimport) void *__stdcall CreateEventA(void *sa, int manual, int initial, const char *name);
static void chip_init(void)
{
    if (!gx_nw || !(chip_bell = CreateEventA(NULL, 0, 0, NULL))) return;   /* only together with the drawing helpers */
    chip_on = 1;
    if (!CreateThread(NULL, 0, chip_thread, NULL, 0, NULL)) chip_on = 0;
}

/* The graphics chip reads what is waiting, 32 bytes at a time (without a thread of its own). */
static void cp_run(void)
{
    if (chip_on) {                                        /* (the chip is held just now) */
        if (!(cp_ctrl & 2)) cp_bp_hit = 0;
        irq_update();
        return;
    }
    for (int guard = 0; (cp_ctrl & 1) && cp_dist >= 32 && guard < (1 << 21); guard++) {
        if ((cp_ctrl & 2) && cp_rptr == cp_bp) break;    /* stops at the breakpoint */
        if (gx_mem_ok(cp_rptr)) {
            uint8_t b[32];
            for (int i = 0; i < 32; i++) b[i] = MEM_READ8((cp_rptr | 0x80000000u) + (uint32_t)i);
            gx_feed(b, 32);
        }
        cp_rptr = cp_rptr == cp_end ? cp_base : cp_rptr + 32;
        cp_dist -= 32;
        cp_blocks++;
    }
    if (cp_ctrl & 2) { if (cp_rptr == cp_bp && !cp_bp_hit) { cp_bp_hit = 1; cp_bp_hits++; } }
    else cp_bp_hit = 0;
    irq_update();
}

static HwReg *pipe_reg;                                   /* (for the hardware list) */
static void pipe_block(void)                              /* 32 bytes are full: the pipe writes them to the ring */
{
    uint32_t w = pi_fifo_wptr & 0x1FFFFFE0u;
    if (gx_mem_ok(w)) memcpy(mem_ptr(w | 0x80000000u), wgp, 32);
    wgp_n -= 32;
    memcpy(wgp, wgp + 32, 8);
    /* Back to the start only exactly AT the end, like the chip. Games also point the pipe at a
       list of commands anywhere in memory (ring set to 0 - 64 MB, position often in the second
       memory, far above that "end"): it must simply go on there. */
    int at_end = w == pi_fifo_end;
    uint32_t wrap = (pi_fifo_wptr & 0x20000000u) | (at_end ? 0x20000000u : 0);   /* stays set until rewritten */
    pi_fifo_wptr = (at_end ? pi_fifo_base : w + 32) | wrap;
    if (!(cp_ctrl & 0x10)) return;
    cp_wptr = cp_wptr == cp_end ? cp_base : cp_wptr + 32; /* linked: the chip sees it straight away */
    if (!chip_on) { cp_dist += 32; cp_run(); return; }
    uint32_t d = __atomic_add_fetch(&cp_dist, 32, __ATOMIC_SEQ_CST);
    chip_wake();
    if ((d & 0xFFF) == 0 && cp_irq() && !(g_irq_pending & 1)) irq_update();   /* nearly full: the game wants to know */
    if (d + 4096 > cp_end + 32 - cp_base)                 /* no room left at all: wait, or old commands get lost */
        for (int i = 0; cp_ready() && __atomic_load_n(&cp_dist, __ATOMIC_ACQUIRE) + 8192 > cp_end + 32 - cp_base; i++) if (i > 200) SwitchToThread(); else __builtin_ia32_pause();
}
/* A game sends hundreds of thousands of numbers a picture through this address: the shortest way there is. */
static inline void pipe_put(uint32_t v, int bits)
{
    uint32_t b = bits == 32 ? __builtin_bswap32(v) : bits == 16 ? __builtin_bswap16((uint16_t)v) : v & 0xFF;
    memcpy(wgp + wgp_n, &b, 4);
    wgp_n += (unsigned)bits / 8;
    gx_fifo_bytes += (unsigned)bits / 8;
    if (!pipe_reg) pipe_reg = hw_reg(0xCC008000u);
    pipe_reg->writes++;
    if (wgp_n >= 32) pipe_block();
}
static void gx_push(uint32_t v, int bits)
{
    if (pi_fifo_end > pi_fifo_base) { pipe_put(v, bits); return; }
    uint8_t b[4];                                         /* no ring set up: read at once */
    size_t k = (size_t)bits / 8;
    for (size_t i = 0; i < k; i++) b[i] = (uint8_t)(v >> (8 * (k - 1 - i)));
    if (!pipe_reg) pipe_reg = hw_reg(0xCC008000u);
    pipe_reg->writes++;
    gx_fifo_bytes += k;
    chip_quiet(); gx_feed(b, k); chip_free();
}

static uint32_t *cp_var(uint32_t off)
{
    switch (off & 0x3C) {
    case 0x20: return &cp_base;   case 0x24: return &cp_end;
    case 0x28: return &cp_himark; case 0x2C: return &cp_lomark;
    case 0x30: return &cp_dist;   case 0x34: return &cp_wptr;
    case 0x38: return &cp_rptr;   case 0x3C: return &cp_bp;
    }
    return NULL;
}

static int is_cp(uint32_t a) { return (a & 0xFFFFFFC0u) == 0xCC000000u; }

static uint32_t cp_read16(uint32_t off)
{
    if (off == 0) return cp_status();
    if (off == 2) return cp_ctrl;
    uint32_t *v = off >= 0x20 ? cp_var(off) : NULL;
    if (!v) return 0;
    /* the two halves are read one after the other while the chip reads on: the second half belongs to the first */
    static uint32_t last_off = ~0u, last;
    if (last_off == (off ^ 2)) { last_off = ~0u; return (off & 2) ? last >> 16 : last & 0xFFFFu; }
    last_off = off; last = __atomic_load_n(v, __ATOMIC_ACQUIRE);
    return (off & 2) ? last >> 16 : last & 0xFFFFu;
}

/* Games empty the ring by setting its count to 0 and the reading place to the writing place (after the start,
   and to give up a picture). The real chip has read the few commands before that long ago; this one runs on a
   thread that may not have woken up yet. Then the game's basic settings were lost: a black picture for the
   whole run, in about one start of four. So first it reads what it was allowed to read. */
static uint32_t cp_live, cp_live_base, cp_live_end;      /* the settings when reading was last switched on (0: nothing owed) */
static unsigned cp_owed_n;
static unsigned long long cp_owed_bytes;
static void cp_finish(void)                               /* (the chip is held) */
{
    const uint32_t c = cp_live;
    cp_live = 0;
    if (!(c & 1) || cp_dist < 32) return;
    uint32_t at = cp_rptr, left = cp_dist & ~31u;
    cp_owed_n++;
    while (left && !((c & 2) && at == cp_bp) && gx_mem_ok(at)) {
        gx_feed(mem_ptr(at | 0x80000000u), 32);
        at = at == cp_live_end ? cp_live_base : at + 32;
        left -= 32; cp_owed_bytes += 32; cp_blocks++;
    }
    cp_rptr = at; cp_dist = left;
    if (!left) gx_len = 0;                                /* half a command at the end: the rest never comes */
}

static void cp_write16(uint32_t off, uint32_t val)
{
    val &= 0xFFFFu;
    if (off == 2) {
        chip_quiet();
        cp_ctrl = (uint16_t)val;
        if (val & 1) { cp_live = val; cp_live_base = cp_base; cp_live_end = cp_end; }
        cp_run();
        chip_free();
        return;
    }
    if (off == 0x30 && !(val & 0xFFE0u) && chip_on && !(cp_ctrl & 1)) { chip_quiet(); cp_finish(); chip_free(); }
    uint32_t *v = off >= 0x20 ? cp_var(off) : NULL;
    if (!v) return;
    chip_quiet();
    int mark = (off & 0x38) == 0x28;                     /* watermarks aren't 32-byte aligned */
    if (off & 2) *v = (*v & 0xFFFFu) | ((val & 0x1FFFu) << 16);
    else *v = (*v & 0xFFFF0000u) | (mark ? val : val & 0xFFE0u);
    if (off == 0x3E || off == 0x3C) {                    /* remember where breakpoints were put */
        if (!cp_bp_log_n || cp_bp_log[(cp_bp_log_n - 1) & 7] != cp_bp) cp_bp_log[cp_bp_log_n++ & 7] = cp_bp;
    }
    cp_run();
    chip_free();
}

static uint32_t cp_read(uint32_t addr, int bits)
{
    uint32_t off = addr & 0x3E;
    return bits == 32 ? cp_read16(off) << 16 | cp_read16(off + 2) : cp_read16(off);
}

static void cp_write(uint32_t addr, uint32_t v, int bits)
{
    uint32_t off = addr & 0x3E;
    if (bits == 32) { cp_write16(off, v >> 16); cp_write16(off + 2, v); }
    else cp_write16(off, v);
}

static int is_pe(uint32_t a) { return (a & 0xFFFFFF00u) == 0xCC001000u; }

/* ------------------------------------------------------------ audio output
   AI at CD006C00: control (bit 0 play, bit 1 48 kHz, bit 2 interrupt on,
   bit 3 interrupt happened, bit 5 reset counter), volume, sample counter,
   and the count at which to interrupt. The counter runs in real time. */
static uint32_t ai_cr, ai_vr, ai_count, ai_it;
static uint64_t ai_tb;
static int is_ai(uint32_t a) { return (a & 0xFEFFFFF0u) == 0xCC006C00u; }

static void ai_update(void)
{
    if (!(ai_cr & 1)) return;
    uint64_t rate = (ai_cr & 2) ? 48000u : 32000u, now = tb_now();
    uint64_t n = (now - ai_tb) * rate / 60750000u;
    if (!n) return;
    uint32_t old = ai_count;
    ai_count += (uint32_t)n;
    ai_tb += n * 60750000u / rate;
    if (ai_it - old <= ai_count - old) ai_cr |= 8;      /* passed the interrupt point */
}

static uint32_t ai_read(uint32_t a)
{
    ai_update();
    switch (a & 0xC) { case 0: return ai_cr; case 4: return ai_vr; case 8: return ai_count; }
    return ai_it;
}

static void ai_write(uint32_t a, uint32_t v)
{
    ai_update();
    switch (a & 0xC) {
    case 0: {
        uint32_t flag = (ai_cr & 8) && !(v & 8) ? 8u : 0u;   /* write 1 to clear "happened" */
        if (!(ai_cr & 1) && (v & 1)) ai_tb = tb_now();       /* starts playing */
        if (v & 0x20) ai_count = 0;                          /* reset the counter */
        ai_cr = (v & ~0x28u) | flag;
        break;
    }
    case 4: ai_vr = v; break;
    case 8: ai_count = v; break;
    default: ai_it = v; break;
    }
    irq_update();
}
static uint32_t ipc_ppcmsg, ipc_armmsg, ipc_flags, ipc_mask;
static int ipc_x1, ipc_y1, ipc_y2, ipc_iy1, ipc_iy2;
static uint32_t ipc_req[64], ipc_rep[64];
static unsigned ipc_req_n, ipc_rep_n;
/* A real Wii's IOS takes a moment to answer. Answering at once lets a thread that keeps
   asking (e.g. "is the disc lid closed?") run without pause and starve the other threads. */
#define IPC_LATENCY (60750000u / 10000u)                  /* 0.1 ms */
static uint64_t ipc_rep_at[64];
static unsigned long long ipc_answers;
#define IPC_IRQ 0x40000000u

static uint32_t pi_cause(void)
{
    return ((ipc_flags & ipc_mask & IPC_IRQ) ? 0x4000u : 0) | (vi_irq() ? 0x100u : 0)
         | (((pe_ctrl & 1) && (pe_ctrl & 4)) ? 0x200u : 0)      /* graphics: token */
         | (((pe_ctrl & 2) && (pe_ctrl & 8)) ? 0x400u : 0)      /* graphics: finished */
         | ((ai_cr & 0xC) == 0xC ? 0x20u : 0)                   /* audio: counter reached its mark */
         | (cp_irq() ? 0x800u : 0)                              /* graphics FIFO: breakpoint, nearly full/empty */
         | (((dsp16[DSP_CSR] & 0x180) == 0x180 || (dsp16[DSP_CSR] & 0x60) == 0x60
             || (dsp16[DSP_CSR] & 0x18) == 0x18) ? 0x40u : 0); /* DSP: message, memory copy, audio DMA */
}
static void irq_update(void) { g_irq_pending = ((pi_cause() & pi_mask) != 0) | (dec_pending ? 2 : 0); }   /* 1 hardware, 2 timer */

static char ios_dev[32][64];
#define IOS_KINDS 240
static struct { char what[100]; unsigned count; } ios_log[IOS_KINDS];
static unsigned ios_log_n;

static uint64_t map_new_at;                               /* when a screen was last seen for the first time */
static int map_active;                                   /* the buttons tried by itself go by the map of the screens */
static int idle_watch;                       /* 1 once the game has run no new code for 5 s */
static unsigned long long idle_frames;
static struct { uint32_t fn; unsigned long long n; } idle_fn[256];
static unsigned long long idle_hw_r[HW_SLOTS], idle_hw_w[HW_SLOTS], idle_ios[IOS_KINDS];

static void ios_note(const char *fmt, ...)
{
    char b[100];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    for (unsigned i = 0; i < ios_log_n; i++)
        if (!strcmp(ios_log[i].what, b)) { ios_log[i].count++; return; }
    if (ios_log_n < IOS_KINDS) { snprintf(ios_log[ios_log_n].what, 100, "%s", b); ios_log[ios_log_n++].count = 1; }
    out("  IOS: %s\n", b);
}

/* ------------------------------------------------------------ disc
   Disc reads come from the extracted DATA folder. fst.bin says where each
   file sits on the disc, so any disc position maps to a file in DATA/files. */

static uint8_t *read_file(const char *path, size_t *size);
typedef struct { uint64_t off; uint32_t size; char *path; } DiscPiece;
static DiscPiece *disc;
static int disc_n, disc_cap;
static char disc_dir[1024];
static unsigned long long disc_bytes, disc_reads;
static unsigned disc_misses;

static void disc_add(uint64_t off, uint32_t size, const char *path)
{
    if (disc_n == disc_cap) {
        disc_cap = disc_cap ? disc_cap * 2 : 256;
        disc = (DiscPiece *)realloc(disc, (size_t)disc_cap * sizeof *disc);
    }
    disc[disc_n].off = off;
    disc[disc_n].size = size;
    disc[disc_n].path = (char *)malloc(strlen(path) + 1);
    strcpy(disc[disc_n].path, path);
    disc_n++;
}

static long file_size(const char *path)
{
    FILE *f = fopen(path, "rb");
    if (!f) return -1;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fclose(f);
    return n;
}

static int disc_cmp(const void *a, const void *b)
{
    uint64_t x = ((const DiscPiece *)a)->off, y = ((const DiscPiece *)b)->off;
    return x < y ? -1 : x > y;
}

static uint32_t disc_be32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

__declspec(dllimport) int __stdcall MoveFileExA(const char *from, const char *to, unsigned long how);
/* ---- What is on the disc but never used? (native_unused.txt) ----
   Adds up over all runs which files the game has read (native_seen.bin remembers it) and looks for telling
   names in the file list and in the game's program. Only names, sizes and "read or not" are written down. */
static uint8_t *un_file;                                  /* per file: read at least once, in any run */
static uint8_t un_ever[(1u << 18) / 8];                   /* 32 KB blocks of the disc read in any run */
static uint32_t un_key;                                   /* which disc this belongs to */
static int un_new;                                        /* something to save */
static const char *const un_words[] = {
    "debug", "unused", "cheat", "dummy", "placeholder", "prototype", "hidden", "secret", "obsolete", "deleted", "removed", "disabled", "leveledit", "devmenu", "e3demo",
    "test", "temp", "dev", "demo", "old", "cut", "beta", "todo", "tmp", "bak", "wip",
    "yoda", "maul", "sidious", "palpatine", "luminara", "barriss", "offee", "aayla", "secura", "shaak", "vader", "durge", "magnaguard", "cody", "rex", "jango", "boba", "fett", "cad", "bane",
    "aurra", "savage", "opress", "quinlan", "mundi", "adi", "gallia", "fisto", "plo", "padme", "amidala", "jabba", "ziro", "rotta", "grievous", "qui-gon", "quigon", "clone"};
static int un_low(int c) { return c >= 'A' && c <= 'Z' ? c + 32 : c; }
static int un_alpha(int c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z'); }
static int un_has(const char *s, const char *k)           /* is the word k in this name? */
{
    size_t n = strlen(k);
    for (const char *p = s; *p; p++) {
        size_t i = 0;
        while (i < n && p[i] && un_low((uint8_t)p[i]) == k[i]) i++;
        if (i < n) continue;
        if (n >= 5) return 1;
        /* a short word must stand by itself: Test_01, aTestLevel, LEVEL_TEST, but not "contest" or "template" */
        int l = p > s ? (uint8_t)p[-1] : 0, r = (uint8_t)p[n], f = (uint8_t)p[0], e = (uint8_t)p[n - 1];
        int lok = !un_alpha(l) || (l >= 'a' && f < 'a'), rok = !un_alpha(r) || (e >= 'a' && r < 'a');
        if (e < 'a' && r >= 'a') rok = 0;
        if (lok && rok) return 1;
    }
    return 0;
}
static const char *un_telling(const char *s)              /* the first telling word in a name, or NULL */
{
    for (unsigned w = 0; w < sizeof un_words / sizeof un_words[0]; w++) if (un_has(s, un_words[w])) return un_words[w];
    return NULL;
}
static void un_path(char *p, size_t n, const char *name) { snprintf(p, n, "%s/%s", disc_dir, name); }
static int un_is_file(int i) { return strstr(disc[i].path, "/files/") != NULL; }
static void un_load(void)
{
    char p[1400];
    uint32_t h = 2166136261u, hd[4];
    for (int i = 0; i < disc_n; i++) {
        uint32_t v[3] = {(uint32_t)(disc[i].off >> 2), disc[i].size, (uint32_t)i};
        for (int k = 0; k < 12; k++) h = (h ^ ((uint8_t *)v)[k]) * 16777619u;
    }
    un_key = h;
    free(un_file);
    un_file = calloc((size_t)disc_n + 1, 1);
    memset(un_ever, 0, sizeof un_ever);
    un_path(p, sizeof p, "native_seen.bin");
    FILE *f = fopen(p, "rb");
    if (!f || !un_file) { if (f) fclose(f); return; }
    if (fread(hd, 4, 4, f) != 4 || hd[0] != 0x4E454553u || hd[1] != un_key || hd[2] != (uint32_t)disc_n ||
        fread(un_file, 1, (size_t)disc_n, f) != (size_t)disc_n || fread(un_ever, 1, sizeof un_ever, f) != sizeof un_ever) {
        memset(un_file, 0, (size_t)disc_n);               /* another disc or a broken file: start again */
        memset(un_ever, 0, sizeof un_ever);
    }
    fclose(f);
}
static void un_seen(int i, uint64_t from, uint64_t to)    /* the game read this part of file i */
{
    if (!un_file) return;
    if (!un_file[i]) { un_file[i] = 1; un_new = 1; }
    for (uint64_t b = from >> 15; b <= (to - 1) >> 15 && b < (1u << 18); b++)
        if (!(un_ever[b >> 3] & 1u << (b & 7))) { un_ever[b >> 3] |= (uint8_t)(1u << (b & 7)); un_new = 1; }
}
static int un_part(int i)                                 /* how much of a file was read, in percent */
{
    if (!un_file[i]) return 0;
    uint64_t a = disc[i].off >> 15, e = disc[i].size ? (disc[i].off + disc[i].size - 1) >> 15 : a, n = 0;
    for (uint64_t b = a; b <= e; b++) n += b < (1u << 18) && (un_ever[b >> 3] >> (b & 7) & 1);
    int pc = (int)(n * 100 / (e - a + 1));
    return pc ? pc : 1;
}
static int un_by_path(const void *a, const void *b) { return _stricmp(disc[*(const int *)a].path, disc[*(const int *)b].path); }
/* Characters: the ten fighters of the game, and others from the same stories who might have been planned. */
static const char *const un_cast[][4] = {
    {"Anakin", "anakin", "skywalker"}, {"Obi-Wan", "obiwan", "obi-wan", "kenobi"}, {"Ahsoka", "ahsoka", "tano"}, {"Mace Windu", "windu", "mace"}, {"Kit Fisto", "fisto", "kit"},
    {"Plo Koon", "plo", "koon", "plokoon"}, {"Count Dooku", "dooku"}, {"Ventress", "ventress", "asajj"}, {"Grievous", "grievous"}, {"EG-5", "eg5", "eg-5", "eg_5"},
    {NULL},
    {"Yoda", "yoda"}, {"Darth Maul", "maul"}, {"Palpatine/Sidious", "sidious", "palpatine"}, {"Darth Vader", "vader"}, {"Luminara", "luminara", "unduli"}, {"Barriss", "barriss", "offee"},
    {"Aayla Secura", "aayla", "secura"}, {"Shaak Ti", "shaak", "shaakti"}, {"Ki-Adi-Mundi", "mundi", "kiadi"}, {"Adi Gallia", "gallia"}, {"Quinlan Vos", "quinlan"}, {"Qui-Gon", "quigon", "qui-gon"},
    {"Saesee Tiin", "saesee", "tiin"}, {"Savage Opress", "opress", "savage"}, {"Durge", "durge"}, {"Cad Bane", "bane", "cadbane"}, {"Aurra Sing", "aurra"}, {"Jango/Boba Fett", "fett", "jango", "boba"},
    {"MagnaGuard", "magnaguard", "magna"}, {"Captain Rex", "rex"}, {"Cody", "cody"}, {"Clone trooper", "clonetrooper", "trooper"}, {"Padme", "padme", "amidala"}, {"Jabba", "jabba"}, {"Ziro", "ziro"},
    {"Rotta", "rotta"}, {"Loathsom", "loathsom", "whorm"}, {"Battle droid", "battledroid", "superbattle"}, {"Droideka", "droideka", "destroyer"}, {"R2-D2", "r2d2", "artoo"}, {"C-3PO", "c3po", "threepio"}};
static int un_is(const char *s, const char *const *c) { for (int i = 1; i < 4 && c[i]; i++) if (un_has(s, c[i])) return 1; return 0; }
static void un_people(FILE *o, const int *ix, int all)
{
    char p[1400], s[81];
    size_t n = 0;
    snprintf(p, sizeof p, "%s/sys/main.dol", disc_dir);
    uint8_t *d = read_file(p, &n);
    fprintf(o, "\nCHARACTERS: THE TEN FIGHTERS OF THE GAME (files with the name, how many never read, names in the program)\n");
    for (unsigned c = 0; c < sizeof un_cast / sizeof un_cast[0]; c++) {
        if (!un_cast[c][0]) { fprintf(o, "\nCHARACTERS: NOT PLAYABLE, MAYBE PLANNED\n"); continue; }
        int files = 0, never = 0, words = 0;
        char one[2][81] = {"", ""};
        for (int k = 0; k < all; k++) {
            const char *nm = strstr(disc[ix[k]].path, "/files/") + 7;
            if (un_is(nm, un_cast[c])) { files++; never += !un_file[ix[k]]; if (!one[0][0]) snprintf(one[0], 81, "%s", nm); }
        }
        for (size_t at = 0, e; d && at < n; at = e + 1) {
            for (e = at; e < n && d[e] >= 32 && d[e] < 127; ) e++;
            if (e - at < 3 || e - at > 80 || e >= n || d[e]) continue;
            memcpy(s, d + at, e - at); s[e - at] = 0;
            if (un_is(s, un_cast[c])) { words++; if (!one[1][0]) strcpy(one[1], s); }
        }
        fprintf(o, "  %-18s %4d files, %4d never read, %3d in the program%s%s%s%s\n", un_cast[c][0], files, never, words, one[0][0] ? "   e.g. " : "", one[0], one[1][0] ? "   program: " : "", one[1]);
    }
    free(d);
}
static void un_program(FILE *o)                           /* telling names inside the game's program */
{
    char p[1400], s[81];
    size_t n = 0, at = 0;
    int found = 0;
    snprintf(p, sizeof p, "%s/sys/main.dol", disc_dir);
    uint8_t *d = read_file(p, &n);
    fprintf(o, "\nTELLING NAMES IN THE GAME'S PROGRAM (place in main.dol: name)\n");
    while (d && at < n && found < 500) {
        size_t e = at;
        while (e < n && d[e] >= 32 && d[e] < 127) e++;
        if (e - at >= 4 && e - at <= 80 && e < n && !d[e]) {
            memcpy(s, d + at, e - at);
            s[e - at] = 0;
            if (un_telling(s)) { fprintf(o, "  %06zX: %s\n", at, s); found++; }
        }
        at = e + 1;
    }
    if (!found) fprintf(o, "  none\n");
    free(d);
}
/* Writes the list; returns how many files were never read. */
static int un_write(int *files)
{
    char p[1400], t[1400];
    int never = 0, all = 0, *ix;
    *files = 0;
    if (!un_file || !disc_n || !(ix = malloc((size_t)disc_n * sizeof *ix))) return 0;
    for (int i = 0; i < disc_n; i++) if (un_is_file(i)) { ix[all++] = i; never += !un_file[i]; }
    qsort(ix, (size_t)all, sizeof *ix, un_by_path);
    *files = all;
    un_path(p, sizeof p, "native_unused.txt");
    un_path(t, sizeof t, "native_unused.tmp");
    FILE *o = fopen(t, "w");
    if (!o) { free(ix); return never; }
    fprintf(o, "What is on the disc but was never read by the game, added up over all your runs.\n"
               "Not read does not mean cut: it can be a place, a language or a film you have not been to yet.\n"
               "%d files, %d of them never read so far.\n", all, never);
    static const char *const head[4] = {"FILES WITH TELLING NAMES", "NEVER READ SO FAR", "READ ONLY IN PART", "READ"};
    for (int s = 0; s < 4; s++) {
        int n = 0;
        fprintf(o, "\n%s (size, how much was read, name)\n", head[s]);
        for (int k = 0; k < all; k++) {
            int i = ix[k], pc = un_part(i);
            const char *nm = strstr(disc[i].path, "/files/") + 7, *w = un_telling(nm);
            if (s == 0 ? !w : s == 1 ? pc != 0 : s == 2 ? !pc || pc == 100 : pc != 100) continue;
            fprintf(o, "  %10u  %3d%%  %s\n", disc[i].size, pc, nm);
            n++;
        }
        if (!n) fprintf(o, "  none\n");
    }
    un_people(o, ix, all);
    free(ix);
    un_program(o);
    if (fclose(o) == 0) MoveFileExA(t, p, 1);
    if (un_new) {
        un_path(p, sizeof p, "native_seen.bin");
        un_path(t, sizeof t, "native_seen.tmp");
        uint32_t hd[4] = {0x4E454553u, un_key, (uint32_t)disc_n, 0};
        if ((o = fopen(t, "wb"))) {
            int ok = fwrite(hd, 4, 4, o) == 4 && fwrite(un_file, 1, (size_t)disc_n, o) == (size_t)disc_n && fwrite(un_ever, 1, sizeof un_ever, o) == sizeof un_ever;
            ok &= fclose(o) == 0;
            if (ok && MoveFileExA(t, p, 1)) un_new = 0;
        }
    }
    return never;
}

/* ---- The names inside the big archives (native_names.txt) ----
   Goes once through the archives for things that look like file names, and through the program for its internal names.
   Only the names are written down, nothing of what is in the files. Runs beside the game, only when the PC has time. */
__declspec(dllimport) void *__stdcall CreateThread(void *sa, size_t stack, unsigned long (__stdcall *fn)(void *), void *arg, unsigned long flags, unsigned long *id);
__declspec(dllimport) int __stdcall SetThreadPriority(void *h, int p);
__declspec(dllimport) void *__stdcall GetCurrentThread(void);
#define NM_SLOTS (1u << 18)
typedef struct { char *s; int from; } NmName;
static NmName *nm_tab;
static int nm_n;
static int nm_file_name(const char *s, int n)             /* like yoda_body.tex: letters, digits, _ or -, one dot, 2 to 4 more */
{
    int dot = -1, letters = 0;
    if (n < 7 || n > 63 || !un_alpha((uint8_t)s[0])) return 0;
    for (int i = 0; i < n; i++) {
        int c = (uint8_t)s[i];
        if (c == '.') { if (dot >= 0) return 0; dot = i; }
        else if (un_alpha(c)) letters++;
        else if (!((c >= '0' && c <= '9') || ((c == '_' || c == '-') && dot < 0))) return 0;
    }
    return dot >= 3 && n - dot - 1 >= 2 && n - dot - 1 <= 4 && un_alpha((uint8_t)s[dot + 1]) && letters >= 5;
}
static void nm_add(const char *s, int n, int from)
{
    uint32_t h = 2166136261u;
    for (int i = 0; i < n; i++) h = (h ^ (uint8_t)un_low((uint8_t)s[i])) * 16777619u;
    if (nm_n > (int)(NM_SLOTS / 4 * 3)) return;
    for (h &= NM_SLOTS - 1; nm_tab[h].s; h = (h + 1) & (NM_SLOTS - 1)) if (!_strnicmp(nm_tab[h].s, s, (size_t)n) && !nm_tab[h].s[n]) return;
    char *c = malloc((size_t)n + 1);
    if (!c) return;
    memcpy(c, s, (size_t)n); c[n] = 0;
    nm_tab[h].s = c; nm_tab[h].from = from; nm_n++;
}
static void nm_scan(int i)                                /* one archive, in pieces; a name may lie across two pieces */
{
    static uint8_t b[1 << 20];
    char t[65];
    int n = 0;
    size_t got;
    FILE *f = fopen(disc[i].path, "rb");
    if (!f) return;
    while ((got = fread(b, 1, sizeof b, f)) > 0)
        for (size_t k = 0; k < got; k++) {
            int c = b[k];
            if (c == '/' || c == '\\') { n = 0; continue; }   /* only the last part of a path */
            if (c >= 32 && c < 127) {                     /* any other sign or a space: this is a text, not a name */
                if (n < 64) t[n++] = (char)c;
                continue;
            }
            if (!c && nm_file_name(t, n)) nm_add(t, n, i);
            n = 0;
        }
    fclose(f);
}
static int nm_cmp(const void *a, const void *b) { return _stricmp(((const NmName *)a)->s, ((const NmName *)b)->s); }
static int nm_ident(const char *s, int n)                 /* an internal name of the program: PLO_PloKoon, PadmeStepLeft */
{
    int up = 0, low = 0, us = 0;
    if (n < 5 || n > 60 || !un_alpha((uint8_t)s[0])) return 0;
    for (int i = 0; i < n; i++) {
        int c = (uint8_t)s[i];
        if (c >= 'A' && c <= 'Z') up++; else if (c >= 'a' && c <= 'z') low++; else if (c == '_') us++; else if (c < '0' || c > '9') return 0;
    }
    return (up && low && (up > 1 || us)) || (us && up + low > 3);
}
static void nm_make(void)
{
    char p[1400], t[1400], line[128] = "", key[64];
    un_path(p, sizeof p, "native_names.txt");
    snprintf(key, sizeof key, "Names inside the archives, disc %08X, list 1", un_key);
    FILE *o = fopen(p, "r");
    if (o) { if (!fgets(line, sizeof line, o)) line[0] = 0; fclose(o); if (!strncmp(line, key, strlen(key))) return; }   /* done before */
    if (!(nm_tab = calloc(NM_SLOTS, sizeof *nm_tab))) return;
    nm_n = 0;
    for (int i = 0; i < disc_n; i++) {
        size_t l = strlen(disc[i].path);
        if (un_is_file(i) && l > 4 && (!_stricmp(disc[i].path + l - 4, ".rkv") || !_stricmp(disc[i].path + l - 3, ".ad"))) nm_scan(i);
    }
    int n = 0;
    for (unsigned h = 0; h < NM_SLOTS; h++) if (nm_tab[h].s) nm_tab[n++] = nm_tab[h];
    qsort(nm_tab, (size_t)n, sizeof *nm_tab, nm_cmp);
    un_path(t, sizeof t, "native_names.tmp");
    if ((o = fopen(t, "w"))) {
        fprintf(o, "%s\n%d file names found. Only names, nothing of what is in the files.\n\nCHARACTERS (file names with the character in it, and an example)\n", key, n);
        for (unsigned c = 0; c < sizeof un_cast / sizeof un_cast[0]; c++) {
            if (!un_cast[c][0]) { fprintf(o, "  --- not playable, maybe planned:\n"); continue; }
            int k = 0; const char *one = "";
            for (int i = 0; i < n; i++) if (un_is(nm_tab[i].s, un_cast[c]) && !k++) one = nm_tab[i].s;
            fprintf(o, "  %-18s %4d   %s\n", un_cast[c][0], k, one);
        }
        fprintf(o, "\nFILE NAMES (name, archive)\n");
        for (int i = 0; i < n; i++) fprintf(o, "  %s  %s\n", nm_tab[i].s, strstr(disc[nm_tab[i].from].path, "/files/") + 7);
        fprintf(o, "\nNAMES IN THE PROGRAM, IN THEIR ORDER\n");
        size_t dn = 0;
        snprintf(p, sizeof p, "%s/sys/main.dol", disc_dir);
        uint8_t *d = read_file(p, &dn);
        for (size_t at = 0, e; d && at < dn; at = e + 1) {
            for (e = at; e < dn && d[e] >= 32 && d[e] < 127; ) e++;
            if (e < dn && !d[e] && e - at <= 60 && nm_ident((const char *)d + at, (int)(e - at))) fprintf(o, "  %06zX %s\n", at, (const char *)d + at);
        }
        free(d);
        un_path(p, sizeof p, "native_names.txt");
        if (fclose(o) == 0) MoveFileExA(t, p, 1);
    }
    for (int i = 0; i < n; i++) free(nm_tab[i].s);
    free(nm_tab);
    nm_tab = NULL;
}
static unsigned long __stdcall nm_thread(void *arg)
{
    (void)arg;
    Sleep(20000);                                         /* first let the game start in peace */
    SetThreadPriority(GetCurrentThread(), 0x00010000);    /* only when nothing else needs the PC or the disk */
    nm_make();
    return 0;
}

/* ---- How does the game open its screens? (native_screens.txt) ----
   Finds the names of menus and screens in the program, the places that use them, and notes which function is handed
   which name while the game runs. Only names and addresses. */
#define SC_MAX 1024
static struct { uint32_t at; char s[48]; } sc_name[SC_MAX];
static int sc_n;
static struct { uint32_t fn, from; int16_t reg, name; uint32_t times, first; } sc_log[600];
static int sc_logs;
static struct { uint32_t pc, fn, calls; int name; } sc_ref[2000];
static int sc_refs;
volatile uint32_t g_watch_lo = 1, g_watch_len;            /* rt_trace looks whether r3 to r6 point in here */
static int sc_wanted(const char *s)
{
    static const char *const w[] = {"screen", "mainmenu", "frontend", "levelselect", "debugmenu", "debugm", "cheat"};
    for (unsigned i = 0; i < sizeof w / sizeof w[0]; i++)
        for (const char *p = s; *p; p++) { size_t k = 0; while (w[i][k] && un_low((uint8_t)p[k]) == w[i][k]) k++; if (!w[i][k]) return 1; }
    return 0;
}
static int sc_find(uint32_t a)
{
    int lo = 0, hi = sc_n;
    while (lo < hi) { int m = (lo + hi) / 2; if (sc_name[m].at == a) return m; if (sc_name[m].at < a) lo = m + 1; else hi = m; }
    return -1;
}
void rt_watch(CPUContext *ctx, uint32_t fn)               /* on the game's thread: a name was handed to this function */
{
    for (int r = 3; r <= 6; r++) {
        if (ctx->r[r] - g_watch_lo >= g_watch_len) continue;
        int k = sc_find(ctx->r[r]);
        if (k < 0) continue;
        int i = 0, n = sc_logs;
        while (i < n && !(sc_log[i].fn == fn && sc_log[i].name == k && sc_log[i].reg == r)) i++;
        if (i < n) { sc_log[i].times++; continue; }
        if (n == 600) { g_watch_len = 0; return; }        /* enough */
        sc_log[n].fn = fn; sc_log[n].from = ctx->lr; sc_log[n].reg = (int16_t)r; sc_log[n].name = (int16_t)k; sc_log[n].times = 1;
        sc_log[n].first = (uint32_t)(tb_now() / 60750000u);
        __atomic_store_n(&sc_logs, n + 1, __ATOMIC_RELEASE);
    }
}
static int sc_cmp(const void *a, const void *b) { uint32_t x = *(const uint32_t *)a, y = *(const uint32_t *)b; return x < y ? -1 : x > y; }
static void sc_program(void)                              /* names and the places that use them */
{
    char p[1400];
    size_t n = 0;
    snprintf(p, sizeof p, "%s/sys/main.dol", disc_dir);
    uint8_t *d = read_file(p, &n);
    sc_n = sc_refs = 0;
    if (!d || n < 0x100) { free(d); return; }
    for (int s = 0; s < 18; s++) {
        uint32_t off = disc_be32(d + 4 * s), at = disc_be32(d + 0x48 + 4 * s), len = disc_be32(d + 0x90 + 4 * s);
        if (s < 7 || !len || (uint64_t)off + len > n) continue;
        for (uint32_t k = 0, e; k < len; k = e + 1) {
            for (e = k; e < len && d[off + e] >= 32 && d[off + e] < 127; ) e++;
            if (e >= len || d[off + e] || e - k < 4 || e - k > 47 || sc_n == SC_MAX || !sc_wanted((const char *)d + off + k)) continue;
            sc_name[sc_n].at = at + k; strcpy(sc_name[sc_n++].s, (const char *)d + off + k);
        }
    }
    qsort(sc_name, (size_t)sc_n, sizeof sc_name[0], sc_cmp);
    for (int s = 0; s < 7; s++) {
        uint32_t off = disc_be32(d + 4 * s), at = disc_be32(d + 0x48 + 4 * s), len = disc_be32(d + 0x90 + 4 * s), hi[32] = {0}, fn = 0, know = 0;
        if (!len || (uint64_t)off + len > n) continue;
        for (uint32_t k = 0; k + 4 <= len; k += 4) {
            uint32_t w = disc_be32(d + off + k), op = w >> 26, rd = w >> 21 & 31, ra = w >> 16 & 31;
            if (rt_has_function(at + k)) { fn = at + k; know = 0; }
            if (op == 15 && !ra) { hi[rd] = w << 16; know |= 1u << rd; }
            else if (op == 14 && ra && (know >> ra & 1)) {
                int f = sc_find(hi[ra] + (uint32_t)(int32_t)(int16_t)w);
                if (f >= 0 && sc_refs < 2000) {
                    uint32_t to = 0;
                    for (uint32_t j = k + 4; j < k + 48 && j + 4 <= len && !to; j += 4) { uint32_t b = disc_be32(d + off + j); if (b >> 26 == 18 && (b & 3) == 1) to = at + j + (uint32_t)((int32_t)(b << 6) >> 6 & ~3); }
                    sc_ref[sc_refs].pc = at + k; sc_ref[sc_refs].fn = fn; sc_ref[sc_refs].calls = to; sc_ref[sc_refs++].name = f;
                }
                if (rd != ra) know &= ~(1u << rd);
            }
        }
    }
    free(d);
    if (sc_n) { g_watch_lo = sc_name[0].at; g_watch_len = sc_name[sc_n - 1].at + 1 - sc_name[0].at; }
}
static void sc_write(void)
{
    char p[1400], t[1400];
    un_path(p, sizeof p, "native_screens.txt"); un_path(t, sizeof t, "native_screens.tmp");
    FILE *o = fopen(t, "w");
    if (!o) return;
    int logs = __atomic_load_n(&sc_logs, __ATOMIC_ACQUIRE);
    fprintf(o, "Names of menus and screens in the program, and how the game uses them. Only names and addresses.\n\nNAMES\n");
    for (int i = 0; i < sc_n; i++) fprintf(o, "  %08X %s\n", sc_name[i].at, sc_name[i].s);
    fprintf(o, "\nPLACES IN THE PROGRAM THAT USE THEM (place, function, the next function it calls, name)\n");
    for (int i = 0; i < sc_refs; i++) fprintf(o, "  %08X in %08X calls %08X  %s\n", sc_ref[i].pc, sc_ref[i].fn, sc_ref[i].calls, sc_name[sc_ref[i].name].s);
    fprintf(o, "\nSEEN WHILE IT RAN (second, function, number of the value, called from, how often, name)\n");
    for (int i = 0; i < logs; i++) fprintf(o, "  %5u s %08X r%d from %08X  %6u x  %s\n", sc_log[i].first, sc_log[i].fn, sc_log[i].reg, sc_log[i].from, sc_log[i].times, sc_name[sc_log[i].name].s);
    if (fclose(o) == 0) MoveFileExA(t, p, 1);
}
static unsigned long __stdcall sc_thread(void *arg)
{
    (void)arg;
    sc_program();
    for (int had = -1;; Sleep(5000)) if (sc_logs != had) { had = sc_logs; sc_write(); }
    return 0;
}

/* ---- What lies inside the big archives, and what does the game fetch from them? (native_inside.txt) ----
   The archives (RKV2) end with a list: for each file its name, place, size and checksum. Only that list is read here.
   Written down are names, sizes and when the game read them, nothing of what is in the files.
   native_swap.txt, if you make one, gives the game another file of the same archive instead: a line "wanted.mdl = given.mdl".
   "wanted.BPK = none" hides a file: the game then doesn't find it.
   Only the list on its way into the game's memory is changed, never a file on the PC. */
typedef struct { uint32_t off, size, name, at, bytes; } InsFile;   /* at: where its line in the list is; bytes: read in this run */
typedef struct { int disc, n, big, odd; uint32_t text; InsFile *f; char *names; } InsArc;   /* text: where the names begin */
static InsArc ins_arc[16];
static int ins_arcs;
#define INS_LOG 20000
static struct { int16_t arc; uint8_t start; int32_t f; uint32_t sec; } ins_log[INS_LOG];   /* arc -1: a 3D scene began (f 1) or ended */
static int ins_logs;
static struct { int disc, n; uint32_t at, len; int mode, pack; uint8_t *more; uint8_t b[12]; char what[140]; } ins_swap[256];   /* mode 0: always, else only with F6 (1, 2, 3 = both) */
static int ins_swaps, ins_listed;                         /* ins_listed: how many come from native_swap.txt */
static char ins_swap_bad[1200];
static int ins_cmp(const void *a, const void *b)
{
    const InsFile *x = a, *y = b;
    return x->off != y->off ? (x->off < y->off ? -1 : 1) : x->size < y->size ? -1 : x->size > y->size;
}
static uint32_t ins_u32(const uint8_t *p, int big) { return big ? disc_be32(p) : (uint32_t)p[3] << 24 | (uint32_t)p[2] << 16 | (uint32_t)p[1] << 8 | p[0]; }
static void ins_open(int i)                               /* one archive: its list */
{
    uint8_t h[0x20];
    FILE *f = ins_arcs < 16 ? fopen(disc[i].path, "rb") : NULL;
    if (!f) return;
    if (fread(h, 1, sizeof h, f) == sizeof h && !memcmp(h, "RKV2", 4))
        for (int big = 0; big < 2; big++) {
            uint32_t n = ins_u32(h + 4, big), nl = ins_u32(h + 8, big), meta = ins_u32(h + 0x14, big);
            uint64_t all = (uint64_t)n * 20 + nl;
            if (!n || n > 1000000 || !nl || nl > (64u << 20) || meta < 0x1C || meta + all > disc[i].size) continue;
            uint8_t *d = malloc((size_t)all + 1);
            InsFile *e = malloc((size_t)n * sizeof *e);
            int k = 0;
            if (d && e && !_fseeki64(f, meta, SEEK_SET) && fread(d, 1, (size_t)all, f) == all) {
                d[all] = 0;
                for (uint32_t j = 0; j < n; j++) {
                    const uint8_t *p = d + (size_t)j * 20;
                    InsFile x = {ins_u32(p + 12, big), ins_u32(p + 8, big), ins_u32(p, big), meta + j * 20, 0};
                    if (x.name < nl && (uint64_t)x.off + x.size <= disc[i].size) e[k++] = x;
                }
            }
            InsArc *a = &ins_arc[ins_arcs];
            if (k && (uint64_t)k * 100 >= (uint64_t)n * 95 && (a->names = malloc((size_t)nl + 1))) {   /* the numbers make sense this way round */
                memcpy(a->names, d + (size_t)n * 20, (size_t)nl + 1);
                qsort(e, (size_t)k, sizeof *e, ins_cmp);
                a->disc = i; a->n = k; a->big = big; a->odd = (int)n - k; a->f = e; a->text = meta + n * 20;
                ins_arcs++;
                free(d);
                break;
            }
            free(d); free(e);
        }
    fclose(f);
}
static InsFile *ins_find(const InsArc *a, const char *s, InsFile *after)
{
    for (InsFile *e = after ? after + 1 : a->f; e < a->f + a->n; e++) if (!_stricmp(a->names + e->name, s)) return e;
    return NULL;
}
/* How are the packs built? A .pkg is a list of names, the .BPK beside it holds those files in one piece. For two fighters:
   which of the single files lie in the pack as they are, where, and which numbers at its start point to them. */
static char *ins_pk;                                      /* the finished text */
static const uint8_t *ins_mem(const uint8_t *h, size_t n, const uint8_t *s, size_t k)
{
    for (const uint8_t *p = h, *e = h + n; k && (size_t)(e - p) >= k && (p = memchr(p, s[0], (size_t)(e - p) - k + 1)); p++) if (!memcmp(p, s, k)) return p;
    return NULL;
}
static uint8_t *ins_get(const InsArc *a, const InsFile *e, uint32_t max)
{
    uint8_t *b = e && e->size <= max ? malloc((size_t)e->size + 1) : NULL;
    FILE *f = b ? fopen(disc[a->disc].path, "rb") : NULL;
    if (!f) { free(b); return NULL; }
    if (_fseeki64(f, e->off, SEEK_SET) || fread(b, 1, e->size, f) != e->size) { free(b); b = NULL; } else b[e->size] = 0;
    fclose(f);
    return b;
}
static void ins_pack(FILE *o, const InsArc *a, const char *who)
{
    char nm[80], part[64][64];
    struct { uint32_t at, size; } in[64];
    int parts = 0, n = 0;
    snprintf(nm, sizeof nm, "%s.pkg", who);
    InsFile *l = ins_find(a, nm, NULL);
    snprintf(nm, sizeof nm, "%s.BPK", who);
    InsFile *p = ins_find(a, nm, NULL);
    if (!l || !p) return;
    uint8_t *list = ins_get(a, l, 1 << 20), *pack = ins_get(a, p, 64u << 20);
    if (list && pack) {
        int text = 1;
        fprintf(o, "  %s (%u bytes), its list names:", nm, p->size);
        for (uint32_t k = 0, e; k < l->size; k = e + 1) { /* words that look like file names */
            for (e = k; e < l->size && list[e] > 32 && list[e] < 127 && !strchr("/\\,;=\"'", list[e]); ) e++;
            if (e < l->size && list[e] != 9 && list[e] != 10 && list[e] != 13 && (list[e] < 32 || list[e] > 126)) text = 0;
            if (e - k < 60 && parts < 64 && nm_file_name((const char *)list + k, (int)(e - k))) { memcpy(part[parts], list + k, e - k); part[parts][e - k] = 0; fprintf(o, " %s", part[parts++]); }
        }
        fprintf(o, "\n    the list is %s\n", text ? "plain text" : "not plain text");
        size_t w = strlen(who);                           /* and the single files with the same name */
        for (int k = 0; k < a->n && parts < 64; k++) {
            const char *s = a->names + a->f[k].name;
            int twice = _strnicmp(s, who, w) || s[w] != '.' || strlen(s) > 60 || !_stricmp(s + w, ".pkg") || !_stricmp(s + w, ".bpk");
            for (int j = 0; j < parts && !twice; j++) twice = !_stricmp(part[j], s);
            if (!twice) strcpy(part[parts++], s);
        }
        static const char *const alias[][2] = {{".tga", ".tex"}, {".bad", ".bbi"}, {".a3d", ".anm"}, {".m3d", ".mdl"}};
        for (int j = 0; j < parts; j++) {
            InsFile *e = ins_find(a, part[j], NULL);
            char *x = strrchr(part[j], '.');
            for (int k = 0; k < 4 && !e && x; k++) if (!_stricmp(x, alias[k][0])) { strcpy(x, alias[k][1]); e = ins_find(a, part[j], NULL); }
            uint8_t *b = ins_get(a, e, 32u << 20);
            if (!b) { fprintf(o, "    %-30s no single file\n", part[j]); continue; }
            const uint8_t *q = ins_mem(pack, p->size, b, e->size);
            uint32_t same = e->size;
            while (!q && same > 64) q = ins_mem(pack, p->size, b, same /= 2);   /* at least its beginning? */
            if (!q) fprintf(o, "    %-30s %9u bytes, not in the pack as it is\n", part[j], e->size);
            else {
                fprintf(o, "    %-30s %9u bytes, %s at %X\n", part[j], e->size, same == e->size ? "whole" : "only its beginning", (unsigned)(q - pack));
                if (same == e->size) { in[n].at = (uint32_t)(q - pack); in[n++].size = e->size; }
            }
            free(b);
        }
        uint32_t first = p->size, shown = 0;
        for (int k = 0; k < n; k++) if (in[k].at < first) first = in[k].at;
        fprintf(o, "    start of the pack: %X bytes before the first of them\n", first);
        for (uint32_t k = 0; n && k + 4 <= first && k < 65536 && shown < 120; k += 4)
            for (int big = 0; big < 2; big++) {
                uint32_t v = ins_u32(pack + k, big);
                for (int j = 0; v > 255 && j < n; j++)
                    if (v == in[j].at || v == in[j].size || v == in[j].at - first || v == in[j].at + in[j].size) {
                        fprintf(o, "      at %X: %X (%s) = %s %X\n", k, v, big ? "big" : "little", v == in[j].at ? "place of the part at" : v == in[j].size ? "size of the part at" :
                                v == in[j].at - first ? "place, counted from the first, of the part at" : "end of the part at", in[j].at);
                        shown++;
                    }
            }
    } else fprintf(o, "  %s: couldn't be read\n", nm);
    free(list); free(pack);
}
static void ins_packs(void)
{
    char t[1400];
    un_path(t, sizeof t, "native_inside_packs.tmp");
    FILE *o = fopen(t, "w+b");
    if (!o) return;
    for (int a = 0; a < ins_arcs; a++) { ins_pack(o, &ins_arc[a], "ANA_Anakin"); ins_pack(o, &ins_arc[a], "OBI_ObiWan"); }
    long n = ftell(o);
    char *s = n > 0 ? malloc((size_t)n + 1) : NULL;
    if (s) { rewind(o); s[fread(s, 1, (size_t)n, o)] = 0; __atomic_store_n(&ins_pk, s, __ATOMIC_RELEASE); }
    fclose(o);
    remove(t);
}
/* Swaps can make the game crash. While they are on, a marker file lies beside the list; only an orderly end takes it away.
   Is it still there at the next start, the list is put aside (native_swap_off.txt) and the game is as always. */
static int ins_swap_off;
static void ins_guard(void)
{
    char p[1400], m[1400], t[1400];
    un_path(p, sizeof p, "native_swap.txt"); un_path(m, sizeof m, "native_swap_on.tmp"); un_path(t, sizeof t, "native_swap_off.txt");
    ins_swap_off = 0;
    if (file_size(m) < 0) return;
    remove(m);
    if (file_size(p) < 0) return;
    ins_swap_off = MoveFileExA(p, t, 1) ? 1 : 0;
    out("Swap: the last run with swapped files didn't end well, so they are off now (native_swap_off.txt)\n");
}
static void ins_ended(const char *why)                    /* you closed it, or it made room for an update: the swaps were not to blame */
{
    char m[1400];
    if (!ins_listed || (strncmp(why, "you closed", 10) && strncmp(why, "a newer", 7) && strncmp(why, "nothing new", 11))) return;
    un_path(m, sizeof m, "native_swap_on.tmp");
    remove(m);
}

static void ins_swap_load(void)
{
    char p[1400], line[256], want[100], give[100];
    un_path(p, sizeof p, "native_swap.txt");
    FILE *f = fopen(p, "r");
    ins_swaps = 0; ins_swap_bad[0] = 0;
    if (!f) return;
    while (fgets(line, sizeof line, f)) {
        if (line[0] == '#' || sscanf(line, " %99[^= \t\r\n] = %99s", want, give) != 2) continue;
        int did = 0;
        for (int a = 0; a < ins_arcs; a++) {
            if (!_stricmp(give, "none")) {                /* its name gets another last letter */
                for (InsFile *w = NULL; (w = ins_find(&ins_arc[a], want, w)) && ins_swaps < 64; did++) {
                    int s = ins_swaps++;
                    ins_swap[s].mode = 0; ins_swap[s].more = NULL;
                    ins_swap[s].disc = ins_arc[a].disc; ins_swap[s].n = 0; ins_swap[s].len = 1; ins_swap[s].b[0] = '~';
                    ins_swap[s].at = ins_arc[a].text + w->name + (uint32_t)strlen(want) - 1;
                    snprintf(ins_swap[s].what, sizeof ins_swap[s].what, "%s (%u bytes) is hidden", want, w->size);
                }
                continue;
            }
            InsFile *g = ins_find(&ins_arc[a], give, NULL);
            if (!g) continue;
            for (InsFile *w = NULL; (w = ins_find(&ins_arc[a], want, w)) && ins_swaps < 64; did++) {
                FILE *d = fopen(disc[ins_arc[a].disc].path, "rb");
                int s = ins_swaps;
                if (!d) break;
                if (!_fseeki64(d, (long long)g->at + 8, SEEK_SET) && fread(ins_swap[s].b, 1, 12, d) == 12) {   /* size, place, checksum */
                    ins_swap[s].disc = ins_arc[a].disc; ins_swap[s].at = w->at + 8; ins_swap[s].n = 0; ins_swap[s].len = 12; ins_swap[s].mode = 0; ins_swap[s].more = NULL;
                    snprintf(ins_swap[s].what, sizeof ins_swap[s].what, "%s (%u bytes) instead of %s (%u bytes)", give, g->size, want, w->size);
                    ins_swaps++;
                }
                fclose(d);
            }
        }
        if (!did) { size_t u = strlen(ins_swap_bad); snprintf(ins_swap_bad + u, sizeof ins_swap_bad - u, "  not possible, no such files in one archive: %s = %s\n", want, give); }
    }
    fclose(f);
}
/* ---- F6: another character in Anakin's place ----
   The game loads a fighter from one pack. At its start a table says how big each part is and where it lies (size, place, checksum).
   For a test the parts of the MagnaGuard are laid over Anakin's while the pack is on its way into the game's memory; every one must fit
   into the old one's place, the rest is filled with zeros. The table stays as it is: with other sizes and checksums in it the game threw
   the parts away and fetched the real ones as single files (seen on 2026-12-13). Those are covered in the same way, in case it still does.
   The key counts from the next time the pack is read from its start, never in the middle. Off at every start. */
static volatile int ins_mode;                             /* what F6 chose: 0 off, 1 the body, 2 body and moves */
static int ins_can;                                       /* 1: the test is possible with this disc */
static struct { int disc, can, now; uint32_t at; char name[24]; } ins_cos[16];   /* Anakin's packs, one per costume; can: 1 the body fits, 2 the moves too; now: what it was last read with */
static int ins_cosn, ins_last;                            /* ins_last: the costume loaded last, the single files follow it (pack -1) */
static int ins_add(int d, uint32_t at, const uint8_t *b, uint32_t len, int mode)
{
    if (ins_swaps >= 256) return -1;
    int s = ins_swaps;
    uint8_t *c = malloc(len ? len : 1);
    if (!c) return -1;
    memcpy(c, b, len);
    ins_swap[s].disc = d; ins_swap[s].at = at; ins_swap[s].len = len; ins_swap[s].n = 0; ins_swap[s].mode = mode; ins_swap[s].pack = ins_cosn; ins_swap[s].more = c; ins_swap[s].what[0] = 0;
    return ins_swaps++;
}
static int ins_fit(const InsArc *a, const InsFile *p, const uint8_t *pk, const char *want, const char *give, int mode)   /* 1: give can lie where want lies in pack p */
{
    InsFile *w = ins_find(a, want, NULL), *g = ins_find(a, give, NULL);
    if (!w || !g || !w->size || !g->size || g->size > w->size) return 0;
    uint8_t *wb = ins_get(a, w, 32u << 20), *gb = ins_get(a, g, 32u << 20);
    uint8_t *full = calloc(w->size, 1);                   /* his part, then zeros up to the old size */
    int ok = 0;
    if (full && gb) memcpy(full, gb, g->size);
    for (uint32_t k = 0; wb && gb && full && k + 12 <= p->size && k < 65536; k += 4) {
        uint32_t at = ins_u32(pk + k + 4, 0);
        if (ins_u32(pk + k, 0) != w->size || at < k + 12 || (uint64_t)at + w->size > p->size || memcmp(pk + at, wb, w->size)) continue;
        int s = ins_add(a->disc, p->off + at, full, w->size, mode), twice = 0;
        ok = s >= 0;
        if (ok) snprintf(ins_swap[s].what, sizeof ins_swap[s].what, "F6 test %s: %s (%u bytes) in the place of %s (%u bytes)", mode == 3 ? "1 and 2" : "2", give, g->size, want, w->size);
        for (int j = 0; j < ins_swaps; j++) twice |= ins_swap[j].mode && ins_swap[j].pack < 0 && ins_swap[j].disc == a->disc && ins_swap[j].at == w->off;
        if (ok && !twice && (s = ins_add(a->disc, w->off, full, w->size, mode)) >= 0) {
            ins_swap[s].pack = -1;
            snprintf(ins_swap[s].what, sizeof ins_swap[s].what, "F6 test %s: %s over the single file %s (read only when the game doesn't take the pack's)", mode == 3 ? "1 and 2" : "2", give, want);
        }
        break;
    }
    free(full);
    free(wb); free(gb);
    return ok;
}
static void ins_fit_load(void)
{
    static const struct { const char *end; int mode; } part[] = {{"mdl", 3}, {"mdg", 3}, {"anm", 2}, {"ang", 2}, {"bbi", 2}};
    ins_can = 0; ins_mode = 0; ins_cosn = 0; ins_last = 0;
    for (int a = 0; a < ins_arcs; a++)
        for (int c = 1; c <= 5 && ins_cosn < 16; c++) {
            char who[24], nm[40], g[40];
            snprintf(who, sizeof who, c == 1 ? "ANA_Anakin" : "ANA_Anakin%d", c); snprintf(nm, sizeof nm, "%s.BPK", who);
            InsFile *p = ins_find(&ins_arc[a], nm, NULL);
            uint8_t *pk = p && p->size ? ins_get(&ins_arc[a], p, 64u << 20) : NULL;
            if (!pk) continue;
            int from = ins_swaps, body = ins_swaps, k = 0;
            for (; k < 5; k++) {
                snprintf(nm, sizeof nm, "%s.%s", who, part[k].end); snprintf(g, sizeof g, "MAG_MagnaGuard.%s", part[k].end);
                int ok = ins_fit(&ins_arc[a], p, pk, nm, g, part[k].mode);
                if (!ok && c > 1) { snprintf(nm, sizeof nm, "ANA_Anakin.%s", part[k].end); ok = ins_fit(&ins_arc[a], p, pk, nm, g, part[k].mode); }   /* some parts are shared with the first costume */
                if (!ok) break;
                if (k == 1) body = ins_swaps;
            }
            free(pk);
            if (k < 5) ins_swaps = k >= 2 ? body : from;  /* the whole body or nothing, all moves or none */
            if (k < 2) continue;
            ins_cos[ins_cosn].disc = ins_arc[a].disc; ins_cos[ins_cosn].at = p->off; ins_cos[ins_cosn].can = k < 5 ? 1 : 2; ins_cos[ins_cosn].now = 0;
            snprintf(ins_cos[ins_cosn].name, sizeof ins_cos[ins_cosn].name, "%s", who);
            ins_cosn++; ins_can = 1;
        }
}
static uint64_t ins_key_until;                            /* host_us: so long the bar says what F6 did */
static void ins_key(void)
{
    if (ins_can) ins_mode = (ins_mode + 1) % 3;
    ins_key_until = host_us() + 7000000u;
}

static void ins_load(void)
{
    ins_arcs = 0;
    for (int i = 0; i < disc_n; i++) {
        size_t l = strlen(disc[i].path);
        if (un_is_file(i) && l > 4 && !_stricmp(disc[i].path + l - 4, ".rkv")) ins_open(i);
    }
    ins_guard();
    ins_swap_load();
    ins_listed = ins_swaps;
    if (ins_swaps) { char m[1400]; un_path(m, sizeof m, "native_swap_on.tmp"); FILE *f = fopen(m, "w"); if (f) { fputs("on\n", f); fclose(f); } }
    for (int s = 0; s < ins_swaps; s++) out("Swap: %s\n", ins_swap[s].what);
    ins_fit_load();
}
static void ins_note(int arc, int f, int start)
{
    int n = ins_logs;
    if (n == INS_LOG) return;
    ins_log[n].arc = (int16_t)arc; ins_log[n].f = f; ins_log[n].start = (uint8_t)start; ins_log[n].sec = (uint32_t)(tb_now() / 60750000u);
    __atomic_store_n(&ins_logs, n + 1, __ATOMIC_RELEASE);
}
static void ins_scene(int on) { ins_note(-1, on, 0); }    /* a big 3D scene begins or ends */
/* the game read bytes from..to (counted from the start of the archive) of disc file i; they are at m now */
static void ins_seen(int i, uint64_t from, uint64_t to, uint8_t *m)
{
    for (int k = 0; k < ins_cosn; k++)                      /* a pack from its start: now F6 counts */
        if (ins_cos[k].disc == i && from <= ins_cos[k].at && to > ins_cos[k].at) { ins_cos[k].now = ins_mode < ins_cos[k].can ? ins_mode : ins_cos[k].can; ins_last = k; }
    for (int s = 0; s < ins_swaps; s++) {
        if (ins_swap[s].disc != i || (ins_swap[s].mode && !(ins_swap[s].mode & ins_cos[ins_swap[s].pack < 0 ? ins_last : ins_swap[s].pack].now))) continue;
        uint64_t x = ins_swap[s].at, y = x + ins_swap[s].len;
        const uint8_t *b = ins_swap[s].more ? ins_swap[s].more : ins_swap[s].b;
        if (from >= y || to <= x) continue;
        uint64_t p = from > x ? from : x, q = to < y ? to : y;
        memcpy(m + (p - from), b + (p - x), (size_t)(q - p));
        ins_swap[s].n++;
    }
    for (int a = 0; a < ins_arcs; a++) {
        if (ins_arc[a].disc != i) continue;
        InsFile *f = ins_arc[a].f;
        int lo = 0, hi = ins_arc[a].n;
        while (lo < hi) { int mid = (lo + hi) / 2; if (f[mid].off + (uint64_t)f[mid].size <= from) lo = mid + 1; else hi = mid; }
        for (int k = lo; k < ins_arc[a].n && f[k].off < to; k++) {
            uint64_t x = f[k].off > from ? f[k].off : from, y = f[k].off + (uint64_t)f[k].size;
            if (y > to) y = to;
            if (y <= x) continue;
            if (!f[k].bytes) ins_note(a, k, from <= f[k].off && from + 32 > f[k].off);
            f[k].bytes += (uint32_t)(y - x);
        }
        return;
    }
}
static int ins_ever(const InsArc *a, const InsFile *e)    /* how much of it was read in any run, in percent (in 32 KB steps) */
{
    uint64_t o = disc[a->disc].off + e->off, b0 = o >> 15, b1 = e->size ? (o + e->size - 1) >> 15 : b0, n = 0;
    for (uint64_t b = b0; b <= b1; b++) n += b < (1u << 18) && (un_ever[b >> 3] >> (b & 7) & 1);
    return (int)(n * 100 / (b1 - b0 + 1));
}
static const char *const ins_own[] = {"ANA_", "OBI_", "ASO_", "WIN_", "KIT_", "PLO_", "CDO_", "ASJ_", "GEG_", "SAB_", "YOD_", "PAD_", "MAG_", "CTR_", "AMD_", "SBD_", "STN_",
                                      "yoda", "padme", "magnaguard", "vader", "proxy", "loadingscreen_", NULL};
static int ins_who(const char *s)                         /* a fighter or another character? (its place in the list + 1) */
{
    const char *x = strrchr(s, '.');
    if (x && (!_stricmp(x, ".gsb") || !_stricmp(x, ".vpb"))) return 0;   /* 40,000 small drawing programs */
    for (int i = 0; ins_own[i]; i++) if (ins_own[i][3] == '_' ? !_strnicmp(s, ins_own[i], 4) : un_has(s, ins_own[i])) return i + 1;
    return 0;
}
static const InsArc *ins_by;
static int ins_by_name(const void *a, const void *b) { return _stricmp(ins_by->names + ins_by->f[*(const int *)a].name, ins_by->names + ins_by->f[*(const int *)b].name); }
static void ins_write(void)
{
    char p[1400], t[1400];
    un_path(p, sizeof p, "native_inside.txt"); un_path(t, sizeof t, "native_inside.tmp");
    FILE *o = fopen(t, "w");
    if (!o) return;
    int logs = __atomic_load_n(&ins_logs, __ATOMIC_ACQUIRE);
    fprintf(o, "What lies inside the big archives and what the game fetched from them. Only names, sizes and times.\n\nARCHIVES\n");
    for (int a = 0; a < ins_arcs; a++) {
        int none = 0;
        for (int k = 0; k < ins_arc[a].n; k++) none += !ins_arc[a].f[k].size;
        fprintf(o, "  %s: %d files, %d of them empty, %d odd lines, numbers %s\n", strstr(disc[ins_arc[a].disc].path, "/files/") + 7, ins_arc[a].n, none, ins_arc[a].odd,
                ins_arc[a].big ? "big end first" : "little end first");
    }
    if (!ins_arcs) fprintf(o, "  none in a layout I know\n");
    fprintf(o, "\nSWAPS (native_swap.txt: a line \"wanted.mdl = given.mdl\" gives the game the other file; without that file nothing is changed)\n");
    for (int s = 0; s < ins_swaps; s++) if (ins_swap[s].what[0]) fprintf(o, "  %s: %s\n", ins_swap[s].n ? "done" : "waiting", ins_swap[s].what);
    fputs(ins_swap_bad, o);
    if (ins_swap_off) fprintf(o, "  switched off: the last run with them didn't end well (native_swap_off.txt)\n");
    else if (!ins_swaps && !ins_swap_bad[0]) fprintf(o, "  none\n");
    fprintf(o, "\nCHARACTERS (size, read in any run so far, bytes read in this run, name)\n");
    for (int a = 0; a < ins_arcs; a++) {
        int n = 0, *ix = malloc((size_t)ins_arc[a].n * sizeof *ix);
        if (!ix) break;
        for (int k = 0; k < ins_arc[a].n; k++) if (ins_who(ins_arc[a].names + ins_arc[a].f[k].name)) ix[n++] = k;
        ins_by = &ins_arc[a];
        qsort(ix, (size_t)n, sizeof *ix, ins_by_name);
        for (int j = 0; j < n; j++) {
            const InsFile *e = &ins_arc[a].f[ix[j]];
            fprintf(o, "  %9u  %3d%%  %9u  %s\n", e->size, e->size ? ins_ever(&ins_arc[a], e) : 0, e->bytes, ins_arc[a].names + e->name);
        }
        free(ix);
    }
    const char *pk = __atomic_load_n(&ins_pk, __ATOMIC_ACQUIRE);
    if (pk) fprintf(o, "\nPACKS (how two of them are built)\n%s", pk);
    fprintf(o, "\nFETCHED IN THIS RUN, IN ORDER (second, size, name; + = only read along with another file)\n");
    for (int i = 0; i < logs; i++) {
        if (ins_log[i].arc < 0) { fprintf(o, "  %5u s  ---------- a big 3D scene %s\n", ins_log[i].sec, ins_log[i].f ? "begins" : "ends"); continue; }
        const InsArc *a = &ins_arc[ins_log[i].arc];
        fprintf(o, "  %5u s %9u %s %s\n", ins_log[i].sec, a->f[ins_log[i].f].size, ins_log[i].start ? " " : "+", a->names + a->f[ins_log[i].f].name);
    }
    if (fclose(o) == 0) MoveFileExA(t, p, 1);
}
static unsigned long __stdcall ins_thread(void *arg)
{
    (void)arg;
    ins_write();
    Sleep(15000);                                         /* first let the game start in peace */
    SetThreadPriority(GetCurrentThread(), 0x00010000);    /* only when nothing else needs the PC or the disk */
    ins_packs();
    SetThreadPriority(GetCurrentThread(), 0x00020000);
    for (int had = -1;; Sleep(5000)) { int n = __atomic_load_n(&ins_logs, __ATOMIC_ACQUIRE); if (n != had) { had = n; ins_write(); } }
    return 0;
}

static void disc_init(const char *dir)
{
    char p[1400];
    size_t n;
    snprintf(disc_dir, sizeof disc_dir, "%s", dir);
    snprintf(p, sizeof p, "%s/sys/boot.bin", dir);
    uint8_t *boot = read_file(p, &n);
    if (!boot || n < 0x430) { free(boot); out("Disc: no sys/boot.bin, so no disc reads\n"); return; }
    static const char *sys[] = {"boot.bin", "bi2.bin", "apploader.img", "main.dol", "fst.bin"};
    uint64_t sys_off[] = {0, 0x440, 0x2440, (uint64_t)disc_be32(boot + 0x420) << 2, (uint64_t)disc_be32(boot + 0x424) << 2};
    for (int i = 0; i < 5; i++) {
        snprintf(p, sizeof p, "%s/sys/%s", dir, sys[i]);
        long sz = file_size(p);
        if (sz > 0) disc_add(sys_off[i], (uint32_t)sz, p);
    }
    free(boot);
    snprintf(p, sizeof p, "%s/sys/fst.bin", dir);
    uint8_t *fst = read_file(p, &n);
    if (!fst || n < 12) { free(fst); return; }
    uint32_t count = disc_be32(fst + 8);
    if ((uint64_t)count * 12 > n) count = (uint32_t)(n / 12);
    const char *names = (const char *)fst + count * 12;
    char path[1024];
    size_t len[64];
    uint32_t ends[64];
    int depth = 0;
    size_t pl = (size_t)snprintf(path, sizeof path, "%s/files", dir);
    for (uint32_t i = 1; i < count; i++) {
        while (depth && i >= ends[depth - 1]) { depth--; pl = len[depth]; path[pl] = 0; }
        const uint8_t *e = fst + i * 12;
        uint32_t name_off = disc_be32(e) & 0xFFFFFFu;
        const char *name = (count * 12 + name_off < n) ? names + name_off : "?";
        if (e[0] & 1) {                                   /* folder */
            if (depth == 64) continue;
            len[depth] = pl;
            ends[depth] = disc_be32(e + 8);
            depth++;
            pl += (size_t)snprintf(path + pl, sizeof path - pl, "/%s", name);
            if (pl >= sizeof path) pl = sizeof path - 1;
        } else {
            char full[1400];
            snprintf(full, sizeof full, "%s/%s", path, name);
            disc_add((uint64_t)disc_be32(e + 4) << 2, disc_be32(e + 8), full);
        }
    }
    free(fst);
    qsort(disc, (size_t)disc_n, sizeof *disc, disc_cmp);
    out("Disc: %d files mapped from %s\n", disc_n, dir);
    un_load();
    ins_load();
    int files;
    un_write(&files);                                     /* the names are there from the start */
}

/* Which parts of the disc the game has read (32 KB blocks): new ones mean new content. */
static uint8_t disc_seen[(1u << 18) / 8];
static unsigned long long disc_new_bytes;

/* The game's own words: "Wii Remote" becomes "Controller" wherever it is read from the disc,
   as plain letters or as 2-byte letters either way round. Both are 10 letters long, so no
   text moves. (Packed text isn't seen: then nothing changes.) */
static unsigned long long txt_fixed;
static void txt_fix(uint8_t *m, size_t n)
{
    static const char *const from[3] = {"Wii Remote", "Wii remote", "WII REMOTE"}, *const to[3] = {"Controller", "controller", "CONTROLLER"};
    for (int w = 0; w < 3; w++)
        for (int kind = 0; kind < 3; kind++) {                /* 0 plain, 1 two bytes high first, 2 low first */
            uint8_t a[20], b[20];
            size_t k = 0;
            for (int i = 0; i < 10; i++) {
                if (kind == 1) { a[k] = 0; b[k++] = 0; }
                a[k] = (uint8_t)from[w][i]; b[k++] = (uint8_t)to[w][i];
                if (kind == 2) { a[k] = 0; b[k++] = 0; }
            }
            for (uint8_t *q = m, *e = m + n; (q = (uint8_t *)ins_mem(q, (size_t)(e - q), a, k)); q += k) { memcpy(q, b, k); txt_fixed++; }
        }
}
/* Copy len bytes from disc position off to the game's memory at dst. */
static void disc_read(uint32_t dst, uint32_t len, uint64_t off)
{
    for (uint64_t b = off >> 15; len && b <= (off + len - 1) >> 15 && b < (1u << 18); b++)
        if (!(disc_seen[b >> 3] & (1u << (b & 7)))) { disc_seen[b >> 3] |= (uint8_t)(1u << (b & 7)); disc_new_bytes += 32768; }
    uint8_t *m = mem_ptr(dst);
    uint32_t p = dst & 0x3FFFFFFFu;
    uint32_t room = p < MEM1_SIZE ? MEM1_SIZE - p : (0x10000000u + MEM2_SIZE) - p;
    if (len > room) len = room;
    memset(m, 0, len);
    disc_reads++;
    disc_bytes += len;
    uint32_t got = 0;
    for (int i = 0; i < disc_n; i++) {
        DiscPiece *d = &disc[i];
        if (d->off >= off + len || d->off + d->size <= off) continue;
        uint64_t from = d->off > off ? d->off : off;
        uint64_t to = d->off + d->size < off + len ? d->off + d->size : off + len;
        un_seen(i, from, to);
        FILE *f = fopen(d->path, "rb");
        if (!f) { ios_note("disc file missing: %s", d->path); continue; }
        _fseeki64(f, (long long)(from - d->off), SEEK_SET);
        got += (uint32_t)fread(m + (from - off), 1, (size_t)(to - from), f);
        fclose(f);
        ins_seen(i, from - d->off, to - d->off, m + (from - off));
    }
    if (got) txt_fix(m, len);
    if (!got && len && disc_misses++ < 5)
        ios_note("disc read at %llX (%u bytes) that no file covers", (unsigned long long)off, len);
}

/* The disc drive's commands (sent as ioctls to /dev/di). 1 = OK. */
static int32_t di_ioctl(uint32_t cmd, uint32_t in, uint32_t out_, uint32_t out_len)
{
    uint32_t i1 = in ? MEM_READ32((in | 0x80000000u) + 4) : 0, i2 = in ? MEM_READ32((in | 0x80000000u) + 8) : 0;
    uint32_t o = out_ | 0x80000000u;
    switch (cmd) {
    case 0x71: case 0x8D:                                 /* read (partition / raw) */
        if (out_) disc_read(o, i1 < out_len || !out_len ? i1 : out_len, (uint64_t)i2 << 2);
        ios_note("disc: read (command %X)", cmd);
        return 1;
    case 0x70:                                            /* read the disc's ID */
        if (out_) { disc_read(o, 0x20, 0); memcpy(mem1, mem_ptr(o), 0x20); }
        ios_note("disc: read disc ID");
        return 1;
    case 0x88:                                            /* cover status: closed, disc in */
        if (out_) MEM_WRITE32(o, 2);
        ios_note("disc: cover status");
        return 1;
    case 0x12: case 0x7A: case 0xE0: case 0x95: case 0x96:  /* inquiry / registers / last error: all clear */
        if (out_) for (uint32_t k = 0; k < (out_len ? out_len : 4) && k < 0x20; k += 4) MEM_WRITE32(o + k, 0);
        ios_note("disc: command %X -> all clear", cmd);
        return 1;
    }
    ios_note("disc: command %X -> OK", cmd);
    return 1;
}

/* ES (titles and tickets): tell the game who it is. A disc game's title ID is
   00010000 followed by its 4-letter game ID. */
static void es_ioctlv(uint32_t n, uint32_t nin, uint32_t nio, uint32_t vec)
{
    uint32_t id = (uint32_t)mem1[0] << 24 | (uint32_t)mem1[1] << 16 | (uint32_t)mem1[2] << 8 | mem1[3];
    if (!nio || nin > 8 || nio > 8) return;
    uint32_t out_a = MEM_READ32(vec + 8 * nin) | 0x80000000u, out_n = MEM_READ32(vec + 8 * nin + 4);
    if (n == 0x20 && out_n >= 8) { MEM_WRITE32(out_a, 0x00010000u); MEM_WRITE32(out_a + 4, id); }
    if (n == 0x1D && out_n >= 30) {                      /* the game's own folder in the Wii's memory */
        uint32_t in_a = nin ? (MEM_READ32(vec) | 0x80000000u) : 0;
        uint32_t hi = in_a ? MEM_READ32(in_a) : 0x00010000u, lo = in_a ? MEM_READ32(in_a + 4) : id;
        char path[32];
        snprintf(path, sizeof path, "/title/%08x/%08x/data", hi, lo);
        for (int i = 0; i < 30; i++) MEM_WRITE8(out_a + (uint32_t)i, (uint8_t)path[i]);
    }
    if (n == 0x16 && nio >= 2) MEM_WRITE32(MEM_READ32(vec + 8 * (nin + 1)) | 0x80000000u, 0);   /* no play limits */
}

static void ios_reply(uint32_t phys, uint32_t cmd, int32_t res)
{
    uint32_t a = phys | 0x80000000u;
    MEM_WRITE32(a + 4, (uint32_t)res);
    MEM_WRITE32(a, 8);                                    /* "this is a reply" */
    MEM_WRITE32(a + 8, cmd);
    if (ipc_rep_n < 64) { ipc_rep_at[ipc_rep_n] = tb_now() + IPC_LATENCY; ipc_rep[ipc_rep_n++] = phys; }
}

/* ------------------------------------------------------------ Bluetooth
   /dev/usb/oh1/57e/305 is the Wii's Bluetooth chip, which the Wii Remotes
   connect to. The game sends it commands (HCI) and leaves reads waiting for
   its answers ("events") and for data from remotes ("ACL" packets). Here the
   chip answers like a real one, and one virtual Wii Remote connects to it. */

#define BT_MAX 260
typedef struct { uint32_t req, buf, size; } BtRead;
static uint8_t bt_ev[64][BT_MAX], bt_acl[64][BT_MAX];
static int bt_ev_len[64], bt_acl_len[64];
static unsigned bt_ev_n, bt_acl_n;
static BtRead bt_wait[16], bt_bulk[16];                 /* reads waiting: events / remote data */
static unsigned bt_wait_n, bt_bulk_n;
static unsigned long long bt_cmds, bt_events, bt_acl_in, bt_acl_out;

static void bt_queue(uint8_t q[][BT_MAX], int *lens, unsigned *n, const uint8_t *p, int len)
{
    if (*n < 64 && len <= BT_MAX) { memcpy(q[*n], p, (size_t)len); lens[(*n)++] = len; }
}
static void bt_event(const uint8_t *e, int len) { bt_queue(bt_ev, bt_ev_len, &bt_ev_n, e, len); }

static void bt_ev_params(uint8_t code, const uint8_t *p, int n)
{
    uint8_t e[BT_MAX] = {code, (uint8_t)n};
    memcpy(e + 2, p, (size_t)n);
    bt_event(e, 2 + n);
}

static void bt_done(uint16_t op, const uint8_t *ret, int n)         /* "Command Complete" */
{
    uint8_t e[BT_MAX] = {0x0E, (uint8_t)(3 + n), 1, (uint8_t)op, (uint8_t)(op >> 8)};
    memcpy(e + 5, ret, (size_t)n);
    bt_event(e, 5 + n);
}

static void bt_status_is(uint16_t op, uint8_t status)              /* "Command Status": started, or an error */
{
    uint8_t e[6] = {0x0F, 4, status, 1, (uint8_t)op, (uint8_t)(op >> 8)};
    bt_event(e, 6);
}
static void bt_status(uint16_t op) { bt_status_is(op, 0); }

/* ---- the virtual Wii Remote */
#define WM_DEVS 2                                         /* player 1 and player 2 */
#define WM_HANDLE (0x0100 + wm_cur)
static const uint8_t wm_bds[WM_DEVS][6] = {{0x79, 0x19, 0x02, 0x5B, 0x1D, 0x00}, {0x7A, 0x19, 0x02, 0x5B, 0x1D, 0x00}};   /* addresses, as HCI sends them */
#define wm_bd (wm_bds[wm_cur])
static const uint8_t wm_key[16] = {0x4C, 0x53, 0x44, 0x50, 0x43, 0x2D, 0x77, 0x69,   /* pairing key */
                                   0x69, 0x6D, 0x6F, 0x74, 0x65, 0x2D, 0x30, 0x31};
/* ---- two virtual Wii Remotes, one per player (from the TFU2 port; several players by Wastelander121).
   Everything one remote has of its own is in WmDev; wm_cur says which one the code works on.
   It is per thread: every other thread (drawing, sound) always sees player 1. */
typedef struct {
    int wm_state, wm_hang_reason, wm_asking[2], wm_link_fails, wm_reopens, wm_silent_relinks, wm_cfg_in[2], wm_cfg_out[2];
    int wm_cont, wm_reporting, wm_ir_clock, wm_ir_on, wm_speaker, wm_rumble, wm_spk_mute, wm_ptr_vis, wm_ext;
    int ext_nonzero_key, ext_tabs, wm_swing_kind, wm_swing_dir, wm_pose_rest, wm_pose_now, wm_ask_rtx;
    uint64_t wm_when, wm_link_at, wm_ask_at, wm_hang_at, wm_retry_at, wm_ask_conn_at, wm_cfg_at[2], wm_next_report, wm_conn_at;
    uint64_t nc_swing_t0, wm_swing_t0, wm_open_at;
    unsigned long long wm_out_reports, wm_out0;
    uint16_t wm_host_cid[2], wm_cid[2], wm_sent_buttons, wm_buttons;
    uint8_t wm_sig_id, wm_mode, wm_leds, wm_ir_reg[0x40], wm_spk_reg[16], ext_reg[256], nc_x, nc_y, nc_cz, ext_ft[8], ext_sb[8], wm_ask_id;
    float wm_ptr_x, wm_ptr_y;
    /* this game's own */
    uint64_t shake_until, gest_t, mv_t0;                  /* saber locks: shaken until; gestures handed over at; a Force move's start */
    uint32_t gest_pending;                                /* bit n: gesture n at the next look */
    int swq_kind, swq_dir;                                /* a strike pressed while the last one still runs: next */
    uint64_t swq_t;
    int mv_now, mv_done, mv_kind, mv_dir, mvq, mvq_kind, mvq_dir, mv_turn, swing_combo;
    uint64_t mvq_t;
} WmDev;
static WmDev wm_dev[WM_DEVS] = {[0 ... WM_DEVS - 1] = {.wm_cid = {0x0040, 0x0041}, .wm_sig_id = 1, .wm_mode = 0x30,
                                                       .wm_sent_buttons = 0xFFFF, .wm_ext = 1, .nc_x = 0x80, .nc_y = 0x80}};
static _Thread_local int wm_cur;                          /* 0 = player 1 */
/* Players (as in the TFU2 port). Player 1 is whatever is used first: a controller's button, or a key or click in the
   game window. While nobody else has joined, player 1 changes between keyboard and controller at any time: whichever
   is used next (but not from one controller to another). A controller gone for 2 s gives its player up. Player 2 joins
   whenever they like: a controller with Back + Start together, the keyboard and mouse with left click + Space
   together; its own Wii Remote connects then. Devices: 0-3 the Xbox-type slots, 4 the PlayStation / Switch controller
   read directly, 5 the keyboard and mouse. */
static volatile int ply_dev[WM_DEVS] = {-1, -1};
#define wm_state (wm_dev[wm_cur].wm_state)
#define wm_hang_reason (wm_dev[wm_cur].wm_hang_reason)
#define wm_asking (wm_dev[wm_cur].wm_asking)
#define wm_link_fails (wm_dev[wm_cur].wm_link_fails)
#define wm_reopens (wm_dev[wm_cur].wm_reopens)
#define wm_silent_relinks (wm_dev[wm_cur].wm_silent_relinks)
#define wm_cfg_in (wm_dev[wm_cur].wm_cfg_in)
#define wm_cfg_out (wm_dev[wm_cur].wm_cfg_out)
#define wm_cont (wm_dev[wm_cur].wm_cont)
#define wm_reporting (wm_dev[wm_cur].wm_reporting)
#define wm_ir_clock (wm_dev[wm_cur].wm_ir_clock)
#define wm_ir_on (wm_dev[wm_cur].wm_ir_on)
#define wm_speaker (wm_dev[wm_cur].wm_speaker)
#define wm_rumble (wm_dev[wm_cur].wm_rumble)
#define wm_spk_mute (wm_dev[wm_cur].wm_spk_mute)
#define wm_ptr_vis (wm_dev[wm_cur].wm_ptr_vis)
#define wm_ext (wm_dev[wm_cur].wm_ext)
#define ext_nonzero_key (wm_dev[wm_cur].ext_nonzero_key)
#define ext_tabs (wm_dev[wm_cur].ext_tabs)
#define wm_swing_kind (wm_dev[wm_cur].wm_swing_kind)
#define wm_swing_dir (wm_dev[wm_cur].wm_swing_dir)
#define wm_pose_rest (wm_dev[wm_cur].wm_pose_rest)
#define wm_pose_now (wm_dev[wm_cur].wm_pose_now)
#define wm_ask_rtx (wm_dev[wm_cur].wm_ask_rtx)
#define wm_when (wm_dev[wm_cur].wm_when)
#define wm_link_at (wm_dev[wm_cur].wm_link_at)
#define wm_ask_at (wm_dev[wm_cur].wm_ask_at)
#define wm_hang_at (wm_dev[wm_cur].wm_hang_at)
#define wm_retry_at (wm_dev[wm_cur].wm_retry_at)
#define wm_ask_conn_at (wm_dev[wm_cur].wm_ask_conn_at)
#define wm_cfg_at (wm_dev[wm_cur].wm_cfg_at)
#define wm_next_report (wm_dev[wm_cur].wm_next_report)
#define wm_conn_at (wm_dev[wm_cur].wm_conn_at)
#define nc_swing_t0 (wm_dev[wm_cur].nc_swing_t0)
#define wm_swing_t0 (wm_dev[wm_cur].wm_swing_t0)
#define wm_open_at (wm_dev[wm_cur].wm_open_at)
#define wm_out_reports (wm_dev[wm_cur].wm_out_reports)
#define wm_out0 (wm_dev[wm_cur].wm_out0)
#define wm_host_cid (wm_dev[wm_cur].wm_host_cid)
#define wm_cid (wm_dev[wm_cur].wm_cid)
#define wm_sent_buttons (wm_dev[wm_cur].wm_sent_buttons)
#define wm_buttons (wm_dev[wm_cur].wm_buttons)
#define wm_sig_id (wm_dev[wm_cur].wm_sig_id)
#define wm_mode (wm_dev[wm_cur].wm_mode)
#define wm_leds (wm_dev[wm_cur].wm_leds)
#define wm_ir_reg (wm_dev[wm_cur].wm_ir_reg)
#define wm_spk_reg (wm_dev[wm_cur].wm_spk_reg)
#define ext_reg (wm_dev[wm_cur].ext_reg)
#define nc_x (wm_dev[wm_cur].nc_x)
#define nc_y (wm_dev[wm_cur].nc_y)
#define nc_cz (wm_dev[wm_cur].nc_cz)
#define ext_ft (wm_dev[wm_cur].ext_ft)
#define ext_sb (wm_dev[wm_cur].ext_sb)
#define wm_ask_id (wm_dev[wm_cur].wm_ask_id)
#define wm_ptr_x (wm_dev[wm_cur].wm_ptr_x)
#define wm_ptr_y (wm_dev[wm_cur].wm_ptr_y)
#define shake_until (wm_dev[wm_cur].shake_until)
#define gest_t (wm_dev[wm_cur].gest_t)
#define gest_pending (wm_dev[wm_cur].gest_pending)
#define mv_now (wm_dev[wm_cur].mv_now)
#define mv_done (wm_dev[wm_cur].mv_done)
#define mv_kind (wm_dev[wm_cur].mv_kind)
#define mv_dir (wm_dev[wm_cur].mv_dir)
#define mv_t0 (wm_dev[wm_cur].mv_t0)
#define swing_combo (wm_dev[wm_cur].swing_combo)
static int wm_scan;                                       /* host listens for remotes */
static uint64_t wm_pre_until;                             /* replaying a saved step's tries before its last one: until then */
static unsigned long long wm_hangups, wm_closes;
static unsigned long long wm_refused;
static unsigned long long wm_conn_asks;                   /* times the remote asked to connect */
static unsigned long long wm_relinks;                     /* times the remote gave up and connected again from scratch */
static unsigned long long wm_reports, wm_user_presses, wm_auto_presses;
static char wm_auto_worked[640];
/* The same list, but each step also with the tries that didn't work just before it ("down > B > A"):
   those may still have moved a menu cursor, so a replay makes them too, in the same order. */
static char wm_auto_full[16384];
static uint64_t wm_auto_round, wm_auto_round_now;        /* how long one round of tries takes */                         /* the buttons that made the game move on, in order */
static uint64_t g_idle_since;                     /* when the game last ran new code (show_status sets it) */

static void wm_l2cap(uint16_t cid, const uint8_t *p, int n)        /* one ACL packet to the host */
{
    uint8_t a[BT_MAX];
    if (n + 8 > BT_MAX) return;
    a[0] = WM_HANDLE & 0xFF; a[1] = (uint8_t)(((WM_HANDLE >> 8) & 0x0F) | 0x20);
    a[2] = (uint8_t)(n + 4); a[3] = (uint8_t)((n + 4) >> 8);
    a[4] = (uint8_t)n; a[5] = (uint8_t)(n >> 8); a[6] = (uint8_t)cid; a[7] = (uint8_t)(cid >> 8);
    memcpy(a + 8, p, (size_t)n);
    bt_queue(bt_acl, bt_acl_len, &bt_acl_n, a, n + 8);
}

static void wm_sig(uint8_t code, uint8_t id, const uint8_t *d, int n)  /* L2CAP signalling (CID 1) */
{
    uint8_t p[64] = {code, id, (uint8_t)n, 0};
    memcpy(p + 4, d, (size_t)n);
    wm_l2cap(0x0001, p, 4 + n);
}

static int wm_chan(uint16_t our_cid) { return our_cid == wm_cid[0] ? 0 : our_cid == wm_cid[1] ? 1 : -1; }
static int wm_open(int i) { return wm_host_cid[i] && wm_cfg_in[i] && wm_cfg_out[i]; }

static void wm_config_req(int i)
{
    uint8_t d[8] = {(uint8_t)wm_host_cid[i], (uint8_t)(wm_host_cid[i] >> 8), 0, 0, 0x01, 2, 0xB9, 0x00};  /* MTU 185 */
    wm_sig(0x04, wm_sig_id++, d, 8);
    wm_cfg_at[i] = tb_now();
}

/* The first messages both ways after a connection (game reports, and the remote's answers 20/21/22),
   to compare a connection the game keeps with one it hangs up. The one hung up first is kept too. */
#define WM_SEQ_MAX 40
typedef struct { uint8_t from_game, b[6]; uint64_t t; } WmSeq;
static WmSeq wm_seq[WM_SEQ_MAX], wm_seq_hung[WM_SEQ_MAX];
static unsigned wm_seq_n, wm_seq_hung_n;
static uint64_t wm_seq_at, wm_seq_hung_at;
/* While a new connection is quiet (the game sent the remote nothing for 3 s, in its first 60 s): what the
   CPU was doing. Busy in game code = the game is loading and its remote code doesn't get a turn; interrupts
   off = answers can't reach it. Kept from the connection the game hung up first. */
static struct { uint32_t fn; unsigned long long n; } wm_quiet_fn[128];
static unsigned long long wm_quiet_samples, wm_quiet_ee_off;
static uint64_t wm_last_out_at;
static int wm_quiet_frozen;
static int wm_quiet_now(void)
{
    uint64_t now = tb_now(), T = 60750000u;
    return !wm_quiet_frozen && wm_state == 2 && wm_conn_at && now - wm_conn_at < 60 * T && now - wm_last_out_at > 3 * T;
}
static void wm_quiet_state(void);                         /* (below: what everything waits for, once per silence) */
static void wm_quiet_sample(uint32_t fn, int ee_on)
{
    wm_quiet_samples++;
    wm_quiet_state();
    if (!ee_on) wm_quiet_ee_off++;
    if (!fn) return;
    uint32_t h = (fn >> 2) * 2654435761u >> 25;
    for (int k = 0; k < 128; k++, h = (h + 1) & 127)
        if (wm_quiet_fn[h].fn == fn || !wm_quiet_fn[h].fn) { wm_quiet_fn[h].fn = fn; wm_quiet_fn[h].n++; return; }
}
static void wm_seq_add(int from_game, const uint8_t *p, int n)
{
    if (wm_seq_n >= WM_SEQ_MAX) return;
    WmSeq *e = &wm_seq[wm_seq_n++];
    memset(e, 0, sizeof *e);
    e->from_game = (uint8_t)from_game;
    memcpy(e->b, p, (size_t)(n < 6 ? n : 6));
    e->t = tb_now();
}
/* The remote's last answers to the game (status 20, memory 21, acknowledgement 22), and whether
   they really went out: for the notes when the game hangs up. */
static uint8_t wm_rlog[8][6];
static uint64_t wm_rlog_t[8];
static unsigned wm_rlog_n;
static unsigned long long wm_replies_lost;
static void wm_hid(const uint8_t *p, int n)                          /* input report to the host */
{
    uint8_t b[32] = {0xA1};
    memcpy(b + 1, p, (size_t)n);
    int sent = wm_open(1) && bt_acl_n < 64;              /* (the queue keeps at most 64 packets) */
    if (p[0] >= 0x20 && p[0] <= 0x22) {
        unsigned k = wm_rlog_n < 8 ? wm_rlog_n++ : (memmove(wm_rlog, wm_rlog + 1, 7 * sizeof wm_rlog[0]),
                                                    memmove(wm_rlog_t, wm_rlog_t + 1, 7 * sizeof wm_rlog_t[0]), 7u);
        wm_seq_add(0, p, n);
        memcpy(wm_rlog[k], p, 5);
        wm_rlog[k][5] = (uint8_t)sent;
        wm_rlog_t[k] = tb_now();
        if (!sent) wm_replies_lost++;
    }
    if (wm_open(1)) wm_l2cap(wm_host_cid[1], b, n + 1);
}

/* ---- the controller's own speaker: the game sends it small sound pieces (report 18), 4-bit
   Yamaha ADPCM or 8-bit PCM, set up in registers A20001-A20007. They are decoded here and mixed
   into the PC sound. */
static int16_t spk_ring[1 << 15];
static uint32_t spk_w, spk_r;                             /* write and read positions (free-running) */
static int32_t spk_pred, spk_step = 127;
static unsigned long long spk_pieces;
static void spk_reset(void) { spk_pred = 0; spk_step = 127; }
static void spk_put(int32_t v)
{
    if (spk_w - spk_r >= (1u << 15)) spk_r++;             /* too much waiting: drop the oldest */
    spk_ring[spk_w++ & ((1u << 15) - 1)] = (int16_t)v;
}
static void spk_nibble(int nib)
{
    static const int diff[16] = {1, 3, 5, 7, 9, 11, 13, 15, -1, -3, -5, -7, -9, -11, -13, -15};
    static const int scale[16] = {230, 230, 230, 230, 307, 409, 512, 614, 230, 230, 230, 230, 307, 409, 512, 614};
    spk_pred += spk_step * diff[nib] / 8;
    if (spk_pred > 32767) spk_pred = 32767; else if (spk_pred < -32768) spk_pred = -32768;
    spk_step = spk_step * scale[nib] >> 8;
    if (spk_step < 127) spk_step = 127; else if (spk_step > 24576) spk_step = 24576;
    spk_put(spk_pred);
}
static void spk_feed(const uint8_t *d, int len)          /* one report 18: its sound bytes */
{
    if (wm_cur) return;                                   /* (player 2's speaker: player 1's is the one you hear) */
    spk_pieces++;
    for (int i = 0; i < len; i++) {
        if (wm_spk_reg[2] == 0x40) spk_put((int8_t)d[i] * 256);    /* 8-bit PCM */
        else { spk_nibble(d[i] >> 4); spk_nibble(d[i] & 15); }    /* 4-bit ADPCM, high half first */
    }
}
static uint32_t spk_rate(void)                            /* samples per second */
{
    uint32_t v = (uint32_t)wm_spk_reg[3] | (uint32_t)wm_spk_reg[4] << 8;
    if (!v) return 0;
    return (wm_spk_reg[2] == 0x40 ? 12000000u : 6000000u) / v;
}
static unsigned long long wm_ptr_reports;

/* What the remote's camera sees: the sensor bar's two lights. The picture is mirrored
   (point right and the lights move left), and they sit 200 dots apart. */
static void wm_ir_fill(uint8_t *d, int n)
{
    memset(d, 0xFF, (size_t)n);
    if (!wm_ir_on || !wm_ptr_vis || (n != 10 && n != 12)) return;
    /* measured in this game's menus: its hand is in the middle of the picture at 512, 280 and at the edges 225 dots away.
       So its fingertip is exactly where the mouse is, and every corner can be reached. */
    int cx = 512 - (int)(wm_ptr_x * 225.f), cy = 280 + (int)(wm_ptr_y * 226.f);
    int x[2] = {cx - 100, cx + 100}, y[2] = {cy, cy};
    for (int i = 0; i < 2; i++)
        if (x[i] < 0 || x[i] > 1023 || y[i] < 0 || y[i] > 767) { x[i] = 0x3FF; y[i] = 0x3FF; }
    if (n == 10) {                                       /* basic: two lights in 5 bytes */
        d[0] = (uint8_t)x[0]; d[1] = (uint8_t)y[0];
        d[2] = (uint8_t)((y[0] >> 8 & 3) << 6 | (x[0] >> 8 & 3) << 4 | (y[1] >> 8 & 3) << 2 | (x[1] >> 8 & 3));
        d[3] = (uint8_t)x[1]; d[4] = (uint8_t)y[1];
    } else                                               /* extended: 3 bytes a light, with its size */
        for (int i = 0; i < 2; i++) {
            d[3 * i] = (uint8_t)x[i]; d[3 * i + 1] = (uint8_t)y[i];
            d[3 * i + 2] = (uint8_t)((y[i] >> 8 & 3) << 6 | (x[i] >> 8 & 3) << 4 | (x[i] == 0x3FF ? 15 : 3));
        }
    wm_ptr_reports++;
}
static char wm_last_tried[48];                            /* what the presser tried last */
static uint8_t wm_log[24][8];                            /* the last messages from the game, newest last */
static uint64_t wm_log_t[24];
static unsigned long long wm_hang_cmds, wm_hang_events, wm_hang_asks;   /* counts at the last hang-up */
static unsigned wm_log_n;

/* ---- the Nunchuk, plugged into the remote. Its registers live at A40000-A400FF. */
static unsigned long long nc_swings;
static void nc_accel(uint8_t out[3])
{
    int v[3] = {0x80, 0x80, 0xB3};                        /* lying still: 1 g on z */
    uint64_t t = nc_swing_t0 ? tb_now() - nc_swing_t0 : 0, len = 60750000u / 4u;
    if (nc_swing_t0 && t < len) {
        int a = (int)(sin((double)t / (double)len * 6.283185307) * 110.0);
        v[0] += a / 3; v[1] += a; v[2] -= a * 2 / 3;
    }
    for (int i = 0; i < 3; i++) out[i] = (uint8_t)(v[i] < 0 ? 0 : v[i] > 255 ? 255 : v[i]);
}
static unsigned long long ext_key_writes;

static void ext_init(void)
{
    static const uint8_t cal[14] = {0x80, 0x80, 0x80, 0x00, 0xB3, 0xB3, 0xB3, 0x00,   /* motion: zero, 1 g */
                                    0xE0, 0x20, 0x80, 0xE0, 0x20, 0x80};              /* stick: max, min, centre */
    memset(ext_reg, 0, sizeof ext_reg);
    for (int c = 0; c < 2; c++) {
        uint8_t *q = ext_reg + 0x20 + 16 * c, sum = 0;
        memcpy(q, cal, 14);
        for (int i = 0; i < 14; i++) sum = (uint8_t)(sum + cal[i]);
        q[14] = (uint8_t)(sum + 0x55); q[15] = (uint8_t)(q[14] + 0x55);
    }
    static const uint8_t id[6] = {0x00, 0x00, 0xA4, 0x20, 0x00, 0x00};               /* "I'm a add-on" */
    memcpy(ext_reg + 0xFA, id, 6);
}

/* Old-style set-up (0xAA at F0) scrambles everything the Nunchuk sends, with a key the
   game writes to 40-4F. Per byte: sent = (x - ft[a % 8]) ^ sb[a % 8], a = the byte's address.
   ft/sb come from the key through fixed tables. The game's own Wii Remote library holds the
   same tables (it needs them to unscramble), so they are looked up in the game's memory by
   their first bytes, and checked: they must rebuild the exact key the game wrote. */
static int enc_search = -1, enc_idx = -1;                /* -1 not looked yet; enc_search 1 = all found */
static uint32_t enc_ans, enc_ks, enc_sbox[8];            /* where the tables are in memory 1 */

static uint32_t mem1_find(const uint8_t *fp, int n, uint32_t from)
{
    for (uint32_t i = from; i + (uint32_t)n <= MEM1_SIZE; i++)
        if (mem1[i] == fp[0] && !memcmp(mem1 + i, fp, (size_t)n)) return i;
    return 0xFFFFFFFFu;
}

static void enc_find_tables(void)
{
    static const uint8_t ans0[4] = {0xA8, 0x77, 0xA6, 0xE0}, ans1[4] = {0x5A, 0x35, 0x85, 0xE2};
    static const uint8_t ks[4] = {0x70, 0x51, 0x03, 0x86};
    static const uint8_t rows[8][4] = {
        {0x01, 0xA0, 0xA9, 0x62}, {0x4C, 0x4D, 0x72, 0x07}, {0xB9, 0xDA, 0x38, 0x0C}, {0xC0, 0x00, 0x30, 0xF6},
        {0x7C, 0xE3, 0x81, 0x73}, {0x28, 0xB7, 0x20, 0xD7}, {0xC3, 0x82, 0x9A, 0xA4}, {0x96, 0xAD, 0xDA, 0x1F}};
    enc_search = 0;
    for (uint32_t at = 0; (at = mem1_find(ans0, 4, at)) != 0xFFFFFFFFu; at++)
        if (at + 42 <= MEM1_SIZE && !memcmp(mem1 + at + 6, ans1, 4)) { enc_ans = at; break; }
    if (!enc_ans) return;
    enc_ks = mem1_find(ks, 4, 0);
    if (enc_ks == 0xFFFFFFFFu || enc_ks + 256 > MEM1_SIZE) return;
    for (uint32_t at = 0; (at = mem1_find(rows[0], 4, at)) != 0xFFFFFFFFu; at++) {   /* 8 rows in a row */
        int r = 1;
        while (r < 8 && at + 256u * (uint32_t)r + 4 <= MEM1_SIZE && !memcmp(mem1 + at + 256u * (uint32_t)r, rows[r], 4)) r++;
        if (r == 8 && at + 2048 <= MEM1_SIZE) { for (r = 0; r < 8; r++) enc_sbox[r] = at + 256u * (uint32_t)r; enc_search = 1; return; }
    }
    for (int r = 0; r < 8; r++) {                        /* or each row on its own */
        uint32_t at = mem1_find(rows[r], 4, 0);
        if (at == 0xFFFFFFFFu || at + 256 > MEM1_SIZE) return;
        enc_sbox[r] = at;
    }
    enc_search = 1;
}

static uint8_t rotr8(uint8_t v, uint8_t n) { n &= 7; return (uint8_t)(n ? (v >> n) | (v << (8 - n)) : v); }

static void ext_key_update(void)                         /* the game wrote (part of) its key */
{
    uint8_t rnd[10], key[6], t[10], k[6];
    ext_tabs = 0;
    enc_idx = -1;
    for (int i = 0; i < 10; i++) rnd[9 - i] = ext_reg[0x40 + i];         /* both parts are reversed */
    for (int i = 0; i < 6; i++) key[5 - i] = ext_reg[0x4A + i];
    if (enc_search < 0) enc_find_tables();
    if (enc_search != 1) return;
    const uint8_t *ks = mem1 + enc_ks;
    for (int i = 0; i < 10; i++) t[i] = ks[rnd[i]];
    for (int idx = 0; idx < 7; idx++) {
        const uint8_t *a = mem1 + enc_ans + 6 * idx;
        k[0] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[0] ^ t[5]), t[2]) - t[9]) ^ t[4]);
        k[1] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[1] ^ t[1]), t[0]) - t[5]) ^ t[7]);
        k[2] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[2] ^ t[6]), t[8]) - t[2]) ^ t[0]);
        k[3] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[3] ^ t[4]), t[7]) - t[3]) ^ t[2]);
        k[4] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[4] ^ t[1]), t[6]) - t[3]) ^ t[4]);
        k[5] = (uint8_t)((uint8_t)(rotr8((uint8_t)(a[5] ^ t[7]), t[8]) - t[5]) ^ t[9]);
        if (memcmp(k, key, 6)) continue;
        const uint8_t *A = mem1 + enc_sbox[idx], *B = mem1 + enc_sbox[idx + 1];
        static const uint8_t fa[8] = {4, 2, 5, 0, 1, 3, 10, 11}, fb[8] = {3, 5, 7, 2, 4, 9, 6, 8};   /* <10 key, else rand */
        static const uint8_t sa[8] = {0, 5, 3, 2, 4, 1, 13, 12}, sbi[8] = {1, 4, 0, 9, 7, 8, 5, 6};
        for (int i = 0; i < 8; i++) {
            /* ft: a[] uses key[0..5] for the first 6, then rand0 / rand1; b[] always uses rand */
            uint8_t xa = i < 6 ? key[fa[i]] : rnd[fa[i] - 10];
            ext_ft[i] = (uint8_t)(A[xa] ^ B[rnd[fb[i]]]);
            uint8_t ya = i < 6 ? key[sa[i]] : rnd[sa[i] - 10];
            ext_sb[i] = (uint8_t)(A[ya] ^ B[rnd[sbi[i]]]);
        }
        enc_idx = idx;
        ext_tabs = 1;
        return;
    }
}

static uint8_t ext_out(uint8_t x, uint32_t addr)
{
    if (ext_reg[0xF0] != 0xAA) return x;                 /* new style: plain */
    unsigned i = addr & 7;
    if (ext_tabs) return (uint8_t)((uint8_t)(x - ext_ft[i]) ^ ext_sb[i]);
    return (uint8_t)((uint8_t)(x - 0x97) ^ 0x97);        /* all-zero key */
}

static void ext_data(uint8_t *q, int n)                  /* the 6 Nunchuk bytes inside a data report */
{
    uint8_t b[6] = {nc_x, nc_y, 0x80, 0x80, 0xB3, (uint8_t)(0x03 & ~nc_cz)};   /* buttons: 0 = held */
    nc_accel(b + 2);
    for (int i = 0; i < n; i++) q[i] = ext_out(i < 6 ? b[i] : 0x00, (uint32_t)i);
}

static void wm_ack(uint8_t report, uint8_t err)
{
    uint8_t r[5] = {0x22, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons, report, err};
    wm_hid(r, 5);
}

static void wm_status_report(void)
{
    uint8_t r[7] = {0x20, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons,
                    (uint8_t)(wm_leds << 4 | (wm_ir_on ? 0x08 : 0) | (wm_speaker ? 0x04 : 0) | (wm_ext ? 0x02 : 0)),
                    0, 0, 0xC0};                         /* 08 camera on, 04 speaker on, 02 extension in */
    wm_hid(r, 7);
}

/* the remote's own memory: accelerometer calibration at 0x16 and again at 0x20 */
static uint8_t wm_eeprom(uint32_t a)
{
    static const uint8_t cal[10] = {0x80, 0x80, 0x80, 0x00, 0x9A, 0x9A, 0x9A, 0x00, 0x40, 0xE3};
    if (a >= 0x16 && a < 0x20) return cal[a - 0x16];
    if (a >= 0x20 && a < 0x2A) return cal[a - 0x20];
    return 0;
}

static void wm_read(uint8_t space, uint32_t addr, uint16_t size)
{
    int regs = (space & 0x04) != 0;
    if (regs) ios_note("Controller: game reads register %06X (%u bytes)", addr, size);
    else ios_note("Controller: game reads memory %04X (%u bytes)", addr, size);
    int ext = regs && (addr & 0xFF0000u) == 0xA40000u;
    if (regs && (((addr & 0xFF0000u) == 0xA60000u) || (ext && !wm_ext))) {   /* nothing plugged in there */
        uint8_t r[22] = {0x21, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons, 0x07 | 0xF0, (uint8_t)(addr >> 8), (uint8_t)addr};
        wm_hid(r, 22);
        return;
    }
    if (!regs && addr + size > 0x1700) {                 /* past the end of the remote's memory: one error */
        /* like the real remote (and Dolphin): the whole request is checked first, and the error answer
           has the size field at its maximum (F) with error 8 and the request's own address */
        uint8_t r[22] = {0x21, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons, 0xF0 | 0x08, (uint8_t)(addr >> 8), (uint8_t)addr};
        wm_hid(r, 22);
        return;
    }
    for (uint32_t done = 0; done < size; done += 16) {
        uint32_t k = size - done < 16 ? size - done : 16, at = addr + done;
        uint8_t r[22] = {0x21, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons, (uint8_t)((k - 1) << 4),
                         (uint8_t)(at >> 8), (uint8_t)at};
        for (uint32_t i = 0; i < k; i++)
            r[6 + i] = ext ? ext_out(ext_reg[(at + i) & 0xFF], at + i) : regs ? 0 : wm_eeprom(at + i);
        wm_hid(r, 22);
    }
}

/* ---- saber locks (the game's quick-time events) ----
   The translator calls rt_lock_update each time the game updates one of its four lock screens, and
   rt_gestures each time the game has looked at the motion sensors. A key press during a lock is written
   straight into the game's list of gestures, so it never has to be recognised from a faked swing. */
static int lock_kind;                                     /* 1 Blitz, 2 Shake, 3 Showdown, 4 Tactics */
static uint64_t lock_t, lock_since;
static unsigned long long lock_frames[5], gest_given;
void rt_lock_update(int kind)
{
    if (kind < 1 || kind > 4) return;
    uint64_t t = host_us();
    if (t - lock_t > 250000u) lock_since = t;
    lock_kind = kind; lock_t = t; lock_frames[kind]++;
}
/* (never longer than 40 s: should this ever be wrong, the fight controls come back) */
static int lock_on(void) { uint64_t t = host_us(); return lock_kind && t - lock_t < 250000u && t - lock_since < 40000000u ? lock_kind : 0; }
void rt_gestures(CPUContext *ctx, uint32_t dev)
{
    (void)ctx;
    if (dev < 0x80000000u) return;
    const uint32_t who = MEM_READ32(dev + 4);             /* which remote */
    if (who >= WM_DEVS) return;
    const int was = wm_cur;
    wm_cur = (int)who;
    if (!gest_pending) { wm_cur = was; return; }
    if (host_us() - gest_t > 400000u) { gest_pending = 0; wm_cur = was; return; }
    for (int i = 0; i < 16; i++)
        if (gest_pending >> i & 1) { mem_write_f32(dev + 0x228 + 8 * (uint32_t)i, 1.0); mem_write_f32(dev + 0x22c + 8 * (uint32_t)i, 0.0); gest_given++; }
    gest_pending = 0;
    wm_cur = was;
}
static void gest_give(int id) { gest_pending |= 1u << id; gest_t = host_us(); }

/* Swinging the remote: a short burst on the motion sensor (speed up, then slow down).
   kind 1 = sideways, 2 = down, 3 = thrust forward; dir +1/-1. About 0.25 s, up to ~4 g. */
static unsigned long long wm_swings;
static uint64_t wm_last_user;                             /* when you last pressed something (also below) */
#define SWING_T (60750000u / 4u)                           /* one swing */
#define SWING_REST (60750000u / 30u)                       /* the remote is still for a moment before one that waited */
static unsigned long long wm_swings_late;                  /* strikes that waited for the one before */
static void wm_swing_go(int kind, int dir) { wm_swing_kind = kind; wm_swing_dir = dir; wm_swing_t0 = tb_now(); wm_swings++; }
static int wm_swing(int kind, int dir)                     /* 1: it comes, now or right after the one before */
{
    WmDev *d = &wm_dev[wm_cur];
    if (lock_on()) return 0;                               /* in a saber lock the gesture is handed over directly */
    if (wm_swing_t0 && tb_now() - wm_swing_t0 < SWING_T) {
        const int fresh = !d->swq_kind;                    /* (only the last press waits: no long tail of strikes) */
        d->swq_kind = kind; d->swq_dir = dir; d->swq_t = tb_now();
        return fresh;
    }
    wm_swing_go(kind, dir);
    return 1;
}
static void wm_swing_next(void)                            /* the strike that waits */
{
    WmDev *d = &wm_dev[wm_cur];
    if (!d->swq_kind) return;
    if (lock_on() || tb_now() - d->swq_t > 60750000u * 2 / 5) { d->swq_kind = 0; return; }
    if (tb_now() - wm_swing_t0 < SWING_T + SWING_REST) return;
    const int kind = d->swq_kind;
    d->swq_kind = 0; wm_swings_late++;
    wm_swing_go(kind, d->swq_dir);
}
static void wm_accel_now(uint8_t out[3])
{
    int v[3] = {0x80, 0x80, 0x9A};                                     /* lying still: 1 g on z */
    if (wm_pose_now == 1) { v[1] = 0x9A; v[2] = 0x80; }               /* upright: gravity along the remote */
    else if (wm_pose_now == 2) { v[0] = 0x9A; v[2] = 0x80; }          /* on its side */
    if (wm_swing_kind) {
        uint64_t t = tb_now() - wm_swing_t0, len = 60750000u / 4u;
        if (t >= len) wm_swing_kind = 0;
        else {
            double ph = (double)t / (double)len;
            int a = (int)(sin(ph * 6.283185307) * 105.0) * wm_swing_dir;   /* ~4 g each way */
            if (wm_swing_kind == 1) { v[0] += a; v[2] += a / 4; }
            else if (wm_swing_kind == 2) { v[2] -= a; v[1] += a / 3; }
            else v[1] += a;
        }
    }
    if (host_us() < shake_until) {                         /* a shake lock: the remote really is shaken */
        int a = (int)(sin((double)(host_us() % 200000u) / 200000.0 * 6.283185307) * 105.0);
        v[0] += a; v[2] += a / 4;
    }
    for (int i = 0; i < 3; i++) out[i] = (uint8_t)(v[i] < 0 ? 0 : v[i] > 255 ? 255 : v[i]);
}
static void wm_send_input(void)
{
    uint8_t r[23] = {wm_mode, (uint8_t)(wm_buttons >> 8), (uint8_t)wm_buttons};
    int n = 3;
    uint8_t accel[3];
    wm_accel_now(accel);
    int has_acc = wm_mode == 0x31 || wm_mode == 0x33 || wm_mode == 0x35 || wm_mode == 0x37;
    int ir = wm_mode == 0x33 ? 12 : (wm_mode == 0x36 || wm_mode == 0x37) ? 10 : 0;
    int ext = wm_mode == 0x32 ? 8 : wm_mode == 0x34 ? 19 : wm_mode == 0x35 ? 16 : wm_mode == 0x36 ? 9
            : wm_mode == 0x37 ? 6 : wm_mode == 0x3D ? 21 : 0;
    if (wm_mode == 0x3D) n = 1;
    if (has_acc) { memcpy(r + n, accel, 3); n += 3; }
    wm_ir_fill(r + n, ir); n += ir;                                   /* IR camera: the sensor bar's lights */
    if (wm_ext) ext_data(r + n, ext); else memset(r + n, 0x00, (size_t)ext);
    n += ext;
    wm_hid(r, n);
    wm_reports++;
}

static void wm_output(const uint8_t *d, int n)                        /* an output report from the host */
{
    if (n < 1) return;
    uint8_t id = d[0];
    const uint8_t *p = d + 1;
    int ack = n > 1 && (p[0] & 0x02);
    wm_out_reports++;
    wm_last_out_at = tb_now();
    wm_seq_add(1, d, n);
    if (n > 1) wm_rumble = p[0] & 1;
    ios_note("Controller %d: game sent report %02X", wm_cur + 1, id);
    {
        unsigned k = wm_log_n < 24 ? wm_log_n++ : (memmove(wm_log, wm_log + 1, 23 * sizeof wm_log[0]),
                                                    memmove(wm_log_t, wm_log_t + 1, 23 * sizeof wm_log_t[0]), 23u);
        memset(wm_log[k], 0, 8);
        memcpy(wm_log[k], d, (size_t)(n < 8 ? n : 8));
        wm_log_t[k] = tb_now();
    }
    switch (id) {
    case 0x11: if (n > 1) wm_leds = p[0] >> 4; if (ack) wm_ack(id, 0); break;
    case 0x12:
        if (n > 2) { wm_cont = (p[0] & 0x04) != 0; wm_mode = p[1]; wm_reporting = 1; }
        if (ack) wm_ack(id, 0);
        wm_send_input();
        break;
    case 0x13: if (n > 1) wm_ir_clock = (p[0] & 0x04) != 0; if (ack) wm_ack(id, 0); break;   /* camera clock */
    case 0x1A: if (n > 1) wm_ir_on = (p[0] & 0x04) != 0; if (ack) wm_ack(id, 0); break;      /* camera on/off */
    case 0x14: if (n > 1) { wm_speaker = (p[0] & 0x04) != 0; spk_reset(); } if (ack) wm_ack(id, 0); break;    /* speaker on/off */
    case 0x15: wm_status_report(); break;
    case 0x16:                                                       /* write memory/registers */
        if (n >= 7) {
            uint32_t a = (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
            int k = p[4] > 16 ? 16 : p[4];
            if (p[0] & 0x04) {
                ios_note("Controller: game writes register %06X (%d bytes, first %02X)", a, k, p[5]);
                if ((a & 0xFF0000u) == 0xA40000u && wm_ext)
                    for (int i = 0; i < k && 5 + i < n - 1; i++) {
                        uint8_t at = (uint8_t)(a + (uint32_t)i);
                        ext_reg[at] = p[5 + i];
                        if (at >= 0x40 && at < 0x50) { ext_key_writes++; if (p[5 + i]) ext_nonzero_key = 1; }
                    }
                if ((a & 0xFF0000u) == 0xA40000u && wm_ext && (a & 0xFF) < 0x50 && (a & 0xFF) + (uint32_t)k > 0x40)
                    ext_key_update();
                if ((a & 0xFFFF00u) == 0xA20000u) {      /* speaker settings */
                    for (int i = 0; i < k && 5 + i < n - 1; i++)
                        if (((a + (uint32_t)i) & 0xFF) < sizeof wm_spk_reg) wm_spk_reg[(a + (uint32_t)i) & 0xFF] = p[5 + i];
                    spk_reset();
                }
                if ((a & 0xFFFF00u) == 0xB00000u)        /* camera settings: remember them */
                    for (int i = 0; i < k && 5 + i < n - 1; i++)
                        if (((a + (uint32_t)i) & 0xFF) < sizeof wm_ir_reg) wm_ir_reg[(a + (uint32_t)i) & 0xFF] = p[5 + i];
            }
        }
        wm_ack(id, 0);
        break;
    case 0x17:
        if (n >= 7) wm_read(p[0], (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3], (uint16_t)(p[4] << 8 | p[5]));
        break;
    case 0x18:                                                       /* speaker data */
        if (n > 1 && wm_speaker && !wm_spk_mute) { int len = p[0] >> 3; if (len > 20) len = 20; if (len > n - 1) len = n - 1; spk_feed(p + 1, len); }
        break;
    case 0x19: if (n > 1) wm_spk_mute = (p[0] & 0x04) != 0; if (ack) wm_ack(id, 0); break;   /* speaker mute */
    default: if (ack) wm_ack(id, 0); break;
    }
}

/* L2CAP: the channel set-up talk, then HID reports. */
static void wm_acl_from_host(const uint8_t *p, int n)
{
    if (n < 4) return;
    int len = p[0] | p[1] << 8;
    uint16_t cid = (uint16_t)(p[2] | p[3] << 8);
    const uint8_t *d = p + 4;
    if (len > n - 4) len = n - 4;
    if (cid == 0x0001) {
        while (len >= 4) {
            uint8_t code = d[0], id = d[1];
            int cl = d[2] | d[3] << 8;
            const uint8_t *c = d + 4;
            if (cl > len - 4) break;
            if (code == 0x03 && cl >= 8)
                ios_note("Controller: game answered a %s channel opening: result %d, status %d",
                         wm_chan((uint16_t)(c[2] | c[3] << 8)) == 1 ? "data" : "control", c[4] | c[5] << 8, c[6] | c[7] << 8);
            else if (code == 0x01 && cl >= 2)
                ios_note("Controller: game rejected a message: reason %d", c[0] | c[1] << 8);
            else
                ios_note("Controller: channel message %02X from the game", code);
            if (code == 0x02 && cl >= 4) {                           /* host opens a channel */
                uint16_t psm = (uint16_t)(c[0] | c[1] << 8), scid = (uint16_t)(c[2] | c[3] << 8);
                int i = psm == 0x11 ? 0 : psm == 0x13 ? 1 : -1;
                uint8_t r[8] = {0, 0, (uint8_t)scid, (uint8_t)(scid >> 8), 0, 0, 0, 0};
                if (i < 0) { r[4] = 2; wm_sig(0x03, id, r, 8); }         /* PSM not supported */
                else {
                    wm_host_cid[i] = scid;
                    r[0] = (uint8_t)wm_cid[i]; r[1] = (uint8_t)(wm_cid[i] >> 8);
                    wm_sig(0x03, id, r, 8);
                    wm_config_req(i);
                }
            } else if (code == 0x03 && cl >= 8) {                    /* answer to our opening */
                uint16_t dcid = (uint16_t)(c[0] | c[1] << 8), scid = (uint16_t)(c[2] | c[3] << 8);
                uint16_t result = (uint16_t)(c[4] | c[5] << 8);
                int i = wm_chan(scid);
                if (i >= 0 && result == 0) { wm_asking[i] = 0; wm_host_cid[i] = dcid; wm_config_req(i); }
                else if (i >= 0 && result >= 2) {             /* refused: ask again in a second */
                    wm_asking[i] = 0;
                    wm_refused++;
                    if (wm_hangups) wm_link_fails++;          /* only after a hang-up: at start-up the game may just be slow */
                    wm_retry_at = tb_now() + 60750000u;
                    if (i == 1 && wm_host_cid[0] && wm_reopens < 3) {
                        /* The game takes the data channel only once its own set-up of the control channel
                           is finished; asking again doesn't reset that. Close the control channel too and
                           open both again from the start (at most 3 times per connection). */
                        uint8_t dc[4] = {(uint8_t)wm_host_cid[0], (uint8_t)(wm_host_cid[0] >> 8), (uint8_t)wm_cid[0], (uint8_t)(wm_cid[0] >> 8)};
                        wm_sig(0x06, wm_sig_id++, dc, 4);
                        wm_host_cid[0] = 0; wm_cfg_in[0] = wm_cfg_out[0] = 0; wm_cfg_at[0] = 0;
                        wm_reopens++;
                        ios_note("Controller: data channel refused: closing the control channel and opening both again");
                        wm_retry_at = tb_now() + 3ull * 60750000u / 2u;
                    }
                }                                             /* result 1 = "wait": the real answer follows */
            } else if (code == 0x04 && cl >= 4) {                    /* host's settings for a channel */
                uint16_t dcid = (uint16_t)(c[0] | c[1] << 8);
                int i = wm_chan(dcid);
                if (i >= 0) {
                    uint8_t r[6] = {(uint8_t)wm_host_cid[i], (uint8_t)(wm_host_cid[i] >> 8), 0, 0, 0, 0};
                    wm_sig(0x05, id, r, 6);
                    wm_cfg_in[i] = 1;
                }
            } else if (code == 0x05 && cl >= 6) {                    /* host accepted our settings */
                int i = wm_chan((uint16_t)(c[0] | c[1] << 8));
                if (i >= 0) wm_cfg_out[i] = 1;
            } else if (code == 0x06 && cl >= 4) {                    /* host closes a channel */
                int i = wm_chan((uint16_t)(c[0] | c[1] << 8));
                wm_sig(0x07, id, c, 4);
                if (i >= 0) { wm_host_cid[i] = 0; wm_cfg_in[i] = wm_cfg_out[i] = 0; wm_closes++; }
            } else if (code == 0x0A && cl >= 2) {                    /* information request: not supported */
                uint8_t r[4] = {c[0], c[1], 1, 0};
                wm_sig(0x0B, id, r, 4);
            }
            d += 4 + cl;
            len -= 4 + cl;
        }
        return;
    }
    int i = wm_chan(cid);
    if (i < 0 || len < 1) return;
    if (d[0] == 0xA2) wm_output(d + 1, len - 1);                     /* data channel: output report */
    else if ((d[0] & 0xF0) == 0x50) {                                /* control channel: SET_REPORT */
        uint8_t hs = 0x00;
        if (wm_open(0)) wm_l2cap(wm_host_cid[0], &hs, 1);
        wm_output(d + 1, len - 1);
    }
}

static void wm_connect(void)                                          /* the remote asks to connect */
{
    uint8_t p[10];
    memcpy(p, wm_bd, 6);
    p[6] = 0x00; p[7] = 0x04; p[8] = 0x48;                             /* class, as Dolphin's remote sends it */
    p[9] = 1;                                                          /* ACL link */
    bt_ev_params(0x04, p, 10);
    wm_state = 1;
    wm_ask_conn_at = tb_now();
    wm_conn_asks++;
}

static void wm_connected(void)
{
    wm_conn_at = tb_now();
    wm_seq_n = 0; wm_seq_at = wm_conn_at; wm_last_out_at = wm_conn_at;
    uint8_t rc[8] = {0};
    memcpy(rc + 1, wm_bd, 6);                                          /* role change: host is master */
    bt_ev_params(0x12, rc, 8);
    uint8_t cc[11] = {0, WM_HANDLE & 0xFF, WM_HANDLE >> 8};
    memcpy(cc + 3, wm_bd, 6);
    cc[9] = 1; cc[10] = 0;
    bt_ev_params(0x03, cc, 11);                                        /* connection complete */
    wm_state = 2;
    wm_link_at = tb_now() + 60750000u / 5u;            /* opens its channels 0.2 s later, like a real one */
}

/* A reconnecting remote opens its channels one at a time: control first, and the data
   channel only once the control channel is fully set up (the game refuses it otherwise). */
static void wm_disconnected(void);
static void wm_relink(uint64_t now)                       /* the remote hangs up itself and connects again */
{
    uint8_t e[4] = {0, WM_HANDLE & 0xFF, WM_HANDLE >> 8, 0x13};   /* like a real one going to sleep, */
    bt_ev_params(0x05, e, 4);                             /* then woken by a button: the game starts fresh */
    wm_disconnected();
    wm_relinks++;
    if (wm_scan) wm_when = now + 2ull * 60750000u;
}
/* Two ways a connection can get stuck: the game never answers the remote's request to connect,
   or it opens both channels but then never sends the remote anything (a real game asks for its
   status at once). Then ask again / start over. */
static void wm_watch(uint64_t now)
{
    const uint64_t T = 60750000u;
    /* 30 s, not the usual 5: while the game loads at start-up it may take that long to accept, and asking
       again every 5 s made it accept each old request late (7 times), mess up its records and drop the remote */
    if (wm_state == 1 && wm_ask_conn_at && now - wm_ask_conn_at > 30 * T) {
        /* like a real Bluetooth chip: the request times out ("connection accept timeout",
           status 10), so the game knows it's over and a late "accept" can't connect a second time */
        ios_note("Controller: no answer to its request to connect in 30 s, asking again");
        uint8_t cc[11] = {0x10, 0, 0};
        memcpy(cc + 3, wm_bd, 6);
        cc[9] = 1;
        bt_ev_params(0x03, cc, 11);
        wm_state = 0; wm_ask_conn_at = 0;
        if (wm_scan) wm_when = now + 2 * T;
    }
    if (wm_state != 2 || !wm_open(0) || !wm_open(1)) { wm_open_at = 0; return; }
    if (!wm_open_at) { wm_open_at = now; wm_out0 = wm_out_reports; return; }
    /* (only once the game has talked to a remote before: at start-up it may open the channels and stay
       quiet for a long time, and hanging up then made it stop taking the remote at all) */
    if (wm_out_reports && wm_out_reports == wm_out0 && now - wm_open_at > 15 * T && wm_silent_relinks < 3) {
        ios_note("Controller: channels open, but the game sent it nothing in 15 s: hangs up and connects again");
        wm_silent_relinks++;
        wm_open_at = 0;
        wm_relink(now);
    }
}
static unsigned long long wm_rtx_total;
static void wm_link(uint64_t now)
{
    if (wm_asking[0] || wm_asking[1]) {
        /* No answer yet. Like real Bluetooth, send the SAME request again (same number), waiting longer
           each time (3, 6, 12, 12 ... s). A new request each time would make the game set up a second
           channel next to the first, and it then refuses ("no resources") and gets confused. */
        uint64_t wait = (3ull << (wm_ask_rtx < 2 ? wm_ask_rtx : 2)) * 60750000u;
        if (now - wm_ask_at < wait) return;
        int i = wm_asking[1] ? 1 : 0;
        uint8_t d[4] = {i ? 0x13 : 0x11, 0, (uint8_t)wm_cid[i], (uint8_t)(wm_cid[i] >> 8)};
        wm_sig(0x02, wm_ask_id, d, 4);
        wm_ask_rtx++; wm_rtx_total++;
        wm_ask_at = now;
        ios_note("Controller: no answer to a channel opening yet: the same request sent again");
        return;
    }
    if (wm_link_fails >= 4) {                             /* the game's side is stuck (left over from its hang-up): */
        ios_note("Controller: channels refused %d times: the controller hangs up and connects again", wm_link_fails);
        wm_relink(now);
        return;
    }
    if (now < wm_retry_at) return;
    for (int c = 0; c < 2; c++)                           /* our settings for a channel got no answer: again */
        if (wm_host_cid[c] && !wm_cfg_out[c] && wm_cfg_at[c] && now - wm_cfg_at[c] >= 3ull * 60750000u) {
            ios_note("Controller: no answer to our channel settings in 3 s, sending again");
            wm_config_req(c);
            return;
        }
    int i = !wm_host_cid[0] ? 0 : wm_open(0) && !wm_host_cid[1] ? 1 : -1;
    if (i < 0) return;
    uint8_t d[4] = {i ? 0x13 : 0x11, 0, (uint8_t)wm_cid[i], (uint8_t)(wm_cid[i] >> 8)};
    wm_ask_id = wm_sig_id++;
    wm_sig(0x02, wm_ask_id, d, 4);
    wm_asking[i] = 1;
    wm_ask_rtx = 0;
    wm_ask_at = now;
}

static void wm_disconnected(void)
{
    wm_state = 0;
    memset(wm_host_cid, 0, sizeof wm_host_cid);
    memset(wm_cfg_in, 0, sizeof wm_cfg_in);
    memset(wm_cfg_out, 0, sizeof wm_cfg_out);
    memset(wm_cfg_at, 0, sizeof wm_cfg_at);
    wm_reporting = 0;
    wm_when = 0;
    wm_link_at = 0;
    wm_asking[0] = wm_asking[1] = 0;
    wm_retry_at = 0;
    wm_link_fails = 0;
    wm_reopens = 0;
}

static unsigned long long wm_sniffs;                      /* "mode changed" answers to the game's sniff / hold requests */
static uint16_t bt_clog[8];                               /* the game's last Bluetooth commands, for the hang-up notes */
static uint64_t bt_clog_t[8];
static unsigned bt_clog_n;
static void bt_command_one(uint32_t data, uint32_t len);
static void bt_command(uint32_t data, uint32_t len)
{
    if (len < 3) return;
    const uint16_t op = (uint16_t)(MEM_READ8(data) | MEM_READ8(data + 1) << 8);
    uint8_t pr[8] = {0};
    for (uint32_t i = 0; i < 8 && 3 + i < len; i++) pr[i] = MEM_READ8(data + 3 + i);
    const int h = (pr[0] | pr[1] << 8) & 0x0FFF;
    int dv = 0;
    if (op == 0x0409 || op == 0x040A || op == 0x0419) {   /* about a remote's address */
        for (int i = 0; i < WM_DEVS; i++) if (!memcmp(pr, wm_bds[i], 6)) dv = i;
    } else if (op == 0x0406 || op == 0x0411 || op == 0x0413 || op == 0x041B || op == 0x041D || op == 0x041F || op == 0x040F ||
               op == 0x080D || op == 0x0C37 || op == 0x0801 || op == 0x0803 || op == 0x0804) {   /* about a connection */
        if (h >= 0x0100 && h < 0x0100 + WM_DEVS) dv = h - 0x0100;
    }
    if (op == 0x0C0D)                                     /* stored pairing keys: player 2's remote too */
        for (int i = 1; i < WM_DEVS; i++) { uint8_t k[23] = {1}; memcpy(k + 1, wm_bds[i], 6); memcpy(k + 7, wm_key, 16); bt_ev_params(0x15, k, 23); }
    wm_cur = dv;
    bt_command_one(data, len);
    wm_cur = 0;
    if (op == 0x0C1A)                                     /* listening for remotes: player 2, if there is one, connects a little later */
        for (int i = 1; i < WM_DEVS; i++) {
            if (ply_dev[i] < 0) continue;
            wm_cur = i;
            if (wm_scan && !wm_state && !wm_when) wm_when = tb_now() + 4ull * 60750000u;
            wm_cur = 0;
        }
}
static void bt_command_one(uint32_t data, uint32_t len)
{
    if (len < 3) return;
    uint16_t op = (uint16_t)(MEM_READ8(data) | MEM_READ8(data + 1) << 8);
    {
        unsigned k = bt_clog_n < 8 ? bt_clog_n++ : (memmove(bt_clog, bt_clog + 1, 7 * sizeof bt_clog[0]),
                                                    memmove(bt_clog_t, bt_clog_t + 1, 7 * sizeof bt_clog_t[0]), 7u);
        bt_clog[k] = op; bt_clog_t[k] = tb_now();
        if (wm_state == 2) { uint8_t ob[2] = {(uint8_t)(op >> 8), (uint8_t)op}; wm_seq_add(2, ob, 2); }   /* chip commands too */
    }
    uint8_t pr[32] = {0};                                 /* the command's parameters */
    for (uint32_t i = 0; i < 32 && 3 + i < len; i++) pr[i] = MEM_READ8(data + 3 + i);
    uint8_t r[16] = {0};                                  /* r[0] = status 0: OK */
    int n = 1;
    bt_cmds++;
    ios_note("Bluetooth: command %04X", op);
    switch (op) {
    case 0x1005: n = 8; r[1] = 0x53; r[2] = 0x01; r[3] = 0x40; r[4] = 10; break;   /* buffer sizes */
    case 0x1009: n = 7; r[1] = 0x01; r[2] = 0x23; r[3] = 0x45; r[4] = 0x67; r[5] = 0x89; r[6] = 0x0A; break;  /* address */
    case 0x1001: n = 9; r[1] = 3; r[2] = 0xA9; r[3] = 0x40; r[4] = 3; r[5] = 0x0F; r[7] = 0x0E; r[8] = 0x43; break;  /* version */
    case 0x1003: {                                        /* supported features */
        static const uint8_t f[8] = {0xFF, 0xFF, 0x8D, 0xFE, 0x9B, 0xF9, 0x00, 0x80};
        n = 9; memcpy(r + 1, f, 8); break;
    }
    case 0x0C0D: {                                        /* stored pairing keys: the remote's one */
        uint8_t k[23] = {1};
        memcpy(k + 1, wm_bd, 6);
        memcpy(k + 7, wm_key, 16);
        bt_ev_params(0x15, k, 23);                        /* "return link keys" */
        n = 5; r[1] = 0xFF; r[3] = WM_DEVS;
        break;
    }
    case 0x0C12:                                          /* delete stored keys */
        if (pr[6]) ios_note("Bluetooth: game deletes every pairing key");
        else ios_note("Bluetooth: game deletes the pairing key of %s",
                      memcmp(pr, wm_bd, 6) ? "another controller" : "our controller (it doesn't count it as paired)");
        n = 3;
        break;
    case 0x0C11: n = 2; r[1] = pr[0]; break;              /* store link keys */
    case 0x0C1A:                                          /* scan enable: bit 1 = listen for remotes */
        wm_scan = (pr[0] & 2) != 0;
        /* the remote connects 1 s later (tried 6 s for the first time: then the game didn't answer at all) */
        if (wm_scan && !wm_state && !wm_when) wm_when = tb_now() + 60750000u;
        break;
    case 0x080D: case 0x0C37: n = 3; r[1] = pr[0]; r[2] = pr[1]; break;   /* per-connection settings */
    case 0x040B: case 0x040C: n = 7; memcpy(r + 1, pr, 6); break;         /* link key answers */
    case 0x0401: {                                        /* search for remotes: none found that way */
        bt_status(op);
        uint8_t e[3] = {0x01, 1, 0};
        bt_event(e, 3);
        return;
    }
    }
    if ((op >> 10) == 1 && op != 0x0402 && op != 0x040B && op != 0x040C && op != 0x040D) {
        uint8_t st = 0;                                   /* accepting a request that isn't open (any more): */
        if (op == 0x0409 && (wm_state != 1 || memcmp(pr, wm_bd, 6))) {   /* "unknown connection" (02) */
            st = 0x02;
            ios_note("Controller: game accepted a request to connect that had timed out: ignored");
        }
        bt_status_is(op, st);
        uint8_t e[BT_MAX] = {0};
        switch (op) {
        case 0x0409:                                      /* host accepts the remote */
            if (!st) wm_connected();
            break;
        case 0x040A: wm_disconnected(); wm_when = tb_now() + 3ull * 60750000u; break;   /* refused: try later */
        case 0x0406:                                      /* disconnect */
            ios_note("Controller: game hung up (reason %02X, channels %s)", pr[2],
                     wm_open(0) && wm_open(1) ? "were open" : wm_host_cid[0] || wm_host_cid[1] ? "half open" : "never opened");
            ios_note("Controller hang-up %llu: %.0f s after connect, last try %s, last game report %02X",
                     wm_hangups + 1, wm_conn_at ? (double)(tb_now() - wm_conn_at) / 60750000.0 : -1.0,
                     wm_last_tried[0] ? wm_last_tried : "nothing", wm_log_n ? wm_log[wm_log_n - 1][0] : 0);
            for (unsigned k = wm_log_n > 4 ? wm_log_n - 4 : 0; k < wm_log_n; k++)   /* what the game sent just before */
                ios_note("Before hang-up %llu: game report %02X %02X %02X %02X %02X, %.1f s before", wm_hangups + 1,
                         wm_log[k][0], wm_log[k][1], wm_log[k][2], wm_log[k][3], wm_log[k][4],
                         (double)(tb_now() - wm_log_t[k]) / 60750000.0);
            for (unsigned k = bt_clog_n > 5 ? bt_clog_n - 5 : 0; k + 1 < bt_clog_n; k++)   /* the game's Bluetooth commands before */
                ios_note("Before hang-up %llu: Bluetooth command %04X, %.1f s before", wm_hangups + 1, bt_clog[k],
                         (double)(tb_now() - bt_clog_t[k]) / 60750000.0);
            for (unsigned k = wm_rlog_n > 4 ? wm_rlog_n - 4 : 0; k < wm_rlog_n; k++)   /* and what the remote answered */
                ios_note("Before hang-up %llu: controller answered %02X %02X %02X %02X %02X, %.1f s before%s", wm_hangups + 1,
                         wm_rlog[k][0], wm_rlog[k][1], wm_rlog[k][2], wm_rlog[k][3], wm_rlog[k][4],
                         (double)(tb_now() - wm_rlog_t[k]) / 60750000.0, wm_rlog[k][5] ? "" : " (NOT SENT)");
            if (!wm_seq_hung_n) { memcpy(wm_seq_hung, wm_seq, sizeof wm_seq); wm_seq_hung_n = wm_seq_n; wm_seq_hung_at = wm_seq_at; }
            wm_quiet_frozen = 1;
            wm_hangups++; wm_hang_reason = pr[2]; wm_hang_at = tb_now();
            wm_hang_cmds = bt_cmds; wm_hang_events = bt_events; wm_hang_asks = wm_conn_asks;
            e[1] = pr[0]; e[2] = pr[1]; e[3] = 0x16;
            bt_ev_params(0x05, e, 4);
            wm_disconnected();
            if (wm_scan) wm_when = tb_now() + 2ull * 60750000u;
            break;
        case 0x0411: e[1] = pr[0]; e[2] = pr[1]; bt_ev_params(0x06, e, 3); break;   /* authenticated */
        case 0x0413: e[1] = pr[0]; e[2] = pr[1]; e[3] = 1; bt_ev_params(0x08, e, 4); break; /* encryption on */
        case 0x0419:                                      /* the remote's name */
            memcpy(e + 1, pr, 6);
            memcpy(e + 7, "Nintendo RVL-CNT-01", 19);
            bt_ev_params(0x07, e, 255);
            break;
        case 0x041B: {                                    /* its features */
            static const uint8_t f[8] = {0xBC, 0x02, 0x04, 0x38, 0x08, 0x00, 0x00, 0x00};
            e[1] = pr[0]; e[2] = pr[1]; memcpy(e + 3, f, 8); bt_ev_params(0x0B, e, 11); break;
        }
        case 0x041D:                                      /* its version */
            e[1] = pr[0]; e[2] = pr[1]; e[3] = 2; e[4] = 0x0F; e[5] = 0; e[6] = 0x29; e[7] = 0x02;
            bt_ev_params(0x0C, e, 8);
            break;
        case 0x041F: e[1] = pr[0]; e[2] = pr[1]; e[3] = 0x18; e[4] = 0x38; bt_ev_params(0x1C, e, 5); break;
        case 0x040F:                                      /* packet types changed */
            e[1] = pr[0]; e[2] = pr[1]; e[3] = pr[2]; e[4] = pr[3];
            bt_ev_params(0x1D, e, 5);
            break;
        }
        return;
    }
    if (op == 0x0801 || op == 0x0803 || op == 0x0804) {  /* hold / sniff / leave sniff (link policy, group 2): */
        bt_status_is(op, 0);                              /* "started", then "mode changed" - the game waits for */
        uint8_t e[6] = {0, pr[0], pr[1],                  /* that and hangs up the remote if it never comes */
                        (uint8_t)(op == 0x0803 ? 2 : op == 0x0801 ? 1 : 0),
                        (uint8_t)(op == 0x0804 ? 0 : pr[2]), (uint8_t)(op == 0x0804 ? 0 : pr[3])};
        bt_ev_params(0x14, e, 6);
        wm_sniffs++;
        return;
    }
    bt_done(op, r, n);
}

/* Give waiting reads what is ready: events to event reads, remote data to data reads. */
static void bt_pump(void)
{
    for (int kind = 0; kind < 2; kind++) {
        BtRead *w = kind ? bt_bulk : bt_wait;
        unsigned *wn = kind ? &bt_bulk_n : &bt_wait_n, *qn = kind ? &bt_acl_n : &bt_ev_n;
        uint8_t (*q)[BT_MAX] = kind ? bt_acl : bt_ev;
        int *ql = kind ? bt_acl_len : bt_ev_len;
        while (*qn && *wn) {
            BtRead r = w[0];
            memmove(w, w + 1, --*wn * sizeof w[0]);
            int len = ql[0];
            if ((uint32_t)len > r.size) len = (int)r.size;
            for (int i = 0; i < len; i++) MEM_WRITE8(r.buf + (uint32_t)i, q[0][i]);
            memmove(q, q + 1, (*qn - 1) * sizeof q[0]);
            memmove(ql, ql + 1, (*qn - 1) * sizeof ql[0]);
            --*qn;
            if (kind) bt_acl_in++; else bt_events++;
            ios_reply(r.req, 7, len);
        }
    }
}

/* returns 1 if the request is answered now, 0 if it waits */
static int bt_ioctlv(uint32_t phys, uint32_t n, uint32_t nin, uint32_t nio, uint32_t vec, int32_t *res)
{
    if (!nio || nin > 8 || nio > 8) { *res = -4; return 1; }
    uint32_t buf = MEM_READ32(vec + 8 * nin) | 0x80000000u, size = MEM_READ32(vec + 8 * nin + 4);
    uint32_t ep = nin ? MEM_READ8(MEM_READ32(vec) | 0x80000000u) : 0;
    switch (n) {
    case 0:                                               /* control message: an HCI command */
        bt_command(buf, size);
        *res = (int32_t)size;
        return 1;
    case 2:                                               /* interrupt read: the next event */
        if (bt_wait_n < 16) { bt_wait[bt_wait_n].req = phys; bt_wait[bt_wait_n].buf = buf; bt_wait[bt_wait_n++].size = size; }
        return 0;
    case 1:                                               /* bulk: data to/from a remote */
        if (ep & 0x80) {
            if (bt_bulk_n < 16) { bt_bulk[bt_bulk_n].req = phys; bt_bulk[bt_bulk_n].buf = buf; bt_bulk[bt_bulk_n++].size = size; }
            return 0;
        }
        if (size >= 4) {
            uint8_t a[BT_MAX];
            uint32_t k = size < BT_MAX ? size : BT_MAX;
            for (uint32_t i = 0; i < k; i++) a[i] = MEM_READ8(buf + i);
            uint16_t h = (uint16_t)((a[0] | a[1] << 8) & 0x0FFF);
            int dl = a[2] | a[3] << 8;
            bt_acl_out++;
            if (h >= 0x0100 && h < 0x0100 + WM_DEVS) {
                wm_cur = h - 0x0100;
                if (wm_state == 2) wm_acl_from_host(a + 4, dl < (int)k - 4 ? dl : (int)k - 4);
                wm_cur = 0;
            }
            uint8_t done[5] = {1, (uint8_t)h, (uint8_t)(h >> 8), 1, 0};  /* "number of completed packets" */
            bt_ev_params(0x13, done, 5);
        }
        *res = (int32_t)size;
        return 1;
    }
    *res = 0;
    return 1;
}

/* ---- buttons: keyboard (when this window is in front) and an Xbox-style controller */
static void *(__stdcall *p_GetAsyncKeyState)(int);
static void *(__stdcall *p_GetForegroundWindow)(void);
static unsigned (__stdcall *p_XInputGetState)(unsigned, void *);
static int pad_seen = -2, pad_x_seen = -1;               /* what the side thread found: -2 nobody looked, -1 none, 0-3 Xbox-type, 4 read directly */
static volatile int pad_x_mask;                           /* every Xbox-type controller plugged in (bit per slot 0-3) */
static volatile int in_rumble[5];
static int hid_there(void);
static int pad_slot;
static void pad_look(void)                                /* asking an empty slot can take many milliseconds */
{
    uint8_t st[16];
    int slot = -1;
    int mask = 0;
    for (int i = 0; p_XInputGetState && i < 4; i++) if (p_XInputGetState((unsigned)i, st) == 0) { mask |= 1 << i; if (slot < 0) slot = i; }
    pad_x_mask = mask;
    pad_x_seen = slot;
    if (pad_slot != 4) __atomic_store_n(&pad_seen, hid_there() ? 4 : p_XInputGetState ? slot : -2, __ATOMIC_RELEASE);
}
static unsigned (__stdcall *p_XInputSetState)(unsigned, void *);
static int pad_slot = -1, pad_rumble_was = -1;           /* which controller (1-4) is used; is it shaking */
static void pad_quiet(void)                                /* never leave a controller shaking */
{
    for (int d = 0; d < 5; d++)
        if (p_XInputSetState && in_rumble[d]) { uint16_t v[2] = {0, 0}; in_rumble[d] = 0; p_XInputSetState((unsigned)d, v); if (d == 4) Sleep(60); }
}
__declspec(dllimport) void *__stdcall LoadLibraryA(const char *name);
__declspec(dllimport) void *__stdcall GetProcAddress(void *module, const char *name);
__declspec(dllimport) void *__stdcall GetConsoleWindow(void);

/* ---- PlayStation and Switch controllers, read directly (Windows' XInput only knows Xbox-type ones) ----
   Byte layouts: Linux hid-playstation.c and dekuNukem's Switch notes. Everything is turned into XInput's layout, so the
   rest of the program sees one kind of controller. It becomes "slot 4". */
enum { HP_NONE, HP_DS5, HP_DS4, HP_SWITCH };
typedef struct { uint16_t btn; uint8_t lt, rt; int16_t lx, ly, rx, ry; int16_t pitch, yaw; int motion; } HidPad;   /* pitch, yaw: degrees a second */
static int16_t hid_s16(const uint8_t *p) { return (int16_t)(p[0] | p[1] << 8); }
static int16_t hid_ax(int v, int flip) { int r = (v - 128) * 257; if (flip) r = -r; return (int16_t)(r > 32767 ? 32767 : r < -32768 ? -32768 : r); }
static int16_t hid_sw(int v) { int r = (v - 2048) * 32767 / 1500; return (int16_t)(r > 32767 ? 32767 : r < -32767 ? -32767 : r); }
static uint16_t hid_hat(int h) { static const uint8_t m[8] = {1, 9, 8, 10, 2, 6, 4, 5}; return h >= 0 && h < 8 ? m[h] : 0; }
static int hid_parse(int kind, const uint8_t *r, int n, HidPad *o)   /* 1: a report with buttons, now in o */
{
    memset(o, 0, sizeof *o);
    if (kind == HP_DS5 || kind == HP_DS4) {
        const uint8_t *c, *b, *g = NULL;                   /* sticks; the three button bytes; motion */
        if (kind == HP_DS5 && ((r[0] == 0x01 && n >= 64) || (r[0] == 0x31 && n >= 60))) {
            c = r + (r[0] == 0x31 ? 2 : 1); b = c + 7; o->lt = c[4]; o->rt = c[5]; g = c + 15;
        } else if (kind == HP_DS4 && r[0] == 0x11 && n >= 32) { c = r + 3; b = c + 4; o->lt = c[7]; o->rt = c[8]; g = c + 12; }
        else if (r[0] == 0x01 && n >= 10) {                /* DualShock 4 by cable, or either one's short Bluetooth report */
            c = r + 1; b = c + 4; o->lt = c[7]; o->rt = c[8]; if (kind == HP_DS4 && n >= 64) g = c + 12;
        } else return 0;
        o->lx = hid_ax(c[0], 0); o->ly = hid_ax(c[1], 1); o->rx = hid_ax(c[2], 0); o->ry = hid_ax(c[3], 1);
        uint16_t x = hid_hat(b[0] & 15);
        if (b[0] & 0x20) x |= 0x1000;  if (b[0] & 0x40) x |= 0x2000;   /* cross, circle */
        if (b[0] & 0x10) x |= 0x4000;  if (b[0] & 0x80) x |= 0x8000;   /* square, triangle */
        if (b[1] & 0x01) x |= 0x0100;  if (b[1] & 0x02) x |= 0x0200;
        if (b[1] & 0x10) x |= 0x0020;  if (b[1] & 0x20) x |= 0x0010;   /* create / share, options */
        if (b[1] & 0x40) x |= 0x0040;  if (b[1] & 0x80) x |= 0x0080;
        if (b[2] & 0x01) x |= 0x0400;  if (b[2] & 0x02) x |= 0x0800;   /* PS, touchpad click */
        o->btn = x;
        if (g) { o->motion = 1; o->pitch = (int16_t)(hid_s16(g) * 10 / 164); o->yaw = (int16_t)(hid_s16(g + 2) * 10 / 164); }   /* 2000 degrees/s = 32768 */
        return 1;
    }
    if (kind == HP_SWITCH && (r[0] == 0x30 || r[0] == 0x31 || r[0] == 0x21) && n >= 12) {
        uint16_t x = 0;
        if (r[3] & 0x08) x |= 0x1000;  if (r[3] & 0x04) x |= 0x2000;   /* the button called A is A, as on the Wii */
        if (r[3] & 0x01) x |= 0x4000;  if (r[3] & 0x02) x |= 0x8000;   /* Y, X */
        if (r[3] & 0x40) x |= 0x0200;  if (r[3] & 0x80) o->rt = 255;
        if (r[5] & 0x40) x |= 0x0100;  if (r[5] & 0x80) o->lt = 255;
        if (r[4] & 0x01) x |= 0x0020;  if (r[4] & 0x02) x |= 0x0010;
        if (r[4] & 0x04) x |= 0x0080;  if (r[4] & 0x08) x |= 0x0040;
        if (r[4] & 0x10) x |= 0x0400;
        if (r[5] & 0x02) x |= 1;  if (r[5] & 0x01) x |= 2;  if (r[5] & 0x08) x |= 4;  if (r[5] & 0x04) x |= 8;
        o->btn = x;
        o->lx = hid_sw(r[6] | (r[7] & 15) << 8);  o->ly = hid_sw(r[7] >> 4 | r[8] << 4);
        o->rx = hid_sw(r[9] | (r[10] & 15) << 8); o->ry = hid_sw(r[10] >> 4 | r[11] << 4);
        return 1;
    }
    return 0;
}
/* Swinging the controller itself: a fast turn is a strike that way. Returns kind * 2 + (dir > 0), or 0.
   It has to calm down before it counts again, so the way back isn't a second strike. */
static int hid_flick(const HidPad *p, int *armed)
{
    int ax = p->yaw < 0 ? -p->yaw : p->yaw, ay = p->pitch < 0 ? -p->pitch : p->pitch, m = ax > ay ? ax : ay;
    if (!p->motion) return 0;
    if (m < 120) { if (*armed < 25) ++*armed; }            /* 0.1 s of calm at 250 reports a second */
    else if (m > 400 && *armed >= 25) { *armed = 0; return ax >= ay ? 2 + (p->yaw < 0) : 4 + (p->pitch < 0); }   /* turning left is positive, up is positive */
    else if (*armed < 25) *armed = 0;
    return 0;
}
static uint32_t hid_crc(const uint8_t *d, int n)          /* Sony's Bluetooth check sum: 0xA2, then the report */
{
    uint32_t c = 0xFFFFFFFFu;
    for (int i = -1; i < n; i++) { c ^= i < 0 ? 0xA2u : d[i]; for (int k = 0; k < 8; k++) c = c >> 1 ^ (0xEDB88320u & -(c & 1)); }
    return ~c;
}
static int hid_shake(int kind, int bt, int on, uint8_t o[78])   /* the report that shakes it; returns its length */
{
    static uint8_t seq;
    memset(o, 0, 78);
    uint8_t weak = on ? 120 : 0, strong = on ? 165 : 0;
    if (kind == HP_DS5) {
        uint8_t *c = o + (bt ? 3 : 1);
        c[0] = 3; c[2] = weak; c[3] = strong;
        if (!bt) { o[0] = 0x02; return 48; }
        o[0] = 0x31; o[1] = (uint8_t)(seq++ << 4); o[2] = 0x10;
    } else if (kind == HP_DS4) {
        uint8_t *c = o + (bt ? 3 : 1);
        c[0] = 1; c[3] = weak; c[4] = strong;
        if (!bt) { o[0] = 0x05; return 32; }
        o[0] = 0x11; o[1] = 0xC4;
    } else return 0;
    uint32_t s = hid_crc(o, 74);
    for (int i = 0; i < 4; i++) o[74 + i] = (uint8_t)(s >> 8 * i);
    return 78;
}
static struct { volatile int kind, bt, motor, swing; volatile unsigned seq, reports; uint8_t st[16]; } hid;   /* swing: the last flick not yet used */
static void hid_put(const HidPad *p)
{
    uint8_t s[16] = {0};
    s[4] = (uint8_t)p->btn; s[5] = (uint8_t)(p->btn >> 8); s[6] = p->lt; s[7] = p->rt;
    memcpy(s + 8, &p->lx, 2); memcpy(s + 10, &p->ly, 2); memcpy(s + 12, &p->rx, 2); memcpy(s + 14, &p->ry, 2);
    __atomic_add_fetch(&hid.seq, 1, __ATOMIC_SEQ_CST); memcpy(hid.st, s, 16); __atomic_add_fetch(&hid.seq, 1, __ATOMIC_SEQ_CST);
}
static unsigned hid_get(void *st)                         /* like XInputGetState */
{
    if (!hid.kind || !hid.reports) return 1167;
    for (int i = 0; i < 1000; i++) {
        unsigned a = __atomic_load_n(&hid.seq, __ATOMIC_SEQ_CST);
        memcpy(st, hid.st, 16);
        if (!(a & 1) && a == __atomic_load_n(&hid.seq, __ATOMIC_SEQ_CST)) break;
    }
    return 0;
}
static unsigned (__stdcall *x_get)(unsigned, void *), (__stdcall *x_set)(unsigned, void *);   /* Windows' own */
static unsigned __stdcall pad_get(unsigned slot, void *st) { return slot == 4 ? hid_get(st) : x_get ? x_get(slot, st) : 1167; }
static unsigned __stdcall pad_set(unsigned slot, void *v)
{
    if (slot != 4) return x_set ? x_set(slot, v) : 1167;
    hid.motor = *(uint16_t *)v != 0;
    return 0;
}
typedef struct { uintptr_t a, b; uint64_t off; void *ev; } HidOv;
__declspec(dllimport) void *__stdcall CreateFileA(const char *, unsigned, unsigned, void *, unsigned, unsigned, void *);
__declspec(dllimport) int __stdcall ReadFile(void *, void *, unsigned long, unsigned long *, void *);
__declspec(dllimport) int __stdcall WriteFile(void *, const void *, unsigned long, unsigned long *, void *);
__declspec(dllimport) int __stdcall CancelIo(void *);
__declspec(dllimport) int __stdcall ResetEvent(void *);
__declspec(dllimport) unsigned long __stdcall GetLastError(void);
__declspec(dllimport) int __stdcall GetOverlappedResult(void *, void *, unsigned long *, int);
static int hid_io(void *h, void *ev, int wr, uint8_t *b, unsigned long n, unsigned long ms)   /* bytes done, 0 nothing in time, -1 gone */
{
    HidOv ov = {0};
    unsigned long done = 0;
    ov.ev = ev; ResetEvent(ev);
    if (!(wr ? WriteFile(h, b, n, NULL, &ov) : ReadFile(h, b, n, NULL, &ov)) && GetLastError() != 997) return -1;
    int late = WaitForSingleObject(ev, ms) != 0;
    if (late) CancelIo(h);                                 /* (the result has to be awaited even then: Windows still holds the buffer) */
    return GetOverlappedResult(h, &ov, &done, 1) ? (int)done : late ? 0 : -1;
}
static int hid_kind(unsigned vid, unsigned pid)
{
    if (vid == 0x054C) return pid == 0x0CE6 || pid == 0x0DF2 ? HP_DS5 : pid == 0x05C4 || pid == 0x09CC ? HP_DS4 : 0;
    return vid == 0x057E && pid == 0x2009 ? HP_SWITCH : 0;
}
static void *hid_open(int *kind, int *bt, unsigned short len[3])   /* the first one that is plugged in; len: in, out, feature report */
{
    static void *(__stdcall *devs)(const void *, const char *, void *, unsigned);
    static int (__stdcall *next)(void *, void *, const void *, unsigned, void *), (__stdcall *detail)(void *, void *, void *, unsigned, unsigned *, void *), (__stdcall *done)(void *);
    static void (__stdcall *guid)(void *);
    static uint8_t (__stdcall *attr)(void *, void *), (__stdcall *prep)(void *, void **), (__stdcall *unprep)(void *), (__stdcall *feat)(void *, void *, unsigned);
    static int (__stdcall *caps)(void *, void *);
    static int state;
    if (!state) {
        void *s = LoadLibraryA("setupapi.dll"), *h = LoadLibraryA("hid.dll");
#define G_(v, m, name) (*(void **)&v = GetProcAddress(m, name)) != NULL
        state = s && h && G_(devs, s, "SetupDiGetClassDevsA") && G_(next, s, "SetupDiEnumDeviceInterfaces") && G_(detail, s, "SetupDiGetDeviceInterfaceDetailA") &&
                G_(done, s, "SetupDiDestroyDeviceInfoList") && G_(guid, h, "HidD_GetHidGuid") && G_(attr, h, "HidD_GetAttributes") && G_(prep, h, "HidD_GetPreparsedData") &&
                G_(unprep, h, "HidD_FreePreparsedData") && G_(feat, h, "HidD_GetFeature") && G_(caps, h, "HidP_GetCaps") ? 1 : -1;
#undef G_
    }
    if (state < 0) return NULL;
    uint8_t g[16];
    guid(g);
    void *set = devs(g, NULL, NULL, 0x12), *found = NULL;  /* what is there now */
    if (!set || set == (void *)(intptr_t)-1) return NULL;
    for (unsigned i = 0; !found && i < 256; i++) {
        struct { unsigned size; uint8_t g[16]; unsigned flags; uintptr_t r; } it = {sizeof it};
        struct { unsigned size; char path[1020]; } d = {8};
        if (!next(set, NULL, g, i, &it)) break;
        if (!detail(set, &it, &d, sizeof d, NULL, NULL)) continue;
        for (char *q = d.path; *q; q++) if (*q >= 'A' && *q <= 'Z') *q += 32;
        if (!strstr(d.path, "054c") && !strstr(d.path, "057e")) continue;   /* other devices aren't even opened */
        void *h = CreateFileA(d.path, 0xC0000000u, 3, NULL, 3, 0x40000000u, NULL), *pp = NULL;
        if (h == (void *)(intptr_t)-1) continue;
        struct { unsigned size; unsigned short vid, pid, ver; } a = {sizeof a};
        unsigned short c[40] = {0};                        /* HIDP_CAPS: usage, page, in, out, feature lengths */
        int k = attr(h, &a) ? hid_kind(a.vid, a.pid) : 0;
        if (k && prep(h, &pp)) { caps(pp, c); unprep(pp); }
        if (k && c[1] == 1 && (c[0] == 5 || c[0] == 4) && c[2] && c[2] <= 1024 && c[3] <= 1024) {
            found = h; *kind = k; *bt = strstr(d.path, "vid_") == NULL; len[0] = c[2]; len[1] = c[3]; len[2] = c[4];
            if (*bt && k != HP_SWITCH && c[4] && c[4] <= 1024) { static uint8_t f[1024]; memset(f, 0, sizeof f); f[0] = 5; feat(h, f, c[4]); }   /* asking for this makes it send everything, not the short report */
        } else CloseHandle(h);
    }
    done(set);
    return found;
}
static unsigned long __stdcall hid_thread(void *arg)
{
    static uint8_t in[1024], o[1024];
    void *ev = CreateEventA(NULL, 1, 0, NULL);
    (void)arg;
    thr_name = "PlayStation / Switch controller";
    for (;; Sleep(1500)) {
        int kind = 0, bt = 0, armed = 0, shook = 0, quiet = 0, k;
        unsigned short len[3];
        void *h = hid_open(&kind, &bt, len);
        if (!h) continue;
        if (kind == HP_SWITCH && len[1] >= 12) {           /* wake it up, then ask for the full report */
            static const uint8_t hello[4] = {2, 3, 2, 4};
            for (int i = 0; !bt && i < 4; i++) { memset(o, 0, sizeof o); o[0] = 0x80; o[1] = hello[i]; hid_io(h, ev, 1, o, len[1], 200); Sleep(30); }
            memset(o, 0, sizeof o); o[0] = 1; o[2] = o[6] = 0; o[3] = o[7] = 1; o[4] = o[8] = 0x40; o[5] = o[9] = 0x40; o[10] = 3; o[11] = 0x30;
            hid_io(h, ev, 1, o, len[1], 200);
        }
        hid.motor = 0; hid.swing = 0; hid.bt = bt; hid.reports = 0; hid.kind = kind;
        while ((k = hid_io(h, ev, 0, in, len[0], 250)) >= 0) {
            HidPad p;
            if (k > 0 && hid_parse(kind, in, k, &p)) {
                quiet = 0; hid_put(&p); hid.reports++;
                int f = hid_flick(&p, &armed);
                if (f) __atomic_store_n(&hid.swing, f, __ATOMIC_RELEASE);
            } else if (++quiet > 12 && kind != HP_SWITCH) break;   /* 3 s of nothing: look for it again */
            if (hid.motor != shook) {
                int n = hid_shake(kind, bt, hid.motor, o);
                shook = hid.motor;
                if (n && len[1] >= n) { memset(o + n, 0, sizeof o - (size_t)n); hid_io(h, ev, 1, o, len[1], 100); }
            }
        }
        hid.kind = 0;
        CloseHandle(h);
    }
    return 0;
}
static int hid_there(void) { return hid.kind && hid.reports; }

static void input_init(void)
{
    void *u = LoadLibraryA("user32.dll");
    if (u) {
        p_GetAsyncKeyState = (void *(__stdcall *)(int))GetProcAddress(u, "GetAsyncKeyState");
        p_GetForegroundWindow = (void *(__stdcall *)(void))GetProcAddress(u, "GetForegroundWindow");
    }
    void *x = LoadLibraryA("xinput1_4.dll");
    if (!x) x = LoadLibraryA("xinput9_1_0.dll");
    if (x) p_XInputGetState = (unsigned (__stdcall *)(unsigned, void *))GetProcAddress(x, "XInputGetState");
    if (x) p_XInputSetState = (unsigned (__stdcall *)(unsigned, void *))GetProcAddress(x, "XInputSetState");
    x_get = p_XInputGetState; x_set = p_XInputSetState;
    p_XInputGetState = pad_get; p_XInputSetState = pad_set;
    CreateThread(NULL, 0, hid_thread, NULL, 0, NULL);
    atexit(pad_quiet);
}

static int key_ask(int vk) { return p_GetAsyncKeyState && ((uintptr_t)p_GetAsyncKeyState(vk) & 0x8000u) != 0; }

/* ---- the game window (user32/gdi32 are loaded by name, like the input functions) ---- */
typedef struct { unsigned style; intptr_t (__stdcall *proc)(void *, unsigned, uintptr_t, intptr_t); int cls, wnd;
                 void *inst, *icon, *cursor, *brush; const char *menu, *name; } RtWndClass;
typedef struct { void *hwnd; unsigned msg; uintptr_t w; intptr_t l; unsigned time; int x, y; unsigned priv; } RtMsg;
typedef struct { int l, t, r, b; } RtRect;
typedef struct { unsigned size; int w, h; unsigned short planes, bits; unsigned comp, img; int xp, yp; unsigned used, imp; } RtBmi;
__declspec(dllimport) void *__stdcall GetModuleHandleA(const char *name);
static unsigned short (__stdcall *w_RegisterClassA)(const RtWndClass *);
static void *(__stdcall *w_CreateWindowExA)(unsigned, const char *, const char *, unsigned, int, int, int, int, void *, void *, void *, void *);
static intptr_t (__stdcall *w_DefWindowProcA)(void *, unsigned, uintptr_t, intptr_t);
static int (__stdcall *w_PeekMessageA)(RtMsg *, void *, unsigned, unsigned, unsigned);
static int (__stdcall *w_TranslateMessage)(const RtMsg *);
static intptr_t (__stdcall *w_DispatchMessageA)(const RtMsg *);
static void *(__stdcall *w_GetDC)(void *);
static int (__stdcall *w_ReleaseDC)(void *, void *);
static int (__stdcall *w_GetClientRect)(void *, RtRect *);
static int (__stdcall *w_AdjustWindowRect)(RtRect *, unsigned, int);
static void *(__stdcall *w_LoadCursorA)(void *, const char *);
static int (__stdcall *w_StretchDIBits)(void *, int, int, int, int, int, int, int, int, const void *, const void *, unsigned, unsigned);
static int (__stdcall *w_PatBlt)(void *, int, int, int, int, unsigned);
static int (__stdcall *w_SetStretchBltMode)(void *, int);
static int gx_closed, gx_window_tried;
static int gx_pic_x, gx_pic_y, gx_pic_w, gx_pic_h;       /* where the picture sits inside the window */
static int (__stdcall *w_GetCursorPos)(int *);
static int (__stdcall *w_ScreenToClient)(void *, int *);

static int gx_full;                                       /* the window fills the screen */
static RtRect gx_saved;
static long gx_saved_style;
static void gx_toggle_full(void *h)
{
    void *u = LoadLibraryA("user32.dll");
    if (!u) return;
    long (__stdcall *getl)(void *, int) = (long (__stdcall *)(void *, int))GetProcAddress(u, "GetWindowLongA");
    long (__stdcall *setl)(void *, int, long) = (long (__stdcall *)(void *, int, long))GetProcAddress(u, "SetWindowLongA");
    int (__stdcall *setpos)(void *, void *, int, int, int, int, unsigned) =
        (int (__stdcall *)(void *, void *, int, int, int, int, unsigned))GetProcAddress(u, "SetWindowPos");
    void *(__stdcall *mon)(void *, unsigned) = (void *(__stdcall *)(void *, unsigned))GetProcAddress(u, "MonitorFromWindow");
    int (__stdcall *minfo)(void *, void *) = (int (__stdcall *)(void *, void *))GetProcAddress(u, "GetMonitorInfoA");
    int (__stdcall *wrect)(void *, RtRect *) = (int (__stdcall *)(void *, RtRect *))GetProcAddress(u, "GetWindowRect");
    if (!getl || !setl || !setpos || !mon || !minfo || !wrect) return;
    if (!gx_full) {
        struct { unsigned size; RtRect mon, work; unsigned flags; } mi;
        memset(&mi, 0, sizeof mi);
        mi.size = sizeof mi;
        if (!wrect(h, &gx_saved) || !minfo(mon(h, 2), &mi)) return;
        gx_saved_style = getl(h, -16);
        setl(h, -16, (long)0x90000000u);                  /* no border, no title */
        setpos(h, NULL, mi.mon.l, mi.mon.t, mi.mon.r - mi.mon.l, mi.mon.b - mi.mon.t, 0x0060u);
        gx_full = 1;
    } else {
        setl(h, -16, gx_saved_style);
        setpos(h, NULL, gx_saved.l, gx_saved.t, gx_saved.r - gx_saved.l, gx_saved.b - gx_saved.t, 0x0060u);
        gx_full = 0;
    }
}
static intptr_t __stdcall gx_wndproc(void *h, unsigned m, uintptr_t w, intptr_t l)
{
    if (m == 0x0010) { gx_closed = 1; return 0; }        /* WM_CLOSE: stop at the next safe moment */
    if (m == 0x0100 && w == 0x70) { if (!(l >> 30 & 1)) hint_mode = (hint_mode + 1) % 3; return 0; }   /* F1 */
    if (m == 0x0100 && w == 0x75) { if (!(l >> 30 & 1)) ins_key(); return 0; }   /* F6 */
    if (m == 0x0100 && w == 0x76) { if (!(l >> 30 & 1)) { shape_mode = (shape_mode + 1) % 3; gx_dirty = 1; } return 0; }   /* F7 */
    if (m == 0x0100 && w == 0x78) { if (!(l >> 30 & 1)) pic_nice = !pic_nice; return 0; }   /* F9 */
    if (m == 0x0100 && w == 0x74) { if (!(l >> 30 & 1)) { saber_all = saber_all + 1 >= SC_N ? -1 : saber_all + 1; gx_dirty = 1; } return 0; }   /* F5: saber colour */
    if (m == 0x0100 && w == 0x77) { if (!(l >> 30 & 1)) gpu_key(); return 0; }   /* F8 */
    if ((m == 0x0100 && w == 0x7A) || (m == 0x0104 && w == 0x0D)) { gx_toggle_full(h); return 0; }   /* F11, Alt+Enter */
    if (m == 0x0106 || (m == 0x0112 && (w & 0xFFF0u) == 0xF100u)) return 0;   /* Alt alone: no menu that freezes the game */
    if (m == 0x0020 && (l & 0xFFFF) == 1 && (gx_full || wm_ir_on)) {          /* over the picture: the game draws its own pointer */
        static void *(__stdcall *setc)(void *);
        if (!setc) setc = (void *(__stdcall *)(void *))GetProcAddress(LoadLibraryA("user32.dll"), "SetCursor");
        if (setc) { setc(NULL); return 1; }
    }
    return w_DefWindowProcA(h, m, w, l);
}
static int shape_cw, shape_ch;
static void gx_window_open(void)
{
    if (gx_hwnd || gx_window_tried) return;
    gx_window_tried = 1;
    void *u = LoadLibraryA("user32.dll"), *g = LoadLibraryA("gdi32.dll");
    if (!u || !g) return;
#define W_GET(lib, name) (*(void **)&w_##name = GetProcAddress(lib, #name)) != NULL
    if (!(W_GET(u, RegisterClassA) && W_GET(u, CreateWindowExA) && W_GET(u, DefWindowProcA) && W_GET(u, PeekMessageA) &&
          W_GET(u, TranslateMessage) && W_GET(u, DispatchMessageA) && W_GET(u, GetDC) && W_GET(u, ReleaseDC) &&
          W_GET(u, GetClientRect) && W_GET(u, AdjustWindowRect) && W_GET(u, LoadCursorA) &&
          W_GET(u, GetCursorPos) && W_GET(u, ScreenToClient) &&
          W_GET(g, StretchDIBits) && W_GET(g, PatBlt) && W_GET(g, SetStretchBltMode))) return;
#undef W_GET
    RtWndClass wc;
    memset(&wc, 0, sizeof wc);
    wc.proc = gx_wndproc;
    wc.inst = GetModuleHandleA(NULL);
    wc.cursor = w_LoadCursorA(NULL, (const char *)(uintptr_t)32512);
    wc.name = "LightsaberDuelsPCWindow";
    w_RegisterClassA(&wc);
    void *dw = LoadLibraryA("dwmapi.dll");
    int (__stdcall *metric)(int) = (int (__stdcall *)(int))GetProcAddress(u, "GetSystemMetrics");
    int (__stdcall *aware)(void *) = (int (__stdcall *)(void *))GetProcAddress(u, "SetProcessDpiAwarenessContext");
    if (aware) aware((void *)(intptr_t)-4);               /* without this Windows blows the picture up, and it gets blurry */
    int hh = metric ? metric(1) * 4 / 5 : 720;            /* four fifths of the screen's height */
    if (hh < 480) hh = 480;
    if (hh > 1600) hh = 1600;
    RtRect r = {0, 0, hh * 4 / 3, hh};
    shape_cw = hh * 4 / 3; shape_ch = hh;
    w_AdjustWindowRect(&r, 0x00CF0000u, 0);              /* a normal window */
    gx_hwnd = w_CreateWindowExA(0, wc.name, "Lightsaber Duels PC  -  F1 = keys, F11 = full screen  -  keeps building itself",
                                0x10CF0000u, (int)0x80000000u, (int)0x80000000u, r.r - r.l, r.b - r.t, NULL, NULL, wc.inst, NULL);
    int (__stdcall *attr)(void *, unsigned, const void *, unsigned) = dw ? (int (__stdcall *)(void *, unsigned, const void *, unsigned))GetProcAddress(dw, "DwmSetWindowAttribute") : NULL;
    int (__stdcall *fore)(void *) = (int (__stdcall *)(void *))GetProcAddress(u, "SetForegroundWindow");
    int dark = 1;
    if (attr && gx_hwnd) attr(gx_hwnd, 20, &dark, 4);     /* a dark title bar */
    if (fore && gx_hwnd) fore(gx_hwnd);                   /* so the keyboard works at once (if Windows allows it) */
    const char *full = getenv("LSD_FULL");                /* the start menu asked for full screen */
    if (gx_hwnd && full && full[0] == '1') gx_toggle_full(gx_hwnd);
}
static void gx_pump(void)                                 /* let Windows talk to the window */
{
    if (!gx_hwnd) return;
    RtMsg m;
    while (w_PeekMessageA(&m, NULL, 0, 0, 1)) { w_TranslateMessage(&m); w_DispatchMessageA(&m); }
    if (gx_closed) { gx_closed = 0; rt_stop("you closed the game window"); }
}
static void gx_window_show(void)
{
    gx_window_open();
    if (!gx_hwnd || !gx_shown_w) return;
    gx_pump();
    gx_window_blit();
}
/* ---- The finished picture on its way to the window: jagged edges are smoothed, then it is enlarged to the
   window's size. Both are only for the eye; the game, its textures and the saved picture never see them. */
#define PIC_MAX_W 3840
#define PIC_MAX_H 2160
static unsigned long long pic_us, pic_n, pic_late;
/* Smoothing. Where the brightness jumps, look along the edge in both directions for its ends: the nearer the
   end, the more of the pixel on the other side is mixed in (the idea of FXAA). */
static inline int pic_abs(int v) { return v < 0 ? -v : v; }
static uint32_t pic_mix(uint32_t a, uint32_t b, int f)    /* f of 256 parts of b */
{
    uint32_t ab = a & 0xFF00FFu, ag = a >> 8 & 0xFF00FFu, bb = b & 0xFF00FFu, bg = b >> 8 & 0xFF00FFu;
    return ((ab * (uint32_t)(256 - f) + bb * (uint32_t)f + 0x800080u) >> 8 & 0xFF00FFu) | ((ag * (uint32_t)(256 - f) + bg * (uint32_t)f + 0x800080u) & 0xFF00FF00u);
}
static void pic_smooth(const uint32_t *in, uint32_t *to, int w, int h)
{
    static uint8_t lum[EFB_W * EFB_H + 64];
    const __m256i k = _mm256_set1_epi32(0x00010201), ones = _mm256_set1_epi16(1), ord = _mm256_setr_epi32(0, 4, 1, 5, 2, 6, 3, 7);
    size_t n = (size_t)w * (size_t)h, i = 0;
    for (; i + 32 <= n; i += 32) {                        /* brightness: (red + 2 green + blue) / 4 */
        __m256i v[4];
        for (int j = 0; j < 4; j++) v[j] = _mm256_srli_epi32(_mm256_madd_epi16(_mm256_maddubs_epi16(_mm256_loadu_si256((const __m256i *)(in + i + 8 * j)), k), ones), 2);
        _mm256_storeu_si256((__m256i *)(lum + i), _mm256_permutevar8x32_epi32(_mm256_packus_epi16(_mm256_packus_epi32(v[0], v[1]), _mm256_packus_epi32(v[2], v[3])), ord));
    }
    for (; i < n; i++) lum[i] = (uint8_t)(((in[i] & 0xFF) + 2 * (in[i] >> 8 & 0xFF) + (in[i] >> 16 & 0xFF)) >> 2);
    memcpy(to, in, n * 4);
    if (w < 40 || h < 8) return;
    for (int y = 1; y < h - 1; y++) {
        const uint8_t *L = lum + (size_t)y * (size_t)w;
        for (int x0 = 1; x0 < w - 1; x0 += 32) {
            if (x0 > w - 33) x0 = w - 33;
            __m256i m = _mm256_loadu_si256((const __m256i *)(L + x0)), a = _mm256_loadu_si256((const __m256i *)(L + x0 - w)), b = _mm256_loadu_si256((const __m256i *)(L + x0 + w)),
                    c = _mm256_loadu_si256((const __m256i *)(L + x0 - 1)), d = _mm256_loadu_si256((const __m256i *)(L + x0 + 1));
            __m256i hi = _mm256_max_epu8(m, _mm256_max_epu8(_mm256_max_epu8(a, b), _mm256_max_epu8(c, d))), lo = _mm256_min_epu8(m, _mm256_min_epu8(_mm256_min_epu8(a, b), _mm256_min_epu8(c, d)));
            __m256i need = _mm256_max_epu8(_mm256_and_si256(_mm256_srli_epi16(hi, 3), _mm256_set1_epi8(31)), _mm256_set1_epi8(10));   /* a jump of 1/8, and at least 10 */
            uint32_t todo = ~(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(_mm256_subs_epu8(_mm256_sub_epi8(hi, lo), need), _mm256_setzero_si256()));
            for (; todo; todo &= todo - 1) {
                int x = x0 + __builtin_ctz(todo);
                const uint8_t *p = L + x;
                int M = p[0], N = p[-w], S = p[w], W = p[-1], E = p[1], NW = p[-w - 1], NE = p[-w + 1], SW = p[w - 1], SE = p[w + 1];
                int mx = M, mn = M;
                if (N > mx) mx = N; if (S > mx) mx = S; if (W > mx) mx = W; if (E > mx) mx = E;
                if (N < mn) mn = N; if (S < mn) mn = S; if (W < mn) mn = W; if (E < mn) mn = E;
                int eh = pic_abs(NW + SW - 2 * W) + 2 * pic_abs(N + S - 2 * M) + pic_abs(NE + SE - 2 * E);
                int ev = pic_abs(NW + NE - 2 * N) + 2 * pic_abs(W + E - 2 * M) + pic_abs(SW + SE - 2 * S);
                int flat = eh >= ev, l1 = flat ? N : W, l2 = flat ? S : E, g1 = pic_abs(l1 - M), g2 = pic_abs(l2 - M);
                int across = flat ? w : 1, along = flat ? 1 : w, other = l2, g = g2;
                if (g1 >= g2) { across = -across; other = l1; g = g1; }
                int avg = other + M, left = flat ? x : y, right = flat ? w - 1 - x : h - 1 - y, d1 = 1, d2 = 1, e1 = 0, e2 = 0;   /* (all times two) */
                for (;; d1++) { e1 = p[-d1 * along] + p[-d1 * along + across] - avg; if (2 * pic_abs(e1) >= g || d1 >= 12 || d1 >= left) break; }
                for (;; d2++) { e2 = p[d2 * along] + p[d2 * along + across] - avg; if (2 * pic_abs(e2) >= g || d2 >= 12 || d2 >= right) break; }
                int near_end = d1 < d2 ? e1 : e2, f = 0;
                if ((near_end < 0) != (2 * M < avg)) f = 128 - 256 * (d1 < d2 ? d1 : d2) / (d1 + d2);
                int sub = pic_abs((2 * (N + S + W + E) + NW + NE + SW + SE) * 21 - 252 * M) / (mx - mn);   /* single dots and thin lines: 0..256 */
                if (sub > 256) sub = 256;
                sub = sub * sub / 256 * (768 - 2 * sub) / 256; sub = sub * sub / 256 / 2;
                if (sub > f) f = sub;
                if (f > 0) to[(size_t)y * (size_t)w + (size_t)x] = pic_mix(in[(size_t)y * (size_t)w + (size_t)x], in[(ptrdiff_t)y * w + x + across], f);
            }
        }
    }
}
/* Enlarging with 4 x 4 neighbours (Catmull-Rom), held between the two nearest ones: sharp, without bright rims. */
typedef struct { int from, to, at[PIC_MAX_W]; int16_t k[PIC_MAX_W][4]; } PicSteps;
static void pic_steps(PicSteps *t, int from, int to, int one)   /* where each new pixel comes from; weights add up to "one" */
{
    if (t->from == from && t->to == to) return;
    for (int i = 0; i < to; i++) {
        double x = (i + 0.5) * from / to - 0.5, b = floor(x), f = x - b;
        double k[4] = { ((-0.5 * f + 1) * f - 0.5) * f, (1.5 * f - 2.5) * f * f + 1, ((-1.5 * f + 2) * f + 0.5) * f, (0.5 * f - 0.5) * f * f };
        int sum = 0;
        for (int j = 0; j < 4; j++) sum += t->k[i][j] = (int16_t)lrint(k[j] * one);
        t->k[i][f < 0.5 ? 1 : 2] += (int16_t)(one - sum);
        t->at[i] = (int)b - 1;
    }
    t->from = from; t->to = to;
}
static void pic_row(const uint32_t *in, int w, const PicSteps *t, int16_t *to)   /* one line made wider; 64 times the value */
{
    static __thread uint32_t pad[EFB_W + 8];
    memcpy(pad + 2, in, (size_t)w * 4);
    pad[0] = pad[1] = in[0]; pad[w + 2] = pad[w + 3] = pad[w + 4] = in[w - 1];
    const __m128i sh = _mm_setr_epi8(0, 4, 1, 5, 2, 6, 3, 7, 8, 12, 9, 13, 10, 14, 11, 15), zero = _mm_setzero_si128();
    for (int x = 0; x < t->to; x++) {
        __m128i p = _mm_loadu_si128((const __m128i *)(pad + 2 + t->at[x]));
        const int16_t *k = t->k[x];
        uint32_t ka = (uint8_t)k[0] | (uint32_t)(uint8_t)k[1] << 8, kb = (uint8_t)k[2] | (uint32_t)(uint8_t)k[3] << 8;
        __m128i kk = _mm_set_epi32((int)(kb * 0x10001u), (int)(kb * 0x10001u), (int)(ka * 0x10001u), (int)(ka * 0x10001u));
        __m128i s = _mm_maddubs_epi16(_mm_shuffle_epi8(p, sh), kk);
        s = _mm_add_epi16(s, _mm_srli_si128(s, 8));
        __m128i a = _mm_slli_epi16(_mm_unpacklo_epi8(_mm_srli_si128(p, 4), zero), 6), b = _mm_slli_epi16(_mm_unpacklo_epi8(_mm_srli_si128(p, 8), zero), 6);
        s = _mm_min_epi16(_mm_max_epi16(s, _mm_min_epi16(a, b)), _mm_max_epi16(a, b));
        _mm_storel_epi64((__m128i *)(to + 4 * x), s);
    }
}
static void pic_enlarge(const uint32_t *in, int w, int h, uint32_t *to, int dw, int dh)
{
    static PicSteps hx, vy;
    static int16_t line[4][PIC_MAX_W * 4 + 16];
    int have[4] = {-9, -9, -9, -9};
    pic_steps(&hx, w, dw, 64); pic_steps(&vy, h, dh, 4096);
    for (int y = 0; y < dh; y++) {
        const int16_t *r[4];
        for (int j = 0; j < 4; j++) {
            int at = vy.at[y] + j;
            at = at < 0 ? 0 : at >= h ? h - 1 : at;
            if (have[at & 3] != at) { pic_row(in + (size_t)at * (size_t)w, w, &hx, line[at & 3]); have[at & 3] = at; }
            r[j] = line[at & 3];
        }
        const int16_t *k = vy.k[y];
        const __m256i ka = _mm256_set1_epi32((int)((uint16_t)k[0] | (uint32_t)(uint16_t)k[1] << 16)), kb = _mm256_set1_epi32((int)((uint16_t)k[2] | (uint32_t)(uint16_t)k[3] << 16));
        const __m256i half = _mm256_set1_epi32(1 << 11), up = _mm256_set1_epi16(32);
        uint32_t *o = to + (size_t)y * (size_t)dw;
        for (int x = 0; x < dw; x += 4) {
            __m256i a = _mm256_loadu_si256((const __m256i *)(r[0] + 4 * x)), b = _mm256_loadu_si256((const __m256i *)(r[1] + 4 * x)),
                    c = _mm256_loadu_si256((const __m256i *)(r[2] + 4 * x)), d = _mm256_loadu_si256((const __m256i *)(r[3] + 4 * x));
            __m256i lo = _mm256_add_epi32(_mm256_madd_epi16(_mm256_unpacklo_epi16(a, b), ka), _mm256_madd_epi16(_mm256_unpacklo_epi16(c, d), kb));
            __m256i hi = _mm256_add_epi32(_mm256_madd_epi16(_mm256_unpackhi_epi16(a, b), ka), _mm256_madd_epi16(_mm256_unpackhi_epi16(c, d), kb));
            __m256i s = _mm256_packs_epi32(_mm256_srai_epi32(_mm256_add_epi32(lo, half), 12), _mm256_srai_epi32(_mm256_add_epi32(hi, half), 12));
            s = _mm256_min_epi16(_mm256_max_epi16(s, _mm256_min_epi16(b, c)), _mm256_max_epi16(b, c));
            s = _mm256_srai_epi16(_mm256_add_epi16(s, up), 6);
            __m128i px = _mm_packus_epi16(_mm256_castsi256_si128(s), _mm256_extracti128_si256(s, 1));
            if (x + 4 <= dw) _mm_storeu_si128((__m128i *)(o + x), px);
            else { uint32_t e[4]; _mm_storeu_si128((__m128i *)e, px); memcpy(o + x, e, (size_t)(dw - x) * 4); }
        }
    }
}
/* The picture's own thread: takes the newest finished picture (three places, so nobody waits for anybody). */
static struct { uint32_t px[EFB_W * EFB_H]; int w, h; uint32_t *big; int bw, bh; size_t room; } pic_buf[3];   /* big: already in the window's size (from the card) */
static int pic_in, pic_out = 1, pic_ready = 2, pic_state;   /* pic_ready: +4 = not shown yet; pic_state: 1 = the thread runs */
static void *pic_bell;
static void pic_show(const uint32_t *px, int w, int h, int ready);
static uint32_t *pic_big(int *w, int *h)                  /* called by the helper that draws with the card, before the hand-over */
{
    int bw = gx_pic_w ? gx_pic_w : 960, bh = gx_pic_h ? gx_pic_h : 720, i = pic_in;
    if (bw < 64 || bh < 48) return NULL;                  /* (a minimized window) */
    if (bw > PIC_MAX_W) bw = PIC_MAX_W;
    if (bh > PIC_MAX_H) bh = PIC_MAX_H;
    size_t n = (size_t)bw * (size_t)bh * 4;
    if (n > pic_buf[i].room) { free(pic_buf[i].big); pic_buf[i].big = malloc(n); pic_buf[i].room = pic_buf[i].big ? n : 0; }
    if (!pic_buf[i].big) return NULL;
    *w = pic_buf[i].bw = bw; *h = pic_buf[i].bh = bh;
    return pic_buf[i].big;
}
static unsigned long __stdcall pic_thread(void *arg)
{
    (void)arg;
    thr_name = "the window picture";
    for (;;) {
        WaitForSingleObject(pic_bell, 0xFFFFFFFFu);
        while (__atomic_load_n(&pic_ready, __ATOMIC_ACQUIRE) & 4) {
            pic_out = __atomic_exchange_n(&pic_ready, pic_out, __ATOMIC_ACQ_REL) & 3;
            uint64_t t = host_us();
            if (pic_buf[pic_out].bw) pic_show(pic_buf[pic_out].big, pic_buf[pic_out].bw, pic_buf[pic_out].bh, 1);
            else pic_show(pic_buf[pic_out].px, pic_buf[pic_out].w, pic_buf[pic_out].h, 0);
            pic_buf[pic_out].bw = 0;
            pic_us += host_us() - t; pic_n++;
        }
    }
    return 0;
}
static void pic_hand_over(void)                           /* from the drawing helpers, one at a time */
{
    if (!pic_state) {
        pic_bell = CreateEventA(NULL, 0, 0, NULL);
        pic_state = pic_bell && CreateThread(NULL, 0, pic_thread, NULL, 0, NULL) ? 1 : -1;
    }
    if (!pic_fresh) pic_buf[pic_in].bw = 0;               /* a window-sized picture from earlier doesn't count */
    pic_fresh = 0;
    if (pic_state < 0) { gx_window_blit(); return; }
    memcpy(pic_buf[pic_in].px, gx_shown, (size_t)gx_shown_w * (size_t)gx_shown_h * 4);
    pic_buf[pic_in].w = gx_shown_w; pic_buf[pic_in].h = gx_shown_h;
    int old = __atomic_exchange_n(&pic_ready, pic_in | 4, __ATOMIC_ACQ_REL);
    pic_in = old & 3;
    pic_late += old >> 2;                                 /* the one before was never shown */
    SetEvent(pic_bell);
}
static void gx_window_blit(void) { if (gx_shown_w) pic_show(gx_shown, gx_shown_w, gx_shown_h, 0); }
/* ---- The help bar: which keys do something on this screen, drawn into the picture's lower edge ----
   [key] is drawn as a key, the rest as plain text. It shows up when the screen changes its way of playing and
   when you press something in a menu, then fades away. F1: always, never, by itself. */
static const char *hint_texts[HINT_N] = {
    "",
    "[Click here] to play with keyboard and mouse",
    "[Mouse] or [Arrows] point   [Enter] choose   [Esc] back   [F1] help on/off",
    "[Enter] OK   [Hold Enter] A + B   [Arrows] move   [Esc] back   [F1] help on/off",
    "[WASD] move   [Left click] strike   [Right click] block   [Space] dodge   [F] Force strike   [2] Force push   [3] grab + throw   [R] thrust",
    "[Stick] or [D-pad] point   [A] choose   [B] back   [F1] help on/off",
    "[A] OK   [A + B] together = start   [D-pad] move   [B] back   [F1] help on/off",
    "[X] strike   [LT] block   [A] dodge   [Y] Force strike   [B] Force push   [RT] grab + throw   [Right stick] strike that way",
    "[Stick] or [D-pad] point   [Cross] choose   [Circle] back   [F1] help on/off",
    "[Cross] OK   [Cross + Circle] together = start   [D-pad] move   [Circle] back   [F1] help on/off",
    "[Square] strike   [L2] block   [Cross] dodge   [Triangle] Force strike   [Circle] Force push   [R2] grab + throw   [Right stick] strike that way",
    "[Stick] or [D-pad] point   [A] choose   [B] back   [F1] help on/off",
    "[A] OK   [A + B] together = start   [D-pad] move   [B] back   [F1] help on/off",
    "[Y] strike   [ZL] block   [A] dodge   [X] Force strike   [B] Force push   [ZR] grab + throw   [Right stick] strike that way",
    "", "", "", "", "", "",                              /* saber locks: written from your controls */
    "[F6] MagnaGuard test off: Anakin is himself again from the next fight on",
    "[F6] Test 1: Anakin gets the body of a MagnaGuard from the next fight on",
    "[F6] Test 2: Anakin gets body and moves of a MagnaGuard from the next fight on",
    "[F6] The MagnaGuard test isn't possible with this disc",
    "Player 2 is in: their own Wii Remote connects now",
    "Player 2's controller is gone: press [Back + Start] on one to join again",
};
static int hint_now;                                      /* which one */
static uint64_t hint_from, hint_until;                    /* host_us */
static void hint_say(int which, int press)                /* from the game's thread */
{
    uint64_t t = host_us();
    if (which != hint_now) {
        const int after_lock = hint_now >= HINT_Q_DIR && hint_now <= HINT_QP_PRS && (which < HINT_Q_DIR || which > HINT_QP_PRS);
        __atomic_store_n(&hint_now, which, __ATOMIC_RELEASE); hint_from = t; hint_until = after_lock ? t : t + 9000000u;
    }
    else if (which == HINT_CLICK) hint_until = t + 1000000u;   /* as long as it is true */
    else if (press && which != HINT_FIGHT && which != HINT_PAD_FIGHT && which != HINT_PS_FIGHT && which != HINT_SW_FIGHT) {
        if (t > hint_until) hint_from = t;
        if (t + 5000000u > hint_until) hint_until = t + 5000000u;
    }
}
static int hint_alpha(uint64_t t)                         /* 0..256: how clearly it shows right now */
{
    if (hint_mode == 2 && hint_now != HINT_CLICK && hint_now < HINT_F6_OFF) return 0;
    if (!hint_now) return 0;
    if (hint_mode == 1) return 256;
    if (t >= hint_until || t < hint_from) return 0;
    uint64_t in = t - hint_from, left = hint_until - t;
    return in < 250000u ? (int)(in * 256 / 250000u) : left < 500000u ? (int)(left * 256 / 500000u) : 256;
}
#define HINT_HOLE 0x00FF00FFu                             /* outside the bar */
static struct { uint32_t *px; int w, h, which, for_w; void *dc, *bmp; } hint_bar;
/* How a [name] on the bar is drawn: 0 a light key box (keyboard), 1-4 the PlayStation symbols
   (Cross, Circle, Square, Triangle), 5-8 Xbox A B X Y in their colours, 9 a dark pill with the name. */
static int hint_icon(int which, const char *t, int n)
{
    const int ps = which >= HINT_PS_POINT && which <= HINT_PS_FIGHT, xb = which >= HINT_PAD_POINT && which <= HINT_PAD_FIGHT,
              sw = which >= HINT_SW_POINT && which <= HINT_SW_FIGHT;
    if (!ps && !xb && !sw) return 0;
    static const char *const face[4] = {"Cross", "Circle", "Square", "Triangle"}, *const abxy[4] = {"A", "B", "X", "Y"};
    for (int i = 0; i < 4; i++) {
        if (ps && (int)strlen(face[i]) == n && !memcmp(t, face[i], (size_t)n)) return 1 + i;
        if (xb && n == 1 && *t == *abxy[i]) return 5 + i;
    }
    return 9;
}
static void hint_build(int which, int dw)                 /* paints the bar once per text and window size (Windows' own fonts) */
{
    static void *(__stdcall *cdc)(void *), *(__stdcall *dib)(void *, const void *, unsigned, void **, void *, unsigned), *(__stdcall *sel)(void *, void *);
    static void *(__stdcall *font)(int, int, int, int, int, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned, unsigned, const char *);
    static void *(__stdcall *brush)(unsigned), *(__stdcall *stock)(int);
    static int (__stdcall *del)(void *), (__stdcall *mode)(void *, int), (__stdcall *text)(void *, int, int, const char *, int), (__stdcall *size)(void *, const char *, int, int *);
    static int (__stdcall *round_)(void *, int, int, int, int, int, int), (__stdcall *flush)(void);
    static unsigned (__stdcall *colour)(void *, unsigned);
    static int (__stdcall *ellipse)(void *, int, int, int, int), (__stdcall *poly)(void *, const void *, int), (__stdcall *lineto)(void *, int, int);
    static int (__stdcall *moveto)(void *, int, int, void *);
    static void *(__stdcall *pen)(int, int, unsigned);
    static int state;
    if (!state) {
        void *g = LoadLibraryA("gdi32.dll");
        state = -1;
#define H_GET(v, name) (*(void **)&v = GetProcAddress(g, name)) != NULL
        if (g && H_GET(cdc, "CreateCompatibleDC") && H_GET(dib, "CreateDIBSection") && H_GET(sel, "SelectObject") && H_GET(font, "CreateFontA") && H_GET(brush, "CreateSolidBrush") &&
            H_GET(stock, "GetStockObject") && H_GET(del, "DeleteObject") && H_GET(mode, "SetBkMode") && H_GET(text, "TextOutA") && H_GET(size, "GetTextExtentPoint32A") &&
            H_GET(round_, "RoundRect") && H_GET(flush, "GdiFlush") && H_GET(colour, "SetTextColor") &&
            H_GET(ellipse, "Ellipse") && H_GET(poly, "Polygon") && H_GET(lineto, "LineTo") && H_GET(moveto, "MoveToEx") && H_GET(pen, "CreatePen") && (hint_bar.dc = cdc(NULL)) != NULL) state = 1;
#undef H_GET
    }
    hint_bar.which = which; hint_bar.for_w = dw; hint_bar.px = NULL;   /* (or a text too long for the first size would leave the bar before it) */
    if (state < 0) { hint_bar.px = NULL; return; }
    const char *s = hint_texts[which];
    void *dc = hint_bar.dc;
    for (int fs = dw / 58 < 12 ? 12 : dw / 58; ; fs--) {  /* as big as fits */
        void *f = font(-fs, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 4, 0, "Segoe UI"), *f0 = sel(dc, f);
        int pad = fs * 2 / 3, gap = fs / 3, x = pad * 2, sz[2], h = fs * 5 / 2;
        for (int paint = 0; paint < 2; paint++) {
            if (paint) {
                if (x + pad > dw * 96 / 100 && fs > 9) break;
                int w = x + pad, i = 0;
                if (hint_bar.bmp) { sel(dc, stock(21)); del(hint_bar.bmp); hint_bar.bmp = NULL; hint_bar.px = NULL; }
                RtBmi bi = {40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0};
                void *bits = NULL;
                hint_bar.bmp = dib(dc, &bi, 0, &bits, NULL, 0);
                if (!hint_bar.bmp || !bits) { hint_bar.bmp = NULL; break; }
                sel(dc, hint_bar.bmp);
                hint_bar.px = bits; hint_bar.w = w; hint_bar.h = h;
                for (i = 0; i < w * h; i++) hint_bar.px[i] = HINT_HOLE;
                void *b = brush(0x0030180Au), *b0 = sel(dc, b), *p0 = sel(dc, stock(8));
                round_(dc, 0, 0, w + 1, h + 1, h / 3, h / 3);
                sel(dc, b0); del(b); sel(dc, p0);
                mode(dc, 1);
            }
            x = pad * 2;
            for (const char *q = s; *q; ) {
                int key = *q == '[', n = 0;
                if (key) q++;
                while (q[n] && q[n] != '[' && !(key && q[n] == ']')) n++;
                int m = n;
                if (!key) while (m && q[m - 1] == ' ') m--;
                int lead = 0;
                if (!key) while (lead < m && q[lead] == ' ') lead++;
                if (m > lead || key) {
                    size(dc, q + lead, m - lead, sz);
                    const int icon = key ? hint_icon(which, q + lead, m - lead) : 0, d = fs * 5 / 3, y0 = (h - d) / 2;
                    int box = icon >= 1 && icon <= 8 ? d : key ? sz[0] + 2 * gap + 2 + (icon ? gap : 0) : sz[0];
                    if (paint && key && !icon) {                  /* a key: a light key box */
                        void *b = brush(0x00FFD98Cu), *b0 = sel(dc, b), *p0 = sel(dc, stock(8));
                        round_(dc, x, y0, x + box + 1, y0 + d + 1, fs / 4, fs / 4);
                        sel(dc, b0); del(b); sel(dc, p0);
                    }
                    if (paint && icon) {                          /* a controller button: dark, grey rim */
                        void *b = brush(0x001A1818u), *rim = pen(0, fs / 12 > 1 ? fs / 12 : 1, 0x00878282u), *b0 = sel(dc, b), *p0 = sel(dc, rim);
                        if (icon <= 8) ellipse(dc, x, y0, x + d, y0 + d);
                        else round_(dc, x, y0, x + box + 1, y0 + d + 1, d, d);
                        sel(dc, b0); del(b); sel(dc, p0); del(rim);
                    }
                    if (paint && icon >= 1 && icon <= 4) {        /* the PlayStation symbol, in its colour */
                        static const unsigned col[4] = {0x00E8B27Cu, 0x006666FFu, 0x00F869FFu, 0x00A0E240u};   /* (blue, red, pink, green) */
                        const int lw = fs / 7 > 2 ? fs / 7 : 2, cx = x + d / 2, cy = y0 + d / 2, r = d * 27 / 100;
                        void *sp = pen(0, lw, col[icon - 1]), *p0 = sel(dc, sp), *b0 = sel(dc, stock(5));   /* (5: no fill) */
                        if (icon == 1) { moveto(dc, cx - r, cy - r, NULL); lineto(dc, cx + r, cy + r); moveto(dc, cx + r, cy - r, NULL); lineto(dc, cx - r, cy + r); }
                        else if (icon == 2) ellipse(dc, cx - r, cy - r, cx + r + 1, cy + r + 1);
                        else if (icon == 3) { const int r2 = r * 9 / 10; int pt[8] = {cx - r2, cy - r2, cx + r2, cy - r2, cx + r2, cy + r2, cx - r2, cy + r2}; poly(dc, pt, 4); }
                        else { int pt[6] = {cx, cy - r, cx + r, cy + r * 3 / 4, cx - r, cy + r * 3 / 4}; poly(dc, pt, 3); }
                        sel(dc, p0); sel(dc, b0); del(sp);
                    }
                    if (paint && icon >= 5 && icon <= 8) {        /* Xbox: the letter in its colour */
                        static const unsigned col[4] = {0x0040C860u, 0x004848E8u, 0x00FF8040u, 0x0028C8FFu};   /* (green, red, blue, yellow) */
                        colour(dc, col[icon - 5]); text(dc, x + (d - sz[0]) / 2, (h - sz[1]) / 2, q + lead, m - lead);
                    }
                    if (paint && !(icon >= 1 && icon <= 8)) {
                        colour(dc, key && !icon ? 0x0030180Au : 0x00FFF4E8u);
                        text(dc, x + (key ? gap + 1 + (icon ? gap / 2 : 0) : 0), (h - sz[1]) / 2, q + lead, m - lead);
                    }
                    x += box + gap + (key ? 0 : n - m >= 2 ? pad : 0);
                }
                q += n;
                if (key && *q == ']') q++;
            }
        }
        sel(dc, f0); del(f);
        flush();
        if (hint_bar.px && hint_bar.w <= dw * 96 / 100) return;
        if (fs <= 9 || !hint_bar.bmp && x + pad <= dw * 96 / 100) return;
        hint_bar.px = fs <= 9 ? hint_bar.px : NULL;
    }
}
static void hint_draw(uint32_t *px, int w, int h)         /* into the finished picture, on the window's thread */
{
    int a = hint_alpha(host_us()) * 225 / 256, which = __atomic_load_n(&hint_now, __ATOMIC_ACQUIRE);
    if (a <= 0 || which <= 0 || which >= HINT_N || w < 320) return;
    if (hint_bar.which != which || hint_bar.for_w != w) hint_build(which, w);
    if (!hint_bar.px || hint_bar.w > w || hint_bar.h * 2 > h) return;
    int x0 = (w - hint_bar.w) / 2, y0 = h - hint_bar.h - h / 30;
    for (int y = 0; y < hint_bar.h; y++) {
        uint32_t *o = px + (size_t)(y0 + y) * (size_t)w + x0;
        const uint32_t *q = hint_bar.px + (size_t)y * (size_t)hint_bar.w;
        for (int x = 0; x < hint_bar.w; x++) if ((q[x] & 0xFFFFFFu) != HINT_HOLE) {
            uint32_t p = o[x], c = q[x], rb = ((p & 0xFF00FFu) * (uint32_t)(256 - a) + (c & 0xFF00FFu) * (uint32_t)a) >> 8 & 0xFF00FFu;
            uint32_t g = ((p & 0xFF00u) * (uint32_t)(256 - a) + (c & 0xFF00u) * (uint32_t)a) >> 8 & 0xFF00u;
            o[x] = 0xFF000000u | rb | g;
        }
    }
}
static int shape_look(void)                               /* once a picture: 1 = show it as 16:9 */
{
    static unsigned was[3];
    static int other;
    unsigned d[3];
    for (int i = 0; i < 3; i++) { unsigned n = __atomic_load_n(&shape_tris[i], __ATOMIC_RELAXED); d[i] = n - was[i]; was[i] = n; }
    if (d[0] + d[1] >= 100) {                             /* a 3D picture: 30 in a row decide */
        if ((d[1] > d[0]) != shape_wide) { if (++other >= 30) { shape_wide = !shape_wide; other = 0; } }
        else other = 0;
    }
    return shape_mode ? shape_mode == 2 : shape_wide;
}
static int shape_cw, shape_ch;                            /* the window's inside as I made it */
static void shape_window(int cw, int ch, int wide)        /* the window gets the new shape too, unless you made your own size */
{
    static int was = -1;
    static int (__stdcall *setpos)(void *, void *, int, int, int, int, unsigned);
    static int (__stdcall *metric)(int);
    if (was < 0) was = 0;
    if (wide == was || gx_full) return;
    was = wide;
    if (cw != shape_cw || ch != shape_ch) return;
    if (!setpos) {
        void *u = LoadLibraryA("user32.dll");
        setpos = (int (__stdcall *)(void *, void *, int, int, int, int, unsigned))GetProcAddress(u, "SetWindowPos");
        metric = (int (__stdcall *)(int))GetProcAddress(u, "GetSystemMetrics");
    }
    if (!setpos) return;
    int nw = wide ? ch * 16 / 9 : ch * 4 / 3, room = metric ? metric(0) : 0;
    if (room && nw > room * 96 / 100) nw = room * 96 / 100;
    RtRect r = {0, 0, nw, ch};
    shape_cw = nw;
    w_AdjustWindowRect(&r, 0x00CF0000u, 0);
    setpos(gx_hwnd, NULL, 0, 0, r.r - r.l, r.b - r.t, 0x4016u);   /* only the size, and without waiting for the window's thread */
}
static void pic_show(const uint32_t *px, int w, int h, int ready)   /* Windows allows this from any thread; ready: leave it as it is */
{
    if (!gx_hwnd || !w) return;
    void *dc = w_GetDC(gx_hwnd);
    if (!dc) return;
    RtRect cr;
    w_GetClientRect(gx_hwnd, &cr);
    const int wide = shape_look(), an = wide ? 16 : 4, ad = wide ? 9 : 3;
    int cw = cr.r - cr.l, ch = cr.b - cr.t, dw = cw, dh = cw * ad / an;
    shape_window(cw, ch, wide);
    if (dh > ch) { dh = ch; dw = ch * an / ad; }
    int dx = (cw - dw) / 2, dy = (ch - dh) / 2;
    gx_pic_x = dx; gx_pic_y = dy; gx_pic_w = dw; gx_pic_h = dh;
    if (dx > 0) { w_PatBlt(dc, 0, 0, dx, ch, 0x42u); w_PatBlt(dc, dx + dw, 0, cw - dx - dw, ch, 0x42u); }
    if (dy > 0) { w_PatBlt(dc, 0, 0, cw, dy, 0x42u); w_PatBlt(dc, 0, dy + dh, cw, ch - dy - dh, 0x42u); }
    static uint32_t *big;
    static uint32_t even[EFB_W * EFB_H];
    if (!big) big = malloc((size_t)PIC_MAX_W * PIC_MAX_H * 4);
    if (!ready && pic_nice && big && dw >= w && dh >= h && dw <= PIC_MAX_W && dh <= PIC_MAX_H) {
        pic_smooth(px, even, w, h);
        pic_enlarge(even, w, h, big, dw, dh);
        px = big; w = dw; h = dh;
    }
    if (!ready && px != big && hint_alpha(host_us())) { memcpy(even, px, (size_t)w * (size_t)h * 4); px = even; }
    hint_draw((uint32_t *)px, w, h);                      /* (never into the game's own picture) */
    RtBmi bi = {40, w, -h, 1, 32, 0, 0, 0, 0, 0, 0};
    w_SetStretchBltMode(dc, 3);
    w_StretchDIBits(dc, dx, dy, dw, dh, 0, 0, w, h, px, &bi, 0, 0x00CC0020u);
    w_ReleaseDC(gx_hwnd, dc);
}
static void gx_put32(uint8_t *p, uint32_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24); }
static void gx_save_screen(void)                          /* native_screen.bmp next to the report */
{
    if (!gx_shown_w || !gx_shown_h) return;
    char path[1100];
    snprintf(path, sizeof path, "%s", g_report_path);
    char *s = strrchr(path, '/'), *s2 = strrchr(path, '\\');
    if (!s || (s2 && s2 > s)) s = s2;
    size_t at = s ? (size_t)(s + 1 - path) : 0;
    snprintf(path + at, sizeof path - at, "native_screen.bmp");
    FILE *f = fopen(path, "wb");
    if (!f) return;
    int w = gx_shown_w, h = gx_shown_h, row = (w * 3 + 3) & ~3;
    uint8_t hd[54];
    memset(hd, 0, sizeof hd);
    hd[0] = 'B'; hd[1] = 'M';
    gx_put32(hd + 2, 54u + (uint32_t)row * (uint32_t)h); gx_put32(hd + 10, 54); gx_put32(hd + 14, 40);
    gx_put32(hd + 18, (uint32_t)w); gx_put32(hd + 22, (uint32_t)h); hd[26] = 1; hd[28] = 24;
    gx_put32(hd + 34, (uint32_t)row * (uint32_t)h);
    fwrite(hd, 1, sizeof hd, f);
    static uint8_t line[EFB_W * 3 + 4];
    memset(line, 0, sizeof line);
    for (int y = h - 1; y >= 0; y--) {
        for (int x = 0; x < w; x++) {
            uint32_t p = gx_shown[(size_t)y * (size_t)w + (size_t)x];
            line[3 * x] = (uint8_t)p; line[3 * x + 1] = (uint8_t)(p >> 8); line[3 * x + 2] = (uint8_t)(p >> 16);
        }
        fwrite(line, 1, (size_t)row, f);
    }
    fclose(f);
}

/* WiiBrew layout: first byte left/right/down/up/plus, second byte 2/1/B/A/minus/-/-/home */
#define WB_LEFT 0x0100
#define WB_RIGHT 0x0200
#define WB_DOWN 0x0400
#define WB_UP 0x0800
#define WB_PLUS 0x1000
#define WB_TWO 0x0001
#define WB_ONE 0x0002
#define WB_B 0x0004
#define WB_A 0x0008
#define WB_MINUS 0x0010
#define WB_HOME 0x0080

/* The controller's right stick: while the game has the Wii Remote's camera on (menus that
   want pointing) it moves the pointer; otherwise a quick push swings the sword that way. */
static float pad_px, pad_py;
/* Asking Windows about keys, the mouse and the controller can take 20-30 ms while the window is
   being painted. So a thread of its own asks, 125 times a second, and the game's thread takes the newest
   answer. Without that thread (tests) the game's thread asks itself. */
typedef struct { uint8_t key[256], pad[16], pads[5][16], kb_key[256]; int front, cur_ok, cli_ok, cur[2], cli[2], slot, pads_ok, kb_cli[2], kb_cli_ok; } InSnap;   /* front: 1 the console, 2 the game window */
static InSnap in_snap[4], in_cur;                         /* 4 places in turn, so the one being read is never written */
static int in_newest = -1;
static volatile int in_rumble[5];                         /* which controllers the game wants to shake */
/* ---- your own controls: DATA/native_controls.txt, written by the launcher menu's Controls page ----
   Two keys (Windows key numbers) and two controller buttons for every action. Controller codes:
   1..16 = the bits of XInput's button word, 17 LT, 18 RT, 0 nothing. */
enum { C_UP, C_DOWN, C_LEFT, C_RIGHT, C_OK, C_BACK, C_ONE, C_TWO, C_PLUS, C_MINUS, C_HOME,
       C_STRIKE, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST, C_BLOCK, C_FSTRIKE, C_PUSH, C_GRAB, C_FORCE, C_DODGE,
       C_Q_UP, C_Q_DOWN, C_Q_LEFT, C_Q_RIGHT, C_Q_SHAKE, C_N };
enum { P_LT = 17, P_RT, P_N };
typedef struct { const char *id; uint8_t k1, k2, p1, p2; } Bind;
/* The controller buttons sit where the TFU2 port has them (its layout, by Wastelander121, is like the Xbox 360 version):
   A dodge (TFU2: jump), X strike, B Force push, Y Force strike (lightning), RT grab and throw (grip), LT block, LB dodge (dash). */
static const Bind bind_default[C_N] = {
    {"move_up", 'W', 0, 0, 0}, {"move_down", 'S', 0, 0, 0}, {"move_left", 'A', 0, 0, 0}, {"move_right", 'D', 0, 0, 0},
    {"ok", 0x0D, 0x20, 13, 0}, {"back", 0x1B, 0x08, 14, 0}, {"one", '1', 0, 15, 0}, {"two", '4', 0, 16, 0},
    {"plus", 0xBB, 0x6B, 5, 0}, {"minus", 0xBD, 0x6D, 6, 0}, {"home", 'H', 0, 11, 0},
    {"strike", 0, 0, 15, 0}, {"swing_left", 'X', 0, 0, 0}, {"swing_right", 'C', 0, 0, 0}, {"swing_up", 'T', 0, 0, 0},
    {"swing_down", 'G', 0, 0, 0}, {"thrust", 'R', 0, 8, 0}, {"block", 'Z', 0, P_LT, 0}, {"force_strike", 'F', 0, 16, 0},
    {"force_push", '2', 'Q', 14, 0}, {"grab", '3', 'E', P_RT, 0}, {"force_hold", 0x11, 0, 10, 0}, {"dodge", 0, 0, 9, 0},
    {"qte_up", 'W', 0x26, 16, 0}, {"qte_down", 'S', 0x28, 13, 0}, {"qte_left", 'A', 0x25, 15, 0}, {"qte_right", 'D', 0x27, 14, 0},
    {"qte_shake", 0x20, 0, P_RT, 0}};
static Bind bind[C_N];
static int bind_ready, bind_own, bind_ver;
static int pad_down(int p, const uint8_t *st)
{
    if (!p) return 0;
    if (p == P_LT) return st[6] > 30;
    if (p == P_RT) return st[7] > 80;
    return ((st[4] | st[5] << 8) >> (p - 1)) & 1;
}
static int pad_act(int a, const uint8_t *st) { return pad_down(bind[a].p1, st) || pad_down(bind[a].p2, st); }
static int pad_busy(const uint8_t *st) { return st[4] || st[5] || st[6] > 60 || st[7] > 60; }
static void in_players(InSnap *o, uint64_t hu);
static int pad_pushed(const uint8_t *st)                  /* a stick or trigger clearly pushed (a drifting one never gets there) */
{
    for (int k = 8; k < 16; k += 2) { const int v = (int16_t)(st[k] | st[k + 1] << 8); if (v > 24000 || v < -24000) return 1; }
    return st[6] > 120 || st[7] > 120;
}
static void in_ask(InSnap *o)
{
    static const uint8_t keys[] = {1, 2, 4, 8, 0x0D, 0x10, 0x1B, 0x20, 0x25, 0x26, 0x27, 0x28, '1', '2', 'A', 'C', 'D', 'E', 'F', 'G',
                                   'H', 0x09, 'Q', 'R', 'S', 'T', 'V', 'W', 'X', 'Z', 'B', 'I', 'J', 'K', 'L', 'Y', 0x11, 0x6B, 0x6D, 0xBB, 0xBD};
    memset(o, 0, sizeof *o);
    void *f = p_GetForegroundWindow ? p_GetForegroundWindow() : NULL;
    o->front = f && gx_hwnd && f == gx_hwnd ? 2 : f && f == GetConsoleWindow() ? 1 : 0;
    if (o->front) {
        for (size_t i = 0; i < sizeof keys; i++) o->key[keys[i]] = (uint8_t)key_ask(keys[i]);
        for (int a = 0; a < C_N; a++) {                    /* and whatever you have chosen yourself */
            if (bind[a].k1) o->key[bind[a].k1] = (uint8_t)key_ask(bind[a].k1);
            if (bind[a].k2) o->key[bind[a].k2] = (uint8_t)key_ask(bind[a].k2);
        }
        o->cur_ok = w_GetCursorPos && w_GetCursorPos(o->cur);
        if (o->cur_ok && o->front == 2) { o->cli[0] = o->cur[0]; o->cli[1] = o->cur[1]; o->cli_ok = w_ScreenToClient(gx_hwnd, o->cli) != 0; }
    }
    /* every controller, and who is which player */
    int ok = 0;
    if (p_XInputGetState) {
        const int xm = pad_x_mask;
        for (int d = 0; d < 4; d++) if ((xm >> d & 1) && p_XInputGetState((unsigned)d, o->pads[d]) == 0) ok |= 1 << d;
        if (hid_there() && p_XInputGetState(4, o->pads[4]) == 0) ok |= 16;
    }
    o->pads_ok = ok;
    in_players(o, host_us());
}
/* Who is which player, and what player 1 gets to see. */
static void in_players(InSnap *o, uint64_t hu)
{
    static uint16_t x_was[5];
    static uint8_t push_was[5];
    static uint64_t sb_at[5];                             /* Start or Back alone pressed first: player 1 only if no join follows */
    static uint64_t calm_since[5];                        /* since when its buttons have all been up (a press counts only after 0.5 s
                                                             of that: some controllers send stray buttons as they appear) */
    static int hold_ok[5];                                /* this hold of buttons began after a calm half second */
    static uint8_t kb_was[256];
    static int kb_combo_was, kb_seen;
    static uint64_t kb_at;                                /* left click or Space alone first: it counts only if no join follows */
    static uint64_t gone[WM_DEVS];                        /* since when a player's controller has been missing */
    const int ok = o->pads_ok;
    int kb_new = 0, kb_other = 0;
    if (o->front == 2) {
        if (kb_seen)                                      /* (keys already held when the window came to the front don't count) */
            for (int i = 0; i < 256; i++) if (o->key[i] && !kb_was[i]) { kb_new = 1; if (i != 0x01 && i != 0x20) kb_other = 1; }
        memcpy(kb_was, o->key, 256); kb_seen = 1;
    } else { memset(kb_was, 0, sizeof kb_was); kb_seen = 0; kb_at = 0; }
    const int kb_combo = o->front == 2 && o->key[0x01] && o->key[0x20];   /* left click + Space */
    for (int p = 0; p < WM_DEVS; p++) {
        const int d = ply_dev[p];
        if (d < 0 || d > 4 || (ok >> d & 1)) gone[p] = 0;
        else if (!gone[p]) gone[p] = hu ? hu : 1;
        else if (hu - gone[p] > 2000000) { ply_dev[p] = -1; gone[p] = 0; }   /* unplugged or its battery empty: free again */
    }
    const int alone = ply_dev[1] < 0;
    for (int d = 0; d < 5; d++) {
        if (!(ok >> d & 1)) { x_was[d] = 0; push_was[d] = 1; calm_since[d] = 0; sb_at[d] = 0; continue; }
        const uint8_t *q = o->pads[d];
        const uint16_t x = (uint16_t)(q[4] | q[5] << 8);
        const uint8_t push = (uint8_t)pad_pushed(q);
        if (!x) { if (!calm_since[d]) calm_since[d] = hu; hold_ok[d] = 0; }
        else if (!x_was[d]) { hold_ok[d] = calm_since[d] && hu - calm_since[d] >= 500000; calm_since[d] = 0; }
        const uint16_t press = hold_ok[d] ? (uint16_t)(x & ~x_was[d]) : 0;
        const int combo = hold_ok[d] && (x & 0x0030) == 0x0030 && (x_was[d] & 0x0030) != 0x0030;   /* Back + Start, just now */
        if (ply_dev[0] != d && ply_dev[1] != d) {
            if (combo && ply_dev[0] >= 0 && alone) { sb_at[d] = 0; ply_dev[1] = d; }              /* joins */
            else if (ply_dev[0] < 0 || (alone && ply_dev[0] == 5)) {   /* player 1 is free, or plays with the keyboard: this controller now */
                if ((press & ~0x0030) || (push && !push_was[d])) ply_dev[0] = d;
                else if (press) sb_at[d] = hu;            /* Start or Back alone: wait a moment, it may become the join */
                else if (sb_at[d] && hu - sb_at[d] > 250000 && (x & 0x0030) != 0x0030) { ply_dev[0] = d; sb_at[d] = 0; }
            }
        }
        x_was[d] = x; push_was[d] = push;
    }
    int kb = ply_dev[0] == 5 ? 0 : ply_dev[1] == 5 ? 1 : -1;
    if (kb >= 0) kb_at = 0;
    else if (kb_combo && !kb_combo_was && ply_dev[0] >= 0 && ply_dev[1] < 0) { ply_dev[1] = 5; kb = 1; kb_at = 0; }   /* joins */
    else if (ply_dev[0] < 0 || ply_dev[1] < 0) {          /* player 1 is free, or alone with a controller: the keyboard now */
        if (kb_other) { ply_dev[0] = 5; kb = 0; kb_at = 0; }
        else if (kb_new) kb_at = hu;
        else if (kb_at && hu - kb_at > 250000 && !kb_combo) { ply_dev[0] = 5; kb = 0; kb_at = 0; }
    } else kb_at = 0;
    kb_combo_was = kb_combo;
    if (kb > 0) { o->kb_cli[0] = o->cli[0]; o->kb_cli[1] = o->cli[1]; o->kb_cli_ok = o->cli_ok && o->front == 2; memcpy(o->kb_key, o->key, 256); }   /* player 2's */
    if (ply_dev[0] != 5 && (kb > 0 || ply_dev[0] >= 0)) { memset(o->key, 0, sizeof o->key); o->cur_ok = o->cli_ok = 0; }   /* they don't move player 1 */
    const int p1 = ply_dev[0];
    o->slot = -1;
    if (p1 >= 0 && p1 < 5 && (ok >> p1 & 1)) { o->slot = p1; memcpy(o->pad, o->pads[p1], 16); }
    else if (p1 < 0)                                      /* nothing used yet: a controller that is there gives the hints, but presses nothing */
        for (int d = 4; d >= 0; d--) if (ok >> d & 1) { if (ply_dev[1] != d) o->slot = d; if (d == 4) break; }
    if (o->slot >= 0) __atomic_store_n(&pad_seen, o->slot, __ATOMIC_RELEASE);
}
static unsigned long __stdcall in_thread(void *arg)
{
    thr_name = "keys and controller";
    (void)arg;
    int was[5] = {0};
    for (int n = 0;; n = (n + 1) & 3) {
        in_ask(&in_snap[n]);
        __atomic_store_n(&in_newest, n, __ATOMIC_RELEASE);
        for (int d = 0; d < 5; d++) {
            const int want = in_rumble[d];
            if (want == was[d] || !p_XInputSetState) continue;
            uint16_t v[2] = {(uint16_t)(want ? 42000 : 0), (uint16_t)(want ? 30000 : 0)};
            p_XInputSetState((unsigned)d, v);
            was[d] = want;
        }
        Sleep(8);
    }
    return 0;
}
static int in_on(void) { return __atomic_load_n(&in_newest, __ATOMIC_ACQUIRE) >= 0; }
static void in_take(void) { int n = __atomic_load_n(&in_newest, __ATOMIC_ACQUIRE); if (n >= 0) in_cur = in_snap[n]; }
static int key(int vk) { return in_on() ? in_cur.key[vk & 255] : key_ask(vk); }
static int held(int a) { return (bind[a].k1 && key(bind[a].k1)) || (bind[a].k2 && key(bind[a].k2)); }
static int bound(int vk) { for (int a = 0; a < C_N; a++) if (bind[a].k1 == vk || bind[a].k2 == vk) return 1; return 0; }
static int alias(int vk) { return !bound(vk) && key(vk); }   /* a second key that always worked, unless you gave it something else */

static int used_pad = -1;                                  /* what you touched last: 1 controller, 0 keyboard */
static int icon_style(void)                                /* 0 keyboard, 1 Xbox, 2 PlayStation, 3 Switch */
{
    int pad = used_pad < 0 ? pad_slot >= 0 : used_pad;
    if (!pad || pad_slot < 0) return 0;
    return pad_slot != 4 ? 1 : hid.kind == HP_SWITCH ? 3 : 2;
}
static const char *key_word(int vk, char *o)
{
    static const struct { int vk; const char *n; } sp[] = {{0x20, "Space"}, {0x0D, "Enter"}, {0x1B, "Esc"}, {0x08, "Back"}, {0x10, "Shift"},
        {0x11, "Ctrl"}, {0x09, "Tab"}, {0x25, "Left"}, {0x26, "Up"}, {0x27, "Right"}, {0x28, "Down"}, {0x6B, "Num +"}, {0x6D, "Num -"}, {0x04, "Mouse 3"}, {0x05, "Mouse 4"},
        {0x06, "Mouse 5"}, {0xBB, "+"}, {0xBD, "-"}, {0xBC, ","}, {0xBE, "."}};
    for (size_t i = 0; i < sizeof sp / sizeof *sp; i++) if (sp[i].vk == vk) return sp[i].n;
    if (!vk) return "-";
    if ((vk >= 'A' && vk <= 'Z') || (vk >= '0' && vk <= '9')) snprintf(o, 12, "%c", vk);
    else if (vk >= 0x60 && vk <= 0x69) snprintf(o, 12, "Num %d", vk - 0x60);
    else snprintf(o, 12, "Key %d", vk);
    return o;
}
static const char *pad_word(int p, int style)
{
    static const char *const xb[P_N] = {"-", "D-up", "D-down", "D-left", "D-right", "Start", "Back", "LS", "RS", "LB", "RB", "Guide", "Pad", "A", "B", "X", "Y", "LT", "RT"};
    static const char *const ps[P_N] = {"-", "D-up", "D-down", "D-left", "D-right", "Options", "Create", "L3", "R3", "L1", "R1", "PS", "Pad", "Cross", "Circle", "Square", "Triangle", "L2", "R2"};
    static const char *const sw[P_N] = {"-", "D-up", "D-down", "D-left", "D-right", "+", "-", "LS", "RS", "L", "R", "Home", "Pad", "A", "B", "Y", "X", "ZL", "ZR"};
    return p < 0 || p >= P_N ? "-" : style == 2 ? ps[p] : style == 3 ? sw[p] : xb[p];
}
static void bind_hints(void)                               /* the help bar names your keys */
{
    static char h[HINT_N][400];
    char t[10][12];
#define KW(a, i) (bind[a].k1 ? key_word(bind[a].k1, t[i]) : key_word(bind[a].k2, t[i]))
    snprintf(h[HINT_FIGHT], 400, "[%s] [%s] [%s] [%s] move   [Left click] strike   [Right click] block   [%s] dodge   [%s] Force strike   [%s] Force push   [%s] grab + throw   [%s] thrust",
             KW(C_UP, 0), KW(C_LEFT, 1), KW(C_DOWN, 2), KW(C_RIGHT, 3), bind[C_OK].k2 ? key_word(bind[C_OK].k2, t[4]) : KW(C_OK, 4),
             KW(C_FSTRIKE, 5), KW(C_PUSH, 6), KW(C_GRAB, 7), KW(C_THRUST, 8));
    hint_texts[HINT_FIGHT] = h[HINT_FIGHT];
    for (int st = 1; st <= 3; st++) {
        const int f = st == 1 ? HINT_PAD_FIGHT : st == 2 ? HINT_PS_FIGHT : HINT_SW_FIGHT;
#define PW(a) pad_word(bind[a].p1 ? bind[a].p1 : bind[a].p2, st)
        snprintf(h[f], 400, "[%s] strike   [%s] block   [%s] dodge   [%s] Force strike   [%s] Force push   [%s] grab + throw   [Right stick] strike that way",
                 PW(C_STRIKE), PW(C_BLOCK), PW(C_OK), PW(C_FSTRIKE), PW(C_PUSH), PW(C_GRAB));
        hint_texts[f] = h[f];
    }
    snprintf(h[HINT_Q_DIR], 400, "SABER LOCK:   [%s] [%s] [%s] [%s] press what the lock shows: up, left, down, right",
             KW(C_Q_UP, 0), KW(C_Q_LEFT, 1), KW(C_Q_DOWN, 2), KW(C_Q_RIGHT, 3));
    snprintf(h[HINT_Q_SHAKE], 400, "SABER LOCK:   press [%s] or any direction again and again", KW(C_Q_SHAKE, 0));
    snprintf(h[HINT_Q_PRS], 400, "SABER LOCK:   [%s] [%s] [%s] attack   [%s] stab   [%s] Force",
             KW(C_Q_LEFT, 0), KW(C_Q_DOWN, 1), KW(C_Q_RIGHT, 2), KW(C_Q_UP, 3), KW(C_Q_SHAKE, 4));
    snprintf(h[HINT_QP_DIR], 400, "SABER LOCK:   [%s] up   [%s] left   [%s] down   [%s] right   (D-pad and sticks work too)",
             pad_word(bind[C_Q_UP].p1, 1), pad_word(bind[C_Q_LEFT].p1, 1), pad_word(bind[C_Q_DOWN].p1, 1), pad_word(bind[C_Q_RIGHT].p1, 1));
    snprintf(h[HINT_QP_SHAKE], 400, "SABER LOCK:   press [%s] or any direction again and again", pad_word(bind[C_Q_SHAKE].p1, 1));
    snprintf(h[HINT_QP_PRS], 400, "SABER LOCK:   [%s] [%s] [%s] attack   [%s] stab   [%s] Force",
             pad_word(bind[C_Q_LEFT].p1, 1), pad_word(bind[C_Q_DOWN].p1, 1), pad_word(bind[C_Q_RIGHT].p1, 1), pad_word(bind[C_Q_UP].p1, 1), pad_word(bind[C_Q_SHAKE].p1, 1));
    for (int i = HINT_Q_DIR; i <= HINT_QP_PRS; i++) hint_texts[i] = h[i];
#undef KW
#undef PW
    hint_bar.which = -1;                                   /* paint it again */
}
static char nand_root[1100];
static void saber_load(void)                               /* native_sabers.txt: lines "blue = purple" */
{
    char path[1200], line[128], a[32], b[32];
    int m[SC_N], any = 0;
    for (int c = 0; c < SC_N; c++) m[c] = -1;
    snprintf(path, sizeof path, "%s/../native_sabers.txt", nand_root);
    FILE *f = fopen(path, "r");
    if (f) {
        while (fgets(line, sizeof line, f)) {
            if (line[0] == '#' || sscanf(line, " %31[a-zA-Z] = %31[a-zA-Z]", a, b) != 2) continue;
            int fa = -1, fb = -1;
            for (int c = 0; c < SC_N; c++) { if (!_stricmp(a, saber_name[c])) fa = c; if (!_stricmp(b, saber_name[c])) fb = c; }
            if (fa >= 0 && fa < SC_WHITE && fb >= 0) { m[fa] = fb; if (fb != fa) any = 1; }
        }
        fclose(f);
    } else if ((f = fopen(path, "w"))) {                   /* the first time: a file to fill in */
        fputs("# Lightsaber colours for Lightsaber Duels PC. A line \"blue = purple\" draws every blue blade purple.\n"
              "# Colours: red orange yellow green cyan blue purple pink white. Lines starting with # do nothing.\n"
              "# In the game, F5 gives all blades one colour after another (and then back to these).\n"
              "# Anakin, Obi-Wan, Grievous: blue. Ahsoka, Kit Fisto: green. Mace Windu: purple. Plo Koon: yellow.\n"
              "# Count Dooku, Asajj Ventress: red.\n"
              "# blue = purple\n# green = yellow\n# red = orange\n", f);
        fclose(f);
    }
    for (int c = 0; c < SC_N; c++) saber_map[c] = m[c];
    saber_any = any;
}
static void bind_load(void)                                /* at the start, then every 3 s */
{
    static uint64_t next;
    uint64_t t = host_us();
    if (t < next && bind_ready) return;
    next = t + 3000000u;
    saber_load();
    Bind fresh[C_N];
    memcpy(fresh, bind_default, sizeof fresh);
    char path[1200], line[128], id[32];
    snprintf(path, sizeof path, "%s/../native_controls.txt", nand_root);
    FILE *f = fopen(path, "r");
    bind_own = 0;
    if (f) {
        int has_dodge = 0;                                 /* a layout saved before there was a dodge button: LB may be block there */
        while (fgets(line, sizeof line, f)) {
            unsigned k1, k2, p1, p2;
            if (sscanf(line, "%31s %u %u %u %u", id, &k1, &k2, &p1, &p2) != 5 || k1 > 255 || k2 > 255 || p1 >= P_N || p2 >= P_N) continue;
            if (!strcmp(id, "dodge")) has_dodge = 1;
            for (int a = 0; a < C_N; a++)
                if (!strcmp(id, fresh[a].id)) { fresh[a].k1 = (uint8_t)k1; fresh[a].k2 = (uint8_t)k2; fresh[a].p1 = (uint8_t)p1; fresh[a].p2 = (uint8_t)p2; bind_own = 1; }
        }
        if (bind_own && !has_dodge) fresh[C_DODGE].p1 = 0;
        fclose(f);
    }
    if (!bind_ready || memcmp(fresh, bind, sizeof bind)) {
        memcpy(bind, fresh, sizeof bind);
        bind_ready = 1; bind_ver++;
        bind_hints();
    }
}

/* ---- button icons over the game's saber lock arrows ----
   The lock screens show Wii Remote arrows (128 x 128 pictures, one per direction, placed as a cross).
   In their places the port draws your key or your controller's button: a holo-projector plate that
   points the way, with a lightsaber edge at its tip. Everything is drawn here from lines, so it is
   sharp at any size and needs no font. */
typedef struct { float x, y; } QiPt;
static float qi_seg(float px, float py, float ax, float ay, float bx, float by)
{
    float dx = bx - ax, dy = by - ay, l = dx * dx + dy * dy, t = l > 0 ? ((px - ax) * dx + (py - ay) * dy) / l : 0;
    t = t < 0 ? 0 : t > 1 ? 1 : t;
    dx = px - ax - t * dx; dy = py - ay - t * dy;
    return sqrtf(dx * dx + dy * dy);
}
static float qi_poly(float px, float py, const QiPt *v, int n)     /* negative inside */
{
    float d = 1e9f;
    int in = 0;
    for (int i = 0, j = n - 1; i < n; j = i++) {
        float s = qi_seg(px, py, v[j].x, v[j].y, v[i].x, v[i].y);
        if (s < d) d = s;
        if ((v[i].y > py) != (v[j].y > py) && px < (v[j].x - v[i].x) * (py - v[i].y) / (v[j].y - v[i].y) + v[i].x) in = !in;
    }
    return in ? -d : d;
}
static float qi_01(float v) { return v < 0 ? 0 : v > 1 ? 1 : v; }
static void qi_over(float *c, float r, float g, float b, float a)     /* c: premultiplied r g b a */
{
    a = qi_01(a);
    c[0] = r * a + c[0] * (1 - a); c[1] = g * a + c[1] * (1 - a); c[2] = b * a + c[2] * (1 - a); c[3] = a + c[3] * (1 - a);
}
/* Angular letters on a 4 x 6 grid: pairs of digits are points, a space starts a new stroke. */
static const char *qi_glyph(int ch)
{
    static const char *const az[26] = {
        "0601103041 4146 0444", "00063645443303 3342413000 0030", "4130100105 0516 163645", "00062645412000", "40000646 0333", "400006 0333",
        "4130100105 05163645 4543 4323", "0006 4046 0343", "1030 2026 1636", "3035261605", "0006 4003 1346", "000646", "0600234046", "06004640",
        "1030414536160501 10", "06003041 4233 3303", "1030414536160501 10 2446", "06003041423303 2346", "41301001021344453616 05", "0040 2026",
        "000516364540", "002640", "0016233640", "0046 4006", "002340 2326", "00400646"};
    static const char *const num[10] = {"103041453616050110 1531", "1120 2026 1636", "0110304142 420646", "0110304142332313 33444536160505",
                                        "3036 3004 0444", "400003 33444536 3616 05", "3010011605 05 0516364544 4433 0333", "004016", "13020110304142331304 051636454433 3313 0405", "4313020110304145 4536 1636"};
    if (ch >= 'a' && ch <= 'z') ch -= 32;
    if (ch >= 'A' && ch <= 'Z') return az[ch - 'A'];
    if (ch >= '0' && ch <= '9') return num[ch - '0'];
    return ch == '+' ? "2125 0343" : ch == '-' ? "0343" : ch == ',' ? "2516" : ch == '.' ? "2526" : "";
}
typedef struct { float ax, ay, bx, by; } QiLine;
static int qi_word(const char *w, float cx, float cy, float h, QiLine *out, int max)
{
    int len = (int)strlen(w), n = 0;
    const float u = h / 6.0f, adv = 5.4f * u, x0 = cx - (len * adv - 1.4f * u) / 2, y0 = cy - h / 2;
    for (int i = 0; i < len; i++) {
        const char *g = qi_glyph((unsigned char)w[i]);
        int have = 0;
        float lx = 0, ly = 0;
        while (*g) {
            if (*g == ' ') { have = 0; g++; continue; }
            const float x = x0 + i * adv + (g[0] - '0') * u, y = y0 + (g[1] - '0') * u;
            if (have && n < max) out[n++] = (QiLine){lx, ly, x, y};
            lx = x; ly = y; have = 1; g += 2;
        }
    }
    return n;
}
/* One button: a steel medallion with the key on it and a lit lightsaber chevron beyond it that points the way.
   dir: 0 up, 1 down, 2 left, 3 right, 4 up-right. Sizes are in the game picture's 128 pixels. */
static void qi_plate(float *img, int S, float cx, float cy, int dir, const float *tint, const char *word, int sign)
{
    static const float way[5][2] = {{0, -1}, {0, 1}, {-1, 0}, {1, 0}, {0.7071f, -0.7071f}};
    const float wx = way[dir][0], wy = way[dir][1], sc = (float)S / 128.0f, R = 15.5f;
    QiLine ln[80];
    int nl = 0;
    const int len = word ? (int)strlen(word) : 0;
    if (word) nl = qi_word(word, cx, cy, len <= 1 ? 14.0f : len == 2 ? 11.5f : len == 3 ? 9.0f : len == 4 ? 7.0f : len == 5 ? 5.8f : 4.6f, ln, 80);
#define L(a, b, c, d) ln[nl++] = (QiLine){cx + (a), cy + (b), cx + (c), cy + (d)}
    if (sign == 1) { L(-6.5f, 4, 0, -6); L(0, -6, 6.5f, 4); L(6.5f, 4, -6.5f, 4); }              /* triangle */
    if (sign == 2) { L(-5.5f, -5.5f, 5.5f, 5.5f); L(5.5f, -5.5f, -5.5f, 5.5f); }                 /* cross */
    if (sign == 3) { L(-5.5f, -5.5f, 5.5f, -5.5f); L(5.5f, -5.5f, 5.5f, 5.5f); L(5.5f, 5.5f, -5.5f, 5.5f); L(-5.5f, 5.5f, -5.5f, -5.5f); }
    if (sign == 4)                                                                               /* circle */
        for (int i = 0; i < 16; i++) {
            float a = i * 0.3926991f, b = (i + 1) * 0.3926991f;
            L(6.5f * cosf(a), 6.5f * sinf(a), 6.5f * cosf(b), 6.5f * sinf(b));
        }
    if (sign >= 5) {                                                                             /* 5 up, 6 down, 7 left, 8 right */
        const float ax = way[sign - 5][0], ay = way[sign - 5][1];
        L(ax * 7, ay * 7, -ax * 5 - ay * 7, -ay * 5 + ax * 7);
        L(ax * 7, ay * 7, -ax * 5 + ay * 7, -ay * 5 - ax * 7);
        L(-ax * 5 - ay * 7, -ay * 5 + ax * 7, -ax * 5 + ay * 7, -ay * 5 - ax * 7);
    }
#undef L
    const float thick = len > 3 ? 0.65f : len > 1 ? 1.05f : 1.6f;
    const int x0 = (int)((cx - 30) * sc), x1 = (int)((cx + 30) * sc), y0 = (int)((cy - 30) * sc), y1 = (int)((cy + 30) * sc);
    for (int py = y0 < 0 ? 0 : y0; py < y1 && py < S; py++)
        for (int px = x0 < 0 ? 0 : x0; px < x1 && px < S; px++) {
            const float x = (px + 0.5f) / sc, y = (py + 0.5f) / sc, aa = 1.0f / sc;
            float *c = img + 4 * (py * S + px);
            const float r = sqrtf((x - cx) * (x - cx) + (y - cy) * (y - cy));
            const float u = (x - cx) * wx + (y - cy) * wy, v = -(x - cx) * wy + (y - cy) * wx;   /* along / across the way */
#define COV(d) qi_01(0.5f - (d) / aa)
            qi_over(c, 0, 0, 0, 0.45f * qi_01((R + 3 - r) / 3));                                 /* shadow */
            if (r < R + 1) {                                                                     /* steel with grooves */
                const float metal = 0.55f + 0.35f * sinf((x - y) * 0.22f);
                qi_over(c, metal * 0.8f, metal * 0.84f, metal * 0.9f, COV(r - R));
                float turn = atan2f(y - cy, x - cx) * 2.546479f + 16.0f;
                if (r > R - 3.4f && turn - (int)turn < 0.12f) qi_over(c, 0.1f, 0.1f, 0.12f, COV(r - R));
                qi_over(c, 0.06f, 0.07f, 0.09f, COV(r - (R - 3.4f)));
            }
            float e = qi_seg(u, v, 23.5f, 0, 17.0f, 8.5f), e2 = qi_seg(u, v, 23.5f, 0, 17.0f, -8.5f);   /* the blade */
            if (e2 < e) e = e2;
            if (e < 8.0f) {
                qi_over(c, tint[0], tint[1], tint[2], 0.9f * expf(-e * e / 7.0f));
                qi_over(c, 1, 1, 1, COV(e - 1.1f));
            }
            if (r < R) {                                                                         /* the key */
                float t = 1e9f;
                for (int i = 0; i < nl; i++) { float d = qi_seg(x, y, ln[i].ax, ln[i].ay, ln[i].bx, ln[i].by); if (d < t) t = d; }
                qi_over(c, tint[0], tint[1], tint[2], COV(t - thick - 0.9f));
                qi_over(c, 1, 1, 1, COV(t - thick + 0.3f));
            }
#undef COV
        }
}
static const struct { uint64_t hash; int faded; } qte_art[7] = {
    {0x834F694C84702321ull, 0}, {0x782880B8D95D0DC4ull, 0}, {0x85FCB9B9759D1EB6ull, 0}, {0x91905ADF4560D92Full, 0},
    {0xB98B4382F0FDE9BBull, 0}, {0x1E49D274660BB1E8ull, 1}, {0x22CB0C005B7833E7ull, 1}};   /* up down left right stab, stab faint, all four faint */
#define QTE_PX 256
static unsigned long long qte_icons_made;
/* KOTOR 2's own button pictures, if they were copied to DATA/LightsaberDuelsPC_buttons: 32-bit TGA.
   Asked for by the XInput code A 13, B 14, X 15, Y 16; "ps" files hold the PlayStation signs. */
typedef struct { uint8_t *px; int w, h, tried; } QteArt;
static const QteArt *qte_button(int p, int ps)
{
    static QteArt art[2][4];
    if (p < 13 || p > 16) return NULL;
    QteArt *a = &art[ps][p - 13];
    if (a->tried) return a->px ? a : NULL;
    a->tried = 1;
    char path[1200];
    snprintf(path, sizeof path, "%s/../LightsaberDuelsPC_buttons/cus_button_%c%s.tga", nand_root, "abxy"[p - 13], ps ? "ps" : "");
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    uint8_t h[18];
    if (fread(h, 1, 18, f) == 18 && h[2] == 2 && h[16] == 32 && !h[1]) {
        const int w = h[12] | h[13] << 8, ht = h[14] | h[15] << 8;
        if (w > 0 && ht > 0 && w <= 1024 && ht <= 1024 && !fseek(f, 18 + h[0], SEEK_SET)) {
            uint8_t *px = malloc((size_t)w * ht * 4);
            int rows = 0;
            if (px)
                for (int y = 0; y < ht; y++)                       /* bottom row first unless the header says otherwise */
                    rows += fread(px + 4 * (size_t)w * (h[17] & 0x20 ? y : ht - 1 - y), 4, (size_t)w, f) == (size_t)w;
            if (rows == ht) { a->px = px; a->w = w; a->h = ht; }
            else free(px);
        }
    }
    fclose(f);
    return a->px ? a : NULL;
}
/* the picture instead of the medallion, the lit chevron around it stays. cx, cy, size in the game's 128 px */
static void qte_stamp(float *img, int S, float cx, float cy, float size, const QteArt *a)
{
    const float sc = (float)S / 128.0f;
    const int x0 = (int)((cx - size / 2) * sc), x1 = (int)((cx + size / 2) * sc), y0 = (int)((cy - size / 2) * sc), y1 = (int)((cy + size / 2) * sc);
    for (int y = y0 < 0 ? 0 : y0; y < y1 && y < S; y++)
        for (int x = x0 < 0 ? 0 : x0; x < x1 && x < S; x++) {
            float r = 0, g = 0, b = 0, al = 0;
            for (int j = 0; j < 2; j++)                                    /* four samples, each between four pixels */
                for (int i = 0; i < 2; i++) {
                    float u = ((x + 0.25f + 0.5f * i) / sc - cx + size / 2) / size * a->w - 0.5f;
                    float v = ((y + 0.25f + 0.5f * j) / sc - cy + size / 2) / size * a->h - 0.5f;
                    u = u < 0 ? 0 : u > a->w - 1 ? a->w - 1 : u;  v = v < 0 ? 0 : v > a->h - 1 ? a->h - 1 : v;
                    const int iu = (int)u, iv = (int)v, iu1 = iu + 1 < a->w ? iu + 1 : iu, iv1 = iv + 1 < a->h ? iv + 1 : iv;
                    const float fu = u - iu, fv = v - iv;
                    const float wt[4] = {(1 - fu) * (1 - fv), fu * (1 - fv), (1 - fu) * fv, fu * fv};
                    const uint8_t *q[4] = {a->px + 4 * ((size_t)iv * a->w + iu), a->px + 4 * ((size_t)iv * a->w + iu1),
                                           a->px + 4 * ((size_t)iv1 * a->w + iu), a->px + 4 * ((size_t)iv1 * a->w + iu1)};
                    for (int k = 0; k < 4; k++) {
                        const float w = wt[k] * q[k][3] / 255.0f / 4;
                        b += w * q[k][0] / 255.0f; g += w * q[k][1] / 255.0f; r += w * q[k][2] / 255.0f; al += w;
                    }
                }
            float *c = img + 4 * ((size_t)y * S + x);
            c[0] = r + c[0] * (1 - al); c[1] = g + c[1] * (1 - al); c[2] = b + c[2] * (1 - al); c[3] = al + c[3] * (1 - al);
        }
}
static const uint32_t *qte_icon(int idx)
{
    static uint32_t *made[4][7];
    static int ver[4][7];
    if (!bind_ready) return NULL;
    const int style = icon_style();
    if (made[style][idx] && ver[style][idx] == bind_ver) return made[style][idx];
    float *img = calloc((size_t)QTE_PX * QTE_PX, 4 * sizeof(float));
    uint32_t *out = img ? malloc((size_t)QTE_PX * QTE_PX * 4) : NULL;   /* (the old ones stay: a drawing thread may still read them) */
    if (!out) { free(img); return NULL; }
    static const float at[5][2] = {{69, 27}, {68, 91}, {37, 50}, {99, 66}, {89, 40}};   /* where the game's arrows sit */
    static const int act[5] = {C_Q_UP, C_Q_DOWN, C_Q_LEFT, C_Q_RIGHT, C_THRUST};
    static const float blue[3] = {0.20f, 0.62f, 1.0f};                                  /* one lightsaber blue for everything */
    for (int d = 0; d < 5; d++) {
        if (idx == 6 ? d > 3 : d != (idx == 5 ? 4 : idx)) continue;
        const int a = act[d];
        const int p = bind[a].p1 ? bind[a].p1 : bind[a].p2, vk = bind[a].k1 ? bind[a].k1 : bind[a].k2;
        int sign = 0;
        if (style == 2 && p >= 13 && p <= 16) sign = p == 13 ? 2 : p == 14 ? 4 : p == 15 ? 3 : 1;
        if (!style) sign = vk == 0x26 ? 5 : vk == 0x28 ? 6 : vk == 0x25 ? 7 : vk == 0x27 ? 8 : 0;
        else if (p >= 1 && p <= 4) sign = p + 4;
        char tmp[12];
        const char *word = sign ? NULL : style ? pad_word(p, style) : key_word(vk, tmp);
        qi_plate(img, QTE_PX, at[d][0], at[d][1], d, blue, word, sign);
        const QteArt *pic = style == 1 || style == 2 ? qte_button(p, style == 2) : NULL;
        if (pic) qte_stamp(img, QTE_PX, at[d][0], at[d][1], 33.0f, pic);
    }
    for (int i = 0; i < QTE_PX * QTE_PX; i++) {
        const float *c = img + 4 * i;
        const float al = qi_01(c[3]), k = al > 0.001f ? 255.0f / c[3] : 0.0f;
        out[i] = (uint32_t)(al * (qte_art[idx].faded ? 115.0f : 255.0f)) << 24 |
                 (uint32_t)(qi_01(c[0] * k / 255.0f) * 255.0f) << 16 | (uint32_t)(qi_01(c[1] * k / 255.0f) * 255.0f) << 8 | (uint32_t)(qi_01(c[2] * k / 255.0f) * 255.0f);
    }
    free(img);
    made[style][idx] = out; ver[style][idx] = bind_ver; qte_icons_made++;
    return out;
}

/* ---- the Wii's other pictures, in PC form ----
   The text font carries Wii button glyphs ("press A"), and a few pictures show the Wii itself. Each
   is redrawn from the game's own picture with your key or your controller's button in its place.
   Drawn at the picture's own size: the processor's drawing would only skip pixels of a bigger one. */
enum { PC_FONT, PC_HAND, PC_CONSOLE, PC_REMOTE, PC_STRAP1, PC_STRAP2, PC_N };
static const struct { uint64_t hash; int w, h, fmt; } pc_list[PC_N] = {
    {0x798F65C420553A4Full, 512, 256, 14}, {0xF94D8BCD618E2CA3ull, 68, 68, 6}, {0x75FFD2697AFDFB2Aull, 84, 84, 6},
    {0x6CE12F7C556CB1D6ull, 128, 128, 6}, {0x65DF45833CB4D094ull, 640, 480, 14}, {0xA27FF13530751FD1ull, 640, 480, 14}};
static uint64_t pc_hash(int id, int w, int h, int fmt)
{
    return pc_list[id].w == w && pc_list[id].h == h && pc_list[id].fmt == fmt ? pc_list[id].hash : 0;
}
static int pc_fight;                                       /* in a fight some Wii buttons mean something else */
static unsigned long long pc_made;
typedef struct { float *p; int w, h; } PcImg;              /* premultiplied r g b a */
static void pc_box(PcImg *m, float x0, float y0, float x1, float y1, float rad, float r, float g, float b, float a)
{
    for (int y = (int)y0 - 1; y <= (int)y1 + 1; y++)
        for (int x = (int)x0 - 1; x <= (int)x1 + 1; x++) {
            if (x < 0 || y < 0 || x >= m->w || y >= m->h) continue;
            const float dx = fabsf(x + 0.5f - (x0 + x1) / 2) - ((x1 - x0) / 2 - rad), dy = fabsf(y + 0.5f - (y0 + y1) / 2) - ((y1 - y0) / 2 - rad);
            const float ox = dx > 0 ? dx : 0, oy = dy > 0 ? dy : 0, in = dx > dy ? dx : dy;
            const float d = sqrtf(ox * ox + oy * oy) + (in < 0 ? in : 0) - rad;
            qi_over(m->p + 4 * ((size_t)y * m->w + x), r, g, b, a * qi_01(0.5f - d));
        }
}
static void pc_line(PcImg *m, float ax, float ay, float bx, float by, float th, float r, float g, float b)
{
    const int x0 = (int)((ax < bx ? ax : bx) - th - 1), x1 = (int)((ax > bx ? ax : bx) + th + 1);
    const int y0 = (int)((ay < by ? ay : by) - th - 1), y1 = (int)((ay > by ? ay : by) + th + 1);
    for (int y = y0 < 0 ? 0 : y0; y <= y1 && y < m->h; y++)
        for (int x = x0 < 0 ? 0 : x0; x <= x1 && x < m->w; x++)
            qi_over(m->p + 4 * ((size_t)y * m->w + x), r, g, b, qi_01(th + 0.5f - qi_seg(x + 0.5f, y + 0.5f, ax, ay, bx, by)));
}
static void pc_text(PcImg *m, const char *w, float cx, float cy, float h, float th, float r, float g, float b)
{
    QiLine ln[400];
    const int n = qi_word(w, cx, cy, h, ln, 400);
    for (int i = 0; i < n; i++) pc_line(m, ln[i].ax, ln[i].ay, ln[i].bx, ln[i].by, th, r, g, b);
}
static void pc_arrow(PcImg *m, float cx, float cy, float u, float dx, float dy, float th, float c)
{
    pc_line(m, cx - dx * u, cy - dy * u, cx + dx * u, cy + dy * u, th, c, c, c);
    pc_line(m, cx + dx * u, cy + dy * u, cx - dy * u * 0.7f, cy + dx * u * 0.7f, th, c, c, c);
    pc_line(m, cx + dx * u, cy + dy * u, cx + dy * u * 0.7f, cy - dx * u * 0.7f, th, c, c, c);
}
static void pc_cap(PcImg *m, float x0, float y0, float x1, float y1)   /* a white key, like the game's white buttons */
{
    const float s = (x1 - x0 < y1 - y0 ? x1 - x0 : y1 - y0), rad = s * 0.24f;
    pc_box(m, x0, y0, x1, y1, rad, 0.13f, 0.14f, 0.16f, 1);
    pc_box(m, x0 + s * 0.07f, y0 + s * 0.07f, x1 - s * 0.07f, y1 - s * 0.07f, rad * 0.75f, 0.97f, 0.98f, 1.0f, 1);
}
/* a key (Windows key number; 1 and 2 are the mouse's left and right button) */
static void pc_key(PcImg *m, float x0, float y0, float x1, float y1, int vk)
{
    const float cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, s = (x1 - x0 < y1 - y0 ? x1 - x0 : y1 - y0), th = s * 0.052f + 0.2f, k = 0.1f;
    pc_cap(m, x0, y0, x1, y1);
    if (vk == 1 || vk == 2) {                              /* a mouse with that button lit */
        pc_box(m, cx - s * 0.23f, cy - s * 0.33f, cx + s * 0.23f, cy + s * 0.33f, s * 0.21f, k, k, k, 1);
        pc_box(m, cx - s * 0.17f, cy - s * 0.27f, cx + s * 0.17f, cy + s * 0.27f, s * 0.16f, 0.9f, 0.92f, 0.95f, 1);
        pc_box(m, vk == 1 ? cx - s * 0.18f : cx, cy - s * 0.29f, vk == 1 ? cx : cx + s * 0.18f, cy - s * 0.02f, s * 0.05f, 0.05f, 0.45f, 0.95f, 1);
        pc_line(m, cx - s * 0.2f, cy - s * 0.01f, cx + s * 0.2f, cy - s * 0.01f, th * 0.6f, k, k, k);
        pc_line(m, cx, cy - s * 0.3f, cx, cy - s * 0.02f, th * 0.6f, k, k, k);
        return;
    }
    if (vk == 0x0D) {                                      /* Enter */
        pc_line(m, cx + s * 0.22f, cy - s * 0.2f, cx + s * 0.22f, cy + s * 0.08f, th, k, k, k);
        pc_arrow(m, cx, cy + s * 0.08f, s * 0.22f, -1, 0, th, k);
        return;
    }
    if (vk == 0x20) {                                      /* Space */
        pc_line(m, cx - s * 0.27f, cy - s * 0.02f, cx - s * 0.27f, cy + s * 0.16f, th, k, k, k);
        pc_line(m, cx - s * 0.27f, cy + s * 0.16f, cx + s * 0.27f, cy + s * 0.16f, th, k, k, k);
        pc_line(m, cx + s * 0.27f, cy + s * 0.16f, cx + s * 0.27f, cy - s * 0.02f, th, k, k, k);
        return;
    }
    if (vk == 0x08 || vk == 0x25) { pc_arrow(m, cx, cy, s * 0.25f, -1, 0, th, k); return; }
    if (vk == 0x26 || vk == 0x10) { pc_arrow(m, cx, cy, s * 0.25f, 0, -1, th, k); return; }
    if (vk == 0x27) { pc_arrow(m, cx, cy, s * 0.25f, 1, 0, th, k); return; }
    if (vk == 0x28) { pc_arrow(m, cx, cy, s * 0.25f, 0, 1, th, k); return; }
    if (vk == 0x11) {                                      /* Ctrl: ^ */
        pc_line(m, cx - s * 0.22f, cy + s * 0.04f, cx, cy - s * 0.2f, th, k, k, k);
        pc_line(m, cx, cy - s * 0.2f, cx + s * 0.22f, cy + s * 0.04f, th, k, k, k);
        return;
    }
    char tmp[12], word[5];
    snprintf(word, sizeof word, "%.4s", vk == 0x1B ? "ESC" : key_word(vk, tmp));
    if (vk == 0xBB || vk == 0x6B) strcpy(word, "+");
    if (vk == 0xBD || vk == 0x6D) strcpy(word, "-");
    const int len = (int)strlen(word);
    const float h = s * (len <= 1 ? 0.52f : len == 2 ? 0.40f : len == 3 ? 0.30f : 0.23f);
    pc_text(m, word, cx, cy, h, len > 2 ? th * 0.72f : th, k, k, k);
}
static void pc_stamp(PcImg *m, float cx, float cy, float size, const QteArt *a)   /* KOTOR 2's button picture, averaged down */
{
    for (int y = (int)(cy - size / 2); y < cy + size / 2; y++)
        for (int x = (int)(cx - size / 2); x < cx + size / 2; x++) {
            if (x < 0 || y < 0 || x >= m->w || y >= m->h) continue;
            float r = 0, g = 0, b = 0, al = 0;
            for (int j = 0; j < 4; j++)
                for (int i = 0; i < 4; i++) {
                    const int u = (int)floorf((x + (i + 0.5f) / 4 - cx + size / 2) / size * a->w), v = (int)floorf((y + (j + 0.5f) / 4 - cy + size / 2) / size * a->h);
                    if (u < 0 || v < 0 || u >= a->w || v >= a->h) continue;
                    const uint8_t *q = a->px + 4 * ((size_t)v * a->w + u);
                    const float w = q[3] / 255.0f / 16;
                    b += w * q[0] / 255.0f; g += w * q[1] / 255.0f; r += w * q[2] / 255.0f; al += w;
                }
            float *c = m->p + 4 * ((size_t)y * m->w + x);
            c[0] = r + c[0] * (1 - al); c[1] = g + c[1] * (1 - al); c[2] = b + c[2] * (1 - al); c[3] = al + c[3] * (1 - al);
        }
}
/* a controller button (XInput code, see bind); style 1 Xbox, 2 PlayStation, 3 Switch */
static void pc_pad(PcImg *m, float x0, float y0, float x1, float y1, int p, int style)
{
    const float cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, s = (x1 - x0 < y1 - y0 ? x1 - x0 : y1 - y0), th = s * 0.052f + 0.2f, k = 0.1f;
    const QteArt *art = style == 1 || style == 2 ? qte_button(p, style == 2) : NULL;
    if (art) { pc_stamp(m, cx, cy, s * 1.06f, art); return; }
    if (style == 2) {                                      /* PlayStation: a dark round button with a light sign, like the face buttons */
        const float r = s * 0.5f, L = 0.92f;
        pc_box(m, cx - r, cy - r, cx + r, cy + r, r, 0.51f, 0.51f, 0.53f, 1);                       /* grey rim */
        pc_box(m, cx - r * 0.88f, cy - r * 0.88f, cx + r * 0.88f, cy + r * 0.88f, r * 0.88f, 0.094f, 0.094f, 0.10f, 1);
        if (p == 5) {                                      /* Options: three bars */
            for (int i = -1; i <= 1; i++) pc_box(m, cx - s * 0.2f, cy + i * s * 0.15f - s * 0.04f, cx + s * 0.2f, cy + i * s * 0.15f + s * 0.04f, s * 0.04f, L, L, L, 1);
            return;
        }
        if (p == 6) {                                      /* Create: three rays over a ring */
            pc_line(m, cx, cy - s * 0.22f, cx, cy - s * 0.05f, th, L, L, L);
            pc_line(m, cx - s * 0.2f, cy - s * 0.12f, cx - s * 0.1f, cy - s * 0.02f, th, L, L, L);
            pc_line(m, cx + s * 0.2f, cy - s * 0.12f, cx + s * 0.1f, cy - s * 0.02f, th, L, L, L);
            pc_box(m, cx - s * 0.1f, cy, cx + s * 0.1f, cy + s * 0.2f, s * 0.1f, L, L, L, 1);
            pc_box(m, cx - s * 0.05f, cy + s * 0.05f, cx + s * 0.05f, cy + s * 0.15f, s * 0.05f, 0.094f, 0.094f, 0.10f, 1);
            return;
        }
        char word[5];
        snprintf(word, sizeof word, "%.4s", pad_word(p, style));
        const int len = (int)strlen(word);
        const float c = p == 11 ? 0.0f : L;                /* PS: in blue */
        pc_text(m, word, cx, cy, s * (len <= 1 ? 0.46f : len == 2 ? 0.34f : 0.25f), len > 2 ? th * 0.72f : th, c, p == 11 ? 0.55f : L, L);
        return;
    }
    pc_cap(m, x0, y0, x1, y1);
    if (p == 5) { for (int i = -1; i <= 1; i++) pc_line(m, cx - s * 0.22f, cy + i * s * 0.16f, cx + s * 0.22f, cy + i * s * 0.16f, th, k, k, k); return; }   /* Start / Options */
    if (p == 6) {                                          /* Back / Create: two windows */
        pc_box(m, cx - s * 0.27f, cy - s * 0.23f, cx + s * 0.1f, cy + s * 0.07f, s * 0.05f, k, k, k, 1);
        pc_box(m, cx - s * 0.08f, cy - s * 0.05f, cx + s * 0.29f, cy + s * 0.25f, s * 0.05f, 0.97f, 0.98f, 1.0f, 1);
        pc_line(m, cx - s * 0.08f, cy - s * 0.04f, cx + s * 0.28f, cy - s * 0.04f, th * 0.7f, k, k, k);
        pc_line(m, cx + s * 0.28f, cy - s * 0.04f, cx + s * 0.28f, cy + s * 0.24f, th * 0.7f, k, k, k);
        pc_line(m, cx + s * 0.28f, cy + s * 0.24f, cx - s * 0.08f, cy + s * 0.24f, th * 0.7f, k, k, k);
        pc_line(m, cx - s * 0.08f, cy + s * 0.24f, cx - s * 0.08f, cy - s * 0.04f, th * 0.7f, k, k, k);
        return;
    }
    char word[5];
    snprintf(word, sizeof word, "%.4s", pad_word(p, style));
    const int len = (int)strlen(word);
    pc_text(m, word, cx, cy, s * (len <= 1 ? 0.52f : len == 2 ? 0.38f : 0.27f), len > 2 ? th * 0.72f : th, k, k, k);
}
static int pc_vk(int a) { return bind[a].k1 ? bind[a].k1 : bind[a].k2; }
/* the key or button that does action a, in the box */
static void pc_act(PcImg *m, float x0, float y0, float x1, float y1, int a, int style)
{
    if (style) pc_pad(m, x0, y0, x1, y1, bind[a].p1 ? bind[a].p1 : bind[a].p2, style);
    else pc_key(m, x0, y0, x1, y1, pc_vk(a));
}
static void pc_glyphs(PcImg *m, int style, int fight)
{
    static const struct { int x0, y0, x1, y1; } at[10] = {                  /* - + A C Z 1 2 B, remote swing, Nunchuk swing */
        {1, 1, 41, 41}, {44, 1, 84, 41}, {87, 1, 127, 41}, {130, 1, 170, 41}, {173, 1, 213, 41}, {216, 1, 256, 41},
        {259, 1, 299, 41}, {302, 1, 332, 41}, {53, 217, 76, 244}, {79, 217, 104, 244}};
    for (int i = 0; i < 10; i++) {
        const float x0 = (float)at[i].x0, y0 = (float)at[i].y0, x1 = (float)at[i].x1, y1 = (float)at[i].y1;
        for (int y = at[i].y0; y < at[i].y1; y++) memset(m->p + 4 * ((size_t)y * m->w + at[i].x0), 0, sizeof(float) * 4 * (size_t)(at[i].x1 - at[i].x0));
        switch (i) {
        case 0: pc_act(m, x0, y0, x1, y1, C_MINUS, style); break;
        case 1: pc_act(m, x0, y0, x1, y1, C_PLUS, style); break;
        case 2: if (!style && fight && bind[C_OK].k2) pc_key(m, x0, y0, x1, y1, bind[C_OK].k2); else pc_act(m, x0, y0, x1, y1, C_OK, style); break;
        case 3: pc_act(m, x0, y0, x1, y1, C_GRAB, style); break;
        case 4: pc_act(m, x0, y0, x1, y1, style || fight ? C_FORCE : C_BLOCK, style); break;   /* Nunchuk Z */
        case 5: pc_act(m, x0, y0, x1, y1, C_ONE, style); break;
        case 6: pc_act(m, x0, y0, x1, y1, C_TWO, style); break;
        case 7: if (fight && !style) pc_key(m, x0, y0, x1, y1, 2); else pc_act(m, x0, y0, x1, y1, fight ? C_BLOCK : C_BACK, style); break;   /* B: block, or back */
        case 8: if (style) pc_act(m, x0, y0, x1, y1, C_STRIKE, style); else pc_key(m, x0, y0, x1, y1, 1); break;   /* swing the remote: strike */
        default: pc_act(m, x0, y0, x1, y1, C_PUSH, style); break;                                            /* swing the Nunchuk: Force push */
        }
    }
}
static void pc_screen(PcImg *m, int lock, int style)       /* instead of the wrist strap warnings */
{
    const float W = (float)m->w;
    pc_box(m, 0, 0, W, (float)m->h, 0, 0.02f, 0.05f, 0.11f, 1);
    pc_box(m, 24, 24, W - 24, 456, 18, 0.05f, 0.11f, 0.22f, 1);
    pc_text(m, "LIGHTSABER DUELS", W / 2, 62, 30, 2.6f, 1.0f, 0.82f, 0.35f);
    pc_text(m, lock ? "SABER LOCK" : "CONTROLS", W / 2, 102, 18, 1.6f, 0.75f, 0.88f, 1.0f);
    pc_line(m, 80, 128, W - 80, 128, 2.2f, 0.20f, 0.62f, 1.0f);
    pc_line(m, 80, 128, W - 80, 128, 0.6f, 1, 1, 1);
    if (!lock) {
        static const struct { const char *name; int a, vk; } row[8] = {
            {"STRIKE", C_STRIKE, 1}, {"BLOCK", C_BLOCK, 2}, {"DODGE", C_OK, 0x20}, {"THRUST", C_THRUST, 0},
            {"FORCE PUSH", C_PUSH, 0}, {"GRAB AND THROW", C_GRAB, 0}, {"FORCE STRIKE", C_FSTRIKE, 0}, {"PAUSE", C_PLUS, 0}};
        for (int i = 0; i < 8; i++) {
            const float x = i < 4 ? 62.0f : 340.0f, y = 156.0f + (i % 4) * 62.0f;
            const int fixed = !style && (row[i].a == C_STRIKE || row[i].a == C_BLOCK);
            if (fixed) pc_key(m, x, y, x + 46, y + 46, row[i].vk);
            else if (!style && row[i].a == C_OK && bind[C_OK].k2) pc_key(m, x, y, x + 46, y + 46, bind[C_OK].k2);
            else pc_act(m, x, y, x + 46, y + 46, row[i].a, style);
            const float th = 12.0f;
            pc_text(m, row[i].name, x + 60 + (float)strlen(row[i].name) * 5.4f * th / 12.0f - 1.4f * th / 12.0f, y + 23, th, 1.25f, 0.95f, 0.97f, 1.0f);
        }
        pc_text(m, style ? "LEFT STICK MOVES" : "W A S D MOVES", W / 2, 424, 14, 1.3f, 0.55f, 0.75f, 1.0f);
    } else {
        static const int dir[4] = {C_Q_UP, C_Q_LEFT, C_Q_DOWN, C_Q_RIGHT};
        static const float at[4][2] = {{150, 156}, {92, 214}, {150, 272}, {208, 214}};
        for (int i = 0; i < 4; i++) pc_act(m, at[i][0], at[i][1], at[i][0] + 54, at[i][1] + 54, dir[i], style);
        pc_text(m, "PRESS WHAT", 177, 352, 14, 1.4f, 0.95f, 0.97f, 1.0f);
        pc_text(m, "THE LOCK SHOWS", 177, 378, 14, 1.4f, 0.95f, 0.97f, 1.0f);
        pc_act(m, 432, 162, 496, 226, C_Q_SHAKE, style);
        pc_text(m, "SHAKE - PRESS FAST", 464, 248, 12, 1.25f, 0.95f, 0.97f, 1.0f);
        pc_act(m, 432, 286, 496, 350, C_THRUST, style);
        pc_text(m, "STAB", 464, 372, 14, 1.4f, 0.95f, 0.97f, 1.0f);
        pc_line(m, 322, 160, 322, 390, 1.2f, 0.20f, 0.62f, 1.0f);
    }
}
static const uint32_t *pc_art(int id, const GxTex *t, int *rw, int *rh)
{
    static uint32_t *made[PC_N][4][2], *orig[PC_N];
    static int ver[PC_N][4][2];
    if (!bind_ready) return NULL;
    const int w = pc_list[id].w, h = pc_list[id].h, style = icon_style();
    const int fight = id == PC_FONT ? pc_fight : 0;
    *rw = w; *rh = h;
    if (made[id][style][fight] && ver[id][style][fight] == bind_ver) return made[id][style][fight];
    if (!orig[id]) {                                       /* the game's own picture, unpacked once */
        GxTex plain = *t;
        plain.rep = NULL;
        orig[id] = malloc((size_t)w * h * 4);
        if (!orig[id]) return NULL;
        for (int y = 0; y < h; y++)
            for (int x = 0; x < w; x++) {
                int c[4];
                gx_texel(&plain, x, y, c);
                orig[id][(size_t)y * w + x] = (uint32_t)c[3] << 24 | (uint32_t)c[0] << 16 | (uint32_t)c[1] << 8 | (uint32_t)c[2];
            }
    }
    PcImg m = {malloc((size_t)w * h * 4 * sizeof(float)), w, h};
    uint32_t *out = m.p ? malloc((size_t)w * h * 4) : NULL;    /* (old ones stay: a drawing thread may still read them) */
    if (!out) { free(m.p); return NULL; }
    for (size_t i = 0; i < (size_t)w * h; i++) {
        const uint32_t p = orig[id][i];
        const float a = (p >> 24) / 255.0f;
        m.p[4 * i] = a * ((p >> 16) & 255) / 255.0f; m.p[4 * i + 1] = a * ((p >> 8) & 255) / 255.0f;
        m.p[4 * i + 2] = a * (p & 255) / 255.0f; m.p[4 * i + 3] = a;
    }
    if (id == PC_FONT) pc_glyphs(&m, style, fight);
    else if (id == PC_HAND) {                              /* the pointer without its player number */
        for (int y = 35; y < 55; y++)
            for (int x = 29; x < 40; x++) memcpy(m.p + 4 * (y * w + x), m.p + 4 * (y * w + 27), 4 * sizeof(float));
    } else if (id == PC_CONSOLE) {                         /* a monitor on the same tile */
        pc_box(&m, 9, 9, 75, 75, 8, 0.95f, 0.96f, 0.98f, 1);
        pc_box(&m, 13, 18, 71, 56, 4, 0.16f, 0.18f, 0.22f, 1);
        pc_box(&m, 17, 22, 67, 52, 1.5f, 0.12f, 0.36f, 0.70f, 1);
        pc_line(&m, 23, 47, 61, 27, 2.6f, 0.45f, 0.80f, 1.0f);
        pc_line(&m, 23, 47, 61, 27, 0.9f, 1, 1, 1);
        pc_box(&m, 37, 56, 47, 65, 1, 0.55f, 0.58f, 0.63f, 1);
        pc_box(&m, 28, 64, 56, 69, 2.5f, 0.38f, 0.41f, 0.46f, 1);
    } else if (id == PC_REMOTE) {                          /* the remote to shake: your shake key */
        memset(m.p, 0, (size_t)w * h * 4 * sizeof(float));
        pc_act(&m, 30, 50, 76, 96, C_Q_SHAKE, style);
    } else pc_screen(&m, id == PC_STRAP2, style);
    for (size_t i = 0; i < (size_t)w * h; i++) {
        const float *c = m.p + 4 * i;
        const float al = qi_01(c[3]), k = al > 0.001f ? 1.0f / c[3] : 0.0f;
        out[i] = (uint32_t)(al * 255.0f + 0.5f) << 24 | (uint32_t)(qi_01(c[0] * k) * 255.0f + 0.5f) << 16 |
                 (uint32_t)(qi_01(c[1] * k) * 255.0f + 0.5f) << 8 | (uint32_t)(qi_01(c[2] * k) * 255.0f + 0.5f);
    }
    free(m.p);
    made[id][style][fight] = out; ver[id][style][fight] = bind_ver; pc_made++;
    return out;
}
static int in_front(void)
{
    if (in_on()) return in_cur.front;
    void *f = p_GetForegroundWindow ? p_GetForegroundWindow() : NULL;
    return !p_GetForegroundWindow ? 0 : gx_hwnd && f == gx_hwnd ? 2 : f && f == GetConsoleWindow() ? 1 : 0;
}
static int in_cursor(int *pt, int client)
{
    if (in_on()) { const int *q = client ? in_cur.cli : in_cur.cur; pt[0] = q[0]; pt[1] = q[1]; return client ? in_cur.cli_ok : in_cur.cur_ok; }
    return w_GetCursorPos && w_GetCursorPos(pt) && (!client || w_ScreenToClient(gx_hwnd, pt));
}
static unsigned in_pad(unsigned slot, void *st)           /* like XInputGetState: 0 = it is there */
{
    if (!in_on()) return p_XInputGetState(slot, st);
    if (in_cur.slot != (int)slot) return 1167;            /* "not connected" */
    memcpy(st, in_cur.pad, 16);
    return 0;
}
static void swing_combo_next(void)
{
    static const int ck[3] = {1, 1, 2}, cd[3] = {-1, 1, 1};
    if (wm_swing(ck[swing_combo], cd[swing_combo])) swing_combo = (swing_combo + 1) % 3;
}
/* The game's moves: hold B = block; Z + swing = strike with the Force; Z + swinging the Nunchuk = Force push;
   C + swinging the Nunchuk = pick something up and throw it; a direction + A = dodge. */
enum { MV_NONE, MV_STRIKE, MV_PUSH, MV_GRAB };
static int pad_motion = 1;                                /* swinging the controller itself strikes (touchpad click: off/on) */
static void mv_start(int what, int kind, int dir)
{
    if (lock_on()) return;
    if (mv_now) {                                         /* one is under way: this one next */
        WmDev *d = &wm_dev[wm_cur];
        d->mvq = what; d->mvq_kind = kind; d->mvq_dir = dir; d->mvq_t = tb_now();
        return;
    }
    mv_now = what; mv_done = 0; mv_kind = kind; mv_dir = dir; mv_t0 = tb_now();
}
static void mv_lean(int rx, int ry, int *kind, int *dir)  /* the way the right stick leans, or left and right in turn */
{
    int ax = rx < 0 ? -rx : rx, ay = ry < 0 ? -ry : ry;
    if (ax <= 7849 && ay <= 7849) { *kind = 1; *dir = (wm_dev[wm_cur].mv_turn ^= 1) ? -1 : 1; }
    else if (ax >= ay) { *kind = 1; *dir = rx > 0 ? 1 : -1; }
    else { *kind = 2; *dir = ry < 0 ? 1 : -1; }
}
static void mv_run(uint8_t *cz)                           /* button first, the swing 0.1 s later, let go after 0.5 s */
{
    WmDev *d = &wm_dev[wm_cur];
    if (!mv_now) {
        const int what = d->mvq;
        d->mvq = MV_NONE;
        if (what && !lock_on() && tb_now() - mv_t0 >= 60750000u * 3 / 5 && tb_now() - d->mvq_t < 60750000u / 2) mv_start(what, d->mvq_kind, d->mvq_dir);
        else if (what && tb_now() - d->mvq_t < 60750000u / 2) d->mvq = what;   /* (0.1 s with the button up in between) */
        return;
    }
    uint64_t t = tb_now() - mv_t0;
    if (t > 60750000u / 2) { mv_now = MV_NONE; return; }
    *cz |= mv_now == MV_GRAB ? 2 : 1;
    if (mv_done || t < 60750000u / 10) return;
    if (mv_now == MV_STRIKE) { if (tb_now() - wm_swing_t0 >= SWING_T) { wm_swing(mv_kind, mv_dir); mv_done = 1; } }
    else { nc_swing_t0 = tb_now(); nc_swings++; mv_done = 1; }
}
static int pad_ptr_on, pad_help_shown;
static void input_help(void)
{
    if (pad_help_shown++) return;
    printf("\nControls (keyboard, mouse or controller):\n"
           "  F1 = the help bar in the picture: by itself / always / never\n"
           "  Keyboard: Enter/Space = A (hold it in a menu: A+B together), Esc/Backspace/B = B, 1, 4, +, -, H = Home\n"
           "            arrows = point in pointing menus, choose in other menus, move in a fight; I J K L = D-pad\n"
           "            W A S D = move; in a fight: Space or Tab = dodge, F = Force strike, 2 or Q = Force push,\n"
           "            3 or E = grab + throw, Ctrl = hold the Force, Z = block, Esc = pause\n"
           "            X / C = swing left / right, G = down, T = up,\n"
           "            R = thrust, V = hold it upright\n"
           "  Change keys and controller buttons in the launcher menu: Controls (kept in DATA/native_controls.txt)\n"
           "  Saber locks: W A S D or arrows = the direction shown, Space = shake; controller: Y / A / X / B, D-pad, sticks\n"
           "  Mouse in menus: pointer, left click = A (hold it on screens without a pointer: A+B), right click = B\n"
           "  Mouse in a fight: left click = strike (move the mouse to choose the way), right click = block\n"
           "  Controllers: Xbox, PlayStation 5 and 4, Switch Pro, 8BitDo (set it to X mode): just plug it in\n"
           "    left stick = move, right stick = strike that way; in menus both sticks and the D-pad move the pointer\n"
           "    In a fight     Xbox    PlayStation  Switch       In menus\n"
           "    strike         X       Square       Y            1\n"
           "    block          LT      L2           ZL           back\n"
           "    dodge          A, LB   Cross, L1    A, L         OK (not LB / L1 / L)\n"
           "    Force strike   Y       Triangle     X            2\n"
           "    Force push     B       Circle       B            back\n"
           "    grab + throw   RT      R2           ZR\n"
           "    the Force      RB      R1           R            (hold it: every strike uses the Force)\n"
           "    thrust         right stick click\n"
           "    + and -        Start, Back / Options, Create / +, -;  both together = the Wii's Home button\n"
           "  Player 1 is whoever presses first; keyboard and controller can change over at any time.\n"
           "  Player 2: press Back + Start together on a second controller (or left click + Space if the keyboard is free)\n"
           "    PlayStation: swinging the controller itself strikes too; click the touchpad to switch that off or on\n"
           "            it shakes when the game wants it to\n"
           "  Swing with the mouse: hold Shift (or the middle button) and flick the mouse the way to swing\n"
           "  F11 or Alt+Enter = full screen, F9 = smooth and sharp picture off/on (to compare)\n"
           "  F5 = all lightsabers one colour (red, orange, yellow, green, cyan, blue, purple, pink, white, then as set in native_sabers.txt)\n"
           "  F6 = a test: Anakin gets the body (1) or body and moves (2) of a MagnaGuard, from the next fight on; again = off\n"
           "  F7 = picture shape: as the game draws it / 4:3 / 16:9 (you see more to the left and right)\n"
           "  F8 = the Intel graphics chip draws / the processor draws (a try: for good, see native_gpu.txt)\n\n"
           "This version keeps building itself (launcher option 4):\n"
           "  The game's Wii code is translated into PC code and built on this PC. When the game reaches code\n"
           "  that isn't translated yet, it closes, the launcher translates and builds it, and starts the game again.\n"
           "  When a newer version is waiting and nobody has pressed anything for 15 minutes, the same happens.\n"
           "  So it is normal that the window closes and comes back. Just leave the launcher open.\n\n"
           "For testing, everything the game lets you earn is switched on in your save. To get your old save back,\n"
           "  write off in DATA/native_unlock.txt (the copy is in LightsaberDuelsPC_saves/before_unlock).\n\n");
    fflush(stdout);
}
/* Your own presses, for the report: which button, and how much new game code ran afterwards
   (0 = the game ignored it). */
typedef struct { uint16_t bits; unsigned long long seen; double at; } UserPress;
static UserPress wm_ulog[24];
static int wm_ulog_n;
static unsigned long long seen_count(void)
{
    unsigned long long n = 0;
    const uint64_t *q = (const uint64_t *)g_seen;
    for (size_t i = 0; i < sizeof g_seen / 8; i++) n += (unsigned long long)__builtin_popcountll(q[i]);
    return n;
}
static void wm_ulog_add(uint16_t bits)
{
    if (wm_ulog_n == 24) { memmove(wm_ulog, wm_ulog + 1, sizeof wm_ulog[0] * 23); wm_ulog_n--; }
    wm_ulog[wm_ulog_n].bits = bits; wm_ulog[wm_ulog_n].seen = seen_count(); wm_ulog[wm_ulog_n].at = (double)tb_now() / 60750000.0;
    wm_ulog_n++;
}
static void wm_ulog_name(uint16_t b, char *o, size_t n)
{
    static const struct { uint16_t bit; const char *name; } nm[] = {
        {WB_A, "A"}, {WB_B, "B"}, {WB_ONE, "1"}, {WB_TWO, "2"}, {WB_PLUS, "+"}, {WB_MINUS, "-"}, {WB_HOME, "Home"},
        {WB_UP, "Up"}, {WB_DOWN, "Down"}, {WB_LEFT, "Left"}, {WB_RIGHT, "Right"}};
    size_t at = 0; o[0] = 0;
    if (b == 0xFFFF) { snprintf(o, n, "swing"); return; }
    for (size_t i = 0; i < sizeof nm / sizeof nm[0]; i++)
        if (b & nm[i].bit) { at += (size_t)snprintf(o + at, at < n ? n - at : 0, "%s%s", at ? "+" : "", nm[i].name); b &= (uint16_t)~nm[i].bit; }
    if (b && at < n) snprintf(o + at, n - at, "%s%04X", at ? "+" : "", b);
}

/* Is a fight on the screen? A fight has 20,000 and more triangles a picture, menus a few hundred. */
static int in_fight;                                      /* a big 3D scene. With the pointer camera on it is a menu in front of it (PostDuelScreen: "you lost"), not a fight */
static double fight_s[2];                                 /* for the report: seconds in such scenes with the camera off, on */
static void fight_look(void)
{
    static uint64_t t0;
    static unsigned long long tr0, pi0;
    uint64_t t = tb_now();
    if (t - t0 < 60750000u / 2) return;
    unsigned long long pics = gx_presents + gx_skipped - pi0;
    if (t0 && pics) { unsigned long long n = (gx_tris - tr0) / pics; int was = in_fight; in_fight = n > (in_fight ? 8000u : 15000u); if (was != in_fight) ins_scene(in_fight); }
    if (t0 && in_fight && t - t0 < 60750000u * 2) fight_s[wm_ir_on != 0] += (double)(t - t0) / 60750000.0;
    t0 = t; tr0 = gx_tris; pi0 = gx_presents + gx_skipped;
}
static uint64_t p2_say_until;                              /* the help bar says that player 2 came or went */
static uint8_t lock_pad[16];                               /* the controller as last read, for the saber lock */
static int lock_pad_ok;
/* one press in a saber lock (1 up, 2 down, 4 left, 8 right, 16 shake / Force, 32 stab), as a gesture of the remote
   wm_cur; returns until when the Force is held (host_us) */
static uint64_t lock_hit(int lk, int hit, int *flip, uint64_t force_until)
{
    if (lk == 2) { gest_give(7); gest_give((*flip ^= 1) ? 0 : 1); shake_until = host_us() + 350000u; }   /* shake */
    else if (lk == 4) {                                   /* attack, stab, Force */
        if (hit & (1 | 32)) gest_give(4);
        else if (hit & 16) { gest_give(12); force_until = host_us() + 500000u; }
        else gest_give(hit & 2 ? 3 : hit & 4 ? 0 : 1);
    } else {                                              /* the direction shown */
        if (hit & 1) gest_give(2); else if (hit & 2) gest_give(3); else if (hit & 4) gest_give(0); else if (hit & 8) gest_give(1);
        else if (hit & 32) gest_give(4);
        else { gest_give(7); shake_until = host_us() + 350000u; }
    }
    return force_until;
}
static uint16_t input_read(void)
{
    bind_load();
    input_help();
    uint16_t b = 0;
    int sx = 0, sy = 0, mouse_ptr = 0;
    uint8_t cz = 0;
    static float kp_x, kp_y;                              /* the pointer moved by the arrow keys ... */
    static int kp_on, kp_mouse[2];                        /* ... until the mouse moves again */
    static uint64_t kp_t, ok_t;
    in_take();
    fight_look();
    const int front = in_front(), fight = in_fight && !wm_ir_on;
    pc_fight = fight;
    if (front) {
        if (front == 2 && gx_pic_w > 0) {   /* the mouse is the pointer */
            int pt[2];
            if (in_cursor(pt, 1)) {
                float mx = (float)(pt[0] - gx_pic_x) / (float)gx_pic_w * 2.f - 1.f;
                float my = (float)(pt[1] - gx_pic_y) / (float)gx_pic_h * 2.f - 1.f;
                if (mx >= -1.f && mx <= 1.f && my >= -1.f && my <= 1.f) { mouse_ptr = 1; wm_ptr_x = mx; wm_ptr_y = my; }
            }
            static int click_was;
            const int locked = lock_on();
            int click = key(0x01) != 0;
            static int hx[16], hy[16], hn;                                /* where the mouse was in the last looks */
            if (in_cursor(pt, 0)) { hx[hn & 15] = pt[0]; hy[hn & 15] = pt[1]; hn++; }
            static uint64_t click_t;
            if (click && !click_was) click_t = tb_now();
            if (!fight) { if (click) b |= WB_A; if (key(0x02) || (click && !wm_ir_on && tb_now() - click_t > 60750000u * 2 / 5)) b |= WB_B; }   /* left click = A (held: A and B), right click = B */
            else {                                                        /* in a fight: left click = strike, right click = block */
                if (click && !click_was && !locked) {
                    int now_at = (hn + 15) & 15, then = hn > 15 ? hn & 15 : 0, dx = hx[now_at] - hx[then], dy = hy[now_at] - hy[then];
                    int ax = dx < 0 ? -dx : dx, ay = dy < 0 ? -dy : dy;
                    if (hn && ax + ay > 40) { if (ax >= ay) wm_swing(1, dx > 0 ? 1 : -1); else wm_swing(2, dy > 0 ? 1 : -1); }   /* the way the mouse moves */
                    else swing_combo_next();
                    wm_user_presses++; wm_last_user = tb_now(); wm_ulog_add(0xFFFF);
                }
                if (key(0x02)) b |= WB_B;
            }
            click_was = click;
        }
        {   /* the arrows do what the screen needs: move the pointer, or move you, or choose */
            int ax = (key(0x27) != 0) - (key(0x25) != 0), ay = (key(0x28) != 0) - (key(0x26) != 0), pt[2];
            uint64_t tn = tb_now();
            float dt = kp_t ? (float)((double)(tn - kp_t) / 60750000.0) : 0.f;
            if (dt > 0.1f) dt = 0.1f;
            kp_t = tn;
            if (wm_ir_on) {
                int have = in_cursor(pt, 0);
                if (ax || ay) {
                    if (!kp_on) { kp_on = 1; kp_x = mouse_ptr ? wm_ptr_x : 0.f; kp_y = mouse_ptr ? wm_ptr_y : 0.f; }
                    if (have) { kp_mouse[0] = pt[0]; kp_mouse[1] = pt[1]; }
                    kp_x += (float)ax * 1.8f * dt; kp_y += (float)ay * 1.8f * dt;   /* across the screen in 1.1 s */
                    if (kp_x < -1.f) kp_x = -1.f; if (kp_x > 1.f) kp_x = 1.f;
                    if (kp_y < -1.f) kp_y = -1.f; if (kp_y > 1.f) kp_y = 1.f;
                } else if (kp_on && have && (pt[0] - kp_mouse[0] > 6 || kp_mouse[0] - pt[0] > 6 || pt[1] - kp_mouse[1] > 6 || kp_mouse[1] - pt[1] > 6)) kp_on = 0;
                if (kp_on) { mouse_ptr = 1; wm_ptr_x = kp_x; wm_ptr_y = kp_y; }
            } else {
                kp_on = 0;
                sx += ax * 0x60; sy -= ay * 0x60;
                if (!fight) { if (ax < 0) b |= WB_LEFT; if (ax > 0) b |= WB_RIGHT; if (ay > 0) b |= WB_DOWN; if (ay < 0) b |= WB_UP; }
            }
        }
        if (alias('J')) b |= WB_LEFT; if (alias('L')) b |= WB_RIGHT;    /* I J K L: always the remote's own cross */
        if (alias('K')) b |= WB_DOWN; if (alias('I')) b |= WB_UP;
        if (held(C_OK)) {                                             /* Enter / Space = A; held in a menu: A and B together ("press A + B") */
            uint64_t tn = tb_now();
            if (!ok_t) ok_t = tn;
            b |= WB_A;
            if (!fight && !wm_ir_on && tn - ok_t > 60750000u * 2 / 5) b |= WB_B;
        } else ok_t = 0;
        {   /* like other PC games: Esc pauses a fight (elsewhere it goes back) */
            const int esc_pause = fight && key(0x1B) && (bind[C_BACK].k1 == 0x1B || bind[C_BACK].k2 == 0x1B);
            if (esc_pause) b |= WB_PLUS;
            else if (held(C_BACK) || alias('B')) b |= WB_B;           /* Backspace / Esc / B */
        }
        if (fight && !lock_on() && (alias(0x09) || held(C_DODGE))) b |= WB_A;   /* Tab: dodge too */
        if (fight && held(C_FORCE)) cz |= 1;                          /* Ctrl: hold the Force */
        if (held(C_ONE)) b |= WB_ONE;    if (held(C_TWO)) b |= WB_TWO;
        if (held(C_PLUS)) b |= WB_PLUS;                               /* + */
        if (held(C_MINUS)) b |= WB_MINUS;                             /* - */
        if (held(C_HOME)) b |= WB_HOME;
        {   /* in a fight: X = Force push, C = pick up and throw, G = strike with the Force. Elsewhere X = A and B together */
            static int mv_was;
            int now_m = !fight ? 0 : (held(C_PUSH) ? 1 : 0) | (held(C_GRAB) ? 2 : 0) | (held(C_FSTRIKE) ? 4 : 0), hit = now_m & ~mv_was;
            if (!fight && held(C_PUSH)) b |= WB_A | WB_B;
            if (hit & 1) mv_start(MV_PUSH, 0, 0); else if (hit & 2) mv_start(MV_GRAB, 0, 0);
            else if (hit & 4) { int mk, md; mv_lean(0, 0, &mk, &md); mv_start(MV_STRIKE, mk, md); }
            if (hit) { wm_user_presses++; wm_last_user = tb_now(); wm_ulog_add(0xFFFF); }
            mv_was = now_m;
        }
        /* Nunchuk: W A S D = stick, C and Z = its buttons */
        if (held(C_LEFT)) sx -= 0x60;  if (held(C_RIGHT)) sx += 0x60;
        if (held(C_UP)) sy += 0x60;    if (held(C_DOWN)) sy -= 0x60;
        if (held(C_GRAB)) cz |= 2;
        if (held(C_BLOCK) || ((bind[C_BLOCK].k1 == 'Z' || bind[C_BLOCK].k2 == 'Z') && alias('Y'))) { if (fight) b |= WB_B; else cz |= 1; }   /* in a fight: block */   /* (Z and Y change places on German keyboards) */
        {   /* swings: Q left, E right, F down, R thrust (one swing per key press) */
            static int was;
            int now_k = (held(C_SW_L) ? 1 : 0) | (held(C_SW_R) ? 2 : 0) | (held(C_SW_D) ? 4 : 0) | (held(C_THRUST) ? 8 : 0) | (alias('V') ? 16 : 0) | (held(C_SW_U) ? 32 : 0) | ((held(C_FSTRIKE) && !fight) || held(C_STRIKE) ? 64 : 0);
            if ((now_k & ~was) & 16) wm_pose_rest = wm_pose_rest == 1 ? 0 : 1;   /* V: hold it upright / flat */
            int hit = now_k & ~was;
            if (hit & 1) wm_swing(1, -1); else if (hit & 2) wm_swing(1, 1); else if (hit & 4) wm_swing(2, 1); else if (hit & 8) wm_swing(3, 1);
            else if (hit & 32) wm_swing(2, -1);
            else if (hit & 64) swing_combo_next();                   /* G: the combo swing */
            if (hit) { wm_user_presses++; wm_last_user = tb_now(); wm_ulog_add(0xFFFF); }
            was = now_k;
        }
        {   /* hold Shift (or the middle mouse button) and flick the mouse: swing that way */
            static int mx0, my0;
            static uint64_t mt0;
            int pt2[2];
            uint64_t tn = tb_now();
            if ((key(0x10) || key(0x04)) && in_cursor(pt2, 0)) {
                if (!mt0 || tn - mt0 > 60750000u / 5) { mx0 = pt2[0]; my0 = pt2[1]; mt0 = tn; }   /* measure over 0.2 s */
                int dx = pt2[0] - mx0, dy = pt2[1] - my0;
                if (dx * dx + dy * dy > 70 * 70) {
                    int ax = dx < 0 ? -dx : dx, ay = dy < 0 ? -dy : dy;
                    if (ax >= ay) wm_swing(1, dx > 0 ? 1 : -1); else wm_swing(2, dy > 0 ? 1 : -1);
                    wm_user_presses++; wm_last_user = tn;
                    mx0 = pt2[0]; my0 = pt2[1]; mt0 = tn;
                }
            } else mt0 = 0;
        }
    }
    if (p_XInputGetState) {
        uint8_t st[16];
        int slot = -1;
        if (pad_slot >= 0 && in_pad((unsigned)pad_slot, st) == 0) slot = pad_slot;
        else {   /* look for a controller in any of the 4 slots, once a second (asking an empty slot is slow) */
            static uint64_t next_scan;
            uint64_t tn = tb_now();
            int found = __atomic_load_n(&pad_seen, __ATOMIC_ACQUIRE);
            if (found >= 0) { if (in_pad((unsigned)found, st) == 0) slot = found; }
            else if (!in_on() && found == -2 && (pad_slot >= 0 || tn >= next_scan)) {
                next_scan = tn + 60750000u;
                for (int i = 0; i < 4 && slot < 0; i++) if (p_XInputGetState((unsigned)i, st) == 0) slot = i;
            }
        }
        if (slot != pad_slot) { if (pad_slot >= 0) in_rumble[pad_slot] = 0; pad_slot = slot; pad_rumble_was = -1; }   /* (never leave the old one shaking) */
        if (slot >= 0) {
            int want = wm_rumble && wm_state == 2;                            /* the game shakes the remote: shake the controller */
            if (p_XInputSetState && want != pad_rumble_was) {
                uint16_t v[2] = {(uint16_t)(want ? 42000 : 0), (uint16_t)(want ? 30000 : 0)};
                if (in_on()) in_rumble[slot] = want;                         /* its thread does it */
                else p_XInputSetState((unsigned)slot, v);
                pad_rumble_was = want;
            }
            uint16_t x = (uint16_t)(st[4] | st[5] << 8);
            memcpy(lock_pad, st, 16); lock_pad_ok = 1;
            const int menu_ptr = wm_ir_on;                                   /* a menu you point in: the D-pad moves the pointer (with Back: the remote's own cross) */
            if (!menu_ptr || (x & 0x0020)) {
                if (x & 0x0001) b |= WB_UP;    if (x & 0x0002) b |= WB_DOWN;
                if (x & 0x0004) b |= WB_LEFT;  if (x & 0x0008) b |= WB_RIGHT;
            }
            if (pad_act(C_HOME, st) || (x & 0x0030) == 0x0030) b |= WB_HOME;  /* PS / Home, or Start + Back together */
            else { if (pad_act(C_PLUS, st)) b |= WB_PLUS;  if (pad_act(C_MINUS, st)) b |= WB_MINUS; }
            if (pad_act(C_OK, st)) b |= WB_A;                                 /* (with a direction: dodge) */
            if (pad_act(C_BACK, st)) {
                if (!fight) b |= WB_B;
                else if (!lock_on()) {                                /* B / Circle: dodge, unless you gave that button a move */
                    int taken = 0;
                    for (int a = C_STRIKE; a <= C_DODGE; a++)
                        if ((bind[a].p1 && pad_down(bind[a].p1, st) && (bind[a].p1 == bind[C_BACK].p1 || bind[a].p1 == bind[C_BACK].p2)) ||
                            (bind[a].p2 && pad_down(bind[a].p2, st) && (bind[a].p2 == bind[C_BACK].p1 || bind[a].p2 == bind[C_BACK].p2))) taken = 1;
                    if (!taken) b |= WB_A;
                }
            }
            if (!fight) { if (pad_act(C_ONE, st)) b |= WB_ONE;  if (pad_act(C_TWO, st)) b |= WB_TWO; }
            else if (x & 0x0020) { if (x & 0x4000) b |= WB_ONE;  if (x & 0x8000) b |= WB_TWO; }   /* in a fight: hold Back for 1 and 2 */
            int16_t lx = (int16_t)(st[8] | st[9] << 8), ly = (int16_t)(st[10] | st[11] << 8);
            if (lx > 7849 || lx < -7849) sx += lx / 341;                      /* left stick -> Nunchuk stick */
            if (ly > 7849 || ly < -7849) sy += ly / 341;
            if (fight && !lock_on() && pad_act(C_DODGE, st)) b |= WB_A;       /* L1 / LB = dodge, in a fight only */
            if (pad_act(C_BLOCK, st)) b |= WB_B;                              /* L2 / LT = block */
            if (pad_act(C_FORCE, st)) cz |= 1;                                /* R1 / RB = the Force (Nunchuk Z): every strike meanwhile uses it */
            if (pad_act(C_GRAB, st)) cz |= 2;                                 /* R2 / RT = Nunchuk C */
            int rx = (int16_t)(st[12] | st[13] << 8), ry = (int16_t)(st[14] | st[15] << 8), hit = 0;
            static int flick_was, pad_was;
            static uint64_t pad_t;
            uint64_t tnow = tb_now();
            double dt = pad_t ? (double)(tnow - pad_t) / 60750000.0 : 0.0;
            pad_t = tnow;
            if (dt > 0.1) dt = 0.1;
            static int pad_used;                                              /* you have pressed something on it */
            if (x) pad_used = 1;
            int big = rx > 19660 || rx < -19660 || ry > 19660 || ry < -19660;   /* pushed more than 60% */
            if (wm_ir_on) {                                                   /* pointing: the stick moves the pointer */
                float fx = (rx > 7849 || rx < -7849) ? (float)rx / 32768.f : 0.f;
                float fy = (ry > 7849 || ry < -7849) ? (float)ry / 32768.f : 0.f;
                static int at[2];                                   /* at: where the mouse lay when the controller took over */
                int pt[2], have = front && in_cursor(pt, 0);
                if (menu_ptr) {                                               /* the left stick and the D-pad do it too */
                    if (fx == 0.f && fy == 0.f) { if (lx > 7849 || lx < -7849) fx = (float)lx / 32768.f; if (ly > 7849 || ly < -7849) fy = (float)ly / 32768.f; }
                    if (fx == 0.f && fy == 0.f && !(x & 0x0020)) { fx = 0.6f * (float)(((x & 8) != 0) - ((x & 4) != 0)); fy = 0.6f * (float)(((x & 1) != 0) - ((x & 2) != 0)); }
                }
                if (fx != 0.f || fy != 0.f) {                                 /* what moved last is the pointer: controller, mouse or arrow keys */
                    if (!pad_ptr_on && mouse_ptr) { pad_px = wm_ptr_x; pad_py = wm_ptr_y; }   /* go on from where it is */
                    pad_ptr_on = 1; kp_on = 0;
                    if (have) { at[0] = pt[0]; at[1] = pt[1]; }
                } else if (pad_ptr_on && (kp_on || (have && mouse_ptr && (pt[0] - at[0] > 6 || at[0] - pt[0] > 6 || pt[1] - at[1] > 6 || at[1] - pt[1] > 6)))) pad_ptr_on = 0;
                if (!pad_ptr_on && !mouse_ptr && pad_used && menu_ptr) {      /* you play with the controller: show it without being asked */
                    pad_ptr_on = 1;
                    if (have) { at[0] = pt[0]; at[1] = pt[1]; }
                }
                pad_px += fx * 2.2f * (float)dt; pad_py -= fy * 2.2f * (float)dt;   /* across the screen in ~0.9 s */
                if (pad_px < -1.f) pad_px = -1.f; if (pad_px > 1.f) pad_px = 1.f;
                if (pad_py < -1.f) pad_py = -1.f; if (pad_py > 1.f) pad_py = 1.f;
                if (pad_ptr_on) { wm_ptr_x = pad_px; wm_ptr_y = pad_py; mouse_ptr = 1; }
            } else pad_ptr_on = 0;
            if (!wm_ir_on) {
                if (big && !flick_was) {                                      /* a quick push: swing that way */
                    int ax = rx < 0 ? -rx : rx, ay = ry < 0 ? -ry : ry;
                    if (ax >= ay) wm_swing(1, rx > 0 ? 1 : -1); else wm_swing(2, ry < 0 ? 1 : -1);
                    hit = 1;
                }
            }
            flick_was = big;
            int edge = x & ~pad_was;
            pad_was = x;
            static const int pa[9] = {C_STRIKE, C_FSTRIKE, C_PUSH, C_GRAB, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST};
            static int act_was;
            int act_now = 0;
            for (int i = 0; i < 9; i++) act_now |= pad_act(pa[i], st) << i;
            const int ed = act_now & ~act_was;
            act_was = act_now;
            static int rt_was;
            const int rt_now = st[7] > 80, rt_menu = !fight && rt_now && !rt_was;   /* outside a fight RT swings */
            rt_was = rt_now;
            if (((ed & 1) && fight) || rt_menu) {                           /* strike: the way the right stick leans, or left, right, down in turn */
                int ax = rx < 0 ? -rx : rx, ay = ry < 0 ? -ry : ry;
                if (ax > 7849 || ay > 7849) { if (ax >= ay) wm_swing(1, rx > 0 ? 1 : -1); else wm_swing(2, ry < 0 ? 1 : -1); }
                else swing_combo_next();
                hit = 1;
            }
            if (fight && !(x & 0x0020)) {                                     /* one button for each move */
                int mk, md;
                if (ed & 2) { mv_lean(rx, ry, &mk, &md); mv_start(MV_STRIKE, mk, md); hit = 1; }
                if (ed & 4) { mv_start(MV_PUSH, 0, 0); hit = 1; }
                if (ed & 8) { mv_start(MV_GRAB, 0, 0); hit = 1; }
            }
            if (ed & 16) { wm_swing(1, -1); hit = 1; }
            if (ed & 32) { wm_swing(1, 1); hit = 1; }
            if (ed & 64) { wm_swing(2, -1); hit = 1; }
            if (ed & 128) { wm_swing(2, 1); hit = 1; }
            if (edge & 0x0800) pad_motion = !pad_motion;                      /* touchpad click */
            int turned = slot == 4 ? __atomic_exchange_n(&hid.swing, 0, __ATOMIC_ACQ_REL) : 0;
            if (turned && slot == 4 && fight && pad_motion) { wm_swing(turned >> 1, turned & 1 ? 1 : -1); hit = 1; }
            if (ed & 256) { wm_swing(3, 1); hit = 1; }                       /* right stick click = thrust */
            if (edge & 0x0040) wm_pose_rest = wm_pose_rest == 1 ? 0 : 1;      /* left stick click = upright / flat */
            if (hit) { wm_user_presses++; wm_last_user = tb_now(); wm_ulog_add(0xFFFF); }
        }
    }
    {   /* a saber lock: each new press is one gesture */
        static int was, live, flip, click_was;
        static int mx[2], my[2];
        static uint64_t mt, force_until;
        const int lk = lock_on();
        if (!lk) live = 0;
        else {
            int now = 0;                          /* 1 up, 2 down, 4 left, 8 right, 16 shake / Force, 32 stab */
            static const int src[4][3] = {{C_Q_UP, C_SW_U, C_UP}, {C_Q_DOWN, C_SW_D, C_DOWN}, {C_Q_LEFT, C_SW_L, C_LEFT}, {C_Q_RIGHT, C_SW_R, C_RIGHT}};
            static const int arrow[4] = {0x26, 0x28, 0x25, 0x27};
            int clicked = 0;
            if (front) {
                for (int d = 0; d < 4; d++) {
                    for (int j = 0; j < 3; j++) if (held(src[d][j])) now |= 1 << d;
                    if (alias(arrow[d])) now |= 1 << d;
                }
                if (held(C_Q_SHAKE) || held(C_PUSH)) now |= 16;
                if (held(C_THRUST)) now |= 32;
                int pt[2], click = front == 2 && key(0x01) != 0;
                if (in_cursor(pt, 0)) {                  /* the mouse: a click while moving = that way, a still click = shake */
                    uint64_t tn = tb_now();
                    if (tn - mt > 60750000u / 10) { mx[1] = mx[0]; my[1] = my[0]; mx[0] = pt[0]; my[0] = pt[1]; mt = tn; }
                    if (click && !click_was) {
                        int dx = pt[0] - mx[1], dy = pt[1] - my[1], ax = dx < 0 ? -dx : dx, ay = dy < 0 ? -dy : dy;
                        clicked = ax + ay <= 40 ? 16 : ax >= ay ? (dx < 0 ? 4 : 8) : (dy < 0 ? 1 : 2);
                    }
                }
                click_was = click;
            }
            int pad_now = 0;
            if (lock_pad_ok) {
                const uint8_t *st = lock_pad;
                const int x = st[4] | st[5] << 8;
                for (int d = 0; d < 4; d++) if (pad_act(C_Q_UP + d, st) || (x >> d & 1)) pad_now |= 1 << d;   /* and the D-pad */
                for (int k = 0; k < 2; k++) {            /* and either stick, pushed more than 60% */
                    int ax = (int16_t)(st[8 + 4 * k] | st[9 + 4 * k] << 8), ay = (int16_t)(st[10 + 4 * k] | st[11 + 4 * k] << 8);
                    int bx = ax < 0 ? -ax : ax, by = ay < 0 ? -ay : ay;
                    if (bx > 19660 || by > 19660) pad_now |= bx >= by ? (ax < 0 ? 4 : 8) : (ay < 0 ? 2 : 1);
                }
                if (pad_act(C_Q_SHAKE, st)) pad_now |= 16;
                if (pad_act(C_THRUST, st)) pad_now |= 32;
                if (lk == 2 && ((x & 0x0300) || st[6] > 80)) pad_now |= 16;   /* "shake": LB, RB and LT do it too, so any button does */
            }
            now |= pad_now;
            if (!live) { was = now; live = 1; }          /* (what was already held when the lock began doesn't count) */
            const int hit = (now & ~was) | clicked;
            was = now;
            if (hit) {
                force_until = lock_hit(lk, hit, &flip, force_until);
                wm_user_presses++; wm_last_user = tb_now(); wm_ulog_add(0xFFFF);
            }
            sx = sy = 0;
            cz = host_us() < force_until ? 1 : 0;
        }
    }
    {   /* keyboard or controller: whichever you touched last (for the icons) */
        const uint8_t *st = lock_pad;
        if (lock_pad_ok && (st[4] || st[5] || st[6] > 60 || st[7] > 60)) used_pad = 1;
        else if (front) for (int a = 0; a < C_N; a++) if (held(a)) { used_pad = 0; break; }
    }
    lock_pad_ok = 0;
    if (sx < -0x60) sx = -0x60;  if (sx > 0x60) sx = 0x60;
    if (sy < -0x60) sy = -0x60;  if (sy > 0x60) sy = 0x60;
    mv_run(&cz);
    wm_swing_next();
    nc_x = (uint8_t)(0x80 + sx); nc_y = (uint8_t)(0x80 + sy); nc_cz = cz;
    wm_ptr_vis = mouse_ptr;
    {   /* the help bar follows the way this screen is played */
        static uint64_t since;
        static int was;
        static uint16_t b_was;
        static int any_was;
        uint64_t tn = tb_now();
        int pad = pad_slot >= 0, any = b != 0 || sx || sy || cz || (front && (key(0x25) || key(0x26) || key(0x27) || key(0x28))), which;
        which = !front && !pad && gx_hwnd ? HINT_CLICK : wm_ir_on ? (pad ? HINT_PAD_POINT : HINT_POINT) : fight ? (pad ? HINT_PAD_FIGHT : HINT_FIGHT) : pad ? HINT_PAD_MENU : HINT_MENU;
        if (which >= HINT_PAD_POINT && pad_slot == 4) which += hid.kind == HP_SWITCH ? 6 : 3;   /* its own button names */
        const int lk = lock_on();
        if (lk) which = (icon_style() ? HINT_QP_DIR : HINT_Q_DIR) + (lk == 2 ? 1 : lk == 4 ? 2 : 0);
        if (host_us() < ins_key_until) which = ins_can ? HINT_F6_OFF + ins_mode : HINT_F6_NO;
        if (host_us() < p2_say_until) which = ply_dev[1] >= 0 ? HINT_P2_IN : HINT_P2_OUT;
        if (which != was) { was = which; since = tn; }
        if (gx_presents && (lk || tn - since > 60750000u * 3 / 5)) hint_say(which, (any && !any_was) || (b & ~b_was));
        b_was = b; any_was = any;
    }
    return b;
}

static void ipc_update(void);

/* ---- player 2: a controller (your layout from the Controls page) or the keyboard and mouse, with player 1's moves ---- */
static struct { int act_was, flick_was, lock_was, live, flip, kb_ptr; uint16_t x_was; int mx[2], my[2]; uint64_t mt, ok_t, t, force_until; uint32_t sent_nc; int p1_points; } p2;   /* p1_points: player 1 is in a menu you point in */
static uint8_t p2_pad[16];
static int p2_act(int a)
{
    if (ply_dev[1] == 5) return (bind[a].k1 && in_cur.kb_key[bind[a].k1]) || (bind[a].k2 && in_cur.kb_key[bind[a].k2]);
    return pad_act(a, p2_pad);
}
static int p2_toward(int x, int y, int least, int *kind, int *dir)   /* down = +; 1: clearly one way */
{
    const int ax = x < 0 ? -x : x, ay = y < 0 ? -y : y;
    if (ax <= least && ay <= least) return 0;
    if (ax >= ay) { *kind = 1; *dir = x > 0 ? 1 : -1; } else { *kind = 2; *dir = y > 0 ? 1 : -1; }
    return 1;
}
static void p2_read(uint64_t now)                          /* (wm_cur is player 2's remote) */
{
    const uint64_t T = 60750000u;
    const int d = ply_dev[1], kb = d == 5, fight = in_fight && !p2.p1_points, lk = lock_on();
    const uint8_t *k = in_cur.kb_key;
    const float dt = p2.t && now - p2.t < T / 10 ? (float)((double)(now - p2.t) / (double)T) : 0.f;
    p2.t = now;
    memset(p2_pad, 0, sizeof p2_pad);
    if (d >= 0 && d < 5 && (in_cur.pads_ok >> d & 1)) memcpy(p2_pad, in_cur.pads[d], 16);
    const uint8_t *q = p2_pad;
    const uint16_t x = (uint16_t)(q[4] | q[5] << 8), edge = (uint16_t)(x & ~p2.x_was);
    p2.x_was = x;
    const int lx = (int16_t)(q[8] | q[9] << 8), ly = (int16_t)(q[10] | q[11] << 8), rx = (int16_t)(q[12] | q[13] << 8), ry = (int16_t)(q[14] | q[15] << 8);
    uint16_t b = 0;
    uint8_t cz = 0;
    int sx = 0, sy = 0;
    /* moving */
    if (lx > 7849 || lx < -7849) sx += lx / 341;
    if (ly > 7849 || ly < -7849) sy += ly / 341;
    if (kb) {
        sx += 0x60 * ((p2_act(C_RIGHT) || k[0x27]) - (p2_act(C_LEFT) || k[0x25]));
        sy += 0x60 * ((p2_act(C_UP) || k[0x26]) - (p2_act(C_DOWN) || k[0x28]));
    }
    /* where the mouse was 0.1 to 0.2 s ago: the way it moves */
    int mdx = 0, mdy = 0;
    if (kb && in_cur.kb_cli_ok) {
        if (now - p2.mt > T / 10) { p2.mx[1] = p2.mx[0]; p2.my[1] = p2.my[0]; p2.mx[0] = in_cur.kb_cli[0]; p2.my[0] = in_cur.kb_cli[1]; p2.mt = now; }
        mdx = in_cur.kb_cli[0] - p2.mx[1]; mdy = in_cur.kb_cli[1] - p2.my[1];
    }
    /* what is pressed, one bit each, and what is new */
    static const int one[] = {C_STRIKE, C_FSTRIKE, C_PUSH, C_GRAB, C_SW_L, C_SW_R, C_SW_U, C_SW_D, C_THRUST};
    int act = 0;
    for (int i = 0; i < 9; i++) if (p2_act(one[i])) act |= 1 << i;
    if (kb && k[0x01]) act |= 1 << 9;
    if (q[7] > 80) act |= 1 << 10;
    const int ed = act & ~p2.act_was;
    p2.act_was = act;
    const int big = rx > 19660 || rx < -19660 || ry > 19660 || ry < -19660, flick = big && !p2.flick_was;
    p2.flick_was = big;
    int kind = 0, dir = 0;
    /* the remote's buttons */
    if (d >= 0 && d < 5 && (p2_act(C_HOME) || (x & 0x0030) == 0x0030)) {}   /* (the Home menu is player 1's: Back + Start is how you joined) */
    else { if (p2_act(C_PLUS)) b |= WB_PLUS; if (p2_act(C_MINUS)) b |= WB_MINUS; }
    if (!lk) {
        if (p2_act(C_OK)) {
            if (!p2.ok_t) p2.ok_t = now;
            b |= WB_A;
            if (kb && !fight && !wm_ir_on && now - p2.ok_t > T * 2 / 5) b |= WB_B;   /* held in a menu: A and B together */
        } else p2.ok_t = 0;
    }
    if (!fight) {
        if (p2_act(C_BACK)) b |= WB_B;
        if (p2_act(C_ONE)) b |= WB_ONE;
        if (p2_act(C_TWO)) b |= WB_TWO;
        if (kb && k[0x01]) b |= WB_A;
        if (kb && k[0x02]) b |= WB_B;
        if (!wm_ir_on) {
            if ((x & 0x0001) || (kb && k[0x26])) b |= WB_UP;    if ((x & 0x0002) || (kb && k[0x28])) b |= WB_DOWN;
            if ((x & 0x0004) || (kb && k[0x25])) b |= WB_LEFT;  if ((x & 0x0008) || (kb && k[0x27])) b |= WB_RIGHT;
        }
        if (flick && !wm_ir_on && p2_toward(rx, -ry, 7849, &kind, &dir)) wm_swing(kind, dir);
        if (ed & 1 << 10) swing_combo_next();             /* RT swings, as player 1's */
        if (p2_act(C_BLOCK)) { if (kb) cz |= 1; else b |= WB_B; }
        if (p2_act(C_GRAB)) cz |= 2;
        if (p2_act(C_FORCE) && !kb) cz |= 1;
    } else if (!lk) {
        if (p2_act(C_DODGE) || (kb && k[0x09])) b |= WB_A;
        if (p2_act(C_BLOCK) || (kb && k[0x02])) b |= WB_B;
        if (kb && k[0x1B]) b |= WB_PLUS;                  /* Esc: pause */
        if (p2_act(C_FORCE)) cz |= 1;
        if (p2_act(C_GRAB)) cz |= 2;
        if (ed & 1) { if (p2_toward(rx, -ry, 7849, &kind, &dir)) wm_swing(kind, dir); else swing_combo_next(); }
        if (ed & 1 << 9) { if (p2_toward(mdx, mdy, 20, &kind, &dir)) wm_swing(kind, dir); else swing_combo_next(); }
        if (flick && p2_toward(rx, -ry, 7849, &kind, &dir)) wm_swing(kind, dir);
        if (ed & 2) { mv_lean(rx, ry, &kind, &dir); mv_start(MV_STRIKE, kind, dir); }
        if (ed & 4) mv_start(MV_PUSH, 0, 0);
        if (ed & 8) mv_start(MV_GRAB, 0, 0);
        if (ed & 16) wm_swing(1, -1);
        if (ed & 32) wm_swing(1, 1);
        if (ed & 64) wm_swing(2, -1);
        if (ed & 128) wm_swing(2, 1);
        if (ed & 256) wm_swing(3, 1);
    }
    if (d == 4) {                                         /* a PlayStation controller: its touchpad and motion are player 2's then */
        if (edge & 0x0800) pad_motion = !pad_motion;
        const int turned = __atomic_exchange_n(&hid.swing, 0, __ATOMIC_ACQ_REL);
        if (turned && fight && pad_motion && !lk) wm_swing(turned >> 1, turned & 1 ? 1 : -1);
    }
    /* the pointer, in menus you point in */
    if (!wm_ir_on) wm_ptr_vis = 0;
    else if (kb) {
        const float mx = gx_pic_w > 0 ? (float)(in_cur.kb_cli[0] - gx_pic_x) / (float)gx_pic_w * 2.f - 1.f : 9.f;
        const float my = gx_pic_h > 0 ? (float)(in_cur.kb_cli[1] - gx_pic_y) / (float)gx_pic_h * 2.f - 1.f : 9.f;
        wm_ptr_vis = in_cur.kb_cli_ok && mx >= -1.f && mx <= 1.f && my >= -1.f && my <= 1.f;
        if (wm_ptr_vis) { wm_ptr_x = mx; wm_ptr_y = my; }
    } else if (d >= 0) {
        float fx = rx > 7849 || rx < -7849 ? (float)rx / 32768.f : lx > 7849 || lx < -7849 ? (float)lx / 32768.f : 0.6f * (float)(((x & 8) != 0) - ((x & 4) != 0));
        float fy = ry > 7849 || ry < -7849 ? (float)ry / 32768.f : ly > 7849 || ly < -7849 ? (float)ly / 32768.f : 0.6f * (float)(((x & 1) != 0) - ((x & 2) != 0));
        wm_ptr_x += fx * 2.2f * dt; wm_ptr_y -= fy * 2.2f * dt;
        if (wm_ptr_x < -1.f) wm_ptr_x = -1.f; if (wm_ptr_x > 1.f) wm_ptr_x = 1.f;
        if (wm_ptr_y < -1.f) wm_ptr_y = -1.f; if (wm_ptr_y > 1.f) wm_ptr_y = 1.f;
        wm_ptr_vis = 1;
    } else wm_ptr_vis = 0;
    /* a saber lock: each new press is one gesture (as player 1's) */
    if (!lk) p2.live = 0;
    else {
        static const int arrow[4] = {0x26, 0x28, 0x25, 0x27}, mv[4] = {C_UP, C_DOWN, C_LEFT, C_RIGHT}, sw[4] = {C_SW_U, C_SW_D, C_SW_L, C_SW_R};
        int nowp = 0;                                     /* 1 up, 2 down, 4 left, 8 right, 16 shake / Force, 32 stab */
        for (int i = 0; i < 4; i++)
            if (p2_act(C_Q_UP + i) || (kb && (p2_act(mv[i]) || p2_act(sw[i]) || k[arrow[i]])) || (x >> i & 1)) nowp |= 1 << i;
        if (p2_toward(rx, -ry, 19660, &kind, &dir) || p2_toward(lx, -ly, 19660, &kind, &dir)) nowp |= kind == 1 ? (dir > 0 ? 8 : 4) : (dir > 0 ? 2 : 1);
        if (p2_act(C_Q_SHAKE) || (kb && p2_act(C_PUSH)) || (lk == 2 && ((x & 0x0300) || q[6] > 80))) nowp |= 16;
        if (p2_act(C_THRUST)) nowp |= 32;
        if (!p2.live) { p2.lock_was = nowp; p2.live = 1; }
        int hit = nowp & ~p2.lock_was;
        p2.lock_was = nowp;
        if (ed & 1 << 9) hit |= !p2_toward(mdx, mdy, 20, &kind, &dir) ? 16 : kind == 1 ? (dir > 0 ? 8 : 4) : (dir > 0 ? 2 : 1);
        if (hit) p2.force_until = lock_hit(lk, hit, &p2.flip, p2.force_until);
        sx = sy = 0;
        cz = host_us() < p2.force_until ? 1 : 0;
    }
    if (sx < -0x60) sx = -0x60;  if (sx > 0x60) sx = 0x60;
    if (sy < -0x60) sy = -0x60;  if (sy > 0x60) sy = 0x60;
    mv_run(&cz);
    wm_swing_next();
    wm_pose_now = wm_pose_rest;
    wm_buttons = b;
    nc_x = (uint8_t)(0x80 + sx); nc_y = (uint8_t)(0x80 + sy); nc_cz = cz;
    if (b || act || flick) wm_last_user = now;            /* (somebody is playing) */
}
/* Player 2's remote: connects once they have joined, then sends what they do. Before that nothing here happens. */
static void p2_tick(uint64_t now)
{
    static uint64_t last;
    static int dev_was = -1, joined, shaking = -1;
    const int d = ply_dev[1];
    const int beat = now - last >= 60750000u / 100u;
    if (beat) last = now;
    if (d != dev_was) {
        if (d < 0 || dev_was < 0) p2_say_until = host_us() + 5000000u;
        if (shaking >= 0) { in_rumble[shaking] = 0; shaking = -1; }
        if (d >= 0) { ios_note("Controller: device %d is player 2", d); joined = 1; }
        dev_was = d;
    }
    if (!joined) return;
    p2.p1_points = wm_ir_on;
    wm_cur = 1;
    if (d >= 0 && wm_scan && wm_state == 0 && !wm_when) wm_when = now + 60750000u / 2;
    wm_watch(now);
    if (wm_scan && wm_state == 0 && wm_when && now >= wm_when) { wm_connect(); bt_pump(); ipc_update(); }
    if (wm_state == 2 && (!wm_link_at || now >= wm_link_at) && !wm_open(1)) {
        wm_link_at = 0;
        const unsigned before = bt_acl_n;
        wm_link(now);
        if (bt_acl_n != before) { bt_pump(); ipc_update(); }
    }
    if (beat && bind_ready) {
        p2_read(now);
        if (d >= 0 && d < 5) { const int want = wm_rumble && wm_state == 2; in_rumble[d] = want; shaking = want ? d : -1; }
        const uint32_t nc = (uint32_t)nc_x << 16 | (uint32_t)nc_y << 8 | nc_cz;
        if (wm_reporting && wm_open(1) && bt_acl_n <= 32 &&
            (wm_buttons != wm_sent_buttons || nc != p2.sent_nc || wm_swing_kind || now - nc_swing_t0 < 60750000u / 4 || host_us() < shake_until || wm_ptr_vis ||
             (wm_cont && now >= wm_next_report))) {
            wm_sent_buttons = wm_buttons; p2.sent_nc = nc;
            wm_next_report = now + 60750000u / 100u;
            wm_send_input();
            bt_pump();
            ipc_update();
        }
    }
    wm_cur = 0;
}

/* A try is up to 4 presses in a row (each held 0.2 s, 0.45 s apart): menus often need
   "move, then A". "Go on" tries first; B and - (often "back") last. */
typedef struct { const char *name; int n; uint16_t b[4]; uint8_t cz, sw; int8_t sx, sy; uint8_t hold, pose; } Try;
/* sw: swing kind each press; sx/sy: push the Nunchuk stick; hold: keep it pressed this many seconds;
   pose: hold the remote this way meanwhile (1 flat, 2 upright, 3 on its side); if that works, it stays so */
static const Try tries[] = {
    {"A", 1, {WB_A}, 0}, {"A+B", 1, {WB_A | WB_B}, 0}, {"2", 1, {WB_TWO}, 0}, {"+", 1, {WB_PLUS}, 0},
    {"1", 1, {WB_ONE}, 0}, {"1+2", 1, {WB_ONE | WB_TWO}, 0}, {"Z", 1, {0}, 1}, {"C", 1, {0}, 2}, {"A+Z", 1, {WB_A}, 1},
    {"hold A", 1, {WB_A}, 0, 0, 0, 0, 2},
    {"stick right", 1, {0}, 0, 0, 0x60, 0}, {"stick left", 1, {0}, 0, 0, -0x60, 0},
    {"stick up", 1, {0}, 0, 0, 0, 0x60}, {"stick down", 1, {0}, 0, 0, 0, -0x60},
    {"hold upright", 1, {0}, 0, 0, 0, 0, 3, 2}, {"upright, A", 2, {0, WB_A}, 0, 0, 0, 0, 0, 2},
    {"upright, swing", 1, {0}, 0, 1, 0, 0, 0, 2}, {"hold on its side", 1, {0}, 0, 0, 0, 0, 3, 3},
    {"swing sideways", 1, {0}, 0, 1}, {"swing down", 1, {0}, 0, 2}, {"swing x3", 3, {0, 0, 0}, 0, 1}, {"thrust", 1, {0}, 0, 3},
    {"down, A", 2, {WB_DOWN, WB_A}, 0}, {"down, down, A", 3, {WB_DOWN, WB_DOWN, WB_A}, 0},
    {"down x3, A", 4, {WB_DOWN, WB_DOWN, WB_DOWN, WB_A}, 0},
    {"right, A", 2, {WB_RIGHT, WB_A}, 0}, {"right, right, A", 3, {WB_RIGHT, WB_RIGHT, WB_A}, 0},
    {"up, A", 2, {WB_UP, WB_A}, 0}, {"left, A", 2, {WB_LEFT, WB_A}, 0},
    {"down", 1, {WB_DOWN}, 0}, {"right", 1, {WB_RIGHT}, 0}, {"up", 1, {WB_UP}, 0}, {"left", 1, {WB_LEFT}, 0},
    {"B", 1, {WB_B}, 0}, {"-", 1, {WB_MINUS}, 0},
};
/* With the camera on, the screen may want pointing: first point at the middle and at
   20 places in a grid (rest there 0.4 s, then A), then the tries above. */
static const float grid_x[5] = {-0.8f, -0.4f, 0.f, 0.4f, 0.8f}, grid_y[4] = {-0.75f, -0.25f, 0.25f, 0.75f};

/* The path through the menus that worked, kept between runs in native_path.txt
   (next to the report): the next run tries those steps first, screen by screen. */
static char wm_path[64][800];
static int wm_path_n, wm_path_pos, wm_path_loaded, wm_path_done;
static int wm_path_detailed;                              /* the saved path also has the tries that didn't work */
static int wm_path_migrated;                              /* this run's detailed path replaced an old one */
static unsigned long long wm_path_fns;                    /* how far that path got (functions run) */
static uint64_t wm_last_user;                             /* when you last pressed something */
static const char *wm_step_final(const char *step)      /* "down > B > A" -> "A" */
{
    const char *r = step;
    for (const char *p = strstr(step, " > "); p; p = strstr(p + 3, " > ")) r = p + 3;
    return r;
}
static void wm_try_name(int k, int npt, char *out, size_t n);
static int wm_find_try(const char *name, int npt, int ntries)
{
    char nm[48];
    for (int k = 0; k < npt + ntries; k++) { wm_try_name(k, npt, nm, sizeof nm); if (!strcmp(nm, name)) return k; }
    return -1;
}
static int wm_steps_done(void)                            /* steps that worked so far this run */
{
    int n = wm_auto_worked[0] ? 1 : 0;
    for (const char *p = strstr(wm_auto_worked, "; "); p; p = strstr(p + 2, "; ")) n++;
    return n;
}
/* A saved step by name. A pointer step while the camera is off: the pointer can't matter then,
   so it is the plain A press. */
static int wm_find_step(const char *name, int npt, int ntries)
{
    int r = wm_find_try(name, npt, ntries);
    if (r < 0 && !npt && !strncmp(name, "A pointing", 10)) r = wm_find_try("A", npt, ntries);
    return r;
}
static void wm_try_name(int k, int npt, char *out, size_t n)
{
    if (k < npt) {
        float px = k ? grid_x[(k - 1) % 5] : 0.f, py = k ? grid_y[(k - 1) / 5] : 0.f;
        snprintf(out, n, "A pointing at %d%%/%d%%", (int)((px + 1.f) * 50.f), (int)((py + 1.f) * 50.f));
    } else snprintf(out, n, "%s", tries[k - npt].name);
}
static void wm_path_file(char *out, size_t n)
{
    snprintf(out, n, "%s", g_report_path);
    char *a = strrchr(out, '/'), *b = strrchr(out, '\\');
    if (!a || (b && b > a)) a = b;
    size_t at = a ? (size_t)(a + 1 - out) : 0;
    snprintf(out + at, n - at, "native_path.txt");
}
/* Dead ends: step lists that ended on a screen where nothing worked (the run stopped there).
   Kept in native_path.txt; later runs don't make the last move of a dead end again, so
   run after run they try the other choices, like searching a maze. */
#define WM_DEAD_MAX 24
static char wm_dead[WM_DEAD_MAX][640];
static int wm_dead_n, wm_dead_added, wm_stuck_stop;
static int wm_dead_has(const char *prefix, const char *step)   /* would this step finish a dead end? */
{
    char c[640];
    snprintf(c, sizeof c, "%s%s%s", prefix, prefix[0] ? "; " : "", step);
    for (int i = 0; i < wm_dead_n; i++) if (!strcmp(wm_dead[i], c)) return 1;
    return 0;
}
static void wm_dead_add(const char *steps)
{
    for (int i = 0; i < wm_dead_n; i++) if (!strcmp(wm_dead[i], steps)) return;
    if (wm_dead_n == WM_DEAD_MAX) { memmove(wm_dead, wm_dead + 1, sizeof wm_dead[0] * (WM_DEAD_MAX - 1)); wm_dead_n--; }
    snprintf(wm_dead[wm_dead_n++], sizeof wm_dead[0], "%s", steps);
    wm_dead_added++;
}
/* Where real progress last happened: the list's length right after the last step that made the
   game run new code or load new data (not just change the picture). A stuck run's dead end is
   cut just after that point: the first move made there led nowhere new, even if the menus moved. */
static size_t wm_progress_len;
static void wm_dead_add_stuck(void)
{
    size_t len = strlen(wm_auto_worked);
    if (wm_progress_len >= len) { wm_dead_add(wm_auto_worked); return; }
    char d[640];
    snprintf(d, sizeof d, "%s", wm_auto_worked);
    size_t from = wm_progress_len ? wm_progress_len + 2 : 0;
    char *e = from < len ? strstr(d + from, "; ") : NULL;
    if (e) *e = 0;                                        /* keep up to the first step after the progress */
    wm_dead_add(d);
}
static void wm_path_load(void)
{
    wm_path_loaded = 1;
    char fn[1100];
    static char line[20000];
    wm_path_file(fn, sizeof fn);
    FILE *f = fopen(fn, "r");
    if (!f) return;
    if (fgets(line, sizeof line, f) && sscanf(line, "depth %llu", &wm_path_fns) != 1) sscanf(line, "functions %llu", &wm_path_fns);
    if (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        for (char *p = line; *p && wm_path_n < 64; ) {
            char *e = strstr(p, "; ");
            size_t len = e ? (size_t)(e - p) : strlen(p);
            if (len && len < sizeof wm_path[0]) { memcpy(wm_path[wm_path_n], p, len); wm_path[wm_path_n][len] = 0; wm_path_n++; }
            if (!e) break;
            p = e + 2;
        }
    }
    for (int i = 0; i < wm_path_n; i++) if (strstr(wm_path[i], " > ")) wm_path_detailed = 1;
    while (fgets(line, sizeof line, f)) {                 /* dead ends from earlier runs */
        line[strcspn(line, "\r\n")] = 0;
        if (!strncmp(line, "dead end 2: ", 12) && line[12] && wm_dead_n < WM_DEAD_MAX)   /* "2": found after the */
            snprintf(wm_dead[wm_dead_n++], sizeof wm_dead[0], "%s", line + 12);         /* save-file fix; older ones are dropped */
    }
    fclose(f);
}
static void wm_path_save(unsigned long long fns)          /* keep this run's path if it got at least as far */
{
    static char old[52000];
    char fn[1100];
    old[0] = 0;
    for (int i = 0; i < wm_path_n; i++) {
        size_t u = strlen(old);
        snprintf(old + u, sizeof old - u, "%s%s", i ? "; " : "", wm_path[i]);
    }
    int better = wm_auto_worked[0] && fns >= wm_path_fns;
    /* An old saved path (only the steps that worked) can't be replayed exactly. A new one with every
       press in it that got nearly as far (97%) is worth more: it takes its place, once. */
    int migrate = !better && wm_auto_worked[0] && wm_path_n && !wm_path_detailed && strstr(wm_auto_full, " > ") &&
                  fns * 100 >= wm_path_fns * 97;
    if (migrate) { better = 1; wm_path_migrated = 1; }
    if (map_active || (!better && !wm_dead_added)) return;   /* (with a map the old list isn't used) */
    wm_path_file(fn, sizeof fn);
    FILE *f = fopen(fn, "w");
    if (!f) return;
    fprintf(f, "depth %llu\n%s\n", better ? fns : wm_path_fns, better ? wm_auto_full : old);
    for (int i = 0; i < wm_dead_n; i++) fprintf(f, "dead end 2: %s\n", wm_dead[i]);
    fclose(f);
}

/* The map of the game's screens, kept between runs in native_map.txt: how each screen looks (its
   fingerprint) and where every button tried there led. Screen 0 stands for all big 3D scenes (fights). */
#define MAP_N 400
#define MAP_A 96                                          /* 0-20: A pointing at fixed places, 21...: the list of tries, */
#define MAP_T 56                                          /* 56...: A pointing at the things on the screen */
#define MAP_K 24
typedef struct { int n; uint32_t sk[MAP_K]; uint8_t tries[MAP_A], bad[MAP_A]; int16_t to[MAP_A]; int nt; float tx[MAP_A - MAP_T], ty[MAP_A - MAP_T]; } MapScr;
static MapScr map_s[MAP_N];
static int map_n = 1, map_loaded, map_new, map_changed, map_here = -2, map_fights;
static uint8_t map_goal_n[MAP_N];                         /* how often a screen was the goal this run */
static void map_clear(MapScr *m) { memset(m, 0, sizeof *m); for (int a = 0; a < MAP_A; a++) m->to[a] = -1; }
static int map_same(const uint32_t *a, int na, const uint32_t *b, int nb)   /* both sorted: 3 of 4 in common? */
{
    int i = 0, j = 0, all = 0, both = 0;
    while (all < MAP_K && (i < na || j < nb)) {
        if (i < na && j < nb && a[i] == b[j]) { both++; i++; j++; }
        else if (j >= nb || (i < na && a[i] < b[j])) i++;
        else j++;
        all++;
    }
    return all && both * 4 >= all * 3;
}
static int scr_sketch(uint32_t *sk)                       /* the lasting numbers, the smallest MAP_K of them; -1: a 3D scene */
{
    unsigned pics = scr_pics - 1;
    if (pics && (gx_tris - scr_tris0) / pics > 15000) return -1;
    int n = 0;
    for (int i = 0; i < SCR_N; i++) {
        if (!scr_tab[i].h || (unsigned)scr_tab[i].n * 10 < pics * 9) continue;
        uint32_t h = scr_tab[i].h;
        if (n == MAP_K && h >= sk[n - 1]) continue;
        int k = n < MAP_K ? n++ : n - 1;
        for (; k > 0 && sk[k - 1] > h; k--) sk[k] = sk[k - 1];
        sk[k] = h;
    }
    return n;
}
/* The things on the screen worth pointing at: every lasting picture; letters side by side make one word. */
static int map_targets(float *tx, float *ty, int max)
{
    static ScrBox b[SCR_N / 2];
    int n = 0;
    unsigned pics = scr_pics - 1;
    for (int i = 0; i < SCR_N && n < 400; i++) {
        ScrBox q = scr_tab[i].at;
        if (!scr_tab[i].h || (unsigned)scr_tab[i].n * 10 < pics * 7) continue;
        if (q.x1 - q.x0 > 1.2f || q.y1 - q.y0 > 1.2f || q.x1 <= q.x0 || q.y1 <= q.y0) continue;   /* a background, or not really there */
        if (q.x1 < -1 || q.x0 > 1 || q.y1 < -1 || q.y0 > 1) continue;
        b[n++] = q;
    }
    for (int again = 1; again; ) {                        /* same row, hardly any room between them: one thing */
        again = 0;
        for (int i = 0; i < n; i++) for (int j = i + 1; j < n; j++) {
            float hi = b[i].y1 - b[i].y0, hj = b[j].y1 - b[j].y0, h = hi < hj ? hi : hj;
            float over = (b[i].y1 < b[j].y1 ? b[i].y1 : b[j].y1) - (b[i].y0 > b[j].y0 ? b[i].y0 : b[j].y0);
            float gap = (b[i].x0 > b[j].x0 ? b[i].x0 : b[j].x0) - (b[i].x1 < b[j].x1 ? b[i].x1 : b[j].x1);
            if (over < 0.5f * h || gap > 0.6f * h || hi > 2.5f * hj || hj > 2.5f * hi) continue;
            ScrBox m = {b[i].x0 < b[j].x0 ? b[i].x0 : b[j].x0, b[i].y0 < b[j].y0 ? b[i].y0 : b[j].y0,
                        b[i].x1 > b[j].x1 ? b[i].x1 : b[j].x1, b[i].y1 > b[j].y1 ? b[i].y1 : b[j].y1};
            b[i] = m; b[j] = b[--n]; j--; again = 1;
        }
    }
    int k = 0;
    for (int i = 0; i < n; i++) for (int j = i + 1; j < n; j++)   /* top to bottom, left to right */
        if (b[j].y0 + b[j].y1 < b[i].y0 + b[i].y1 - 0.02f || (b[j].y0 + b[j].y1 < b[i].y0 + b[i].y1 + 0.02f && b[j].x0 < b[i].x0)) { ScrBox t = b[i]; b[i] = b[j]; b[j] = t; }
    for (int i = 0; i < n && k < max; i++) {
        float x = (b[i].x0 + b[i].x1) / 2, y = (b[i].y0 + b[i].y1) / 2;
        if (x < -0.97f || x > 0.97f || y < -0.97f || y > 0.97f) continue;
        int near_one = 0;
        for (int j = 0; j < k; j++) near_one |= fabsf(tx[j] - x) < 0.05f && fabsf(ty[j] - y) < 0.05f;
        if (!near_one) { tx[k] = x; ty[k++] = y; }
    }
    return k;
}
static int map_points(int a) { return a < 21 || a >= MAP_T; }
static int map_has(const MapScr *m, int a, int na) { return a < na || (a >= MAP_T && a < MAP_T + m->nt); }
static int map_find(const uint32_t *sk, int n)
{
    for (int i = 1; i < map_n; i++) if (map_same(sk, n, map_s[i].sk, map_s[i].n)) return i;
    return -1;
}
static int map_add(const uint32_t *sk, int n)
{
    if (map_n == MAP_N) return -1;
    map_clear(&map_s[map_n]);
    memcpy(map_s[map_n].sk, sk, (size_t)n * 4); map_s[map_n].n = n;
    map_new++; map_changed = 1;
    return map_n++;
}
static void map_note(int from, int a, int now_at)         /* button a on this screen led there */
{
    if (from <= 0 || a < 0 || a >= MAP_A) return;
    MapScr *m = &map_s[from];
    if (m->tries[a] < 250) m->tries[a]++;
    if (now_at != from) {
        if (m->to[a] >= 0 && m->to[a] != now_at && m->bad[a] < 250) m->bad[a]++;
        m->to[a] = (int16_t)now_at;
    } else if (m->to[a] >= 0 && ++m->bad[a] >= 5) { m->to[a] = -1; m->bad[a] = 0; }
    map_changed = 1;
}
/* What to press here: towards a fight if a way is known and this run had none yet; else towards the newest
   screen with something untried; -1: nothing left to find. */
static int map_next(int at, int na, int pointing)
{
    static int cost[MAP_N], first[MAP_N];
    static uint8_t done[MAP_N];
    if (at <= 0) return -1;
    for (int i = 0; i < map_n; i++) { cost[i] = 1 << 29; done[i] = 0; first[i] = -1; }
    cost[at] = 0;
    for (;;) {
        int u = -1;
        for (int i = 0; i < map_n; i++) if (!done[i] && cost[i] < 1 << 29 && (u < 0 || cost[i] < cost[u])) u = i;
        if (u < 0) break;
        done[u] = 1;
        if (!u) continue;                                 /* a fight: no buttons known from there */
        for (int a = 0; a < MAP_A; a++) {
            int v = map_s[u].to[a];
            if (v < 0 || v >= map_n || (u == at && map_points(a) && !pointing)) continue;
            int c = cost[u] + 1 + 3 * map_s[u].bad[a];
            if (c < cost[v]) { cost[v] = c; first[v] = u == at ? a : first[u]; }
        }
    }
    int goal = -1;
    if (!map_fights && cost[0] < 1 << 29 && map_goal_n[0] < 60) goal = 0;
    for (int i = map_n - 1; i > 0 && goal < 0; i--) {
        if (cost[i] >= 1 << 29 || (i != at && map_goal_n[i] >= 30)) continue;
        for (int a = 0; a < MAP_A; a++) if (map_has(&map_s[i], a, na) && !map_s[i].tries[a] && !(i == at && !pointing && map_points(a))) { goal = i; break; }
    }
    if (goal < 0) return -1;
    if (goal != at) { map_goal_n[goal]++; return first[goal]; }
    if (!map_s[at].tries[21]) return 21;                  /* plain A first */
    for (int a = MAP_T; pointing && a < MAP_T + map_s[at].nt; a++) if (!map_s[at].tries[a]) return a;   /* then the things on it */
    for (int a = pointing ? 0 : 21; a < na; a++) if (!map_s[at].tries[a]) return a;
    return -1;
}
static void map_file(char *out, size_t n)
{
    wm_path_file(out, n);
    char *e = strstr(out + (strlen(out) > 15 ? strlen(out) - 15 : 0), "native_path.txt");
    if (e) memcpy(e, "native_map.txt", 15);
}
static void map_load(void)
{
    map_loaded = 1;
    map_clear(&map_s[0]);
    char fn[1100];
    static char line[8000];
    map_file(fn, sizeof fn);
    FILE *f = fopen(fn, "r");
    if (!f) return;
    if (fgets(line, sizeof line, f) && !strncmp(line, "map 1", 5))
        while (map_n < MAP_N && fgets(line, sizeof line, f)) {
            MapScr *m = &map_s[map_n];
            map_clear(m);
            char *q = line;
            if (*q++ != 'S') break;
            m->n = (int)strtol(q, &q, 10);
            if (m->n < 1 || m->n > MAP_K) break;
            for (int k = 0; k < m->n; k++) m->sk[k] = (uint32_t)strtoul(q, &q, 16);
            for (char *w = q; (w = strchr(w, '@')) && m->nt < MAP_A - MAP_T; w++) if (sscanf(w + 1, "%f,%f", &m->tx[m->nt], &m->ty[m->nt]) == 2) m->nt++;
            while ((q = strchr(q, '|'))) {
                int a, t, to, b;
                if (sscanf(++q, "%d,%d,%d,%d", &a, &t, &to, &b) == 4 && a >= 0 && a < MAP_A) { m->tries[a] = (uint8_t)t; m->to[a] = (int16_t)to; m->bad[a] = (uint8_t)b; }
            }
            map_n++;
        }
    fclose(f);
    for (int i = 1; i < map_n; i++) for (int a = 0; a < MAP_A; a++) if (map_s[i].to[a] >= map_n) map_s[i].to[a] = -1;
}
static void map_save(void)
{
    if (!map_changed || !map_active) return;
    map_changed = 0;
    char fn[1100], tmp[1110];
    map_file(fn, sizeof fn);
    snprintf(tmp, sizeof tmp, "%s.tmp", fn);
    FILE *f = fopen(tmp, "w");
    if (!f) return;
    fprintf(f, "map 1\n");
    for (int i = 1; i < map_n; i++) {
        const MapScr *m = &map_s[i];
        fprintf(f, "S%d", m->n);
        for (int k = 0; k < m->n; k++) fprintf(f, " %X", m->sk[k]);
        for (int a = 0; a < MAP_A; a++) if (m->tries[a]) fprintf(f, "|%d,%d,%d,%d", a, m->tries[a], m->to[a], m->bad[a]);
        for (int k = 0; k < m->nt; k++) fprintf(f, "@%.3f,%.3f", m->tx[k], m->ty[k]);
        fputc('\n', f);
    }
    if (fclose(f) == 0) { remove(fn); rename(tmp, fn); }
}
/* The next button, or -2: not sure yet what is on the screen (look again in a moment), or -3: no map
   here (nothing with a texture was ever seen): the old way. */
static int map_from = -1, map_did = -1;                   /* where the last button was pressed, and which */
static int map_step(uint64_t now, int npt, int ntries)
{
    static uint32_t sk0[MAP_K];
    static int n0, looks, empty, blank;
    if (!gx_presents) return -3;
    static unsigned spin;
    if (!map_loaded) map_load();
    if (chip_on) {
        int st = __atomic_load_n(&scr_state, __ATOMIC_ACQUIRE);
        if (!st) scr_again();
        if (st != 3) return ++empty > 60 ? (empty = 0, 21) : -2;
    } else {
        if (!scr_on) { scr_begin(); return -2; }
        if (scr_pics < 12) return ++empty > 60 ? (empty = 0, scr_on = 0, 21) : -2;
    }
    uint32_t sk[MAP_K];
    int n = scr_sketch(sk), na = 21 + ntries < MAP_T ? 21 + ntries : MAP_T, at;
    empty = 0;
    if (n < 0) at = 0;
    else if (n < 2) {                                     /* nothing but a film, or loading */
        scr_stop();
        if (!map_active && ++blank > 120) return -3;
        if (++looks < 3) { scr_again(); return -2; }
        looks = 0; map_here = -1;
        return 21;                                        /* A skips most films; the button before still counts */
    } else {
        at = map_find(sk, n);
        if (at < 0) {                                     /* a new screen: only if it looks the same a moment later */
            if (!(n0 && map_same(sk, n, sk0, n0)) && ++looks < 6) { memcpy(sk0, sk, sizeof sk0); n0 = n; scr_again(); return -2; }
            at = map_add(sk, n);
            map_new_at = now;
        }
    }
    n0 = 0; looks = 0;
    if (at < 0) { scr_stop(); return -3; }
    map_active = 1;
    if (map_from > 0) map_note(map_from, map_did, at);
    if (at == 0 && map_here != 0) { map_fights++; map_new_at = now; }
    map_here = at; map_from = -1;
    if (at > 0 && !map_s[at].nt) map_s[at].nt = map_targets(map_s[at].tx, map_s[at].ty, MAP_A - MAP_T);
    scr_stop();
    map_save();
    if (at == 0) {                                        /* a fight: everything that can win one, in turn */
        static const char *const mv[] = {"swing sideways", "swing down", "A", "swing x3", "thrust", "stick up", "swing sideways", "Z", "A+Z", "swing down", "C", "stick left"};
        int k = wm_find_try(mv[spin++ % (sizeof mv / sizeof mv[0])], 0, ntries);
        return 21 + (k < 0 ? 0 : k);
    }
    int a = map_next(at, na, npt > 0);
    if (a < 0) { spin = spin * 1664525u + 1013904223u; a = (npt ? 0 : 21) + (int)((spin >> 8) % (unsigned)(na - (npt ? 0 : 21))); }   /* all known: anything */
    map_from = at; map_did = a;
    return a;
}

/* The presser that tries buttons by itself when nobody has pressed anything for 3 s found the way through the menus
   while the port was being made. It plays for player 1, so it is off (as in the TFU2 port) unless native_autopress.txt
   says "on" or NATIVE_AUTO_PRESS is set. */
static int auto_press(void)
{
    static int on = -1;
    if (on < 0) {
        char path[1200], w[8] = {0};
        snprintf(path, sizeof path, "%s/../native_autopress.txt", nand_root);
        FILE *f = fopen(path, "r");
        if (f) { if (!fgets(w, sizeof w, f)) w[0] = 0; fclose(f); }
        on = getenv("NATIVE_AUTO_PRESS") != NULL || !strncmp(w, "on", 2);
    }
    return on;
}
/* About 100 times a second: connect when the game listens, read the buttons, send reports. */
static void wm_tick(uint64_t now)
{
    p2_tick(now);
    wm_watch(now);
    if (wm_scan && wm_state == 0 && wm_when && now >= wm_when) { wm_connect(); bt_pump(); ipc_update(); }
    if (wm_state == 2 && (!wm_link_at || now >= wm_link_at) && !wm_open(1)) {
        wm_link_at = 0;
        unsigned before = bt_acl_n;
        wm_link(now);
        if (bt_acl_n != before) { bt_pump(); ipc_update(); }
    }
    static uint64_t last;
    if (now - last < 60750000u / 100u) return;
    last = now;
    uint64_t k0 = tb_now();
    uint16_t b = input_read();
    hic_note(5, tb_now() - k0);
    static uint16_t prev;
    if (b & ~prev) { wm_user_presses++; wm_last_user = now; wm_ulog_add((uint16_t)(b & ~prev)); }
    if (!wm_path_loaded) wm_path_load();
    prev = b;
    /* Nobody at the keyboard and the game has run nothing new for 3 s: try buttons by itself,
       one after another, and note which one made the game run new code. */
    static const uint64_t T = 60750000u;                 /* one second of the time base */
    static uint64_t auto_next, auto_at, auto_seen_idle, auto_press_at, auto_span;
    static int auto_k = -1, auto_replay, auto_replay_fail, cam_was, auto_detour, path_misses;
    static int auto_again, auto_resume, auto_explored;     /* during a detour: the saved step again, every 3rd try */
    static char pend[16][48];                               /* tries that didn't work since the last one that did */
    static int pend_n, auto_pre, rp_i, rp_n;                /* replaying the tries before a saved step's last one */
    static char rp[32][48];
    static int ahead_j, auto_ahead;                         /* during a detour: the saved path's later steps first */
    /* How much the screen moves by itself: the biggest change from one picture to the next
       (in 1/4 s buckets over 2 s), and between snapshots taken every 1/8 s over 2 s. */
    static uint8_t sig_prev[768], sig0[768], ring[16][768];
    static int flick[8], flick_b = -1, noise0, sig0_taken, ring_n;
    static uint64_t ring_t;
    static unsigned long long sig_seen, sig0_n;
    const uint8_t *sig_now = gx_sig[__atomic_load_n(&gx_sig_cur, __ATOMIC_ACQUIRE)];
    if (gx_sig_n != sig_seen) {
        int b = (int)((now / (T / 4)) & 7);
        if (b != flick_b) { flick[b] = 0; flick_b = b; }
        int d = sig_seen ? gx_sig_cells(sig_now, sig_prev) : 0;
        if (d > flick[b]) flick[b] = d;
        memcpy(sig_prev, sig_now, 768); sig_seen = gx_sig_n;
    }
    if (now - ring_t >= T / 8) { memcpy(ring[ring_n++ & 15], sig_now, 768); ring_t = now; }
    static uint64_t cam_wait;
    if (wm_ir_on != cam_was) {                            /* for the report: when the game turns its camera on/off */
        ios_note("Controller: the game turned the camera %s (%d steps in, last try %s)", wm_ir_on ? "on" : "off",
                 wm_steps_done(),
                 wm_last_tried[0] ? wm_last_tried : "none");
        cam_was = wm_ir_on;
        if (wm_ir_on && auto_k == -1) auto_next = now;    /* pointer steps are possible now */
    }
    static unsigned long long auto_disc0, auto_disc_rate, disc_hist[4];
    static uint64_t disc_hist_t;
    if (now - disc_hist_t >= T) {                         /* new disc data per second, for the last 4 s */
        memmove(disc_hist + 1, disc_hist, 3 * sizeof disc_hist[0]);
        disc_hist[0] = disc_new_bytes; disc_hist_t = now;
    }
    static Try cur;
    static float auto_px, auto_py;
    static char tried[48];
    int ntries = (int)(sizeof tries / sizeof tries[0]), npt = wm_ir_on ? 21 : 0;
    if (!wm_auto_round) {                                /* how long one full round takes */
        uint64_t r = 0;
        for (int i = 0; i < ntries; i++) r += (uint64_t)tries[i].n * (9 * T / 20) + 6 * T / 5 + (uint64_t)tries[i].hold * T;
        wm_auto_round = r;
    }
    wm_auto_round_now = wm_auto_round + (wm_ir_on ? 21 * (3 * T / 2) : 0);
    /* Did it work? New game code soon after the presses, or the game loading clearly more
       new disc data than it was already streaming (music) before. */
    int by_code = auto_k >= 0 && auto_at && g_idle_since > auto_at && g_idle_since != auto_seen_idle;
    double win = auto_at ? (double)(now - auto_at) / (double)T : 0;
    int by_disc = !by_code && auto_k >= 0 && auto_at && now - auto_at < auto_span + 2 * T &&
                  (double)(disc_new_bytes - auto_disc0) > 2.0 * (double)auto_disc_rate * win + 1048576.0;
    #define TAKE_SIG0() do {                                /* the picture as the press starts */ \
        memcpy(sig0, sig_now, 768); sig0_n = gx_sig_n; sig0_taken = 1; noise0 = 0;              \
        for (int i = 0; i < 8; i++) if (flick[i] > noise0) noise0 = flick[i];                     \
        int m = ring_n < 16 ? ring_n : 16;                                                        \
        for (int i = 0; i < m; i++) for (int j = i + 1; j < m; j++) {                              \
            int d = gx_sig_cells(ring[i], ring[j]); if (d > noise0) noise0 = d; }                  \
    } while (0)
    if (auto_k >= 0 && auto_at && !sig0_taken && now >= auto_press_at) TAKE_SIG0();
    int by_screen = !map_active && !by_code && !by_disc && !(auto_pre && !auto_replay) &&   /* (the tries before a saved step: a */
                    auto_k >= 0 && auto_at && sig0_taken && gx_sig_n > sig0_n + 1 &&   /* picture change is expected) */
                    now - auto_at < auto_span + 2 * T && gx_sig_cells(sig_now, sig0) > 2 * noise0 + 6;
    if (by_code || by_disc || by_screen) {
        if (by_code) auto_seen_idle = g_idle_since;
        if (by_disc || by_screen || g_idle_since - auto_at < auto_span + 2 * T) {
            ios_note("Controller: %s right after pressing %s by itself%s",
                     by_disc ? "the game loaded new data" : by_screen ? "the screen changed" : "new game code ran",
                     tried, auto_replay || auto_pre ? " (from the saved path)" : "");
            if (auto_pre && !auto_replay) {               /* the game moved on during the tries before the last one */
                wm_path_pos++; wm_path_done++; path_misses = 0; auto_detour = 0;
            }
            auto_pre = 0;
            if (auto_ahead && auto_ahead < wm_path_n) {   /* a later saved step worked: the screen was already past */
                ios_note("Controller: saved step %d '%s' worked early: the path skips ahead", auto_ahead + 1, tried);
                wm_path_pos = auto_ahead + 1; wm_path_done++; path_misses = 0; auto_detour = 0; ahead_j = 0;
            } else if (auto_replay) {
                if (auto_again) ios_note("Controller: saved step '%s' worked when tried again later", tried);
                wm_path_pos++; wm_path_done++; auto_replay = 0; path_misses = 0; auto_detour = 0; auto_again = 0;
            }
            else if (auto_detour && wm_path_pos < wm_path_n) {   /* another try did the saved step's job: */
                ios_note("Controller: saved step '%s' replaced by '%s', path goes on", wm_step_final(wm_path[wm_path_pos]), tried);
                wm_path_pos++;                            /* carry on with the saved path's next step */
                auto_detour = 0;
            }
            if (cur.pose && cur.pose - 1 != wm_pose_rest) {
                wm_pose_rest = cur.pose - 1;
                ios_note("Controller: from now on held %s", wm_pose_rest == 1 ? "upright" : wm_pose_rest == 2 ? "on its side" : "flat");
            }
            size_t used = strlen(wm_auto_worked);           /* keep the whole list, in order */
            if (used + strlen(tried) + 3 < sizeof wm_auto_worked)
                snprintf(wm_auto_worked + used, sizeof wm_auto_worked - used, "%s%s", used ? "; " : "", tried);
            if (by_code || by_disc) wm_progress_len = strlen(wm_auto_worked);
            used = strlen(wm_auto_full);
            if (used + (size_t)(pend_n + 1) * 51 + 3 < sizeof wm_auto_full) {
                if (used) { memcpy(wm_auto_full + used, "; ", 3); used += 2; }
                for (int i = 0; i < pend_n; i++) used += (size_t)snprintf(wm_auto_full + used, sizeof wm_auto_full - used, "%s > ", pend[i]);
                snprintf(wm_auto_full + used, sizeof wm_auto_full - used, "%s", tried);
            }
            pend_n = 0;
            auto_k = -1;                                  /* a new screen: start the list again */
        }
        auto_at = 0;
    }
    uint8_t auto_cz = 0;
    int auto_sx = 0, auto_sy = 0;
    if (auto_press() && !wm_user_presses && g_idle_since && now - g_idle_since > 3 * T && wm_reporting) {
        int go = -3;
        if (now >= auto_next && (go = map_step(now, npt, ntries)) == -2) { auto_next = now + 2 * T / 5; goto auto_wait; }
        if (now >= auto_next) {
            int next = (auto_k + 1) % (npt + ntries);
            if (go >= 0) {                                /* the map knows what to press */
                next = go >= MAP_T ? 0 : go < 21 ? (npt ? go : 0) : npt + go - 21;
                auto_pre = auto_replay = auto_detour = auto_ahead = 0; wm_path_pos = wm_path_n;
            } else if (auto_pre) {                               /* next of the tries before the saved step's last one */
                int r = -1;
                while (++rp_i < rp_n - 1 && (r = wm_find_step(rp[rp_i], npt, ntries)) < 0) {}
                if (rp_i < rp_n - 1) next = r;
                else {                                    /* now the step's own last try */
                    auto_pre = 0;
                    r = wm_find_step(rp[rp_n - 1], npt, ntries);
                    if (r >= 0) { next = r; auto_replay = 1; auto_replay_fail = 0; }
                }
            } else if (auto_replay && auto_again) {              /* tried again during a detour: still no */
                auto_replay = 0; auto_again = 0; next = auto_resume;
            } else if (auto_replay) {                     /* the saved step didn't work (yet) */
                if (++auto_replay_fail < 4) next = auto_k;   /* the screen may still be fading in: again */
                else {                                    /* 4 times no: try others, but keep the path */
                    auto_replay = 0;
                    if (++path_misses > 3) wm_path_pos = wm_path_n;   /* lost: 3 saved steps in a row failed */
                    else { auto_detour = 1; auto_explored = 0; ahead_j = wm_path_pos + 1; }
                }
            } else if (auto_detour && auto_k >= 0 && wm_path_pos < wm_path_n && ++auto_explored % 3 == 0 &&
                       !wm_dead_has(wm_auto_worked, wm_step_final(wm_path[wm_path_pos]))) {
                int r = wm_find_step(wm_step_final(wm_path[wm_path_pos]), npt, ntries);   /* the screen may be ready now: the saved step again */
                if (r >= 0) { auto_resume = next; next = r; auto_replay = 1; auto_again = 1; }
            }
            int hold = 0;
            if (!auto_replay && !auto_pre && auto_k == -1 && wm_path_pos < wm_path_n && !wm_ir_on &&
                !strncmp(wm_step_final(wm_path[wm_path_pos]), "A pointing", 10)) {   /* a pointer step, but the camera is still off */
                if (!cam_wait) cam_wait = now;
                if (now - cam_wait < 12 * T) hold = 1;    /* the game may still be turning it on: wait */
                else ios_note("Controller: the saved path wanted the pointer, but the game kept the camera off: pressing A");
            } else cam_wait = 0;
            if (hold) { auto_next = now + T / 2; goto auto_wait; }
            cam_wait = 0;
            if (!auto_replay && !auto_pre && auto_k == -1 && wm_path_pos < wm_path_n &&
                wm_dead_has(wm_auto_worked, wm_step_final(wm_path[wm_path_pos]))) {
                ios_note("Controller: saved step '%s' leads to a dead end found before: trying others", wm_step_final(wm_path[wm_path_pos]));
                auto_detour = 1; auto_explored = 0; ahead_j = wm_path_pos + 1;   /* explore here instead */
                if (++path_misses > 3) wm_path_pos = wm_path_n;
            } else if (!auto_replay && !auto_pre && auto_k == -1 && wm_path_pos < wm_path_n) {   /* a new screen: the saved path's next step first */
                int r = wm_find_step(wm_step_final(wm_path[wm_path_pos]), npt, ntries);
                if (r < 0) wm_path_pos = wm_path_n;
                else {                                    /* split "down > B > A"; the tries before the last one first */
                    rp_n = 0;
                    for (const char *q = wm_path[wm_path_pos]; q && rp_n < 32; ) {
                        const char *e = strstr(q, " > ");
                        size_t len = e ? (size_t)(e - q) : strlen(q);
                        if (len < sizeof rp[0]) { memcpy(rp[rp_n], q, len); rp[rp_n][len] = 0; rp_n++; }
                        q = e ? e + 3 : NULL;
                    }
                    if (rp_n == 1 && !wm_path_detailed && npt && strncmp(rp[0], "A pointing", 10)) {
                        /* an old path (only the steps that worked) and the camera is on: the run that saved
                           it pointed at all 21 places first (its list starts with them), which may have
                           chosen something on this screen. Do the same before the saved step. */
                        memcpy(rp[npt], rp[0], sizeof rp[0]);
                        for (int k = 0; k < npt; k++) wm_try_name(k, npt, rp[k], sizeof rp[k]);
                        rp_n = npt + 1;
                        ios_note("Controller: camera on: pointing at the 21 places first, like the run that saved the path");
                    }
                    int f = -1;
                    for (rp_i = 0; rp_i < rp_n - 1 && (f = wm_find_step(rp[rp_i], npt, ntries)) < 0; rp_i++) {}
                    if (rp_i < rp_n - 1) { next = f; auto_pre = 1; }
                    else { next = r; auto_replay = 1; }
                    auto_replay_fail = 0;
                }
            }
            auto_ahead = 0;
            while (auto_detour && !auto_replay && !auto_pre && ahead_j && ahead_j < wm_path_n && ahead_j <= wm_path_pos + 4) {
                int j = ahead_j++, r = wm_find_step(wm_step_final(wm_path[j]), npt, ntries);
                if (r >= 0 && !wm_dead_has(wm_auto_worked, wm_step_final(wm_path[j]))) { next = r; auto_ahead = j; break; }
            }
            if (go < 0 && !auto_replay && !auto_pre && !auto_ahead && wm_dead_n) {              /* don't make a move that ends in a known dead end */
                char nm[48];
                for (int g = 0; g < npt + ntries; g++) {
                    wm_try_name(next, npt, nm, sizeof nm);
                    if (!wm_dead_has(wm_auto_worked, nm)) break;
                    next = (next + 1) % (npt + ntries);
                }
            }
            if (auto_k >= 0) {                            /* the last try didn't work: keep it for the path */
                if (pend_n == 16) { memmove(pend, pend + 1, sizeof pend[0] * 15); pend_n--; }
                snprintf(pend[pend_n++], sizeof pend[0], "%s", tried);
            }
            auto_k = next;
            if (auto_k < npt) {
                auto_px = auto_k ? grid_x[(auto_k - 1) % 5] : 0.f;
                auto_py = auto_k ? grid_y[(auto_k - 1) / 5] : 0.f;
                Try t = {"", 1, {WB_A}, 0};
                cur = t;
                if (go >= MAP_T) { auto_px = map_s[map_here].tx[go - MAP_T]; auto_py = map_s[map_here].ty[go - MAP_T]; }
                auto_press_at = now + 2 * T / 5;          /* rest the pointer there first */
                snprintf(tried, sizeof tried, "A pointing at %d%%/%d%%", (int)((auto_px + 1.f) * 50.f), (int)((auto_py + 1.f) * 50.f));
            } else {
                auto_px = auto_py = 0.f;
                cur = tries[auto_k - npt];
                auto_press_at = now;
                snprintf(tried, sizeof tried, "%s", cur.name);
            }
            auto_span = (auto_press_at - now) + (uint64_t)cur.n * (9 * T / 20) + (uint64_t)cur.hold * T;
            auto_next = now + auto_span + 6 * T / 5;      /* then a short pause to see what happens */
            if (auto_pre) wm_pre_until = auto_next;       /* the idle clock waits for the replay to finish */
            auto_at = now;
            sig0_taken = 0;
            if (auto_press_at <= now) TAKE_SIG0();        /* the press starts right now */
            snprintf(wm_last_tried, sizeof wm_last_tried, "%s", tried);
            auto_disc0 = disc_new_bytes;
            auto_disc_rate = (disc_new_bytes - disc_hist[3]) / 4;   /* bytes a second before the press */
            wm_auto_presses++;
        }
        auto_wait:
        if (wm_ir_on) { wm_ptr_vis = 1; wm_ptr_x = auto_px; wm_ptr_y = auto_py; }
        if (now >= auto_press_at) {
            uint64_t into = now - auto_press_at;
            int k = (int)(into / (9 * T / 20));
            int held = cur.hold ? into < (uint64_t)cur.hold * T : (k < cur.n && into % (9 * T / 20) < T / 5);
            if (cur.hold) k = 0;
            if (held) {
                b |= cur.b[k];
                auto_sx = cur.sx; auto_sy = cur.sy;
                if (k == cur.n - 1) auto_cz = cur.cz;
                static int swung_k = -1; static uint64_t swung_at;
                if (cur.sw && (swung_k != k || swung_at != auto_press_at)) { wm_swing(cur.sw, k & 1 ? -1 : 1); swung_k = k; swung_at = auto_press_at; }
            }
        }
    }
    nc_cz |= auto_cz;
    wm_pose_now = (cur.pose && auto_at && now < auto_next) ? cur.pose - 1 : wm_pose_rest;
    if (auto_sx || auto_sy) { nc_x = (uint8_t)(0x80 + auto_sx); nc_y = (uint8_t)(0x80 + auto_sy); }
    wm_buttons = b;
    if (!wm_reporting || !wm_open(1) || bt_acl_n > 32) return;
    static uint32_t sent_nc;
    uint32_t nc = (uint32_t)nc_x << 16 | (uint32_t)nc_y << 8 | nc_cz;
    if (b != wm_sent_buttons || nc != sent_nc || wm_swing_kind || host_us() < shake_until || (wm_cont && now >= wm_next_report)) {
        wm_sent_buttons = b;
        sent_nc = nc;
        wm_next_report = now + 60750000u / 100u;
        wm_send_input();
        bt_pump();
        ipc_update();
    }
}

/* ------------------------------------------------------------ save files
   The Wii keeps saves in its own flash memory (NAND), reached through
   /dev/fs and file opens. Here that is a real folder next to the game:
   DATA/LightsaberDuelsPC_saves. */
static char nand_root[1100];
static FILE *nand_fp[32];
__declspec(dllimport) int __stdcall MoveFileExA(const char *from, const char *to, unsigned long how);

/* The Wii's settings file. Its BT.DINF entry lists the Wii Remotes paired with
   this Wii; the game only accepts remotes listed there. */
static void nand_mkdirs(const char *pc);
static int ram_ok(uint32_t a, uint32_t n);
static int sysconf_patched;                               /* 1 = remote added to the game's file, 2 = new file */
/* Items: one byte (type << 5 | name length - 1), the name, then for arrays a length,
   then the data. Arrays store (size - 1) and their data ends with one extra 0 byte,
   which is how the game's own library writes them (BT.DINF: length 0x460, 0x461 bytes). */
static void sysconf_add(uint8_t *f, int *pos, uint16_t *offs, int *count, int type, const char *name,
                        const uint8_t *data, int len)
{
    int nl = (int)strlen(name), size = type == 1 || type == 2 ? len + 1 : len;
    offs[(*count)++] = (uint16_t)*pos;
    f[(*pos)++] = (uint8_t)((type << 5) | (nl - 1));
    memcpy(f + *pos, name, (size_t)nl);
    *pos += nl;
    if (type == 1) { f[(*pos)++] = (uint8_t)((size - 1) >> 8); f[(*pos)++] = (uint8_t)(size - 1); }
    else if (type == 2) f[(*pos)++] = (uint8_t)(size - 1);
    memcpy(f + *pos, data, (size_t)len);
    *pos += size;                                         /* the extra 0 byte is already 0 */
}

/* Where an item's data starts in the file (0 if missing); its stored length goes to *stored. */
static uint32_t sysconf_find(const uint8_t *f, const char *name, int *type, uint32_t *stored)
{
    if (memcmp(f, "SCv0", 4)) return 0;
    int n = f[4] << 8 | f[5], nl = (int)strlen(name);
    for (int i = 0; i < n && 6 + 2 * i + 1 < 0x4000; i++) {
        uint32_t o = (uint32_t)(f[6 + 2 * i] << 8 | f[7 + 2 * i]);
        if (o + 3 + (uint32_t)nl >= 0x4000) continue;
        if ((f[o] & 0x1F) + 1 != nl || memcmp(f + o + 1, name, (size_t)nl)) continue;
        *type = f[o] >> 5;
        uint32_t d = o + 1 + (uint32_t)nl;
        if (*type == 1) { *stored = (uint32_t)(f[d] << 8 | f[d + 1]); return d + 2; }
        if (*type == 2) { *stored = f[d]; return d + 1; }
        *stored = 0;
        return d;
    }
    return 0;
}

/* Put our remote into a paired-remotes list (0x460 bytes): number paired, 10 paired slots,
   then the slots of remotes in use. Each slot: address (reversed) + name (0x40). */
static int dinf_add_remote(uint8_t *dinf)
{
    int changed = 0;
    const int nd = WM_DEVS;                               /* both paired: player 2 may join any time */
    for (int r = 0; r < nd; r++)
    for (int e = 0; e < 2; e++) {
        uint8_t want[6];
        for (int i = 0; i < 6; i++) want[i] = wm_bds[r][5 - i];
        uint8_t *d = dinf + 1 + (e ? 10 * 0x46 : 0) + r * 0x46;
        if (memcmp(d, want, 6) || memcmp(d + 6, "Nintendo RVL-CNT-01", 19)) {
            memset(d, 0, 0x46);
            memcpy(d, want, 6);
            memcpy(d + 6, "Nintendo RVL-CNT-01", 19);
            changed = 1;
        }
    }
    if (dinf[0] < nd) { dinf[0] = (uint8_t)nd; changed = 1; }
    return changed;
}

static void sysconf_make(const char *path)
{
    static uint8_t f[0x4000];
    FILE *old = fopen(path, "rb");
    if (old) {
        size_t n = fread(f, 1, sizeof f, old);
        fclose(old);
        int type; uint32_t stored, at = n == sizeof f ? sysconf_find(f, "BT.DINF", &type, &stored) : 0;
        if (at && type == 1 && stored == 0x460 && at + 0x460 <= sizeof f) {
            if (dinf_add_remote(f + at)) {                /* the game's own file: just add the remote */
                FILE *o = fopen(path, "wb");
                if (o) { fwrite(f, 1, sizeof f, o); fclose(o); }
                sysconf_patched = 1;
            }
            return;
        }
    }
    /* No usable file: write a fresh one with the usual settings. */
    static uint8_t dinf[0x460], cdif[0x204], sadr[0x1007], pc[0x49], nik[21];
    memset(f, 0, sizeof f);
    memset(dinf, 0, sizeof dinf);
    dinf_add_remote(dinf);
    sadr[0] = 0x6C;
    pc[1] = 0x04; pc[2] = 0x14;
    static const char nick[] = "LSD PC";
    for (int i = 0; nick[i]; i++) nik[2 * i + 1] = (uint8_t)nick[i];
    nik[20] = (uint8_t)(sizeof nick - 1);
    static const struct { int type; const char *name; uint8_t v[4]; int len; } items[] = {
        {5, "BT.SENS", {0, 0, 0, 3}, 4}, {3, "BT.BAR", {1}, 1}, {3, "BT.SPKV", {0x58}, 1}, {3, "BT.MOT", {1}, 1},
        {3, "IPL.LNG", {1}, 1}, {5, "IPL.CB", {0x0F, 0x11, 0x14, 0xA6}, 4}, {3, "IPL.AR", {1}, 1},
        {3, "IPL.SSV", {1}, 1}, {7, "IPL.CD", {1}, 1}, {7, "IPL.CD2", {1}, 1}, {7, "IPL.EULA", {1}, 1},
        {3, "IPL.UPT", {2}, 1}, {3, "IPL.PGS", {0}, 1}, {3, "IPL.E60", {1}, 1}, {3, "IPL.DH", {0}, 1},
        {5, "IPL.INC", {0, 0, 0, 8}, 4}, {5, "IPL.FRC", {0, 0, 0, 0x28}, 4}, {2, "IPL.IDL", {0}, 1},
        {5, "NET.WCFG", {0, 0, 0, 1}, 4}, {5, "NET.CTPC", {0}, 4}, {3, "WWW.RST", {0}, 1},
        {7, "MPLS.MOVIE", {1}, 1},
    };
    int nitems = 5 + (int)(sizeof items / sizeof items[0]), count = 0;
    uint16_t offs[40];
    int pos = 6 + 2 * (nitems + 1);
    sysconf_add(f, &pos, offs, &count, 1, "BT.DINF", dinf, (int)sizeof dinf);
    sysconf_add(f, &pos, offs, &count, 1, "BT.CDIF", cdif, (int)sizeof cdif);
    sysconf_add(f, &pos, offs, &count, 2, "IPL.NIK", nik, (int)sizeof nik);
    sysconf_add(f, &pos, offs, &count, 1, "IPL.SADR", sadr, (int)sizeof sadr);
    sysconf_add(f, &pos, offs, &count, 2, "IPL.PC", pc, (int)sizeof pc);
    for (size_t i = 0; i < sizeof items / sizeof items[0]; i++)
        sysconf_add(f, &pos, offs, &count, items[i].type, items[i].name, items[i].v, items[i].len);
    offs[count] = (uint16_t)pos;                          /* where the free space starts */
    memcpy(f, "SCv0", 4);
    f[4] = (uint8_t)(count >> 8); f[5] = (uint8_t)count;
    for (int i = 0; i <= count; i++) { f[6 + 2 * i] = (uint8_t)(offs[i] >> 8); f[7 + 2 * i] = (uint8_t)offs[i]; }
    memcpy(f + 0x3FFC, "SCed", 4);
    FILE *o = fopen(path, "wb");
    if (o) { fwrite(f, 1, sizeof f, o); fclose(o); }
    sysconf_patched = 2;
}

/* ---- Everything unlocked, for play tests.
   The game keeps what the player has earned in its saves (Data0-Data2, 1120 bytes): length, version and a CRC-32 of
   the whole file (its own field counted as 0), the options, and from 0x28C a table of 130 pairs of bytes: "have it"
   and a second one that is left alone. Before the game opens a save, every "have it" is switched on. The untouched
   save goes to LightsaberDuelsPC_saves/before_unlock first. "off" in native_unlock.txt brings that one back. */
#define SAVE_N 1120
#define SAVE_TAB 0x28C
#define SAVE_PAIRS 130
static int unlock_on = -1;                                /* -1: native_unlock.txt not read yet */
static char unlock_log[3][120];
static uint32_t save_crc(const uint8_t *d)
{
    uint32_t c = 0xFFFFFFFFu;
    for (int i = 0; i < SAVE_N; i++) {
        c ^= i >= 8 && i < 12 ? 0 : d[i];
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (c & 1 ? 0xEDB88320u : 0);
    }
    return ~c;
}
static uint32_t save_w(const uint8_t *d, int at) { return (uint32_t)d[at] << 24 | (uint32_t)d[at + 1] << 16 | (uint32_t)d[at + 2] << 8 | d[at + 3]; }
static int save_good(const uint8_t *d)                    /* exactly the kind of save described above? */
{
    if (save_w(d, 0) != 0x448 || save_w(d, 4) != 12 || save_w(d, 8) != save_crc(d)) return 0;
    if (save_w(d, 0x10) != 0x54520000u || save_w(d, SAVE_TAB - 12) != 0x464F0005u) return 0;
    for (int i = 0; i < 2 * SAVE_PAIRS; i++) if (d[SAVE_TAB + i] > 1) return 0;   /* only switches in the table */
    return 1;
}
static int save_read(const char *path, uint8_t *d)
{
    FILE *f = fopen(path, "rb");
    if (!f) return 0;
    uint8_t more;
    int ok = fread(d, 1, SAVE_N, f) == SAVE_N && fread(&more, 1, 1, f) == 0;
    fclose(f);
    return ok;
}
static int save_write(const char *path, const uint8_t *d) /* a new file first: a save is never left half written */
{
    char tmp[1300];
    snprintf(tmp, sizeof tmp, "%s/before_unlock/new.tmp", nand_root);
    FILE *f = fopen(tmp, "wb");
    if (!f) return 0;
    int ok = fwrite(d, 1, SAVE_N, f) == SAVE_N;
    ok &= fclose(f) == 0;
    if (ok) ok = MoveFileExA(tmp, path, 1);               /* 1: in place of the old one */
    if (!ok) remove(tmp);
    return ok;
}
static void unlock_read_switch(void)
{
    char path[1200], word[16] = "";
    snprintf(path, sizeof path, "%s/../native_unlock.txt", nand_root);
    FILE *f = fopen(path, "r");
    if (f) { if (fscanf(f, "%15s", word) != 1) word[0] = 0; fclose(f); }
    else if ((f = fopen(path, "w"))) {
        fputs("on\n\nThe first word switches it: on = everything is unlocked for testing, off = your save from before comes back.\n", f);
        fclose(f);
    }
    unlock_on = !(word[0] == 'o' && word[1] == 'f') && !(word[0] == 'O' && (word[1] == 'f' || word[1] == 'F'));
}
static void unlock_save(const char *wii, const char *pc)  /* before the game opens this file */
{
    const char *nm = strrchr(wii, '/');
    if (strncmp(wii, "/title/00010000/", 16) || !nm || strncmp(nm, "/Data", 5) || nm[5] < '0' || nm[5] > '2' || nm[6]) return;
    for (int i = 0; i < 32; i++) if (nand_fp[i] && !strcmp(ios_dev[i], wii)) return;   /* the game is busy with it */
    if (unlock_on < 0) unlock_read_switch();
    static uint8_t d[SAVE_N], b[SAVE_N];
    char keep[1300];
    char *note = unlock_log[nm[5] - '0'];
    snprintf(keep, sizeof keep, "%s/before_unlock/Data%c", nand_root, nm[5]);
    if (!save_read(pc, d)) return;
    if (!save_good(d)) { snprintf(note, 120, "Data%c: not the kind of save I know, left alone", nm[5]); return; }
    if (!unlock_on) {
        if (save_read(keep, b) && save_good(b) && save_write(pc, b)) {
            remove(keep);
            snprintf(note, 120, "Data%c: your save from before is back", nm[5]);
        }
        return;
    }
    int had = 0;
    for (int i = 0; i < SAVE_PAIRS; i++) had += d[SAVE_TAB + 2 * i];
    if (had == SAVE_PAIRS) { if (!note[0]) snprintf(note, 120, "Data%c: all %d switches are on", nm[5], had); return; }
    char dir[1200];
    snprintf(dir, sizeof dir, "%s/before_unlock", nand_root);
    _mkdir(dir);
    if (!save_read(keep, b) && !save_write(keep, d)) return;   /* no copy, no change */
    for (int i = 0; i < SAVE_PAIRS; i++) d[SAVE_TAB + 2 * i] = 1;
    uint32_t c = save_crc(d);
    for (int i = 0; i < 4; i++) d[8 + i] = (uint8_t)(c >> (24 - 8 * i));
    if (save_write(pc, d)) snprintf(note, 120, "Data%c: %d of %d switches were on, now all", nm[5], had, SAVE_PAIRS);
}

static void nand_init(const char *dir)
{
    snprintf(nand_root, sizeof nand_root, "%s/LightsaberDuelsPC_saves", dir);
    _mkdir(nand_root);
    char p[1200];
    snprintf(p, sizeof p, "%s/shared2/sys/SYSCONF", nand_root);
    nand_mkdirs(p);
    sysconf_make(p);
}

/* Wii path at guest address g -> path on the PC; 0 if the path is unsafe. */
static int nand_path(uint32_t g, char *wii, char *pc, size_t n)
{
    int i = 0;
    for (; i < 63; i++) { wii[i] = (char)MEM_READ8((g | 0x80000000u) + (uint32_t)i); if (!wii[i]) break; }
    wii[i] = 0;
    if (wii[0] != '/' || strstr(wii, "..") || strchr(wii, ':') || strchr(wii, '\\')) return 0;
    snprintf(pc, n, "%s%s", nand_root, wii);
    return 1;
}

static int nand_isdir(const char *pc) { struct _stat st; return !_stat(pc, &st) && (st.st_mode & _S_IFDIR); }
static int nand_exists(const char *pc) { struct _stat st; return !_stat(pc, &st); }

static void nand_mkdirs(const char *pc)                  /* make every folder above a path */
{
    char t[1200];
    snprintf(t, sizeof t, "%s", pc);
    for (char *q = t + strlen(nand_root) + 1; *q; q++)
        if (*q == '/') { *q = 0; _mkdir(t); *q = '/'; }
}

static void nand_remove(const char *pc)
{
    if (!nand_isdir(pc)) { remove(pc); return; }
    char pat[1200], sub[1200];
    snprintf(pat, sizeof pat, "%s/*", pc);
    struct _finddata_t fd;
    intptr_t h = _findfirst(pat, &fd);
    if (h != -1) {
        do {
            if (!strcmp(fd.name, ".") || !strcmp(fd.name, "..")) continue;
            snprintf(sub, sizeof sub, "%s/%s", pc, fd.name);
            nand_remove(sub);
        } while (!_findnext(h, &fd));
        _findclose(h);
    }
    _rmdir(pc);
}

static void nand_usage(const char *pc, uint32_t *clusters, uint32_t *inodes)
{
    char pat[1200], sub[1200];
    snprintf(pat, sizeof pat, "%s/*", pc);
    struct _finddata_t fd;
    intptr_t h = _findfirst(pat, &fd);
    if (h == -1) return;
    do {
        if (!strcmp(fd.name, ".") || !strcmp(fd.name, "..")) continue;
        ++*inodes;
        snprintf(sub, sizeof sub, "%s/%s", pc, fd.name);
        if (fd.attrib & _A_SUBDIR) nand_usage(sub, clusters, inodes);
        else *clusters += (uint32_t)((fd.size + 0x3FFF) / 0x4000);
    } while (!_findnext(h, &fd));
    _findclose(h);
}

#define FS_NOT_FOUND (-106)
#define FS_EXISTS (-105)
#define FS_BAD (-101)

static int32_t fs_ioctl(uint32_t n, uint32_t in, uint32_t out_)
{
    char wii[64], pc[1200];
    in |= 0x80000000u; out_ |= 0x80000000u;
    switch (n) {
    case 2: {                                             /* space on the NAND */
        static const uint32_t st[7] = {0x4000, 0x5DEC, 0x1DD4, 0x10, 0x2F0, 0x146B, 0x394};
        for (int i = 0; i < 7; i++) MEM_WRITE32(out_ + 4u * (uint32_t)i, st[i]);
        ios_note("save files: space check -> plenty free");
        return 0;
    }
    case 3: case 9: {                                     /* make a folder / an empty file */
        if (!nand_path(in + 6, wii, pc, sizeof pc)) return FS_BAD;
        int32_t r = 0;
        if (nand_exists(pc)) r = FS_EXISTS;
        else {
            nand_mkdirs(pc);
            if (n == 3) _mkdir(pc);
            else { FILE *f = fopen(pc, "wb"); if (f) fclose(f); else r = FS_NOT_FOUND; }
        }
        ios_note("save files: make %s %s -> %s", n == 3 ? "folder" : "file", wii, r == 0 ? "OK" : r == FS_EXISTS ? "already there" : "failed");
        return r;
    }
    case 5:                                               /* set owner/permissions: nothing to keep */
        if (!nand_path(in + 6, wii, pc, sizeof pc)) return FS_BAD;
        return nand_exists(pc) ? 0 : FS_NOT_FOUND;
    case 6: {                                             /* owner/permissions of a path */
        if (!nand_path(in, wii, pc, sizeof pc)) return FS_BAD;
        if (!nand_exists(pc)) { ios_note("save files: check %s -> not there", wii); return FS_NOT_FOUND; }
        MEM_WRITE32(out_, 0x1000u);
        MEM_WRITE16(out_ + 4, 0x3031u);
        for (uint32_t i = 0; i < 64; i++) MEM_WRITE8(out_ + 6 + i, (uint8_t)wii[i < 63 ? i : 63]);
        MEM_WRITE8(out_ + 0x46, 3); MEM_WRITE8(out_ + 0x47, 3); MEM_WRITE8(out_ + 0x48, 1); MEM_WRITE8(out_ + 0x49, 0);
        ios_note("save files: check %s -> there", wii);
        return 0;
    }
    case 7: {                                             /* delete */
        if (!nand_path(in, wii, pc, sizeof pc)) return FS_BAD;
        if (!nand_exists(pc)) { ios_note("save files: delete %s -> wasn't there", wii); return FS_NOT_FOUND; }
        nand_remove(pc);
        ios_note("save files: delete %s -> OK", wii);
        return 0;
    }
    case 8: {                                             /* rename */
        char wii2[64], pc2[1200];
        if (!nand_path(in, wii, pc, sizeof pc) || !nand_path(in + 0x40, wii2, pc2, sizeof pc2)) return FS_BAD;
        if (!nand_exists(pc)) return FS_NOT_FOUND;
        if (nand_exists(pc2)) nand_remove(pc2);
        nand_mkdirs(pc2);
        int r = rename(pc, pc2);
        ios_note("save files: rename %s -> %s", wii, r ? "failed" : "OK");
        return r ? FS_BAD : 0;
    }
    }
    ios_note("save files: ioctl %X -> 0", n);
    return 0;
}

static int32_t fs_ioctlv(uint32_t n, uint32_t nin, uint32_t nio, uint32_t vec)
{
    char wii[64], pc[1200];
    if (nin < 1 || nin + nio > 8) return FS_BAD;
    uint32_t path = MEM_READ32(vec);
#define VEC(i) (MEM_READ32(vec + 8u * (i)) | 0x80000000u)
    if (!nand_path(path, wii, pc, sizeof pc)) return FS_BAD;
    if (n == 4) {                                         /* list a folder */
        if (!nand_isdir(pc)) {
            if (nand_exists(pc)) {                        /* a file: the real Wii says "invalid" (-101), which the */
                ios_note("save files: list %s -> it's a file", wii);   /* game's library reads as "this is a file" */
                return FS_BAD;
            }
            ios_note("save files: list %s -> no such folder", wii);
            return FS_NOT_FOUND;
        }
        uint32_t max = nin >= 2 ? MEM_READ32(VEC(1)) : 0xFFFFFFFFu, count = 0;
        uint32_t names = nio >= 2 ? VEC(nin) : 0, countp = VEC(nin + (nio >= 2 ? 1 : 0));
        char pat[1200];
        snprintf(pat, sizeof pat, "%s/*", pc);
        struct _finddata_t fd;
        intptr_t h = _findfirst(pat, &fd);
        if (h != -1) {
            do {
                if (!strcmp(fd.name, ".") || !strcmp(fd.name, "..") || count >= max) continue;
                if (names) {
                    size_t k = strlen(fd.name);
                    if (k > 12) k = 12;
                    for (size_t i = 0; i < k; i++) MEM_WRITE8(names++, (uint8_t)fd.name[i]);
                    MEM_WRITE8(names++, 0);
                }
                count++;
            } while (!_findnext(h, &fd));
            _findclose(h);
        }
        MEM_WRITE32(countp, count);
        ios_note("save files: list %s -> %u", wii, count);
        return 0;
    }
    if (n == 0xC) {                                       /* space used under a folder */
        uint32_t clusters = 0, inodes = 0;
        if (!nand_isdir(pc)) return FS_NOT_FOUND;
        nand_usage(pc, &clusters, &inodes);
        if (nio >= 1) MEM_WRITE32(VEC(nin), clusters);
        if (nio >= 2) MEM_WRITE32(VEC(nin + 1), inodes);
        ios_note("save files: space used in %s", wii);
        return 0;
    }
#undef VEC
    ios_note("save files: ioctlv %X -> 0", n);
    return 0;
}

static void ios_execute(uint32_t phys)
{
    uint32_t a = phys | 0x80000000u;
    uint32_t cmd = MEM_READ32(a), fd = MEM_READ32(a + 8), arg[5];
    for (int i = 0; i < 5; i++) arg[i] = MEM_READ32(a + 12 + 4 * i);
    const char *dev = (fd < 32 && ios_dev[fd][0]) ? ios_dev[fd] : "(not open)";
    int32_t res = 0;
    int reply = 1;
    switch (cmd) {
    case 1: {                                             /* open */
        char path[64];
        int n = 0;
        for (; n < 63; n++) { path[n] = (char)MEM_READ8((arg[0] | 0x80000000u) + n); if (!path[n]) break; }
        path[n] = 0;
        if (!strncmp(path, "/dev/", 5)) {
            int f = 0;
            while (f < 32 && ios_dev[f][0]) f++;
            if (f == 32) { res = -22; break; }
            snprintf(ios_dev[f], 64, "%s", path);
            res = f;
            ios_note("open %s", path);
        } else {
            char wii[64], pc[1200];
            FILE *fp = NULL;
            if (nand_path(arg[0], wii, pc, sizeof pc) && !nand_isdir(pc)) {
                unlock_save(wii, pc);
                fp = fopen(pc, (arg[1] & 2) ? "r+b" : "rb");
            }
            int f = 0;
            while (f < 32 && ios_dev[f][0]) f++;
            if (!fp || f == 32) {
                if (fp) fclose(fp);
                res = fp ? -22 : FS_NOT_FOUND;
                ios_note("open file %s -> not found", path);
                break;
            }
            snprintf(ios_dev[f], 64, "%s", path);
            nand_fp[f] = fp;
            res = f;
            ios_note("open file %s -> OK", path);
        }
        break;
    }
    case 2:
        ios_note("close %s", dev);
        if (fd < 32) { if (nand_fp[fd]) { fclose(nand_fp[fd]); nand_fp[fd] = NULL; } ios_dev[fd][0] = 0; }
        break;
    case 3:                                               /* read */
        if (fd < 32 && nand_fp[fd]) {
            uint32_t b = arg[0] | 0x80000000u, n = arg[1], got = 0;
            int c;
            while (got < n && (c = fgetc(nand_fp[fd])) != EOF) MEM_WRITE8(b + got++, (uint8_t)c);
            res = (int32_t)got;
            ios_note("read from file %s", dev);
            break;
        }
        ios_note("read from %s", dev); res = 0; break;
    case 4:                                               /* write */
        if (fd < 32 && nand_fp[fd]) {
            uint32_t b = arg[0] | 0x80000000u, n = arg[1], put = 0;
            while (put < n && fputc(MEM_READ8(b + put), nand_fp[fd]) != EOF) put++;
            fflush(nand_fp[fd]);
            res = (int32_t)put;
            ios_note("write to file %s", dev);
            break;
        }
        ios_note("write to %s", dev); res = (int32_t)arg[1]; break;
    case 5:                                               /* seek */
        if (fd < 32 && nand_fp[fd]) {
            res = fseek(nand_fp[fd], (long)(int32_t)arg[0], arg[1] == 1 ? SEEK_CUR : arg[1] == 2 ? SEEK_END : SEEK_SET)
                ? FS_BAD : (int32_t)ftell(nand_fp[fd]);
            break;
        }
        ios_note("seek in %s", dev); break;
    case 6:                                               /* ioctl */
        if (!strcmp(dev, "/dev/stm/eventhook")) {
            reply = 0;                                    /* answers only when Power/Reset is pressed */
            ios_note("ioctl %X on %s -> waits for the Power/Reset button", arg[0], dev);
            break;
        }
        if (!strcmp(dev, "/dev/di")) { res = di_ioctl(arg[0], arg[1], arg[3], arg[4]); break; }
        if (!strcmp(dev, "/dev/fs")) { res = fs_ioctl(arg[0], arg[1], arg[3]); break; }
        if (fd < 32 && nand_fp[fd] && arg[0] == 0xB) {    /* file size and position */
            long here = ftell(nand_fp[fd]);
            fseek(nand_fp[fd], 0, SEEK_END);
            MEM_WRITE32(arg[3] | 0x80000000u, (uint32_t)ftell(nand_fp[fd]));
            MEM_WRITE32((arg[3] | 0x80000000u) + 4, (uint32_t)here);
            fseek(nand_fp[fd], here, SEEK_SET);
            res = 0;
            break;
        }
        res = 0;
        ios_note("ioctl %X on %s -> %d", arg[0], dev, res);
        break;
    case 7:
        if (!strcmp(dev, "/dev/usb/oh1/57e/305")) {
            reply = bt_ioctlv(phys, arg[0], arg[1], arg[2], arg[3] | 0x80000000u, &res);
            if (arg[0] != 0 && !reply) ios_note("Bluetooth: %s read waits for data", arg[0] == 2 ? "event" : "controller");
            break;
        }
        if (!strcmp(dev, "/dev/fs")) { res = fs_ioctlv(arg[0], arg[1], arg[2], arg[3] | 0x80000000u); break; }
        res = !strcmp(dev, "/dev/di") ? 1 : 0;            /* e.g. "open the game's partition" */
        if (!strcmp(dev, "/dev/es")) es_ioctlv(arg[0], arg[1], arg[2], arg[3] | 0x80000000u);
        ios_note("ioctlv %X on %s -> %d", arg[0], dev, res);
        break;
    default: res = -4; ios_note("unknown request %u", cmd);
    }
    if (reply) ios_reply(phys, cmd, res);
    bt_pump();                                            /* answers for Bluetooth reads come after */
}

static void ipc_update(void)
{
    if (!ipc_y1 && !ipc_y2 && !(ipc_flags & IPC_IRQ)) {
        if (ipc_req_n) {                                  /* take the next request: acknowledge, then do it */
            uint32_t p = ipc_req[0];
            memmove(ipc_req, ipc_req + 1, --ipc_req_n * sizeof ipc_req[0]);
            ipc_x1 = 0;
            ipc_y2 = 1;
            ios_execute(p);
        } else if (ipc_rep_n && tb_now() >= ipc_rep_at[0]) {   /* hand over the next answer, once it's ready */
            ipc_armmsg = ipc_rep[0];
            --ipc_rep_n;
            memmove(ipc_rep, ipc_rep + 1, ipc_rep_n * sizeof ipc_rep[0]);
            memmove(ipc_rep_at, ipc_rep_at + 1, ipc_rep_n * sizeof ipc_rep_at[0]);
            ipc_y1 = 1;
            ipc_answers++;
        }
    }
    if ((ipc_y1 && ipc_iy1) || (ipc_y2 && ipc_iy2)) ipc_flags |= IPC_IRQ;
    irq_update();
}

static void wm_quiet_state(void)
{
    static uint64_t seen; static int n;
    uint64_t now = tb_now();
    if (seen == wm_last_out_at || n >= 4 || now - wm_last_out_at < 8ull * 60750000u) return;
    seen = wm_last_out_at; n++;
    ios_note("silence %d: reads waiting %u event %u data; not read yet %u events %u data", n, bt_wait_n, bt_bulk_n, bt_ev_n, bt_acl_n);
    ios_note("silence %d: IOS %u asked, %u answers waiting, flags %d%d%d%d%d", n, ipc_req_n, ipc_rep_n,
             ipc_iy2, ipc_iy1, ipc_y1, ipc_y2, ipc_x1);
    ios_note("silence %d: timer %s, set to %.3f s, %.3f s left", n, dec_pending ? "due but not taken" : dec_armed ? "set" : "off",
             (double)dec_set_v / 60750000.0, dec_armed && dec_deadline > now ? (double)(dec_deadline - now) / 60750000.0 : 0.0);
}
static int is_ipc(uint32_t a) { return (a & 0xFF7FFFC0u) == 0xCD000000u; }
static int is_pi_irq(uint32_t a) { return (a & 0xFFFFFFF8u) == 0xCC003000u; }

static uint32_t ipc_read(uint32_t a)
{
    switch (a & 0x3F) {
    case 0x00: return ipc_ppcmsg;
    case 0x04: if (ipc_rep_n && !ipc_y1 && tb_now() >= ipc_rep_at[0]) ipc_update();
               return (uint32_t)(ipc_iy2 << 5 | ipc_iy1 << 4 | ipc_y1 << 2 | ipc_y2 << 1 | ipc_x1);
    case 0x08: return ipc_armmsg;
    case 0x30: return ipc_flags;
    case 0x34: return ipc_mask;
    }
    return 0;
}

static void ipc_write(uint32_t a, uint32_t v)
{
    switch (a & 0x3F) {
    case 0x00: ipc_ppcmsg = v; break;
    case 0x04:
        if (v & 4) ipc_y1 = 0;                            /* write 1 to clear */
        if (v & 2) ipc_y2 = 0;
        ipc_iy1 = (v >> 4) & 1;
        ipc_iy2 = (v >> 5) & 1;
        if (v & 1) { ipc_x1 = 1; if (ipc_req_n < 64) ipc_req[ipc_req_n++] = ipc_ppcmsg; }
        break;
    case 0x30: ipc_flags &= ~v; break;                    /* write 1 to clear */
    case 0x34: ipc_mask = v; break;
    }
    ipc_update();
}

uint32_t rt_hw_read(uint32_t addr, int bits)
{
    HwReg *r = hw_reg(addr);
    r->reads++;
    if (++r->spin >= 20000000ull && chip_on && (is_pe(addr) || is_cp(addr))) {
        /* the game waits for the graphics chip, which really takes its time now: stuck only if the chip
           has read nothing and finished no picture for 15 s */
        static unsigned long long blocks; static uint64_t since;
        unsigned long long b = __atomic_load_n(&cp_blocks, __ATOMIC_RELAXED);
        uint64_t now = tb_now();
        if (b != blocks || !since) { blocks = b; since = now; }
        r->spin = now - since > 15ull * 60750000u ? 20000000ull : 19900000ull;
        if (r->spin == 20000000ull) since = now;
    }
    if (r->spin == 20000000ull)
        rt_stop("the game is waiting forever on hardware register %08X (%s).\n"
                "It expects that hardware to answer, so it has to be built next.", addr, hw_block(addr));
    if (is_exi(addr)) return exi_read(addr);
    if (is_dsp(addr)) return dsp_read(addr, bits);
    if (is_ipc(addr)) return ipc_read(addr);
    if (is_vi_di(addr)) return vi_read(addr, bits);
    if (is_ai(addr)) return ai_read(addr);
    if (is_pe(addr) && (addr & 0xFE) == 0x0A) return pe_ctrl;
    if (is_pe(addr) && (addr & 0xFE) == 0x0E) return pe_token;
    if (is_cp(addr)) return cp_read(addr, bits);
    if (addr == 0xCC00300Cu) return pi_fifo_base;
    if (addr == 0xCC003010u) return pi_fifo_end;
    if (addr == 0xCC003014u) return pi_fifo_wptr;
    if ((addr & 0xFFFFFFFCu) == 0xCC003000u) return pi_cause() | 0x10000u;   /* causes; bit 16 = Reset not pressed */
    return r->value;
}

void rt_hw_write(uint32_t addr, uint32_t value, int bits)
{
    if (is_fifo(addr)) { gx_push(value, bits); return; }
    HwReg *r = hw_reg(addr);
    r->writes++;
    r->spin = 0;
    if (is_exi(addr)) { exi_write(addr, value); r->value = value; return; }
    if (is_dsp(addr)) { dsp_write(addr, value, bits); r->value = value; return; }
    if (is_ipc(addr)) { ipc_write(addr, value); r->value = value; return; }
    if (is_vi_di(addr)) { vi_write(addr, value, bits); irq_update(); r->value = value; return; }
    if (is_ai(addr)) { ai_write(addr, value); r->value = value; return; }
    if (is_pe(addr) && (addr & 0xFE) == 0x0A) {               /* enables, and write 1 to clear the two flags */
        __atomic_fetch_and(&pe_ctrl, (uint16_t)(0xC & ~(value & 0xC)), __ATOMIC_SEQ_CST);
        __atomic_fetch_or(&pe_ctrl, (uint16_t)(value & 3), __ATOMIC_SEQ_CST);
        irq_update();
        r->value = value;
        return;
    }
    if ((addr & 0xFFFFFFFCu) == 0xCC003004u) { pi_mask = value; irq_update(); }
    if (is_cp(addr)) cp_write(addr, value, bits);
    if (addr == 0xCC00300Cu) pi_fifo_base = value & 0x1FFFFFE0u;
    if (addr == 0xCC003010u) pi_fifo_end = value & 0x1FFFFFE0u;
    if (addr == 0xCC003014u) { pi_fifo_wptr = value & 0x1FFFFFE0u; wgp_n = 0; }
    r->value = value;
}

/* --------------------------------------------- CPU registers the OS uses */

uint32_t g_spr[1024];
static uint8_t spr_seen[1024];

static const char *spr_name(int n)
{
    switch (n) {
    case 22: return "DEC (timer)"; case 26: return "SRR0"; case 27: return "SRR1";
    case 272: case 273: case 274: case 275: return "SPRG (OS scratch)";
    case 287: return "PVR (CPU model)"; case 920: return "HID2 (paired-singles, DMA)";
    case 921: return "WPAR (graphics write pipe address)"; case 922: return "DMA_U"; case 923: return "DMA_L";
    case 1008: return "HID0 (caches)"; case 1009: return "HID1"; case 1017: return "L2CR (L2 cache)";
    }
    if (n >= 528 && n <= 543) return "BAT (memory mapping)";
    if (n >= 560 && n <= 575) return "BAT (memory mapping)";
    if (n >= 912 && n <= 919) return "GQR (paired-single scaling)";
    return "special register";
}

static void note_spr(int n, const char *how)
{
    if (!spr_seen[n]) { spr_seen[n] = 1; out("  cpu: %s SPR %d  (%s)\n", how, n, spr_name(n)); }
}

/* The locked cache: 16 KB of fast scratch memory at E0000000, filled and
   emptied by DMA through the DMA_U / DMA_L registers. */
static uint8_t locked_cache[0x4000];

static void locked_cache_dma(void)
{
    uint32_t u = g_spr[922], l = g_spr[923];
    uint32_t blocks = ((u & 0x1Fu) << 2) | ((l >> 2) & 3u);
    if (!blocks) blocks = 128;
    uint32_t memaddr = u & ~31u, lcaddr = l & ~31u, len = blocks * 32;
    for (uint32_t i = 0; i < len; i++) {
        if (l & 0x10) MEM_WRITE8(lcaddr + i, MEM_READ8(memaddr + i));   /* memory -> locked cache */
        else MEM_WRITE8(memaddr + i, MEM_READ8(lcaddr + i));            /* locked cache -> memory */
    }
    g_spr[923] &= ~2u;   /* transfer done */
}

/* psq_l / psq_st: load or store two values, converting from bytes, shorts or
   floats and scaling by a power of two, as set in the GQR registers. */
static double psq_read(uint32_t ea, int type, double mul)
{
    switch (type) {
    case 4: return MEM_READ8(ea) * mul;
    case 5: return MEM_READ16(ea) * mul;
    case 6: return (int8_t)MEM_READ8(ea) * mul;
    case 7: return (int16_t)MEM_READ16(ea) * mul;
    default: return mem_read_f32(ea);
    }
}

static int32_t clamp_to(double v, double lo, double hi) { return (int32_t)(v < lo ? lo : v > hi ? hi : v); }

static void psq_write(uint32_t ea, int type, double v, double mul)
{
    switch (type) {
    case 4: MEM_WRITE8(ea, (uint32_t)clamp_to(v * mul, 0, 255)); break;
    case 5: MEM_WRITE16(ea, (uint32_t)clamp_to(v * mul, 0, 65535)); break;
    case 6: MEM_WRITE8(ea, (uint32_t)clamp_to(v * mul, -128, 127)); break;
    case 7: MEM_WRITE16(ea, (uint32_t)clamp_to(v * mul, -32768, 32767)); break;
    default: mem_write_f32(ea, v);
    }
}

static int psq_size(int type) { return type == 4 || type == 6 ? 1 : type == 5 || type == 7 ? 2 : 4; }
static double two_to(int n) { return bits_to_double((uint64_t)(1023 + n) << 52); }   /* 2 to the power n */
static int six_bit_signed(uint32_t v) { v &= 0x3F; return v & 0x20 ? (int)v - 64 : (int)v; }

void rt_psq_load_int(CPUContext *ctx, int fd, uint32_t ea, int w, int i)
{
    uint32_t gqr = g_spr[912 + i];
    int type = (gqr >> 16) & 7;
    double mul = two_to(-six_bit_signed(gqr >> 24));
    double v0 = psq_read(ea, type, mul);
    double v1 = w ? 1.0 : psq_read(ea + psq_size(type), type, mul);
    ctx->f[fd] = v0;
    ctx->ps1[fd] = v1;
}
/* 2 to the power -n for the six bits of the scale: made by the compiler, not worked out at every load */
#define PM1(n) ((n) < 32 ? 1.0f / (float)(1ull << (n)) : (float)(1ull << (64 - (n))))
#define PM4(n) PM1(n), PM1((n) + 1), PM1((n) + 2), PM1((n) + 3)
#define PM16(n) PM4(n), PM4((n) + 4), PM4((n) + 8), PM4((n) + 12)
static const float psq_mul[64] = { PM16(0), PM16(16), PM16(32), PM16(48) };
float rt_psq_get_int(uint32_t ea, int w, int i, float *second)
{
    uint32_t gqr = g_spr[912 + i];
    float mul = psq_mul[gqr >> 24 & 0x3F];                /* whole numbers of 16 bits times a power of two: exact */
    int a, b = 0;
    switch (gqr >> 16 & 7) {
    case 4: a = MEM_READ8(ea); if (!w) b = MEM_READ8(ea + 1); break;
    case 5: a = MEM_READ16(ea); if (!w) b = MEM_READ16(ea + 2); break;
    case 6: a = (int8_t)MEM_READ8(ea); if (!w) b = (int8_t)MEM_READ8(ea + 1); break;
    default:
        if (!w && RT_NEAR(ea + 2)) { uint32_t v = MEM_READ32(ea); a = (int16_t)(v >> 16); b = (int16_t)v; break; }
        a = (int16_t)MEM_READ16(ea); if (!w) b = (int16_t)MEM_READ16(ea + 2);
    }
    *second = w ? 1.0f : (float)b * mul;
    return (float)a * mul;
}
void rt_psq_put_int(uint32_t ea, int w, int i, double a, double b)
{
    uint32_t gqr = g_spr[912 + i];
    int type = gqr & 7;
    double mul = two_to(six_bit_signed(gqr >> 8));
    psq_write(ea, type, a, mul);
    if (!w) psq_write(ea + psq_size(type), type, b, mul);
}

void rt_psq_store_int(CPUContext *ctx, int fs, uint32_t ea, int w, int i)
{
    uint32_t gqr = g_spr[912 + i];
    int type = gqr & 7;
    double mul = two_to(six_bit_signed(gqr >> 8));
    psq_write(ea, type, ctx->f[fs], mul);
    if (!w) psq_write(ea + psq_size(type), type, ctx->ps1[fs], mul);
}

/* ------------------------------------------------- threads and interrupts
   Each game thread runs on its own "fiber" (a PC stack the runtime switches
   between). The OS saves a thread's registers into a 0x2C8-byte state block
   and later loads them to switch threads or return from an interrupt. */

__declspec(dllimport) void *__stdcall ConvertThreadToFiber(void *param);
__declspec(dllimport) void *__stdcall CreateFiberEx(size_t commit, size_t reserve, unsigned long flags,
                                                    void (__stdcall *start)(void *), void *param);
__declspec(dllimport) void __stdcall SwitchToFiber(void *fiber);
__declspec(dllimport) void __stdcall DeleteFiber(void *fiber);

typedef struct { jmp_buf buf; uint32_t ctx_addr, pc; int fiber, used; } SavePoint;
typedef struct { void *h; uint32_t entry; SavePoint *pending; } Fiber;
static SavePoint g_sp[256];
static Fiber g_fib[64];
static int g_fib_n = 1, g_fib_cur;
static uint32_t g_fpu_owner;
static unsigned long long g_switches, g_irqs, g_fib_reused;

/* the OS's state block (OSContext) */
#define OSC_CR 0x80
#define OSC_LR 0x84
#define OSC_CTR 0x88
#define OSC_XER 0x8C
#define OSC_FPR 0x90
#define OSC_SRR0 0x198
#define OSC_SRR1 0x19C
#define OSC_STATE 0x1A2
#define OSC_GQR 0x1A4
#define OSC_PS1 0x1C8

static void fpu_store(CPUContext *c, uint32_t a)
{
    for (int i = 0; i < 32; i++) { mem_write_f64(a + OSC_FPR + 8 * i, c->f[i]); mem_write_f64(a + OSC_PS1 + 8 * i, c->ps1[i]); }
    MEM_WRITE16(a + OSC_STATE, MEM_READ16(a + OSC_STATE) | 1);    /* "floating point saved" */
}

static void ctx_store(CPUContext *c, uint32_t a)
{
    for (int i = 0; i < 32; i++) MEM_WRITE32(a + 4 * i, c->r[i]);
    MEM_WRITE32(a + OSC_CR, CR_PACK(c));
    MEM_WRITE32(a + OSC_LR, c->lr);
    MEM_WRITE32(a + OSC_CTR, c->ctr);
    MEM_WRITE32(a + OSC_XER, c->xer);
    for (int i = 1; i < 8; i++) MEM_WRITE32(a + OSC_GQR + 4 * i, g_spr[912 + i]);
    fpu_store(c, a);
    g_fpu_owner = a;
}

/* The CPU's floating-point registers belong to one thread at a time. */
static void fpu_switch(CPUContext *c, uint32_t to)
{
    if (g_fpu_owner && g_fpu_owner != to) fpu_store(c, g_fpu_owner);
    g_fpu_owner = to;
}

static uint32_t ctx_restore(CPUContext *c, uint32_t a)
{
    uint16_t st = MEM_READ16(a + OSC_STATE);
    for (int i = 0; i < 32; i++) c->r[i] = MEM_READ32(a + 4 * i);
    uint32_t cr = MEM_READ32(a + OSC_CR);
    for (int i = 0; i < 8; i++) c->cr[i] = (uint8_t)((cr >> (28 - 4 * i)) & 0xF);
    c->lr = MEM_READ32(a + OSC_LR);
    c->ctr = MEM_READ32(a + OSC_CTR);
    c->xer = MEM_READ32(a + OSC_XER);
    for (int i = 1; i < 8; i++) g_spr[912 + i] = MEM_READ32(a + OSC_GQR + 4 * i);
    if (st & 1)
        for (int i = 0; i < 32; i++) { c->f[i] = mem_read_f64(a + OSC_FPR + 8 * i); c->ps1[i] = mem_read_f64(a + OSC_PS1 + 8 * i); }
    MEM_WRITE16(a + OSC_STATE, (uint16_t)(st & ~2u));
    c->msr = MEM_READ32(a + OSC_SRR1);
    return MEM_READ32(a + OSC_SRR0);
}

static SavePoint *sp_find(uint32_t a)
{
    for (int i = 0; i < 256; i++) if (g_sp[i].used && g_sp[i].ctx_addr == a) return &g_sp[i];
    return 0;
}

void *rt_savepoint(CPUContext *ctx, uint32_t a, uint32_t pc)
{
    (void)ctx;
    SavePoint *s = sp_find(a);
    for (int i = 0; !s && i < 256; i++) if (!g_sp[i].used) s = &g_sp[i];
    if (!s) rt_stop("the game saved more than 256 thread states at once");
    s->ctx_addr = a; s->pc = pc; s->fiber = g_fib_cur; s->used = 1;
    return s->buf;
}

void rt_save_context(CPUContext *ctx)
{
    uint32_t a = ctx->r[3];
    ctx_store(ctx, a);
    MEM_WRITE32(a + 12, 1);              /* r3 = 1 when this state is loaded again */
    MEM_WRITE32(a + OSC_SRR0, ctx->lr);
    MEM_WRITE32(a + OSC_SRR1, ctx->msr);
    ctx->r[3] = 0;
}

static void resume_here(void)
{
    SavePoint *p = g_fib[g_fib_cur].pending;
    g_fib[g_fib_cur].pending = 0;
    if (!p) rt_stop("a game thread was resumed with nowhere to go");
    longjmp(p->buf, 1);
}

static void switch_to(int n)
{
    if (!g_fib[0].h) g_fib[0].h = ConvertThreadToFiber(0);
    g_switches++;
    g_fib_cur = n;
    SwitchToFiber(g_fib[n].h);
    resume_here();                       /* someone switched back to this thread */
}

static void __stdcall fiber_main(void *param)
{
    Fiber *f = (Fiber *)param;
    CPUContext *ctx = g_ctx;
    call_indirect(ctx, f->entry);        /* the thread's function */
    call_indirect(ctx, ctx->lr);         /* ...then where it returns to: OSExitThread */
    rt_stop("a game thread kept running after it ended");
}

/* A game thread that has ended never runs again: it has no saved state waiting and nobody is
   about to switch to it. Its slot can take a new thread. -1: none is free. */
static int fib_free_slot(void)
{
    for (int k = g_fib_n - 1; k >= 1; k--) {
        if (k == g_fib_cur || !g_fib[k].h || g_fib[k].pending) continue;
        int waiting = 0;
        for (int i = 0; i < 256 && !waiting; i++) waiting = g_sp[i].used && g_sp[i].fiber == k;
        if (!waiting) return k;
    }
    return -1;
}

void rt_load_context(CPUContext *ctx)
{
    uint32_t a = ctx->r[3];
    fpu_switch(ctx, a);
    uint32_t pc = ctx_restore(ctx, a);
    SavePoint *s = sp_find(a);
    if (s && s->pc == pc) {              /* back to where this state was saved */
        s->used = 0;
        if (s->fiber == g_fib_cur) longjmp(s->buf, 1);
        g_fib[s->fiber].pending = s;
        switch_to(s->fiber);
    }
    if (rt_has_function(pc)) {           /* a new thread's first run */
        if (!g_fib[0].h) g_fib[0].h = ConvertThreadToFiber(0);
        int slot = g_fib_n;
        if (slot == 64) {                                 /* all slots used: take one of an ended thread */
            slot = fib_free_slot();
            if (slot < 0) rt_stop("the game has more than 63 threads running at once");
            DeleteFiber(g_fib[slot].h);
            g_fib[slot].h = 0;
            g_fib_reused++;
        }
        Fiber *f = &g_fib[slot];
        f->entry = pc;
        f->pending = 0;
        f->h = CreateFiberEx(1 << 16, 64u << 20, 0, fiber_main, f);
        if (!f->h) rt_stop("couldn't make a stack for a new game thread");
        if (slot == g_fib_n) { out("  threads: thread %d starts at %08X\n", g_fib_n, pc); g_fib_n++; }
        g_switches++;
        g_fib_cur = (int)(f - g_fib);
        SwitchToFiber(f->h);
        resume_here();
    }
    rt_stop("the game loaded a thread state that continues at %08X (state block %08X),\n"
            "but the native port didn't see that spot being saved.", pc, a);
}

__declspec(dllimport) int __stdcall SetConsoleTitleA(const char *title);
static int popcount8(uint8_t v);

/* Once a second: show in the window's title bar that the game is running. */
/* How long the game may run no new code before the run stops by itself. */
static uint64_t idle_limit_get(void)
{
    uint64_t lim = 20ull * 60750000u;
    if ((wm_reporting || wm_hangups || wm_state == 2) && !wm_user_presses) {   /* room for a full round of tries, and 8 s more
                                                             (also while the remote reconnects after a hang-up) */
        lim = wm_auto_round_now + 8ull * 60750000u;
        if (lim < 30ull * 60750000u) lim = 30ull * 60750000u;
    }
    return lim;
}
static uint64_t idle_start(uint64_t since)                /* a hang-up starts the waiting again: the remote */
{                                                         /* reconnects, then the buttons get their round */
    uint64_t s = wm_hang_at > since ? wm_hang_at : since;
    if (wm_pre_until > s) s = wm_pre_until < tb_now() ? wm_pre_until : tb_now();   /* and a replay of a long saved step */
    return s;
}
/* Slow little jobs that must not hold up the game (each used to cost it a picture): counting
   the functions that ran, the console's title, looking for a controller. The side thread does
   them; without one (tests) show_status does. */
static int side_on;
static unsigned long long side_seen;
static void side_jobs(void)
{
    unsigned long long seen = 0;
    for (size_t i = 0; i < sizeof g_seen; i += 8) {       /* 8 bytes at once, most are 0 */
        uint64_t v;
        memcpy(&v, g_seen + i, 8);
        for (; v; v &= v - 1) seen++;
    }
    __atomic_store_n(&side_seen, seen, __ATOMIC_RELAXED);
    char t[200];
    snprintf(t, sizeof t, "Lightsaber Duels native - running %llu s | game functions run: %llu of %u (%.1f%%) | "
             "frames: %llu | disc: %llu KB",
             tb_now() / 60750000u, seen, g_func_count, 100.0 * (double)seen / (g_func_count ? g_func_count : 1),
             vi_frames, disc_bytes / 1024);
    SetConsoleTitleA(t);
}
static void show_status(void)
{
    gx_pump();
    if (!side_on) side_jobs();
    unsigned long long seen = __atomic_load_n(&side_seen, __ATOMIC_RELAXED);
    /* No new game code for 20 seconds: it is waiting for something that isn't built yet. */
    static unsigned long long last_seen;
    static uint64_t since;
    if (seen != last_seen) {
        last_seen = seen; since = tb_now(); idle_watch = 0; g_idle_since = since;
        for (unsigned i = 0; i < HW_SLOTS; i++) hw[i].spin = 0;   /* new code ran: not stuck */
    }
    else if (!idle_watch && tb_now() - since >= 5ull * 60750000u) {
        idle_watch = 1;                                   /* from now on, note what the game keeps doing */
        idle_frames = gx_frames;
        memset(idle_fn, 0, sizeof idle_fn);
        for (unsigned i = 0; i < HW_SLOTS; i++) { idle_hw_r[i] = hw[i].reads; idle_hw_w[i] = hw[i].writes; }
        for (unsigned i = 0; i < IOS_KINDS; i++) idle_ios[i] = ios_log[i].count;
    }
    uint64_t idle_limit = idle_limit_get();
    /* Never stops by itself: when nothing new has run for a while it writes a snapshot of the
       report once (for working out what the game waits for) and plays on. */
    static int snapped;
    if (!idle_watch) snapped = 0;
    uint64_t idle_from = idle_start(since);
    g_snap = 1;
    if (snapped) {}
    else if (idle_watch && tb_now() - idle_from >= idle_limit && gx_frames > idle_frames + 60 &&
             (wm_stuck_stop = auto_press() && wm_reporting && !wm_user_presses,
              (wm_stuck_stop && wm_auto_worked[0]) ? wm_dead_add_stuck() : (void)0, 1))   /* it ended where nothing worked */
        rt_stop("the game keeps drawing frames (%llu in the last %llu s) but ran no new code for %llu s.\n"
                "It is most likely showing a screen and waiting for a button (the game keeps running).\n"
                "To play along: Enter = A, Backspace = B, X = A+B, arrows = point / choose / move, 1/2, +/-, H = Home, Q/E/F/T/R = swing, V = upright,\n"
                "the mouse in the game window = pointer (left click = A), or an Xbox-style controller\n"
                "(RT = swing, LT = block, right stick = swing or pointer; the full list is at the top of the window).%s",
                gx_frames - idle_frames, idle_limit / 60750000u - 5, idle_limit / 60750000u, wm_state == 2 && wm_open(1) ? "" :
                "\nNote: the virtual controller is NOT connected (see 'Controller' below), so buttons can't reach it yet.");
    else if (idle_watch && tb_now() - idle_from >= idle_limit)
        rt_stop("the game ran no new code for 20 seconds, so it is waiting for something\n"
                "that isn't built yet (the game keeps running - see the lists below).");
    if (!snapped && g_snap && idle_watch && tb_now() - idle_from >= idle_limit) {
        snapped = 1;
        g_snap = 0;
    }
    if (snapped) {
        g_snap = 0;
        if (update_due(tb_now(), still_playing(tb_now(), wm_user_presses, wm_last_user)))     /* nobody is playing: start again with the newer version */
            rt_stop("a newer version was waiting in the update folder and nobody was playing,\n"
                    "so the game closed to let the launcher build it (it starts again by itself).");
        uint64_t calm = map_new_at > idle_from ? map_new_at : idle_from;   /* a screen never seen before is progress too */
        if (auto_press() && fresh_due(tb_now() - calm, wm_user_presses > 0, wm_stuck_stop)) {
            g_exit_code = FRESH_CODE;
            rt_stop("nothing new happened for 8 minutes and nobody was playing, so the game closed\n"
                    "and starts again by itself to try another way (fresh start %d).", g_fresh_round + 1);
        }
    }
    g_snap = 0;
}

/* ---- sound out: each audio DMA buffer the game plays goes to Windows' wave output,
   gathered into 20 ms pieces; at most about 200 ms waits, so sound never lags far behind. */
typedef struct { uint16_t tag, ch; uint32_t rate, bytes_per_s; uint16_t align, bits, extra; } AudFmt;
typedef struct { char *data; uint32_t len, rec; uintptr_t user; uint32_t flags, loops; void *next; uintptr_t res; } AudHdr;
static unsigned (__stdcall *p_waveOutOpen)(void **, unsigned, const AudFmt *, uintptr_t, uintptr_t, uint32_t);
static unsigned (__stdcall *p_waveOutPrepareHeader)(void *, AudHdr *, unsigned);
static unsigned (__stdcall *p_waveOutWrite)(void *, AudHdr *, unsigned);
static unsigned (__stdcall *p_waveOutReset)(void *);
#define AUD_N 12
#define AUD_PIECE 2560
static void *aud_dev;
static volatile int aud_state;                            /* 0 not tried, 2 opening, 1 open, -1 no sound device */
static uint32_t aud_rate;
static AudHdr aud_h[AUD_N];
static char aud_buf[AUD_N][AUD_PIECE];
static int aud_cur, aud_fill;
static int aud_ready[AUD_N];                              /* filled but held back (the cushion) */
static int aud_send, aud_nready, aud_priming = 1;
static int aud_cushion = 4;                               /* pieces held back before playing (4 = 80 ms); grows after gaps */
static unsigned long long aud_pieces, aud_dropped, aud_gaps;
static void aud_quiet(void) { if (aud_state == 1 && p_waveOutReset) p_waveOutReset(aud_dev); }
static void aud_open(uint32_t rate)
{
    if (!p_waveOutOpen) {
        void *w = LoadLibraryA("winmm.dll");
        if (!w) { aud_state = -1; return; }
        p_waveOutOpen = (unsigned (__stdcall *)(void **, unsigned, const AudFmt *, uintptr_t, uintptr_t, uint32_t))GetProcAddress(w, "waveOutOpen");
        p_waveOutPrepareHeader = (unsigned (__stdcall *)(void *, AudHdr *, unsigned))GetProcAddress(w, "waveOutPrepareHeader");
        p_waveOutWrite = (unsigned (__stdcall *)(void *, AudHdr *, unsigned))GetProcAddress(w, "waveOutWrite");
        p_waveOutReset = (unsigned (__stdcall *)(void *))GetProcAddress(w, "waveOutReset");
        if (!p_waveOutOpen || !p_waveOutPrepareHeader || !p_waveOutWrite || !p_waveOutReset) { aud_state = -1; return; }
        atexit(aud_quiet);
    }
    AudFmt f = {1, 2, rate, rate * 4, 4, 16, 0};
    if (p_waveOutOpen(&aud_dev, 0xFFFFFFFFu, &f, 0, 0, 0)) { aud_state = -1; return; }
    for (int i = 0; i < AUD_N; i++) { memset(&aud_h[i], 0, sizeof aud_h[i]); aud_h[i].data = aud_buf[i]; aud_h[i].len = AUD_PIECE; p_waveOutPrepareHeader(aud_dev, &aud_h[i], sizeof aud_h[i]); aud_h[i].flags |= 1; }
    aud_rate = rate; aud_cur = aud_fill = aud_send = aud_nready = 0; aud_priming = 1;
    memset(aud_ready, 0, sizeof aud_ready);
    aud_state = 1;                                        /* last: from now on the game's sound goes out */
}
/* Opening the sound device can take a moment: it is done on a side thread so the game never waits. */
/* Handing a piece to Windows can take long too (the sound service may be busy), so the same
   thread does that: the game only puts the piece's number into a ring and rings the bell. */
static void *aud_bell;
static int aud_ring[16];
static unsigned aud_in, aud_out;                          /* written by the game's thread / by the sound thread */
static void aud_hand_out(void)
{
    for (unsigned o = aud_out; o != __atomic_load_n(&aud_in, __ATOMIC_ACQUIRE); ) {
        p_waveOutWrite(aud_dev, &aud_h[aud_ring[o & 15]], sizeof aud_h[0]);
        __atomic_store_n(&aud_out, ++o, __ATOMIC_RELEASE);
    }
}
static unsigned long __stdcall aud_thread(void *arg)
{
    thr_name = "the sound";
    void *bell = CreateEventA(NULL, 0, 0, NULL);
    SetThreadPriority(GetCurrentThread(), 15);            /* it has next to nothing to do, but that at once */
    aud_bell = bell;
    aud_open((uint32_t)(uintptr_t)arg);
    while (bell && aud_state == 1) { WaitForSingleObject(bell, 0xFFFFFFFFu); aud_hand_out(); }
    return 0;
}
/* the controller speaker's next sample at the PC's rate, already at its volume */
static int32_t spk_next(uint32_t out_rate)
{
    static uint32_t pos;                                  /* 16.16 steps through the speaker samples */
    uint32_t r = spk_rate();
    if (!r || !out_rate || spk_r == spk_w) return 0;
    int32_t v = spk_ring[spk_r & ((1u << 15) - 1)];
    pos += (uint32_t)(((uint64_t)r << 16) / out_rate);
    while (pos >= 0x10000) { pos -= 0x10000; if (spk_r != spk_w) spk_r++; }
    uint32_t vol = wm_spk_reg[5] > 0x7F ? 0x7F : wm_spk_reg[5];
    return v * (int32_t)vol / 0x7F * 3 / 4;
}

static void aud_play(uint32_t addr, uint32_t bytes, uint32_t rate)
{
    if (aud_state == 0) {
        aud_state = 2;
        if (!CreateThread(NULL, 0, aud_thread, (void *)(uintptr_t)rate, 0, NULL)) aud_state = -1;
    }
    if (aud_state != 1) return;                           /* not open (yet): this piece is skipped */
    const uint8_t *q = gx_phys(addr & 0x3FFFFFFFu, bytes);
    for (uint32_t i = 0; q && i + 4 <= bytes; i += 4) {   /* the console's order is right, left, big-endian */
        AudHdr *h = &aud_h[aud_cur];
        if (!aud_fill && (!(h->flags & 1) || aud_ready[aud_cur])) { aud_dropped++; continue; }   /* too far ahead */
        char *o = h->data + aud_fill;
        int32_t sl = (int16_t)(q[i + 2] << 8 | q[i + 3]), sr = (int16_t)(q[i] << 8 | q[i + 1]);
        int32_t sp = spk_next(rate);                      /* plus the controller speaker */
        sl += sp; sr += sp;
        sl = sl < -32768 ? -32768 : sl > 32767 ? 32767 : sl; sr = sr < -32768 ? -32768 : sr > 32767 ? 32767 : sr;
        o[0] = (char)sl; o[1] = (char)(sl >> 8); o[2] = (char)sr; o[3] = (char)(sr >> 8);
        aud_fill += 4;
        if (aud_fill == AUD_PIECE) {                      /* a piece is full: into the line */
            aud_fill = 0;
            int playing = 0;
            for (int k = 0; k < AUD_N; k++) playing += !(aud_h[k].flags & 1);
            if (playing + aud_nready >= AUD_N - 1) { aud_dropped++; continue; }   /* line full: skip this piece */
            aud_ready[aud_cur] = 1; aud_nready++;
            aud_cur = (aud_cur + 1) % AUD_N;
            if (!aud_priming && playing == 0) {          /* ran dry: a bigger cushion, then build it again */
                aud_priming = 1; aud_gaps++;
                if (aud_cushion < 10) aud_cushion++;
            }
            if (aud_priming && aud_nready < aud_cushion) continue;
            aud_priming = 0;
            while (aud_nready) {                          /* send everything waiting, oldest first */
                AudHdr *w = &aud_h[aud_send];
                aud_ready[aud_send] = 0; aud_nready--;
                w->flags &= ~1u; aud_pieces++;            /* (counts as playing from now on) */
                if (aud_bell) { aud_ring[aud_in & 15] = aud_send; __atomic_store_n(&aud_in, aud_in + 1, __ATOMIC_RELEASE); }
                else p_waveOutWrite(aud_dev, w, sizeof *w);
                aud_send = (aud_send + 1) % AUD_N;
            }
            if (aud_bell) SetEvent(aud_bell);
        }
    }
}

/* ---- the speed log: a small thread looks about 60 times a second what the game's thread is
   doing, and sums it up every 10 seconds. */
#define SPD_N 36
#define SPD_FN 1024
/* Hiccups: how often the game's thread was away for over 8 ms, and the longest single window,
   sound and timer job (in 0.1 ms). */
typedef struct { double at; unsigned made, shown, gaps, tris, draw_us, copies, part[6], hic, hicm, job[6], skipped, chip, st, st_kept; } SpdRow;
static SpdRow spd_row[SPD_N], spd_base;
static unsigned spd_rows, spd_part[6], spd_slow_n;
static struct { uint32_t fn; unsigned n; } spd_fn[SPD_FN], spd_slow[SPD_FN];
__declspec(dllimport) void *__stdcall OpenThread(unsigned long what, int inherit, unsigned long id);
__declspec(dllimport) unsigned long __stdcall SuspendThread(void *h);
__declspec(dllimport) int __stdcall GetThreadContext(void *h, void *c);
__declspec(dllimport) void *__stdcall RtlLookupFunctionEntry(uint64_t at, uint64_t *base, void *hist);
uint32_t rt_nearest_function(const void *at, uintptr_t *off);
static void *spd_game;                                    /* the game's thread */
static const struct { void *at; const char *name; } spd_own[] = {
    {(void *)rt_hw_read, "hardware-read"}, {(void *)rt_hw_write, "hardware-write"}, {(void *)rt_mftb, "clock"}, {(void *)rt_irq_check, "interrupt-check"},
    {(void *)rt_syscall, "sync"}, {(void *)rt_psq_load_int, "pair-load"}, {(void *)rt_psq_store_int, "pair-store"}, {(void *)rt_mfspr, "special-read"},
    {(void *)rt_mtspr, "special-write"}, {(void *)rt_save_context, "thread-save"}, {(void *)rt_load_context, "thread-load"}, {(void *)rt_savepoint, "savepoint"},
    {(void *)rt_sp_odd, "stack-check"}, {(void *)call_indirect, "pointer-call"}, {(void *)rt_has_function, "look-up"}};
#define SPD_OWN (sizeof spd_own / sizeof spd_own[0])
static const char *spd_name(uint32_t f, char *o, size_t n)   /* a game function, or (its name) of my own code */
{
    if (f >= 0x80000000u) snprintf(o, n, "%08X", f);
    else snprintf(o, n, "(%s)", f == 0x100 ? "Windows" : f >= 4 && f < 4 + 4 * SPD_OWN ? spd_own[f / 4 - 1].name : "runtime");
    return o;
}
static uint32_t spd_running(void)                         /* stops the game's thread for a moment and looks where it is; 0: not known */
{
    static _Alignas(16) uint8_t c[1232 + 16];
    static struct { uint64_t at; uint32_t fn; } seen[4096];
    uint64_t rip = 0, base = 0;
    uint32_t flags = 0x00100001u;                         /* only the place, not the numbers */
    if (!spd_game || SuspendThread(spd_game) == 0xFFFFFFFFu) return 0;
    memcpy(c + 0x30, &flags, 4);
    if (GetThreadContext(spd_game, c)) memcpy(&rip, c + 0xF8, 8);
    ResumeThread(spd_game);                               /* (nothing between the two may wait for anything) */
    if (!rip) return 0;
    const uint32_t *e = RtlLookupFunctionEntry(rip, &base, NULL);
    if (base != (uint64_t)(uintptr_t)GetModuleHandleA(NULL)) return 0x100;
    if (!e) return 0x200;
    uint64_t at = base + e[0];
    uint32_t h = (uint32_t)(at >> 4) * 2654435761u >> 20;
    if (seen[h].at == at) return seen[h].fn;
    uintptr_t off;
    uint32_t fn = rt_nearest_function((const void *)(uintptr_t)at, &off);
    if (off) {
        fn = 0x200;
        for (unsigned i = 0; i < SPD_OWN; i++) if ((uint64_t)(uintptr_t)spd_own[i].at == at) fn = 4 + 4 * i;
    }
    seen[h].at = at; seen[h].fn = fn;
    return fn;
}
static unsigned spd_chip;                                 /* how often the chip's thread was found working */
static void spd_sample(void)
{
    uint32_t th = gx_be32(mem1 + 0xE4) & 0x3FFFFFFFu;
    int ph = g_phase;
    if (ph < 0 || ph > 4) ph = 0;
    if (ph == 0 && th && th < MEM1_SIZE - 0x310u && gx_be32(mem1 + th + 0x2D0) == 31) ph = 5;   /* the system's do-nothing thread */
    spd_part[ph]++;
    spd_chip += __atomic_load_n(&chip_phase, __ATOMIC_RELAXED) != 0;
    if (ph || !g_trace_pos) return;
    uint32_t f = spd_running();
    if (!f) f = g_trace[(g_trace_pos - 1u) & (TRACE_N - 1u)];
    uint32_t h = (f >> 2) * 2654435761u >> 22;
    for (int k = 0; k < 64; k++, h = (h + 1) & (SPD_FN - 1))
        if (spd_fn[h].fn == f || !spd_fn[h].fn) { spd_fn[h].fn = f; spd_fn[h].n++; break; }
}
static SpdRow spd_now(void)
{
    SpdRow r = {(double)tb_now() / 60750000.0, (unsigned)gx_frames, (unsigned)gx_presents, (unsigned)aud_gaps, (unsigned)gx_tris,
                (unsigned)gx_render_us, (unsigned)gx_tex_copies, {0}, .skipped = (unsigned)gx_skipped, .st = (unsigned)gx_st_n, .st_kept = (unsigned)gx_st_kept};
    return r;
}
static void spd_line(char *o, size_t n, const SpdRow *r)
{
    unsigned all = 0;
    for (int k = 0; k < 6; k++) all += r->part[k];
    if (!all) all = 1;
    snprintf(o, n, "  %5.0f s: %4.1f pictures/s made, %4.1f shown (%5.1f ms each), %6u triangles, %u.%u copies, %u set-ups (%u stored); "
            "a %2u%% g %2u%% s %2u%% w %2u%% t %2u%% i %2u%%; chip %2u%%; sound dry %u; hiccups %u, longest %.1f ms (w %.1f s %.1f t %.1f, of it controller %.1f, its keys %.1f, sound out %.1f)\n", r->at, r->made / 10.0, r->shown / 10.0, r->draw_us / 1000.0,
            r->tris, r->copies / 10, r->copies % 10, r->st, r->st_kept, r->part[0] * 100 / all, r->part[1] * 100 / all, r->part[2] * 100 / all,
            r->part[3] * 100 / all, r->part[4] * 100 / all, r->part[5] * 100 / all, r->chip * 100 / all, r->gaps,
            r->hic, r->hicm / 10.0, r->job[3] / 10.0, r->job[2] / 10.0, r->job[4] / 10.0, r->job[0] / 10.0, r->job[5] / 10.0, r->job[1] / 10.0);
}
/* native_speed.txt, next to the report: a line every 10 seconds while the game runs, with the
   functions that ran most in them (the report itself only comes when the game stops or waits) */
static FILE *spd_file;
static void spd_write(const SpdRow *r)
{
    if (!spd_file) {
        char path[1200];
        snprintf(path, sizeof path, "%s", g_report_path);
        char *sl = strrchr(path, '/'), *s2 = strrchr(path, '\\');
        if (!sl || (s2 && s2 > sl)) sl = s2;
        snprintf(sl ? sl + 1 : path, sizeof path - (size_t)(sl ? sl + 1 - path : 0), "native_speed.txt");
        spd_file = fopen(path, "w");
        if (!spd_file) return;
    }
    char t[400];
    spd_line(t, sizeof t, r);
    fputs(t, spd_file);
    if (r->tris > 15000) {                                /* a fight: also into native_fights.txt, which later runs don't empty */
        char path[1200];
        snprintf(path, sizeof path, "%s", g_report_path);
        char *sl = strrchr(path, '/'), *s2 = strrchr(path, '\\');
        if (!sl || (s2 && s2 > sl)) sl = s2;
        snprintf(sl ? sl + 1 : path, sizeof path - (size_t)(sl ? sl + 1 - path : 0), "native_fights.txt");
        FILE *ff = fopen(path, "a");
        if (ff) {
            fseek(ff, 0, SEEK_END);
            static int said;
            char when[40] = "";
            time_t tt = time(NULL);
            strftime(when, sizeof when, "%d.%m. %H:%M:%S", localtime(&tt));
            if (ftell(ff) < 2000000) { if (!said) fprintf(ff, "--- a new run (translator %08X) ---\n", g_self_sum); said = 1; fprintf(ff, "%s %s", when, t); }
            fclose(ff);
        }
    }
    unsigned total = 0, was = ~0u;
    for (int i = 0; i < SPD_FN; i++) total += spd_fn[i].n;
    fprintf(spd_file, "           functions run: %llu; most time:", __atomic_load_n(&side_seen, __ATOMIC_RELAXED));
    for (int k = 0, last = -1; k < 8 && total; k++) {     /* the 8 biggest, without changing the list */
        int best = -1;
        for (int i = 0; i < SPD_FN; i++)
            if (spd_fn[i].n && (spd_fn[i].n < was || (spd_fn[i].n == was && i > last)) && (best < 0 || spd_fn[i].n > spd_fn[best].n)) best = i;
        if (best < 0) break;
        char nm[40];
        fprintf(spd_file, " %s %u%%", spd_name(spd_fn[best].fn, nm, sizeof nm), spd_fn[best].n * 100 / total);
        was = spd_fn[best].n; last = best;
    }
    fputc('\n', spd_file);
    fflush(spd_file);
}
static void spd_close(void)                               /* 10 seconds are over: one line */
{
    SpdRow n = spd_now(), d = n, *b = &spd_base;
    d.made -= b->made; d.shown -= b->shown; d.gaps -= b->gaps; d.tris -= b->tris; d.draw_us -= b->draw_us; d.copies -= b->copies;
    unsigned all = 0;
    for (int i = 0; i < 6; i++) { d.part[i] = spd_part[i]; all += spd_part[i]; spd_part[i] = 0; }
    double secs = n.at - b->at;
    if (all && d.made && d.made < 50 * secs && d.part[0] * 2 > all && (d.made < 25 * secs || d.tris / d.made > 8000)) {   /* not full speed, and its own code is why: which code? */
        for (int i = 0; i < SPD_FN; i++) {
            if (!spd_fn[i].n) continue;
            uint32_t h = (spd_fn[i].fn >> 2) * 2654435761u >> 22;
            for (int k = 0; k < SPD_FN; k++, h = (h + 1) & (SPD_FN - 1))
                if (spd_slow[h].fn == spd_fn[i].fn || !spd_slow[h].fn) { spd_slow[h].fn = spd_fn[i].fn; spd_slow[h].n += spd_fn[i].n; spd_slow_n += spd_fn[i].n; break; }
        }
    }
    d.hic = hic_n; d.hicm = hic_max; memcpy(d.job, hic_job, sizeof d.job);
    hic_n = hic_max = 0; memset(hic_job, 0, sizeof hic_job);
    d.draw_us = d.shown ? d.draw_us / d.shown : 0;
    d.skipped -= b->skipped;
    d.chip = spd_chip;
    d.tris = d.made > d.skipped ? d.tris / (d.made - d.skipped) : d.tris;   /* dropped ones aren't counted any more */
    d.copies = d.made ? d.copies * 10 / d.made : 0;
    d.st -= b->st; d.st_kept -= b->st_kept;
    if (d.made) { d.st /= d.made; d.st_kept /= d.made; }
    d.made = secs > 0 ? (unsigned)(d.made * 10 / secs + 0.5) : 0; d.shown = secs > 0 ? (unsigned)(d.shown * 10 / secs + 0.5) : 0;   /* tenths a second */
    spd_row[spd_rows++ % SPD_N] = d;
    spd_write(&d);
    memset(spd_fn, 0, sizeof spd_fn);
    spd_chip = 0;
    spd_base = n;
}
static void spd_watch(void) { spd_game = OpenThread(0x4A, 0, GetCurrentThreadId()); }   /* called on the game's thread */
static unsigned long __stdcall spd_thread(void *arg)
{
    (void)arg;
    spd_base = spd_now();
    side_on = 1;
    for (int n = 0;; n++) {
        Sleep(5);
        spd_sample();
        if (n % 32 == 0) side_jobs();
        if (n % 64 == 7) pad_look();                      /* (every controller: player 2 too) */
        if ((double)tb_now() / 60750000.0 - spd_base.at >= 10) spd_close();
    }
    return 0;
}
/* What kind of work is in this function? Counts its instructions by kind, up to the next function's start. */
static void spd_kinds(uint32_t fn)
{
    static const char *name[] = { "pair math", "pair load/store", "pair other", "single math", "double math", "float load/store", "whole numbers",
                                  "load/store", "compare", "jump", "call", "other" };
    unsigned n[12] = {0}, gq = 0, all = 0;
    for (uint32_t a = fn; all < 4000 && (a & 0x3FFFFFFFu) < MEM1_SIZE - 4; a += 4, all++) {
        if (a != fn && rt_has_function(a)) break;
        uint32_t w = gx_be32(mem1 + (a & 0x3FFFFFFFu)), op = w >> 26, x5 = w >> 1 & 31, x10 = w >> 1 & 1023;
        int k = 11;
        if (op == 4) {
            if (x5 == 6 || x5 == 7) { k = 1; gq |= 1u << (w >> 7 & 7); }   /* psq_lx, psq_stx */
            else k = x5 == 10 || x5 == 11 || x5 == 12 || x5 == 13 || x5 == 14 || x5 == 15 || x5 == 18 || x5 == 20 || x5 == 21 || x5 == 25 || x5 >= 28 ? 0 : 2;
        } else if (op == 56 || op == 57 || op == 60 || op == 61) { k = 1; gq |= 1u << (w >> 12 & 7); }
        else if (op == 59) k = 3;
        else if (op == 63) k = x5 == 0 ? 8 : 4;
        else if (op >= 48 && op <= 55) k = 5;
        else if (op >= 32 && op <= 47) k = 7;
        else if (op == 10 || op == 11) k = 8;
        else if (op == 18) k = w & 1 ? 10 : 9;
        else if (op == 16 || op == 19) k = w & 1 ? 10 : 9;
        else if (op == 7 || op == 8 || (op >= 12 && op <= 15) || (op >= 20 && op <= 29)) k = 6;
        else if (op == 31) k = x10 == 0 || x10 == 32 ? 8 : (x10 & 31) == 23 ? x10 >= 535 ? 5 : 7 : 6;
        n[k]++;
    }
    out("    fn_%08X is %u instructions:", fn, all);
    for (int k = 0; k < 12; k++) if (n[k]) out(" %s %u;", name[k], n[k]);
    for (int i = 0; i < 8; i++) if (gq >> i & 1) out(" scale %d = %08X", i, g_spr[912 + i]);
    out("\n");
}
static void spd_report(void)
{
    uint32_t hot[12];
    int hots = 0;
    if (!spd_rows) return;
    out("\nSpeed, 10 seconds at a time (a = game's own code, g = reading its graphics commands, s = mixing sound,\n"
        "w = window, t = timers and controller, i = nothing to do; chip = its graphics commands read on a thread of their own):\n");
    for (unsigned i = spd_rows > SPD_N ? spd_rows - SPD_N : 0; i < spd_rows; i++) {
        char t[400];
        spd_line(t, sizeof t, &spd_row[i % SPD_N]);
        out("%s", t);
    }
    if (spd_slow_n) {
        out("  the game's code that ran most while it was slow:\n");
        for (int k = 0; k < 24; k++) {
            int best = -1;
            for (int i = 0; i < SPD_FN; i++) if (spd_slow[i].n && (best < 0 || spd_slow[i].n > spd_slow[best].n)) best = i;
            if (best < 0) break;
            if (hots < 12 && spd_slow[best].fn >= 0x80000000u) hot[hots++] = spd_slow[best].fn;
            char nm[40];
            out("%s %s%s %4.1f%%", k % 4 ? " " : k ? "\n   " : "   ", spd_slow[best].fn >= 0x80000000u ? "fn_" : "", spd_name(spd_slow[best].fn, nm, sizeof nm), 100.0 * spd_slow[best].n / spd_slow_n);
            spd_slow[best].n = 0;                         /* (a later report starts counting again) */
        }
        memset(spd_slow, 0, sizeof spd_slow); spd_slow_n = 0;
        out("\n");
        for (int i = 0; i < hots; i++) spd_kinds(hot[i]);
    }
}

static void timers_update(void)
{
    int was = g_phase; g_phase = 4;
    uint64_t now = tb_now();
    static uint64_t before;
    if (before && now - before > 8u * 60750u) { hic_n++; if ((now - before) / 6075u > hic_max) hic_max = (unsigned)((now - before) / 6075u); }
    before = now;
    if (__atomic_load_n(&chip_event, __ATOMIC_RELAXED)) { __atomic_store_n(&chip_event, 0, __ATOMIC_SEQ_CST); irq_update(); }
    if (__atomic_load_n(&chip_frame, __ATOMIC_ACQUIRE)) {  /* a new picture: look after the window */
        __atomic_store_n(&chip_frame, 0, __ATOMIC_RELEASE);
        uint64_t w0 = tb_now(); g_phase = 3;
        if (gx_show) { gx_window_open(); gx_pump(); }
        hic_note(3, tb_now() - w0); g_phase = 4;
    }
    uint64_t frame = now / (60750000u / 60u);
    if (frame != vi_frame) {
        vi_frame = frame;
        vi_frames++;
        if (vi_frames % 30 == 0) show_status();
        for (int i = 0; i < 4; i++) if (vi_di[i] & 0x10000000u) vi_di[i] |= 0x80000000u;
        irq_update();
    }
    if (dec_armed && now >= dec_deadline) { dec_armed = 0; dec_pending = 1; irq_update(); }   /* offered at every check from now on */
    if (ipc_rep_n && !ipc_y1 && now >= ipc_rep_at[0]) ipc_update();   /* an IOS answer is ready */
    if (ai_cr & 1) { ai_update(); irq_update(); }
    uint64_t t0 = tb_now();
    wm_tick(now);
    hic_note(0, tb_now() - t0);
    if (dsp16[0x36 / 2] & 0x8000) {                       /* audio DMA: interrupt as each buffer starts */
        uint64_t frames = (uint64_t)(dsp16[0x36 / 2] & 0x7FFFu) * 32u / 4u, rate = (ai_cr & 0x40) ? 32000u : 48000u;
        aid_period = frames ? frames * 60750000u / rate : 60750000u / 200u;
        /* catching up after a stall: the next buffer only once the game has taken the last
           interrupt (and so refilled its buffer), or the same sound would play twice */
        int catching_up = aid_next && now >= aid_next + aid_period;
        int not_taken = (dsp16[DSP_CSR] & 0x18) == 0x18;
        if (catching_up && not_taken) { /* wait for the game */ }
        else if (!aid_next || now >= aid_next) {
            aid_next = aid_next ? aid_next + aid_period : now + aid_period;
            /* a short stall (up to 1/4 s): the missed buffers follow one by one, so the sound
               catches up instead of losing that bit; a longer one: start again from now */
            if (aid_next + 60750000u / 4u < now) aid_next = now + aid_period;
            dsp16[DSP_CSR] |= 0x08;
            aid_buffers++;
            t0 = tb_now();
            aud_play((uint32_t)dsp16[0x30 / 2] << 16 | dsp16[0x32 / 2], (uint32_t)(dsp16[0x36 / 2] & 0x7FFFu) * 32u, (uint32_t)rate);
            hic_note(1, tb_now() - t0);
            irq_update();
        }
    }
    hic_note(4, tb_now() - now);
    g_phase = was;
}

static void deliver(CPUContext *ctx, int exc);

void rt_irq_check(CPUContext *ctx)
{
    if (__atomic_load_n(&chip_event, __ATOMIC_RELAXED)) { __atomic_store_n(&chip_event, 0, __ATOMIC_SEQ_CST); irq_update(); }
    if (g_poll_count < 0) {
        g_poll_count = 20000;
        timers_update();
        if (wm_quiet_now())                               /* a new remote connection the game is ignoring */
            wm_quiet_sample(g_trace_pos ? g_trace[(g_trace_pos - 1u) & (TRACE_N - 1u)] : 0, (ctx->msr & 0x8000u) != 0);
        if (idle_watch)                                   /* sample which functions keep running */
            for (int i = 1; i <= 8; i++) {
                uint32_t f = g_trace[(g_trace_pos - (uint32_t)i) & (TRACE_N - 1u)], h = (f >> 2) * 2654435761u >> 24;
                if (!f || (uint32_t)i > g_trace_pos) break;         /* fewer calls than that so far */
                for (int k = 0; k < 256; k++, h = (h + 1) & 255)
                    if (idle_fn[h].fn == f || !idle_fn[h].fn) { idle_fn[h].fn = f; idle_fn[h].n++; break; }
            }
    }
    if (!(ctx->msr & 0x8000u)) return;                  /* interrupts are switched off */
    if (g_irq_pending & 1) deliver(ctx, 4);             /* external: IOS, video, ... */
    else if (dec_pending) {
        uint64_t now = tb_now();
        if (now > dec_deadline && now - dec_deadline > dec_late_max && !dec_armed) dec_late_max = now - dec_deadline;
        if (dec_set_v > 20ull * 60750000u && !dec_armed) {
            dec_long_n++;
            ios_note("timer: a wait of %.1f s ran to its very end", (double)dec_set_v / 60750000.0);
        }
        dec_pending = 0; dec_fires++;
        irq_update();
        deliver(ctx, 8);
    }
}

static void deliver(CPUContext *ctx, int exc)
{
    uint32_t handler = MEM_READ32(0x80003000u + 4u * (uint32_t)exc);   /* OS table of exception handlers */
    uint32_t c = MEM_READ32(0x800000D4u);               /* state block of whatever is running */
    uint32_t vec = 0x80000000u + 0x100u * (uint32_t)exc + 0x100u;      /* 4 -> 0x500, 8 -> 0x900 */
    if (!handler || !c || !rt_has_function(handler)) return;
    if (!g_irqs++) out("  cpu: first interrupt goes to the game's handler %08X\n", handler);
    ctx_store(ctx, c);
    MEM_WRITE32(c + OSC_SRR0, vec);
    MEM_WRITE32(c + OSC_SRR1, ctx->msr);
    MEM_WRITE16(c + OSC_STATE, MEM_READ16(c + OSC_STATE) | 2);   /* saved by an interrupt */
    void *buf = rt_savepoint(ctx, c, vec);
    if (RT_SETJMP(buf)) return;                  /* the handler is done and loaded us back */
    g_spr[26] = vec;
    g_spr[27] = ctx->msr;
    ctx->msr &= ~0x8000u;
    ctx->r[3] = (uint32_t)exc;
    ctx->r[4] = c;
    call_indirect(ctx, handler);
    fpu_switch(ctx, c);                                 /* it returned without loading a state */
    ctx_restore(ctx, c);
}

uint32_t rt_rfi(CPUContext *ctx)
{
    static int seen;
    uint32_t t = g_spr[26];                      /* SRR0 */
    ctx->msr = g_spr[27];                        /* SRR1 */
    if ((t & 0xC0000000u) == 0) t |= 0x80000000u;  /* physical address -> the same code */
    if (!seen++) out("  cpu: rfi (return from interrupt) used to jump to %08X - handled\n", t);
    return t;
}

void rt_syscall(CPUContext *ctx)
{
    static int seen;
    (void)ctx;
    if (!seen++) out("  cpu: system call (sc) used as a CPU sync - handled\n");
}

/* lswi / stswi: move n bytes between memory and consecutive registers. */
void rt_lswi(CPUContext *ctx, int rd, uint32_t ea, int n)
{
    int r = rd, shift = 24;
    ctx->r[r] = 0;
    for (int i = 0; i < n; i++, ea++) {
        ctx->r[r] |= (uint32_t)MEM_READ8(ea) << shift;
        if (shift == 0 && i + 1 < n) { shift = 24; r = (r + 1) & 31; ctx->r[r] = 0; }
        else shift -= 8;
    }
}

void rt_stswi(CPUContext *ctx, int rs, uint32_t ea, int n)
{
    int r = rs, shift = 24;
    for (int i = 0; i < n; i++, ea++) {
        MEM_WRITE8(ea, ctx->r[r] >> shift);
        if (shift == 0) { shift = 24; r = (r + 1) & 31; } else shift -= 8;
    }
}

uint32_t rt_mfspr(CPUContext *ctx, int n)
{
    (void)ctx;
    note_spr(n, "reads");
    if (n == 287) return 0x00087102u;  /* Broadway, the Wii's CPU */
    if (n == 22) return dec_armed ? (uint32_t)(dec_deadline - tb_now()) : 0xFFFFFFFFu;
    return g_spr[n & 1023];
}

void rt_mtspr(CPUContext *ctx, int n, uint32_t v)
{
    (void)ctx;
    note_spr(n, "sets");
    g_spr[n & 1023] = v;
    if (n == 923 && (v & 2)) locked_cache_dma();
    if (n == 22) { dec_set_v = (int32_t)v > 0 ? v : 0; dec_deadline = tb_now() + dec_set_v; dec_armed = 1; }
}

uint32_t rt_mftb(int which)
{
    uint64_t tb = tb_now();
    return which == 269 ? (uint32_t)(tb >> 32) : (uint32_t)tb;
}

/* ------------------------------------------------------------ memory */

uint8_t *mem_ptr(uint32_t a)
{
    if ((a & 0xFFFFC000u) == 0xE0000000u) return locked_cache + (a & 0x3FFFu);
    uint32_t p = a & 0x3FFFFFFFu;  /* 0x8/0xC = MEM1 cached/uncached, 0x9/0xD = MEM2 */
    if (p < MEM1_SIZE) return mem1 + p;
    if (p >= 0x10000000u && p < 0x10000000u + MEM2_SIZE) return mem2 + (p - 0x10000000u);
    rt_stop("the game used address %08X, which is outside the console's memory.\n"
            "Usually this means an earlier step returned a wrong value (see the hardware list).", a);
    return mem1;
}

uint32_t rt_far_read(uint32_t a, int bits)
{
    uint32_t o = (a & 0x3FFFFFFFu) - 0x10000000u;
    const uint8_t *p;
    if (o < MEM2_SIZE) p = mem2 + o;
    else if (IS_HW(a)) return rt_hw_read(a, bits);
    else p = mem_ptr(a);
    if (bits == 32) { uint32_t v; memcpy(&v, p, 4); return __builtin_bswap32(v); }
    return bits == 16 ? (uint32_t)(p[0] << 8 | p[1]) : p[0];
}
void rt_far_write(uint32_t a, uint32_t v, int bits)
{
    if ((a & ~0x1Fu) == 0xCC008000u && pi_fifo_end > pi_fifo_base) { pipe_put(v, bits); return; }
    uint32_t o = (a & 0x3FFFFFFFu) - 0x10000000u;
    uint8_t *p;
    if (o < MEM2_SIZE) p = mem2 + o;
    else if (IS_HW(a)) { rt_hw_write(a, bits == 8 ? v & 0xFF : bits == 16 ? v & 0xFFFF : v, bits); return; }
    else p = mem_ptr(a);
    if (bits == 32) { uint32_t b = __builtin_bswap32(v); memcpy(p, &b, 4); }
    else if (bits == 16) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
    else p[0] = (uint8_t)v;
}

/* ------------------------------------------------------------ stop report */

/* ---- is the game's own stack in order? Found at function starts (rt_trace). */
typedef struct { uint32_t fn, sp, link, lr, good, th, base, w[32], tr[64], ts[64], pos; double at; } SpOdd;
static SpOdd sp_odd[6];
static unsigned sp_odd_n;
static unsigned long long sp_odd_all;
static struct { uint32_t pc, lr, sp; unsigned n; } sp_ld[8];
static unsigned sp_ld_n;
static int sp_in_ram(uint32_t sp)
{
    uint32_t ph = sp & 0x3FFFFFFFu, top = sp >> 28;
    if ((top != 8 && top != 9) || (sp & 3)) return 0;
    return ph < MEM1_SIZE - 4 || (ph >= 0x10000000u && ph < 0x10000000u + MEM2_SIZE - 4);
}
static int sp_fine(uint32_t sp)                           /* a stack pointer whose link is an address (or an end mark) */
{
    if (!sp_in_ram(sp)) return 0;
    uint32_t v = MEM_READ32(sp);
    return v == 0 || v == 0xFFFFFFFFu || (v >> 28) == 8 || (v >> 28) == 9;
}
void rt_sp_odd(CPUContext *ctx, uint32_t fn)
{
    uint32_t sp = ctx->r[1];
    if (g_trace_pos < 2 || sp_fine(sp)) return;
    uint32_t good = g_trace_sp[(g_trace_pos - 2u) & (TRACE_N - 1u)];
    if (!sp_in_ram(good)) return;                         /* only the moment it turns bad */
    for (unsigned i = 0; i < sp_odd_n; i++) if (sp_odd[i].sp == sp) return;   /* this spot is known */
    sp_odd_all++;
    if (sp_odd_n >= sizeof sp_odd / sizeof *sp_odd) return;
    SpOdd *o = &sp_odd[sp_odd_n++];
    int in_ram = sp_in_ram(sp);
    o->fn = fn; o->sp = sp; o->good = good; o->lr = ctx->lr; o->at = (double)tb_now() / 60750000.0;
    o->link = in_ram ? MEM_READ32(sp) : 0;
    o->th = MEM_READ32(0x800000E4u);
    o->base = ((in_ram ? sp : good) & ~31u) - 32u;        /* what the stack looks like around there */
    for (uint32_t i = 0; i < 32; i++) {
        uint32_t a = o->base + 4 * i, p = a & 0x3FFFFFFFu;
        o->w[i] = p < MEM1_SIZE || (p >= 0x10000000u && p < 0x10000000u + MEM2_SIZE) ? MEM_READ32(a) : 0;
    }
    o->pos = g_trace_pos;
    for (uint32_t i = 1; i <= 64; i++) {
        uint32_t k = (g_trace_pos - i) & (TRACE_N - 1u);
        o->tr[(0u - i) & 63] = i <= g_trace_pos ? g_trace[k] : 0; o->ts[(0u - i) & 63] = g_trace_sp[k];
    }
}
void rt_sp_load(CPUContext *ctx, uint32_t pc)             /* the game put a saved stack pointer back (longjmp, own threads) */
{
    unsigned i = 0;
    while (i < sp_ld_n && sp_ld[i].pc != pc) i++;
    if (i == sizeof sp_ld / sizeof *sp_ld) return;
    if (i == sp_ld_n) sp_ld_n++;
    sp_ld[i].pc = pc; sp_ld[i].lr = ctx->lr; sp_ld[i].sp = ctx->r[1]; sp_ld[i].n++;
}
/* Runs of entries that fall into each other (register save helpers) take one line. */
static void trace_lines(const uint32_t *tr, const uint32_t *ts, uint32_t pos, uint32_t n, int max)
{
    for (uint32_t i = 1; i <= n && i <= pos && max-- > 0; i++) {
        uint32_t k = (pos - i) & (n - 1u), first = tr[k], j = i;
        while (j < n && j < pos && tr[(pos - j - 1u) & (n - 1u)] == tr[(pos - j) & (n - 1u)] - 4u) j++;
        if (!first) break;
        if (j > i + 1) { out("  fn_%08X  r1 %08X  (came through %u entries from %08X)\n", first, ts[k], j - i + 1, tr[(pos - j) & (n - 1u)]); i = j; }
        else out("  fn_%08X  r1 %08X\n", first, ts[k]);
    }
}
static void sp_report(void)
{
    if (sp_ld_n) {
        out("The game put back a saved stack pointer by itself:\n");
        for (unsigned i = 0; i < sp_ld_n; i++) out("  at %08X: %u times (last: stack %08X, return address %08X)\n", sp_ld[i].pc, sp_ld[i].n, sp_ld[i].sp, sp_ld[i].lr);
        out("\n");
    }
    out("Stack check: %llu times the game's stack turned bad\n", sp_odd_all);
    for (unsigned i = 0; i < sp_odd_n; i++) {
        const SpOdd *o = &sp_odd[i];
        out(" %u) %.3f s in, at the start of fn_%08X (called from %08X), thread %08X: stack pointer %08X, its link %08X; before: %08X\n",
            i + 1, o->at, o->fn, o->lr, o->th, o->sp, o->link, o->good);
        for (int j = 0; j < 32; j++) out("%s%08X", j % 8 ? " " : j ? "\n    " : "    ", o->w[j]);
        out("\n    (words from %08X; now: functions before it, newest first)\n", o->base);
        trace_lines(o->tr, o->ts, 64, 64, 24);
    }
    out("\n");
}

static int popcount8(uint8_t v) { int n = 0; while (v) { n += v & 1; v >>= 1; } return n; }

static unsigned long rep_owner;                          /* the thread that is writing a report */
static __thread unsigned long rep_for;                   /* a crash is written down by a thread of its own: for this one */
static void rt_stop(const char *fmt, ...)
{
    unsigned long me = rep_for ? rep_for : GetCurrentThreadId(), none = 0;
    if (__atomic_load_n(&rep_owner, __ATOMIC_SEQ_CST) == me) {   /* writing the report went wrong itself: say at least that */
        char why[1024];
        va_list aq;
        va_start(aq, fmt);
        vsnprintf(why, sizeof why, fmt, aq);
        va_end(aq);
        FILE *f = g_report ? g_report : fopen(g_report_path, "a");
        if (f) { fprintf(f, "\n=============== native port stopped ===============\nWhy: while writing the report above: %s\n", why); fflush(f); }
        printf("\nStopped while writing a report: %s\n", why);
        fflush(stdout);
        _exit(1);
    }
    /* another thread is writing one: after a final one the game is over, after a snapshot it is our turn */
    while (!__atomic_compare_exchange_n(&rep_owner, &none, me, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) { none = 0; Sleep(1); }
    if (chip_on) {                                        /* the chip stands still while the report is written */
        __atomic_fetch_add(&chip_hold, 1, __ATOMIC_SEQ_CST);
        for (int i = 0; i < 500 && __atomic_load_n(&chip_busy, __ATOMIC_SEQ_CST); i++) Sleep(1);
    }
    gx_save_screen();
    {
        unsigned long long fns = 0;
        for (size_t i = 0; i < sizeof g_seen; i++) fns += (unsigned long long)popcount8(g_seen[i]);
        wm_path_save(fns + 4 * (disc_new_bytes >> 20));  /* how far: functions run + 4 per MB of new content seen */
    }
    g_report = fopen(g_report_path, "w");
    out(g_snap ? "\n=============== native port still running (snapshot) ===============\n"
               : "\n=============== native port stopped ===============\n");
    va_list ap;
    va_start(ap, fmt);
    char reason[1024];
    vsnprintf(reason, sizeof reason, fmt, ap);
    va_end(ap);
    out("Why: %s\n", reason);
    if (!g_snap) ins_ended(reason);
    if (rep_for) crash_lines();
    if (g_pc) out("Last memory instruction: %08X (in the C files, search for /* %08X)\n", g_pc, g_pc);
    out("\n");
    if (g_ctx) {
        out("CPU registers:\n");
        for (int i = 0; i < 32; i++)
            out("  r%-2d %08X%s", i, g_ctx->r[i], (i % 4 == 3) ? "\n" : "");
        out("  lr  %08X  ctr %08X  msr %08X  cr %08X\n\n", g_ctx->lr, g_ctx->ctr, g_ctx->msr, CR_PACK(g_ctx));
        if ((g_pc & 0xFE000000u) == 0x80000000u && (g_pc & 0x01FFFFFFu) >= 0x40 && (g_pc & 0x01FFFFFFu) < MEM1_SIZE - 0x40) {
            out("Code around the last memory instruction (> marks it):\n");
            for (uint32_t a = g_pc - 0x30; a <= g_pc + 0x14; a += 4)
                out("  %s%08X  %08X\n", a == g_pc ? ">" : " ", a, MEM_READ32(a));
            out("\n");
        }
        out("Memory the registers point to:\n");
        uint32_t shown[32];
        int ns = 0;
        for (int i = 3; i < 32; i++) {
            uint32_t v = g_ctx->r[i] & ~3u, ph = v & 0x3FFFFFFFu;
            int ok = ((v >> 28) == 8 || (v >> 28) == 9) && ((ph >= 0x100 && ph + 32 <= MEM1_SIZE) ||
                     (ph >= 0x10000000u && ph + 32 <= 0x10000000u + MEM2_SIZE));
            int dup = 0;
            for (int k = 0; k < ns; k++) dup |= shown[k] == v;
            if (!ok || dup || ns >= 12) continue;
            shown[ns++] = v;
            out("  r%-2d %08X:", i, v);
            for (uint32_t k = 0; k < 32; k += 4) out(" %08X", MEM_READ32(v + k));
            out("\n");
        }
        out("\n");
    }

    unsigned long long seen = 0;
    for (size_t i = 0; i < sizeof g_seen; i++) seen += popcount8(g_seen[i]);
    out("Game functions that ran: %llu of %u (%.2f%%)\n", seen, g_func_count, 100.0 * seen / (g_func_count ? g_func_count : 1));
    out("Threads: %d, thread switches: %llu, interrupts: %llu (timer: %llu), video frames: %llu, slots of ended threads reused: %llu\n",
        g_fib_n, g_switches, g_irqs, dec_fires, vi_frames, g_fib_reused);
    out("Timer: came at most %.1f ms late; waits of over 20 s that ran to their very end: %llu\n", (double)dec_late_max / 60750.0, dec_long_n);
    if (unlock_on >= 0) out("Unlock everything for testing: %s%s%s%s%s%s%s\n", unlock_on ? "on" : "off", unlock_log[0][0] ? "; " : "", unlock_log[0],
                            unlock_log[1][0] ? "; " : "", unlock_log[1], unlock_log[2][0] ? "; " : "", unlock_log[2]);
    out("Disc: %llu reads, %llu bytes, %u reads outside the game's files, %llu MB of the disc seen\n", disc_reads, disc_bytes, disc_misses, disc_new_bytes >> 20);
    { int files, never = un_write(&files); if (files) out("Cut content: %d of the %d files were never read in any run so far (list: native_unused.txt)\n", never, files); }
    out("Bluetooth: %llu commands answered, %llu events delivered, %llu data packets in, %llu out\n",
        bt_cmds, bt_events, bt_acl_in, bt_acl_out);
    if (wm_hangups)
        out("           after the game's last hang-up: %llu commands from the game, %llu events read by it, "
            "controller asked to connect %llu times, game %s; controller answers that couldn't be sent: %llu\n",
            bt_cmds - wm_hang_cmds, bt_events - wm_hang_events, wm_conn_asks - wm_hang_asks,
            wm_scan ? "still listening for controllers" : "no longer listening for controllers", wm_replies_lost);
    char hang[80] = "";
    if (wm_hangups)
        snprintf(hang, sizeof hang, " (last: reason %02X, %.1f s before the stop)", wm_hang_reason,
                 (double)(tb_now() - wm_hang_at) / 60750000.0);
    {   /* who is which player (devices: 0-3 the Xbox-type slots, 4 PlayStation / Switch read directly, 5 keyboard and mouse) */
        static const char *const dn[6] = {"Xbox-type slot 1", "Xbox-type slot 2", "Xbox-type slot 3", "Xbox-type slot 4", "PlayStation / Switch", "keyboard and mouse"};
        const int a = ply_dev[0], b2 = ply_dev[1];
        wm_cur = 1;
        const int st2 = wm_state, md2 = wm_mode, ct2 = wm_cont, ir2 = wm_ir_on, vis2 = wm_ptr_vis, x2 = (int)(wm_ptr_x * 100.f), y2 = (int)(wm_ptr_y * 100.f), nk2 = ext_reg[0xF0] != 0xAA || !ext_nonzero_key || ext_tabs;
        const unsigned long long got2 = wm_out_reports;
        wm_cur = 0;
        out("Players: P1 %s, P2 %s (its remote: %s, %llu messages from the game, mode %02X%s, camera %s, pointer %s at %d/%d, Nunchuk %s); Xbox-type controllers plugged in:", a < 0 ? "nothing used yet" : dn[a], b2 < 0 ? "-" : dn[b2],
            st2 == 2 ? "connected" : st2 == 1 ? "asked to connect" : "not connected", got2,
            md2, ct2 ? " (continuous)" : "", ir2 ? "on" : "off", vis2 ? "shown" : "hidden", x2, y2, nk2 ? "OK" : "NOT understood");
        for (int d = 0; d < 4; d++) if (pad_x_mask >> d & 1) out(" slot %d", d + 1);
        out("%s; PlayStation / Switch read directly: %s; strikes that waited for the one before: %llu\n", pad_x_mask ? "" : " none", hid_there() ? "yes" : "no", wm_swings_late);
    }
    out("Controller: %s, data channel %s, mode %02X%s, %llu reports sent, %llu output reports from the game,\n"
        "            add-on: %s, set-up: %s\n"
        "            channel openings refused by the game: %llu, times the controller started over: %llu%s\n"
        "            hang-ups by the game: %llu%s, channels closed by the game: %llu, power-saving (sniff) mode answered: %llu\n"
        "            buttons pressed by you: %llu, buttons tried by itself: %llu, swings: %llu, held %s%s%s\n"
        "            controller: %s%s, %u reports read, Nunchuk swings: %llu, motion strikes %s; fights: %.0f s, menus in front of a 3D scene: %.0f s\n",
        wm_state == 2 ? "connected" : wm_state == 1 ? "asked to connect" : wm_scan ? "not connected yet" : "game isn't listening yet",
        wm_open(1) ? "open" : "not open", wm_mode, wm_cont ? " (continuous)" : "", wm_reports, wm_out_reports,
        wm_ext ? "plugged in" : "not plugged in",
        ext_reg[0xF0] == 0x55 ? "new style (plain data)" : ext_reg[0xF0] != 0xAA ? "not done by the game yet"
            : !ext_nonzero_key ? "old style, all-zero key"
            : ext_tabs ? "old style, game's key matched (tables found in the game's memory)"
            : enc_search == 0 ? "old style, game's key - its tables were NOT found in memory"
            : "old style, game's key - tables found but the key did NOT match (data will be garbage)",
        wm_refused, wm_relinks, sysconf_patched == 1 ? "; added it to the game's own settings file this run"
                  : sysconf_patched == 2 ? "; wrote a new settings file listing it" : "", wm_hangups, hang, wm_closes, wm_sniffs,
        wm_user_presses, wm_auto_presses, wm_swings, wm_pose_rest == 1 ? "upright" : wm_pose_rest == 2 ? "on its side" : "flat",
        wm_auto_worked[0] ? "\n            the game moved on after (in order): " : "", wm_auto_worked,
        pad_slot < 0 ? "none" : pad_slot < 4 ? "Xbox-type" : hid.kind == HP_DS5 ? "PlayStation 5" : hid.kind == HP_DS4 ? "PlayStation 4" : "Switch Pro",
        pad_slot == 4 ? hid.bt ? " by Bluetooth" : " by cable" : "", hid.reports, nc_swings, pad_motion ? "on" : "off", fight_s[0], fight_s[1]);
    out("Saber locks seen (frames): Blitz %llu, Shake %llu, Showdown %llu, Tactics %llu; gestures given by keys: %llu; button icons drawn: %llu; Wii pictures redrawn: %llu; \"Wii Remote\" in the text changed: %llu; saber pixels recoloured: %llu; controls: %s\n",
        lock_frames[1], lock_frames[2], lock_frames[3], lock_frames[4], gest_given, qte_icons_made, pc_made, txt_fixed, saber_px, bind_own ? "your own" : "as delivered");
    if (map_active) {
        int tried_n = 0, edges = 0;
        for (int i = 1; i < map_n; i++) for (int a = 0; a < MAP_A; a++) { tried_n += map_s[i].tries[a] > 0; edges += map_s[i].to[a] >= 0; }
        out("            map of the screens (native_map.txt): %d known, %d of them new in this run; %d buttons tried, %d lead somewhere; now on %d; fights reached: %d\n",
            map_n - 1, map_new, tried_n, edges, map_here, map_fights);
        map_changed = 1; map_save();
    }
    if (wm_path_n)
        out("            dead ends known: %d%s; saved path from an earlier run (native_path.txt): %d steps, %d replayed\n",
            wm_dead_n, wm_dead_added ? " (this run found a new one)" : "", wm_path_n, wm_path_done);
        if (wm_ulog_n) {                                  /* your own last presses: did the game react? */
            unsigned long long now_seen = seen_count();
            out("            your last presses (seconds in: button, new game functions until your next press):\n             ");
            for (int i = 0; i < wm_ulog_n; i++) {
                char nm[64];
                wm_ulog_name(wm_ulog[i].bits, nm, sizeof nm);
                unsigned long long nx = i + 1 < wm_ulog_n ? wm_ulog[i + 1].seen : now_seen;
                out(" %.0f: %s %+lld%s", wm_ulog[i].at, nm, (long long)(nx - wm_ulog[i].seen), i % 6 == 5 && i + 1 < wm_ulog_n ? "\n             " : ";");
            }
            out("\n");
        }
    for (int w = 0; w < 2; w++) {
        const WmSeq *q = w ? wm_seq : wm_seq_hung;
        unsigned qn = w ? wm_seq_n : wm_seq_hung_n;
        uint64_t q0 = w ? wm_seq_at : wm_seq_hung_at;
        if (!qn) continue;
        out("            first messages after %s (seconds after connecting):\n",
            w ? "the last connection" : "the connection the game hung up first");
        for (unsigned k = 0; k < qn; k++)
            if (q[k].from_game == 2)
                out("              %6.1f  game   Bluetooth chip command %02X%02X\n", (double)(q[k].t - q0) / 60750000.0, q[k].b[0], q[k].b[1]);
            else
                out("              %6.1f  %s %02X %02X %02X %02X %02X %02X\n", (double)(q[k].t - q0) / 60750000.0,
                    q[k].from_game ? "game  " : "controller", q[k].b[0], q[k].b[1], q[k].b[2], q[k].b[3], q[k].b[4], q[k].b[5]);
    }
    if (wm_quiet_samples) {
        out("            while a new connection was quiet (game sent the controller nothing for 3+ s, first 60 s%s):\n"
            "              %llu samples, interrupts switched off in %.0f%% of them; running most:",
            wm_quiet_frozen ? ", connection hung up first" : "", wm_quiet_samples,
            100.0 * (double)wm_quiet_ee_off / (double)wm_quiet_samples);
        for (int r = 0; r < 6; r++) {
            int best = -1;
            for (int i = 0; i < 128; i++) if (wm_quiet_fn[i].n && (best < 0 || wm_quiet_fn[i].n > wm_quiet_fn[best].n)) best = i;
            if (best < 0) break;
            out(" fn_%08X %.0f%%", wm_quiet_fn[best].fn, 100.0 * (double)wm_quiet_fn[best].n / (double)wm_quiet_samples);
            wm_quiet_fn[best].n = 0;
        }
        out("\n");
    }
    if (wm_path_migrated)
        out("            this run's path (with every press) replaced the old saved one, which couldn't be replayed exactly\n");
    out("            camera: clock %s, %s, mode %02X; speaker %s; reports with the pointer on the screen: %llu\n", wm_ir_clock ? "on" : "off",
        wm_ir_on ? "on" : "off", wm_ir_reg[0x33], wm_speaker ? "on" : "off", wm_ptr_reports);
    if (wm_log_n) {
        out("  last messages from the game to the controller (oldest first, seconds before the stop):\n");
        uint64_t end = tb_now();
        for (unsigned i = 0; i < wm_log_n; i++) {
            out("    -%6.2f s  report %02X:", (double)(end - wm_log_t[i]) / 60750000.0, wm_log[i][0]);
            for (int j = 1; j < 8; j++) out(" %02X", wm_log[i][j]);
            out("\n");
        }
    }
    out("Audio: %llu DSP programs started, %llu audio frames answered, %llu audio buffers played\n",
        dsp_tasks, dsp_lists, aid_buffers);
    out("       sound mixer: %llu lists (%s style), %llu voice turns, %llu unreadable voice records;\n"
        "       speakers: %s, %llu pieces sent, %llu sound frames skipped (game ahead of the speakers), %llu times the sound ran dry (cushion now %d ms);\n"
        "       controller speaker: %s, %s, %u per second, volume %u, %llu sound pieces from the game\n",
        ax_lists, ax_style < 0 ? "unknown" : ax_style ? "older" : "newer", ax_voices, ax_bad,
        aud_state == 1 ? "open" : aud_state < 0 ? "no sound device" : "not used yet", aud_pieces, aud_dropped, aud_gaps, aud_cushion * 20,
        wm_speaker ? (wm_spk_mute ? "on but muted" : "on") : "off", wm_spk_reg[2] == 0x40 ? "8-bit" : "4-bit ADPCM", spk_rate(),
        wm_spk_reg[5], spk_pieces);
    if (dsp_seen_n) {
        out("  mail the game sent the DSP:");
        for (unsigned i = 0; i < dsp_seen_n; i++) out("%s%08X", i % 8 ? " " : "\n    ", dsp_seen[i]);
        out("\n");
    }
    out("\n");
    {   /* the OS's own list of threads */
        static const char *st[] = {"?", "ready", "running", "?", "waiting", "?", "?", "?", "ended"};
        uint32_t th = MEM_READ32(0x800000DCu), cur = MEM_READ32(0x800000E4u);
        int n = 0;
        while (n < 32 && (th & 0xFE000000u) == 0x80000000u && (th & 0x01FFFFFFu) < MEM1_SIZE - 0x310u) {
            if (!n++) out("Game threads (the OS's own list):\n");
            uint16_t s = MEM_READ16(th + 0x2C8);
            out("  %08X  %-7s priority %2d  paused at %08X, called from %08X%s\n", th, s <= 8 ? st[s] : "?",
                (int)MEM_READ32(th + 0x2D0), MEM_READ32(th + 0x198), MEM_READ32(th + 0x84), th == cur ? "  (current)" : "");
            {                                             /* its stack, and the OS's mark at the far end */
                uint32_t hi = MEM_READ32(th + 0x304), lo = MEM_READ32(th + 0x308);
                if (ram_ok(lo, 4)) out("            stack %08X-%08X, last saved at %08X, end mark %s\n", lo, hi, MEM_READ32(th + 4),
                                       MEM_READ32(lo) == 0xDEADBABEu ? "fine" : "OVERWRITTEN");
            }
            if (th != cur) {                              /* who called whom: the stack's chain of return addresses */
                uint32_t sp = MEM_READ32(th + 4);
                out("            callers:");
                for (int k = 0; k < 10 && ram_ok(sp, 8); k++) {
                    uint32_t next = MEM_READ32(sp);
                    if (next <= sp || !ram_ok(next, 8)) break;
                    out(" %08X", MEM_READ32(next + 4));
                    sp = next;
                }
                out("\n");
                uint32_t q = MEM_READ32(th + 0x2DC);          /* the queue it sleeps on */
                if (s == 4 && ram_ok(q - 8, 32)) {
                    out("            sleeps on queue %08X; words from %08X:", q, q - 8);
                    for (int k = 0; k < 8; k++) out(" %08X", MEM_READ32(q - 8 + 4 * (uint32_t)k));
                    out("\n");
                }
            }
            th = MEM_READ32(th + 0x2FC);
        }
        if (n) out("\n");
    }
    if (ios_log_n) {
        out("IOS requests the game made (first %u kinds):\n", ios_log_n);
        for (unsigned i = 0; i < ios_log_n; i++) out("  %6u x  %s\n", ios_log[i].count, ios_log[i].what);
        out("\n");
    }

    if (idle_watch) {
        out("WHILE IT WAITED (the last 15 seconds) the game kept doing this:\n");
        unsigned long long total = 0;
        for (int i = 0; i < 256; i++) total += idle_fn[i].n;
        out("  functions it kept running (share of samples):\n");
        for (int k = 0; k < 16; k++) {
            int best = -1;
            for (int i = 0; i < 256; i++) if (idle_fn[i].n && (best < 0 || idle_fn[i].n > idle_fn[best].n)) best = i;
            if (best < 0) break;
            out("    fn_%08X  %5.1f%%\n", idle_fn[best].fn, 100.0 * (double)idle_fn[best].n / (double)(total ? total : 1));
            idle_fn[best].n = 0;
        }
        out("  hardware it kept using:\n");
        for (unsigned i = 0; i < hw_used; i++) {
            unsigned j = hw_order[i];
            unsigned long long r = hw[j].reads - idle_hw_r[j], w = hw[j].writes - idle_hw_w[j];
            if (r || w) out("    %08X  reads %-9llu writes %-9llu %s\n", hw[j].addr, r, w, hw_block(hw[j].addr));
        }
        out("  IOS requests it kept making:\n");
        for (unsigned i = 0; i < ios_log_n; i++)
            if (ios_log[i].count != idle_ios[i]) out("    %6llu x  %s\n", ios_log[i].count - idle_ios[i], ios_log[i].what);
        out("\n");
    }
    sp_report();
    out("Last functions called (newest first; the stack pointer each one started with):\n");
    trace_lines(g_trace, g_trace_sp, g_trace_pos, TRACE_N, 48);

    out("\nHardware the game used (%u registers), in the order it first used them:\n", hw_used);
    for (unsigned i = 0; i < hw_used; i++) {
        HwReg *r = &hw[hw_order[i]];
        out("  %08X  reads %-10llu writes %-10llu %s\n", r->addr, r->reads, r->writes, hw_block(r->addr));
    }
    uart_flush();
    if (game_line_count) {
        out("\nLast messages the game printed:\n");
        unsigned first = game_line_count > GAME_LINES ? game_line_count - GAME_LINES : 0;
        for (unsigned i = first; i < game_line_count; i++) out("  %s\n", game_lines[i % GAME_LINES]);
    }
    if (gx_fifo_bytes)
        out("\nGraphics: %llu bytes of commands, %llu draws, %llu display lists, %llu 'done' signals,\n"
            "          %llu tokens, %llu frames finished%s\n"
            "          FIFO: chip read %llu blocks, %u bytes waiting, breakpoint reached %llu times,\n"
            "          control %04X, status %04X\n"
            "          ring %08X-%08X, chip reads at %08X, writes at %08X, CPU pipe at %08X\n",
            gx_fifo_bytes, gx_draws, gx_dlists, gx_done, gx_tokens, gx_frames,
            gx_unknown || gx_lost ? " - some bytes not understood" : "",
            cp_blocks, cp_dist, cp_bp_hits, cp_ctrl, cp_status(), cp_base, cp_end, cp_rptr, cp_wptr, pi_fifo_wptr);
    if (cp_owed_n) out("          ring emptied by the game %u times with commands still unread: read them first (%llu bytes)\n", cp_owed_n, cp_owed_bytes);
    if (gx_fifo_bytes) {
        static const char *tf[16] = {"I4", "I8", "IA4", "IA8", "RGB565", "RGB5A3", "RGBA8", "?7", "C4", "C8", "C14X2", "?11", "?12", "?13", "CMPR", "?15"};
        double lit; unsigned ncol;
        gx_picture_stats(&lit, &ncol);
        out("Picture: %llu triangles, %llu pixels drawn, %llu pictures shown%s, %llu skipped to keep full speed;\n"
            "         drawing took %.1f ms per picture (%d helper threads)\n",
            gx_tris, gx_pixels, gx_presents, gx_hwnd ? " in the window" : "", gx_skipped,
            gx_presents ? (double)gx_render_us / 1000.0 / (double)gx_presents : 0.0, gx_nw);
        out("         cut at the nearest or farthest distance: %llu triangles; very wide ones cut to size: %llu; distance limits %s\n",
            gx_cut_near, gx_cut_wide, xf_reg[5] & 1 ? "switched off by the game" : "on");
        out("         last picture %dx%d: %.0f%% not black, %u different colours (saved as native_screen.bmp)\n",
            gx_shown_w, gx_shown_h, lit, ncol);
        out("         texture formats used:");
        for (int i = 0; i < 16; i++) if (gx_tex_fmts >> i & 1) out(" %s", tf[i]);
        out("; copies into textures: %llu; lines/points drawn: %llu\n", gx_tex_copies, gx_lines);
        if (gx_pack_state == 2)
            out("         texture pack (LightsaberDuelsPC_textures): %llu of your pictures used, %llu game pictures saved to dump\n",
                gx_pack_used, gx_pack_dumped);
        if (gx_mix_nlast) {
            out("         how the last picture was mixed (each set-up: draws, points; stages colour/alpha; order, blend, ksel;\n"
                "         light channel colour/alpha, material, ambient; dst-alpha, pixel format):\n");
            for (int i = 0; i < gx_mix_nlast; i++) {
                const GxMix *m = &gx_mix_last[i];
                int nst = (int)((m->k[0] >> 10) & 15) + 1;
                out("           %4u draws %6u pts, gen %06X:", m->draws, m->verts, m->k[0] & 0xFFFFFFu);
                for (int s2 = 0; s2 < 4 && s2 < nst; s2++) out(" st%d %06X/%06X", s2, m->k[1 + 2 * s2] & 0xFFFFFFu, m->k[2 + 2 * s2] & 0xFFFFFFu);
                if (nst > 4) out(" (+%d more)", nst - 4);
                out("\n             order %06X blend %06X ksel %06X | chan %X/%X mat %08X amb %08X | dstalpha %06X fmt %X\n",
                    m->k[9] & 0xFFFFFFu, m->k[10] & 0xFFFFFFu, m->k[11] & 0xFFFFFFu, m->k[12], m->k[13], m->k[14], m->k[15],
                    m->k[16] & 0xFFFFFFu, m->k[17] & 7);
                uint32_t used = 0;                        /* which maps the stages read */
                for (int s2 = 0; s2 < nst && s2 < 4; s2++) {
                    uint32_t o = (s2 < 2 ? m->k[9] : bp_reg[0x29]) >> (s2 & 1 ? 12 : 0);
                    if ((o >> 6) & 1) used |= 1u << (o & 7);
                }
                for (int t2 = 0; t2 < 4; t2++) {
                    if (!(used >> t2 & 1)) continue;
                    uint32_t i0 = m->tex[t2][0], tw = (i0 & 0x3FF) + 1, th = ((i0 >> 10) & 0x3FF) + 1, tf2 = (i0 >> 20) & 15;
                    uint32_t ta = (m->tex[t2][1] & 0xFFFFFFu) << 5;
                    out("             map %d: %ux%u %s at %08X", t2, tw, th, tf[tf2], ta);
                    int own; const uint8_t *q = (tf2 == 1) ? gx_tex_mem(ta, tw * th, &own) : NULL;
                    if (q) {                              /* one byte a pixel: how bright, darkest, brightest */
                        unsigned long long sum = 0; unsigned lo = 255, hi = 0, n = tw * th;
                        for (uint32_t i = 0; i < n; i++) { sum += q[i]; if (q[i] < lo) lo = q[i]; if (q[i] > hi) hi = q[i]; }
                        out(": average %.1f, darkest %u, brightest %u", (double)sum / n, lo, hi);
                    }
                    out("\n");
                }
            }
        }
        out("          breakpoints set (newest last):");
        for (unsigned i = cp_bp_log_n > 8 ? cp_bp_log_n - 8 : 0; i < cp_bp_log_n; i++) out(" %08X", cp_bp_log[i & 7]);
        out("\n");
        if (cp_dist && gx_mem_ok(cp_rptr)) {
            out("          waiting bytes:");
            for (uint32_t k = 0; k < 64 && k < cp_dist; k++) out("%s%02X", k % 32 ? " " : "\n            ", MEM_READ8((cp_rptr | 0x80000000u) + k));
            out("\n");
        }
    }
    out("Graphics card: %s%s\n", gpu_note, gpu_have ? gpu_want ? " (it draws the game)" : " (ready, but switched off with F8)" : "");
    if (gpu_pics) out("  %llu pictures at %d x %d, %.1f ms each to hand them over + %.1f ms until they were back; %llu textures made, %llu MB on the card; copies used in an odd way: %llu not known, %llu other size, %llu other format, %llu with colour table, %llu without room\n",
                      gpu_pics, EFB_W * gpu_fine, EFB_H * gpu_fine, (double)gpu_us / 1000.0 / (double)gpu_pics, (double)gpu_wait_us / 1000.0 / (double)gpu_pics, gpu_made, gpu_bytes >> 20, gpu_odd[0], gpu_odd[1], gpu_odd[2], gpu_odd[3], gpu_odd[4]);
    out("MagnaGuard test (F6): %s; chosen %d;", ins_can ? "possible" : "not possible with this disc", ins_mode);
    for (int k = 0; k < ins_cosn; k++) out(" %s: %s, last loaded with %d%s", ins_cos[k].name, ins_cos[k].can == 2 ? "body and moves" : "body only", ins_cos[k].now, k + 1 < ins_cosn ? "," : "");
    out("\n");
    out("Picture shape: the game's camera looks %.2f times as wide as high (4:3 is 1.33, 16:9 is 1.78); triangles seen: %u for 4:3, %u for 16:9, %u flat or small; shown as %s%s\n",
        shape_ratio, shape_tris[0], shape_tris[1], shape_tris[2], (shape_mode ? shape_mode == 2 : shape_wide) ? "16:9" : "4:3", shape_mode ? " (chosen with F7)" : "");
    if (pic_n) out("Window: %llu pictures smoothed and enlarged (%s now), %.1f ms each on their own thread; %llu came too fast to be shown; size %d x %d\n",
                   pic_n, pic_nice ? "on" : "off", (double)pic_us / 1000.0 / (double)pic_n, pic_late, gx_pic_w, gx_pic_h);
    spd_report();
    out("\nReport saved to %s\n", g_report_path);
    if (g_report) fclose(g_report);
    g_report = NULL;
    if (g_snap) { chip_free(); __atomic_store_n(&rep_owner, 0, __ATOMIC_SEQ_CST); return; }   /* a snapshot: play on */
    fflush(stdout);
    if (rep_for) _exit(g_exit_code);                      /* after a crash: no tidying up */
    gpu_ended_well();
    exit(g_exit_code);
}

void rt_unimplemented(CPUContext *ctx, uint32_t pc, uint32_t word, const char *what)
{
    (void)ctx;
    rt_stop("reached an instruction that isn't translated yet at %08X (%08X): %s", pc, word, what);
}

/* ------------------------------------------------------------ loaded code
   Games load more code from the disc while they run (modules). It isn't in
   main.dol, so it can't be translated ahead of time. When the game jumps into
   it, the runtime saves that code to native_modules\<address>_<checksum>.bin;
   the launcher translates it like main.dol and rebuilds. */
static char g_modules_dir[1024] = "native_modules";

static int ram_ok(uint32_t a, uint32_t n)
{
    uint32_t ph = a & 0x3FFFFFFFu;
    if ((a >> 28) != 8 && (a >> 28) != 9) return 0;
    return (ph + n <= MEM1_SIZE && ph + n >= ph) || (ph >= 0x10000000u && ph + n <= 0x10000000u + MEM2_SIZE);
}

static uint32_t crc32_ram(uint32_t a, uint32_t n)
{
    uint32_t c = 0xFFFFFFFFu;
    for (uint32_t i = 0; i < n; i++) {
        c ^= MEM_READ8(a + i);
        for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & (0u - (c & 1)));
    }
    return ~c;
}

static int in_dol_text(uint32_t a)
{
    for (unsigned i = 0; i < g_text_n; i++) if (a >= g_text[i][0] && a < g_text[i][1]) return 1;
    return 0;
}

/* Where the loaded code around addr starts and ends. First the OS's own list
   of loaded modules (OSLink); otherwise, the stretch of memory with no long
   run of zeros around it. */
static void module_bounds(uint32_t addr, uint32_t *lo, uint32_t *hi)
{
    uint32_t m = MEM_READ32(0x800030C8u);
    for (int n = 0; n < 64 && ram_ok(m, 0x20); n++) {
        uint32_t count = MEM_READ32(m + 0xC), info = MEM_READ32(m + 0x10);
        if (info && !(info & 0x80000000u)) info += m;
        for (uint32_t i = 0; count <= 32 && ram_ok(info, 8 * count) && i < count; i++) {
            uint32_t off = MEM_READ32(info + 8 * i), size = MEM_READ32(info + 8 * i + 4);
            uint32_t start = off & ~3u;
            if (start && !(start & 0x80000000u)) start += m;
            if ((off & 1) && size && addr >= start && addr < start + size && ram_ok(start, size)) {
                *lo = start; *hi = start + size;
                return;
            }
        }
        m = MEM_READ32(m + 4);
    }
    uint32_t a = addr & ~31u, b = (addr & ~31u) + 32;
    while (addr - a < (1u << 20) && ram_ok(a - 256, 256)) {
        int zero = 1;
        for (uint32_t k = 0; k < 256 && zero; k += 4) zero = MEM_READ32(a - 256 + k) == 0;
        if (zero) break;
        a -= 32;
    }
    while (b - addr < (2u << 20) && ram_ok(b, 256)) {
        int zero = 1;
        for (uint32_t k = 0; k < 256 && zero; k += 4) zero = MEM_READ32(b + k) == 0;
        if (zero) break;
        b += 32;
    }
    *lo = a; *hi = b;
}

/* 1 if a saved module already holds exactly this code at addr. */
static int module_saved(uint32_t addr)
{
    char pat[1100], path[1200];
    snprintf(pat, sizeof pat, "%s/*.bin", g_modules_dir);
    struct _finddata_t fd;
    intptr_t h = _findfirst(pat, &fd);
    int found = 0;
    if (h == -1) return 0;
    do {
        unsigned start, crc;
        if (sscanf(fd.name, "%8X_%8X.bin", &start, &crc) != 2 || addr < start || addr + 32 > start + (uint32_t)fd.size) continue;
        snprintf(path, sizeof path, "%s/%s", g_modules_dir, fd.name);
        FILE *f = fopen(path, "rb");
        if (!f) continue;
        uint8_t b[32];
        fseek(f, (long)(addr - start), SEEK_SET);
        if (fread(b, 1, 32, f) == 32) {
            found = 1;
            for (int i = 0; i < 32 && found; i++) found = b[i] == MEM_READ8(addr + (uint32_t)i);
        }
        fclose(f);
    } while (!found && !_findnext(h, &fd));
    _findclose(h);
    return found;
}

static const char *module_save(uint32_t addr)
{
    static char msg[300];
    if (in_dol_text(addr) || !ram_ok(addr, 32)) return "";
    if (module_saved(addr)) return "\nIt is inside code the game loaded while running, which is already saved.";
    uint32_t lo, hi;
    module_bounds(addr, &lo, &hi);
    uint32_t crc = crc32_ram(lo, hi - lo);
    _mkdir(g_modules_dir);
    char path[1200];
    snprintf(path, sizeof path, "%s/%08X_%08X.bin", g_modules_dir, lo, crc);
    FILE *f = fopen(path, "wb");
    if (!f) return "\nIt is inside code the game loaded while running, but saving that code failed.";
    for (uint32_t a = lo; a < hi; a++) fputc(MEM_READ8(a), f);
    fclose(f);
    snprintf(msg, sizeof msg, "\nIt is inside code the game loaded from the disc while running (%u KB at %08X).\n"
             "That code was saved to native_modules; the launcher translates it too.", (hi - lo) / 1024, lo);
    return msg;
}

void rt_missing_function(CPUContext *ctx, uint32_t addr)
{
    (void)ctx;
    const char *mod = module_save(addr);
    g_exit_code = LEARN_CODE;                         /* the launcher: build it in and start again */
    FILE *f = fopen(g_learned_path, "a");          /* the launcher adds these and rebuilds */
    if (f) { fprintf(f, "%08X\n", addr); fclose(f); }
    uint32_t before = (addr & 0x80000000u) && !IS_HW(addr - 4) ? MEM_READ32(addr - 4) : 0;
    int after_call = (before >> 26) == 18 && (before & 1);
    rt_stop("the game jumped to %08X, which isn't a known function start.\n"
            "It was saved to native_learned.txt; the launcher adds it and rebuilds by itself.%s%s", addr,
            after_call ? "\nThat address comes right after a call, so it is a return point: the game\n"
                         "switched threads or jumped back to a saved spot (threads milestone)." : "", mod);
}

/* ---- The program itself crashed on this PC (bad memory access and so on): write the report all the same. */
static uint32_t crash_code;
static uintptr_t crash_at, crash_info[2];
static void *crash_stack[40];
static int crash_n;
static const char *crash_thread;
static char *g_exe_base;
uint32_t rt_nearest_function(const void *at, uintptr_t *off);
static void crash_where(const void *at)                  /* which part of the program is this? */
{
#define CW(f) { #f, (const char *)(uintptr_t)f }
    static const struct { const char *name, *at; } part[] = { CW(chip_step), CW(gx_feed), CW(gx_tri), CW(gx_tri_front), CW(gx_texel), CW(gx_worker),
        CW(gx_present), CW(gx_copy), CW(aud_thread), CW(in_thread), CW(spd_thread), CW(timers_update), CW(rt_hw_read), CW(rt_hw_write),
        CW(rt_far_read), CW(rt_far_write), CW(call_indirect), CW(rt_stop), CW(disc_read), CW(chip_thread), CW(fiber_main) };
    const char *a = at;
    uintptr_t off = 0, best = ~(uintptr_t)0;
    uint32_t fn = rt_nearest_function(at, &off);
    const char *nm = NULL;
    for (size_t i = 0; i < sizeof part / sizeof *part; i++)
        if (a >= part[i].at && (uintptr_t)(a - part[i].at) < best) { best = (uintptr_t)(a - part[i].at); nm = part[i].name; }
    if (g_exe_base && a >= g_exe_base && a < g_exe_base + g_exe_size) {
        out("exe+%llX", (unsigned long long)(a - g_exe_base));
        if (fn && off < best) out(" (game function %08X +%llX)", fn, (unsigned long long)off);
        else if (nm) out(" (runtime, at or after %s +%llX)", nm, (unsigned long long)best);
    } else out("%p (a part of Windows or a driver)", at);
}
static void crash_lines(void)
{
    out("Crash in: %s; at ", crash_thread);
    crash_where((void *)crash_at);
    out("\nWay there (newest first):\n");
    for (int i = 0; i < crash_n; i++) { out("    "); crash_where(crash_stack[i]); out("\n"); }
}
static unsigned long crash_tid;
static unsigned long __stdcall crash_writer(void *arg)
{
    (void)arg;
    rep_for = crash_tid;
    const char *what = crash_code == 0xC0000005u ? "bad memory access" : crash_code == 0xC00000FDu ? "stack full" :
                       crash_code == 0xC0000094u ? "division by zero" : crash_code == 0xC000001Du ? "instruction this PC doesn't know" : "crash";
    if (crash_code == 0xC0000005u)
        rt_stop("the program crashed on this PC: %s (%08X), it tried to %s address %llX", what, crash_code,
                crash_info[0] == 1 ? "write" : crash_info[0] == 8 ? "run" : "read", (unsigned long long)crash_info[1]);
    rt_stop("the program crashed on this PC: %s (%08X)", what, crash_code);
    return 0;
}
static void crash_now(const uint32_t *rec)
{
    static int once;
    if (!__atomic_exchange_n(&once, 1, __ATOMIC_SEQ_CST)) {
        crash_tid = GetCurrentThreadId();
        crash_thread = thr_name;
        crash_code = rec[0];
        memcpy(&crash_at, rec + 4, 8);
        if (rec[6] >= 2) memcpy(crash_info, rec + 8, 16);
        if (crash_code != 0xC00000FDu) crash_n = RtlCaptureStackBackTrace(0, 40, crash_stack, NULL);
        CreateThread(NULL, 0, crash_writer, NULL, 0, NULL);
        for (int i = 0; i < 200; i++) Sleep(100);         /* the writer ends the program; if it can't, the watcher tells */
        TerminateProcess(GetCurrentProcess(), crash_code);
    }
    for (;;) Sleep(1000);
}
static long __stdcall crash_first(void **ep)              /* a crash inside this program: nothing here handles one */
{
    const uint32_t *rec = ep[0];
    char *at;
    memcpy(&at, rec + 4, 8);
    uint32_t c = rec[0];
    if ((c == 0xC0000005u || c == 0xC00000FDu || c == 0xC0000094u || c == 0xC0000095u || c == 0xC000001Du || c == 0xC0000096u || c == 0xC0000006u) &&
        at >= g_exe_base && at < g_exe_base + g_exe_size) crash_now(rec);
    return 0;
}
static long __stdcall crash_last(void **ep) { crash_now(ep[0]); return 0; }   /* one elsewhere that nobody took care of */
static void crash_init(void)
{
    g_exe_base = (char *)GetModuleHandleA(NULL);
    uint32_t pe;
    memcpy(&pe, g_exe_base + 0x3C, 4);
    memcpy(&g_exe_size, g_exe_base + pe + 24 + 56, 4);
    AddVectoredExceptionHandler(0, crash_first);
    SetUnhandledExceptionFilter(crash_last);
}

static void on_ctrl_c(int sig) { (void)sig; rt_stop("stopped with Ctrl+C"); }

/* ------------------------------------------------------------ loading */

static uint8_t *read_file(const char *path, size_t *size)
{
    FILE *f = fopen(path, "rb");
    if (!f) return NULL;
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    fseek(f, 0, SEEK_SET);
    uint8_t *buf = malloc((size_t)n);
    if (!buf || fread(buf, 1, (size_t)n, f) != (size_t)n) { fclose(f); free(buf); return NULL; }
    fclose(f);
    *size = (size_t)n;
    return buf;
}

static uint32_t be32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

static int load_dol(const char *path)
{
    size_t n;
    uint8_t *d = read_file(path, &n);
    if (!d || n < 0x100) return 0;
    for (int i = 0; i < 18; i++) {
        uint32_t off = be32(d + i * 4), addr = be32(d + 0x48 + i * 4), size = be32(d + 0x90 + i * 4);
        if (!size) continue;
        if (off + size > n || (addr & 0x3FFFFFFFu) + size > MEM1_SIZE) { free(d); return 0; }
        memcpy(mem_ptr(addr), d + off, size);
    }
    free(d);
    return 1;
}

static void set_low_memory(const char *dir)
{
    /* What the Wii's boot process (system menu + apploader) leaves at the
       start of memory, with the values Dolphin uses for a Wii game. */
    char path[1100];
    size_t n;
    snprintf(path, sizeof path, "%s/sys/boot.bin", dir);
    uint8_t *boot = read_file(path, &n);
    if (boot && n >= 0x20) memcpy(mem1, boot, 0x20);   /* game ID, disc number, version */
    free(boot);
    static const uint32_t words[][2] = {
        {0x80000020u, 0x0D15EA5Eu},  /* booted normally */
        {0x80000024u, 0x00000001u},
        {0x80000028u, MEM1_SIZE},    /* MEM1 size */
        {0x8000002Cu, 0x00000023u},  /* console type: retail Wii */
        {0x80000030u, 0x00000000u},  /* MEM1 arena low (the game works it out) */
        {0x80000034u, 0x817FEC60u},  /* MEM1 arena high */
        {0x800000F0u, MEM1_SIZE},    /* simulated memory size */
        {0x800000F8u, 0x0E7BE2C0u},  /* bus speed: 243 MHz */
        {0x800000FCu, 0x2B73A840u},  /* CPU speed: 729 MHz */
        {0x800030D8u, 0xFFFFFFFFu},
        {0x80003100u, MEM1_SIZE},    /* MEM1 physical / simulated size */
        {0x80003104u, MEM1_SIZE},
        {0x80003110u, 0x8179D500u},
        {0x80003118u, MEM2_SIZE},    /* MEM2 physical / simulated size */
        {0x8000311Cu, MEM2_SIZE},
        {0x80003120u, 0x93400000u},  /* MEM2 end */
        {0x80003124u, 0x90000800u},  /* MEM2 arena low  (usable by the game) */
        {0x80003128u, 0x933E0000u},  /* MEM2 arena high */
        {0x80003130u, 0x933E0000u},  /* IOS's own area in MEM2 */
        {0x80003134u, 0x93400000u},
        {0x80003138u, 0x00000011u},  /* Hollywood chip version */
        {0x80003140u, 0x00090204u},  /* IOS version */
        {0x80003144u, 0x00062507u},  /* IOS build date */
        {0x80003158u, 0x0000FF16u},  /* memory vendor code */
        {0x80003184u, 0x80000000u},  /* where the game ID is */
        {0x80003188u, 0x00090204u},  /* IOS version the game expects */
    };
    for (size_t i = 0; i < sizeof words / sizeof words[0]; i++) MEM_WRITE32(words[i][0], words[i][1]);
    MEM_WRITE8(0x8000315Cu, 0x80);
    MEM_WRITE16(0x8000315Eu, 0x0113);  /* apploader version */
    memcpy(mem1 + 0x3180, mem1, 4);    /* game ID again */

    /* The disc's file table, where the apploader puts it: just under the arena
       top, which then moves down below it. The game's disc code reads it. */
    snprintf(path, sizeof path, "%s/sys/fst.bin", dir);
    uint8_t *fst = read_file(path, &n);
    if (fst && n < 0x100000) {
        uint32_t at = (0x817FEC60u - (uint32_t)n) & ~31u;
        memcpy(mem_ptr(at), fst, n);
        MEM_WRITE32(0x80000038u, at);         /* file table address */
        MEM_WRITE32(0x8000003Cu, (uint32_t)n); /* file table size */
        MEM_WRITE32(0x80000034u, at);         /* arena now ends below it */
        printf("Disc file table: %zu bytes at %08X\n", n, at);
    }
    free(fst);
}

int main(int argc, char **argv)
{
    int code;
    if (fresh_watch(&code)) return code;
    char exe_dir[1024] = ".", dir[1024], dol[1100];
    const char *slash = strrchr(argv[0], '\\');
    if (!slash) slash = strrchr(argv[0], '/');
    if (slash) snprintf(exe_dir, sizeof exe_dir, "%.*s", (int)(slash - argv[0]), argv[0]);
    snprintf(dir, sizeof dir, "%s", argc > 1 ? argv[1] : exe_dir);
    snprintf(dol, sizeof dol, "%s/sys/main.dol", dir);
    FILE *probe = fopen(dol, "rb");
    if (!probe) {
        snprintf(dir, sizeof dir, "%s/DATA", argc > 1 ? argv[1] : exe_dir);
        snprintf(dol, sizeof dol, "%s/sys/main.dol", dir);
    } else fclose(probe);
    snprintf(g_report_path, sizeof g_report_path, "%s/native_report.txt", exe_dir);
    snprintf(g_update_path, sizeof g_update_path, "%s/LightsaberDuelsPC_update/dol2c.py", exe_dir);
    g_started = time(NULL);
    crash_init();
    snprintf(g_learned_path, sizeof g_learned_path, "%s/native_learned.txt", exe_dir);
    snprintf(g_modules_dir, sizeof g_modules_dir, "%s/native_modules", exe_dir);

    printf("Native port: loading %s\n", dol);
    if (!load_dol(dol)) { printf("Couldn't load %s. Put this exe next to the DATA folder.\n", dol); return 1; }
    set_low_memory(dir);
    sram_init();
    disc_init(dir);
    if (disc_n) CreateThread(NULL, 0, nm_thread, NULL, 0, NULL);
    if (disc_n) CreateThread(NULL, 0, sc_thread, NULL, 0, NULL);
    if (disc_n) CreateThread(NULL, 0, ins_thread, NULL, 0, NULL);
    nand_init(dir);
    input_init();
    CreateThread(NULL, 0, in_thread, NULL, 0, NULL);      /* keys, mouse and controller */
    for (wm_cur = 0; wm_cur < WM_DEVS; wm_cur++) ext_init();   /* each remote's Nunchuk */
    wm_cur = 0;
    gx_show = 1;                /* the picture goes into a window */
    const char *shape = getenv("LSD_SHAPE");              /* the picture shape chosen in the start menu */
    if (shape && shape[0] >= '0' && shape[0] <= '2') shape_mode = shape[0] - '0';
    gx_threads_init();          /* drawn on helper threads */
    if (gx_nw) CreateThread(NULL, 0, gpu_init_thread, NULL, 0, NULL);   /* ... or by the graphics card, once it is ready */
    chip_init();                /* its commands are read on another one */
    signal(SIGINT, on_ctrl_c);

    static CPUContext ctx;
    g_ctx = &ctx;
    ctx.msr = 0x00002030u;      /* floating point on, memory mapping on */
    ctx.r[1] = 0x816FFFF0u;     /* a stack until the game sets its own */
    printf("Running the game's code from %08X (Ctrl+C stops and writes the report)\n\n", g_entry_point);
    call_indirect(&ctx, g_entry_point);
    rt_stop("the game's start function returned, which a real game never does");
    return 0;
}
"""

# ------------------------------------------------------------------ command line

def main(argv=None):
    ap = argparse.ArgumentParser(description="Translate a Wii/GameCube main.dol into C.")
    ap.add_argument("dol", help="path to main.dol")
    ap.add_argument("-o", "--out", help="folder to write the C files into")
    args = ap.parse_args(argv)
    try:
        with open(args.dol, "rb") as fh:
            dol = Dol(fh.read())
    except (OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print_info(dol)
    if args.out:
        write_output(dol, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
