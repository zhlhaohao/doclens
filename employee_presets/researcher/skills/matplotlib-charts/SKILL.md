---
name: matplotlib-charts
description: "任务要求报告带图（至少 N 张图 / 图表）时使用：用 matplotlib 把正文里的真实数据画成 PNG，嵌回 Markdown。只画数据图表，不用文生图、不用 Mermaid。"
metadata:
  display_name: "数据图表绘制"
---

# 数据图表绘制

任务要求：{图表要求}

## 适用范围

- 只在**任务明示要图**时加载（「至少 5 张图」「带 3 个图表」）。没要求不要主动加图。
- 图 = 用 matplotlib 从**正文里的真实数据**画出来的数据图表。不是文生图、不是 Mermaid、不是 ASCII 示意。
- 一张图只表达一组数据。不要把同一组数字换个样式再画一遍凑数。

## 铁律

1. **先写脚本，再运行，最后嵌入**。脚本放产物目录 `tmp/fig<N>.py`，图片存 `figures/fig<N>-<主题>.png`。
2. 脚本开头固定三行（无显示环境 + 中文字体）：
   ```python
   import matplotlib
   matplotlib.use("Agg")
   import matplotlib.pyplot as plt
   plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC"]
   plt.rcParams["axes.unicode_minus"] = False
   ```
3. **图上的数字必须与正文一致**，且是本次实际检索/读取到的（带 [n] 来源）。不凭记忆造数据点。
   - 来源只给区间（「超过 1000 万」）或需要换算时，图上该点标「≈」并在图注写「推算值，依据：<来源原文>」；**不要把推算值当成精确值画**。正文表格里的同一数字也要标「≈（推算）」。
4. 每张图有：标题、轴标签（折线/柱状）、图例（多序列）、单位；图下写一行来源（`数据来源：[1][3]`）。
5. **绘图脚本总共不超过 10 次工具调用**（写脚本 + 运行 + 看结果）。画不出来就如实写进「局限与待补充」，不要换文生图或 Mermaid 顶替。

## 图型选择

| 要表达的内容 | 图型 | 关键参数 |
|---|---|---|
| 时间趋势（市场规模逐年、增速） | 折线 `plot` | 多序列加 `marker`；标注数据截止日 |
| 多对象单指标对比（竞品份额） | 横向柱状 `barh` | 按值排序；数值标在柱端 |
| 构成占比（产业链利润分布） | 环形 `pie` + `wedgeprops` |少于 3 类不画，改用表格 |
| 两组指标的关系（价格 vs 评分） | 散点 `scatter` | 每点标对象名 |
| 多维对比（3 个竞品 × 5 个维度） | 分组柱状（多 series）| 维度 ≤6，超过拆图 |
| 分布（样本集中度） | 直方图 `hist` | 注明样本量 n |

**表格优于图的情况**：精确数值多、维度少、没有可比对象——保留表格，不要为凑数画图。

## 脚本骨架

```python
# tmp/fig1.py
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC"]
plt.rcParams["axes.unicode_minus"] = False

# 数据：与正文一致，来源 [1][2]
years = [2020, 2021, 2022, 2023, 2024]
size_bn = [12.3, 15.1, 19.8, 24.5, 30.2]   # 亿元，来源 [1]

fig, ax = plt.subplots(figsize=(7, 4), dpi=150)
ax.plot(years, size_bn, marker="o", linewidth=2)
for x, y in zip(years, size_bn):
    ax.annotate(f"{y}", (x, y), textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8)
ax.set_title("市场规模（2020–2024）")
ax.set_xlabel("年份")
ax.set_ylabel("亿元")
ax.grid(axis="y", alpha=0.3)
fig.tight_layout()
fig.savefig("figures/fig1-市场规模.png")
print("saved figures/fig1-市场规模.png")
```

运行（Git Bash）：`python tmp/fig1.py`。路径相对产物目录时先 `cd` 到产物目录，或在脚本里写绝对路径。

## 嵌入正文

在报告对应小节末尾：

```markdown
![图 1：市场规模 2020–2024（亿元）](figures/fig1-市场规模.png)

*图 1：市场规模逐年增长，CAGR 约 25%。数据来源：[1]。*
```

- 路径相对**产物目录**（和 .md 同级）。宿主按「产物目录里的图片文件 + 正文引用」统计图数。
- 图注编号连续（图 1、图 2…），正文至少有一处提到「见图 N」。

## 没有绘图环境时

- `python: command not found` 或 `ModuleNotFoundError: matplotlib`：试一次 `pip install matplotlib`。
- 仍不行 → **不换文生图、不画 Mermaid**；在产物「局限与待补充」写明「绘图环境不可用（具体报错），N 张图未能生成」，并保留绘图脚本在 `tmp/`（数据与图型都已就绪，可离线复跑）。
