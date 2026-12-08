# ADR-0129: 手势体系——下拉刷新、回合跳转、pinch 的阈值与让渡规则

- 状态：已接受
- 日期：2026-12-08（**补记**——机制分批落地，本篇事后记录）
- 关联决议：ADR-0123（前端骨架——capability check 协议）、ADR-0125（PDF pinch 收敛）

> **为什么补记**：三套手势的阈值都有来源（实测/踩坑），且有一条**「曾开后撤」**的决策——
> chat 的下拉刷新只在 initial 态开（focus 态与滚屏冲突）。零 ADR。

## 决策

### 1. 下拉刷新的常量与让渡规则

`src/utils/pull-to-refresh.ts:5-13,17-21,29-35,41-52,130-133,218-221`：

| 常量 | 值 |
|---|---|
| 触发阈值 | **120px** |
| 阻尼 | 0.5 |
| 最大行程 | 44px |
| arm 前容差 | 8px |
| 最短旋转时长 | 400ms |

**激活方式：capability check 而非注册表**（:17-21）——view 实现 `refresh()` 才被激活
（与 ReactiveController 的 capability-check 协议同源，ADR-0123）。

**监听策略**：
- 监听挂 `document`，`composedPath()` **穿透 shadow DOM** 找滚动容器（:41-52）；
- `touchmove` **惰性挂载**（:130-133）——不监听就不产生开销。

**开启范围与让渡**（:29-35）：
- 只开 **files / settings / chat**；
- **chat 仅 initial 态**——注释：focus 态与滚屏冲突，**曾开后撤**；
- 切 tab 丢弃进行中的手势（:218-221）。

### 2. 回合跳转（两指同向滑动）

`src/utils/chat-turn-hop-controller.ts:4-42`：

- 两指**同向**滑动 **24px** 触发；
- **一次手势只跳一步**（防连续跳）；
- 仅**粗指针 + 移动端断点**（`pointer: coarse` 且宽度 < 1024）。

### 3. pinch 几何收敛单源

`src/utils/pinch-gesture.ts:1-5`：pdf 与 image 两份实现曾**漂移**，已收敛为单一来源
（ADR-0125 §6）。

### 4. 粗指针 ≠ 视口断点

`src/utils/device.ts:3-8`：

- **触屏笔记本算桌面**（有精确指针）；
- **iPad 算移动**（粗指针）。

即设备判定用 `pointer: coarse` 媒体特性，**不是**视口宽度——两者会不一致。

### 5. scroll-jump 的阈值与模式

`src/utils/scroll-jump.ts:1-44,158-165`：

- ReactiveController，**4 个消费方共用**；
- 阈值 **300px**；
- `unify` 模式**整组显隐**（chat 三钮组）；
- FAB 用 `height: 0` 的 **sticky 锚点**（不占布局）。

### 6. chat-stream 贴底跟随的 rAF guard

`src/components/chat-stream.ts:505-523`：

- 贴底跟随用 **rAF guard 合并同帧 updated**；
- **执行前按实际距离复核**——注释：iOS/Android 惯性滚动时 scroll 事件滞后，
  否则「上去又自动下来」。

### 7. side-drawer 外壳归一

`src/utils/side-drawer.ts:1-4,104-108`：两抽屉约 140 行外壳归一；
**Lit 不支持动态标签名** `<${tag}>`，须分支展开。

## 后果

- **手势让渡是踩坑产物**：chat focus 态的下拉刷新「曾开后撤」——
  手势与原生滚动的冲突只能靠范围收窄解决，不能靠阈值调优。
- **阈值是经验值**：120px / 24px / 300px 无参数化入口，调优需改常量。
- **设备判定与视口解耦**：触屏笔记本与 iPad 的行为差异需注意——
  不能用宽度推断「是否触屏」。
- **验证**：`tests/pull-to-refresh.spec.ts`（若存在）、`tests/chat-turn-hop-controller.spec.ts`、
  `tests/scroll-jump` 相关。**手势阈值与让渡规则的真机行为难在 jsdom 测**。
