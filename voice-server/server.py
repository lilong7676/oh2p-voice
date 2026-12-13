#!/usr/bin/env python3
"""小志：小爱音箱的语音助手服务端。

链路：
  client 麦克风 -> ws -> Silero VAD（断句）-> SenseVoice（识别）
    -> 唤醒判定（小爱原生触发词 / 本地「你好小智」）-> Pi agent -> tts_play.sh

大脑是 Pi（pi coding agent），它自带工具、会话记忆和 MCP：
  pi --print --session-id voice ... "<问题>"
"""

import asyncio
import json
import os
import re
import sys
import time
import uuid
from collections import deque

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

# ---- Pi agent ----
PI_BIN = os.environ.get("PI_BIN", os.path.expanduser("~/.local/node/bin/pi"))
PI_CWD = os.path.join(BASE_DIR, "voice-agent")
PI_AGENT_DIR = os.path.join(PI_CWD, ".pi-agent")
PI_SESSION = os.environ.get("PI_SESSION", "voice")
PI_MODEL = os.environ.get("PI_MODEL", "deepseek/deepseek-flash")
PI_TIMEOUT = float(os.environ.get("PI_TIMEOUT", "60"))

VAD_GAIN = 12.0
PREROLL_SEC = 0.5
CHIME_CMD = "aplay -D default /data/open-xiaoai/chime.wav"
CHIME_MUTE = 0.35
WAIT_TIMEOUT = 12.0
VERBOSE = os.environ.get("XIAOAI_VERBOSE") == "1"
CONTINUE_TIMEOUT = 8.0   # 半句话后等用户继续的时限
CAPTURE_TIMEOUT = 3.0    # 接管后等本地识别补全的基础时限，说话中会自动延长
UNFINISHED_TAILS = ("是", "叫", "有", "和", "跟", "的", "在", "把", "被", "让", "给", "对", "从", "往", "向", "与", "或", "而", "但", "因为", "所以", "如果", "虽然", "就是", "那个", "然后")
FRAGMENT_CUES = ("然后", "那个", "就是", "还有", "而且", "帮我", "想问", "请问", "再帮", "嗯", "呃")

WAKE_WORDS = ["你好小智", "你好小志", "你好小知", "小智小智", "小志小志", "嗨小智"]
TRIGGER_WORDS = ["召唤小志", "召唤小智", "呼叫小智", "呼叫小志"]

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

print("加载 ASR 模型...", flush=True)
asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
    model=f"{ASR_DIR}/model.int8.onnx",
    tokens=f"{ASR_DIR}/tokens.txt",
    num_threads=4,
    use_itn=True,
    language="zh",
)
print("模型就绪", flush=True)

pi_lock = asyncio.Lock()


def make_vad():
    c = sherpa_onnx.VadModelConfig()
    c.silero_vad.model = f"{MODEL_DIR}/silero_vad.onnx"
    c.silero_vad.threshold = 0.20
    c.silero_vad.min_silence_duration = 0.9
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
            return True, t[i + len(w):]
    return False, ""


def looks_unfinished(text):
    """小爱的识别经常在一句话中间就出 final，看结尾判断是不是没说完"""
    t = clean(text)
    if not t:
        return True
    return any(t.endswith(c) for c in UNFINISHED_TAILS)


def strip_wake(text):
    """去掉本地识别文本开头的唤醒词/触发词，返回后面的内容；没找到返回 None"""
    raw = text.strip()
    # 先按标点切开，把开头像唤醒/触发语的短句整段丢掉。
    # 这样「小爱同学大放小志，我家有两只猫」也能正确切出后半句
    parts = [p for p in re.split(r"[，,。.!！?？、\s]+", raw) if p]
    dropped = False
    while len(parts) > 1:
        p = clean(parts[0])
        if len(p) <= 15 and any(w in p for w in ("小爱", "同学", "召唤", "呼叫")):
            parts.pop(0)
            dropped = True
        else:
            break
    if dropped and parts:
        return "，".join(parts)

    t = clean(raw)
    best = -1
    for w in WAKE_WORDS + TRIGGER_WORDS:
        i = t.rfind(w)
        if i >= 0:
            best = max(best, i + len(w))
    if best < 0:
        # 名字一般还能听对：「召唤小智」->「大放小志」
        for w in ("小志", "小智", "小知"):
            i = t.find(w)
            if 0 <= i <= 12 and ("小爱" in t[:i] or "同学" in t[:i]):
                best = max(best, i + len(w))
    return t[best:] if best >= 0 else None


def is_fragment(text):
    """看起来像没说完的半句：太短，或结尾是连接词/语气词"""
    t = clean(text)
    if not t:
        return True
    if any(t.endswith(c) for c in FRAGMENT_CUES):
        return True
    if len(t) <= 3:
        # 问句/结束语气通常已经说完了
        if t.endswith(("吗", "呢", "了", "几", "什么", "谁", "哪")):
            return False
        return True
    return False


def clean_reply(text):
    """把 Pi 的 Markdown 输出压成能直接朗读的一句话"""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    text = re.sub(r"[*#`_>|]+", "", text)
    text = re.sub(r"^\s*[-•]\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*\d+[.、)]\s*", "", text, flags=re.M)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:300]


async def ask_pi(text):
    """调用 Pi agent，返回 (回答, 错误信息)"""
    env = {
        **os.environ,
        "PATH": os.path.expanduser("~/.local/node/bin") + ":" + os.environ.get("PATH", ""),
        "DEEPSEEK_API_KEY": API_KEY,
        "PI_CODING_AGENT_DIR": PI_AGENT_DIR,
    }
    args = [
        PI_BIN,
        "--print",
        "--session-id",
        PI_SESSION,
        "--model",
        PI_MODEL,
        "--thinking",
        "off",
        text,
    ]
    async with pi_lock:
        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                cwd=PI_CWD,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except Exception as e:
            return None, f"启动失败: {e}"
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=PI_TIMEOUT)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None, f"超时 {PI_TIMEOUT:.0f}s"
        if proc.returncode != 0:
            return None, (err or b"").decode("utf-8", "ignore")[-300:]
        return out.decode("utf-8", "ignore").strip(), None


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
        self.mode = "idle"
        self.wait_until = 0.0
        self.mute_until = 0.0
        self.chunks = 0
        self.pk = 0.0
        self.ring = deque()
        self.ring_len = 0
        self.speaking = False
        self.preroll = np.zeros(0, dtype=np.float32)
        self.pending = ""
        self.pending_until = 0.0
        self.last_voice_at = 0.0
        self.native_rest = ""
        self.capture_until = 0.0

    async def on_audio(self, samples):
        now = time.time()
        if now < self.mute_until:
            return

        self.chunks += 1
        peak = float(np.max(np.abs(samples)))
        self.pk = max(self.pk, peak)
        if peak > 0.02:
            self.last_voice_at = now
        if self.chunks % 1000 == 0:
            print(f"[音量] 30 秒内峰值 {self.pk:.4f} 模式={self.mode}", flush=True)
            self.pk = 0.0
        if self.chunks % 600 == 0:
            print(f"[状态] 块={self.chunks} 模式={self.mode}", flush=True)

        scaled = samples * VAD_GAIN
        self.vad.accept_waveform(scaled)

        # 环形缓冲，用于句首补音频
        self.ring.append(scaled)
        self.ring_len += len(scaled)
        while (
            self.ring_len - len(self.ring[0]) >= int(PREROLL_SEC * SAMPLE_RATE)
            and len(self.ring) > 1
        ):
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
        if self.mode == "continuing" and time.time() > self.pending_until:
            print(f"[超时] 半句话没有下文，丢弃：{self.pending}", flush=True)
            self.pending = ""
            self.mode = "idle"
        if self.mode == "capturing":
            if self.speaking or now - self.last_voice_at < 0.8:
                self.capture_until = now + 1.5
            elif now > self.capture_until:
                rest = self.native_rest
                self.native_rest = ""
                self.mode = "idle"
                print(f"[超时] 本地没补全，退回小爱的识别：{rest or '(无)'}", flush=True)
                if rest:
                    await self.handle_query(rest)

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
        now = time.time()
        # 小爱按短指令断句，经常在句子中间就出 final。用户还在说、或这句明显没说完时，
        # 先别答，等本地 ASR 把整句收全，否则一开口就会把后半句静音吃掉
        still_talking = self.speaking or now - self.last_voice_at < 0.3
        wait_local = still_talking or (bool(rest) and looks_unfinished(rest))
        await self.suppress_xiaoai()
        if wait_local:
            self.native_rest = rest
            self.mode = "capturing"
            self.capture_until = time.time() + CAPTURE_TIMEOUT
            print("[接管] 这句还没说完，等本地识别补全", flush=True)
            return
        await self.ws.send(make_request("run_shell", CHIME_CMD))
        self.mute_until = time.time() + CHIME_MUTE
        if len(rest) >= 2:
            await self.handle_query(rest)
        else:
            self.mode = "waiting"
            self.wait_until = time.time() + WAIT_TIMEOUT

    async def suppress_xiaoai(self):
        """停播放，再重启 mico_aivs_lab 把这轮 dialog 整个取消"""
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
        if VERBOSE:
            print(f"[听到] {text} ({audio.size / SAMPLE_RATE:.1f}s)", flush=True)

        if self.mode == "capturing":
            rest = strip_wake(text)
            if rest is None:
                rest = self.native_rest
                print("[接管] 本地没听到触发词，退回小爱的识别", flush=True)
            self.native_rest = ""
            self.mode = "idle"
            print(f"[接管-补全] {rest or '(无)'}", flush=True)
            await self.ws.send(make_request("run_shell", CHIME_CMD))
            self.mute_until = time.time() + CHIME_MUTE
            if len(clean(rest or "")) >= 2:
                await self.handle_query(rest, ack=False)
            else:
                self.mode = "waiting"
                self.wait_until = time.time() + WAIT_TIMEOUT
            return

        if self.mode == "continuing":
            await self.handle_query(text)
            return

        if self.mode == "waiting":
            self.mode = "idle"
            await self.handle_query(text)
            return

        hit, rest = match_wake(text)
        if not hit:
            return
        print(f"[听到] {text} ({audio.size / SAMPLE_RATE:.1f}s)", flush=True)

        print(f"[唤醒] {text}", flush=True)
        await self.ws.send(make_request("run_shell", CHIME_CMD))
        self.mute_until = time.time() + CHIME_MUTE
        if len(rest) >= 2:
            await self.handle_query(rest)
        else:
            self.mode = "waiting"
            self.wait_until = time.time() + WAIT_TIMEOUT

    async def handle_query(self, text, ack=True):
        """片段就等用户继续说，完整了才交给 Pi"""
        if self.pending:
            text = f"{self.pending}，{text}"
            self.pending = ""
        if is_fragment(text):
            self.pending = text
            self.pending_until = time.time() + CONTINUE_TIMEOUT
            self.mode = "continuing"
            print(f"[片段] 先等用户说完：{text}", flush=True)
            if ack:
                await self.ws.send(make_request("run_shell", CHIME_CMD))
                self.mute_until = time.time() + 0.6
            return
        await self.answer(text)

    async def answer(self, text):
        print(f"[提问] {text}", flush=True)
        t0 = time.time()
        reply, err = await ask_pi(text)
        if not reply:
            print(f"[对话失败] {err}", flush=True)
            await self.say("我这边卡住了，等下再试", 2.0)
            return
        cost = time.time() - t0
        reply = clean_reply(reply)
        print(f"[回答 {cost:.1f}s] {reply}", flush=True)
        if not reply:
            await self.say("我没想好怎么回答", 1.5)
            return
        await self.say(reply, 0.45 * len(reply) + 1.5)

    async def say(self, text, speak_time):
        self.mute_until = time.time() + speak_time
        # 不用 tts_play.sh：它会自己改软音量，而且比小爱响
        safe = text.replace("'", "").replace('"', "").replace("\n", " ")
        await self.ws.send(make_request("run_shell", f"/data/open-xiaoai/say.sh '{safe}'"))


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
                        if (
                            ns == "SpeechRecognizer"
                            and iname == "RecognizeResult"
                            and payload.get("is_final")
                        ):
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
    print(f"Pi: {PI_BIN} · session={PI_SESSION} · model={PI_MODEL}", flush=True)
    async with websockets.serve(handle, "0.0.0.0", 4399, max_size=None):
        print("监听 ws://0.0.0.0:4399", flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
