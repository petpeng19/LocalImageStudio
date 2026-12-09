"""덱 위쪽 입력칸에서 여는 작은 LLM 대화 창.

앱의 LLM 채팅과 같은 API(/api/llm/talk)를 쓰고, 대화는 앱의 대화 목록에도 저장된다(제목 '덱 · …').
그림 생성·선별 같은 일은 직접 하지 않는다: 모델이 [[실행: …]] 줄을 쓰면 '앱에서 계획 만들기'로 앱의 그 대화를 연다.
"""
import html
import logging
import os
import re
import threading
import time
import uuid

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

ACTION = re.compile(r"\[\[\s*실행\s*:\s*(.+?)\s*\]\]")
FENCE = re.compile(r"```([^\n`]*)\n(.*?)(?:```|$)", re.S)

CHAT_QSS = """
QTextBrowser#chatLog { background: rgba(0, 0, 0, 60); border: 1px solid rgba(255, 255, 255, 16); border-radius: 12px;
    padding: 6px; color: #E6E6EE; }
QPlainTextEdit#chatIn { background: #0F0F13; border: 1px solid rgba(255, 255, 255, 30); border-radius: 10px;
    padding: 4px 8px; color: #F2F2F7; }
QPlainTextEdit#chatIn:focus { border: 1px solid #A99BFF; }
QLabel#chatSt { color: #AFAFBC; font-size: @SMALL@px; }
QLabel#chatSt[err=true] { color: #F08C8C; }
QPushButton#chatSend { background: #A99BFF; color: #121218; border: 1px solid #A99BFF; font-weight: 700; padding: 5px 14px; }
QPushButton#chatSend:hover { background: #BBB0FF; }
QPushButton#chatStop { background: rgba(240, 140, 140, 40); border: 1px solid rgba(240, 140, 140, 140); color: #F6C2C2; }
"""

LOG_CSS = """
body { font-size: 13px; }
.u { color: #121218; background: #CFC6FF; }
.who { color: #8A8A98; font-size: 11px; }
.err { color: #F08C8C; }
.note { color: #8A8A98; font-size: 11px; }
pre { background: #0B0B0F; color: #F0E6FF; }
.act { color: #EDD48A; }
a { color: #F0A3F2; }
"""


class Bridge(QObject):
    event = Signal(int, str, object)   # (차례 번호, 종류, 값) — 작업 스레드 → 화면 스레드


class ChatInput(QPlainTextEdit):
    submit = Signal()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.submit.emit()
            return
        super().keyPressEvent(event)


class ChatPanel(QWidget):
    def __init__(self, deck):
        super().__init__(None)
        self.deck = deck
        self.setWindowTitle("로컬 스튜디오 덱 · LLM 대화")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.chat = None
        self.busy = False
        self.closing = False
        self.turn = 0
        self.holder = {}
        self.started = 0
        self.model_name = ""
        self.bridge = Bridge()
        self.bridge.event.connect(self.on_event)
        self.paint_timer = QTimer(self, singleShot=True, interval=70)
        self.paint_timer.timeout.connect(self.render)
        self.clock = QTimer(self, interval=1000)
        self.clock.timeout.connect(self.tick)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        frame = QFrame(objectName="deck")
        outer.addWidget(frame)
        root = QVBoxLayout(frame)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(6)
        head.addWidget(QLabel("LLM 대화", objectName="brand"))
        self.model = QLabel("", objectName="chip")
        self.model.hide()
        head.addWidget(self.model)
        head.addStretch(1)
        for label, tip, fn in (("새 대화", "지금 대화를 끝내고 새로 시작(지금 대화는 앱의 LLM 채팅 목록에 남음)", self.new_chat),
                               ("앱에서 이어 하기", "앱의 LLM 채팅 탭에서 이 대화를 엽니다", self.open_in_app)):
            button = QPushButton(label)
            button.setToolTip(tip)
            button.setAutoDefault(False)
            button.clicked.connect(fn)
            head.addWidget(button)
        close = QPushButton("✕")
        close.setToolTip("창 닫기(대화는 그대로 남음, 덱 위쪽 칸에서 다시 열림)")
        close.setFixedWidth(34)
        close.clicked.connect(self.hide)
        head.addWidget(close)
        root.addLayout(head)
        self.log = QTextBrowser(objectName="chatLog")
        self.log.setOpenLinks(False)
        self.log.anchorClicked.connect(self.link)
        self.log.document().setDefaultStyleSheet(LOG_CSS)
        root.addWidget(self.log, 1)
        self.status = QLabel("", objectName="chatSt")
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.input = ChatInput(objectName="chatIn")
        self.input.setPlaceholderText("LLM 에게 묻기 · Enter 보내기, Shift+Enter 줄바꿈")
        self.input.setFixedHeight(54)
        self.input.submit.connect(lambda: self.send(self.input.toPlainText()))
        row.addWidget(self.input, 1)
        self.send_button = QPushButton("보내기", objectName="chatSend")
        self.send_button.clicked.connect(lambda: self.send(self.input.toPlainText()))
        self.stop_button = QPushButton("멈추기", objectName="chatStop")
        self.stop_button.clicked.connect(self.stop)
        self.stop_button.hide()
        row.addWidget(self.send_button)
        row.addWidget(self.stop_button)
        root.addLayout(row)
        self.resize(deck.width(), 340)
        self.render()

    # ------------------------------------------------------------ 창
    def apply_style(self, qss, scale):
        self.setStyleSheet(qss + CHAT_QSS.replace("@SMALL@", str(round(10.5 * scale))))

    def apply_flags(self):
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        if self.deck.cfg["top"]:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        visible = self.isVisible()
        self.setWindowFlags(flags)
        self.setWindowOpacity(max(0.9, self.deck.cfg["opacity"] / 100))
        if visible:
            self.show()

    def place(self):
        """덱 바로 아래(자리가 없으면 위)에 붙인다."""
        deck = self.deck.frameGeometry()
        screen = (self.deck.screen() or QApplication.primaryScreen()).availableGeometry()
        width = max(480, deck.width())
        height = min(380, max(260, screen.height() // 3))
        self.resize(width, height)
        x = min(max(screen.left(), deck.left()), screen.right() - width)
        y = deck.bottom() + 6
        if y + height > screen.bottom():
            y = max(screen.top(), deck.top() - height - 6)
        self.move(x, y)

    def open(self, focus=True):
        self.apply_flags()
        self.place()
        self.show()
        self.raise_()
        if focus:
            self.activateWindow()
            self.input.setFocus()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    # ------------------------------------------------------------ 보내기·받기
    def say(self, text, err=False):
        self.status.setText(text)
        if self.status.property("err") != err:
            self.status.setProperty("err", err)
            self.status.style().unpolish(self.status)
            self.status.style().polish(self.status)

    def set_busy(self, busy):
        self.busy = busy
        self.send_button.setVisible(not busy)
        self.stop_button.setVisible(busy)
        if busy:
            self.clock.start()
        else:
            self.clock.stop()

    def send(self, text):
        text = str(text or "").strip()
        if not text:
            return
        if self.busy:
            self.say("답을 받는 중입니다. 멈춘 뒤 보내세요.")
            return
        if not self.deck.connected:
            self.say("로컬 스튜디오가 꺼져 있습니다. 덱의 '앱 켜기'를 먼저 누르세요. (쓴 말은 칸에 남겨 둠)", True)
            self.input.setPlainText(text)
            return
        self.input.clear()
        if not self.chat:
            self.chat = {"id": uuid.uuid4().hex[:12], "title": ("덱 · " + re.sub(r"\s+", " ", text))[:40], "msgs": []}
        self.chat["msgs"].append({"role": "user", "content": text, "t": time.time()})
        answer = {"role": "assistant", "content": "", "t": time.time(), "pending": True}
        self.chat["msgs"].append(answer)
        history = []
        for m in self.chat["msgs"]:
            if m is answer or not m.get("content"):
                continue
            if history and history[-1]["role"] == m["role"] == "user":
                history[-1]["content"] += "\n\n" + m["content"]   # 앞 말이 답 없이 실패한 경우
            else:
                history.append({"role": m["role"], "content": m["content"]})
        self.turn += 1
        self.holder = {}
        self.started = time.monotonic()
        self.set_busy(True)
        self.say("보내는 중…")
        self.render(bottom=True)
        threading.Thread(target=self.work, args=(self.turn, history, dict(self.chat), self.holder),
                         name="LisDeckChat", daemon=True).start()

    def work(self, turn, history, chat, holder):
        emit = lambda kind, value=None: self.bridge.event.emit(turn, kind, value)   # noqa: E731
        backend = self.deck.backend
        try:
            model, name = backend.llm_pick()
            emit("model", name)
            try:   # 보낸 말은 먼저 저장(답을 받다 앱이 꺼져도 남게)
                backend.save_chat({**chat, "msgs": [m for m in chat["msgs"] if not m.get("pending")]})
            except Exception:
                logging.exception("Deck chat pre-save failed")
            if holder.get("stop"):   # 보내기 전에 멈췄으면 LLM 을 켜지 않는다
                emit("end")
                return
            for kind, value in backend.talk(history, model, holder):
                emit(kind, value)
            emit("end")
        except Exception as error:
            if holder.get("stop"):
                emit("end")
            else:
                logging.exception("Deck chat failed")
                emit("error", self.deck.explain(error))

    def stop(self):
        if not self.busy:
            return
        self.deck.backend.stop_talk(self.holder)   # 연결을 끊으면 앱도 생성을 멈춘다
        self.say("멈추는 중…")

    def answer(self):
        if self.chat and self.chat["msgs"] and self.chat["msgs"][-1]["role"] == "assistant":
            return self.chat["msgs"][-1]
        return None

    def on_event(self, turn, kind, value):
        if turn != self.turn:
            return
        answer = self.answer()
        if kind == "model":
            self.model_name = str(value)
            self.model.setText(self.model_name)
            self.model.show()
        elif kind == "state":
            if value.get("state") == "starting":
                self.say("모델을 그래픽카드에 올리는 중… (처음 한 번, 수십 초)")
            elif value.get("state") == "ready":
                self.say(f"대화가 길어 앞의 {value['dropped']}개는 빼고 보냈습니다" if value.get("dropped") else "답을 쓰는 중…")
        elif kind == "d" and answer is not None:
            answer["content"] += str(value)
            if not self.paint_timer.isActive():
                self.paint_timer.start()
        elif kind == "done" and answer is not None:
            answer["sec"], answer["tokens"] = value.get("sec"), value.get("tokens")
            if value.get("finish") == "length":
                answer["cut"] = True
        elif kind in ("end", "error"):
            self.finish(answer, value if kind == "error" else None)

    def finish(self, answer, error):
        stopped = bool(self.holder.get("stop"))
        self.set_busy(False)
        if answer is not None:
            answer.pop("pending", None)
            if stopped or (error and answer["content"].strip()):
                answer["stopped"] = True   # 잘린 답은 앱에서도 (멈춤)으로 보이게
            if not answer["content"].strip():
                self.chat["msgs"].remove(answer)
        self.render()
        if error:
            self.say(str(error), True)
        elif stopped:
            self.say("멈췄습니다")
        elif answer is not None and answer.get("cut"):
            self.say("답이 길이 한도에서 끊겼습니다. '이어서 써줘' 라고 보내면 이어 씁니다")
        else:
            self.say(f"{answer.get('sec'):.1f}초" if answer is not None and isinstance(answer.get("sec"), (int, float)) else "")
        if self.chat and any(m["role"] == "assistant" for m in self.chat["msgs"]) and not self.closing:
            chat = {**self.chat, "msgs": list(self.chat["msgs"])}
            try:
                self.deck.submit(lambda: self.deck.backend.save_chat(chat))
            except RuntimeError:   # 덱이 꺼지는 중(작업자가 이미 멈춤): shutdown() 이 저장한다
                logging.warning("Deck chat save skipped: deck is closing")

    def shutdown(self):
        """덱 종료: 받던 답을 멈추고 지금까지 받은 것을 저장한다."""
        self.closing = True
        if not self.busy:
            return
        self.deck.backend.stop_talk(self.holder)
        answer = self.answer()
        if answer is not None:
            answer.pop("pending", None)
            answer["stopped"] = True
        try:
            self.deck.backend.save_chat({**self.chat, "msgs": [m for m in self.chat["msgs"] if m.get("content")]})
        except Exception:
            logging.exception("Deck chat save on quit failed")

    def tick(self):
        answer = self.answer()
        if self.busy and answer is not None and not answer["content"] and "올리는 중" not in self.status.text():
            self.say(f"{round(time.monotonic() - self.started)}초…")

    def new_chat(self):
        if self.busy:
            self.say("답을 받는 중입니다. 멈춘 뒤 새 대화를 여세요.")
            return
        self.chat = None
        self.say("새 대화 · 지난 대화는 앱의 LLM 채팅 목록에 있습니다")
        self.render()
        self.input.setFocus()

    def open_in_app(self, *_):
        if not self.deck.connected:
            self.say("로컬 스튜디오가 꺼져 있습니다.", True)
            return
        if not self.chat or not any(m["role"] == "assistant" for m in self.chat["msgs"]):
            os.startfile(self.deck.backend.base() + "/?tab=chat")
            return
        os.startfile(self.deck.backend.base() + "/?tab=chat&chat=" + self.chat["id"])

    # ------------------------------------------------------------ 그리기
    def link(self, url: QUrl):
        target = url.toString()
        if target == "act:open":
            self.open_in_app()
        elif target.startswith("copy:"):
            blocks = self.blocks()
            index = int(target[5:]) if target[5:].isdigit() else -1
            if 0 <= index < len(blocks):
                QApplication.clipboard().setText(blocks[index])
                self.say("복사했습니다 · 앱의 프롬프트 칸에 붙여 넣으세요")

    def blocks(self):
        found = []
        for message in (self.chat or {}).get("msgs", []):
            if message["role"] == "assistant":
                found.extend(body.strip() for _, body in FENCE.findall(message["content"]))
        return found

    def format(self, text, counter):
        out, last = [], 0
        for match in FENCE.finditer(text):
            out.append(self.prose(text[last:match.start()]))
            counter[0] += 1
            lang = match.group(1).strip()
            label = "그림 프롬프트" if lang == "prompt" else (lang or "코드")
            out.append(f'<p class="note">{html.escape(label)} · <a href="copy:{counter[0] - 1}">복사</a></p>'
                       f"<pre>{html.escape(match.group(2).strip())}</pre>")
            last = match.end()
        out.append(self.prose(text[last:]))
        return "".join(out)

    @staticmethod
    def prose(text):
        if not text.strip():
            return ""
        parts = []
        for line in text.strip("\n").split("\n"):
            safe = html.escape(line, quote=False)
            safe = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe)
            safe = re.sub(r"`([^`]+)`", r"<code>\1</code>", safe)
            safe = ACTION.sub(lambda m: f'<span class="act">▶ 할 일: {m.group(1)}</span> · '
                                        f'<a href="act:open">앱에서 계획 만들기</a>', safe)
            parts.append(safe)
        return "<p>" + "<br>".join(parts) + "</p>"

    def render(self, bottom=False):
        if not self.chat or not self.chat["msgs"]:
            self.log.setHtml('<p class="note">로컬 LLM 과 대화합니다(이 PC 안에서만). 앱 상황(대기열)과 라이브러리 이름을 알고 답합니다.<br>'
                             '그림 생성·선별 같은 일은 덱이 직접 하지 않고, 앱의 LLM 채팅에서 계획 카드로 실행합니다.<br>'
                             '여기서 한 대화는 앱의 LLM 채팅 목록에 \'덱 · …\' 이름으로 남습니다.</p>')
            return
        bar = self.log.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 30
        counter = [0]
        rows = []
        for message in self.chat["msgs"]:
            if message["role"] == "user":
                rows.append(f'<p class="who">나</p><table width="100%" cellpadding="6"><tr><td class="u">'
                            f'{html.escape(message["content"]).replace(chr(10), "<br>")}</td></tr></table>')
            else:
                body = self.format(message["content"], counter) if message["content"] else '<p class="note">…</p>'
                tail = ' <span class="note">(멈춤)</span>' if message.get("stopped") else ""
                rows.append(f'<p class="who">LLM{tail}</p>{body}')
        self.log.setHtml("".join(rows))
        if at_end or bottom:
            bar.setValue(bar.maximum())
