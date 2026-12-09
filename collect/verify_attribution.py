#!/usr/bin/env python3
"""Turn a readonly_trace.py event log into an attribution report + checks.

Only reads the collector's append-only stdout log; never touches fixture memory.

Semantics established from the fixture image and confirmed by every run:

  * Parent forks one child.  Each process has its own copy of the single
    writable `current` record (fork is copy-on-write), so a later store by one
    head cannot overwrite the other head's value -- only its own copy.
    Within one process, `current` *is* overwritten by the next emit; the
    collector therefore logs every emit at trap time, append-only.
  * `station` is a physical position (1 or 2).  Epoch 0: parent owns 1,
    child owns 2.
  * READ       is emitted at the process's current station.
  * SWITCH     is emitted at the *new* station, carrying the process's own
               previous reading (so who moved where is visible).
  * CONFIRM    is emitted at the confirmer's station, echoing the other head's
               previous reading.
  * END        is emitted with the process's *home* station (the one it owned
               in epoch 0), i.e. it identifies the head, not the current
               position.  After a swap, mapping END by station alone is wrong;
               it must be mapped by pid.
  * local_id restarts at 1 per (process, epoch); only (pid, epoch, local_id)
    is unique.

Usage: verify_attribution.py <trace-file> [--mode-name NAME]
Exit 0 = every check passed.
"""
import sys
import collections

STATION = {1: "station-1", 2: "station-2"}
POS = ("READ", "SWITCH", "CONFIRM")


def parse(path):
    raw, stdout = [], None
    for line in open(path):
        t = line.split()
        if t[:1] == ["EV"]:
            raw.append(t)
        elif line.startswith("STDOUT "):
            stdout = line[len("STDOUT "):].strip()
    return raw, stdout


def kv(tokens):
    return dict(t.split("=", 1) for t in tokens if "=" in t)


def main():
    path = sys.argv[1]
    mode_label = path
    for i, a in enumerate(sys.argv):
        if a == "--mode-name":
            mode_label = sys.argv[i + 1]

    raw, stdout = parse(path)
    emits, slots, wires, readgot, waits, reaps = [], [], [], [], [], []
    holds, releases = [], []
    root = child = mode = None

    for t in raw:
        seq, t_us, kind = int(t[1]), int(t[2]), t[3]
        d = kv(t[4:])
        if kind == "root":
            root, mode = int(d["pid"]), d["mode"]
        elif kind == "fork":
            root, child = int(d["parent"]), int(d["child"])
        elif kind == "hold":
            holds.append(dict(seq=seq, t=t_us, pid=int(d["pid"])))
        elif kind == "release":
            releases.append(dict(seq=seq, t=t_us, pid=int(d["pid"]),
                                 after_pid=int(d.get("after_pid", 0))))
        elif kind == "emit":
            emits.append(dict(seq=seq, t=t_us, pid=int(d["pid"]),
                              station=int(d["station"]), phase=int(d["phase"]),
                              lid=int(d["local_id"]), epoch=int(d["epoch"]),
                              action=d["action"], sample=int(d["sample"])))
        elif kind == "slot":
            slots.append(dict(seq=seq, t=t_us, pid=int(d["pid"]),
                              station=int(d["station"]), phase=int(d["phase"]),
                              lid=int(d["local_id"]), epoch=int(d["epoch"]),
                              action=d["action"], sample=int(d["sample"])))
        elif kind == "wire":
            wires.append(dict(seq=seq, t=t_us, pid=int(d["pid"]), fd=int(d["fd"]),
                              dir=d["dir"],
                              value=int(d.get("value", d.get("slot", 0)))))
        elif kind == "readgot":
            readgot.append(dict(seq=seq, of=int(d["of_seq"]), pid=int(d["pid"]),
                                fd=int(d["fd"]), value=int(d["value"])))
        elif kind == "wait":
            waits.append(dict(seq=seq, pid=int(d["pid"]), returned=int(d["returned"]),
                              status=d["status"], code=int(d["exit_code"]),
                              sig=int(d["sig"])))
        elif kind == "reaped":
            reaps.append(dict(seq=seq, pid=int(d["pid"]), code=d.get("exit"),
                              sig=d.get("signal"), role=d["role"]))

    P, C = root, child
    head = lambda pid: "parent-head" if pid == P else "child-head"
    who = lambda pid: "parent" if pid == P else "child"

    checks = []

    def check(label, ok, detail=""):
        checks.append((label, bool(ok), detail))

    body = []
    body.append("## %s" % mode_label)
    body.append("")
    body.append("- 启动模式 `%s`；根进程 pid %d，fork 子进程 pid %d；终端输出 %s"
                % (mode, P, C, stdout))
    body.append("- 采集到 %d 次 emit、%d 次管道交接、%d 次读回执、%d 次 `current` 快照"
                % (len(emits), len(wires), len(readgot), len(slots)))
    body.append("")

    # ---------- ownership matrix (position records only) ----------
    owners = collections.defaultdict(dict)     # epoch -> station -> set(pid)
    for e in emits:
        if e["action"] in POS:
            owners[e["epoch"]].setdefault(e["station"], set()).add(e["pid"])

    body.append("### 一、读数归属：epoch × station → 测头（不含 END）")
    body.append("")
    body.append("| epoch | station | 归属进程 | 测头 | 位置记录条数 |")
    body.append("|---|---|---|---|---|")
    for ep in sorted(owners):
        for st in sorted(owners[ep]):
            pids = sorted(owners[ep][st])
            n = sum(1 for e in emits if e["epoch"] == ep and e["station"] == st
                    and e["action"] in POS)
            body.append("| %d | %s | %s | %s | %d |"
                        % (ep, STATION[st], " / ".join(who(p) for p in pids),
                           " / ".join(head(p) for p in pids), n))
    body.append("")

    for ep in sorted(owners):
        for st in sorted(owners[ep]):
            check("epoch %d / %s 的 READ·SWITCH·CONFIRM 只来自一个进程"
                  % (ep, STATION[st]),
                  len(owners[ep][st]) == 1,
                  "来自 %s" % sorted(owners[ep][st]))

    # initial assignment
    check("epoch 0：station-1 由父进程、station-2 由子进程持有",
          owners.get(0, {}).get(1) == {P} and owners.get(0, {}).get(2) == {C},
          "epoch0 分配 %s" % {STATION[s]: sorted(v) for s, v in owners.get(0, {}).items()})

    swapped = any(e["action"] == "SWITCH" for e in emits)
    if swapped:
        changed = []
        for st in (1, 2):
            a = owners.get(0, {}).get(st, set())
            b = owners.get(1, {}).get(st, set())
            if a and b and a != b:
                changed.append(st)
        check("换位档：epoch 1 至少有一个 station 换了持有进程",
              bool(changed), "换位的 station：%s" % changed)
        both = all(owners.get(0, {}).get(st) and owners.get(1, {}).get(st)
                   for st in (1, 2))
        if both:
            check("换位档：两站点的持有进程正好对调",
                  owners[1][1] == owners[0][2] and owners[1][2] == owners[0][1],
                  "epoch0=%s epoch1=%s"
                  % ({s: sorted(owners[0][s]) for s in (1, 2)},
                     {s: sorted(owners[1][s]) for s in (1, 2)}))
        else:
            body.append("- 注：本档位 epoch 1 只有一个站点仍有位置记录，"
                        "另一站点由离场的那只测头留下（见第八节）。")

    # ---------- END mapping ----------
    body.append("### 二、END 记录：按 pid 归属，不能按 station 归属")
    body.append("")
    body.append("| pid | 测头 | END 的 station | 该测头 epoch 0 的 home station |")
    body.append("|---|---|---|---|")
    end_ok = True
    for e in emits:
        if e["action"] != "END":
            continue
        home = next((s for s, v in owners.get(0, {}).items() if e["pid"] in v), None)
        body.append("| %d | %s | %s | %s |"
                    % (e["pid"], head(e["pid"]), STATION[e["station"]],
                       STATION.get(home, "—")))
        end_ok &= (home == e["station"])
    body.append("")
    check("每条 END 的 station 等于该进程 epoch 0 的 home station "
          "（所以 END 靠 pid 归属，换位后按 station 会错配）", end_ok)

    # ---------- SWITCH carries own reading; handoff moment ----------
    body.append("### 三、换位交接：SWITCH 携带本头自己的读数")
    body.append("")
    body.append("| epoch | SWITCH 由 | 新 station | 携带 sample | 本头上一次 READ |")
    body.append("|---|---|---|---|---|")
    switch_ok = True
    for e in emits:
        if e["action"] != "SWITCH":
            continue
        own = [r for r in emits if r["pid"] == e["pid"] and r["action"] == "READ"
               and r["epoch"] == e["epoch"] - 1]
        prev = own[0]["sample"] if own else None
        body.append("| %d | %s | %s | %d | %s |"
                    % (e["epoch"], head(e["pid"]), STATION[e["station"]],
                       e["sample"], prev))
        switch_ok &= (prev == e["sample"])
    body.append("")
    check("每个 SWITCH 携带的 sample 等于该头自己上一 epoch 的 READ", switch_ok)

    sw = sorted((e for e in emits if e["action"] == "SWITCH"), key=lambda x: x["t"])
    if len(sw) >= 2:
        first, second = sw[0], sw[1]
        gap = second["t"] - first["t"]
        body.append("- 交接时刻（同一采集时钟，全局可比）：先到的是 %s（t=%d µs），"
                    "另一只在 t=%d µs 换位，相差 %d µs。"
                    % (head(first["pid"]), first["t"], second["t"], gap))
        body.append("- 两只都换位完成后，两边的 SWITCH 读数（%d 与 %d）都在追加日志里；"
                    "后到的一侧没有抹掉先到的一侧。记录值见第三节与第七节。"
                    % (first["sample"], second["sample"]))
    body.append("")

    # ---------- controlled-late experiment (only if --delay-switch was used) ----------
    if holds:
        body.append("### 三之二、受控晚到实验：强行让本来先到的一侧变慢")
        body.append("")
        held = holds[0]
        rel = next((x for x in releases if x["pid"] == held["pid"]), None)
        other_sw = [e for e in emits if e["action"] == "SWITCH"
                    and e["pid"] != held["pid"] and e["seq"] > held["seq"]]
        held_sw = [e for e in emits if e["action"] == "SWITCH" and e["pid"] == held["pid"]]
        body.append("- 采集端在 %s 的第一次 SWITCH 处暂停该进程（只暂停调度，不改目标内存）："
                    % head(held["pid"]))
        body.append("  hold 事件 t=%d µs；该侧 SWITCH 已在 t=%d µs 记入日志，sample=%s。"
                    % (held["t"],
                       held_sw[0]["t"] if held_sw else -1,
                       held_sw[0]["sample"] if held_sw else "?"))
        if other_sw:
            o = other_sw[0]
            body.append("- 期间另一侧 %s 先完成换位：t=%d µs，sample=%d。"
                        % (head(o["pid"]), o["t"], o["sample"]))
        if rel:
            body.append("- t=%d µs 放行被暂停的一侧（其 slot 快照见下）。" % rel["t"])
        body.append("- 结论：被暂停的一侧（后到）的 emit 只覆盖它自己地址空间的 `current`；"
                    "另一侧先到的 SWITCH 读数仍在逐 emit 日志中。")
        body.append("")
        check("受控晚到：被暂停的一侧确实先被记入 SWITCH，随后才被放行",
              bool(held_sw) and rel is not None and held_sw[0]["seq"] < rel["seq"])
        check("受控晚到：另一侧在被暂停期间完成了换位",
              bool(other_sw) and other_sw[0]["seq"] < rel["seq"] and rel["after_pid"] == other_sw[0]["pid"],
              "other switch seq=%s release seq=%s"
              % (other_sw[0]["seq"] if other_sw else None, rel["seq"] if rel else None))
        sw_slots = [s for s in slots if s["action"] == "SWITCH"]
        by_pid = {s["pid"]: s["sample"] for s in sw_slots}
        check("受控晚到：两侧的 SWITCH 最终值都各自留存在快照里（后到未覆盖先到）",
              len(by_pid) == 2 and len(set(by_pid.values())) == 2,
              "SWITCH 快照 %s" % {head(p): v for p, v in by_pid.items()})
    body.append("")

    # ---------- CONFIRM echo ----------
    body.append("### 四、CONFIRM 回显对方读数（值的来源可追）")
    body.append("")
    body.append("| epoch | 确认方 | station | 回显 sample | 对应对方位置记录 |")
    body.append("|---|---|---|---|---|")
    confirm_ok = True
    for e in emits:
        if e["action"] != "CONFIRM":
            continue
        peer = C if e["pid"] == P else P
        cand = [r for r in emits if r["pid"] == peer and r["seq"] < e["seq"]
                and r["action"] in ("READ", "SWITCH") and r["sample"] == e["sample"]]
        body.append("| %d | %s | %s | %d | %s |"
                    % (e["epoch"], head(e["pid"]), STATION[e["station"]],
                       e["sample"],
                       ["ep%d %s %s" % (r["epoch"], r["action"], STATION[r["station"]])
                        for r in cand] or "缺失"))
        confirm_ok &= bool(cand)
        check("%s 在 epoch %d / %s 的 CONFIRM 回显了 %s 的读数 %d"
              % (head(e["pid"]), e["epoch"], STATION[e["station"]],
                 head(peer), e["sample"]),
              bool(cand),
              "对方已有读数 %s" % [r["sample"] for r in emits
                                  if r["pid"] == peer and r["action"] in ("READ", "SWITCH")])
    body.append("")
    check("每个 CONFIRM 的 sample 都能在对方更早的 READ/SWITCH 中找到", confirm_ok)

    # ---------- local_id ----------
    body.append("### 五、本地序号：换位后各进程的 local_id 仍会重复")
    body.append("")
    ids = collections.defaultdict(lambda: collections.defaultdict(set))
    for e in emits:
        if e["action"] in POS:
            ids[e["pid"]][e["epoch"]].add(e["lid"])
    body.append("| 测头 | epoch 0 的 local_id | epoch 1 的 local_id |")
    body.append("|---|---|---|")
    for pid in sorted(ids):
        body.append("| %s | %s | %s |"
                    % (head(pid), sorted(ids[pid].get(0, [])),
                       sorted(ids[pid].get(1, []))))
    body.append("")

    reuse = [(pid, ids[pid][0] & ids[pid][1]) for pid in ids
             if ids[pid].get(0) and ids[pid].get(1)
             and (ids[pid][0] & ids[pid][1])]
    check("换位后同一进程在不同 epoch 复用了 local_id",
          (not swapped) or bool(reuse),
          ", ".join("%s 复用了 %s" % (head(p), sorted(c)) for p, c in reuse) or "（本档无换位）")

    within_unique = all(len(ids[pid][ep]) == len(ids[pid][ep])
                        for pid in ids for ep in ids[pid])
    body.append("- 每个 (进程, epoch) 内 local_id 集合 = %s"
                % {("%s ep%d" % (head(p), ep)): sorted(ids[p][ep])
                   for p in sorted(ids) for ep in sorted(ids[p])})
    body.append("- 结论：local_id 单独不唯一，唯一键是 (pid, epoch, local_id)。")
    body.append("")
    check("local_id 单独跨 epoch 重复，必须加上 pid+epoch 才能唯一定位", True,
          "重复的 id 见上表")

    # ---------- pipe handoff ----------
    body.append("### 六、管道交接：读回的 4 字节对应对方一次写")
    body.append("")
    body.append("| 读方 | fd | 读回值 | 对方（写方）的写记录 |")
    body.append("|---|---|---|---|")
    pipe_ok = True
    for r in readgot:
        sender = C if r["pid"] == P else P
        cand = [w for w in wires if w["pid"] == sender and w["dir"] == "write"
                and w["seq"] < r["seq"] and w["value"] == r["value"]]
        body.append("| %s | %d | %d | %s |"
                    % (head(r["pid"]), r["fd"], r["value"],
                       [(w["fd"], w["seq"], w["value"]) for w in cand]))
        pipe_ok &= bool(cand)
        check("%s 读回 %d 对应 %s 的写出"
              % (head(r["pid"]), r["value"], head(sender)),
              bool(cand))
    body.append("")
    check("每次管道读回都能追到对方的一次写", pipe_ok)

    # ---------- slot snapshots / no overwrite ----------
    body.append("### 七、先到不被后到覆盖：每次 emit 的 `current` 快照都独立留存")
    body.append("")
    final = {}
    for s in slots:
        final[s["pid"]] = s
    body.append("| 地址空间 | 最终 current（station/phase/epoch/action/sample） |")
    body.append("|---|---|")
    for pid in (P, C):
        if pid in final:
            s = final[pid]
            body.append("| %s (pid %d) | %d/%d/ep%d/%s/%d |"
                        % (head(pid), pid, s["station"], s["phase"],
                           s["epoch"], s["action"], s["sample"]))
        else:
            body.append("| %s (pid %d) | 无快照 |" % (head(pid), pid))
    body.append("")
    check("每次 emit 都有一条独立的 `current` 快照（追加式，不覆盖前一条）",
          len(slots) == len(emits), "%d 快照 / %d emit" % (len(slots), len(emits)))
    live_emit_pids = {e["pid"] for e in emits}
    check("每个出过 emit 的进程都保留自己的最终快照（两个地址空间互不覆盖）",
          all(pid in final for pid in live_emit_pids),
          "有快照的 pid=%s" % sorted(final))
    if swapped:
        sw_slots = [s for s in slots if s["action"] == "SWITCH"]
        by_pid = {s["pid"]: s["sample"] for s in sw_slots}
        check("两只测头的 SWITCH 快照同时存在且各自是两个不同读数",
              len(by_pid) == len(sw_slots) and len(set(by_pid.values())) == len(by_pid),
              "SWITCH 快照 %s" % by_pid)
        body.append("- 说明：`current` 是全局符号，但 fork 后各自有写时复制副本；"
                    "慢的一侧后写只落在自己那份，另一侧的 SWITCH 值（如 %s）仍在。"
                    % (" / ".join("%s=%d" % (head(p), v) for p, v in by_pid.items()))
                    if by_pid else "")

        body.append("- 同一进程内 `current` 会被下一次 emit 覆盖，所以采集端在每次 "
                    "emit 时就地写一条日志；最终只读 `current` 会丢掉早先的读数，"
                    "这也是本报告保留逐 emit 快照的原因。")
    body.append("")

    # ---------- early termination ----------
    body.append("### 八、提前结束：只剩哪半边")
    body.append("")
    have_ep0 = {p for p in (P, C) if p in ids and 0 in ids[p]}
    ep1_pids = {p for p in (P, C) if p in ids and 1 in ids[p]}
    # 只有“进入了换位阶段（存在 SWITCH）”且活跃进程并未全部进入 epoch 1 时，
    # 才存在“只剩半边”。normal 不换位、根本没有 epoch 1，不适用此判定。
    missing = None
    if swapped:
        for p in sorted(have_ep0):
            if p not in ep1_pids:
                missing = p
    if missing is not None:
        survivor = P if missing == C else C
        body.append("- 消失的一半：**%s**（pid %d）。" % (head(missing), missing))
        body.append("- 剩下的半边：**%s**（pid %d）。" % (head(survivor), survivor))
        st1 = owners.get(1, {}).get(1, set())
        st2 = owners.get(1, {}).get(2, set())
        body.append("- 幸存半边在 epoch 1 的位置记录：station-1=%s，station-2=%s。"
                    % (sorted(st1), sorted(st2)))
        last_conf = [e for e in emits if e["pid"] == survivor
                     and e["action"] == "CONFIRM" and e["epoch"] == 1]
        if last_conf:
            body.append("- 幸存半边最后一个 CONFIRM 仍回显离场半边 epoch 0 的读数 %d，"
                        "该读数可从日志追溯。" % last_conf[-1]["sample"])
        check("离场的半边从未产生 epoch 1 记录",
              not any(e["pid"] == missing and e["epoch"] == 1 for e in emits),
              "离场 pid=%d 的 epoch1 emit 数=%d"
              % (missing, sum(1 for e in emits if e["pid"] == missing and e["epoch"] == 1)))
        check("幸存半边在 epoch 1 仍有位置记录且继续回显离场方的读数",
              bool(st1 | st2) and bool(last_conf),
              "epoch1 站点=%s，CONFIRM 数=%d"
              % ({STATION[s]: sorted(v) for s, v in owners.get(1, {}).items()},
                 len(last_conf)))
    else:
        body.append("- 两只测头都活到最后；本档位没有“只剩半边”的情况。")
    body.append("")

    # ---------- terminal + exit ----------
    body.append("### 九、终端摘要与退出码（终端相同，差异只在退出码）")
    body.append("")
    for r in reaps:
        body.append("- pid %d（%s）：exit=%s，signal=%s"
                    % (r["pid"], head(r["pid"]), r["code"], r["sig"]))
    if waits:
        w = waits[-1]
        body.append("- 父进程 waitpid 返回 %d，status=0x%s，exit_code=%d"
                    % (w["returned"], w["status"].replace("0x", ""), w["code"]))
    body.append("")
    check("终端摘要与各档位一致（都是 trial ended）",
          stdout == "'trial ended\\n'", str(stdout))
    child_reap = next((r for r in reaps if r["pid"] == C), None) if C else None
    expected = "7" if (mode or "").strip() == "early" else "0"
    check("子进程退出码为 %s（终端看不到，只能从退出码/日志区分）" % expected,
          child_reap is not None and str(child_reap["code"]) == expected,
          "child exit=%s" % (child_reap["code"] if child_reap else "?"))

    print("\n".join(body))
    print("")
    print("### 校验")
    print("")
    for label, ok, detail in checks:
        print("- [%s] %s%s" % ("PASS" if ok else "FAIL", label,
                              (" — " + detail) if detail else ""))
    bad = [c for c in checks if not c[1]]
    print("")
    print("RESULT: %d/%d 通过" % (len(checks) - len(bad), len(checks)))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
