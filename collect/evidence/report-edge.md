## edge

- 启动模式 `edge`；根进程 pid 273，fork 子进程 pid 274；终端输出 'trial ended\n'
- 采集到 10 次 emit、6 次管道交接、3 次读回执、10 次 `current` 快照

### 一、读数归属：epoch × station → 测头（不含 END）

| epoch | station | 归属进程 | 测头 | 位置记录条数 |
|---|---|---|---|---|
| 0 | station-1 | parent | parent-head | 2 |
| 0 | station-2 | child | child-head | 2 |
| 1 | station-1 | child | child-head | 2 |
| 1 | station-2 | parent | parent-head | 2 |

### 二、END 记录：按 pid 归属，不能按 station 归属

| pid | 测头 | END 的 station | 该测头 epoch 0 的 home station |
|---|---|---|---|
| 274 | child-head | station-2 | station-2 |
| 273 | parent-head | station-1 | station-1 |

### 三、换位交接：SWITCH 携带本头自己的读数

| epoch | SWITCH 由 | 新 station | 携带 sample | 本头上一次 READ |
|---|---|---|---|---|
| 1 | child-head | station-1 | 114 | 114 |
| 1 | parent-head | station-2 | 331 | 331 |

- 交接时刻（同一采集时钟，全局可比）：先到的是 child-head（t=8798 µs），另一只在 t=9311 µs 换位，相差 513 µs。
- 两只都换位完成后，两边的 SWITCH 读数（114 与 331）都在追加日志里；后到的一侧没有抹掉先到的一侧。记录值见第三节与第七节。


### 四、CONFIRM 回显对方读数（值的来源可追）

| epoch | 确认方 | station | 回显 sample | 对应对方位置记录 |
|---|---|---|---|---|
| 0 | child-head | station-2 | 331 | ['ep0 READ station-1'] |
| 0 | parent-head | station-1 | 114 | ['ep0 READ station-2'] |
| 1 | child-head | station-1 | 331 | ['ep0 READ station-1', 'ep1 SWITCH station-2'] |
| 1 | parent-head | station-2 | 114 | ['ep0 READ station-2', 'ep1 SWITCH station-1'] |

### 五、本地序号：换位后各进程的 local_id 仍会重复

| 测头 | epoch 0 的 local_id | epoch 1 的 local_id |
|---|---|---|
| parent-head | [1] | [1] |
| child-head | [1] | [1] |

- 每个 (进程, epoch) 内 local_id 集合 = {'parent-head ep0': [1], 'parent-head ep1': [1], 'child-head ep0': [1], 'child-head ep1': [1]}
- 结论：local_id 单独不唯一，唯一键是 (pid, epoch, local_id)。

### 六、管道交接：读回的 4 字节对应对方一次写

| 读方 | fd | 读回值 | 对方（写方）的写记录 |
|---|---|---|---|
| child-head | 3 | 331 | [(4, 6, 331)] |
| parent-head | 5 | 114 | [(6, 13, 114)] |
| child-head | 3 | 0 | [(4, 30, 0)] |

### 七、先到不被后到覆盖：每次 emit 的 `current` 快照都独立留存

| 地址空间 | 最终 current（station/phase/epoch/action/sample） |
|---|---|
| parent-head (pid 273) | 1/5/ep1/END/0 |
| child-head (pid 274) | 2/5/ep1/END/0 |

- 说明：`current` 是全局符号，但 fork 后各自有写时复制副本；慢的一侧后写只落在自己那份，另一侧的 SWITCH 值（如 child-head=114 / parent-head=331）仍在。
- 同一进程内 `current` 会被下一次 emit 覆盖，所以采集端在每次 emit 时就地写一条日志；最终只读 `current` 会丢掉早先的读数，这也是本报告保留逐 emit 快照的原因。

### 八、提前结束：只剩哪半边

- 两只测头都活到最后；本档位没有“只剩半边”的情况。

### 九、终端摘要与退出码（终端相同，差异只在退出码）

- pid 274（child-head）：exit=0，signal=None
- pid 273（parent-head）：exit=0，signal=None
- 父进程 waitpid 返回 274，status=0x0，exit_code=0


### 校验

- [PASS] epoch 0 / station-1 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [273]
- [PASS] epoch 0 / station-2 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [274]
- [PASS] epoch 1 / station-1 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [274]
- [PASS] epoch 1 / station-2 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [273]
- [PASS] epoch 0：station-1 由父进程、station-2 由子进程持有 — epoch0 分配 {'station-1': [273], 'station-2': [274]}
- [PASS] 换位档：epoch 1 至少有一个 station 换了持有进程 — 换位的 station：[1, 2]
- [PASS] 换位档：两站点的持有进程正好对调 — epoch0={1: [273], 2: [274]} epoch1={1: [274], 2: [273]}
- [PASS] 每条 END 的 station 等于该进程 epoch 0 的 home station （所以 END 靠 pid 归属，换位后按 station 会错配）
- [PASS] 每个 SWITCH 携带的 sample 等于该头自己上一 epoch 的 READ
- [PASS] child-head 在 epoch 0 / station-2 的 CONFIRM 回显了 parent-head 的读数 331 — 对方已有读数 [331, 331]
- [PASS] parent-head 在 epoch 0 / station-1 的 CONFIRM 回显了 child-head 的读数 114 — 对方已有读数 [114, 114]
- [PASS] child-head 在 epoch 1 / station-1 的 CONFIRM 回显了 parent-head 的读数 331 — 对方已有读数 [331, 331]
- [PASS] parent-head 在 epoch 1 / station-2 的 CONFIRM 回显了 child-head 的读数 114 — 对方已有读数 [114, 114]
- [PASS] 每个 CONFIRM 的 sample 都能在对方更早的 READ/SWITCH 中找到
- [PASS] 换位后同一进程在不同 epoch 复用了 local_id — parent-head 复用了 [1], child-head 复用了 [1]
- [PASS] local_id 单独跨 epoch 重复，必须加上 pid+epoch 才能唯一定位 — 重复的 id 见上表
- [PASS] child-head 读回 331 对应 parent-head 的写出
- [PASS] parent-head 读回 114 对应 child-head 的写出
- [PASS] child-head 读回 0 对应 parent-head 的写出
- [PASS] 每次管道读回都能追到对方的一次写
- [PASS] 每次 emit 都有一条独立的 `current` 快照（追加式，不覆盖前一条） — 10 快照 / 10 emit
- [PASS] 每个出过 emit 的进程都保留自己的最终快照（两个地址空间互不覆盖） — 有快照的 pid=[273, 274]
- [PASS] 两只测头的 SWITCH 快照同时存在且各自是两个不同读数 — SWITCH 快照 {274: 114, 273: 331}
- [PASS] 终端摘要与各档位一致（都是 trial ended） — 'trial ended\n'
- [PASS] 子进程退出码为 0（终端看不到，只能从退出码/日志区分） — child exit=0

RESULT: 25/25 通过
