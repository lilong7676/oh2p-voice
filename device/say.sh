#!/bin/sh
# 用音箱自带 TTS 说话，音量对齐小爱（绕开 tts_play.sh，它会自己改软音量）
# 用法: say.sh "要说的话"
# 可用 TTS_SOFTVOL 覆盖音量，默认 150（mysoftvol 的范围 0..255）

TEXT="$1"
TTS_SOFTVOL="${TTS_SOFTVOL:-150}"

. /usr/share/libubox/jshn.sh

json_init
json_load "$(ubus call mibrain text_to_speech "{\"text\":\"$TEXT\",\"save\":1}")"
json_get_var info info
json_init
json_load "$info"
json_get_var path path

[ -f "$path" ] || exit 1

OLD=$(amixer cget numid=176 2>/dev/null | sed -n 's/.*values=\([0-9]*\).*/\1/p' | head -1)
# 旧值异常（比如被别的东西压到接近静音）时回到出厂默认 190
[ -n "$OLD" ] && [ "$OLD" -ge 50 ] || OLD=190

amixer cset numid=176 "$TTS_SOFTVOL" >/dev/null 2>&1
miplayer -f "$path"
amixer cset numid=176 "${OLD:-190}" >/dev/null 2>&1

rm -f "$path"
