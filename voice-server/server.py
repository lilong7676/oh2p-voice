#!/usr/bin/env python3
"""本地服务端：小爱音箱 client 录音流 -> 本地 VAD/ASR 唤醒 -> DeepSeek 对话 -> 音箱 TTS。

唤醒方式：不用 KWS 小模型，直接 VAD 断句 + SenseVoice 识别，匹配唤醒词文本。
这样「你好小智，今天天气怎么样」一句话就能直接进对话，不用分两步。

链路：
  client 麦克风 -> ws -> Silero VAD（断句）-> SenseVoice（识别）
    -> 文本里出现唤醒词 -> DeepSeek chat（关闭思考）-> tts_play.sh 播放
"""

import asyncio
import datetime
import json
import os
import re
import sys
from collections import deque
import time
import uuid

import httpx
import numpy as np
import sherpa_onnx
import websockets

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.environ.get("XIAOAI_MODEL_DIR", os.path.join(BASE_DIR, "models"))
ASR_DIR = os.path.join(MODEL_DIR, "sensevoice")
API_KEY_FILE = os.environ.get(
    "DEEPSEEK_API_KEY_FILE", os.path.expanduser("~/.config/deepseek/api_key")
)
SAMPLE_RATE = 16000

VAD_GAIN = 12.0
PREROLL_SEC = 0.5   # 段前补一段音频，避免句首轻声被 VAD 切掉
CHIME_CMD = "aplay -D default /data/open-xiaoai/chime.wav"
CHIME_MUTE = 0.7
WAIT_TIMEOUT = 12.0  # 只说了唤醒词时，等下一句的时限

WEATHER_KEYWORDS = ["天气", "下雨", "带伞", "温度", "气温", "冷不冷", "热不热", "几度", "风大"]
WEATHER_PLACE = "深圳宝安"
WEATHER_LAT, WEATHER_LON = 22.56, 113.88  # 小爱自己报的位置：广东深圳宝安

WMO = {
    0: "晴", 1: "晴间多云", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨",
    56: "冻毛毛雨", 57: "强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷暴", 96: "雷暴伴冰雹", 99: "强雷暴伴冰雹",
}

_weather_cache = {"at": 0.0, "text": ""}


async def weather_context():
    now = time.time()
    if now - _weather_cache["at"] < 600 and _weather_cache["text"]:
        return _weather_cache["text"]
    try:
        r = await http.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": WEATHER_LAT,
                "longitude": WEATHER_LON,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "timezone": "Asia/Shanghai",
                "forecast_days": 2,
            },
            timeout=12,
        )
        r.raise_for_status()
        j = r.json()
        cur = j["current"]
        d = j["daily"]
        text = (
            f"{WEATHER_PLACE}实时：{WMO.get(cur['weather_code'], '未知')}，"
            f"{cur['temperature_2m']:.0f}°C，湿度 {cur['relative_humidity_2m']:.0f}%，"
            f"风速 {cur['wind_speed_10m']:.0f} km/h。"
            f"今天：{d['temperature_2m_min'][0]:.0f}~{d['temperature_2m_max'][0]:.0f}°C，"
            f"{WMO.get(d['weather_code'][0], '未知')}，降雨概率 {d['precipitation_probability_max'][0]}%。"
            f"明天：{d['temperature_2m_min'][1]:.0f}~{d['temperature_2m_max'][1]:.0f}°C，"
            f"{WMO.get(d['weather_code'][1], '未知')}，降雨概率 {d['precipitation_probability_max'][1]}%。"
        )
        _weather_cache.update(at=now, text=text)
        return text
    except Exception as e:
        print(f"[天气失败] {e}", flush=True)
        return ""

WAKE_WORDS = ["你好小智", "你好小志", "你好小知", "小智小智", "小志小志", "嗨小智"]
TRIGGER_WORDS = ["召唤小志", "召唤小智"]  # 小爱唤醒后说这个，打断小爱接管

SYSTEM_PROMPT = (
    "你叫「小志」，是一个装在家里小米智能音箱上的第三方语音助手，由 DeepSeek 的 deepseek-flash 模型驱动，"
    "不是小米官方的小爱同学，和小米公司没有关系。"
    "用户是用嘴跟你说话，你的回答会被直接朗读出来：回答要口语、简短，控制在两三句话以内；"
    "不要用 Markdown、列表、代码块或表情符号；拿不准的事就直说不知道，不要编。"
    "被问到你是谁、什么模型、谁做的，就照实说是小志、跑在 DeepSeek 的 deepseek-flash 上，不要冒充小米的产品。"
)

AUDIO_CONFIG = {
    "pcm": "noop",
    "channels": 1,
    "bits_per_sample": 16,
    "sample_rate": SAMPLE_RATE,
    "period_size": 160,
    "buffer_size": 480,
}

PUNCT = re.compile(r"[\s，。！？、,.!?；;：:…··\"'“”‘’()（）\-]+")

API_KEY = os.environ.get("DEEPSEEK_API_KEY") or open(API_KEY_FILE).read().strip()
http = httpx.AsyncClient(timeout=30)

print("加载 ASR 模型...", flush=True)
asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{ASR_DIR}/model.int8.onnx",
    tokens=f"{ASR_DIR}/tokens.txt",
    num_threads=4,
    use_itn=True,
    language="zh",
)
print("模型就绪", flush=True)


def make_vad():
    c = sherpa_onnx.VadModelConfig()
    c.silero_vad.model = f"{MODEL_DIR}/silero_vad.onnx"
    c.silero_vad.threshold = 0.20
    c.silero_vad.min_silence_duration = 0.6
    c.silero_vad.min_speech_duration = 0.25
    c.silero_vad.window_size = 512
    c.sample_rate = SAMPLE_RATE
    return sherpa_onnx.VoiceActivityDetector(c, buffer_size_in_seconds=25)


def make_request(command, payload=None):
    return json.dumps(
        {
            "Request": {
                "id": str(uuid.uuid4()),
                "command": command,
                "payload": payload,
            }
        }
    )


def clean(text):
    return PUNCT.sub("", text)


def dedup(t):
    """SenseVoice 在低信噪比下会把句首重复一遍，这里折叠掉"""
    for _ in range(2):
        for k in range(2, 7):
            if len(t) >= 2 * k and t[:k] == t[k:2 * k]:
                t = t[k:]
                break
        else:
            break
    return t


def transcribe(audio):
    peak = float(np.max(np.abs(audio))) or 1.0
    a = audio * (0.8 / peak)
    s = asr.create_stream()
    s.accept_waveform(SAMPLE_RATE, a)
    asr.decode_stream(s)
    return s.result.text.strip()


def match_wake(text):
    """返回 (是否唤醒, 唤醒词之后的内容)"""
    t = clean(text)
    for w in WAKE_WORDS:
        i = t.find(w)
        if i >= 0:
            rest = t[i + len(w):]
            return True, rest
    return False, ""


async def chat(history, extra_system=""):
    sys_text = (
        SYSTEM_PROMPT
        + f"\n当前时间：{datetime.datetime.now():%Y-%m-%d %H:%M}（周{'一二三四五六日'[datetime.datetime.now().weekday()]}）"
    )
    if extra_system:
        sys_text += "\n" + extra_system
    payload = {
        "model": "deepseek-flash",
        "messages": [{"role": "system", "content": sys_text}] + history,
        "thinking": {"type": "disabled"},
        "max_tokens": 300,
    }
    r = await http.post(
        "https://api.deepseek.com/chat/completions",
        headers={"Authorization": f"Bearer {API_KEY}"},
        json=payload,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def parse_instruction(ev):
    """从小爱事件里取出 (namespace, name, payload)"""
    data = ev.get("data")
    if not isinstance(data, dict):
        return None, None, {}
    raw = data.get("NewLine")
    if not raw:
        return None, None, {}
    try:
        j = json.loads(raw)
    except Exception:
        return None, None, {}
    h = j.get("header", {})
    return h.get("namespace"), h.get("name"), j.get("payload", {})


class Session:
    def __init__(self, ws, peer):
        self.ws = ws
        self.peer = peer
        self.vad = make_vad()
        self.mode = "idle"  # idle | waiting（只说了唤醒词，等下一句）
        self.wait_until = 0.0
        self.mute_until = 0.0
        self.chunks = 0
        self.history = []
        self.ring = deque()
        self.ring_len = 0
        self.speaking = False
        self.preroll = np.zeros(0, dtype=np.float32)

    async def on_audio(self, samples):
        now = time.time()
        if now < self.mute_until:
            return

        self.chunks += 1
        self.pk = max(getattr(self, "pk", 0.0), float(np.max(np.abs(samples))))
        if self.chunks % 1000 == 0:
            print(f"[音量] 3 秒内峰值 {self.pk:.4f} 模式={self.mode}", flush=True)
            self.pk = 0.0
        if self.chunks % 600 == 0:
            print(f"[状态] 块={self.chunks} 模式={self.mode}", flush=True)

        scaled = samples * VAD_GAIN
        self.vad.accept_waveform(scaled)

        # 只保留最近 1 秒，用于句首补音频
        self.ring.append(scaled)
        self.ring_len += len(scaled)
        while self.ring_len - len(self.ring[0]) >= int(PREROLL_SEC * SAMPLE_RATE) and len(self.ring) > 1:
            self.ring_len -= len(self.ring.popleft())

        speaking = self.vad.is_speech_detected()
        if speaking and not self.speaking:
            pre = np.concatenate(self.ring)
            self.preroll = pre[-int(PREROLL_SEC * SAMPLE_RATE):]
        self.speaking = speaking

        while not self.vad.empty():
            seg = self.vad.front
            audio = np.asarray(seg.samples, dtype=np.float32)
            self.vad.pop()
            if self.preroll.size:
                audio = np.concatenate([self.preroll, audio])
                self.preroll = np.zeros(0, dtype=np.float32)
            await self.on_segment(audio)

        if self.mode == "waiting" and time.time() > self.wait_until:
            print("[超时] 只听到唤醒词，没等到下一句", flush=True)
            self.mode = "idle"

    async def native_takeover(self, text):
        """小爱被唤醒后说了触发词：打断小爱，换成我们接管"""
        t = clean(text)
        rest = ""
        for w in TRIGGER_WORDS:
            i = t.find(w)
            if i >= 0:
                rest = t[i + len(w):]
                break
        print(f"[接管] 小爱听到触发词，剩余：{rest or '(无)'}", flush=True)
        # 不要重启 mico_aivs_lab（会让 mipns 不再读麦克风），也不要 killall miplayer（会杀掉我们自己的 TTS）。
        # 小爱的回答走 mediaplayer，我们自己的 TTS 走 miplayer，所以反复 stop mediaplayer 是安全的。
        await self.suppress_xiaoai()
        await self.ws.send(make_request("run_shell", CHIME_CMD))
        self.mute_until = time.time() + CHIME_MUTE
        if len(rest) >= 2:
            await self.answer(rest)
        else:
            self.mode = "waiting"
            self.wait_until = time.time() + WAIT_TIMEOUT

    async def suppress_xiaoai(self):
        """接管：先停当前播放，再重启 mico_aivs_lab 把这个 dialog 整个取消，避免它接着念新回答"""
        stop = "ubus call mediaplayer player_play_operation '{\"action\":\"stop\"}' >/dev/null 2>&1"
        try:
            await self.ws.send(make_request("run_shell", stop))
            await self.ws.send(
                make_request("run_shell", "/etc/init.d/mico_aivs_lab restart >/dev/null 2>&1")
            )
        except websockets.ConnectionClosed:
            return
        await asyncio.sleep(1.6)
        try:
            await self.ws.send(make_request("run_shell", stop))
        except websockets.ConnectionClosed:
            return

    async def on_segment(self, audio):
        if audio.size < SAMPLE_RATE * 0.25:
            return
        text = transcribe(audio)
        if not text:
            return
        t = clean(text)
        print(f"[听到] {text} ({audio.size / SAMPLE_RATE:.1f}s)", flush=True)

        if self.mode == "waiting":
            self.mode = "idle"
            await self.answer(text)
            return

        hit, rest = match_wake(text)
        if not hit:
            return

        print(f"[唤醒] {text}", flush=True)
        await self.ws.send(make_request("run_shell", CHIME_CMD))
        self.mute_until = time.time() + CHIME_MUTE
        if len(rest) >= 2:
            await self.answer(rest)
        else:
            self.mode = "waiting"
            self.wait_until = time.time() + WAIT_TIMEOUT

    async def answer(self, text):
        print(f"[提问] {text}", flush=True)
        self.history.append({"role": "user", "content": text})
        self.history = self.history[-12:]
        extra = ""
        if any(k in text for k in WEATHER_KEYWORDS):
            w = await weather_context()
            if w:
                extra = f"下面是本地实时天气数据，回答时直接用它，不要再说查不到：{w}"
                print(f"[天气] {w}", flush=True)
        t0 = time.time()
        try:
            reply = await chat(self.history, extra)
        except Exception as e:
            print(f"[对话失败] {e}", flush=True)
            await self.say("我这边连不上大脑了，稍后再试", 2.0)
            return
        cost = time.time() - t0
        print(f"[回答 {cost:.1f}s] {reply}", flush=True)
        self.history.append({"role": "assistant", "content": reply})
        reply = re.sub(r"[*#`_>]+", "", reply)
        reply = re.sub(r"\s+", " ", reply).strip()[:180]
        await self.say(reply, 0.45 * len(reply) + 1.5)

    async def say(self, text, speak_time):
        self.mute_until = time.time() + speak_time
        safe = text.replace("'", "").replace("\n", " ")
        await self.ws.send(make_request("run_shell", f"/usr/sbin/tts_play.sh '{safe}'"))


async def handle(ws):
    peer = ws.remote_address
    print(f"[连接] {peer}", flush=True)
    sess = Session(ws, peer)

    await ws.send(make_request("start_recording", AUDIO_CONFIG))
    print(f"[{peer}] 已请求开始录音", flush=True)

    async def keep_recording():
        while True:
            await asyncio.sleep(5)
            try:
                await ws.send(make_request("start_recording", AUDIO_CONFIG))
            except websockets.ConnectionClosed:
                return

    keep_task = asyncio.create_task(keep_recording())

    try:
        async for msg in ws:
            if isinstance(msg, str):
                obj = json.loads(msg)
                if "Event" in obj:
                    ev = obj["Event"]
                    name = ev.get("event")
                    if name == "instruction":
                        ns, iname, payload = parse_instruction(ev)
                        if ns == "SpeechRecognizer" and iname == "RecognizeResult" and payload.get("is_final"):
                            results = payload.get("results") or []
                            text = (results[0].get("text") if results else "").strip()
                            if text:
                                print(f"[小爱识别] {text}", flush=True)
                                ct = clean(text)
                                if sess.mode == "idle" and any(w in ct for w in TRIGGER_WORDS):
                                    await sess.native_takeover(text)
                    elif name == "kws":
                        print(f"[端侧KWS] {str(ev.get('data'))[:100]}", flush=True)
                    elif name != "playing":
                        print(f"[事件] {name}", flush=True)
                elif "Response" in obj:
                    res = obj["Response"]
                    if res.get("code") not in (None, 0):
                        print(f"[指令失败] {str(res)[:120]}", flush=True)
                continue

            obj = json.loads(msg)
            st = obj.get("Stream") if isinstance(obj, dict) else None
            if st is None and isinstance(obj, dict) and "tag" in obj:
                st = obj
            if not st or st.get("tag") != "record":
                continue

            pcm = np.asarray(st["bytes"], dtype=np.uint8).tobytes()
            samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            if samples.size:
                await sess.on_audio(samples)
    except websockets.ConnectionClosed:
        pass
    finally:
        keep_task.cancel()
        print(f"[断开] {peer}", flush=True)


async def main():
    async with websockets.serve(handle, "0.0.0.0", 4399, max_size=None):
        print("监听 ws://0.0.0.0:4399", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
