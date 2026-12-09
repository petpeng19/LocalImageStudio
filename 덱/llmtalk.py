"""덱 입력칸 → 로컬 스튜디오 LLM 채팅(/api/llm/talk) 연결.

Windows 에서는 막혀 있는 소켓 읽기를 다른 스레드에서 풀 수 없어서,
0.5초마다 '멈춤' 을 확인하며 직접 읽는다. 연결을 끊으면 앱도 생성을 멈춘다.
"""
import json
import socket
import time
from pathlib import Path
from urllib.parse import urlsplit

CRLF = b"\r\n"
HEAD_END = CRLF + CRLF
NL = b"\n"
IDLE = 300   # 이만큼(초) 아무것도 안 오면 끊긴 것으로 본다
CATALOG = Path(__file__).resolve().parent.parent / "app" / "static" / "llm_catalog.json"


def model_name(mid):
    try:
        for m in json.loads(CATALOG.read_text(encoding="utf-8")).get("models", []):
            if m.get("id") == mid:
                return m.get("name") or mid
    except (OSError, ValueError, AttributeError):
        pass
    return mid


def pick(lis, error):
    """쓸 모델을 고른다: 켜져 있는 모델 → 없으면 받은 모델 중 첫 번째."""
    st = lis.get("/api/llm/status", timeout=(2, 10))
    builds = ((st.get("runtime") or {}).get("builds") or {})
    if not any(b.get("installed") for b in builds.values()):
        raise error("LLM 실행 프로그램(llama.cpp)을 아직 받지 않았습니다. 앱의 'LLM 도우미' 창에서 먼저 받아 주세요.")
    run = (st.get("run") or {}).get("model")
    if run and run.get("id") and run.get("quant"):
        return {"id": run["id"], "quant": run["quant"], "build": run.get("build")}, run.get("name") or model_name(run["id"])
    for f in st.get("files") or []:
        if f.get("installed"):
            return {"id": f["id"], "quant": f["quant"], "build": None}, model_name(f["id"])
    raise error("받은 LLM 모델이 없습니다. 앱 ☰ → '로컬 LLM 추가 다운로드' 에서 먼저 받아 주세요.")


class Stream:
    def __init__(self, sock, holder):
        self.sock, self.holder, self.buf = sock, holder, b""
        sock.settimeout(0.5)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def recv(self):
        """조각 하나. 멈추면 None, 끝이면 b""."""
        quiet = time.monotonic()
        while True:
            if self.holder.get("stop"):
                return None
            try:
                data = self.sock.recv(65536)
                return data
            except socket.timeout:
                if time.monotonic() - quiet > IDLE:
                    raise TimeoutError("LLM 이 오래 답하지 않아 끊었습니다.")

    def status(self):
        while HEAD_END not in self.buf:
            data = self.recv()
            if data is None:
                return None, b""
            if not data:
                raise ConnectionError("로컬 스튜디오가 답 없이 연결을 끊었습니다.")
            self.buf += data
        head, self.buf = self.buf.split(HEAD_END, 1)
        first = head.split(CRLF, 1)[0].decode("latin-1").split()
        code = int(first[1]) if len(first) > 1 and first[1].isdigit() else 0
        return code, head

    def rest(self):
        out = self.buf
        while True:
            data = self.recv()
            if not data:
                return out
            out += data

    def lines(self):
        while True:
            while NL in self.buf:
                line, self.buf = self.buf.split(NL, 1)
                if line.strip():
                    yield line
            data = self.recv()
            if data is None:
                return
            if not data:
                if self.buf.strip():
                    yield self.buf
                return
            self.buf += data


def talk(lis, msgs, model, holder, error):
    """(kind, value) 를 차례로 내보낸다: ("state", {...}), ("d", 글조각), ("done", {...})."""
    parts = urlsplit(lis.base())
    body = json.dumps({"msgs": msgs, "id": model["id"], "quant": model["quant"], "build": model.get("build")},
                      ensure_ascii=False).encode("utf-8")
    for attempt in (0, 1):
        if holder.get("stop"):
            return
        if not lis.token:
            lis.fetch_config()
        host = parts.hostname or "127.0.0.1"
        port = parts.port or 80
        head = CRLF.join([
            b"POST /api/llm/talk HTTP/1.0",
            f"Host: {host}:{port}".encode("ascii"),
            b"Content-Type: application/json",
            f"Content-Length: {len(body)}".encode("ascii"),
            f"X-LIS-Token: {lis.token or ''}".encode("ascii"),
            b"Connection: close",
        ]) + HEAD_END
        sock = socket.create_connection((host, port), timeout=5)
        holder["sock"] = sock
        with Stream(sock, holder) as s:
            sock.sendall(head + body)
            code, _ = s.status()
            if code is None:
                return
            if code == 403 and attempt == 0:
                lis.token = None   # 앱을 다시 켜서 토큰이 바뀐 것: 다시 받아 한 번 더
                continue
            if code != 200:
                raw = s.rest()
                try:
                    text = json.loads(raw.decode("utf-8")).get("error") or ""
                except (ValueError, AttributeError):
                    text = ""
                if code == 403:
                    text = "로컬 스튜디오가 덱의 요청을 거부했습니다(403). 앱을 다시 켠 뒤 덱도 다시 켜 주세요."
                raise error(text or f"로컬 스튜디오 오류 {code}")
            done = False
            for line in s.lines():
                try:
                    o = json.loads(line.decode("utf-8"))
                except ValueError:
                    continue
                if o.get("error"):
                    raise error(str(o["error"]))
                if "d" in o:
                    yield "d", str(o["d"])
                elif o.get("done"):
                    done = True
                    yield "done", o
                elif o.get("state"):
                    yield "state", o
            if not done and not holder.get("stop"):
                raise error("답이 중간에 끊겼습니다. 로컬 스튜디오가 꺼졌거나 LLM 이 멈췄을 수 있습니다.")
            return


def save_chat(lis, chat):
    payload = {"id": chat["id"], "title": chat.get("title") or "덱 대화", "pin": False, "mem_at": 0,
               "msgs": [{k: v for k, v in m.items() if k != "pending"} for m in chat.get("msgs") or []]}
    return lis.post("/api/llm/chat_save", {"chat": payload}, timeout=(2, 20))
