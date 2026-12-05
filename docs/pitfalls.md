# 踩过的坑

按"会浪费你多少时间"排序。

## 1. 拿错 pth 做热启动 → `The parameters of the pretrain model ... do not match`

Applio 里有两种完全不同的 `.pth`：

| 文件 | 是什么 | 用途 |
|---|---|---|
| `logs/<exp>/G_2333333.pth` | **训练检查点**（含 optimizer 状态） | 只能用它热启动/续训 |
| `logs/<exp>/<exp>_200e_13000s.pth` | 导出的**轻量模型**（键名是 `model`） | 只能用来推理 |

把轻量模型传给 `--pretrain-g`，加载时会直接报架构不匹配（因为键前缀不同）。
续训要用 `G_*.pth`。

## 2. `ModuleNotFoundError: No module named 'data_utils'`

Applio 的训练子进程用 `spawn` 起，工作目录和 `sys.path` 不一定带着 `rvc/train`。
在 `rvc/train/train.py` 顶部补两条：

```python
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")))
```

`train/patch_applio.py` 会自动做这件事。

## 3. 没有 tensorboard 就起不来

训练只在写日志时用 `SummaryWriter`，但 import 失败会直接崩。
用空实现顶替（比装一个完整 tensorboard 划算得多）：

```python
try:
    from torch.utils.tensorboard import SummaryWriter
except Exception:
    class SummaryWriter:
        def __init__(self, *a, **k): pass
        def __getattr__(self, name):
            def _noop(*a, **k): return None
            return _noop
```

注意 `__getattr__` 必须返回可调用的空函数，否则 `writer.add_image(...)` 会 AttributeError。

## 4. PowerShell 把空字符串参数吞了 → `sys.argv[13]` IndexError

Applio 的 `train.py` 用**位置参数** `sys.argv[1..14]`。从 PowerShell 传
`... "" false` 时，`""` 会被丢掉，后面全部错位。

解决：用 Python 的 `subprocess.run([...])` 传数组（`train/run_train.py` 就是这么做的），
或者用 `cmd /c` 显式加引号。

## 5. 显存换页：从 2.5 步/秒掉到 0.1 步/秒

`cache_data_in_gpu=true` 会把整个训练集的 mel 预先塞进显存。
8 GB 卡上：

| 素材 | batch | 缓存 | 结果 |
|---|---|---|---|
| 30 分钟 | 8 | 开 | 7.6 GB，正常 |
| 40 分钟 | 8 | 开 | 超过 8 GB，开始换页，慢 5–40 倍 |

判断方法：看每步耗时是不是突然从 0.4 秒变成 3 秒以上。
解决：素材别超过 30 分钟（带缓存），或者关缓存用 40 分钟。

> 顺带：跑训练时把其他吃显存的程序关掉（浏览器硬件加速、ComfyUI、TTS 服务）。
> 实测多占 1.2 GB 就能让 30 分钟的配置开始抖动。

## 6. 削波素材混进训练集

游戏语音和 TTS 输出里，"峰值刚好顶到 1.0"的片段比例不低。
这种片段训练进去，模型会学到失真特征（尤其在气声和爆破音上）。

`dataset/prepare.py` 默认 `--peak-max 0.995` 直接扔掉。**丢掉的片段别心疼**，
它们本来就在素材里占少数。

## 7. faiss 索引太大

索引大小随素材条数线性增长：658 条 → 360 MB。
GitHub 单文件上限 100 MB，直接提交会被拒（要用 LFS）。
索引属于"模型产物"，本来也不该进代码仓库。

## 8. XP3 索引被加密

`xp3_tool.py` 只处理**明文索引**。如果 `info` 报 `未知的索引标志位`，
说明索引本身也被加密了，需要先还原索引（例如 xp3-brute 这类工具），
拿到明文 index 之后再用本工具导出。

## 9. Ogg 页 CRC 对不上但看起来能播

只看头部 `OggS` 会把误判的 key 当成正解，解出来的音频"能播但爆音"。
`decrypt_ogg_pages.py --verify-crc` 会重算整页 CRC32（多项式 `0x04C11DB7`，
无反射、初值 0），对不上就换下一个 key。

慢一点，但能保证解出来的字节和原始文件完全一致（`tests/smoke.py` 就在验证这一点）。

## 10. 名字长度字段的含义不统一

XP3 的 `info` 段里，文件名长度有些打包器写**字符数**、有些写**字节数**（UTF-16）。
猜错的话文件名会被截断成半截（`voice/a.ogg` → `voice`）。

判定办法：按两种长度各切一次，看谁能正好让下一个 chunk 落在 `segm` 上。
`xp3_tool.py` 里就是这么处理的。
