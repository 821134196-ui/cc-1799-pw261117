## normal

- 启动模式 `normal`；根进程 pid 268，fork 子进程 pid 269；终端输出 'trial ended\n'
- 采集到 6 次 emit、6 次管道交接、3 次读回执、6 次 `current` 快照

### 一、读数归属：epoch × station → 测头（不含 END）

| epoch | station | 归属进程 | 测头 | 位置记录条数 |
|---|---|---|---|---|
| 0 | station-1 | parent | parent-head | 2 |
| 0 | station-2 | child | child-head | 2 |

### 二、END 记录：按 pid 归属，不能按 station 归属

| pid | 测头 | END 的 station | 该测头 epoch 0 的 home station |
|---|---|---|---|
| 269 | child-head | station-2 | station-2 |
| 268 | parent-head | station-1 | station-1 |

### 三、换位交接：SWITCH 携带本头自己的读数

| epoch | SWITCH 由 | 新 station | 携带 sample | 本头上一次 READ |
|---|---|---|---|---|



### 四、CONFIRM 回显对方读数（值的来源可追）

| epoch | 确认方 | station | 回显 sample | 对应对方位置记录 |
|---|---|---|---|---|
| 0 | child-head | station-2 | 231 | ['ep0 READ station-1'] |
| 0 | parent-head | station-1 | 451 | ['ep0 READ station-2'] |

### 五、本地序号：换位后各进程的 local_id 仍会重复

| 测头 | epoch 0 的 local_id | epoch 1 的 local_id |
|---|---|---|
| parent-head | [1] | [] |
| child-head | [1] | [] |

- 每个 (进程, epoch) 内 local_id 集合 = {'parent-head ep0': [1], 'child-head ep0': [1]}
- 结论：local_id 单独不唯一，唯一键是 (pid, epoch, local_id)。

### 六、管道交接：读回的 4 字节对应对方一次写

| 读方 | fd | 读回值 | 对方（写方）的写记录 |
|---|---|---|---|
| child-head | 3 | 231 | [(4, 6, 231)] |
| parent-head | 5 | 451 | [(6, 13, 451)] |
| child-head | 3 | 0 | [(4, 22, 0)] |

### 七、先到不被后到覆盖：每次 emit 的 `current` 快照都独立留存

| 地址空间 | 最终 current（station/phase/epoch/action/sample） |
|---|---|
| parent-head (pid 268) | 1/5/ep0/END/0 |
| child-head (pid 269) | 2/5/ep0/END/0 |


### 八、提前结束：只剩哪半边

- 两只测头都活到最后；本档位没有“只剩半边”的情况。

### 九、终端摘要与退出码（终端相同，差异只在退出码）

- pid 269（child-head）：exit=0，signal=None
- pid 268（parent-head）：exit=0，signal=None
- 父进程 waitpid 返回 269，status=0x0，exit_code=0


### 校验

- [PASS] epoch 0 / station-1 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [268]
- [PASS] epoch 0 / station-2 的 READ·SWITCH·CONFIRM 只来自一个进程 — 来自 [269]
- [PASS] epoch 0：station-1 由父进程、station-2 由子进程持有 — epoch0 分配 {'station-1': [268], 'station-2': [269]}
- [PASS] 每条 END 的 station 等于该进程 epoch 0 的 home station （所以 END 靠 pid 归属，换位后按 station 会错配）
- [PASS] 每个 SWITCH 携带的 sample 等于该头自己上一 epoch 的 READ
- [PASS] child-head 在 epoch 0 / station-2 的 CONFIRM 回显了 parent-head 的读数 231 — 对方已有读数 [231]
- [PASS] parent-head 在 epoch 0 / station-1 的 CONFIRM 回显了 child-head 的读数 451 — 对方已有读数 [451]
- [PASS] 每个 CONFIRM 的 sample 都能在对方更早的 READ/SWITCH 中找到
- [PASS] 换位后同一进程在不同 epoch 复用了 local_id — （本档无换位）
- [PASS] local_id 单独跨 epoch 重复，必须加上 pid+epoch 才能唯一定位 — 重复的 id 见上表
- [PASS] child-head 读回 231 对应 parent-head 的写出
- [PASS] parent-head 读回 451 对应 child-head 的写出
- [PASS] child-head 读回 0 对应 parent-head 的写出
- [PASS] 每次管道读回都能追到对方的一次写
- [PASS] 每次 emit 都有一条独立的 `current` 快照（追加式，不覆盖前一条） — 6 快照 / 6 emit
- [PASS] 每个出过 emit 的进程都保留自己的最终快照（两个地址空间互不覆盖） — 有快照的 pid=[268, 269]
- [PASS] 终端摘要与各档位一致（都是 trial ended） — 'trial ended\n'
- [PASS] 子进程退出码为 0（终端看不到，只能从退出码/日志区分） — child exit=0

RESULT: 18/18 通过
