"""わざと壊した写しを照合し、compat_check.py が見つけられるかを確かめる。

    uv run python evaluation/mutation_check.py

リポジトリは変えない。一時フォルダーの写しを1か所ずつ壊し、並行に照合する。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = "src/stackchan_sim"
ONE_ITEM = {"ex": "ex_check.py", "ex2": "ex_check_2.py", "live": "ex_live_check.py", "live2": "ex_live_check_2.py",
            "apps": "apps_check.py", "apps2": "apps_check_2.py",
            "setup": "setup_check.py", "setup2": "setup_check_2.py"}

# (ファイル, 元の文字列, 壊した文字列, 照合する部分, 不一致になるはずの項目)
MUTATIONS = [
    (f"{SRC}/web/m5stack_remote.py", "self._close_call(clear=False)", "self._close_call()",
     "detail", "本体で電話を切ると、吹き出しは残る。相手が切ると消える"),
    (f"{SRC}/web/esp32_http.py", "        if self._is_free():\n            self._transport.close()\n        else:", "        if True:\n            self._transport.close()\n        else:",
     "detail", "話している間は、黙っている接続も、答えの後に切らない接続も切らない"),
    (f"{SRC}/web/esp32_http.py", "        if not self._is_free():\n            self._watch(_POLL_S)\n        elif", "        if",
     "detail", "話している間は、黙っている接続も、答えの後に切らない接続も切らない"),
    (f"{SRC}/web/simloop.py", "_AFTER_SPEECH_S = 0.2", "_AFTER_SPEECH_S = 0.0",
     "detail", "話し終わってから次の要求まで 0.2 秒あく"),
    (f"{SRC}/web/simloop.py", "if move is not None and not self._reactions.dizzy:", "if move is not None:",
     "product", "なで続ける間も待機中の首の動きは続き、振っている間は続かない"),
    (f"{SRC}/m5stack_avatar.py", "rotation=-rotation", "rotation=max(-rotation, 0)",
     "product", "表情で両目の向きが左右対称に変わる"),
    (f"{SRC}/m5stack_motion.py", "if angle is not None and at_rest:", "if False:",
     "product", "止まったあとに首の力を抜く"),
    (f"{SRC}/m5stack_motion.py", "_STALL_LAG = 8", "_STALL_LAG = 3",
     "product", "短い間だけ押さえたときと、目標の近くで押さえたときは、首の保護が働かない"),
    (f"{SRC}/m5stack_motion.py", "_STALL_CHECKS = 2", "_STALL_CHECKS = 0",
     "product", "短い間だけ押さえたときと、目標の近くで押さえたときは、首の保護が働かない"),
    (f"{SRC}/web/simloop.py", "self._motion.pitch.limits = before.pitch.limits", "pass",
     "product", "首が押さえられたときの保護"),
    (f"{SRC}/web/m5stack_remote.py", "if can_show(payload):", "if payload[:2] == b'\\xff\\xd8':",
     "scenario5", "映像モードにする前に写真が届き、映像の間に電話が来る"),
    (f"{SRC}/web/esp32_http.py", "_CLOSE_WAIT_S = 2.0", "_CLOSE_WAIT_S = 0.0",
     "scenario5", "つないだまま何も送らない客と、答えを受け取っても切らない客"),
    (f"{SRC}/web/esp32_http.py", "if len(self._waiting) == 1:", "if True:",
     "scenario5", "つないだまま何も送らない客と、答えを受け取っても切らない客"),
    (f"{SRC}/web/ai_stackchan_screen.py", "return self._registering_at == self._sim.utterances", "return self._registering_at is not None",
     "ai2", "ウェイクワードの登録の途中で話すと、登録は取りやめになる"),
    (f"{SRC}/web/ai_stackchan_screen.py", "        elif not self._awaits_new_word:", "        else:",
     "ai2", "ウェイクワードの有効化と登録"),
    (f"{SRC}/web/ai_stackchan_screen.py", "sim.memory.store(wake_word=True)", "sim.memory._values.update(wake_word=True)",
     "ai2", "登録したウェイクワードは、電源を入れ直しても残る"),
    (f"{SRC}/m5stack_motion.py", "MAX_ROTATION = 1000", "MAX_ROTATION = 1500",
     "product", "連続回転の速さは値に比例し (±1000 まで)、0 で止まり、上下は回らず、角度の指定で戻る"),
    (f"{SRC}/web/simloop.py", "        self._robot.free_pan()\n", "",
     "product", "連続回転の速さは値に比例し (±1000 まで)、0 で止まり、上下は回らず、角度の指定で戻る"),
    (f"{SRC}/web/m5stack_radio.py", "self._longest = max(self._longest, len(data))", "self._longest = max(20, len(data))",
     "setup", "通知の1つの長さは、それまでの一番長い書き込みに合わせ、短い書き込みでは縮めない"),
    (f"{SRC}/web/m5stack_radio.py", "and name in self._subscribed:", "and name:",
     "setup", "通知は、受け取ると頼んだ相手にだけ届く"),
    (f"{SRC}/web/m5stack_radio.py", "            self._values[name] = part\n", "",
     "setup", "設定の特性を読むと、最後に通知した内容が返る"),
    (f"{SRC}/web/m5stack_setup.py", "_LOWEST_5GHZ = 4900", "_LOWEST_5GHZ = 4901",
     "setup", "見つからず、周波数が 4900 以上の整数だったときだけ not_2g4"),
    (f"{SRC}/web/m5stack_setup.py", "        if self._connecting:\n            await self._notify_failure", "        if False:\n            await self._notify_failure",
     "setup", "接続中の状態は 0、接続中の setWifi は busy で断り、今の接続は続ける"),
    (f"{SRC}/web/m5stack_setup.py", "self._timers.append((now + 6.0, self._hush))", "pass",
     "setup", "確かめる間は「Verifying...」、失敗すると悲しい顔で「Connect Failed. Try again?」"),
    (f"{SRC}/web/m5stack_setup.py", "        if self._is_talking_to_app:\n            self._clear()", "        if self._next_count is None:\n            self._clear()",
     "setup", "確かめている途中で切れると、成功しても再起動しない"),
    (f"{SRC}/web/m5stack_wifi.py", "if self._joined:\n", "if False:\n",
     "setup", "つながっても番地がもらえなければ、30 秒で dhcp_timeout"),
    (f"{SRC}/web/m5stack_wifi.py", "len(ssid.encode()) <= _MAX_SSID", "len(ssid) <= _MAX_SSID",
     "setup", "ssid は 1〜32 バイト。空と 33 バイトは invalid_ssid"),
    (f"{SRC}/m5stack_avatar.py", "            feature.set(y=feature.y + self._breath)\n            if self._blinks and name != \"mouth\":\n                feature.set", "            if self._blinks and name != \"mouth\":\n                feature.set",
     "setup2", "呼吸で動いた顔のずれは切れても戻らず、つなぎ直した後の呼吸はそのずれの上で動く"),
    (f"{SRC}/m5stack_avatar.py", '_LIMITS = {"weight"', '_LIMITS = {"rotation": (0, 3600), "weight"',
     "apps2", "顔の開き、大きさは範囲の端に止めるが、位置と向きは止めず、x だけの位置と文字の値は無視する"),
    (f"{SRC}/web/m5stack_control.py", "nesting_limit=_NESTING_LIMIT", "nesting_limit=100",
     "apps2", "途中で切れた JSON、コメント、深すぎる入れ子、配列は、読めた所も使わずに捨てる"),
    (f"{SRC}/web/m5stack_radio.py", "if packet[0] not in (0, self._id):", "if packet[0] != self._id:",
     "apps", "宛先 0 は、全員に宛てたものとして受ける"),
    (f"{SRC}/web/m5stack_radio.py", "self._control.sync_angle = False", "self._control.sync_angle = True",
     "apps", "続けて届いても、今の角度から動き直さず勢いを保つ"),
    (f"{SRC}/web/m5stack_radio.py", "_SEND_PERIOD_S = 0.05", "_SEND_PERIOD_S = 0.1",
     "apps", "送信側は 50 ミリ秒ごとに、宛先、今の角度、速さ 800、レーザー 0 を送る"),
    (f"{SRC}/web/m5stack_radio.py", "if channel == self._channel and self._is_receiver:", "if self._is_receiver:",
     "apps", "ほかのチャンネルの電波は届かない"),
    (f"{SRC}/web/m5stack_radio.py", "elif index != self._next or", "elif",
     "apps", "順番が違う断片は捨て、最初から送り直せば受ける"),
    (f"{SRC}/web/m5stack_radio.py", "_MAX_VALUE = 512", "_MAX_VALUE = 2048",
     "apps", "512 バイトを超える書き込みは断る"),
    (f"{SRC}/web/m5stack_radio.py", "    face_alive = True", "    face_alive = False",
     "apps", "顔はまばたきと呼吸をし、なでても表情は変わらない"),
    (f"{SRC}/m5stack_animation.py", "            part.teleport(value, now)\n", "",
     "apps", "途中で長さだけを送ると、色はその場で止まる"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", 'if self._window_kind in ("", kind):', "if True:",
     "live", "QR を出している間は、タイマーの残りを出さない"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "round(100 * self.loudness)", "70",
     "live", "アラームの音は、今の音量で鳴る"),
    (f"{SRC}/web/simloop.py", "if self.occupied or (self.speaking and self.voice_level is None):", "if self.occupied or self.speaking:",
     "live", "声を出している間も、すぐに答える"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "boot_s -= MCP_WAIT_S", "pass",
     "live", "MCP サーバーの登録がなければ、再起動は約1秒で済む"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_MAX_START = 60 * 1024", "_MAX_START = 600 * 1024",
     "live", "始める要求が60KBを超えると、送らずに終える"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "await sim.change_gain(self._robot.loudness)", "pass",
     "live", "話している途中で音量を下げると、残りの声も小さくなる"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "mcp_timeout_s = 30.0", "mcp_timeout_s = 50.0",
     "live2", "MCP サーバーが30秒答えなければ、時間切れのエラーを返す"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "if self._audio_since is None or len(sound) != _FRAME_BYTES:", "if len(sound) != _FRAME_BYTES:",
     "live", "会話していない間のマイクの音は送らない"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "return (self.volume / 255) ** 2", "return self.volume / 255",
     "live", "音量を下げると、続きの声が小さくなる"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "            await sim.stop_audio()", "            pass",
     "live", "会話を終えると、残りの声を鳴らさない"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_MAX_QUEUED_BYTES = 512 * 1024", "_MAX_QUEUED_BYTES = 2048 * 1024",
     "live", "1回に100KB、合わせて512KBを超える声が届くと、会話を終える"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_RECONNECT_S = 5.0", "_RECONNECT_S = 2.0",
     "live", "切れると「Connecting...」に戻り、5秒ごとにつなぎ直す"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_IDLE_TIMEOUT_S = 60.0", "_IDLE_TIMEOUT_S = 90.0",
     "live", "60秒話さないと終える。文字の届いた会話で延び、空白だけでは延びない"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", '.strip(" \\t\\n\\v\\f\\r")', "",
     "live", "60秒話さないと終える。文字の届いた会話で延び、空白だけでは延びない"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "if not robot.session.plays:  # else there is no beep", "if True:",
     "live", "会話中に上を押すと、音を待たずに終え、つなぎ直して待つ"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "response.continued = response.continued or response.completed", "pass",
     "live", "答えはすぐ返し、続きは response.completed の後に1回だけ頼む"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_FRAME_S = 0.02", "_FRAME_S = 0.04",
     "live", "会話中だけ、マイクの音を20ミリ秒ずつ送る"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "            await robot.session.pause()", "            pass",
     "live", "ほかのページへ行くと会話を終えて切り、戻るとつなぎ直す"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "and call_id in self._calls:", "and False:",
     "live", "同じ call_id の呼び出しは1回だけ行う"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", 'if name == "timer_change" and self.timer is None:', "if False:",
     "live", "引数がおかしいと、ツールを使わずに理由を返す"),
    (f"{SRC}/web/ai_stackchan_ex/live.py", "_AUDIBLE = 100 ", "_AUDIBLE = 20000 ",
     "live", "届いた音を、話しているように出し、終わると止まる"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "return FAILURE_TEXT, called", 'return FAILURE_TEXT, ""',
     "ex2", "ツールの後の答えが読めないときは、それをツールの答えとして足し、もう一度聞く"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "_BOOT_S = 4.0", "_BOOT_S = 1.0",
     "ex", "再起動してから答えられるまで4秒以上かかる"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "                if self.off:\n                    raise PoweredOff\n", "",
     "ex", "話している間に電源が切れると、処理中の要求には答えない"),
    (f"{SRC}/idle.py", "AI_STACKCHAN_EX = Timing(1.0, 5.0)", "AI_STACKCHAN_EX = Timing(1.0, 4.0)",
     "ex", "首は1秒かけて動き、次に動くまで5秒止まる"),
    (f"{SRC}/web/ai_stackchan_ex/screen.py", "sim.head_fixed = False  # already while it thinks", "pass",
     "ex", "画面から話しかけると、考える間も首を動かす"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "return sim.page == contract.PAGE_TALK and not", "return not",
     "ex", "ほかのページではタイマーの残り時間を出さず、会話のページに戻ってから鳴る"),
    (f"{SRC}/web/ai_stackchan_ex/screen.py", "contract.AREA_NEXT_PAGE: 1, contract.AREA_PREVIOUS_PAGE: -1", "contract.AREA_NEXT_PAGE: -1, contract.AREA_PREVIOUS_PAGE: 1",
     "ex", "左右にはじくと、会話、状態、音量のページを順に回る"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", 'if m["role"] != "function"', "if True",
     "ex", "ツールの結果を function として送り直し、会話が済むと履歴から消す"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "ALARM_S = 6.0", "ALARM_S = 3.0",
     "ex", "タイマーの残り時間を吹き出しに出し、時間が来ると約6秒の音の間ほかの要求を待たせる"),
    (f"{SRC}/web/ai_stackchan_ex/mcp_client.py", '.replace("inputSchema", "parameters")', "",
     "ex", "MCP サーバーのツールを、自分のツールより前に、LLM の形に直して渡す"),
    (f"{SRC}/web/ai_stackchan_ex/tools.py", "timedelta(hours=9)", "timedelta(hours=0)",
     "ex", "日付、時刻、曜日を日本時間で答える"),
    (f"{SRC}/web/arduino_json.py", 'raise DeserializationError("TooDeep")', "pass",
     "ex", "読めない JSON は、理由を付けて 400 で断る"),
    (f"{SRC}/web/ai_stackchan_ex/config.py", "type(value) is int and", "isinstance(value, (int, float)) and",
     "ex", "MCP サーバーの書き間違いを、決まった文で断る"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "_MAX_HISTORY = 20", "_MAX_HISTORY = 22",
     "ex", "会話の履歴は20個まで。1個ずつ古い方から捨てる"),
    (f"{SRC}/web/ai_stackchan_ex/robot.py", "                self.role,\n", "                DEFAULT_ROLE,\n",
     "ex", "新しい役割は、再起動してから LLM に届く。会話の続きは役割を変えても残る"),
    (f"{SRC}/web/device_memory.py", "self.store(uuid=str(uuid4()))", "return str(uuid4())",
     "scenario4", "接続の見出しで名乗る内容が、つなぎ直しと再起動の後も同じ"),
    (f"{SRC}/web/device_http.py", "_BODY_WAIT_S = 1.0", "_BODY_WAIT_S = 20.0",
     "scenario4", "役割を送る途中で本文が止まる"),
    (f"{SRC}/web/esp32_http.py", "            line = b\"\".join(\n                bytes([c]) if c < 0x80 else b\"%%%02X\" % c for c in line\n            )\n", "",
     "detail", "URL に日本語をそのまま書いた要求を受ける"),
    (f"{SRC}/web/esp32_http.py", "        return previous\n", "        return split_args(query)\n",
     "detail", "本文のない POST は、前の要求の引数を使う"),
    (f"{SRC}/web/esp32_http.py", "(form + split_args(query))", "(split_args(query) + form)",
     "detail", "フォームの引数は URL の引数より先で、改行は LF になる"),
    (f"{SRC}/web/ai_stackchan_screen.py", "_BEEP_S = 0.5", "_BEEP_S = 0.0",
     "detail", "画面の右を押すと、音が鳴り終わる0.5秒後に表情が変わり、1秒後に話す"),
    (f"{SRC}/web/conversation.py", "_DOCUMENT_BYTES = 10240", "_DOCUMENT_BYTES = 20480",
     "scenario3", "長すぎる役割を設定する"),
    (f"{SRC}/web/ai/llm_openai.py", "timeout: float = 65.0", "timeout: float = 30.0",
     "scenario3", "LLM の答えに 40 秒かかる"),
    (f"{SRC}/web/m5stack_control.py", 'if not isinstance(value, str) or not value.startswith("#"):',
     'value = "#" + str(value).lstrip("#")\n    if len(value) == 1:',
     "scenario3", "場面の時間を書き忘れ、色の書き方も間違えたダンス"),
    (f"{SRC}/web/m5stack_agent.py", "_MAX_QUEUED_SPEECH = 22", "_MAX_QUEUED_SPEECH = 44",
     "detail", "鳴らし終えていない声は約22個まで覚え、あとは捨てる"),
    (f"{SRC}/web/m5stack_agent.py", "        if m5stack_mcp.calls_a_tool(payload):", "        if False:",
     "detail", "写真を撮る間、発話の開始と画面を押す操作を待たせる"),
    (f"{SRC}/web/cjson.py", "key.lower() == name.lower()", "key == name",
     "detail", "名前の大文字と小文字を区別しない"),
    (f"{SRC}/m5stack_animation.py", "        if goal == self.end:", "        if False:",
     "detail", "動いている途中で同じ目標を受けても、ばねを変えない"),
    (f"{SRC}/m5stack_animation.py", "self.advance(max(now - self._last_clock, 0.0))", "pass",
     "detail", "途中で目標が変わると、首が経過時間の分だけ先へ進む"),
    (f"{SRC}/web/m5stack_remote.py", "and sim.caller is None:", "and True:",
     "detail", "通話中に画面を押しても、ダンスは止まらない"),
    (f"{SRC}/m5stack_reactions.py", "self._body.set_expression(expression)  # even", "pass  # even",
     "scenario3", "なでている途中に、サーバーが表情を変える"),
    (f"{SRC}/m5stack_motion.py", "BUSY_PERIOD_S = 0.12", "BUSY_PERIOD_S = 0.02",
     "scenario3", "会話中にツールで首を大きく動かす"),
    (f"{SRC}/web/m5stack_agent.py", "            await self._handle_press()\n", "            pass\n",
     "scenario3", "サーバーの挨拶を待つ間に、もう一度画面を押す"),
    (f"{SRC}/web/m5stack_agent.py", "        self._ws = ws\n", "        self._ws = ws; self._session_id = \"\"\n",
     "scenario3", "session_id も audio_params もない挨拶を返すサーバー"),
    (f"{SRC}/web/m5stack_agent.py", "        self._sim.main_task.schedule(self._notice_the_end)", "        pass",
     "scenario3", "サーバーが挨拶を返さずに接続を閉じる"),
    (f"{SRC}/web/conversation.py", "backend(list(sim.chat_messages))", "backend(sim.chat_messages[1:])",
     "scenario2", "会話した後に電源を入れ直し、役割を消してもう一度入れ直す"),
    (f"{SRC}/web/conversation.py", "        if reply:\n", "        if True:\n",
     "scenario2", "LLM が 200 で、文のない答えを返す"),
    (f"{SRC}/web/ai/llm_openai.py", "_DOCUMENT_BYTES = 2000", "_DOCUMENT_BYTES = 4000",
     "scenario2", "LLM の応答が長すぎる"),
    (f"{SRC}/web/ai/llm_openai.py", "not in (200, 301)", ">= 400",
     "scenario2", "LLM が 201 を返す、途中で切断する"),
    (f"{SRC}/web/m5stack_mcp.py", "sim.turn_head(", "sim.move_head(",
     "scenario2", "待機中に首を向けさせて、そのまま待つ"),
    (f"{SRC}/web/m5stack_remote.py", "if self._free:", "if False:",
     "scenario", "ダンス、メッセージ、ダンスの順に送る"),
    (f"{SRC}/web/m5stack_mcp.py", '"message": "{r.message}"', '"message": {json.dumps(r.message)}',
     "scenario", "リマインダーを並べて作り、時間切れと停止を確認"),
    (f"{SRC}/web/m5stack_mcp.py", "names = names[names.index(cursor) :] if cursor in _TOOLS else []", "pass",
     "scenario", "ツール一覧の途中取得と、形の崩れた要求"),
    (f"{SRC}/web/simloop.py", "self.role = self.memory[\"role\"]", "self.role = \"\"",
     "scenario", "役割を設定して電源を入れ直す"),
    (f"{SRC}/web/m5stack_firmware.py", "return image[position : position + len(digest)] == digest", "return True",
     "product", "利用者向けツール self.upgrade_firmware"),
    (f"{SRC}/web/m5stack_remote.py", "if not await self._lan.send(DataType.JPEG, jpeg):", "if True:",
     "product", "アプリの LAN の住所を受けて直接つなぐ"),
    (f"{SRC}/web/reminders.py", "return len(self.notices) > before", "return False",
     "product", "リマインダーの通知音"),
    (f"{SRC}/web/simloop.py", "_SLEEP_AFTER_S = 300.0", "_SLEEP_AFTER_S = 280.0",
     "product", "300秒触らないと眠る"),
    (f"{SRC}/web/device_http.py", '  <meta charset="UTF-8">\n', '<meta charset="UTF-8">\n',
     "ai2", "/chat の HTML の見出し部分が実機と同じ"),
    (f"{SRC}/web/simloop.py", "_PREVIEW_S = 6.0", "_PREVIEW_S = 5.0",
     "product", "利用者向けツール self.screen.preview_image"),
    (f"{SRC}/web/m5stack_agent.py", '    "crying": "sad",\n', "",
     "product", "会話: サーバーの emotion による表情"),
    (f"{SRC}/web/m5stack_remote.py", "await self._answer(DataType.DECLINE_CALL)", "pass",
     "product", "通話に出る、断る"),
    (f"{SRC}/web/m5stack_remote.py", "_CAMERA_PERIOD_VIDEO_S = 0.7", "_CAMERA_PERIOD_VIDEO_S = 0.35",
     "product", "映像モードの映像の間隔 (0.7 秒)"),
    (f"{SRC}/web/simloop.py", "self.memory.store(output_volume=volume)", "pass",
     "product", "利用者向けツール self.reboot"),
    (f"{SRC}/web/compat.py", "_MAX_SPEAKER = 60", "_MAX_SPEAKER = 50",
     "ai2", "/setting?speaker=99 で speaker が 60"),
    (f"{SRC}/web/conversation.py", "MAX_TURNS = 5", "MAX_TURNS = 4",
     "ai2", "会話の履歴は5往復まで"),
    (f"{SRC}/m5stack_motion.py", "_MIN_STIFFNESS = 10.0", "_MIN_STIFFNESS = 40.0",
     "product", "遅い速度指定の動き方"),
    (f"{SRC}/web/m5stack_mcp.py", '"red", "green", "blue")},', '"red", "green")},',
     "product", "set_led_color の引数の定義"),
    (f"{SRC}/m5stack_avatar.py", "_BLINK_OPEN_S = 5.2", "_BLINK_OPEN_S = 2.2",
     "product", "瞬き (5.2〜5.7 秒おき)"),
    (f"{SRC}/m5stack_animation.py", "_FADE_S = 0.3", "_FADE_S = 0.03",
     "product", "LED の色が 0.3 秒かけて変わる"),
    (f"{SRC}/m5stack_idle.py", "_INTERVAL_MS = (4000, 8000)", "_INTERVAL_MS = (2000, 4000)",
     "product", "待機中の首の動き"),
    (f"{SRC}/m5stack_avatar.py", "_IDLE_INTERVAL_MS = (2000, 6000)", "_IDLE_INTERVAL_MS = (1000, 3000)",
     "product", "待機中の表情の変化"),
    (f"{SRC}/web/simloop.py", "        self.memory.store(role=self.role)\n", "",
     "ai2", "役割が再起動後も残る"),
    (f"{SRC}/web/ai_stackchan_screen.py", "_MONOLOGUE_S = (40, 69)", "_MONOLOGUE_S = (10, 30)",
     "ai2", "独り言モード(画面の左を押す)"),
]


def finds(temp: Path, i: int) -> bool:
    """i 番目の所を壊した写しを照合し、不一致になるはずの項目がそうなるか。"""
    file, old, new, part, item = MUTATIONS[i]
    copy = temp / str(i)
    for folder in ("src", "models", "scripts", "evaluation"):
        shutil.copytree(ROOT / folder, copy / folder)
    target = copy / file
    text = target.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise SystemExit(f"壊す場所が見つかりません: {file} の {old}")
    target.write_text(text.replace(old, new), encoding="utf-8")
    result = copy / "result.json"
    if part in ONE_ITEM:  # 長いので、その項目だけ動かす
        command = [ONE_ITEM[part], "--only", item]
    else:
        command = ["compat_check.py", "--part", part, "--port", str(19000 + 50 * i)]
    command = [sys.executable, copy / "evaluation" / command[0], *command[1:], "--json", result]
    subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    items = json.loads(result.read_text(encoding="utf-8")) if result.exists() else []
    if isinstance(items, dict):
        items = items["items"]
    return any(r["name"] == item and r["state"] == "不一致" for r in items)


def main() -> None:
    # 一度に動かしすぎると、遅れのせいで不一致になり、見つけたように見える。
    with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(os.cpu_count()) as pool:
        found = list(pool.map(lambda i: finds(Path(temp), i), range(len(MUTATIONS))))
    for ok, mutation in zip(found, MUTATIONS):
        print(f"{'見つけた' if ok else '見逃した'}: {mutation[-1]}")
    raise SystemExit(0 if all(found) else 1)


if __name__ == "__main__":
    main()
