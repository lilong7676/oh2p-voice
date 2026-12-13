# OH2P Voice

给小米智能音箱 Pro（OH2P）加一个自己的语音助手：**唤醒用小爱原生的**，识别和对话跑在家里的 Linux 主机上，回答用音箱自己的 TTS。

- 唤醒：小爱原生引擎（最稳），说「小爱同学，召唤小志，现在树莓派内存多少」
- 识别：Sherpa-ONNX SenseVoice（本地，不联网）
- 大脑：[Pi](https://pi.dev) coding agent，模型 `deepseek-flash`（关思考）。自带 shell 工具、会话记忆和 MCP，能查状态、写脚本、跑命令
- 说话：`device/say.sh` 调用音箱自带 TTS，并把音量压到和小爱一致（`tts_play.sh` 会自己改软音量，偏响）

## 它是怎么工作的

```
「小爱同学，召唤小志，今天天气怎么样」
        │
        ▼
小爱原生唤醒 + ASR（设备端）
        │  触发词从 /tmp/mico_aivs_lab/instruction.log 的 RecognizeResult 里读
        ▼
音箱 client（Rust）──ws──▶ 主机 server.py
                              ├─ Silero VAD 断句
                              ├─ SenseVoice 识别
                              ├─ 触发词匹配「召唤小智 / 小志」
                              └─ pi --print --session-id voice "问题"
        ◀── run_shell ────────┘
            停小爱播放 → 重启 mico_aivs_lab 取消这轮 → 提示音 → tts_play.sh
```

备用的唤醒方式：直接说「你好小智，……」也能触发（本地 ASR 文本匹配），灵敏度一般。

## 前提

- 一台已经刷好 Open-XiaoAI 补丁、能 SSH 的 OH2P（刷机见 [docs/flashing.md](docs/flashing.md)）
- 一台常开的 Linux 主机（我用的是树莓派 5），Node.js 22.19+
- 一个 DeepSeek API key（`platform.deepseek.com`）

## 快速开始

### 1. 下载模型

```bash
mkdir -p models/sensevoice && cd models

# SenseVoice（约 229MB，只用得到 int8 和 tokens）
curl -LO https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2
tar -xjf sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2 \
    --strip-components=1 -C sensevoice \
    sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/model.int8.onnx \
    sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tokens.txt
rm sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2

# Silero VAD（约 2.3MB）
curl -LO https://github.com/idootop/open-xiaoai/releases/download/vad-kws-models/models.zip
unzip -j models.zip silero_vad.onnx
rm models.zip
```

### 2. Python 环境 + Pi

```bash
python3 -m venv .venv
./.venv/bin/pip install -r voice-server/requirements.txt

# Pi（自带工具、会话记忆、MCP）
npm install -g --ignore-scripts @earendil-works/pi-coding-agent
```

Pi 的默认路径是 `~/.local/node/bin/pi`，不在 PATH 里的话启动服务时用 `PI_BIN` 指定。

语音风格和人设写在 `voice-agent/.pi-agent/APPEND_SYSTEM.md`，会话固定为 `voice`（存在于 `voice-agent/.pi-agent/sessions/`，删掉就是清空记忆）。

### 3. DeepSeek key

```bash
mkdir -p ~/.config/deepseek
echo 'sk-你的key' > ~/.config/deepseek/api_key
chmod 600 ~/.config/deepseek/api_key
```

### 4. 配置

编辑 `voice-server/server.py` 顶部：

| 想改什么 | 变量 |
|---|---|
| 本地唤醒词 | `WAKE_WORDS` |
| 小爱触发词 | `TRIGGER_WORDS` |
| Pi 路径 / 会话 / 模型 | `PI_BIN` / `PI_SESSION` / `PI_MODEL`（环境变量） |

### 5. 启动服务

```bash
# 先用前台跑一遍，确认模型能加载
./.venv/bin/python voice-server/server.py

# 没问题再装成 systemd 服务（记得改里面的绝对路径）
sudo cp voice-server/xiaoai-server.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now xiaoai-server
journalctl -u xiaoai-server -f
```

如果主机开了防火墙，记得放行 4399。

### 6. 音箱端

```bash
# client（Rust 版，来自 open-xiaoai）
ssh root@音箱 'mkdir -p /data/open-xiaoai'
curl -L -o /tmp/client https://gitee.com/idootop/artifacts/releases/download/open-xiaoai-client/client
scp /tmp/client root@音箱:/data/open-xiaoai/client

# 服务器地址
ssh root@音箱 'echo "ws://你的主机IP:4399" > /data/open-xiaoai/server.txt'

# 开机脚本 + 提示音
scp device/init.sh root@音箱:/data/init.sh
scp device/say.sh root@音箱:/data/open-xiaoai/say.sh
scp device/chime.wav root@音箱:/data/open-xiaoai/chime.wav
ssh root@音箱 'chmod +x /data/open-xiaoai/client /data/open-xiaoai/say.sh /data/init.sh'
```

重启音箱，然后说「小爱同学，召唤小志，现在几点了」。

## 目录

```
voice-server/   server.py、systemd 单元、requirements
device/         音箱端 init.sh、say.sh（TTS 音量对齐）、提示音
scripts/        刷机（aarch64 + qemu）、从备份生成补丁、备份、日志
docs/           刷机、原生唤醒分析、坑位记录
```

## 已知限制

- 唤醒必须带「小爱同学」——原生唤醒词改不了，原因见 [docs/native-wake.md](docs/native-wake.md)
- 接管时会重启 `mico_aivs_lab` 取消这一轮对话；社区警告这可能影响麦克风，实测正常但长期未知
- 没有连续对话，一问一唤醒
- 没接原厂 AEC 增强音频，远场一般
- SenseVoice 在低信噪比下会重复句首，代码里做了折叠
- Pi 以启动用户的权限跑，没有内置沙箱；语音触发等于屋里任何人都能让它执行命令，介意的话套 Docker
- 会话会一直累积，聊多了需要手动清理（删 `voice-agent/.pi-agent/sessions/`）

## 参考与致谢

- [idootop/open-xiaoai](https://github.com/idootop/open-xiaoai)：补丁构建、client、协议
- [eastwoodnet/xiaoai-flash-linux](https://github.com/eastwoodnet/xiaoai-flash-linux)：Linux 刷机工具
- [Zyrrrrr2k/oh2p-cc-bridge](https://github.com/Zyrrrrr2k/oh2p-cc-bridge)：PDM 增益、instruction.log、mediaplayer 停止
- [ChouMax-1989/oh2p-xiaozhi-aec](https://github.com/ChouMax-1989/oh2p-xiaozhi-aec)：原厂 AEC 增强音频的思路
- [k2-fsa/sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx)：SenseVoice / Silero VAD

## License

MIT，见 [LICENSE](LICENSE)。不包含任何小米固件、密钥或账号信息。
