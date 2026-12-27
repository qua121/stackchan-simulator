"""AI_StackChan_Ex (ronron-gh/AI_StackChan_Ex 3e52c1b) との照合。

対象は、音声認識、LLM、音声合成を順に使う CoreS3 用のビルド (env:m5stack-cores3)。設定の
ファイルは最初は SD カードにあり、/config で保存した後は SD カードを抜いたものとする (挿したまま
だと、実機は再起動の後も SD カードの設定を使う。main.cpp load_system_config)。期待する値は公式コードと、それが使う
ArduinoJson 7.4、YAMLDuino、ESP32WebServer のコードから書いた。
"""

import argparse
import datetime
import json
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from websockets.sync.client import connect

from detail_check import Device
from stackchan_sim.web.ai.llm_openai import OpenAICompatChat

HTTP = "HTTP API (AI_StackChan_Ex)"
CONFIG = "設定 (AI_StackChan_Ex)"
CHAT = "会話 (AI_StackChan_Ex)"
MCP = "MCP サーバーへの接続 (AI_StackChan_Ex)"
TOOL = "会話中のツール (AI_StackChan_Ex)"
SCREEN = "本体の画面と首の動き (AI_StackChan_Ex)"
ITEMS = []

FIRMWARE = "ai-stackchan-ex"
DEFAULT_ROLE = "You are an AI robot named Stack-chan. Please speak in Japanese."
PLAIN, HTML, JSON, SCRIPT = "text/plain", "text/html", "application/json", "application/javascript"


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


class LLM:
    """OpenAI の代わり。決めた順に答え、届いた要求を覚える。最後の答えは繰り返す。"""

    def __init__(self, *answers, status=200, delay=0.0):
        self.answers = list(answers) or [say("はい")]
        self.requests = []
        llm = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                llm.requests.append((dict(self.headers), json.loads(body)))
                time.sleep(delay)
                answer = llm.answers.pop(0) if len(llm.answers) > 1 else llm.answers[0]
                data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                with suppress(OSError):  # 項目が先に終わると、本体はもう聞いていない
                    self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def backend(self):
        return OpenAICompatChat(f"http://127.0.0.1:{self.server.server_port}", "key", "gpt-4o")

    @property
    def bodies(self):
        return [body for _, body in self.requests]


def say(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def call(name, **arguments):
    return {"choices": [{"message": {"role": "assistant", "content": None, "function_call": {
        "name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}}]}


@contextmanager
def ex(llm=None, speed=20, **options):
    with Device(speed=speed, firmware=FIRMWARE, chat_backend=llm.backend if llm else None, **options) as d:
        yield d


def parts(answer):
    """(状態の番号, 種類, 本文)"""
    head, _, body = answer.partition("\r\n\r\n")
    lines = head.split("\r\n")
    kind = next((x.split(":", 1)[1].strip() for x in lines if x.lower().startswith("content-type:")), "")
    return int(lines[0].split()[1]) if lines[0] else 0, kind, body


def chat(d, text="質問"):
    return parts(d.get(f"/chat?text={text}"))


# ---- HTTP API ---------------------------------------------------------------
@item(HTTP, "/speech は話し終わってから OK を返す", "WebAPI.cpp handle_speech, Robot.cpp speech")
def speech_waits():
    with ex(speed=1) as d:
        start = time.perf_counter()
        got = parts(d.get("/speech?say=" + "あ" * 10))
        took = time.perf_counter() - start
        s = d.status()
        return got == (200, PLAIN, "OK") and took > .9 and not s.speaking and s.expression == "neutral", (got, took)


@item(HTTP, "/speech は、長い文でも話し終わるまで OK を返さない", "Robot.cpp speech, PlayMP3.cpp (終わるまで再生)")
def speech_long():
    with ex(speed=20) as d:
        took = []
        for length in (80, 160):
            start = d.status().t
            d.get("/speech?say=" + "あ" * length)
            took.append(d.status().t - start)
        return took[1] > 1.5 * took[0], took


@item(HTTP, "/speech の間は笑顔で、文の吹き出しは出さない", "Robot.cpp speech")
def speech_face():
    with ex(speed=1) as d:
        task = threading.Thread(target=d.get, args=("/speech?say=" + "あ" * 10,))
        task.start()
        s = d.wait_until(lambda s: s.speaking, 3)
        task.join()
        return (s.expression, s.speech_text, d.said) == ("happy", "AI Stack-chan", "あ" * 10), s


@item(HTTP, "/speech の文が空なら、すぐに OK を返し、表情を変えない", "Robot.cpp speech")
def speech_empty():
    with ex() as d:
        d.get("/face?expression=4")
        got = parts(d.get("/speech"))
        return got == (200, PLAIN, "OK") and d.status().expression == "sad" and not d.said, (got, d.status())


@item(HTTP, "/face の 0〜5 で表情が変わり、範囲外では変わらない", "WebAPI.cpp handle_face")
def face():
    with ex() as d:
        got = []
        for i in (0, 1, 2, 3, 4, 5, 9):
            assert parts(d.get(f"/face?expression={i}")) == (200, PLAIN, "OK")
            got.append(d.status().expression)
        return got == ["neutral", "happy", "sleepy", "doubt", "sad", "angry", "angry"], got


@item(HTTP, "役割は最初から既定の英文で、/role_get は文字だけを返す", "LLMBase.cpp load_system_prompt_from_spiffs, WebAPI.cpp handle_role_get")
def role_default():
    with ex() as d:
        got = parts(d.get("/role_get"))
        return got == (200, PLAIN, DEFAULT_ROLE), got


@item(HTTP, "/role_set は本文の文字を役割にし、空なら既定に戻す", "WebAPI.cpp handle_role_set, LLMBase.cpp save_userRole")
def role_set():
    with ex() as d:
        a = parts(d.post("/role_set", "text/plain", "猫です。\n<b>語尾は「にゃ」</b>"))
        b = parts(d.get("/role_get"))
        c = parts(d.post("/role_set", "text/plain", ""))
        e = parts(d.get("/role_get"))
        ok = a == c == (200, PLAIN, "Role set successful") and b == (200, PLAIN, "猫です。\n<b>語尾は「にゃ」</b>")
        return ok and e[2] == DEFAULT_ROLE, (a, b, c, e)


@item(HTTP, "/role_set の本文が長さ 0 なら、前の要求の本文が役割になる", "Parsing.cpp _parseRequest, WebAPI.cpp handle_role_set")
def role_set_nothing():
    with ex() as d:
        d.post("/memory_get", "text/plain", "前の本文")
        got = parts(d.post("/role_set", "text/plain", "")), parts(d.get("/role_get"))[2]
        return got == ((200, PLAIN, "Role set successful"), "前の本文"), got


@item(HTTP, "/role_set に GET を送ると 404 になる", "WebAPI.cpp init_web_server")
def role_set_get():
    with ex() as d:
        got = parts(d.get("/role_set?plain=x"))
        return got[:2] == (404, HTML) and "Method: GET\nArguments: 1\n plain: x\n" in got[2], got


@item(HTTP, "/memory_get は「User Info: 」で始まり、/memory_clear で空になる", "WebAPI.cpp handle_memory_get, handle_memory_clear")
def memory():
    with ex() as d:
        got = [parts(d.get(p)) for p in ("/memory_get", "/memory_clear", "/memory_get")]
        return got == [(200, PLAIN, "User Info: "), (200, PLAIN, "Memory clear successful"), (200, PLAIN, "User Info: ")], got


@item(HTTP, "AI_StackChan2 にだけある入口は 404 になる", "WebAPI.cpp init_web_server")
def removed():
    with ex() as d:
        got = [parts(d.get(p))[0] for p in ("/setting?volume=1", "/role", "/apikey")]
        got.append(parts(d.post("/apikey_set", "text/plain", "x"))[0])
        return got == [404] * 4, got


@item(HTTP, "トップと2つの設定ページ、その JavaScript を返す", "WebAPI.cpp handleRoot ほか, incbin/")
def pages():
    with ex() as d:
        got = {p: parts(d.get(p)) for p in ("/", "/config.html", "/config.js", "/personalize.html", "/personalize.js")}
        kinds = [(g[0], g[1]) for g in got.values()]
        ok = kinds == [(200, HTML), (200, HTML), (200, SCRIPT), (200, HTML), (200, SCRIPT)]
        ok = ok and 'href="/config.html"' in got["/"][2] and 'href="/personalize.html"' in got["/"][2]
        return ok and "/config" in got["/config.js"][2] and "/role_set" in got["/personalize.js"][2], kinds


@item(HTTP, "/inline の応答", "WebAPI.cpp init_web_server")
def inline():
    with ex() as d:
        got = parts(d.get("/inline"))
        return got == (200, PLAIN, "this works as well"), got


# ---- 設定 -------------------------------------------------------------------
def servers(n, **changes):
    return [{"name": f"s{i}", "disabled": False, "url": "127.0.0.1", "port": 9000 + i, **changes} for i in range(n)]


def config(**llm):
    return {"sec": {"wifi": {"ssid": "home", "password": "0123"}, "apikey": {"aiservice": "sk-a", "tts": "t", "stt": 5}},
            "basic": {"servo": {"pin": {"x": 18, "y": 17}, "center": {"x": 150, "y": 1.5}}, "servo_type": "SCS",
                      "takao_base": "true"}, "ex": {"llm": llm}}


def send_config(d, body):
    return parts(d.post("/config", "application/json", body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)))


START = {"source": "none", "complete": False, "ui": {"openaiServiceLabel": "OpenAI Realtime"},
         "basic": {"servo": {"pin": {"x": 33, "y": 32}, "offset": {"x": 0, "y": 0}, "center": {"x": 90, "y": 90},
                             "lower_limit": {"x": 0, "y": 60}, "upper_limit": {"x": 180, "y": 90}},
                   "takao_base": False, "servo_type": "PWM"},
         "ex": {"llm": {"type": 0, "enableMemory": False, "mcpServers": []}}}


@item(CONFIG, "保存する前の /config の中身と並び順", "WebAPI.cpp handle_config_get")
def config_first():
    with ex() as d:
        code, kind, body = parts(d.get("/config"))
        got = json.loads(body)
        sec = got.pop("sec")
        order = list(json.loads(body)) == ["source", "complete", "ui", "sec", "basic", "ex"]
        shape = {k: list(v) for k, v in sec.items()} == {"wifi": ["ssid", "password"], "apikey": ["aiservice", "tts", "stt"]}
        return (code, kind) == (200, JSON) and got == START and order and shape and ": " not in body, body


@item(CONFIG, "/config に保存すると、足りない値は既定、型の違う値は既定か空になる", "WebAPI.cpp build_secret_yaml, build_basic_yaml")
def config_save():
    with ex() as d:
        a = send_config(d, config(type=0, enableMemory=True, mcpServers=servers(1, extra=1)))
        got = json.loads(parts(d.get("/config"))[2])
        ok = a == (200, JSON, '{"status":"ok"}') and got["source"] == "spiffs" and got["complete"] is True
        ok = ok and got["sec"] == {"wifi": {"ssid": "home", "password": "0123"},
                                   "apikey": {"aiservice": "sk-a", "tts": "t", "stt": ""}}
        servo = {**START["basic"]["servo"], "pin": {"x": 18, "y": 17}, "center": {"x": 150, "y": 90}}
        ok = ok and got["basic"] == {"servo": servo, "takao_base": False, "servo_type": "SCS"}
        return ok and got["ex"]["llm"] == {"type": 0, "enableMemory": True, "mcpServers": servers(1)}, (a, got)


@item(CONFIG, "読めない JSON は、理由を付けて 400 で断る", "WebAPI.cpp handle_config_post, ArduinoJson JsonDeserializer")
def config_broken():
    with ex() as d:
        bodies = ["", " ", '{"a":1', '{"a":1]', "{,}", "tru", "nope", '["\\x"]', "[" * 101 + "]" * 101, '{"a":tru}']
        got = [send_config(d, b) for b in bodies]
        names = ["EmptyInput", "EmptyInput", "IncompleteInput", "InvalidInput", "InvalidInput", "IncompleteInput",
                 "InvalidInput", "InvalidInput", "TooDeep", "InvalidInput"]
        same = parts(d.get("/config"))[2].startswith('{"source":"none"')
        return got == [(400, PLAIN, f"JSON parse error: {n}") for n in names] and same, got


@item(CONFIG, "JSON の後ろの文字、一重引用符、引用符のない名前を受け入れる", "ArduinoJson JsonDeserializer")
def config_loose():
    with ex() as d:
        a = send_config(d, "{ex:{'llm':{type:3,\"enableMemory\":true}}} 余り")
        got = json.loads(parts(d.get("/config"))[2])["ex"]["llm"]
        return a[0] == 200 and got == {"type": 3, "enableMemory": True, "mcpServers": []}, (a, got)


@item(CONFIG, "MCP サーバーの書き間違いを、決まった文で断る", "WebAPI.cpp validate_mcp_servers")
def config_servers():
    with ex() as d:
        cases = [({}, "llm.mcpServers must be an array"),
                 (servers(6), "llm.mcpServers must contain at most 5 servers"),
                 ([1], "llm.mcpServers[0] must be an object"),
                 ([*servers(1), *servers(1, name="")], "llm.mcpServers[1].name is required"),
                 (servers(1, disabled=0), "llm.mcpServers[0].disabled must be true or false"),
                 (servers(1, url=None), "llm.mcpServers[0].url is required"),
                 (servers(1, port="80"), "llm.mcpServers[0].port must be an integer"),
                 (servers(1, port=80.0), "llm.mcpServers[0].port must be an integer"),
                 (servers(1, port=65536), "llm.mcpServers[0].port must be from 1 to 65535")]
        got = [send_config(d, config(mcpServers=value)) for value, _ in cases]
        return got == [(400, PLAIN, text) for _, text in cases], got


@item(CONFIG, "/config への PUT と、/config/restart への GET は 404 になる", "WebAPI.cpp init_web_server")
def config_methods():
    with ex() as d:
        got = [parts(d.post("/config", "application/json", "{}", method="PUT"))[0], parts(d.get("/config/restart"))[0]]
        return got == [404, 404], got


@item(CONFIG, "/config/restart は Restarting と答えて、再起動する", "WebAPI.cpp handle_config_restart")
def restart():
    with ex() as d:
        d.get("/face?expression=5")
        got = parts(d.post("/config/restart", "text/plain", ""))
        d.wait_until(lambda s: s.expression == "neutral", 5)
        return got == (200, PLAIN, "Restarting"), got


@item(CONFIG, "役割と設定は、電源を入れ直しても残る", "LLMBase.cpp save_system_prompt_to_spiffs, WebAPI.cpp write_text_file_atomic")
def kept():
    with TemporaryDirectory() as folder:
        file = Path(folder) / "memory.json"
        with ex(memory_file=file) as d:
            d.post("/role_set", "text/plain", "猫です")
            send_config(d, config(enableMemory=True, mcpServers=servers(2, disabled=True)))
        with ex(memory_file=file) as d:
            role, got = parts(d.get("/role_get"))[2], json.loads(parts(d.get("/config"))[2])
        ok = role == "猫です" and (got["source"], got["complete"]) == ("spiffs", True)
        ok = ok and got["ex"]["llm"] == {"type": 0, "enableMemory": True, "mcpServers": servers(2, disabled=True)}
        return ok and got["basic"]["servo"]["pin"] == {"x": 18, "y": 17}, (role, got)


@item(CONFIG, "Wi-Fi のパスワードと API キーも、電源を入れ直しても残る", "WebAPI.cpp handle_config_post")
def secrets_kept():
    with TemporaryDirectory() as folder:
        file = Path(folder) / "memory.json"
        with ex(memory_file=file) as d:
            send_config(d, config())
        with ex(memory_file=file) as d:
            got = json.loads(parts(d.get("/config"))[2])["sec"]
        return got["wifi"]["password"] == "0123" and got["apikey"]["aiservice"] == "sk-a", got


@item(CONFIG, "使えない LLM (Gemini) を選んで再起動すると、役割と記憶の入口は 503 になる", "Robot.cpp initLLM, WebAPI.cpp")
def no_llm():
    with ex() as d:
        send_config(d, config(type=3))
        before = parts(d.get("/role_get"))[0]
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        got = [parts(d.get("/role_get")), parts(d.post("/role_set", "text/plain", "x")), parts(d.get("/memory_get")),
               parts(d.get("/memory_clear"))]
        return before == 200 and got == [(503, PLAIN, "LLM is not ready")] * 4, (before, got)


@item(CONFIG, "保存する前の /config の sec は、SD カードの付属のファイルの値", "WebAPI.cpp handle_config_get, Copy-to-SD/yaml/SC_SecConfig.yaml")
def config_secrets():
    with ex() as d:
        got = json.loads(parts(d.get("/config"))[2])["sec"]
        return {v for group in got.values() for v in group.values()} == {"********"}, got


@item(CONFIG, "再起動してから答えられるまで4秒以上かかる", "main.cpp setup, MCPClient.cpp initMcpClientList (delay 3000)")
def config_restart_time():
    with ex(speed=1) as d:
        d.post("/config/restart", "text/plain", "")
        start = time.perf_counter()
        time.sleep(.5)
        d.get("/inline")
        took = time.perf_counter() - start
        return 4 <= took < 7, took


# ---- 会話 -------------------------------------------------------------------
@item(CHAT, "/chat は話し終わってから、答えの文を含まない HTML を返す", "WebAPI.cpp handle_chat, ChatGPT.cpp chat")
def chat_empty():
    llm = LLM(say("あ" * 10))
    with ex(llm, speed=1) as d:
        start = time.perf_counter()
        code, kind, body = chat(d)
        took = time.perf_counter() - start
        return (code, kind) == (200, HTML) and body.endswith("</head><body></body>") and took > 1 and d.said == "あ" * 10, (body, took)


@item(CHAT, "LLM への要求は、役割、ツールの方針、記憶の3つの system と質問", "ChatGPT.cpp json_ChatString, load_role")
def chat_request():
    llm = LLM()
    with ex(llm) as d:
        chat(d, "元気？")
        body = llm.bodies[0]
        want = [{"role": "system", "content": DEFAULT_ROLE},
                {"role": "system", "content": "Memory function disabled. Do not use update_memory tool."},
                {"role": "system", "content": "User Info: "}, {"role": "user", "content": "元気？"}]
        return body["model"] == "gpt-4o" and body["messages"] == want and list(body) == ["model", "messages", "functions"], body


@item(CHAT, "LLM への要求の見出しに、鍵と JSON の種類がある", "ChatGPT.cpp post_json")
def chat_headers():
    llm = LLM()
    with ex(llm) as d:
        chat(d)
        h = {k.lower(): v for k, v in llm.requests[0][0].items()}
        return h["authorization"] == "Bearer key" and h["content-type"] == "application/json", h


@item(CHAT, "新しい役割は、再起動してから LLM に届く。会話の続きは役割を変えても残る", "LLMBase.cpp save_userRole, ChatGPT.cpp InitBuffer")
def role_later():
    llm = LLM()
    with ex(llm) as d:
        chat(d, "a")
        d.post("/role_set", "text/plain", "猫です")
        chat(d, "b")
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        chat(d, "c")
        roles = [b["messages"][0]["content"] for b in llm.bodies]
        sizes = [len(b["messages"]) for b in llm.bodies]
        return roles == [DEFAULT_ROLE, DEFAULT_ROLE, "猫です"] and sizes == [4, 6, 4], (roles, sizes)


@item(CHAT, "会話の履歴は20個まで。1個ずつ古い方から捨てる", "LLMBase.cpp MAX_HISTORY, ChatHistory.cpp push_back")
def history():
    llm = LLM()
    with ex(llm) as d:
        for i in range(12):
            chat(d, f"q{i}")
        last = llm.bodies[-1]["messages"][3:]
        return len(last) == 20 and last[0] == {"role": "assistant", "content": "はい"} and last[-1]["content"] == "q11" \
            and last[1]["content"] == "q2", last


@item(CHAT, "考え中は悩む顔と「考え中…」", "ChatGPT.cpp execChatGpt")
def thinking():
    llm = LLM(delay=.6)
    with ex(llm) as d:
        task = threading.Thread(target=chat, args=(d,))
        task.start()
        d.wait_until(lambda s: llm.requests, 5)
        s = d.status()
        task.join()
        return (s.expression, s.speech_text) == ("doubt", "考え中…"), s


def failure(llm, text):
    """1秒の悲しい顔の後に text を話すか。"""
    with ex(llm) as d:
        seen = {}
        task = threading.Thread(target=lambda: seen.update(got=chat(d)))
        start = time.perf_counter()
        task.start()
        s = d.wait_until(lambda s: s.expression == "sad", 5)
        shown = time.perf_counter()
        d.wait_until(lambda s: s.expression != "sad", 5)
        took = time.perf_counter() - shown
        task.join()
        chat(d, "次")
        kept = llm.bodies[-1]["messages"][4]
        ok = s.speech_text == text and .8 < took < 1.4 and seen["got"][0] == 200
        return ok and kept == {"role": "assistant", "content": text}, (s.speech_text, took, kept, start)


@item(CHAT, "LLM が 500 を返すと「わかりません」", "ChatGPT.cpp post_json, execChatGpt")
def llm_error():
    return failure(LLM(say("x"), status=500), "わかりません")


@item(CHAT, "LLM の答えが JSON でないと「エラーです」", "ChatGPT.cpp execChatGpt")
def llm_garbage():
    return failure(LLM(b"<html>"), "エラーです")


@item(CHAT, "答えに文も関数もないと「エラーです」", "ChatGPT.cpp execChatGpt, FunctionCall.cpp exec_calledFunc")
def llm_no_text():
    return failure(LLM({"error": {"message": "x"}}), "エラーです")


@item(CHAT, "201 の答えも、2000 バイトを超える答えも読む", "ChatGPT.cpp post_json, ArduinoJson compatibility.hpp")
def llm_long():
    text = "長い文です。" * 200
    llm = LLM(say(text), status=201)
    with ex(llm, speed=100) as d:
        chat(d)
        return d.said == text, d.said[:30]


@item(CHAT, "答えの改行は空白にして話し、空の答えでは話さない", "ChatGPT.cpp execChatGpt, Robot.cpp speech")
def llm_lines():
    llm = LLM(say("一\n二"), say(""), say("三"))
    with ex(llm) as d:
        chat(d)
        first = d.said
        chat(d)
        second = d.said
        chat(d)
        kept = [m["content"] for m in llm.bodies[-1]["messages"][3:]]
        return (first, second) == ("一 二", "一 二") and kept == ["質問", "一 二", "質問", "", "質問"], (first, second, kept)


@item(CHAT, "独自の LLM (type 4) を選ぶと、モデル名がないので「モデル未設定」と出して話さない", "WebAPI.cpp build_extend_yaml, ChatGPT.cpp execChatGpt")
def no_model():
    llm = LLM()
    with ex(llm) as d:
        send_config(d, config(type=4))
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        task = threading.Thread(target=chat, args=(d,))
        task.start()
        s = d.wait_until(lambda s: s.speech_text == "モデル未設定", 5)
        task.join()
        return s.expression == "sad" and not llm.requests and not d.said, (s, d.said)


# ---- ツール -----------------------------------------------------------------
NAMES = ["update_memory", "timer", "timer_change", "register_wakeword", "wakeword_enable", "delete_wakeword", "get_date",
         "get_time", "get_week", "get_volume", "get_brightness", "set_volume", "set_brightness"]


def run_tool(answer, memory=False, setup=()):
    """ツールを1回呼ばせ、2回目の要求に入った結果を返す。"""
    llm = LLM(*setup, answer, say("済み"))
    with ex(llm) as d:
        if memory:
            send_config(d, config(enableMemory=True))
            d.post("/config/restart", "text/plain", "")
            time.sleep(1)
        chat(d)
        return llm.bodies[-1]["messages"][-1], llm, parts(d.get("/memory_get"))[2]


@item(TOOL, "LLM に渡すツールの名前と順番", "FunctionCall.cpp json_Functions (ENABLE_WAKEWORD)")
def tool_names():
    llm = LLM()
    with ex(llm) as d:
        chat(d)
        got = [f["name"] for f in llm.bodies[0]["functions"]]
        return got == NAMES, got


@item(TOOL, "ツールの引数の定義", "FunctionCall.cpp json_Functions")
def tool_parameters():
    llm = LLM()
    with ex(llm) as d:
        chat(d)
        f = {f["name"]: f["parameters"] for f in llm.bodies[0]["functions"]}
        kinds = {n: ({k: v["type"] for k, v in p["properties"].items()}, p.get("required")) for n, p in f.items()}
        want = {n: ({}, None) for n in NAMES} | {
            "update_memory": ({"memory": "string"}, ["memory"]), "timer": ({"time": "integer", "action": "string"}, ["time", "action"]),
            "timer_change": ({"time": "integer"}, ["time"]), "delete_wakeword": ({"idx": "integer"}, ["idx"]),
            "set_volume": ({"volume": "integer"}, ["volume"]), "set_brightness": ({"brightness": "integer"}, ["brightness"])}
        return kinds == want and f["timer"]["properties"]["action"]["enum"] == ["alarm", "shutdown"], kinds


@item(TOOL, "ツールの結果を function として送り直し、会話が済むと履歴から消す", "ChatGPT.cpp chat, ChatHistory.cpp clean_function_role")
def tool_flow():
    llm = LLM(call("get_volume"), say("120です"), say("はい"))
    with ex(llm) as d:
        chat(d)
        said = d.said
        chat(d, "次")
        second, third = (b["messages"][3:] for b in llm.bodies[1:])
        result = {"role": "function", "name": "get_volume", "content": "Current speaker volume is 120 (0-255)."}
        ok = second == [{"role": "user", "content": "質問"}, result] and said == "120です"
        return ok and [m["role"] for m in third] == ["user", "assistant", "user"], (second, third)


@item(TOOL, "音量と明るさを変えると、範囲に収めて日本語で答え、次の値に出る", "FunctionCall.cpp set_volume, set_brightness")
def tool_volume():
    llm = LLM(call("set_volume", volume=300), call("get_volume"), call("set_brightness", brightness=-5), call("get_brightness"), say("済み"))
    with ex(llm) as d:
        chat(d)
        got = [m["content"] for m in llm.bodies[-1]["messages"][4:]]
        return got == ["音量を255に設定しました。", "Current speaker volume is 255 (0-255).", "画面の明るさを0に設定しました。",
                       "Current display brightness is 0 (0-255)."], got


@item(TOOL, "日付、時刻、曜日を日本時間で答える", "FunctionCall.cpp get_date, get_time, get_week, main.cpp GMT_OFFSET")
def tool_clock():
    llm = LLM(call("get_date"), call("get_time"), call("get_week"), say("済み"))
    with ex(llm) as d:
        chat(d)
        got = [m["content"] for m in llm.bodies[-1]["messages"][4:]]
        now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
        times = [f"{t.hour}時{t.minute}分" for t in (now, now - datetime.timedelta(minutes=1))]
        return got[0] == f"{now.year}年{now.month}月{now.day}日" and got[1] in times and got[2] == "月火水木金土日"[now.weekday()] + "曜日", got


@item(TOOL, "記憶が無効のときの update_memory", "FunctionCall.cpp fn_update_memory")
def tool_memory_off():
    got, _, info = run_tool(call("update_memory", memory="猫が好き"))
    return got["content"] == "Memory is disabled." and info == "User Info: ", (got, info)


@item(TOOL, "記憶を有効にすると update_memory で残り、再起動の後に LLM へ届く", "FunctionCall.cpp fn_update_memory, ChatGPT.cpp load_role")
def tool_memory_on():
    llm = LLM(call("update_memory", memory="猫が好き"), say("済み"))
    with ex(llm) as d:
        send_config(d, config(enableMemory=True))
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        chat(d)
        info = parts(d.get("/memory_get"))[2]
        chat(d)
        same = llm.bodies[-1]["messages"][2]["content"]
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        chat(d)
        after = llm.bodies[-1]["messages"][:3]
        ok = llm.bodies[1]["messages"][-1]["content"] == "Memory update successful." and info == "User Info: 猫が好き"
        return ok and same == "User Info: " and after[2]["content"] == info and "use the update_memory tool" in after[1]["content"], (info, same, after)


@item(TOOL, "知らない名前のツールには空の結果を返す", "FunctionCall.cpp exec_calledFunc")
def tool_unknown():
    got, _, _ = run_tool(call("dance"))
    return got == {"role": "function", "name": "dance", "content": ""}, got


@item(TOOL, "引数が JSON でないと、1秒の悲しい顔の後に「エラーです」を結果にする", "FunctionCall.cpp exec_calledFunc")
def tool_bad_args():
    answer = call("get_time")
    answer["choices"][0]["message"]["function_call"]["arguments"] = ""
    start = time.perf_counter()
    got, _, _ = run_tool(answer)
    return got["content"] == "エラーです" and time.perf_counter() - start > 1, got


@item(TOOL, "ツールを呼び続けると10回でやめ、何も話さない", "ChatGPT.cpp MAX_REQUEST_COUNT")
def tool_limit():
    llm = LLM(call("get_time"))
    with ex(llm) as d:
        got = chat(d)
        first = len(llm.bodies)
        chat(d, "次")
        kept = [m["content"] for m in llm.bodies[first]["messages"][3:]]
        return got[0] == 200 and first == 10 and not d.said and kept == ["質問", "次"], (first, d.said, kept)


@item(TOOL, "タイマーの設定、変更、重ねて設定、取り消しの答え", "FunctionCall.cpp timer, timer_change")
def tool_timer():
    llm = LLM(call("timer", time=600, action="alarm"), call("timer", time=5, action="shutdown"), call("timer_change", time=900),
              call("timer_change", time=0), call("timer", time=700, action="shutdown"), call("timer_change", time=0), say("済み"))
    with ex(llm) as d:
        chat(d)
        got = [m["content"] for m in llm.bodies[-1]["messages"][4:]]
        return got == ["アラーム設定成功。", "別のタイマーを実行中です。", "タイマーの設定時間を900秒に変更しました。",
                       "タイマーをキャンセルしました。", "700秒後にパワーオフします。", "タイマーをキャンセルしました。"], got


@item(TOOL, "ウェイクワードのツールの答え", "FunctionCall.cpp register_wakeword, wakeword_enable, delete_wakeword")
def tool_wakeword():
    llm = LLM(call("register_wakeword"), call("wakeword_enable"), call("delete_wakeword", idx=2), say("済み"))
    with ex(llm) as d:
        chat(d)
        got = [m["content"] for m in llm.bodies[-1]["messages"][4:]]
        return got == ["ウェイクワードを登録します。合図の後にウェイクワードを発声してください。", "ウェイクワードを有効化しました。",
                       "ウェイクワード#2を削除しました。"], got


@item(TOOL, "タイマーの残り時間を吹き出しに出し、時間が来ると約6秒の音の間ほかの要求を待たせる", "AiStackChanMod.cpp idle, main.cpp alarm_tone")
def tool_alarm():
    llm = LLM(call("timer", time=3, action="alarm"), say("はい"))
    with ex(llm, speed=1) as d:
        chat(d)
        first = d.wait_until(lambda s: s.speech_text, 3).speech_text
        d.wait_until(lambda s: s.speech_text == "残り0秒", 5)
        d.wait_until(lambda s: not s.speech_text, 3)
        start = time.perf_counter()
        d.get("/inline")
        took = time.perf_counter() - start
        return first in ("残り2秒", "残り1秒") and 5.5 < took < 6.5, (first, took)


@item(TOOL, "shutdown のタイマーは「おやすみなさい。」を2秒出して電源を切り、応答しなくなる", "FunctionCall.cpp powerOffTimerCallback")
def tool_shutdown():
    llm = LLM(call("timer", time=2, action="shutdown"), say("はい"))
    with ex(llm, speed=1) as d:
        chat(d)
        d.wait_until(lambda s: s.speech_text == "おやすみなさい。", 5)
        start = time.perf_counter()
        d.wait_until(lambda s: not s.speech_text, 5)
        took = time.perf_counter() - start
        answer = d.get("/inline")
        return 1.8 < took < 2.4 and not answer, (took, answer)


@item(TOOL, "タイマーがないのに変えようとすると、本体が落ちて再起動する", "FunctionCall.cpp timer_change, FreeRTOS timers.c (configASSERT)")
def tool_no_timer():
    llm = LLM(call("timer_change", time=5), say("はい"))
    with ex(llm) as d:
        answer = d.get("/chat?text=a")
        after = parts(d.get("/inline"))[0]
        chat(d, "b")
        return not answer and after == 200 and len(llm.bodies[-1]["messages"]) == 4, (answer, after, llm.bodies[-1]["messages"])


@item(TOOL, "話している間に電源が切れると、処理中の要求には答えない", "FunctionCall.cpp powerOffTimerCallback (M5.Power.powerOff)")
def off_while_talking():
    llm = LLM(call("timer", time=2, action="shutdown"), say("あ" * 60))
    with ex(llm, speed=1) as d:
        answer = d.get("/chat?text=a")
        return not answer and not d.status().speaking, (answer, d.status())


@item(TOOL, "鳴らせなかったアラームは、次のタイマーが動いていても、会話のページに戻ると鳴る", "AiStackChanMod.cpp idle, FunctionCall.cpp timer")
def two_timers():
    llm = LLM(call("timer", time=2, action="alarm"), say("はい"), call("timer", time=60, action="alarm"), say("はい"))
    with screen(llm, speed=2) as (d, dash):
        dash.show("Volume")
        chat(d)
        time.sleep(2)
        chat(d)
        dash.press("next_page")
        time.sleep(1)
        start = time.perf_counter()
        d.get("/inline")
        took = time.perf_counter() - start
        return 4 < took < 6.5 and len(llm.bodies) == 4, took


# ---- 本体の画面と首の動き ---------------------------------------------------
class Dash:
    """ダッシュボードのつもりで画面を押し、届いた状態を覚える。"""

    def __init__(self, d):
        self.device = d
        self.state = {}
        self.sounds = []  # 効果音の (名前, 音量)
        self.ws = connect(d.dashboard_url.replace("http", "ws") + "/ws")
        threading.Thread(target=self.read, daemon=True).start()
        self.wait(lambda: self.state)

    def read(self):
        for text in self.ws:
            message = json.loads(text)
            if message["type"] == "state":
                self.state = message
            elif message["type"] == "sound":
                self.sounds.append((message["name"], message["volume"]))

    def press(self, area):
        self.ws.send(json.dumps({"type": "press", "area": area}))

    def say(self, text):
        """マイクに話した言葉。空なら聞き取れなかった。"""
        self.ws.send(json.dumps({"type": "recorded"}))
        time.sleep(.2)
        shown = self.device.status().speech_text
        self.ws.send(json.dumps({"type": "user_utterance", "text": text}))
        return shown

    @staticmethod
    def wait(ready, timeout=5.0):
        end = time.perf_counter() + timeout
        while not ready():
            if time.perf_counter() > end:
                raise TimeoutError
            time.sleep(.01)

    @property
    def panel(self):
        """顔に重ねて出す小さな画面の文。出ていなければ空。"""
        return self.state.get("panel") or ""

    def show(self, page):
        """左へはじいて、文が見えるまでページをめくる。"""
        for _ in range(3):
            if page in self.panel:
                return
            self.press("next_page")
            time.sleep(1.5)
        raise TimeoutError(page)


@contextmanager
def screen(llm=None, **options):
    with ex(llm, **options) as d:
        dash = Dash(d)
        try:
            yield d, dash
        finally:
            dash.ws.close()


def bubble(d, text, timeout=5):
    """この吹き出しになるまでの秒数。"""
    start = time.perf_counter()
    d.wait_until(lambda s: s.speech_text == text, timeout)
    return time.perf_counter() - start


@item(SCREEN, "起動すると「AI Stack-chan」と出て、/speech と /face では消えない", "AiStackChanMod.cpp init, Robot.cpp speech")
def first_bubble():
    with ex(speed=1) as d:
        first = d.status().speech_text
        d.get("/face?expression=1")
        task = threading.Thread(target=d.get, args=("/speech?say=" + "あ" * 10,))
        task.start()
        during = d.wait_until(lambda s: s.speaking, 3).speech_text
        task.join()
        got = first, during, d.status().speech_text
        return got == ("AI Stack-chan",) * 3, got


@item(SCREEN, "上を押すと、約0.8秒の音の後に「御用でしょうか？」と笑い、話し終わると答える", "AiStackChanMod.cpp display_touched, STT_ChatGPT, main.cpp sw_tone")
def talk():
    llm = LLM()
    with screen(llm) as (d, dash):
        dash.press("listen")
        took = bubble(d, "御用でしょうか？")
        face = d.status().expression
        during = dash.say("こんにちは")
        d.wait_until(lambda s: s.last_speech == "はい" and not s.speaking, 5)
        s = d.status()
        ok = .7 < took < 1.1 and face == "happy" and during != "わかりました"
        return ok and (s.speech_text, s.expression) == ("", "neutral") and llm.bodies[0]["messages"][-1]["content"] == "こんにちは", (took, face, during, s)


@item(SCREEN, "聞き取れないと、悲しい顔で「聞き取れませんでした」と2秒出す", "AiStackChanMod.cpp STT_ChatGPT")
def not_heard():
    with screen() as (d, dash):
        dash.press("listen")
        bubble(d, "御用でしょうか？")
        dash.say("")
        bubble(d, "聞き取れませんでした")
        face = d.status().expression
        took = bubble(d, "")
        return face == "sad" and 1.8 < took < 2.3 and d.status().expression == "neutral", (face, took)


@item(SCREEN, "右を押すと、本体の URL の QR コードを出したり消したりし、吹き出しを消す", "AiStackChanMod.cpp btnC_pressed")
def qr():
    with screen() as (d, dash):
        dash.press("qr")
        dash.wait(lambda: dash.panel)
        got = dash.panel, d.status().speech_text
        dash.press("qr")
        dash.wait(lambda: not dash.panel)
        return "http://" in got[0] and got[1] == "", got


@item(SCREEN, "AI_StackChan2 にある独り言、電池残量、首の固定の操作はない", "AiStackChanMod.cpp display_touched")
def no_old_areas():
    with screen() as (d, dash):
        for area in ("monologue", "battery", "head"):
            dash.press(area)
        time.sleep(2)
        return not d.said and not dash.state["monologue"] and dash.state["head_fixed"], (d.said, dash.state)


@item(SCREEN, "左右にはじくと、会話、状態、音量のページを順に回る", "main.cpp init_mod, loop, ModManager.cpp change_mod")
def pages_turn():
    with screen() as (d, dash):
        d.get("/chat?text=a")
        got = []
        for flick in ("next_page", "next_page", "next_page", "previous_page", "previous_page", "previous_page"):
            dash.press(flick)
            time.sleep(1.6)
            got.append((dash.panel.split(":")[0], d.status().speech_text))
        talk, volume = ("", "AI Stack-chan"), ("Volume", "A:- B:Test C:+")
        ok = got[1:4] == [volume, talk, volume] and got[5] == talk
        return ok and "Firmware Version" in got[0][0] and "Firmware Version" in got[4][0], got


@item(SCREEN, "状態のページに、版、電池、LLM の種類、記憶、MCP サーバーを出す", "StatusMonitorMod.cpp buildSystemStatus, buildAiServiceStatus")
def status_page():
    with screen() as (d, dash):
        send_config(d, config(mcpServers=[{"name": "weather", "disabled": True, "url": "example.local", "port": 8000}]))
        d.post("/config/restart", "text/plain", "")
        time.sleep(1)
        dash.show("Firmware Version")
        system = dash.panel
        dash.press("tab_ai")
        dash.wait(lambda: "Service:" in dash.panel)
        ai = dash.panel
        dash.press("tab_system")
        dash.wait(lambda: "Firmware Version" in dash.panel)
        ok = "Firmware Version:0.26.1\n" in system and "Battery level:  100 %" in system
        return ok and ai.endswith("Service:\n  OpenAI Realtime\nMemory: Disabled\nMCP Servers:\n"
                                  "  - weather [disabled]\n    example.local:8000\n"), (system, ai)


@item(SCREEN, "音量のページは1秒「Volume Setting」と出し、10ずつ変え、試しに話す", "VolumeSettingMod.cpp")
def volume_page():
    llm = LLM(call("get_volume"), say("はい"))
    with screen(llm) as (d, dash):
        dash.press("previous_page")
        bubble(d, "Volume Setting")
        took = bubble(d, "A:- B:Test C:+")
        dash.wait(lambda: dash.panel == "Volume: 120")
        for area, want in (("volume_up", 130), ("volume_down", 120), ("volume_down", 110)):
            dash.press(area)
            dash.wait(lambda: dash.panel == f"Volume: {want}")
            time.sleep(1)
        dash.press("volume_test")
        d.wait_until(lambda s: s.last_speech == "volume test" and not s.speaking, 5)
        chat(d)
        answer = llm.bodies[-1]["messages"][-1]["content"]
        return .8 < took < 1.4 and "110" in answer, (took, answer)


@item(SCREEN, "音量は 0 から 255 の外に出ない", "VolumeSettingMod.cpp btnA_pressed, btnC_pressed")
def volume_limits():
    llm = LLM(call("set_volume", volume=250), say("はい"), call("set_volume", volume=5), say("はい"))
    with screen(llm) as (d, dash):
        got = []
        for area in ("volume_up", "volume_down"):
            chat(d)
            dash.show("Volume")
            time.sleep(.2)
            dash.press(area)
            time.sleep(1.2)
            got.append(dash.panel)
        return got == ["Volume: 255", "Volume: 0"], got


@item(SCREEN, "ウェイクワードの切り替えは、有効と無効を1秒ずつ出す", "AiStackChanMod.cpp btnA_pressed")
def wakeword_switch():
    with screen() as (d, dash):
        took = []
        for text in ("ウェイクワード有効", "ウェイクワード無効"):
            dash.press("wakeword")
            bubble(d, text)
            took.append(bubble(d, ""))
        return all(.8 < t < 1.3 for t in took), took


@item(SCREEN, "会話で頼むとウェイクワードを登録し、登録した言葉で会話が始まる", "FunctionCall.cpp register_wakeword, AiStackChanMod.cpp idle, btnB_longPressed")
def wakeword_register():
    llm = LLM(call("register_wakeword"), say("はい"))
    with screen(llm) as (d, dash):
        chat(d)
        took = bubble(d, "ウェイクワード登録開始")
        dash.press("wakeword_voice")
        bubble(d, "ウェイクワード#0登録終了")
        bubble(d, "")
        dash.press("wakeword_voice")
        bubble(d, "ウェイクワード#0")
        bubble(d, "御用でしょうか？")
        return 1.7 < took < 2.5, took


@item(SCREEN, "会話で頼むと、答えた後にウェイクワードが有効になる。登録がなければ言葉に反応しない", "FunctionCall.cpp wakeword_enable, WakeWord.cpp wakeword_compare")
def wakeword_tool():
    llm = LLM(call("wakeword_enable"), say("はい"))
    with screen(llm) as (d, dash):
        chat(d)
        bubble(d, "ウェイクワード有効")
        bubble(d, "")
        dash.press("wakeword_voice")
        time.sleep(1.5)
        return d.status().speech_text == "", d.status()


@item(SCREEN, "ほかのページではタイマーの残り時間を出さず、会話のページに戻ってから鳴る", "AiStackChanMod.cpp idle")
def timer_elsewhere():
    llm = LLM(call("timer", time=30, action="alarm"), say("はい"))
    with screen(llm, speed=10) as (d, dash):
        chat(d)
        dash.show("Volume")
        time.sleep(3)
        before = d.status().speech_text
        dash.press("previous_page")
        time.sleep(1)
        dash.press("previous_page")
        bubble(d, "")
        start = time.perf_counter()
        d.get("/role_get")
        took = time.perf_counter() - start
        return before == "A:- B:Test C:+" and 4.5 < took < 6.5, (before, took)


def swing(d, seconds):
    """首の、正面からの最も大きなずれ (度)。"""
    home = d.status()
    end, most = time.perf_counter() + seconds, 0.0
    while time.perf_counter() < end:
        s = d.status()
        most = max(most, abs(s.pan_deg), abs(s.tilt_deg - home.tilt_deg))
        time.sleep(.01)
    return most


@item(SCREEN, "話していない間は首を正面に保ち、/chat で考える間も動かさない", "main.cpp servo, servo_home")
def head_home():
    llm = LLM(delay=2)
    with ex(llm, idle_motion=True) as d:
        time.sleep(.5)
        rest = swing(d, 1.5)
        task = threading.Thread(target=chat, args=(d,))
        task.start()
        thinking = swing(d, 1.5)
        task.join()
        return rest < 1 and thinking < 1, (rest, thinking)


@item(SCREEN, "画面から話しかけると、考える間も首を動かす", "AiStackChanMod.cpp STT_ChatGPT (servo_home = false)")
def head_voice():
    llm = LLM(delay=2)
    with screen(llm, idle_motion=True) as (d, dash):
        dash.press("listen")
        bubble(d, "御用でしょうか？")
        dash.say("こんにちは")
        d.wait_until(lambda s: s.speech_text == "考え中…", 3)
        most = swing(d, 1.8)
        return 1 < most < 17, most


@item(SCREEN, "首は1秒かけて動き、次に動くまで5秒止まる", "main.cpp servo, Robot.cpp, Stackchan_servo.cpp moveXY")
def head_rhythm():
    llm = LLM(delay=6)
    with screen(llm, idle_motion=True, speed=10) as (d, dash):
        dash.press("listen")
        bubble(d, "御用でしょうか？")
        dash.say("こんにちは")
        d.wait_until(lambda s: s.speech_text == "考え中…", 3)
        samples = []
        end = time.perf_counter() + 5.5
        while time.perf_counter() < end:
            s = d.status()
            samples.append((s.t, s.pan_deg, s.tilt_deg))
            time.sleep(.01)
        moving = [b[0] for a, b in zip(samples, samples[1:])
                  if max(abs(b[1] - a[1]), abs(b[2] - a[2])) > 2 * (b[0] - a[0])]
        starts = [t for i, t in enumerate(moving) if i == 0 or t - moving[i - 1] > 2]
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        # 角度は整数に切り捨てるので、たまに動かない回がある。
        return len(starts) >= 4 and all(abs(g / 6 - round(g / 6)) < .1 and g > 5 for g in gaps), gaps


def head_after_restart(d, home, kind, center, offset=(0, 0)):
    """首の設定を保存して再起動し、保存した直後と起動後の、home からのずれ (右、上。度) を返す。"""
    def shift():
        s = d.status()
        return round(s.pan_deg - home.pan_deg, 1), round(s.tilt_deg - home.tilt_deg, 1)

    servo = {"center": dict(zip("xy", center)), "offset": dict(zip("xy", offset))}
    send_config(d, {"basic": {"servo": servo, "servo_type": kind}})
    time.sleep(1.5)
    saved = shift()
    d.post("/config/restart", "text/plain", "")
    time.sleep(2.5)
    return saved, shift()


@item(SCREEN, "保存した首の中心とずれは、次の起動から効く。角度が増えると右と下を向く",
      "Robot.cpp Robot, Stackchan_servo.cpp attachServos, moveXY, convertSCS0009Pos, StackChan hal_servo.cpp set_angle")
def head_center():
    with ex(idle_motion=True, speed=1) as d:
        saved, now = head_after_restart(d, d.status(), "SCS", (170, 130), (-5, 8))
        return max(map(abs, saved)) < 1 and abs(now[0] - 15) < 1 and abs(now[1] - 12) < 1, (saved, now)


@item(SCREEN, "正面になる中心の値は、サーボの種類で違う (製品版は 150 と 90、SG90 は 90 と 90)", "basic_usage.md SC_BasicConfig.yaml")
def head_center_kind():
    with ex(idle_motion=True, speed=1) as d:
        home = d.status()
        got = [head_after_restart(d, home, kind, (150, 90))[1] for kind in ("M5_SCS", "PWM")]
        return all(abs(a - b) < 1 for pair, want in zip(got, ((0, 0), (60, 0))) for a, b in zip(pair, want)), got


# ---- MCP サーバー -----------------------------------------------------------
class McpServer:
    """HTTP+SSE の MCP サーバー。"""

    def __init__(self, tools):
        self.messages = []
        self.connections = 0
        self.times = []  # 届いた時刻。つないだときは "sse"
        self.raw = []  # 届いた本文
        outboxes = []  # つなぐたびに新しくなる
        mcp = self
        results = {"initialize": {"capabilities": {}}, "tools/list": {"tools": tools},
                   "tools/call": {"content": [{"type": "text", "text": "25度"}]}}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                mcp.connections += 1
                mcp.times.append(("sse", time.perf_counter()))
                outbox = queue.Queue()
                outboxes.append(outbox)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"event: endpoint\r\ndata: /messages/?session_id=1\r\n\r\n")
                try:
                    while True:
                        data = json.dumps(outbox.get(timeout=3), ensure_ascii=False).encode()
                        self.wfile.write(b"event: message\r\ndata: " + data + b"\r\n\r\n")
                except (OSError, queue.Empty):
                    pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                message = json.loads(body)
                mcp.raw.append(body.decode())
                mcp.times.append((message["method"], time.perf_counter()))
                mcp.messages.append((self.path, message))
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                if message["method"] in results:
                    outboxes[-1].put({"jsonrpc": "2.0", "id": message["id"], "result": results[message["method"]]})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def entry(self, **changes):
        return {"name": "m", "disabled": False, "url": "127.0.0.1", "port": self.server.server_port, **changes}


SCHEMA = {"type": "object", "properties": {"place": {"type": "string"}}}


def tool(name):
    return {"name": name, "description": "説明 inputSchema", "inputSchema": SCHEMA, "outputSchema": {}, "_meta": {}, "title": "T"}


def with_servers(d, *entries):
    send_config(d, config(mcpServers=list(entries)))
    d.post("/config/restart", "text/plain", "")
    time.sleep(.5)


@item(MCP, "MCP サーバーのツールを、自分のツールより前に、LLM の形に直して渡す", "MCPClient.cpp MCPClient, ChatGPT.cpp load_role")
def mcp_tools():
    llm, mcp = LLM(), McpServer([tool("weather")])
    with ex(llm) as d:
        with_servers(d, mcp.entry())
        chat(d)
        got = llm.bodies[0]["functions"]
        want = {"name": "weather", "description": "説明 parameters", "parameters": SCHEMA, "title": "T"}
        methods = [m["method"] for _, m in mcp.messages]
        ok = got[0] == want and [f["name"] for f in got[1:]] == NAMES
        return ok and methods == ["initialize", "notifications/initialized", "tools/list"], (got[0], methods)


@item(MCP, "MCP のツールを呼び、応答の JSON をそのまま LLM に渡す", "MCPClient.cpp mcp_call_tool, FunctionCall.cpp exec_calledFunc")
def mcp_call():
    llm, mcp = LLM(call("weather", place="函館"), say("はい")), McpServer([tool("weather")])
    with ex(llm) as d:
        with_servers(d, mcp.entry())
        chat(d)
        result = llm.bodies[-1]["messages"][-1]
        path, sent = mcp.messages[-1]
        ok = json.loads(result["content"])["result"]["content"][0]["text"] == "25度" and result["name"] == "weather"
        want = {"method": "tools/call", "params": {"name": "weather", "arguments": {"place": "函館"}}, "jsonrpc": "2.0", "id": 1}
        return ok and sent == want and path == "/messages/?session_id=1" and mcp.connections == 2, (result, path, sent)


@item(MCP, "使わない設定のサーバーにはつながず、つながらないサーバーがあっても会話できる", "MCPClient.cpp initMcpClientList, ChatGPT.cpp load_role")
def mcp_off():
    llm, mcp = LLM(), McpServer([tool("weather")])
    with ex(llm) as d:
        with_servers(d, mcp.entry(disabled=True), mcp.entry(port=1))
        chat(d)
        got = [f["name"] for f in llm.bodies[0]["functions"]]
        return got == NAMES and not mcp.connections and d.said == "はい", got


@item(MCP, "MCP サーバー1つのツールは20個まで", "MCPClient.h TOOLS_LIST_MAX")
def mcp_many():
    llm, mcp = LLM(), McpServer([tool(f"t{i}") for i in range(25)])
    with ex(llm) as d:
        with_servers(d, mcp.entry())
        chat(d)
        got = [f["name"] for f in llm.bodies[0]["functions"]]
        return got == [f"t{i}" for i in range(20)] + NAMES, got


@item(MCP, "ツールを呼ぶ本文は改行と字下げのある形で、小数は6桁か9桁までに丸める", "MCPClient.cpp:187-190 serializeJsonPretty, ArduinoJson TextFormatter.hpp writeFloat")
def mcp_pretty():
    llm, mcp = LLM(call("weather", a=5.0, b=0.1234567, c=35.123456789012, d=[], e=1e7), say("はい")), McpServer([tool("weather")])
    with ex(llm) as d:
        with_servers(d, mcp.entry())
        chat(d)
        want = """{
  "method": "tools/call",
  "params": {
    "name": "weather",
    "arguments": {
      "a": 5,
      "b": 0.123457,
      "c": 35.12345679,
      "d": [],
      "e": 1e7
    }
  },
  "jsonrpc": "2.0",
  "id": 1
}""".replace("\n", "\r\n")
        return mcp.raw[-1] == want, mcp.raw[-1]


@item(MCP, "起動時は1秒後に MCP サーバーへつなぎ、1行ごとに0.1秒待ち、一覧を受け取った3秒後から要求に答える",
      "main.cpp:676-705 setup, MCPClient.cpp:51-74 initMcpClientList, 151-158")
def mcp_timing():
    mcp = McpServer([tool("weather")])
    with ex(speed=1) as d:
        send_config(d, config(mcpServers=[mcp.entry()]))
        d.post("/config/restart", "text/plain", "")
        start = time.perf_counter()
        Dash.wait(lambda: len(mcp.times) == 4, 6)
        d.get("/role_get")
        ready = time.perf_counter()
        at = dict(mcp.times)
        got = [at["sse"] - start, at["notifications/initialized"] - at["initialize"], ready - at["tools/list"]]
        return .8 < got[0] < 2 and .28 < got[1] < .45 and 3.1 < got[2] < 4.3, [round(x, 2) for x in got]


@item(SCREEN, "QR を出したままページをめくると、次のページにも QR が出る。その先のページからは普通に戻る",
      "AiStackChanMod.cpp:150-157 pause, SubWindow.cpp updateDrawContentCustom, StatusMonitorMod.cpp pause")
def qr_stays():
    with screen() as (d, dash):
        dash.press("qr")
        dash.wait(lambda: "http://" in dash.panel)
        seen = []
        for page in ("status", "volume", "talk"):
            dash.press("next_page")
            dash.wait(lambda: dash.state.get("page") == page)
            time.sleep(1.5)
            seen.append(dash.panel.split(":")[0])
        dash.press("previous_page")
        dash.wait(lambda: dash.state.get("page") == "volume")
        time.sleep(1.5)
        seen.append(dash.panel.split(":")[0])
        return seen == ["http", "Volume", "", "Volume"], seen


@item(SCREEN, "押すと 1000 Hz の音が今の音量で鳴り、ウェイクワードの登録では低い音が続く", "main.cpp:445-464 sw_tone, AiStackChanMod.cpp:193-201")
def beeps():
    with screen(speed=5) as (d, dash):
        for area in ("wakeword", "wakeword_new"):
            before = len(dash.sounds)
            dash.press(area)
            dash.wait(lambda: len(dash.sounds) >= before + 1 + (area == "wakeword_new"))
            time.sleep(2)
        loud = round(100 * (120 / 255) ** 2)
        return dash.sounds == [("beep", loud), ("beep", loud), ("low_beep", loud)], dash.sounds


@item(TOOL, "アラームは 1200 Hz の短い音の繰り返しで、鳴るのは1回", "main.cpp:466-492 alarm_tone")
def alarm_sound():
    with screen(LLM(call("timer", time=2, action="alarm"), say(""))) as (d, dash):
        chat(d)
        dash.wait(lambda: dash.sounds, 8)
        time.sleep(1)
        return [name for name, _ in dash.sounds] == ["alarm"], dash.sounds


def run_item(entry):
    area, name, source, fn = entry
    try:
        ok, got = fn()
    except Exception as e:
        ok, got = False, f"{type(e).__name__}: {e}"
    return dict(area=area, name=name, source=source, state="一致" if ok else "不一致", got=str(got)[:300])


def main(items):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", type=Path)
    ap.add_argument("--only", help="名前にこの文字を含む項目だけ動かす")
    args = ap.parse_args()
    chosen = [i for i in items if not args.only or args.only in i[1]]
    with ThreadPoolExecutor(4) as pool:  # 項目ごとに別のシミュレータを使う
        results = list(pool.map(run_item, chosen))
    for r in results:
        print(r["state"], r["name"], "" if r["state"] == "一致" else r["got"])
    print(sum(r["state"] == "一致" for r in results), "/", len(results))
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(ITEMS)
