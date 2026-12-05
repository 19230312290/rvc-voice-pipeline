# RVC Voice Pipeline

从**游戏语音归档**到**可用声线模型**的完整流水线：XP3 提取 → 逐页解密 → 素材质检 → RVC 训练 → 批量推理。

写给想复现「把一个角色/声优的音色练成 RVC 模型」的人，尤其是遇到这几个具体问题的人：

- XP3 里的音频被**逐页单字节 XOR** 加密，播放器能放，直接拷出来是乱码
- 几千个切片质量参差不齐（**削波**、太长、大片静音），直接扔进训练会毁掉音色
- 8 GB 显存上训练**反复换页**，从 2.5 步/秒掉到 3 秒/步
- Applio 在 Windows / 无 tensorboard 环境下报 `No module named 'data_utils'`
- 训练到一半想**热启动续训**，结果拿错 pth（导出的轻量模型 vs 训练用的 G）

> **配套项目**：[chat-voice-sender](https://github.com/19230312290/chat-voice-sender)
> —— 练好的声线怎么用出去（把音频送进微信 / QQ / 钉钉，变成真正的语音条）

## 流水线

```
游戏 .xp3
   │  xp3/xp3_tool.py extract
   ▼
加密的 .ogg（每页一个单字节 XOR key）
   │  xp3/decrypt_ogg_pages.py
   ▼
可播放的 .ogg ──（人工/脚本按角色分目录）
   │  dataset/prepare.py
   ▼
训练集（16-bit PCM，剪静音、去削波、归一化、按时长配额）
   │  train/patch_applio.py  +  train/run_train.py
   ▼
logs/<exp>/<exp>_<epoch>e_<step>s.pth  （轻量模型）
   │  infer/convert.py
   ▼
转换后的音频（配音 / 唱歌素材）
```

## 环境

| 依赖 | 用途 | 说明 |
|---|---|---|
| Python 3.10–3.12 | 全部脚本 | 3.13 上部分音频库还不齐 |
| ffmpeg / ffprobe | 转码 / 探时长 | 必须在 PATH 里 |
| numpy, soundfile | 读写音频 | `pip install -r requirements.txt` |
| librosa | 剪静音 / RMS | 不装也能跑（有降级实现） |
| Applio（RVC 训练框架） | 训练 / 推理 | `git clone https://github.com/IAHispano/Applio` |
| 一块 ≥6 GB 显存的 N 卡 | 训练 | 30 分钟素材在 8 GB 卡上刚好 |

## 快速开始

```bash
pip install -r requirements.txt

# 1) 看归档里有什么（索引必须是明文的，加密索引先用 xp3-brute 之类还原）
python xp3/xp3_tool.py info game.xp3 --list 5
python xp3/xp3_tool.py extract game.xp3 -o raw/ -e .ogg

# 2) 解密（逐页猜 key + Ogg 结构/CRC 校验）
python xp3/decrypt_ogg_pages.py -i raw/ -o ogg/ --verify-crc --report report.json

# 3) 质检 + 裁剪（建议按角色分目录后再跑）
python dataset/prepare.py -i ogg/char_a/ -o dataset/ --minutes 30

# 4) 给 Applio 打补丁 + 训练
python train/patch_applio.py --applio-root ../Applio
python train/run_train.py --applio-root ../Applio --exp myvoice \
    --data ./dataset --epochs 200 --batch 8 --cache-on-gpu \
    --pretrain-g ../Applio/rvc/models/pretraineds/pretrained_v2/f0G40k.pth \
    --pretrain-d ../Applio/rvc/models/pretraineds/pretrained_v2/f0D40k.pth

# 5) 续训（自动找最新的 G_*.pth）
python train/run_train.py --applio-root ../Applio --exp myvoice --epochs 100 --resume

# 6) 推理
python infer/convert.py --applio-root ../Applio \
    --model ../Applio/logs/myvoice/myvoice_200e_13000s.pth \
    --index ../Applio/logs/myvoice/myvoice.index \
    --input in.wav --output out.wav --pitch 0
```

## 实测数据（RTX 5060 Laptop 8 GB / 40k 模型）

| 素材量 | batch | GPU 缓存 | 显存 | 速度 | 说明 |
|---|---|---|---|---|---|
| 30 分钟 | 8 | 开 | ~7.6 GB | **2.5 步/秒** | 8 GB 卡上的甜点 |
| 40 分钟 | 8 | 开 | >8 GB | 3–19 秒/步 | 换页抖动，不可用 |
| 40 分钟 | 8 | 关 | ~6.1 GB | **2.2 步/秒** | 数据放内存，反而稳 |
| 30 分钟 | 8 | 开 | — | 200 轮 ≈ 1 小时 56 分 | 13,000 步 |
| 40 分钟 | 8 | 关 | — | 100 轮 ≈ 65 分钟 | 8,600 步 |

> 结论：**显存够就开缓存、素材控制在 30 分钟内**；素材更多时关缓存，
> 不要为了让 40 分钟素材塞进显存去换页——那比关缓存慢 5 倍以上。

## 素材质检到底在筛什么

2910 个切片里，过检的约 2600 个（约 2.6 小时），被扔掉的：

- **削波**：峰值顶到 0 dBFS。这类片段数量比想象中多得多
  （实测某个 TTS 输出目录里 17 个文件有 12 个削波，游戏语音也有类似比例）
- **太短（<1.5 秒）**：学不到音色
- **太长（>7 秒）**：RVC 会切碎，长句里情绪变化反而变成噪声
- **静音占比过高**：模型会把静音当特征，推理时出现"漏字"

## 这个仓库里**没有**什么

- ❌ 模型权重（`.pth` / `.index`）
- ❌ 任何游戏音频或转换后的样本
- ❌ 具体角色/作品的配置

原因：声线模型本质是对**真人声优声音的克隆**，训练素材又是**商业游戏**的版权内容。
公开分发权重同时踩"人格权/声音权"和"著作权"两条线，不合适的。

工具本身是通用的：你可以用它处理你有权使用的素材（自己录的、已授权的、公版音频）。

## 目录

```
xp3/
  xp3_tool.py            XP3 索引解析 / 按后缀导出
  decrypt_ogg_pages.py   逐页单字节 XOR 解密 + Ogg 结构 / CRC 校验
dataset/
  prepare.py             质检 + 剪静音 + 归一化 + 时长配额
train/
  patch_applio.py        给 Applio 打补丁（tensorboard stub / sys.path）
  run_train.py           组装训练参数（避开空参数坑）+ 续训
infer/
  convert.py             批量音色转换
tests/
  smoke.py               自造 XP3 / 加密 Ogg 做往返测试，不需要游戏资源
docs/
  pipeline.md            逐步说明 + 每步在做什么判断
  pitfalls.md            踩过的坑清单
```

## 测试

```bash
python tests/smoke.py
```

会自己造一个假 XP3 和一段"逐页加密"的 Ogg，验证解析、导出、解密三条路径。
不需要游戏文件，也不需要 GPU。

## 许可

MIT（脚本部分）。**不授权**任何人用它去克隆未获授权的声音。

## 免责

仅供学习音频格式、训练流程之用。请自行确认素材来源合法；因使用本工具产生的
版权 / 人格权纠纷与作者无关。

