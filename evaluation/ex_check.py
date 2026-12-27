"""AI_StackChan_Ex (ronron-gh/AI_StackChan_Ex 3e52c1b) との照合。

対象は、音声認識、LLM、音声合成を順に使う CoreS3 用のビルド (env:m5stack-cores3)。設定の
ファイルは SD カードにそろっているものとする。期待する値は公式コードと、それが使う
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
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from detail_check import Device
from stackchan_sim.web.ai.llm_openai import OpenAICompatChat

HTTP = "HTTP API (AI_StackChan_Ex)"
CONFIG = "設定 (AI_StackChan_Ex)"
CHAT = "会話 (AI_StackChan_Ex)"
MCP = "MCP サーバーへの接続 (AI_StackChan_Ex)"
TOOL = "会話中のツール (AI_StackChan_Ex)"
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
        start = time.monotonic()
        got = parts(d.get("/speech?say=" + "あ" * 10))
        took = time.monotonic() - start
        s = d.status()
        return got == (200, PLAIN, "OK") and took > .9 and not s.speaking and s.expression == "neutral", (got, took)


@item(HTTP, "/speech の間は笑顔で、文の吹き出しは出さない", "Robot.cpp speech")
def speech_face():
    with ex(speed=1) as d:
        task = threading.Thread(target=d.get, args=("/speech?say=" + "あ" * 10,))
        task.start()
        s = d.wait_until(lambda s: s.speaking, 3)
        task.join()
        return (s.expression, s.speech_text, d.said) == ("happy", "", "あ" * 10), s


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


# ---- 会話 -------------------------------------------------------------------
@item(CHAT, "/chat は話し終わってから、答えの文を含まない HTML を返す", "WebAPI.cpp handle_chat, ChatGPT.cpp chat")
def chat_empty():
    llm = LLM(say("あ" * 10))
    with ex(llm, speed=1) as d:
        start = time.monotonic()
        code, kind, body = chat(d)
        took = time.monotonic() - start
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
        start = time.monotonic()
        task.start()
        s = d.wait_until(lambda s: s.expression == "sad", 5)
        shown = time.monotonic()
        d.wait_until(lambda s: s.expression != "sad", 5)
        took = time.monotonic() - shown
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
    start = time.monotonic()
    got, _, _ = run_tool(answer)
    return got["content"] == "エラーです" and time.monotonic() - start > 1, got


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
        start = time.monotonic()
        d.get("/inline")
        took = time.monotonic() - start
        return first in ("残り2秒", "残り1秒") and 5.5 < took < 6.5, (first, took)


@item(TOOL, "shutdown のタイマーは「おやすみなさい。」を2秒出して電源を切り、応答しなくなる", "FunctionCall.cpp powerOffTimerCallback")
def tool_shutdown():
    llm = LLM(call("timer", time=2, action="shutdown"), say("はい"))
    with ex(llm, speed=1) as d:
        chat(d)
        d.wait_until(lambda s: s.speech_text == "おやすみなさい。", 5)
        start = time.monotonic()
        d.wait_until(lambda s: not s.speech_text, 5)
        took = time.monotonic() - start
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


# ---- MCP サーバー -----------------------------------------------------------
class McpServer:
    """HTTP+SSE の MCP サーバー。"""

    def __init__(self, tools):
        self.messages = []
        self.connections = 0
        outboxes = []  # つなぐたびに新しくなる
        mcp = self
        results = {"initialize": {"capabilities": {}}, "tools/list": {"tools": tools},
                   "tools/call": {"content": [{"type": "text", "text": "25度"}]}}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                mcp.connections += 1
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
                message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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


def run_item(entry):
    area, name, source, fn = entry
    try:
        ok, got = fn()
    except Exception as e:
        ok, got = False, f"{type(e).__name__}: {e}"
    return dict(area=area, name=name, source=source, state="一致" if ok else "不一致", got=str(got)[:300])


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", type=Path)
    ap.add_argument("--only", help="名前にこの文字を含む項目だけ動かす")
    args = ap.parse_args()
    chosen = [i for i in ITEMS if not args.only or args.only in i[1]]
    with ThreadPoolExecutor(4) as pool:  # 項目ごとに別のシミュレータを使う
        results = list(pool.map(run_item, chosen))
    for r in results:
        print(r["state"], r["name"], "" if r["state"] == "一致" else r["got"])
    print(sum(r["state"] == "一致" for r in results), "/", len(results))
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
