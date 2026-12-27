"""AI_StackChan_Ex (3e52c1b, env:m5stack-cores3) との照合、その2。6回目の達成の判定に使った項目。

期待する値は公式コードだけから決めた。シミュレータの実装と既存の項目は見ていない。
/config と再起動で設定が効くことは、ex_check.py の部品 (with_servers) の前提に合わせた。
"""

import json
import queue
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from ex_check import LLM, call, config, ex, main, parts, say, screen, send_config, swing

HTTP = "続けた操作 HTTP API (AI_StackChan_Ex)"
CONFIG = "続けた操作 設定 (AI_StackChan_Ex)"
CHAT = "続けた操作 会話 (AI_StackChan_Ex)"
TOOL = "続けた操作 ツールとタイマー (AI_StackChan_Ex)"
MCP = "続けた操作 MCP サーバー (AI_StackChan_Ex)"
SCREEN = "続けた操作 画面と首の動き (AI_StackChan_Ex)"
ITEMS = []

DEFAULT_ROLE = "You are an AI robot named Stack-chan. Please speak in Japanese."
NO_MEMORY = "Memory function disabled. Do not use update_memory tool."
BUILT_IN = ["update_memory", "timer", "timer_change", "register_wakeword", "wakeword_enable", "delete_wakeword",
            "get_date", "get_time", "get_week", "get_volume", "get_brightness", "set_volume", "set_brightness"]
LONG = "これは長めの文です。話している間に別のことをしても、終わるまで待たされます。もう少しだけ話を続けますね。"


def item(area, name, source):
    def add(fn):
        ITEMS.append((area, name, source, fn))
        return fn
    return add


# ---- 部品 -------------------------------------------------------------------
def get(d, path, timeout=30):
    return parts(d.ask(f"GET {path}", "Connection: close", timeout=timeout))


def post(d, path, body="", kind="text/plain", method="POST"):
    return parts(d.post(path, kind, body, method))


def chat(d, text="質問"):
    return get(d, f"/chat?text={text}")


def saved(d):
    return json.loads(get(d, "/config")[2])


def background(fn, *args):
    thread = threading.Thread(target=fn, args=args, daemon=True)
    thread.start()
    return thread


def restart(d):
    """再起動して、また要求に答えるまで待つ。"""
    answer = post(d, "/config/restart")
    time.sleep(1.5)
    end = time.perf_counter() + 20
    while time.perf_counter() < end:
        try:
            if get(d, "/memory_get", 5)[0]:
                time.sleep(.5)
                return answer
        except OSError:
            pass
        time.sleep(.3)
    raise TimeoutError("再起動")


def configure(d, **llm):
    code, _, body = send_config(d, config(**llm))
    if code != 200:
        raise RuntimeError(body)
    restart(d)


def raw(name, arguments):
    return {"choices": [{"message": {"role": "assistant", "content": None,
                                     "function_call": {"name": name, "arguments": arguments}}}]}


def results(body):
    """ツールの答え"""
    return [m["content"] for m in body["messages"] if m["role"] == "function"]


def past(body):
    """会話の履歴"""
    return [(m["role"], m["content"]) for m in body["messages"][3:]]


def names(body):
    return [f["name"] for f in body["functions"]]


def remaining(text):
    return int(text[2:-1]) if text.startswith("残り") and text.endswith("秒") else None


def turn(dash, area, page):
    """ページをめくり、出てくる動きが終わるまで待つ。"""
    dash.press(area)
    dash.wait(lambda: dash.state.get("page") == page, 8)
    time.sleep(1.8)


def listen(d, dash):
    dash.press("listen")
    d.wait_until(lambda s: s.speech_text == "御用でしょうか？", 8)
    time.sleep(.2)


def quiet(d, dash, seconds=2):
    """この間、「御用でしょうか？」が出なかったか。"""
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        if d.status().speech_text.startswith(("御用", "ウェイクワード#")):
            return False
        time.sleep(.02)
    return True


def register(d, dash, number):
    dash.press("wakeword_new")
    d.wait_until(lambda s: s.speech_text == "ウェイクワード登録開始", 8)
    time.sleep(.3)
    dash.press("wakeword_voice")
    d.wait_until(lambda s: s.speech_text == f"ウェイクワード#{number}登録終了", 8)
    d.wait_until(lambda s: s.speech_text == "", 5)
    time.sleep(.3)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Mcp:
    """HTTP+SSE の MCP サーバー。noise は答えの前に送る知らせ。"""

    def __init__(self, *tools, port=0, text="答え", noise=()):
        self.messages, self.connections = [], 0
        boxes, mcp = [], self
        listed = [{"name": n, "description": n, "inputSchema": {"type": "object", "properties": {}}} for n in tools]
        answers = {"initialize": {"capabilities": {}}, "tools/list": {"tools": listed},
                   "tools/call": {"content": [{"type": "text", "text": text}]}}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                mcp.connections += 1
                box = queue.Queue()
                boxes.append(box)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self.wfile.write(b"event: endpoint\r\ndata: /messages/?session_id=7\r\n\r\n")
                    while True:
                        data = json.dumps(box.get(timeout=4), ensure_ascii=False).encode()
                        self.wfile.write(b"event: message\r\ndata: " + data + b"\r\n\r\n")
                except (OSError, queue.Empty):
                    pass

            def do_POST(self):
                message = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                mcp.messages.append(message)
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                if message["method"] in answers:
                    if message["method"] != "initialize":
                        for n in noise:
                            boxes[-1].put(n)
                    boxes[-1].put({"jsonrpc": "2.0", "id": message["id"], "result": answers[message["method"]]})

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def port(self):
        return self.server.server_port

    @property
    def calls(self):
        return [m["params"] for m in self.messages if m["method"] == "tools/call"]

    def entry(self, name="m", disabled=False):
        return {"name": name, "disabled": disabled, "url": "127.0.0.1", "port": self.port}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def told(content):
    """MCP サーバーの答えの文。答えは JSON-RPC の1行がそのまま渡る。"""
    return json.loads(content)["result"]["content"][0]["text"]


# ---- HTTP API ---------------------------------------------------------------
@item(HTTP, "空の /role_set は、直前の要求の本文が残っていればそれを、なければ既定の役割を入れる",
      "ESP32WebServer Parsing.cpp _parseRequest (Content-Length 0 では _parseArguments を呼ばない), LLMBase.cpp save_userRole")
def role_stale():
    with ex() as d:
        post(d, "/role_set", "ねこ")
        post(d, "/role_set", "")
        first = get(d, "/role_get")[2]
        answer = post(d, "/role_set", "")
        second = get(d, "/role_get")[2]
        return (first, answer[0], answer[2], second) == ("ねこ", 200, "Role set successful", DEFAULT_ROLE), (first, answer, second)


@item(HTTP, "/role_set をフォームの形で送ると plain の欄だけが役割になる",
      "Parsing.cpp _parseRequest (isEncoded), WebAPI.cpp handle_role_set")
def role_form():
    form = "application/x-www-form-urlencoded"
    with ex() as d:
        got = []
        for path, kind, body in (("/role_set", "text/plain", "いぬ"), ("/role_set", form, "role=cat"),
                                 ("/role_set", form, "a=1&plain=big+cat"), ("/role_set?plain=x", "text/plain", "y")):
            code = post(d, path, body, kind)[0]
            got.append((code, get(d, "/role_get")[2]))
        return got == [(200, "いぬ"), (200, DEFAULT_ROLE), (200, "big cat"), (200, "x")], got


@item(HTTP, "/face は範囲の外なら前の表情のまま、数字で始まればその数、何もなければ 0",
      "WebAPI.cpp handle_face (String::toInt)")
def face_steps():
    with ex() as d:
        got = []
        for query in ("?expression=5", "?expression=9", "?expression=-1", "?expression=3abc", "?expression=6",
                      "?expression=%202", "?expression=abc", "?expression=4", ""):
            answer = get(d, "/face" + query)
            got.append(d.status().expression if answer[0] == 200 and answer[2] == "OK" else answer)
        return got == ["angry", "angry", "angry", "doubt", "doubt", "sleepy", "neutral", "sad", "neutral"], got


@item(HTTP, "決めた表情は、何も言わない /speech では残り、話すと普通に戻る。最初の吹き出しはどちらでも残る",
      "WebAPI.cpp handle_speech, Robot.cpp speech, AiStackChanMod.cpp init")
def face_speech():
    with ex() as d:
        get(d, "/face?expression=4")
        empty = get(d, "/speech")
        a = d.status()
        get(d, "/speech?say=やあ")
        b = d.status()
        got = (empty[0], empty[2], a.expression, a.last_speech, a.speech_text, b.expression, b.last_speech, b.speech_text)
        return got == (200, "OK", "sad", "", "AI Stack-chan", "neutral", "やあ", "AI Stack-chan"), got


@item(HTTP, "考えている間に来た /face は、話し終わってから効く",
      "main.cpp loop, WebAPI.cpp handle_chat, ESP32WebServer.cpp handleClient (1つずつ)")
def face_waits():
    llm = LLM(say("おわり"), delay=3)
    with ex(llm) as d:
        first = background(chat, d)
        d.wait_until(lambda s: s.speech_text == "考え中…", 5)
        answers = []
        second = background(lambda: answers.append((get(d, "/face?expression=2"), d.status().last_speech)))
        time.sleep(1.2)
        during = (d.status().expression, len(answers))
        second.join(25)
        first.join(5)
        got = (during, answers and (answers[0][0][2], answers[0][1]), d.status().expression)
        return got == (("doubt", 0), ("OK", "おわり"), "sleepy"), got


@item(HTTP, "決めていないメソッドは 404 で、GET の他は POST と書き、本文も並べる",
      "WebAPI.cpp init_web_server, handleNotFound; Parsing.cpp _parseRequest")
def wrong_method():
    with ex() as d:
        a = post(d, "/config", "abc", method="PUT")
        b = get(d, "/role_set?x=1&y=2")
        c = post(d, "/face?expression=2", "z", method="PUT")
        ok = (a[0] == b[0] == 404 and a[1].startswith("text/html")
              and "File Not Found\n\nURI: /config\nMethod: POST\nArguments: 1\n plain: abc\n</body>" in a[2]
              and "URI: /role_set\nMethod: GET\nArguments: 2\n x: 1\n y: 2\n</body>" in b[2]
              and c[0] == 200 and d.status().expression == "sleepy" and get(d, "/role_get")[2] == DEFAULT_ROLE)
        return ok, (a, b, c)


@item(HTTP, "引数は先に % を戻してから & と = で分ける",
      "Parsing.cpp _parseRequest (urlDecode の後に _parseArguments)")
def decoded():
    llm = LLM(say(""))
    with ex(llm) as d:
        for text in ("1%2B1%3D2", "a%26b", "a+b", "x&text=y"):
            chat(d, text)
        got = [c for r, c in past(llm.bodies[-1]) if r == "user"]
        return got == ["1+1=2", "a", "a b", "x"], got


@item(HTTP, "/chat の本文だけの POST は空の質問になり、答えの本文はいつも空のページ",
      "WebAPI.cpp handle_chat (arg(\"text\"), 空のままの response)")
def chat_post():
    llm = LLM(say("はい"))
    with ex(llm) as d:
        a = post(d, "/chat", "こんにちは")
        b = post(d, "/chat", "text=やあ&voice=3", "application/x-www-form-urlencoded")
        users = [c for r, c in past(llm.bodies[-1]) if r == "user"]
        ok = users == ["", "やあ"] and all(x[0] == 200 and x[1] == "text/html" and "<body></body>" in x[2] for x in (a, b))
        return ok, (users, a, b)


# ---- 設定 -------------------------------------------------------------------
@item(CONFIG, "断られた設定は、どの部分も保存しない",
      "WebAPI.cpp handle_config_post (validate_mcp_servers が保存より前)")
def refused():
    with ex() as d:
        good = config(type=0, enableMemory=True, mcpServers=[{"name": "a", "disabled": True, "url": "u", "port": 80}])
        first = send_config(d, good)[0]
        before = saved(d)
        bad = config(type=3, mcpServers=[{"name": "a", "disabled": True, "url": "u", "port": 80},
                                         {"name": "b", "disabled": True, "url": "u", "port": 65536}])
        bad["sec"]["wifi"]["ssid"] = "other"
        bad["basic"]["servo"]["pin"]["x"] = 7
        answer = send_config(d, bad)
        after = saved(d)
        ok = first == 200 and answer[0] == 400 and answer[2] == "llm.mcpServers[1].port must be from 1 to 65535"
        return ok and before == after and before["ex"]["llm"]["enableMemory"] is True, (answer, before == after, after)


@item(CONFIG, "MCP サーバーのポートは 1 から 65535 の整数だけ", "WebAPI.cpp validate_mcp_servers")
def ports():
    whole, bounds = "llm.mcpServers[0].port must be an integer", "llm.mcpServers[0].port must be from 1 to 65535"
    want = {1: "", 65535: "", 0: bounds, -1: bounds, 65536: bounds, "80": whole, 80.5: whole, 2147483648: whole, None: whole}
    with ex() as d:
        got = {}
        for port in want:
            code, _, body = send_config(d, config(mcpServers=[{"name": "a", "disabled": False, "url": "u", "port": port}]))
            got[port] = "" if code == 200 and body == '{"status":"ok"}' else body if code == 400 else (code, body)
        last = saved(d)["ex"]["llm"]["mcpServers"]
        return got == want and [s["port"] for s in last] == [65535], (got, last)


@item(CONFIG, "MCP サーバーの確かめは、数、種類、name、disabled、url の順",
      "WebAPI.cpp validate_mcp_servers, LLM_N_MCP_SERVERS_MAX")
def server_order():
    cases = [([{}] * 6, "llm.mcpServers must contain at most 5 servers"),
             ({}, "llm.mcpServers must be an array"),
             ([{"name": "a", "disabled": False, "url": "u", "port": 1}, 5], "llm.mcpServers[1] must be an object"),
             ([{"name": "", "disabled": "x", "url": "", "port": 0}], "llm.mcpServers[0].name is required"),
             ([{"name": "a", "disabled": "false", "url": "", "port": 0}], "llm.mcpServers[0].disabled must be true or false"),
             ([{"name": "a", "disabled": False, "url": "", "port": 0}], "llm.mcpServers[0].url is required")]
    with ex() as d:
        got = [send_config(d, config(mcpServers=s)) for s, _ in cases]
        five = send_config(d, config(mcpServers=[{"name": f"s{i}", "disabled": True, "url": "u", "port": 1} for i in range(5)]))
        kept = [s["name"] for s in saved(d)["ex"]["llm"]["mcpServers"]]
        none = send_config(d, config(mcpServers=None))
        ok = [(g[0], g[2]) for g in got] == [(400, m) for _, m in cases]
        return ok and five[0] == none[0] == 200 and kept == ["s0", "s1", "s2", "s3", "s4"] \
            and saved(d)["ex"]["llm"]["mcpServers"] == [], (got, five, kept, none)


@item(CONFIG, "一部だけ送ると、送らなかったところは前の値でなく既定に戻る",
      "WebAPI.cpp build_secret_yaml, build_basic_yaml, build_extend_yaml, handle_config_get")
def partial():
    with ex() as d:
        send_config(d, config(type=3, mcpServers=[{"name": "a", "disabled": False, "url": "u", "port": 1}]))
        first = saved(d)
        code = send_config(d, {"ex": {"llm": {"enableMemory": True}}})[0]
        now = saved(d)
        ok = (first["basic"]["servo"]["pin"] == {"x": 18, "y": 17} and first["ex"]["llm"]["type"] == 3 and code == 200
              and now["basic"] == {"servo": {"pin": {"x": 33, "y": 32}, "offset": {"x": 0, "y": 0}, "center": {"x": 90, "y": 90},
                                             "lower_limit": {"x": 0, "y": 60}, "upper_limit": {"x": 180, "y": 90}},
                                   "takao_base": False, "servo_type": "PWM"}
              and now["ex"] == {"llm": {"type": 0, "enableMemory": True, "mcpServers": []}}
              and now["sec"]["wifi"]["ssid"] == "" and now["source"] == "spiffs" and now["complete"] is True)
        return ok, now


@item(CONFIG, "数の欄は int に入る整数だけを受け取り、他は既定にする", "WebAPI.cpp json_int_or, json_bool_or, build_basic_yaml")
def integers():
    basic = {"servo": {"pin": {"x": 17.0, "y": -1}, "offset": {"x": 2147483647, "y": 2147483648}, "center": {"x": None, "y": 0},
                       "lower_limit": {"x": True, "y": "10"}, "upper_limit": {"x": -5}}, "takao_base": 1, "servo_type": ""}
    with ex() as d:
        send_config(d, {"basic": basic, "ex": {"llm": {"type": 99, "enableMemory": 1}}})
        now = saved(d)
        servo = now["basic"]["servo"]
        got = [servo[k][a] for k in ("pin", "offset", "center", "lower_limit", "upper_limit") for a in "xy"]
        rest = (now["basic"]["takao_base"], now["basic"]["servo_type"], now["ex"]["llm"]["type"], now["ex"]["llm"]["enableMemory"])
        return got == [33, -1, 2147483647, 0, 90, 0, 0, 60, -5, 90] and rest == (False, "PWM", 99, False), (got, rest)


@item(CONFIG, "文字列は引用符と \\ と数字を保ち、改行は YAML で空白になる",
      "WebAPI.cpp quote_yaml_string, parse_yaml_file; YAMLDuino deserializeYml (二重引用符の行の折り返し)")
def strings():
    name, kind = 'a "b" \\n #c: 日本', "SCS'\\\""
    with ex() as d:
        body = config(mcpServers=[{"name": name, "disabled": False, "url": "true", "port": 5}])
        body["sec"]["wifi"]["ssid"] = "home\nnet"
        body["basic"]["servo_type"] = kind
        code = send_config(d, body)[0]
        now = saved(d)
        first = (now["sec"]["wifi"]["ssid"], now["basic"]["servo_type"], now["ex"]["llm"]["mcpServers"])
        body["sec"]["wifi"]["ssid"] = "0123"
        send_config(d, body)
        second = saved(d)["sec"]["wifi"]["ssid"]
        want = ("home net", kind, [{"name": name, "disabled": False, "url": "true", "port": 5}])
        return code == 200 and first == want and second == "0123", (code, first, second)


@item(CONFIG, "読めない設定は理由を返して何も保存せず、中身のない正しい JSON なら保存する",
      "WebAPI.cpp handle_config_post, handle_config_get; ArduinoJson DeserializationError")
def unreadable():
    with ex() as d:
        start = saved(d)
        got = [send_config(d, body) for body in ("", "{", "[1 2]")]
        still = saved(d)
        empty = send_config(d, "[]")
        now = saved(d)
        want = [(400, "JSON parse error: " + r) for r in ("EmptyInput", "IncompleteInput", "InvalidInput")]
        ok = [(g[0], g[2]) for g in got] == want and start["source"] == still["source"] == "none" and still["complete"] is False
        return ok and empty[0] == 200 and (now["source"], now["complete"]) == ("spiffs", True), (got, still["source"], empty, now["source"])


@item(CONFIG, "/config/restart は POST だけ。再起動で履歴と音量は消え、役割は残って初めて会話に効く",
      "WebAPI.cpp init_web_server, handle_config_restart; LLMBase.cpp chatHistory, save_userRole; ChatGPT.cpp load_role; main.cpp setup")
def restarting():
    llm = LLM(call("set_volume", volume=30), say(""), say(""), call("get_volume"), say(""))
    with ex(llm) as d:
        chat(d, "1")
        post(d, "/role_set", "二行の\n\"役\"")
        no = get(d, "/config/restart")[0]
        time.sleep(1)
        chat(d, "2")
        before = llm.bodies[-1]
        yes = restart(d)
        bubble = d.status().speech_text
        chat(d, "3")
        after = llm.bodies[-1]
        got = (no, before["messages"][0]["content"], [c for r, c in past(before) if r == "user"], yes[0], yes[2], bubble,
               after["messages"][0]["content"], [c for r, c in past(after) if r == "user"], results(after))
        return got == (404, DEFAULT_ROLE, ["1", "2"], 200, "Restarting", "AI Stack-chan", "二行の\n\"役\"", ["3"],
                       ["Current speaker volume is 120 (0-255)."]), got


# ---- 会話 -------------------------------------------------------------------
@item(CHAT, "ツールの後の答えが読めないときは、それをツールの答えとして足し、もう一度聞く",
      "ChatGPT.cpp chat, execChatGpt (失敗のとき calledFunc を消さない)")
def garbage_after_tool():
    llm = LLM(call("get_volume"), b"<html>", b"", say("できた"))
    with ex(llm) as d:
        chat(d)
        got = (len(llm.bodies), [(m.get("name"), m["content"]) for m in llm.bodies[-1]["messages"] if m["role"] == "function"],
               d.said)
        return got == (4, [("get_volume", "Current speaker volume is 120 (0-255)."), ("get_volume", "エラーです"),
                           ("get_volume", "わかりません")], "できた"), got


@item(CHAT, "空の答えには「わかりません」と話し、それも履歴に残って次の会話は続く", "ChatGPT.cpp post_json, execChatGpt, chat")
def nothing_back():
    llm = LLM(b"", say("はい"))
    with ex(llm) as d:
        thread = background(chat, d, "1")
        sad = d.wait_until(lambda s: s.speech_text == "わかりません", 8).expression
        thread.join(15)
        first = d.said
        chat(d, "2")
        got = (sad, first, past(llm.bodies[-1]), d.said)
        return got == ("sad", "わかりません", [("user", "1"), ("assistant", "わかりません"), ("user", "2")], "はい"), got


@item(CHAT, "文とツールが一緒に来たら文だけを使う。文が空でもツールは動かない", "ChatGPT.cpp execChatGpt (content が null のときだけ function_call)")
def both():
    def mixed(text):
        answer = call("set_volume", volume=7)
        answer["choices"][0]["message"]["content"] = text
        return answer
    llm = LLM(mixed("文です"), mixed(""), call("get_volume"), say(""))
    with ex(llm) as d:
        chat(d, "1")
        chat(d, "2")
        n, spoken = len(llm.bodies), d.said
        chat(d, "3")
        got = (n, spoken, past(llm.bodies[2]), results(llm.bodies[-1]))
        return got == (2, "文です", [("user", "1"), ("assistant", "文です"), ("user", "2"), ("assistant", ""), ("user", "3")],
                       ["Current speaker volume is 120 (0-255)."]), got


@item(CHAT, "tool_calls の形の答えは使えず、「エラーです」と話して終わる",
      "ChatGPT.cpp execChatGpt, FunctionCall.cpp exec_calledFunc (function_call だけを読む)")
def new_style():
    answer = {"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "set_volume", "arguments": "{\"volume\": 7}"}}]}}]}
    llm = LLM(answer, call("get_volume"), say("はい"))
    with ex(llm) as d:
        chat(d, "1")
        n, spoken = len(llm.bodies), d.said
        chat(d, "2")
        got = (n, spoken, past(llm.bodies[1]), results(llm.bodies[-1]))
        return got == (1, "エラーです", [("user", "1"), ("assistant", "エラーです"), ("user", "2")],
                       ["Current speaker volume is 120 (0-255)."]), got


@item(CHAT, "答えの改行は1つずつ空白にして話し、履歴にもその形で残す", "ChatGPT.cpp execChatGpt (std::replace), chat")
def lines():
    llm = LLM(say("一\n\n二\n"), say("はい"))
    with ex(llm) as d:
        chat(d, "1")
        spoken = d.said
        chat(d, "2")
        got = (spoken, past(llm.bodies[-1])[1])
        return got == ("一  二 ", ("assistant", "一  二 ")), got


@item(CHAT, "履歴は20件まで。ツールの答えも数に入り、終わると消えて1件少なくなる",
      "ChatHistory.cpp push_back, clean_function_role; LLMBase.cpp MAX_HISTORY; ChatGPT.cpp chat")
def full_history():
    llm = LLM(*[say(f"a{i}") for i in range(1, 11)], call("get_volume"), say("a11"), say("a12"))
    with ex(llm) as d:
        for i in range(1, 13):
            chat(d, f"u{i}")
        asked, answered, after = (past(b) for b in llm.bodies[10:13])
        turns = [x for i in range(1, 12) for x in (("user", f"u{i}"), ("assistant", f"a{i}"))]
        ok = (asked == turns[1:21] and answered[:19] == turns[2:21] and len(answered) == 20 and answered[19][0] == "function"
              and after == turns[3:22] + [("user", "u12")])
        return ok, (asked[0], len(asked), answered[0], len(answered), after[0], len(after))


@item(CHAT, "ツールばかり続くと10回で黙って終わり、次の質問の前に答えのない質問が残る",
      "ChatGPT.cpp MAX_REQUEST_COUNT, chat; ChatHistory.cpp clean_function_role")
def endless():
    llm = LLM(*[call("get_volume")] * 10, say("はい"))
    with ex(llm) as d:
        chat(d, "1")
        first = (len(llm.bodies), len(results(llm.bodies[-1])), d.said)
        chat(d, "2")
        got = (first, len(llm.bodies), past(llm.bodies[-1]), d.said)
        return got == ((10, 9, ""), 11, [("user", "1"), ("user", "2")], "はい"), got


@item(CHAT, "声の会話と /chat は同じ履歴を使い、聞き取れなかった番は残らない",
      "AiStackChanMod.cpp STT_ChatGPT; WebAPI.cpp handle_chat; LLMBase.cpp chatHistory")
def shared_history():
    llm = LLM(say("一"), say("二"), say("三"))
    with screen(llm) as (d, dash):
        chat(d, "1")
        listen(d, dash)
        dash.say("")
        sad = d.wait_until(lambda s: s.speech_text == "聞き取れませんでした", 6).expression
        d.wait_until(lambda s: s.speech_text == "", 6)
        time.sleep(.3)
        n = len(llm.bodies)
        listen(d, dash)
        dash.say("2")
        d.wait_until(lambda s: s.last_speech == "二" and not s.speaking, 10)
        time.sleep(.3)
        chat(d, "3")
        got = (sad, n, past(llm.bodies[-1]))
        return got == ("sad", 1, [("user", "1"), ("assistant", "一"), ("user", "2"), ("assistant", "二"), ("user", "3")]), got


# ---- 会話中のツールとタイマー -------------------------------------------------
@item(TOOL, "タイマーは1つだけで、取り消すとまた設定できる", "FunctionCall.cpp timer, timer_change; AiStackChanMod.cpp idle")
def one_timer():
    llm = LLM(call("timer", time=300, action="alarm"), call("timer", time=10, action="shutdown"), call("timer_change", time=0),
              call("timer", time=200, action="shutdown"), say(""))
    with ex(llm, speed=1) as d:
        chat(d)
        shown = remaining(d.wait_until(lambda s: s.speech_text.startswith("残り"), 5).speech_text)
        got = results(llm.bodies[-1])
        return got == ["アラーム設定成功。", "別のタイマーを実行中です。", "タイマーをキャンセルしました。", "200秒後にパワーオフします。"] \
            and 180 <= shown <= 200, (got, shown)


@item(TOOL, "短く変えたタイマーは変えたときから数え、鳴った後は次を設定できる",
      "FunctionCall.cpp timer_change, alarmTimerCallback; AiStackChanMod.cpp idle")
def shorter():
    llm = LLM(call("timer", time=600, action="alarm"), say(""), call("timer_change", time=5), say(""),
              call("timer", time=90, action="alarm"), say(""))
    with ex(llm, speed=1) as d:
        chat(d, "1")
        time.sleep(3)
        before = remaining(d.status().speech_text)
        chat(d, "2")
        now = remaining(d.wait_until(lambda s: (remaining(s.speech_text) or 99) < 10, 4).speech_text)
        d.wait_until(lambda s: s.speech_text == "", 9)
        chat(d, "3")
        got = (before, now, results(llm.bodies[3]), results(llm.bodies[5]), d.said)
        return 590 <= (before or 0) <= 598 and now is not None and now <= 5 and got[2:] == (
            ["タイマーの設定時間を5秒に変更しました。"], ["アラーム設定成功。"], ""), got


@item(TOOL, "電源を切るタイマーは、時間を変えても電源を切る前に「おやすみなさい。」と出す",
      "FunctionCall.cpp timer (powerOffTimerCallback), timer_change")
def good_night():
    llm = LLM(call("timer", time=600, action="shutdown"), call("timer_change", time=4), say(""))
    with ex(llm, speed=1) as d:
        chat(d)
        d.wait_until(lambda s: s.speech_text.startswith("残り"), 3)
        shown = d.wait_until(lambda s: not s.speech_text.startswith("残り"), 9)
        got = (results(llm.bodies[-1]), shown.speech_text, shown.last_speech)
        return got == (["600秒後にパワーオフします。", "タイマーの設定時間を4秒に変更しました。"], "おやすみなさい。", ""), got


@item(TOOL, "知らない動作のタイマーと知らないツールは空の答えになり、タイマーは動かない", "FunctionCall.cpp timer, exec_calledFunc")
def unknown():
    llm = LLM(call("timer", time=50, action="beep"), call("dance", x=1), call("timer", time=70, action="alarm"), say("よし"))
    with ex(llm) as d:
        chat(d)
        got = ([(m["name"], m["content"]) for m in llm.bodies[-1]["messages"] if m["role"] == "function"], d.said)
        return got == ([("timer", ""), ("dance", ""), ("timer", "アラーム設定成功。")], "よし"), got


@item(TOOL, "音量の引数は文字列や小数でも数にし、0 から 255 に収め、なければ 0",
      "FunctionCall.cpp exec_calledFunc, set_volume; ArduinoJson の変換と一重引用符")
def loose_volume():
    llm = LLM(raw("set_volume", "{'volume':'80'}"), raw("set_volume", '{"volume":12.9}'), raw("set_volume", '{"volume":256}'),
              raw("set_volume", '{"volume":-1}'), raw("set_volume", '{"volume":9}'), raw("set_volume", "{}"),
              call("get_volume"), say(""))
    with ex(llm) as d:
        chat(d)
        got = results(llm.bodies[-1])
        return got == [f"音量を{n}に設定しました。" for n in (80, 12, 255, 0, 9, 0)] + ["Current speaker volume is 0 (0-255)."], got


@item(TOOL, "読めない引数は「エラーです」がツールの答えになり、何も変えずに会話は続く", "FunctionCall.cpp exec_calledFunc")
def broken_arguments():
    llm = LLM(raw("set_volume", '{"volume":'), raw("get_volume", ""), call("get_volume"), say("続き"))
    with ex(llm) as d:
        thread = background(chat, d)
        sad = d.wait_until(lambda s: s.speech_text == "エラーです", 8).expression
        thread.join(20)
        got = (sad, results(llm.bodies[-1]), d.said)
        return got == ("sad", ["エラーです", "エラーです", "Current speaker volume is 120 (0-255)."], "続き"), got


@item(TOOL, "覚えたことはすぐ /memory_get に出るが、会話に入るのは再起動の後。消しても会話には再起動まで残る",
      "FunctionCall.cpp fn_update_memory; LLMBase.cpp save_userInfo, clear_userInfo; ChatGPT.cpp load_role (InitBuffer)")
def memory_flow():
    llm = LLM(call("update_memory", memory="犬が好き"), say(""))
    with ex(llm) as d:
        configure(d, enableMemory=True)
        chat(d, "1")
        first = (results(llm.bodies[-1]), get(d, "/memory_get")[2], llm.bodies[-1]["messages"][2]["content"])
        restart(d)
        chat(d, "2")
        second = llm.bodies[-1]["messages"][2]["content"]
        cleared = (get(d, "/memory_clear")[2], get(d, "/memory_get")[2])
        chat(d, "3")
        third = llm.bodies[-1]["messages"][2]["content"]
        got = (first, second, cleared, third)
        return got == ((["Memory update successful."], "User Info: 犬が好き", "User Info: "), "User Info: 犬が好き",
                       ("Memory clear successful", "User Info: "), "User Info: 犬が好き"), got


@item(TOOL, "記憶を使わない設定に戻すと、覚えたことは会話に入らないが、消えもせず書き換えもできない",
      "ChatGPT.cpp load_role; FunctionCall.cpp fn_update_memory; LLMBase.cpp get_userInfo")
def memory_off_again():
    llm = LLM(call("update_memory", memory="東京に住む"), say(""), call("update_memory", memory="別"), say(""))
    with ex(llm) as d:
        configure(d, enableMemory=True)
        chat(d, "1")
        configure(d, enableMemory=False)
        chat(d, "2")
        body = llm.bodies[-1]
        got = (body["messages"][1]["content"], body["messages"][2]["content"], results(body), get(d, "/memory_get")[2])
        return got == (NO_MEMORY, "User Info: ", ["Memory is disabled."], "User Info: 東京に住む"), got


@item(TOOL, "話している間は残り時間の吹き出しが止まり、話し終わると追いつく", "AiStackChanMod.cpp idle; main.cpp loop; PlayMP3.cpp playMP3")
def frozen():
    llm = LLM(call("timer", time=300, action="alarm"), say(""))
    with ex(llm, speed=1) as d:
        chat(d)
        d.wait_until(lambda s: s.speech_text.startswith("残り"), 5)
        background(get, d, "/speech?say=" + LONG, 50)
        d.wait_until(lambda s: s.speaking, 8)
        time.sleep(.3)
        start, seen = time.perf_counter(), set()
        while (s := d.status()).speaking and time.perf_counter() - start < 30:
            seen.add(s.speech_text)
            time.sleep(.05)
        lasted = time.perf_counter() - start
        time.sleep(.7)
        after = remaining(d.status().speech_text)
        got = (seen, lasted, after)
        return lasted > 2 and len(seen) == 1 and after is not None and remaining(next(iter(seen))) - after >= int(lasted) - 1, got


@item(TOOL, "再起動でタイマーは消え、次を設定できる。明るさは 255 までに収める",
      "FunctionCall.cpp xAlarmTimer, timer, set_brightness, get_brightness; WebAPI.cpp handle_config_restart")
def timer_restart():
    llm = LLM(call("timer", time=2000, action="alarm"), say(""), call("timer", time=1000, action="alarm"),
              call("set_brightness", brightness=999), call("get_brightness"), say(""))
    with ex(llm) as d:
        chat(d, "1")
        first = d.wait_until(lambda s: s.speech_text.startswith("残り"), 5).speech_text
        restart(d)
        shown = d.status().speech_text
        chat(d, "2")
        got = (shown, results(llm.bodies[-1]))
        return got == ("AI Stack-chan", ["アラーム設定成功。", "画面の明るさを255に設定しました。",
                                         "Current display brightness is 255 (0-255)."]), (first, got)


# ---- MCP サーバー -----------------------------------------------------------
@item(MCP, "ツールを使うたびにつなぎ直し、引数をそのまま渡し、答えの JSON を丸ごと LLM に渡す",
      "MCPClient.cpp mcp_list_tools, mcp_call_tool, pole_stream; FunctionCall.cpp exec_calledFunc")
def mcp_arguments():
    mcp = Mcp("weather", text="晴れ")
    given = {"place": "東京", "days": [1, 2], "deep": {"a": None, "b": True}, "n": -1.5}
    llm = LLM(call("weather", **given), call("weather"), say("はい"))
    with ex(llm) as d:
        configure(d, mcpServers=[mcp.entry()])
        n = mcp.connections
        start = len(mcp.messages)
        chat(d)
        methods = [m["method"] for m in mcp.messages[start:]]
        got = (n, mcp.connections, methods, mcp.calls, [told(c) for c in results(llm.bodies[-1])], d.said)
        return got == (1, 3, ["initialize", "notifications/initialized", "tools/call"] * 2,
                       [{"name": "weather", "arguments": given}, {"name": "weather", "arguments": {}}], ["晴れ", "晴れ"], "はい"), got


@item(MCP, "本体のツールと同じ名前なら MCP サーバーのほうを使う", "FunctionCall.cpp exec_calledFunc (MCP を先に探す), ChatGPT.cpp load_role")
def mcp_first():
    mcp = Mcp("set_volume", text="外で変えた")
    llm = LLM(call("set_volume", volume=33), call("get_volume"), say(""))
    with ex(llm) as d:
        configure(d, mcpServers=[mcp.entry()])
        chat(d)
        out = results(llm.bodies[-1])
        got = (mcp.calls, told(out[0]), out[1], names(llm.bodies[0]))
        return got == ([{"name": "set_volume", "arguments": {"volume": 33}}], "外で変えた", "Current speaker volume is 120 (0-255).",
                       ["set_volume", *BUILT_IN]), got


@item(MCP, "同じツールを持つサーバーが2つあれば先のものを使い、それを止めて再起動すると後のものになる",
      "FunctionCall.cpp exec_calledFunc; ChatGPT.cpp load_role; MCPClient.cpp initMcpClientList")
def mcp_two():
    a, b = Mcp("find", "one", text="A"), Mcp("find", "two", text="B")
    llm = LLM(call("find"), say(""), call("find"), say(""))
    with ex(llm) as d:
        configure(d, mcpServers=[a.entry("a"), b.entry("b")])
        chat(d, "1")
        first = (told(results(llm.bodies[1])[0]), names(llm.bodies[0])[:5])
        a_connections = a.connections
        configure(d, mcpServers=[a.entry("a", True), b.entry("b")])
        chat(d, "2")
        second = (told(results(llm.bodies[3])[0]), names(llm.bodies[2])[:3])
        got = (first, second, len(a.calls), len(b.calls), a.connections - a_connections)
        return got == (("A", ["find", "one", "find", "two", "update_memory"]), ("B", ["find", "two", "update_memory"]), 1, 1, 0), got


@item(MCP, "起動のときにいなかったサーバーは、後で現れても再起動まで使わない。他のサーバーは使える",
      "MCPClient.cpp MCPClient (isConnected); ChatGPT.cpp load_role")
def mcp_late():
    port = free_port()
    other = Mcp("other", text="動く")
    llm = LLM(call("late"), call("other"), say(""))
    with ex(llm) as d:
        late = {"name": "late", "disabled": False, "url": "127.0.0.1", "port": port}
        configure(d, mcpServers=[late, other.entry()])
        mcp = Mcp("late", port=port)
        chat(d, "1")
        out = results(llm.bodies[-1])
        first = (names(llm.bodies[-1])[:2], out[0], told(out[1]), mcp.connections)
        restart(d)
        chat(d, "2")
        got = (first, names(llm.bodies[-1])[:3])
        return got == ((["other", "update_memory"], "", "動く", 0), ["late", "other", "update_memory"]), got


@item(MCP, "途中でいなくなったサーバーのツールは空の答えになり、会話は続く。ツールの一覧には残る",
      "MCPClient.cpp mcp_call_tool (つながらなければ空); ChatGPT.cpp InitBuffer")
def mcp_gone():
    mcp = Mcp("find")
    llm = LLM(call("find"), say("一"), call("find"), say("二"))
    with ex(llm) as d:
        configure(d, mcpServers=[mcp.entry()])
        chat(d, "1")
        first = told(results(llm.bodies[1])[0])
        mcp.close()
        chat(d, "2")
        got = (first, results(llm.bodies[-1]), names(llm.bodies[-1])[0], d.said)
        return got == ("答え", [""], "find", "二"), got


@item(MCP, "1つのサーバーのツールは20個までで、21個目は見せず、呼ばれても使わない", "MCPClient.cpp TOOLS_LIST_MAX, MCPClient, search_tool")
def mcp_twenty():
    mcp = Mcp(*[f"t{i}" for i in range(1, 22)])
    llm = LLM(call("t21"), call("t20"), say(""))
    with ex(llm) as d:
        configure(d, mcpServers=[mcp.entry()])
        chat(d)
        out = results(llm.bodies[-1])
        got = (names(llm.bodies[0]), out[0], told(out[1]), [c["name"] for c in mcp.calls])
        return got == ([f"t{i}" for i in range(1, 21)] + BUILT_IN, "", "答え", ["t20"]), got


@item(MCP, "答えの前に届く知らせは読み飛ばす", "MCPClient.cpp pole_stream (result を含む行だけを答えとする)")
def mcp_noise():
    noise = [{"jsonrpc": "2.0", "method": "notifications/progress", "params": {"progress": i}} for i in range(3)]
    mcp = Mcp("find", text="本物", noise=noise)
    llm = LLM(call("find"), say("はい"))
    with ex(llm) as d:
        configure(d, mcpServers=[mcp.entry()])
        chat(d)
        got = (names(llm.bodies[0])[0], told(results(llm.bodies[-1])[0]), d.said)
        return got == ("find", "本物", "はい"), got


@item(MCP, "保存しただけではサーバーにつながず、再起動してから使う。壊れた引数ではサーバーを呼ばない",
      "WebAPI.cpp handle_config_post; Robot.cpp initLLM; FunctionCall.cpp exec_calledFunc")
def mcp_saved_only():
    mcp = Mcp("find")
    llm = LLM(say(""), raw("find", '{"a":'), say("次"))
    with ex(llm) as d:
        send_config(d, config(mcpServers=[mcp.entry()]))
        time.sleep(1)
        chat(d, "1")
        before = (mcp.connections, names(llm.bodies[0]))
        restart(d)
        chat(d, "2")
        got = (before, mcp.connections, names(llm.bodies[1])[0], results(llm.bodies[-1]), mcp.calls, d.said)
        return got == ((0, BUILT_IN), 1, "find", ["エラーです"], [], "次"), got


# ---- 画面と首の動き ---------------------------------------------------------
@item(SCREEN, "QR を出したままページを一回りすると QR は消え、次の1押しは何も出さず、その次で出る",
      "AiStackChanMod.cpp btnC_pressed (isQrDrawing), pause; VolumeSettingMod.cpp pause")
def qr_round():
    with screen() as (d, dash):
        dash.press("qr")
        dash.wait(lambda: dash.panel)
        first = d.status().speech_text
        time.sleep(.5)
        for page in ("status", "volume", "talk"):
            turn(dash, "next_page", page)
        back = dash.panel
        dash.press("qr")
        time.sleep(1.2)
        pressed = dash.panel
        dash.press("qr")
        dash.wait(lambda: dash.panel)
        got = (first, back, pressed)
        return got == ("", "", ""), got


@item(SCREEN, "状態のページは、開いていたタブを他のページへ行っても覚えていて、再起動で最初のタブと会話のページに戻る",
      "StatusMonitorMod.cpp current_page_no, init, buildSystemStatus, buildAiServiceStatus; ModManager.cpp change_mod")
def tabs():
    with screen() as (d, dash):
        turn(dash, "next_page", "status")
        first = "Firmware Version:0.26.1" in dash.panel and "MCP Servers" not in dash.panel
        dash.press("tab_ai")
        dash.wait(lambda: "MCP Servers" in dash.panel)
        time.sleep(.3)
        turn(dash, "previous_page", "talk")
        hidden = dash.panel
        turn(dash, "previous_page", "volume")
        volume = "Volume: 120" in dash.panel
        turn(dash, "previous_page", "status")
        kept = "OpenAI Realtime" in dash.panel and "Firmware" not in dash.panel
        restart(d)
        dash.wait(lambda: dash.state.get("page") == "talk", 8)
        turn(dash, "next_page", "status")
        again = "Firmware Version" in dash.panel and "MCP Servers" not in dash.panel
        got = (first, hidden, volume, kept, again)
        return got == (True, "", True, True, True), (got, dash.panel)


@item(SCREEN, "音量のボタンは10ずつで、端では 0 と 255 に止まり、そこからまた10ずつ動く。会話で決めた音量から始まる",
      "VolumeSettingMod.cpp btnA_pressed, btnC_pressed, update; FunctionCall.cpp set_volume")
def volume_edges():
    llm = LLM(call("set_volume", volume=246), say(""), call("set_volume", volume=9), say(""), call("get_volume"), say(""))
    with screen(llm) as (d, dash):
        turn(dash, "previous_page", "volume")
        got = []

        def step(area, want):
            dash.press(area)
            dash.wait(lambda: f"Volume: {want}" in dash.panel, 5)
            got.append(want)
            time.sleep(1.3)
        chat(d, "1")
        dash.wait(lambda: "Volume: 246" in dash.panel)
        time.sleep(.3)
        step("volume_up", 255)
        step("volume_down", 245)
        step("volume_up", 255)
        chat(d, "2")
        time.sleep(.5)
        step("volume_down", 0)
        step("volume_up", 10)
        chat(d, "3")
        time.sleep(.5)
        last = (results(llm.bodies[-1]), d.status().speech_text)
        return last == (["Current speaker volume is 10 (0-255)."], "A:- B:Test C:+"), (got, last)


@item(SCREEN, "AI のタブは、保存しただけの設定ではなく動いている設定を、止めたサーバーには印を付けて出す",
      "StatusMonitorMod.cpp buildAiServiceStatus; WebAPI.cpp handle_config_post")
def ai_tab():
    off = {"name": "とまり", "disabled": True, "url": "10.0.0.9", "port": 8123}
    with screen() as (d, dash):
        turn(dash, "next_page", "status")
        dash.press("tab_ai")
        dash.wait(lambda: "MCP Servers" in dash.panel)
        send_config(d, config(enableMemory=True, mcpServers=[off]))
        time.sleep(1)
        before = "Memory: Disabled" in dash.panel and "(none)" in dash.panel and "とまり" not in dash.panel
        restart(d)
        dash.wait(lambda: dash.state.get("page") == "talk", 8)
        turn(dash, "next_page", "status")
        dash.press("tab_ai")
        dash.wait(lambda: "MCP Servers" in dash.panel)
        after = all(t in dash.panel for t in ("Memory: Enabled", "- とまり [disabled]", "10.0.0.9:8123")) and "(none)" not in dash.panel
        return before and after, (before, dash.panel)


@item(SCREEN, "話している間に押したボタンは、話し終わっても効かない", "main.cpp loop (M5.update は話し終わるまで呼ばれない); Robot.cpp speech")
def lost_press():
    with screen(speed=1) as (d, dash):
        turn(dash, "previous_page", "volume")
        background(get, d, "/speech?say=" + LONG, 50)
        d.wait_until(lambda s: s.speaking, 8)
        time.sleep(.5)
        dash.press("volume_up")
        time.sleep(.5)
        still = d.status().speaking
        dash.press("next_page")
        d.wait_until(lambda s: not s.speaking, 35)
        time.sleep(2)
        first = ("Volume: 120" in dash.panel, dash.state.get("page"))
        dash.press("volume_up")
        dash.wait(lambda: "Volume: 130" in dash.panel, 5)
        return still and first == (True, "volume"), (still, first)


@item(SCREEN, "考えている間、/chat では首は正面のまま、声の会話では動く",
      "AiStackChanMod.cpp STT_ChatGPT (servo_home = false); WebAPI.cpp handle_chat; main.cpp servo")
def thinking_head():
    llm = LLM(say(""), delay=9)
    with screen(llm, speed=4, idle_motion=True) as (d, dash):
        time.sleep(2)
        thread = background(chat, d, "1")
        d.wait_until(lambda s: s.speech_text == "考え中…", 5)
        still = swing(d, 7)
        thread.join(15)
        time.sleep(.5)
        listen(d, dash)
        dash.say("2")
        d.wait_until(lambda s: s.speech_text == "考え中…", 5)
        moved = swing(d, 7.5)
        return still < 1 < moved < 20, (still, moved)


@item(SCREEN, "ウェイクワードは空いている一番小さい番号に入る", "WakeWord.cpp wakeword_regist, delete_mfcc; FunctionCall.cpp delete_wakeword; AiStackChanMod.cpp idle")
def wakeword_numbers():
    llm = LLM(call("delete_wakeword", idx=0), call("delete_wakeword", idx=99), say(""))
    with screen(llm) as (d, dash):
        register(d, dash, 0)
        register(d, dash, 1)
        chat(d)
        time.sleep(.5)
        register(d, dash, 0)
        register(d, dash, 2)
        got = results(llm.bodies[-1])
        return got == ["ウェイクワード#0を削除しました。", "ウェイクワード#99を削除しました。"], got


@item(SCREEN, "登録したウェイクワードは再起動しても残るが、使うにはボタンでまた有効にする",
      "WakeWord.cpp wakeword_init, mode; AiStackChanMod.cpp btnA_pressed, idle")
def wakeword_restart():
    with screen(LLM(say(""))) as (d, dash):
        register(d, dash, 0)
        dash.press("wakeword_voice")  # 登録するとすぐ有効になる
        d.wait_until(lambda s: s.speech_text == "御用でしょうか？", 6)
        time.sleep(.2)
        dash.say("")
        d.wait_until(lambda s: s.speech_text == "聞き取れませんでした", 6)
        d.wait_until(lambda s: s.speech_text == "", 6)
        restart(d)
        dash.press("wakeword_voice")
        ignored = quiet(d, dash)
        dash.press("wakeword")
        d.wait_until(lambda s: s.speech_text == "ウェイクワード有効", 6)
        d.wait_until(lambda s: s.speech_text == "", 5)
        time.sleep(.3)
        dash.press("wakeword_voice")
        d.wait_until(lambda s: s.speech_text == "御用でしょうか？", 6)
        time.sleep(.2)
        dash.say("")
        return ignored, ignored


@item(SCREEN, "ツールでの有効化は会話のページに戻ってから効き、有効なときにまた頼むと無効になる",
      "FunctionCall.cpp wakeword_enable (wakeword_enable_required); AiStackChanMod.cpp idle, btnA_pressed")
def wakeword_later():
    llm = LLM(call("wakeword_enable"), call("wakeword_enable"), say(""), call("wakeword_enable"), say(""))
    with screen(llm) as (d, dash):
        turn(dash, "previous_page", "volume")
        chat(d, "1")
        time.sleep(1.5)
        waiting = d.status().speech_text
        dash.press("next_page")
        d.wait_until(lambda s: s.speech_text == "ウェイクワード有効", 8)
        after = d.wait_until(lambda s: s.speech_text != "ウェイクワード有効", 5).speech_text
        time.sleep(1.5)
        settled = d.status().speech_text  # 2回頼んでも、切り替わるのは1回
        background(chat, d, "2")
        d.wait_until(lambda s: s.speech_text == "ウェイクワード無効", 10)
        got = (waiting, after, settled, results(llm.bodies[-1]))
        return got == ("A:- B:Test C:+", "", "", ["ウェイクワードを有効化しました。"]), got


@item(SCREEN, "音量のページにいる間に終わったタイマーは、そこでは何も出さないが、次のタイマーは設定できる",
      "FunctionCall.cpp alarmTimerCallback, timer; VolumeSettingMod.cpp idle; AiStackChanMod.cpp idle")
def timer_other_page():
    llm = LLM(call("timer", time=8, action="alarm"), call("timer", time=9, action="alarm"), say(""),
              call("timer", time=400, action="alarm"), say(""))
    with screen(llm, speed=1) as (d, dash):
        turn(dash, "previous_page", "volume")
        chat(d, "1")
        seen, end = set(), time.perf_counter() + 11
        time.sleep(.5)
        while time.perf_counter() < end:
            seen.add(d.status().speech_text)
            time.sleep(.05)
        chat(d, "2")
        got = (results(llm.bodies[2]), seen, results(llm.bodies[-1]))
        return got == (["アラーム設定成功。", "別のタイマーを実行中です。"], {"A:- B:Test C:+"}, ["アラーム設定成功。"]), got


if __name__ == "__main__":
    main(ITEMS)
