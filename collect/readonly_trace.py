#!/usr/bin/env python3
"""Read-only observation harness for the two-head fixture (lab-01.elf).

What is read-only here
----------------------
The fixture's code and data are never modified.  There is no int3 patching,
no LD_PRELOAD, no POKETEXT/POKEDATA.  The only ptrace writes are to the
tracee's debug registers DR0-DR7, which live in the ptrace-private
`struct user` area rather than in the process's mapped image.  Memory is only
read with PEEKDATA (or, equivalently, /proc); nothing is stored back.

Observation points (all four debug registers; ET_EXEC base is fixed):
  DR0  0x401610  emit()        entry: station/phase/local_id/epoch/action/sample
  DR1  0x401580  transfer()    entry: fd, direction, 4-byte pipe value
  DR2  0x404090  watch write, 8 bytes: whole `current` slot right after its
                second half-store (so all six fields are fresh)
  DR3  0x401264  first insn after waitpid(): parent's raw child status

The fixture overwrites its single `current` record on every emit.  Every
event is therefore written to an append-only log at trap time; the log never
replaces an earlier line, so a late (slower) head cannot erase what the other
head recorded first.

Usage:   python3 -I readonly_trace.py <elf> [mode]
Output:  EV lines on stdout (one per observed event), then STDOUT <terminal>.
"""
import ctypes
import ctypes.util
import errno
import os
import sys
import tempfile
import time

libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
libc.ptrace.restype = ctypes.c_long

PTRACE_TRACEME = 0
PTRACE_PEEKDATA = 2
PTRACE_PEEKUSER = 3
PTRACE_POKEUSER = 6
PTRACE_GETREGS = 12
PTRACE_CONT = 7
PTRACE_SETOPTIONS = 0x4200
PTRACE_GETEVENTMSG = 0x4201

O_TRACEFORK = 0x2
O_TRACEEXIT = 0x40
EV_FORK = 1
EV_EXIT = 6
SIGTRAP = 5
SIGSTOP = 19

# struct user offsets (struct user is 912 bytes; u_debugreg at 848)
DR = 848
DR6 = DR + 6 * 8
DR7 = DR + 7 * 8

EMIT = 0x401610
TRANSFER = 0x401580
SLOT_NEXT = 0x401649       # instruction after the 8-byte store to current+0x10
WAITRET = 0x401264
CURRENT = 0x404080

# DR7: L0..L3/G0..G3 (bits 0-7) enabled; DR2 = 8-byte write watch
# (RW2=01 -> bit 24, LEN2=10 -> bit 27); DR0,DR1,DR3 execute (RW/LEN 00).
DR7_VALUE = 0x000000FF | (1 << 24) | (1 << 27)

ACTION = {0: "?", 1: "READ", 2: "CONFIRM", 3: "RECONNECT", 4: "RESET",
          5: "SWITCH", 6: "WITHDRAW", 7: "LATE", 8: "FAIL", 9: "END"}


class Regs(ctypes.Structure):
    _fields_ = [("r15", ctypes.c_ulonglong), ("r14", ctypes.c_ulonglong),
                ("r13", ctypes.c_ulonglong), ("r12", ctypes.c_ulonglong),
                ("rbp", ctypes.c_ulonglong), ("rbx", ctypes.c_ulonglong),
                ("r11", ctypes.c_ulonglong), ("r10", ctypes.c_ulonglong),
                ("r9", ctypes.c_ulonglong), ("r8", ctypes.c_ulonglong),
                ("rax", ctypes.c_ulonglong), ("rcx", ctypes.c_ulonglong),
                ("rdx", ctypes.c_ulonglong), ("rsi", ctypes.c_ulonglong),
                ("rdi", ctypes.c_ulonglong), ("orig_rax", ctypes.c_ulonglong),
                ("rip", ctypes.c_ulonglong), ("cs", ctypes.c_ulonglong),
                ("eflags", ctypes.c_ulonglong), ("rsp", ctypes.c_ulonglong),
                ("ss", ctypes.c_ulonglong), ("fs_base", ctypes.c_ulonglong),
                ("gs_base", ctypes.c_ulonglong), ("ds", ctypes.c_ulonglong),
                ("es", ctypes.c_ulonglong), ("fs", ctypes.c_ulonglong),
                ("gs", ctypes.c_ulonglong)]


def poke_user(pid, off, val):
    ctypes.set_errno(0)
    return libc.ptrace(PTRACE_POKEUSER, pid, ctypes.c_void_p(off),
                       ctypes.c_void_p(val & ((1 << 64) - 1)))


def peek_user(pid, off):
    return libc.ptrace(PTRACE_PEEKUSER, pid, ctypes.c_void_p(off), None) & ((1 << 64) - 1)


def peek_word(pid, addr):
    ctypes.set_errno(0)
    r = libc.ptrace(PTRACE_PEEKDATA, pid, ctypes.c_void_p(addr), None)
    return r & ((1 << 64) - 1)


def getregs(pid):
    regs = Regs()
    ctypes.set_errno(0)
    rc = libc.ptrace(PTRACE_GETREGS, pid, None, ctypes.byref(regs))
    if rc < 0:
        raise OSError(ctypes.get_errno(), "GETREGS failed")
    return regs


def geteventmsg(pid):
    out = ctypes.c_ulong(0)
    libc.ptrace(PTRACE_GETEVENTMSG, pid, None, ctypes.byref(out))
    return out.value


def cont(pid):
    libc.ptrace(PTRACE_CONT, pid, None, None)


def u32(pid, addr):
    base = addr & ~7
    word = peek_word(pid, base)
    return (word >> ((addr & 7) * 8)) & 0xffffffff


def slot(pid):
    vals = []
    for i in range(3):
        w = peek_word(pid, CURRENT + 8 * i)
        vals += [w & 0xffffffff, (w >> 32) & 0xffffffff]
    return vals


def arm(pid):
    """Enable exactly DR0..DR3.  DR0/1/3 execute, DR2 write-watches 8 bytes."""
    poke_user(pid, DR7, 0)
    poke_user(pid, DR + 0, EMIT)
    poke_user(pid, DR + 8, TRANSFER)
    poke_user(pid, DR + 16, CURRENT + 0x10)
    poke_user(pid, DR + 24, WAITRET)
    poke_user(pid, DR + 48, 0)              # clear sticky DR6
    poke_user(pid, DR7, DR7_VALUE)


def rearm_dr6(pid):
    poke_user(pid, DR + 48, 0)


def wait_any():
    while True:
        try:
            return os.waitpid(-1, 0x40000000)   # __WALL: also fork grandchildren
        except ChildProcessError:
            return (-1, 0)
        except InterruptedError:
            continue


class Log:
    seq = 0
    t0 = time.monotonic_ns()
    last_write = {}         # pid -> (seq, label) of the most recent PEEKDATA-detectable store

    @classmethod
    def ev(cls, *parts):
        dt = (time.monotonic_ns() - cls.t0) // 1000
        print("EV %d %d %s" % (cls.seq, dt, " ".join(str(p) for p in parts)))
        sys.stdout.flush()
        cls.seq += 1


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    delay_switch_side = None
    for a in sys.argv[1:]:
        if a.startswith("--delay-switch="):
            delay_switch_side = a.split("=", 1)[1]      # "child" or "parent"
    if not args:
        sys.exit("usage: readonly_trace.py <elf> [mode] [--delay-switch=child|parent]")
    exe = os.path.abspath(args[0])
    mode = args[1] if len(args) > 1 else ""

    text_fd, text_path = tempfile.mkstemp(prefix="fixture-out-")
    child = os.fork()
    if child == 0:
        try:
            os.dup2(text_fd, 1)
            os.close(text_fd)
            libc.ptrace(PTRACE_TRACEME, 0, None, None)
            os.execv(exe, [exe] + ([mode] if mode else []))
        except Exception:
            os._exit(127)

    os.close(text_fd)
    root, status = os.waitpid(child, 0)          # initial post-exec SIGTRAP
    libc.ptrace(PTRACE_SETOPTIONS, root, None,
                ctypes.c_void_p(O_TRACEFORK | O_TRACEEXIT))
    arm(root)
    Log.ev("root", "pid=%d" % root,
           "ppid=%s" % _ppid(root), "mode=%s" % (mode or "<none>"))
    cont(root)                                  # release the post-exec stop

    pending = {}            # pid -> [(seq, addr, fd)] unresolved read buffers
    exits = {}
    live = {root}
    held_switch = None      # pid parked at its first SWITCH (controlled-late run)

    while live:
        pid, status = wait_any()
        if pid == -1:
            break

        if os.WIFEXITED(status) or os.WIFSIGNALED(status):
            live.discard(pid)
            code = os.WEXITSTATUS(status) if os.WIFEXITED(status) else None
            sig = os.WTERMSIG(status) if os.WIFSIGNALED(status) else None
            Log.ev("reaped", "pid=%d" % pid, "exit=%s" % code, "signal=%s" % sig,
                   "role=%s" % ("root" if pid == root else "forked"))
            _flush_reads(pid, pending)
            if held_switch is not None and pid != held_switch:
                parked = held_switch
                held_switch = None
                Log.ev("release", "pid=%d" % parked,
                       "after_pid=%d" % pid, "reason=other_reaped")
                rearm_dr6(parked)
                cont(parked)
            continue

        sig = (status >> 8) & 0xff
        event = (status >> 16) & 0xff

        if event == EV_FORK:
            newpid = geteventmsg(pid)
            live.add(newpid)
            Log.ev("fork", "parent=%d" % pid, "child=%d" % newpid)
            _flush_reads(pid, pending)
            cont(pid)
            continue

        if event == EV_EXIT:
            code = geteventmsg(pid)
            Log.ev("exit_event", "pid=%d" % pid, "code=%d" % code)
            _flush_reads(pid, pending)
            cont(pid)
            continue

        if sig == SIGSTOP:                       # fork child's first stop
            _flush_reads(pid, pending)
            try:
                r = getregs(pid)
                Log.ev("attach", "pid=%d" % pid, "ppid=%s" % _ppid(pid),
                       "rip=0x%x" % r.rip)
                arm(pid)
            except OSError as e:
                Log.ev("attach_error", "pid=%d" % pid, "err=%s" % e)
            cont(pid)
            continue

        if sig != SIGTRAP:                       # SIGCHLD etc: pass through
            _flush_reads(pid, pending)
            cont(pid)
            continue

        _flush_reads(pid, pending)
        try:
            r = getregs(pid)
            rip = r.rip
            if rip == EMIT:
                act_num = r.r8 & 0xffffffff
                Log.ev("emit", "pid=%d" % pid,
                       "station=%u" % (r.rdi & 0xffffffff),
                       "phase=%u" % (r.rsi & 0xffffffff),
                       "local_id=%u" % (r.rdx & 0xffffffff),
                       "epoch=%u" % (r.rcx & 0xffffffff),
                       "action=%s" % ACTION.get(act_num, act_num),
                       "sample=%u" % (r.r9 & 0xffffffff))
                # Controlled-late experiment: park the chosen side at its first
                # SWITCH after logging it, so the other side swaps first.  Only
                # scheduling is withheld; target memory is untouched.
                if (delay_switch_side and act_num == 5 and held_switch is None
                        and (r.rcx & 0xffffffff) == 1):
                    side = "parent" if pid == root else "child"
                    if side == delay_switch_side:
                        held_switch = pid
                        Log.ev("hold", "pid=%d" % pid, "reason=delay-switch")
                        rearm_dr6(pid)
                        continue
                # Once the *other* side also shows SWITCH, release the parked one.
                if (held_switch is not None and pid != held_switch
                        and act_num == 5):
                    parked = held_switch
                    held_switch = None
                    Log.ev("release", "pid=%d" % parked, "after_pid=%d" % pid)
                    rearm_dr6(parked)
                    cont(parked)
            elif rip == TRANSFER:
                fd = r.rdi & 0xffffffff
                writing = r.rdx & 0xffffffff
                ptr = r.rsi
                if writing:
                    Log.ev("wire", "pid=%d" % pid, "fd=%d" % fd,
                           "dir=write", "value=%d" % u32(pid, ptr))
                else:
                    Log.ev("wire", "pid=%d" % pid, "fd=%d" % fd,
                           "dir=read", "slot=%d" % u32(pid, ptr))
                    pending.setdefault(pid, []).append((Log.seq - 1, ptr, fd))
            elif rip == SLOT_NEXT:
                vals = slot(pid)
                Log.ev("slot", "pid=%d" % pid,
                       "station=%d" % vals[0], "phase=%d" % vals[1],
                       "local_id=%d" % vals[2], "epoch=%d" % vals[3],
                       "action=%s" % ACTION.get(vals[4], vals[4]),
                       "sample=%d" % vals[5])
            elif rip == WAITRET:
                ret = r.rax & 0xffffffff
                raw = u32(pid, r.rsp + 8)
                Log.ev("wait", "pid=%d" % pid, "returned=%d" % ret,
                       "status=0x%x" % raw,
                       "exited=%s" % bool((raw & 0x7f) == 0),
                       "exit_code=%d" % ((raw >> 8) & 0xff),
                       "sig=%d" % (raw & 0x7f))
            else:
                Log.ev("trap", "pid=%d" % pid, "rip=0x%x" % rip)
        except OSError as e:
            Log.ev("trap_error", "pid=%d" % pid, "err=%s" % e)
        rearm_dr6(pid)
        cont(pid)

    _flush_reads(-1, pending)
    print("STDOUT %r" % open(text_path, "r").read())
    os.unlink(text_path)


def _ppid(pid):
    try:
        txt = open("/proc/%d/stat" % pid, "r").read()
        return int(txt[txt.rfind(")") + 1:].split()[1])
    except Exception:
        return "?"


def _flush_reads(pid, pending):
    """A pipe read's destination is filled only after transfer() returns.
    Report it just before the process's next observed stop (append-only)."""
    todo = list(pending.get(pid, []))
    pending[pid] = []
    for seq0, addr, fd in todo:
        try:
            val = u32(pid, addr)
        except OSError:
            val = "?"
        Log.ev("readgot", "pid=%d" % pid, "of_seq=%d" % seq0,
               "fd=%d" % fd, "value=%s" % val)


if __name__ == "__main__":
    main()
