# 原生唤醒分析：为什么改不了唤醒词

很多人想给小爱换个唤醒词（比如「你好小志」），结论是：**做不到，不是配置问题**。下面是拆机后的证据。

## 唤醒引擎在哪

```
/usr/lib/libflexkws.so
/usr/share/mipns/vpm/json_segment/flexkws.json5
/usr/share/mipns/vpm/json_segment/conf/kws_common_*/...
```

`flexkws.json5` 定义了整条音频前处理链（dereverb、iva、hpf、decoder、inference……），真正判断唤醒词的是 `conf/kws_common_*` 里那套东西。

## 唤醒词是「烤」进去的

以 `kws_common_0.0.17_level2_int8_static_faster_af_addue_prewkp` 为例：

| 文件 | 内容 |
|---|---|
| `olabel2words.txt` | `xiaoaitongxue 2` —— 整个文件就这一行 |
| `phones.txt` | `SIL aa ai filler iao ong t ue x_1 x_2 #0 #1` —— 只有 10 个音素，全是「小爱同学」用得到的 |
| `HCLG.fst.txt` | 11 个状态的小解码图，路径就是 x-i-ao / ai / t-ong / x-ue |
| `decoder.conf` | `--keyword-seq-string=1,2`、`--pre-wkp-olabel=9` |
| `final.onnx` | 1.1MB 的声学模型 |

也就是说，**唤醒词不是字符串配置，而是由音素集 + 解码图 + 声学模型共同定义的**。「你好小志」需要 n、i、h、ao、zh 这些音素，模型里根本没有。换词等于重新训练一套 KWS 模型，得走小米内部的训练流程。

社区三个 OH2P 项目（cc-bridge、xiaozhi-aec、doubao-speaker）都没做这件事，也说明了同一个结论。

## 能借用的东西

### 唤醒事件

`/tmp/mico_aivs_lab/event.log` 每次唤醒会写：

```json
{"header":{"name":"Wakeup","namespace":"SpeechWakeup"},"payload":{...}}
```

### 小爱自己的 ASR

`/tmp/mico_aivs_lab/instruction.log`：

```json
{"header":{"name":"RecognizeResult","namespace":"SpeechRecognizer"},
 "payload":{"is_final":true,"results":[{"text":"今天天气怎么样"}]}}
```

**必须过滤 `is_final:true`**，否则中间结果会重复触发。

## 本项目怎么用

两条路：

1. **主路径**：小爱被唤醒后听触发词。服务端从小爱的 `RecognizeResult` 里找「召唤小智 / 召唤小志」，命中就把这轮对话取消，换成自己的 ASR 和回答。
2. **备用**：本地 VAD + SenseVoice 一直跑，识别出的文本里出现「你好小智」也算唤醒。灵敏度一般，但不需要小爱参与。

触发词匹配用 `clean()` 去掉标点后再 `find()`，所以「召唤小智今天天气」和「召唤小智，今天天气」都能取到后半句当问题。

## 把唤醒事件转发给服务端

client 只监听 `/tmp/open-xiaoai/kws.log`（格式 `u64@keyword`）。在音箱上跑一个小循环就能把原生唤醒接进去：

```sh
touch /tmp/open-xiaoai/kws.log
tail -F /tmp/mico_aivs_lab/event.log | while read -r line; do
  case "$line" in
    *'"name":"Wakeup","namespace":"SpeechWakeup"'*)
      echo "$(date +%s)$(cut -d' ' -f1 /proc/uptime | tr -d '.')@wakeup" \
        >> /tmp/open-xiaoai/kws.log ;;
  esac
done
```

注意：**写脏行会让 client 的 monitor task panic**（它直接 `parse::<u64>().unwrap()`），所以时间戳必须是纯数字。

## 接管时为什么要重启 mico_aivs_lab

只停播放（`player_play_operation stop`）停得掉当前这一句，但小爱已经把这轮对话排进队列，会接着念它的新回答，和我们的 TTS 叠在一起，听起来像机器人、断断续续。

所以接管流程是：

1. `ubus call mediaplayer player_play_operation '{"action":"stop"}'`
2. `ubus call mico_aivs_lab restart`（重启服务直接取消这轮 dialog）
3. 等 1.6 秒
4. 再 stop 一次
5. 提示音
6. 我们的回答

`cc-bridge` 警告过重启 `mico_aivs_lab` 可能让 `mipns` 不再读麦克风、要重启设备才恢复。我们这台实测重启后采集、增益、TTS 都正常，但连续多次重启的长期影响没有验证。
