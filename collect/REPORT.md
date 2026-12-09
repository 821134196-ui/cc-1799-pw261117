# 双测头夹具：只读采集与归属核验

目标文件 `/workspace/.task-inputs/lab-01.elf`（sha256 `ac19b2275e88cea8607902cf4345f7ecabe04bdb2ecfef14ea4a777d4f5833dd`），采集前后哈希一致，未改动。

## 结论先行

- 三档（normal / edge / early）终端输出**完全相同**，都是 `trial ended\n`；差别只在退出码和采集日志里。
  实际运行：normal 两个进程 exit=0/0；edge exit=0/0；early 子进程 **exit=7**、父进程 exit=0。
- 换位后 `local_id` 在每个进程内都从 1 重新开始，**各自都会重复**；唯一定位键是 `(pid, epoch, local_id)`。
- 读数归属不能只看 station：`END` 用的是该进程的 home station（epoch 0 的站），换位后按 station 归因会错配，必须按 pid。
- `SWITCH` 携带的是**本头自己上一轮的读数**，`CONFIRM` 回显的是**对方的读数**。
- 慢的一侧晚到不会覆盖先到的结果：每次 `emit` 都在 trap 时就地追加一条日志，后写只落在它自己地址空间的 `current` 副本上。
- 提前结束时能指出只剩哪半边：early 档里子进程（child-head，pid 279）离场，父进程（parent-head，pid 278）留守，并继续回显离场方的读数。

## 采集方式（只读）

- 不使用 `int3` 打点、不写 `POKETEXT/POKEDATA`、无 `LD_PRELOAD`。
- 唯一的 ptrace 写是 `POKEUSER` 调试寄存器 DR0–DR7（属于 ptrace 私有 `struct user`，不在目标映射镜像内）。
  观测点：DR0=`emit` 入口、DR1=`transfer` 入口、DR3=`waitpid` 返回、DR2 对 `0x404090`（`current+0x10`）的 8 字节写监视。
- 内存只读，用 `PEEKDATA`。
- 每次 `emit` 都追加一条 `EV` 行，日志只增不改；所以“后到”的写无法抹掉“先到”的记录。
- 采集器：`collect/readonly_trace.py`；校验器：`collect/verify_attribution.py`；复现：`sh collect/run_all.sh collect/evidence 1`。
- 已独立重跑一次（另一目录、另一组 pid），四个校验器同样全部通过，体积 31.4 KiB；说明结果可复现，不是单次偶然。

## 一、读数发生在哪只测头（epoch × station → 进程）

实际运行结果（括号内为该档位 pid）：

| epoch | station | normal | edge | early |
|---|---|---|---|---|
| 0 | station-1 | parent(268) | parent(273) | parent(278) |
| 0 | station-2 | child(269) | child(274) | child(279) |
| 1 | station-1 | — | **child(274)** | —（该站无幸存者） |
| 1 | station-2 | — | **parent(273)** | parent(278) |

- edge 档 epoch 1 两站正好对调：station-1 归 child-head，station-2 归 parent-head（校验项“两站点的持有进程正好对调”为 PASS）。
- 同一 `(epoch, station)` 上的 READ/SWITCH/CONFIRM 在每个档位里都只来自一个进程（每个档位均为 PASS），不存在两个进程同一位置同时出读数。

`END` 记录按 pid 归属（表见各档报告第二节）：normal 中 269→station-2、268→station-1；edge 中 274→station-2、273→station-1（都是各自的 home station）；early 只有 278→station-1。这正是“按 station 归因会在换位后错配”的证据。

## 二、换位前后何时交接

以 `SWITCH` 的第一次出现在采集时钟（µs，同一次运行内全局可比）为准：

| 档位 | 先换位 | 时刻 | 另一个 | 时刻 | 间隔 |
|---|---|---|---|---|---|
| edge | child-head(274)，sample=114 | t=8798 | parent-head(273)，sample=331 | t=9311 | 513 µs |
| edge-delay-child | child-head(284)，sample=290 | t=10394 | parent-head(283)，sample=700 | t=11140（受控放行后） | 746 µs |

- 每次 `SWITCH` 携带的 sample 都等于该头自己上一 epoch 的 READ（校验项 PASS）。
- 换位前（epoch 0）：两个头分别守 station-1/station-2；换位后（epoch 1）：两站对调。
- 原生 edge 运行中，child-head 先换位；受控运行里刻意把 child-head 停在第一次 `SWITCH` 之后（`hold t=10636`），让原本后到的 parent-head 先完成换位，用来验证“先到不被后到覆盖”。

## 三、慢的一侧晚到，先到不被覆盖

来自 `edge-delay-child` 的实际日志（`collect/evidence/trace-edge-delay-child.txt`）：

```
EV 16 10394 emit pid=284 ... epoch=1 action=SWITCH sample=290   # child 先到，已入日志
EV 17 10636 hold pid=284 reason=delay-switch                    # 仅暂停调度，不改内存
EV 19 11140 emit pid=283 ... epoch=1 action=SWITCH sample=700   # parent 后到，先完成换位
EV 20 11411 release pid=284 after_pid=283                       # child 放行
EV 21 11689 slot pid=284 ... action=SWITCH sample=290            # child 的快照仍是 290
EV 22 11917 slot pid=283 ... action=SWITCH sample=700            # parent 的快照是 700
```

- 两个 SWITCH 值 290 与 700 都各自留存，后到的写没有抹掉先到的记录。
- 原因：`current` 虽是全局符号，fork 后各自有写时复制副本；同一进程内下一次 `emit` 会覆盖 `current`，所以采集端在每次 emit 时就地记一条，最终只读 `current` 会丢历史（各档报告第七节列了逐 emit 快照数 = emit 数，均为 PASS）。

## 四、提前结束：只剩哪半边

`early` 档实际运行：

- 消失的一侧：**child-head（pid 279）**，`exit_event pid=279 code=1792`（即退出码 7）。
- 幸存的一侧：**parent-head（pid 278）**，它独自覆盖 station-2 的 epoch 1，并在 `epoch 1 / station-2` 的 CONFIRM（`EV 20`，sample=520）里回显离场方 epoch 0 的读数；该值可追到离场方更早的 `EV 9 emit pid=279 ... action=READ sample=520`。
- 离场方从未产生 epoch 1 记录（校验项“离场的半边从未产生 epoch 1 记录”为 PASS）。
- 终端依旧只显示 `trial ended`，看不出只剩半边；只有退出码（7）和日志能区分。

## 五、管道交接的可追溯性

`transfer` 的读方/写方按 fd 配对，读回的 4 字节都能追到对方一次写（每档 3 次读回执，全部 PASS）。例：edge 档 child-head 读 fd=3 得 331 ← parent-head 写 fd=4 的值 331；parent-head 读 fd=5 得 114 ← child-head 写 fd=6 的值 114。

## 六、证据清单与体积

`collect/evidence/` 共 8 个文件：

| 文件 | 内容 |
|---|---|
| `trace-normal.txt` / `report-normal.md` | 原始事件日志 + 归属核验（18/18 通过） |
| `trace-edge.txt` / `report-edge.md` | 换位档（25/25 通过） |
| `trace-early.txt` / `report-early.md` | 提前结束档（24/24 通过） |
| `trace-edge-delay-child.txt` / `report-edge-delay-child.md` | 受控晚到（28/28 通过） |

合计 **32221 字节（31.5 KiB）**，加上本报告共 37.9 KiB，仍低于每次 48 KiB 的上限。

所有校验项都为 PASS：normal 18/18、edge 25/25、early 24/24、edge-delay-child 28/28。
