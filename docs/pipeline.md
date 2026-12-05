# 逐步说明

每一步都在做什么判断、失败了怎么回退。

---

## 1. 从 XP3 里把音频拿出来

KiriKiri 的 `.xp3` 是一个"归档 + 索引"结构：文件数据连续堆在中间，末尾是一张索引表。

```bash
python xp3/xp3_tool.py info game.xp3
```

看到 `entries: 2910`、`extensions: [['.ogg', 2910]]` 就说明索引读到了。
如果报 `未知的索引标志位`，索引本身被加密了 —— 本工具只处理明文索引。

```bash
python xp3/xp3_tool.py extract game.xp3 -o raw/ -e .ogg
```

导出的文件**播放器放不出来**，因为每个 Ogg 页都用一个不同的单字节 XOR key 加密过。

## 2. 逐页解密

```bash
python xp3/decrypt_ogg_pages.py -i raw/ -o ogg/ --verify-crc --report report.json
```

原理：对每一页尝试 256 个 key，用 Ogg 页结构校验（`OggS`、version=0、
头类型只用低 3 位、lacing 表加起来等于页长、serial 前后一致）筛出候选，
再用整页 CRC32 确认。

判断成败看 `report.json`：

```json
{ "stats": { "total": 2910, "ogg_ok": 2910, "ogg_bad": 0 }, "failed": [] }
```

`ogg_bad > 0` 说明有页解不出来（通常是 key 不止单字节，或者那几页是别的格式）。
先听一下失败的样本再决定要不要特殊处理。

## 3. 按角色分目录（人工）

一个游戏里往往有几十个角色，语音按文件名前缀能大致分开（例如 `yn_` / `ar_` / `sys_`）。
分目录这步没法自动化 —— 需要听，或者看剧本文件里的说话人标记。

> 这一步决定了后面训练的是"谁的音色"，跳过了就会练出一个混合体。

## 4. 素材质检

```bash
python dataset/prepare.py -i ogg/char_a/ -o dataset/ --minutes 30
```

它在筛：

| 规则 | 默认 | 为什么 |
|---|---|---|
| 时长 1.5–7 秒 | `--min-dur/--max-dur` | 太短学不到音色，太长会被切碎 |
| 峰值 ≤ 0.995 | `--peak-max` | 削波片段会教模型学失真 |
| 峰值 ≥ 0.05 | `--peak-min` | 近乎无声 |
| 静音帧 ≤ 45% | `--max-silence` | 静音也会被当特征 |
| 首尾静音剪掉 | 固定 | 提高有效信息密度 |
| 峰值归一到 −1 dBFS | 固定 | 统一电平，避免模型学到"响度"这个无关变量 |

输出里会带 `_report.json`，明确告诉你每种原因丢了多少。

**素材量的取舍**（8 GB 显存）：

- 30 分钟：能开 GPU 缓存，训练最快
- 40 分钟：必须关缓存，速度差不多但更省事
- 2 小时以上：8 GB 卡上不现实，除非愿意跑十几个小时

## 5. 训练

```bash
python train/patch_applio.py --applio-root ../Applio
python train/run_train.py --applio-root ../Applio --exp myvoice \
    --data ./dataset --epochs 200 --batch 8 --cache-on-gpu
```

第一次训练用底模（`rvc/models/pretraineds/pretrained_v2/f0G40k.pth` / `f0D40k.pth`），
`--resume` 会从该实验最新的 `G_*.pth` 接着练。

观察两个数：

- **每步耗时**：8 GB 卡上正常 0.4 秒/步左右；突然变成 3 秒以上就是换页了
- **loss**：不要跨实验比（热启动会重置判别器的尺度），只看同一次运行里是不是还在降

每 `--save-every` 轮会存一个轻量 pth：`myvoice_25e_1625s.pth` 这种。
**不要**拿它去续训，续训要用 `G_*.pth`。

## 6. 建索引（faiss）

Applio 训练时会一起做特征提取，索引落在 `logs/<exp>/*.index`。
索引把"训练集的音色特征"存成可检索的邻居表，推理时用来约束音色。

- 素材越多索引越大：658 条约 360 MB
- `index_rate` 越高，结果越贴素材（也更贴原素材的咬字和口音）

## 7. 推理

```bash
python infer/convert.py --applio-root ../Applio \
    --model ../Applio/logs/myvoice/myvoice_200e_13000s.pth \
    --index ../Applio/logs/myvoice/myvoice.index \
    --input in.wav --output out.wav --pitch 0
```

参数经验：

| 场景 | pitch | index_rate | protect |
|---|---|---|---|
| 女声 → 女声 | 0 | 0.7 | 0.33 |
| 男声 → 女声 | +12 | 0.7 | 0.33 |
| 唱歌（音域宽） | 0 或 ±12 | 0.6 | 0.4 |
| 追求"像素材" | — | 0.85 | 0.25 |

`f0_method` 默认 `rmvpe`，稳且省显存；`crepe` 更准但慢。

## 8. 检验

不要只看一条样例就下结论。建议：

1. 同一句话用 3–5 个不同 epoch 的检查点各转一遍，横向对比
2. 找**训练集里没有的句子**（比如别的角色台词、日常口语）测泛化
3. 长句、疑问句、感叹句各一条 —— 情绪变化处最容易露馅
