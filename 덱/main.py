import copy
import http.client
import ctypes
import json
import logging
import os
import subprocess
import sys
import time

import requests
from concurrent.futures import ThreadPoolExecutor
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import (
    QAbstractNativeEventFilter, QEvent, QLockFile, QMimeData, QPoint, Qt, QTimer,
)
from PySide6.QtGui import QDrag, QFont, QIcon, QPainter, QPixmap
from shiboken6 import isValid
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QMenu,
    QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizeGrip, QSizePolicy, QSpinBox, QSystemTrayIcon,
    QToolButton, QVBoxLayout, QWidget,
)

from lis import APP_ROOT, DATA, ROOT, Lis, read, save
import windows
from chat import ChatPanel

APP_NAME = "로컬 스튜디오 덱"
# 기본 첫 페이지(6열 × 2줄). 손에 익을 자리라 순서를 함부로 바꾸지 않는다.
BASE = [
    ("앱 켜기", "power", "launch"), ("선별 갤러리", "gallery", "gallery"), ("대기열", "list", "queue"),
    ("이번 장 취소", "stop", "interrupt"), ("전체 취소", "trash", "clear"), ("끝나면 PC 끄기", "timer", "auto"),
    ("최근 이미지", "image", "recent"), ("출력 폴더", "folder", "output"), ("자동 선별", "star", "curate"),
    ("메모리 비우기", "memory", "free"), ("LLM 켜기", "chat", "llm"), ("앱 종료", "exit", "quit_app"),
]
SYSTEM = [
    ("볼륨", "volume", "volume"), ("음소거", "mute", "mute"), ("캡처", "camera", "capture"),
    ("마이크 ON/OFF", "mic", "mic"), ("재부팅", "refresh", "restart"), ("PC 종료", "power", "shutdown"),
]
EXTRA = [("팬 제어", "fan", "fan"), ("덱 설정", "settings", "settings"), ("앱 열기", "flow", "open_app")]
BUILTIN = {action: label for label, _, action in BASE + SYSTEM + EXTRA} | {"screen": "화면 끄기"}
CUSTOM = {
    "exe": "EXE 실행", "bat": "배치 파일 실행 (BAT/CMD)", "python": "Python 스크립트",
    "file": "파일 열기 / 실행", "folder": "폴더 열기", "web": "웹사이트 열기",
    "key": "단축키", "api": "로컬 스튜디오 API", "command": "등록 명령",
}
SETTINGS = DATA / "settings.json"
SLOT_MIME = "application/x-lisdeck-slot"
IMAGE_SUFFIXES = {".svg", ".png", ".ico", ".jpg", ".jpeg", ".webp", ".bmp"}


# 팔레트 · Comfy 에셋 스튜디오와 같은 톤 (먹색 배경 + 라벤더 포인트 + 핑크 강조)
INK = "#DCDCE6"        # 기본 아이콘
LAVENDER = "#A99BFF"   # 메인 포인트
PINK = "#F0A3F2"       # 실행 강조
MINT = "#8EDDB8"
CORAL = "#F07A7A"
BUTTER = "#EDD48A"
SKY = "#9EC2F2"
MUTED = "#8A8A98"
ICON_SOURCE = "#A6C9F2"
# 동작별 아이콘 색과 역할. 역할은 타일 배경 강조(primary)와 hover 테두리(danger)에 쓰입니다.
TONES = {
    "launch": (MINT, ""), "open_app": (MINT, ""), "gallery": (PINK, "primary"), "interrupt": (CORAL, "danger"),
    "clear": (CORAL, "danger"), "quit_app": (CORAL, "danger"), "shutdown": (CORAL, "danger"),
    "restart": (BUTTER, "danger"), "auto": (BUTTER, ""), "recent": (LAVENDER, ""), "curate": (BUTTER, ""),
    "capture": (LAVENDER, ""), "free": (SKY, ""), "llm": (SKY, ""), "fan": (SKY, ""),
    "mic": (MINT, ""), "settings": (MUTED, ""),
}


def icon(name, color=None):
    path = ROOT / "icons" / (name + ".svg")
    if not path.is_file():
        return QIcon(str(Path(name)))
    if color:
        try:
            cache = DATA / "icon-cache"
            cache.mkdir(exist_ok=True)
            tinted = cache / f"{name}-{color.lstrip('#').lower()}.svg"
            if not tinted.is_file():
                tinted.write_text(path.read_text(encoding="utf-8").replace(ICON_SOURCE, color), encoding="utf-8")
            return QIcon(str(tinted))
        except OSError:
            logging.exception("Icon tint failed: %s", name)
    return QIcon(str(path))


def app_icon():
    path = ROOT / "icons" / "app.svg"
    return QIcon(str(path)) if path.is_file() else icon("flow")


def refresh_style(widget):
    widget.style().unpolish(widget)
    widget.style().polish(widget)


def styled_menu(parent):
    menu = QMenu(parent)
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint | Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    return menu


class NativeKeys(QAbstractNativeEventFilter):
    def __init__(self, deck):
        super().__init__()
        self.deck = deck

    def nativeEventFilter(self, event_type, message):
        if bytes(event_type).startswith(b"windows"):
            from ctypes.wintypes import MSG
            msg = MSG.from_address(int(message))
            if msg.message == 0x0312 and msg.wParam == 121:
                self.deck.toggle()
                return True, 0
        return False, 0


class Tile(QToolButton):
    def __init__(self, deck, index, data):
        super().__init__()
        self.deck, self.index, self.data = deck, index, data
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        tone, role = TONES.get(data["action"], (INK, "")) if data else (MUTED, "")
        self.setIcon(icon(data.get("icon", "plus") if data else "plus", tone))
        self.setText(data["label"] if data else "버튼 추가")
        self.update_launch_label(deck.backend.connected)
        self.setProperty("empty", not bool(data))
        self.setProperty("role", role)
        self.setProperty("editing", deck.edit_mode and bool(data))
        self.setCursor(Qt.CursorShape.OpenHandCursor if deck.edit_mode and data else Qt.CursorShape.PointingHandCursor)
        if data and data.get("color"):
            self.setStyleSheet("Tile { background:" + data["color"] + "; }")
        self.clicked.connect(lambda: deck.action(data) if data else deck.edit(index))
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAcceptDrops(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: deck.tile_menu(index, self.mapToGlobal(pos)))
        self.badge = QLabel(self, objectName="tileBadge")
        self.badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.badge.hide()
        self.base_label = self.text()

    def set_state(self, badge="", tone="", live=False, label=None):
        """실행 상태 배지와 강조 테두리. live=True면 숨쉬는 테두리로 실행 중임을 보여 줍니다."""
        if self.property("live") != live or self.property("badged") != bool(badge):
            self.setProperty("live", live)
            self.setProperty("badged", bool(badge))
            refresh_style(self)
        if badge:
            if self.badge.text() != badge or self.badge.property("tone") != tone:
                self.badge.setText(badge)
                self.badge.setProperty("tone", tone)
                refresh_style(self.badge)
                self.badge.adjustSize()
                self.place_badge()
            self.badge.show()
        else:
            self.badge.hide()
        if label is not None and self.text() != label:
            self.setText(label)

    def place_badge(self):
        self.badge.move((self.width() - self.badge.width()) // 2, 5)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.place_badge()

    def update_launch_label(self, connected):
        # 기본 이름일 때만 상태에 따라 바꾼다(사용자가 바꾼 이름은 그대로)
        if self.data and self.data["action"] == "launch" and self.data["label"] in {"앱 켜기", "앱 열기"}:
            label = "앱 열기" if connected else "앱 켜기"
            if self.text() != label:
                self.setText(label)

    def mousePressEvent(self, event):
        self.origin = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        # 버튼 자리는 편집 모드에서만 끌어서 바꾼다(실수로 끌어 '전체 취소'·'앱 종료' 자리가 바뀌지 않게).
        threshold = QApplication.startDragDistance()
        if self.deck.edit_mode and self.data and event.buttons() & Qt.MouseButton.LeftButton and hasattr(self, "origin"):
            if (event.position().toPoint() - self.origin).manhattanLength() >= threshold:
                drag = QDrag(self)
                mime = QMimeData()
                mime.setData(SLOT_MIME, str(self.index).encode())
                drag.setMimeData(mime)
                preview = QPixmap(self.size() * self.devicePixelRatioF())
                preview.setDevicePixelRatio(self.devicePixelRatioF())
                preview.fill(Qt.GlobalColor.transparent)
                painter = QPainter(preview)
                painter.setOpacity(0.85)
                painter.drawPixmap(0, 0, self.grab())
                painter.end()
                drag.setPixmap(preview)
                drag.setHotSpot(self.origin)
                self.setDown(False)
                self.setProperty("dragging", True)
                refresh_style(self)
                drag.exec(Qt.DropAction.MoveAction)
                if not isValid(self):
                    return
                self.setProperty("dragging", False)
                refresh_style(self)
                return
        super().mouseMoveEvent(event)

    @staticmethod
    def image_path(mime):
        if mime.hasUrls():
            for url in mime.urls():
                path = Path(url.toLocalFile())
                if url.isLocalFile() and path.suffix.lower() in IMAGE_SUFFIXES and path.is_file():
                    return path
        return None

    def set_drop_target(self, active):
        if self.property("dropTarget") != active:
            self.setProperty("dropTarget", active)
            refresh_style(self)

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if mime.hasFormat(SLOT_MIME) and int(bytes(mime.data(SLOT_MIME))) != self.index:
            self.set_drop_target(True)
            event.acceptProposedAction()
        elif self.data and self.image_path(mime):
            self.set_drop_target(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.set_drop_target(False)

    def dropEvent(self, event):
        self.set_drop_target(False)
        mime = event.mimeData()
        if mime.hasFormat(SLOT_MIME):
            source = int(bytes(mime.data(SLOT_MIME)))
            slots = self.deck.slots()
            slots[source], slots[self.index] = slots[self.index], slots[source]
        else:
            path = self.image_path(mime)
            if not path or not self.data:
                return
            self.deck.slots()[self.index]["icon"] = str(path)
        event.acceptProposedAction()
        QTimer.singleShot(0, self.deck.changed)


class Deck(QWidget):
    def __init__(self, cfg):
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(app_icon())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.page = 0
        self.edit_mode = self.folded = self.through = self.auto = False
        self.hotkey_ok = False
        self.drag_offset = None
        self.ending = False
        self.deadline = None
        self.idle_since = None
        self.auto_phase = ""
        self.curate_started = None
        self.mic_muted = None
        self.live = {}
        self.info = {}
        self.llm = {}
        self.curate = {}
        self.connected = False
        self.launching = 0
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="LisDeck")
        self.poller = ThreadPoolExecutor(max_workers=1, thread_name_prefix="LisDeckPoll")   # 느린 동작이 상태 갱신을 막지 않게
        self.auto_gen = 0
        self.backend = Lis(cfg)
        self.jobs = []
        self.poll = None
        self.resize(cfg["width"], cfg["height"])
        if "x" in cfg:
            self.move(cfg["x"], cfg["y"])
        if not any(screen.availableGeometry().intersects(self.frameGeometry())
                   for screen in QApplication.screens()):
            self.move(QApplication.primaryScreen().availableGeometry().topLeft() + QPoint(30, 30))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.frame = QFrame(objectName="deck")
        outer.addWidget(self.frame)
        root = QVBoxLayout(self.frame)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(8)
        self.header = QWidget()
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(6)
        self.header.setToolTip("이 영역을 끌어 오버레이 이동")
        self.header.installEventFilter(self)
        self.brand = QLabel("로컬 스튜디오", objectName="brand")
        self.status = QLabel("●  연결 확인 중", objectName="statusPill")
        self.status.setProperty("state", "wait")
        self.edit_badge = QLabel("편집 중", objectName="editBadge")
        self.edit_badge.hide()
        self.temperatures = QLabel("GPU N/A", objectName="chip")
        header.addWidget(self.brand)
        header.addWidget(self.status)
        header.addWidget(self.edit_badge)
        header.addSpacing(6)
        self.ask_box = QLineEdit(objectName="askBox")
        self.ask_box.setPlaceholderText("LLM 에게 묻기… Enter")
        self.ask_box.setToolTip("로컬 LLM 에게 묻습니다. 답은 덱 아래 작은 창에 나옵니다(앱의 LLM 채팅 목록에도 남음).")
        self.ask_box.setMaximumWidth(300)
        self.ask_box.returnPressed.connect(self.ask)
        header.addWidget(self.ask_box, 1)
        header.addStretch(0)
        header.addWidget(self.temperatures)
        header.addSpacing(4)
        self.pin_button = self.small("◇", "항상 위에 표시", self.pin)
        header.addWidget(self.pin_button)
        for label, tip, fn in [
            ("⌄", "접기 / 펼치기", self.fold),
            ("–", "최소화", self.showMinimized), ("✕", "트레이로 숨기기", self.hide),
        ]:
            button = self.small(label, tip, fn)
            button.setProperty("kind", "close" if fn == self.hide else "")
            header.addWidget(button)
        root.addWidget(self.header)
        self.grid_box = QWidget()
        self.grid = QGridLayout(self.grid_box)
        self.grid.setContentsMargins(0, 0, 0, 0)
        root.addWidget(self.grid_box, 1)
        self.footer = QWidget()
        foot = QVBoxLayout(self.footer)
        foot.setContentsMargins(0, 2, 0, 0)
        foot.setSpacing(6)
        line = QHBoxLayout()
        line.setSpacing(7)
        self.pulse = QLabel("●", objectName="pulse")
        self.pulse.setProperty("busy", False)
        self.activity = QLabel(objectName="activity")
        self.count = QLabel(objectName="count")
        line.addWidget(self.pulse)
        line.addWidget(self.activity, 1)
        line.addWidget(self.count)
        foot.addLayout(line)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        foot.addWidget(self.progress)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.metrics = {}
        for name in ("생성 속도", "남은 시간", "시스템 RAM", "VRAM", "GPU 사용률"):
            card = QFrame(objectName="metricCard")
            content = QVBoxLayout(card)
            content.setContentsMargins(10, 5, 10, 6)
            content.setSpacing(0)
            content.addWidget(QLabel(name, objectName="metricLabel"))
            value = QLabel("N/A", objectName="metricValue")
            if name == "생성 속도":
                speed_row = QHBoxLayout()
                speed_row.setSpacing(4)
                speed_row.addWidget(value)
                speed_row.addStretch()
                self.iteration_rate = QLabel("", objectName="metricRate")
                self.iteration_rate.setToolTip("1분에 끝나는 장수(최근 평균)")
                speed_row.addWidget(self.iteration_rate)
                content.addLayout(speed_row)
            else:
                content.addWidget(value)
            self.metrics[name] = value
            row.addWidget(card, 1)
        foot.addLayout(row)
        nav = QHBoxLayout()
        nav.setSpacing(2)
        nav.addStretch()
        nav.addWidget(self.page_arrow("‹", "이전 페이지", -1))
        self.dots = QHBoxLayout()
        self.dots.setSpacing(0)
        nav.addLayout(self.dots)
        nav.addWidget(self.page_arrow("›", "다음 페이지", 1))
        nav.addStretch()
        self.grip = QSizeGrip(self.footer)
        nav.addWidget(self.grip)
        foot.addLayout(nav)
        root.addWidget(self.footer)
        self.chat = ChatPanel(self)
        self.header_widgets = (self.brand, self.status, self.edit_badge, self.temperatures)
        for label in self.header_widgets:
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip(APP_NAME)
        self.tray_menu = self.menu()
        self.tray.setContextMenu(self.tray_menu)
        self.tray.activated.connect(lambda reason: self.toggle() if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()
        self.hotkey_window = QWidget()
        self.hotkey_window.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.hotkey_handle = int(self.hotkey_window.winId())
        self.native = NativeKeys(self)
        QApplication.instance().installNativeEventFilter(self.native)
        self.register_hotkey()
        self.apply_flags()
        self.render()
        self.timer = QTimer(self, interval=250)
        self.timer.timeout.connect(self.tick)
        self.timer.start()

    def small(self, label, tip, fn):
        button = QToolButton(objectName="small")
        button.setText(label)
        button.setToolTip(tip)
        button.clicked.connect(fn)
        return button

    def page_arrow(self, label, tooltip, direction):
        button = self.small(label, tooltip, lambda: self.switch(direction))
        button.setObjectName("pageArrow")
        button.setAccessibleName(tooltip)
        return button

    def apply_flags(self):
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        if self.cfg["top"]:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        if self.through:
            flags |= Qt.WindowType.WindowTransparentForInput
        point = self.pos()
        self.setWindowFlags(flags)
        self.move(point)
        self.setWindowOpacity(self.cfg["opacity"] / 100)
        self.pin_button.setText("◆" if self.cfg["top"] else "◇")
        self.pin_button.setToolTip("항상 위에 표시 · " + ("켜짐" if self.cfg["top"] else "꺼짐"))
        self.show()
        if self.cfg["top"]:
            self.raise_()
        if hasattr(self, "chat") and self.chat.isVisible():
            self.chat.apply_flags()

    def register_hotkey(self):
        if self.hotkey_ok:
            windows.user32.UnregisterHotKey(self.hotkey_handle, 121)
        mods, key = windows.keys(self.cfg["hotkey"])
        self.hotkey_ok = bool(windows.user32.RegisterHotKey(self.hotkey_handle, 121, 0x4000 | sum(m for m, _ in mods), key))
        if not self.hotkey_ok:
            logging.warning("Could not register %s", self.cfg["hotkey"])
            self.tray.showMessage(APP_NAME, "전역 단축키 충돌 · 덱 설정에서 다른 키를 지정하세요.")

    def slots(self):
        return self.cfg["pages"][self.page]["slots"]

    def render(self):
        scale = self.cfg["scale"] / 100
        qss = (STYLE.replace("@FONT@", str(round(12 * scale))).replace("@VALUE@", str(round(15 * scale)))
               .replace("@SMALL@", str(round(10.5 * scale))))
        self.setStyleSheet(qss)
        if hasattr(self, "chat"):
            self.chat.apply_style(qss, scale)
        self.frame.setProperty("editing", self.edit_mode)
        refresh_style(self.frame)
        self.edit_badge.setVisible(self.edit_mode)
        self.grid.setSpacing(self.cfg["spacing"])
        for layout in (self.grid, self.dots):
            while layout.count():
                item = layout.takeAt(0)
                item.widget().deleteLater()
        cols, rows = self.cfg["columns"], self.cfg["rows"]
        page = self.cfg["pages"][self.page]
        system_page = page.get("preset") == "system"
        if system_page:
            cols = min(3, cols)
        slots = self.slots()
        while len(slots) > cols * rows and slots[-1] is None:
            slots.pop()
        capacity = max(cols * rows, len(slots))
        if len(slots) < capacity:
            slots.extend([None] * (capacity - len(slots)))
        from PySide6.QtCore import QSize
        if any(data and data["action"] == "mic" for data in slots):
            self.refresh_mic()
        for i, data in enumerate(slots):
            tile = Tile(self, i, data)
            self.show_mic(tile)
            tile.setIconSize(QSize(round(24 * scale), round(24 * scale)))
            self.grid.addWidget(tile, i // cols, i % cols)
        self.apply_live()
        for i, entry in enumerate(self.cfg["pages"]):
            dot = self.small("", entry["name"], lambda index=i: self.go(index))
            dot.setObjectName("dot")
            dot.setProperty("active", i == self.page)
            dot.setFixedSize(30 if i == self.page else 18, 22)
            dot.setCursor(Qt.CursorShape.PointingHandCursor)
            dot.setAccessibleName(entry["name"])
            self.dots.addWidget(dot)
        self.grip.setVisible(not self.cfg["locked"])

    def tiles(self):
        return self.grid_box.findChildren(Tile, options=Qt.FindChildOption.FindDirectChildrenOnly)

    def apply_live(self):
        """실행 중인 기능의 버튼에 배지와 숨쉬는 테두리를 붙입니다."""
        live = self.live
        for tile in self.tiles():
            if not tile.data:
                continue
            kind = tile.data["action"]
            llm_label = None
            if kind == "llm" and tile.data["label"] in {"LLM 켜기", "LLM 끄기"}:
                llm_label = "LLM 끄기" if live.get("llm") else "LLM 켜기"
            if kind == "launch" and live.get("connected"):
                tile.set_state("실행 중", "mint", False)
            elif kind == "queue" and live.get("pending"):
                tile.set_state(f"대기 {live['pending']:,}", "lavender", bool(live.get("generating")))
            elif kind == "interrupt" and live.get("generating"):
                tile.set_state("생성 중", "pink", False)
            elif kind == "auto" and live.get("auto"):
                tile.set_state(live["auto"], "butter", True)
            elif kind == "curate" and live.get("curating"):
                tile.set_state("선별 중", "butter", True)
            elif kind == "llm" and live.get("llm"):
                tile.set_state(live["llm"], "mint" if live["llm"] == "켜짐" else "butter", False, llm_label)
            elif kind == "mic" and self.mic_muted:
                tile.set_state("음소거", "coral", False)
            else:
                tile.set_state(label=llm_label)

    def save_settings(self):
        if not self.folded:
            self.cfg.update(width=self.width(), height=self.height())
        self.cfg.update(x=self.x(), y=self.y())
        save(SETTINGS, self.cfg)

    def changed(self):
        self.render()
        self.save_settings()

    def go(self, page):
        self.page = page
        self.render()

    def switch(self, delta):
        self.go((self.page + delta) % len(self.cfg["pages"]))

    def pin(self):
        self.cfg["top"] = not self.cfg["top"]
        self.apply_flags()
        self.save_settings()

    def fold(self):
        if not self.folded:
            self.save_settings()
        self.folded = not self.folded
        self.grid_box.setVisible(not self.folded)
        self.footer.setVisible(not self.folded)
        self.resize(self.cfg["width"], 44 if self.folded else self.cfg["height"])
        if self.chat.isVisible():
            QTimer.singleShot(0, self.chat.place)

    def toggle(self):
        if self.through:
            self.through = False
            self.apply_flags()
        elif self.isVisible() and not self.isMinimized():
            self.save_settings()
            self.hide()
            self.chat.hide()
        else:
            self.showNormal()
            self.raise_()

    def click_through(self):
        if not self.hotkey_ok:
            self.error("전역 단축키를 등록한 뒤 클릭 통과를 사용할 수 있습니다.")
            return
        self.through = not self.through
        self.apply_flags()

    def contextMenuEvent(self, event):
        self.menu().exec(event.globalPos())

    def menu(self):
        menu = styled_menu(self)
        menu.addAction("표시 / 숨기기", self.toggle)
        menu.addAction("로컬 스튜디오 열기", lambda: self.safe(self.open_app))
        menu.addAction("LLM 대화 창", self.toggle_chat)
        menu.addSeparator()
        menu.addAction("위치 잠금 전환", self.lock)
        menu.addAction("클릭 통과 전환", self.click_through)
        menu.addAction("편집 모드 전환", self.editing)
        menu.addSeparator()
        menu.addAction("페이지 추가", self.add_page)
        menu.addAction("현재 페이지 삭제", self.delete_page)
        menu.addAction("기본 버튼 배치로 되돌리기", self.reset_pages)
        menu.addSeparator()
        menu.addAction("끝나면 PC 끄기", self.auto_toggle)
        menu.addAction("덱 설정", self.settings)
        menu.addSeparator()
        menu.addAction("덱 종료", self.quit)
        return menu

    def ask(self):
        text = self.ask_box.text().strip()
        self.chat.open(focus=not text)
        if text:
            if self.chat.busy:
                draft = self.chat.input.toPlainText().rstrip()
                self.chat.input.setPlainText(f"{draft}\n{text}" if draft else text)
                self.chat.say("답을 받는 중입니다. 끝나면 아래 칸에서 보내세요.")
            else:
                self.chat.send(text)
            self.ask_box.clear()

    def toggle_chat(self):
        if self.chat.isVisible():
            self.chat.hide()
        else:
            self.chat.open()

    def safe(self, fn):
        try:
            fn()
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            self.error(error)

    def reset_pages(self):
        if self.confirm("모든 페이지를 처음 버튼 배치로 되돌릴까요?\n직접 추가한 버튼과 페이지는 사라집니다."):
            self.cfg["pages"] = default_pages()
            self.page = 0
            self.changed()

    def lock(self):
        self.cfg["locked"] = not self.cfg["locked"]
        self.changed()

    def editing(self):
        self.edit_mode = not self.edit_mode
        self.render()
        self.tray.showMessage(APP_NAME, "버튼 드래그 편집 " + ("켜짐" if self.edit_mode else "꺼짐"))

    def add_page(self):
        dialog = self.input_dialog("페이지 추가", "페이지 이름")
        if self.exec_dialog(dialog) and dialog.textValue().strip():
            self.cfg["pages"].append(dict(name=dialog.textValue().strip(), slots=[]))
            self.page = len(self.cfg["pages"]) - 1
            self.changed()

    def delete_page(self):
        if len(self.cfg["pages"]) > 1 and self.confirm("현재 페이지의 버튼을 모두 삭제할까요?"):
            self.cfg["pages"].pop(self.page)
            self.page = min(self.page, len(self.cfg["pages"]) - 1)
            self.changed()

    def tile_menu(self, index, point):
        menu = styled_menu(self)
        data = self.slots()[index]
        if not data:
            menu.addAction("버튼 추가", lambda: self.edit(index))
        else:
            for label in ("버튼 편집", "버튼 이름 변경", "아이콘 변경", "버튼 색상 변경", "실행 기능 변경"):
                menu.addAction(label, lambda title=label: self.edit(index, title))
            menu.addSeparator()
            menu.addAction("버튼 복제", lambda: self.duplicate(index))
            menu.addAction("버튼 삭제", lambda: self.delete_tile(index))
        menu.exec(point)

    def duplicate(self, index):
        slots = self.slots()
        if None not in slots:
            self.error("복제하려면 빈 슬롯이 필요합니다.")
            return
        slots[slots.index(None)] = copy.deepcopy(slots[index])
        self.changed()

    def delete_tile(self, index):
        self.slots()[index] = None
        self.changed()

    def edit(self, index, title="버튼 편집"):
        data = self.slots()[index] or {}
        dialog = QDialog(self, windowTitle=title)
        form = QFormLayout(dialog)
        label = QLineEdit(data.get("label", ""))
        color = QLineEdit(data.get("color", ""), placeholderText="#283140")
        image = QComboBox()
        image.setEditable(True)
        image.addItems(sorted(path.stem for path in (ROOT / "icons").glob("*.svg")))
        image.setCurrentText(data.get("icon", "plus"))
        choose = QPushButton("아이콘 찾아보기…")
        choose.clicked.connect(lambda: self.pick_icon(image))
        action = QComboBox()
        for key, value in (BUILTIN | CUSTOM).items():
            action.addItem(value, key)
        action.setCurrentIndex(action.findData(data.get("action", "exe")))
        target = QLineEdit(data.get("target", ""))
        browse = QPushButton("대상 찾아보기…", objectName="targetBrowse")
        path_actions = {"exe", "bat", "python", "file", "folder"}
        browse.setEnabled(action.currentData() in path_actions)
        action.currentIndexChanged.connect(lambda: browse.setEnabled(action.currentData() in path_actions))
        browse.clicked.connect(lambda: self.pick_button_target(action.currentData(), target))
        target_row = QHBoxLayout()
        target_row.addWidget(target, 1)
        target_row.addWidget(browse)
        icon_row = QHBoxLayout()
        icon_row.addWidget(image, 1)
        icon_row.addWidget(choose)
        form.addRow("이름", label)
        form.addRow("기능", action)
        form.addRow("경로 / 값", target_row)
        form.addRow("아이콘", icon_row)
        form.addRow("색상", color)
        form.addRow(QLabel("API 예시 · /api/status (읽기만)\n보내기 · /api/free {}  (누를 때 한 번 더 묻습니다)\n등록 명령은 덱 설정의 명령 이름을 입력합니다."))
        if self.accept(dialog, form):
            from PySide6.QtGui import QColor
            if color.text() and not QColor(color.text()).isValid():
                self.error("색상 값을 확인하세요.")
                return
            self.slots()[index] = dict(label=label.text() or action.currentText(), icon=image.currentText(),
                                       color=color.text(), action=action.currentData(), target=target.text())
            self.changed()

    def pick_button_target(self, action, target):
        patterns = {
            "exe": "Windows 실행 파일 (*.exe);;모든 파일 (*)",
            "bat": "Windows 배치 파일 (*.bat *.cmd);;모든 파일 (*)",
            "python": "Python 스크립트 (*.py *.pyw);;모든 파일 (*)",
            "file": "모든 파일 (*)",
            "folder": "",
        }
        selected = self.pick_path("실행 대상 선택", target.text(), patterns[action], directory=action == "folder")
        if selected:
            target.setText(selected)

    def pick_icon(self, combo):
        path = self.pick_path("아이콘 선택", pattern="이미지 (*.svg *.png *.ico)")
        if path:
            combo.setCurrentText(path)

    def accept(self, dialog, layout):
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        return bool(self.exec_dialog(dialog))

    def exec_dialog(self, dialog):
        owner = QApplication.activeModalWidget() or self
        if dialog.parentWidget() is not owner:
            dialog.setParent(owner, dialog.windowFlags())
        dialog.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.cfg["top"])
        dialog.setWindowOpacity(1)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)

        def activate():
            if dialog.isVisible():
                windows.place_dialog(int(dialog.winId()), self.cfg["top"])
                dialog.raise_()
                dialog.activateWindow()

        QTimer.singleShot(0, activate)
        return dialog.exec()

    def pick_path(self, title, initial="", pattern="", directory=False):
        dialog = QFileDialog(self)
        dialog.setOption(QFileDialog.Option.DontUseNativeDialog)
        dialog.setWindowTitle(title)
        dialog.setFileMode(QFileDialog.FileMode.Directory if directory else QFileDialog.FileMode.ExistingFile)
        if pattern:
            dialog.setNameFilter(pattern)
        if directory:
            dialog.setOption(QFileDialog.Option.ShowDirsOnly)
        if initial:
            path = Path(initial).expanduser()
            if path.is_dir():
                dialog.setDirectory(str(path))
            elif path.parent.is_dir():
                dialog.setDirectory(str(path.parent))
                if not directory:
                    dialog.selectFile(path.name)
        return dialog.selectedFiles()[0] if self.exec_dialog(dialog) else ""

    def input_dialog(self, title, label):
        dialog = QInputDialog(self, windowTitle=title)
        dialog.setLabelText(label)
        return dialog

    def confirm(self, message):
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        box = QMessageBox(QMessageBox.Icon.Question, APP_NAME, message, buttons, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return self.exec_dialog(box) == QMessageBox.StandardButton.Yes

    def error(self, message):
        box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME, str(message),
                          QMessageBox.StandardButton.Ok, self)
        self.exec_dialog(box)

    def settings(self):
        dialog = QDialog(self, windowTitle="덱 설정")
        outer = QVBoxLayout(dialog)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        contents = QWidget()
        layout = QFormLayout(contents)
        scroll.setWidget(contents)
        outer.addWidget(scroll)
        dialog.resize(640, min(760, self.screen().availableGeometry().height() - 80))
        fields = {}
        labels = {
            "server": "로컬 스튜디오 주소", "app_root": "로컬 스튜디오 폴더",
            "countdown": "PC 끄기 전 대기 (초)", "auto_curate": "PC 끄기 전에 자동 선별",
            "curate_count": "자동 선별 · 씬마다 ★ 장수", "notify": "대기열 끝 알림",
            "threshold": "GPU 온도 경고 (0 = 끔)",
            "width": "창 너비", "height": "창 높이", "columns": "버튼 열", "rows": "버튼 행",
            "spacing": "버튼 간격", "scale": "UI 배율 (%)", "opacity": "불투명도 (%)",
            "top": "항상 위에 표시", "locked": "위치 잠금", "interval": "센서 갱신 (초)",
            "hotkey": "덱 보이기·숨기기 단축키", "startup": "Windows 로그인 때 덱 켜기",
            "cpu_temp": "CPU 온도 읽기 (켤 때 관리자 권한 요청)", "cpu_url": "CPU 센서 서버 주소 (선택)",
            "fan": "FanControl.exe (선택)", "mic_device": "마이크 장치 이름",
            "commands": "등록 명령 (이름: 실행 파일 JSON)",
        }
        for key, title in labels.items():
            value = self.cfg[key]
            if isinstance(value, bool):
                widget = QCheckBox()
                widget.setChecked(value)
            elif isinstance(value, int):
                widget = QSpinBox()
                limits = {"width": (480, 3000), "height": (300, 1800), "columns": (1, 12), "rows": (1, 8),
                          "spacing": (0, 30), "scale": (60, 180), "opacity": (20, 100), "interval": (1, 120),
                          "threshold": (0, 105), "countdown": (15, 600), "curate_count": (1, 50)}
                widget.setRange(*limits[key])
                widget.setValue(value)
            else:
                widget = QLineEdit(json.dumps(value, ensure_ascii=False) if key == "commands" else value)
            if key == "app_root":
                widget.setPlaceholderText(str(APP_ROOT))
            fields[key] = widget
            if key in {"app_root", "fan"}:
                row = QHBoxLayout()
                row.addWidget(widget)
                pick = QPushButton("찾기")
                pick.clicked.connect(lambda _, k=key, w=widget: self.pick_setting(k, w))
                row.addWidget(pick)
                layout.addRow(title, row)
            else:
                layout.addRow(title, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        outer.addWidget(buttons)
        if not self.exec_dialog(dialog):
            return
        values = {key: (widget.isChecked() if isinstance(widget, QCheckBox) else
                        widget.value() if isinstance(widget, QSpinBox) else widget.text().strip())
                  for key, widget in fields.items()}
        try:
            mods, _ = windows.keys(values["hotkey"])
            if not mods:
                raise ValueError("단축키에는 Ctrl·Alt·Shift·Win 중 하나 이상을 함께 쓰세요. 예: Ctrl+Alt+L")
            endpoint = urlsplit(values["server"])
            try:
                endpoint.port
            except ValueError:
                raise ValueError("주소의 포트 번호가 틀렸습니다. 예: http://127.0.0.1:7865") from None
            if endpoint.scheme not in {"http", "https"} or endpoint.hostname not in {"localhost", "127.0.0.1"}:
                raise ValueError("로컬 스튜디오 주소는 이 PC 주소여야 합니다. 예: http://127.0.0.1:7865")
            if values["app_root"]:
                if not Path(values["app_root"]).is_absolute():
                    raise ValueError("로컬 스튜디오 폴더는 전체 경로로 적으세요. 예: C:\\…\\LocalImageStudio")
                if not (Path(values["app_root"]) / "실행.bat").is_file():
                    raise ValueError("그 폴더에 실행.bat 이 없습니다. 로컬 스튜디오 폴더를 고르세요.")
            try:
                commands = json.loads(values["commands"] or "{}")
            except ValueError:
                raise ValueError('등록 명령 JSON 형식이 틀렸습니다. 예: {"메모장": "C:\\Windows\\notepad.exe"}') from None
            if not isinstance(commands, dict) or not all(isinstance(v, str) for v in commands.values()):
                raise ValueError("등록 명령은 이름과 실행 파일 경로로 이루어진 JSON 객체여야 합니다.")
            values["commands"] = commands
            if values["startup"] != self.cfg["startup"]:
                windows.startup(values["startup"])
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.error(error)
            return
        hotkey_changed = self.cfg["hotkey"] != values["hotkey"]
        cpu_changed = values["cpu_temp"] and not self.cfg["cpu_temp"]
        self.cfg.update(values)
        if hotkey_changed:
            self.register_hotkey()
            if not self.hotkey_ok:
                self.through = False
        size = self.cfg["width"], self.cfg["height"]
        self.apply_flags()
        if not self.folded:
            self.resize(*size)
        self.changed()
        if not self.hotkey_ok:
            self.error("전역 단축키 등록에 실패했습니다. 다른 조합을 선택하세요.")
        if cpu_changed:
            self.tray.showMessage(APP_NAME, "CPU 온도는 덱을 다시 켤 때부터 읽습니다(관리자 권한 요청).")

    def pick_setting(self, key, widget):
        if key == "app_root":
            path = self.pick_path("로컬 스튜디오 폴더", widget.text() or str(APP_ROOT), directory=True)
        else:
            path = self.pick_path("파일 선택", widget.text())
        if path:
            widget.setText(path)

    def action(self, data):
        kind, target = data["action"], data.get("target", "")
        try:
            handlers = {
                "launch": self.launch, "open_app": self.open_app, "gallery": self.gallery,
                "queue": self.show_queue, "interrupt": self.interrupt, "clear": self.clear_queue,
                "auto": self.auto_toggle, "recent": self.recent, "output": self.open_output,
                "curate": self.curate_dialog, "free": self.release, "llm": self.toggle_llm,
                "quit_app": self.quit_app, "settings": self.settings,
                "fan": self.fan, "volume": self.volume, "mic": self.toggle_mic,
            }
            if kind in handlers:
                handlers[kind]()
            elif kind in BUILTIN:
                if kind not in {"restart", "shutdown"} or self.confirm_power(BUILTIN[kind]):
                    windows.system(kind)
            elif kind in {"exe", "bat", "python"}:
                windows.launch(target, kind)
            elif kind in {"file", "folder"}:
                windows.launch(target)
            elif kind == "web":
                if urlsplit(target).scheme not in {"http", "https"}:
                    raise ValueError("HTTP(S) 주소를 입력하세요.")
                os.startfile(target)
            elif kind == "key":
                self.hide()
                QTimer.singleShot(160, lambda: self.press(target))
            elif kind == "api":
                path, _, payload = target.strip().partition(" ")
                if not path.startswith("/api/"):
                    raise ValueError("로컬 스튜디오 API 경로는 /api/ 로 시작해야 합니다.")
                if payload.strip():
                    body = json.loads(payload)
                    if self.confirm(f"로컬 스튜디오에 POST {path} 요청을 보낼까요?"):
                        self.submit(lambda: self.backend.post(path, body), self.show_result)
                else:
                    self.submit(lambda: self.backend.get(path), self.show_result)
            elif kind == "command":
                windows.launch(self.cfg["commands"][target])
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            logging.exception("Action failed: %s", kind)
            self.error(error)

    def press(self, target):
        try:
            windows.press(target)
        except ValueError as error:
            self.error(error)

    def submit(self, fn, callback=None):
        self.jobs.append((self.executor.submit(fn), callback))

    def need_path(self, key, label):
        value = str(self.cfg.get(key) or "").strip()
        if not value:
            raise ValueError(f"설정에서 {label} 경로를 먼저 지정하세요.")
        return value

    # ------------------------------------------------------------ 로컬 스튜디오 동작
    def toast(self, text):
        self.tray.showMessage(APP_NAME, str(text))

    def confirm_power(self, label):
        reasons = self.backend.busy_reasons() if self.connected else []
        if not reasons:
            return self.confirm(label + "할까요?")
        lost = "·".join(reasons)
        return (self.confirm(f"로컬 스튜디오에서 {lost} 이(가) 돌고 있습니다.\n지금 {label}하면 남은 작업이 사라집니다. 그래도 {label}할까요?")
                and self.confirm(f"정말 {label}할까요? ({lost} 사라짐)"))

    def need_connected(self):
        if not self.connected:
            raise ValueError("로컬 스튜디오가 꺼져 있습니다. '앱 켜기'를 먼저 누르세요.")

    def pending(self):
        return (self.info.get("queue_count") or 0) + (1 if self.info.get("current") else 0)

    def app_root(self):
        root = Path(str(self.cfg.get("app_root") or APP_ROOT)).expanduser()
        if not (root / "실행.bat").is_file():
            raise ValueError(f"로컬 스튜디오 폴더를 찾지 못했습니다. 덱 설정에서 폴더를 지정하세요.\n{root}")
        return root

    def open_output(self):
        folder = Path(self.backend.output_dir or self.app_root() / "출력 이미지")
        if not folder.is_dir():
            raise ValueError(f"출력 폴더가 없습니다.\n{folder}")
        os.startfile(str(folder))

    def launch(self):
        if self.connected:
            self.open_app()
            return
        if self.launching and time.monotonic() - self.launching < 90:
            self.toast("로컬 스튜디오를 켜는 중입니다. 준비되면 브라우저가 열립니다.")
            return
        root = self.app_root()
        os.startfile(str(root / "실행.bat"), cwd=str(root))
        self.launching = time.monotonic()
        self.toast("로컬 스튜디오를 켭니다. 준비되면 브라우저가 열립니다.")

    def open_app(self):
        self.need_connected()
        os.startfile(self.backend.base() + "/")

    def gallery(self):
        self.need_connected()
        os.startfile(self.backend.base() + "/?tab=gallery")

    def interrupt(self):
        self.need_connected()
        current = self.info.get("current")
        if not current:
            self.toast("지금 만드는 장이 없습니다.")
            return
        jid = current["id"]
        self.submit(lambda: self.backend.post("/api/cancel", {"id": jid}),
                    lambda r: self.toast((r or {}).get("message") or "이번 장을 취소했습니다. 다음 장으로 넘어갑니다."))

    def clear_queue(self):
        self.need_connected()
        count = self.pending()
        if not count:
            self.toast("취소할 작업이 없습니다.")
            return
        extra = "\n'끝나면 PC 끄기'도 같이 풉니다." if self.auto else ""
        if self.confirm(f"대기열 {count:,}개를 모두 취소할까요?\n지금 만드는 장도 멈춥니다. 되돌릴 수 없습니다.{extra}"):
            if self.auto:
                self.auto_off("전체 취소라 끝나면 PC 끄기를 풀었습니다.")
            def cancel_all():
                info = self.backend.poll()
                now = (info.get("queue_count") or 0) + (1 if info.get("current") else 0)
                if now > count + 5:
                    raise ValueError(f"확인하는 사이 대기열이 {now:,}개로 늘어서 취소하지 않았습니다. 다시 눌러 확인하세요.")
                return self.backend.post("/api/cancel_all")
            self.submit(cancel_all, lambda r: self.toast((r or {}).get("message") or "전체 취소했습니다."))

    def release(self):
        self.need_connected()
        if self.info.get("busy"):
            raise ValueError("생성 중에는 메모리를 비우지 않습니다.\n다음 장에서 모델을 다시 올려야 해서 오히려 느려집니다.")
        def free():
            if self.backend.poll()["busy"]:
                raise ValueError("그 사이 생성이 시작돼서 메모리를 비우지 않았습니다.")
            return self.backend.post("/api/free")
        self.submit(free, lambda r: self.toast((r or {}).get("message") or "모델을 GPU·RAM 에서 내렸습니다."))

    def show_queue(self):
        self.need_connected()
        self.queue_dialog(self.info)

    def queue_dialog(self, info):
        dialog = QDialog(self, windowTitle="로컬 스튜디오 대기열")
        layout = QVBoxLayout(dialog)
        current, batch = info.get("current"), info.get("batch") or {}
        count, head = info.get("queue_count") or 0, info.get("queue_head") or []
        lines = []
        if current:
            lines.append(f"지금 · {current.get('model') or '생성'} · {current.get('size') or ''} · {current.get('message') or ''}")
        lines.append(f"대기 {count:,}개" + (f" · 이번 묶음 {batch.get('done', 0):,} / {batch['total']:,} 완료"
                                          if batch.get("total") else ""))
        if info.get("busy") and batch.get("eta_sec") is not None:
            lines.append(("약 " if batch.get("estimated") else "") + "남은 시간 " + self.format_eta(batch["eta_sec"]))
        summary = QLabel("\n".join(lines))
        summary.setWordWrap(True)
        layout.addWidget(summary)
        items = QListWidget()
        for number, job in enumerate(head, 1):
            items.addItem(f"{number}. {job.get('model') or ''} · {job.get('size') or ''} · {job.get('prompt') or ''}"[:140])
        if count > len(head):
            items.addItem(f"… 외 {count - len(head):,}개 (전체는 앱에서)")
        if not count and not current:
            items.addItem("대기열이 비어 있습니다.")
        layout.addWidget(items, 1)
        row = QHBoxLayout()
        for label, fn in (("이번 장 취소", self.interrupt), ("전체 취소…", self.clear_queue), ("앱에서 보기", self.open_app)):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, f=fn: (dialog.accept(), self.safe(f)))
            row.addWidget(button)
        row.addStretch(1)
        close = QPushButton("닫기")
        close.setDefault(True)
        close.clicked.connect(dialog.reject)
        row.addWidget(close)
        layout.addLayout(row)
        dialog.resize(600, 360)
        self.exec_dialog(dialog)

    def recent(self):
        self.need_connected()
        self.submit(lambda: self.backend.history_images(40), self.recent_dialog)

    def recent_dialog(self, paths):
        if not paths:
            self.error("최근 생성 기록에 남은 이미지가 없습니다.")
            return
        root = Path(self.backend.output_dir or "")
        dialog = QDialog(self, windowTitle="최근 생성 이미지")
        layout = QVBoxLayout(dialog)
        items = QListWidget()
        for path in paths:
            try:
                items.addItem(str(path.relative_to(root)))
            except ValueError:
                items.addItem(path.name)
        image = QLabel(alignment=Qt.AlignmentFlag.AlignCenter)
        image.setFixedSize(560, 320)
        def preview(index):
            if index >= 0:
                from PySide6.QtCore import QSize
                from PySide6.QtGui import QImageReader
                reader = QImageReader(str(paths[index]))
                size = reader.size()
                if size.isValid():
                    reader.setScaledSize(size.scaled(QSize(560, 320), Qt.AspectRatioMode.KeepAspectRatio))
                frame = QPixmap.fromImage(reader.read())
                if frame.isNull():
                    image.setText("미리보기 없음")
                else:
                    image.setPixmap(frame)
        items.currentRowChanged.connect(preview)
        items.itemDoubleClicked.connect(lambda item: os.startfile(str(paths[items.row(item)])))
        layout.addWidget(image)
        layout.addWidget(items)
        row = QHBoxLayout()
        reveal = QPushButton("폴더에서 보기")
        reveal.setAutoDefault(False)
        reveal.clicked.connect(lambda: items.currentRow() >= 0 and subprocess.Popen(
            ["explorer", "/select,", str(paths[items.currentRow()])]))
        row.addWidget(reveal)
        row.addStretch(1)
        row.addWidget(QLabel("두 번 누르면 이미지를 엽니다"))
        layout.addLayout(row)
        items.setCurrentRow(0)
        self.exec_dialog(dialog)

    def show_result(self, result):
        text = json.dumps(result, indent=2, ensure_ascii=False) if result is not None else "요청 완료"
        box = QMessageBox(QMessageBox.Icon.Information, APP_NAME, text[:4000],
                          QMessageBox.StandardButton.Ok, self)
        self.exec_dialog(box)

    def curate_dialog(self):
        self.need_connected()
        if self.curate.get("running"):
            raise ValueError("자동 선별이 이미 돌고 있습니다.")
        if self.curate and not (self.curate.get("installed") and self.curate.get("tool_exists")):
            raise ValueError("자동 선별 도구가 설치되어 있지 않습니다. 앱의 선별 갤러리 → 자동 선별에서 먼저 설치하세요.")
        dialog = QDialog(self, windowTitle="자동 선별")
        form = QFormLayout(dialog)
        count = QSpinBox()
        count.setRange(1, 50)
        count.setValue(self.cfg["curate_count"])
        dry = QCheckBox("미리보기만 (★ 표시는 바꾸지 않음)")
        form.addRow("씬마다 ★", count)
        form.addRow(dry)
        note = "모든 씬을 태거로 훑어 ★를 붙입니다. 이미 ★가 있으면 모자란 만큼만 붙입니다.\n결과는 앱의 선별 갤러리 → 자동 선별 보고서에서 봅니다."
        if self.info.get("busy"):
            note += "\n지금 생성 중이라 선별이 느릴 수 있습니다."
        form.addRow(QLabel(note))
        if self.accept(dialog, form):
            self.cfg["curate_count"] = count.value()
            self.save_settings()
            body = {"count": count.value(), "dry_run": dry.isChecked(), "scene": ""}
            self.submit(lambda: self.backend.post("/api/auto_curate", body),
                        lambda _: (self.toast("자동 선별을 시작했습니다."), self.backend.refresh_side()))

    def toggle_llm(self):
        self.need_connected()
        state = self.llm.get("state")
        if state in ("ready", "starting"):
            self.submit(lambda: self.backend.post("/api/llm/run", {"action": "stop"}),
                        lambda _: self.after_llm("LLM 을 껐습니다. VRAM 을 생성에 돌려줍니다."))
            return
        model = self.llm.get("model") or {}
        if not model.get("id"):
            raise ValueError("켤 LLM 모델을 아직 모릅니다. 앱의 ☰ → LLM 도우미에서 한 번 켜 주세요.")
        if self.info.get("busy") and not self.confirm(
                "생성 중입니다. LLM 을 켜면 VRAM 을 나눠 써서 생성이 느려질 수 있습니다. 켤까요?"):
            return
        body = {"action": "start", "id": model["id"], "quant": model.get("quant", ""), "build": model.get("build")}
        self.submit(lambda: self.backend.post("/api/llm/run", body, timeout=(2, 90)),
                    lambda _: self.after_llm(f"{model.get('name') or 'LLM'} 을 켭니다."))

    def after_llm(self, text):
        self.backend.refresh_side()
        self.toast(text)

    def quit_app(self):
        self.need_connected()
        reasons = self.backend.busy_reasons()
        if reasons:
            raise ValueError(f"{'·'.join(reasons)} 이(가) 돌고 있어 앱을 끄지 않습니다.\n"
                             "앱을 끄면 남은 작업이 사라집니다. 끝나기를 기다리거나 멈춘 뒤에 다시 누르세요.")
        if not self.confirm("로컬 스튜디오 앱을 끌까요?\n엔진·LLM 도 같이 꺼집니다."):
            return
        def stop():
            now = self.backend.busy_reasons(fresh=True)
            if now:
                raise ValueError(f"그 사이 {'·'.join(now)} 이(가) 시작돼서 앱을 끄지 않았습니다.")
            return self.backend.post("/api/shutdown")
        self.submit(stop, lambda _: self.toast("로컬 스튜디오를 끕니다."))

    def fan(self):
        executable = self.cfg["fan"]
        if not executable or not Path(executable).is_file():
            chosen = self.pick_path("FanControl.exe 선택", pattern="실행 파일 (FanControl.exe)")
            if not chosen:
                return
            executable = self.cfg["fan"] = chosen
            self.save_settings()
        folder = Path(executable).parent / "Configurations"
        profiles = sorted(folder.glob("*.json"), key=lambda path: path.name.casefold())
        actions = ["FanControl 열기", "프리셋 파일 선택…"] + [f"프리셋 · {path.stem}" for path in profiles]
        dialog = self.input_dialog("팬 제어", "FanControl")
        dialog.setComboBoxItems(actions)
        if not self.exec_dialog(dialog):
            return
        selection = actions.index(dialog.textValue())
        if selection == 0:
            windows.launch(executable)
            return
        if selection == 1:
            path = self.pick_path("FanControl 프리셋", str(folder), "FanControl JSON (*.json)")
        else:
            path = profiles[selection - 2].name
        if path:
            windows.launch(executable, args=("-c", path))

    def refresh_mic(self):
        try:
            self.mic_muted = windows.microphone(self.cfg["mic_device"])
        except (OSError, ValueError, AttributeError):
            self.mic_muted = None

    def show_mic(self, tile):
        data = tile.data
        if not data or data["action"] != "mic":
            return
        if self.mic_muted is not None and data["label"] == "마이크 ON/OFF":
            tile.setText("마이크 OFF" if self.mic_muted else "마이크 ON")
        tile.setToolTip(self.cfg["mic_device"] or "Windows 기본 마이크")

    def toggle_mic(self):
        self.mic_muted = windows.microphone(self.cfg["mic_device"], toggle=True)
        for tile in self.tiles():
            self.show_mic(tile)
        self.apply_live()

    def volume(self):
        current = windows.audio()
        dialog = self.input_dialog("시스템 볼륨", "볼륨 (%)")
        dialog.setInputMode(QInputDialog.InputMode.IntInput)
        dialog.setIntRange(0, 100)
        dialog.setIntValue(current)
        if self.exec_dialog(dialog):
            windows.audio(dialog.intValue())

    # ------------------------------------------------------------ 끝나면 PC 끄기
    def auto_toggle(self):
        if self.auto:
            self.auto_off("끝나면 PC 끄기를 풀었습니다.")
            return
        steps = "대기열이 끝나면"
        if self.cfg["auto_curate"]:
            steps += f" 자동 선별(씬마다 ★{self.cfg['curate_count']}장)을 한 뒤"
        message = f"{steps} {self.cfg['countdown']}초 세고 PC 를 끌까요?\n그 사이 이 버튼을 다시 누르면 언제든 풀립니다."
        if not self.connected:
            message += "\n\n지금 로컬 스튜디오가 꺼져 있습니다. 앱이 켜지고 대기열이 빈 것을 확인한 뒤에만 끕니다."
        elif not self.info.get("busy"):
            message += "\n\n지금 대기열이 비어 있어 곧 세기 시작합니다."
        if self.confirm(message):
            self.auto = True
            self.cfg["_auto"] = True
            self.auto_gen += 1
            self.ending = False
            self.auto_phase = "wait"
            self.idle_since = self.deadline = self.curate_started = None
            self.toast("끝나면 PC 를 끕니다. 덱의 '끝나면 PC 끄기'로 풀 수 있습니다.")

    def auto_off(self, text=""):
        self.auto = False
        self.cfg["_auto"] = False
        self.auto_gen += 1
        self.ending = False
        self.auto_phase = ""
        self.idle_since = self.deadline = self.curate_started = None
        if text:
            self.toast(text)

    def run_auto(self, connected, info, curate):
        """끝나면 PC 끄기 상태를 한 칸 진행하고, 상태줄에 쓸 말을 돌려준다."""
        if not self.auto:
            return ""
        now = time.monotonic()
        idle = connected and not self.backend.busy_reasons()
        if not idle:
            if self.deadline is not None:
                self.deadline = None
                self.toast("새 작업이 있어 PC 끄기를 미뤘습니다. 끝나면 다시 셉니다.")
            self.idle_since = None
            if not connected:
                return "로컬 스튜디오 응답 없음 · 앱이 켜지고 대기열이 비면 PC 를 끕니다"
            if curate.get("running"):
                return "자동 선별 중 · 끝나면 PC 를 끕니다"
            if self.backend.busy_reasons() == ["LoRA 학습"]:
                return "LoRA 학습 중 · 끝나면 PC 를 끕니다"
            return ""
        if self.idle_since is None:
            self.idle_since = now
        if now - self.idle_since < 8:
            return "대기열이 빈 것 확인 중…"
        if self.cfg["auto_curate"] and self.auto_phase == "wait":
            self.auto_phase = "curate"
            self.curate_started = now
            body = {"count": self.cfg["curate_count"], "dry_run": False, "scene": ""}
            def kick():
                try:
                    self.backend.post("/api/auto_curate", body)
                    return ""
                except Exception as error:   # 선별을 못 해도 PC 끄기는 이어 간다
                    logging.exception("Auto curate before shutdown failed")
                    return str(error)
            self.submit(kick, self.curate_kicked)
            return "자동 선별 시작"
        if self.auto_phase == "curate" and self.curate_started and now - self.curate_started < 20:
            return "자동 선별 시작 중…"
        if self.deadline is None:
            self.deadline = now + self.cfg["countdown"]
            self.auto_phase = "count"
            if not self.isVisible() or self.isMinimized():
                self.showNormal()
                self.raise_()
            self.toast(f"작업이 끝났습니다. {self.cfg['countdown']}초 뒤 PC 를 끕니다. '끝나면 PC 끄기'를 누르면 취소")
        remaining = max(0, round(self.deadline - now))
        if now >= self.deadline and not self.ending:
            self.ending = True
            gen, deadline = self.auto_gen, self.deadline
            def done(ok):
                self.finish_shutdown(ok, gen, deadline)
            done.shutdown_gen = gen
            self.submit(self.verify_shutdown, done)
        return f"PC 종료까지 {remaining}초 · '끝나면 PC 끄기'를 누르면 취소"

    def curate_kicked(self, error):
        self.backend.refresh_side()
        if error:
            self.toast(f"자동 선별을 시작하지 못했습니다: {error[:120]} · PC 끄기는 그대로 진행합니다.")

    def verify_shutdown(self):
        return not self.backend.busy_reasons(fresh=True)

    def finish_shutdown(self, verified, gen=None, deadline=None):
        if gen != self.auto_gen:   # 그 사이 풀었다가 다시 건 경우: 옛 확인 결과는 버린다
            return
        self.ending = False
        if not self.auto or self.deadline is None or self.deadline != deadline:
            return
        if not verified:
            self.deadline = self.idle_since = None
            return
        self.auto_off()
        self.save_settings()
        windows.system("shutdown")

    def tick(self):
        for entry in self.jobs[:]:
            future, callback = entry
            if not future.done() or entry not in self.jobs:
                continue
            self.jobs.remove(entry)
            try:
                result = future.result()
                if callback:
                    callback(result)
            except Exception as error:
                logging.exception("Background action failed")
                if getattr(callback, "shutdown_gen", None) == self.auto_gen:
                    self.deadline = None   # 끄기 직전 확인 실패: 끄지 않고 다시 센다
                    self.ending = False
                self.error(self.explain(error))
        if self.poll is None:
            self.poll = self.poller.submit(self.backend.tick)
        elif self.poll.done():
            future, self.poll = self.poll, None
            try:
                self.update_display(*future.result())
            except Exception:
                logging.exception("Monitoring failed")

    @staticmethod
    def explain(error):
        if isinstance(error, (requests.exceptions.JSONDecodeError, json.JSONDecodeError)):
            return "로컬 스튜디오의 응답을 읽지 못했습니다. 덱 설정의 주소가 로컬 스튜디오인지 확인하세요."
        if isinstance(error, (requests.RequestException, ConnectionError, TimeoutError, http.client.HTTPException)):
            return "로컬 스튜디오에 연결하지 못했습니다. 앱이 켜져 있는지 확인하세요."
        return error

    def update_display(self, connected, info, sensors, llm, curate, notice=None):
        def metric(key, suffix=""):
            value = sensors.get(key)
            return "N/A" if value is None else f"{value:g}{suffix}"
        self.connected, self.info, self.llm, self.curate = connected, info, llm, curate
        if connected:
            self.launching = 0
        engine = info.get("engine") or {}
        current = info.get("current")
        count = info.get("queue_count") or 0
        batch = info.get("batch") or {}
        busy = bool(connected and info.get("busy"))
        if not connected:
            state_name, pill = "off", "●  꺼짐"
        elif engine.get("state") not in (None, "ready"):
            state_name, pill = "wait", "●  엔진 " + str(engine.get("detail") or "준비 중")[:12]
        elif busy:
            state_name, pill = "busy", "●  생성 중"
        else:
            state_name, pill = "on", "●  대기 중"
        if self.status.text() != pill:
            self.status.setText(pill)
        if self.status.property("state") != state_name:
            self.status.setProperty("state", state_name)
            refresh_style(self.status)
        temps = f"GPU {metric('gpu_temp', '°')}"
        if sensors.get("cpu_temp") is not None:
            temps = f"CPU {metric('cpu_temp', '°')}   " + temps
        if sensors.get("power") is not None:
            temps += f" · {sensors['power']:.0f}W"
        self.temperatures.setText(temps)
        hot = self.cfg["threshold"] and (sensors.get("gpu_temp") or 0) >= self.cfg["threshold"]
        if self.temperatures.property("hot") != bool(hot):
            self.temperatures.setProperty("hot", bool(hot))
            refresh_style(self.temperatures)
        self.temperatures.setToolTip(f"CPU {metric('cpu', '%')} · RAM {metric('ram_percent', '%')}\n"
                                     f"GPU 전력 {metric('power', ' W')} · GPU 팬 {metric('fan', '%')}")
        for tile in self.tiles():
            tile.update_launch_label(connected)
        if not connected:
            status = ("로컬 스튜디오 켜는 중…" if self.launching else "로컬 스튜디오 꺼짐 · '앱 켜기'로 켭니다")
        elif current:
            status = f"{current.get('model') or '생성'} · {current.get('size') or ''} · {current.get('message') or '생성 중'}"
        elif curate.get("running"):
            status = "자동 선별 중"
        else:
            status = "대기 중" + (f" · 올라간 모델 {info['loaded']}" if info.get("loaded") else "")
        total, done, failed = batch.get("total") or 0, batch.get("done") or 0, batch.get("failed") or 0
        fraction = 0
        if current:
            progress = current.get("progress") or {}
            if progress.get("max"):
                fraction = max(0, min(1, (progress.get("value") or 0) / progress["max"]))
        if connected and total:
            tail = f" · 실패 {failed:,}" if failed else ""
            self.count.setText(f"{done:,} / {total:,} ({done / total:.1%}) · 남음 {batch.get('remaining') or 0:,}{tail}")
            self.count.setToolTip("이번 묶음 기준(앱 대기열에 넣은 장수)")
            self.progress.setValue(round(1000 * min(1, (done + failed + (fraction if current else 0)) / total)))
        else:
            self.count.setText(f"대기 {count:,}" if connected else "N/A")
            self.count.setToolTip("")
            self.progress.setValue(round(1000 * fraction))
        speed = f"{batch['sec_per_image']:.1f}초/장" if batch.get("sec_per_image") else "N/A"
        self.iteration_rate.setText(f"{batch['per_min']:.1f}장/분" if batch.get("per_min") else "")
        eta = "N/A"
        if busy and batch.get("eta_sec") is not None:
            eta = self.format_eta(batch["eta_sec"])
        self.metrics["남은 시간"].setToolTip("아직 끝난 장이 없어 지금 장으로 어림한 값" if batch.get("estimated") else "")
        def memory(key):
            usage = sensors.get(key)
            return "N/A" if not usage else f"{usage[0] / 2**30:.1f} / {usage[1] / 2**30:.1f} GB"
        for label, value in zip(self.metrics.values(), (speed, eta, memory("ram"), memory("vram"), metric("gpu", "%"))):
            label.setText(value)
        if notice and self.cfg["notify"]:
            self.toast(notice)
        status = self.run_auto(connected, info, curate) or status
        self.activity.setText(status[:110])
        auto_label = ""
        if self.deadline is not None:
            auto_label = f"종료 {max(0, round(self.deadline - time.monotonic()))}초"
        elif self.auto:
            auto_label = "선별 후 종료" if self.auto_phase == "curate" else "예약됨"
        llm_state = llm.get("state")
        self.live = dict(connected=connected, pending=count if connected else 0, auto=auto_label,
                         generating=bool(connected and current), curating=bool(curate.get("running")),
                         llm="켜짐" if llm_state == "ready" else "켜는 중" if llm_state == "starting" else "")
        self.apply_live()
        alert = not connected or self.deadline is not None
        mode = "alert" if alert else "busy" if busy else "idle"
        if self.pulse.property("mode") != mode:
            self.pulse.setProperty("mode", mode)
            refresh_style(self.pulse)

    @staticmethod
    def format_eta(seconds):
        hours, remaining = divmod(max(0, round(seconds)), 3600)
        minutes, seconds = divmod(remaining, 60)
        return f"{hours:02}:{minutes:02}:{seconds:02}"

    def eventFilter(self, watched, event):
        if watched is self.header:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if not self.cfg["locked"]:
                    self.mousePressEvent(event)
                    self.header.grabMouse()
                    return True
            elif self.drag_offset is not None and event.type() == QEvent.Type.MouseMove:
                self.mouseMoveEvent(event)
                return True
            elif self.drag_offset is not None and event.type() == QEvent.Type.MouseButtonRelease:
                self.header.releaseMouse()
                self.mouseReleaseEvent(event)
                return True
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event):
        self.drag_offset = (event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                            if event.button() == Qt.MouseButton.LeftButton and not self.cfg["locked"] else None)

    def mouseMoveEvent(self, event):
        if getattr(self, "drag_offset", None) is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self.drag_offset)

    def mouseReleaseEvent(self, event):
        if getattr(self, "drag_offset", None) is not None:
            self.drag_offset = None
            self.save_settings()
            if self.chat.isVisible():
                self.chat.place()

    def hideEvent(self, event):
        super().hideEvent(event)
        if hasattr(self, "chat"):
            self.chat.hide()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange and self.isMinimized() and hasattr(self, "chat"):
            self.chat.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "chat") and self.chat.isVisible():
            self.chat.place()

    def closeEvent(self, event):
        self.save_settings()
        self.hide()
        event.ignore()

    def quit(self):
        self.deadline = None
        self.auto = False
        self.save_settings()
        self.timer.stop()
        self.backend.stop.set()
        self.backend.cpu_sensor.close()
        if self.hotkey_ok:
            windows.user32.UnregisterHotKey(self.hotkey_handle, 121)
        self.chat.shutdown()
        self.chat.hide()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.poller.shutdown(wait=False, cancel_futures=True)
        self.tray.hide()
        QApplication.quit()


STYLE = """
QWidget { color: #E8E8EF; font-size: @FONT@px; }
QFrame#deck {
    background: qlineargradient(x1:0, y1:0, x2:0.35, y2:1, stop:0 #17171C, stop:0.55 #121216, stop:1 #0E0E12);
    border: 1px solid rgba(255, 255, 255, 22); border-radius: 20px;
}
QFrame#deck[editing=true] { border: 1px solid rgba(169, 155, 255, 140); }

QLabel#brand { color: #A99BFF; font-weight: 700; letter-spacing: 0.5px; padding-right: 2px; }
QLabel#statusPill { padding: 2px 10px; border-radius: 10px; font-size: @SMALL@px; font-weight: 600; }
QLabel#statusPill[state="on"]   { color: #93DDBE; background: rgba(147, 221, 190, 26); }
QLabel#statusPill[state="off"]  { color: #F08C8C; background: rgba(240, 140, 140, 30); }
QLabel#statusPill[state="wait"] { color: #B2B2BE; background: rgba(255, 255, 255, 14); }
QLabel#statusPill[state="busy"] { color: #F0A3F2; background: rgba(240, 163, 242, 30); }
QLabel#editBadge { color: #121218; background: #A99BFF; padding: 2px 9px; border-radius: 10px;
    font-size: @SMALL@px; font-weight: 700; }
QLabel#chip { color: #C9C9D4; background: rgba(255, 255, 255, 10); padding: 2px 10px; border-radius: 10px;
    font-size: @SMALL@px; font-weight: 600; }
QLineEdit#askBox { padding: 3px 10px; border-radius: 10px; background: rgba(255, 255, 255, 8);
    border: 1px solid rgba(255, 255, 255, 26); font-size: @SMALL@px; }
QLineEdit#askBox:focus { border: 1px solid #A99BFF; background: #0F0F13; }
QLabel#chip[hot=true] { color: #F5A06E; background: rgba(244, 140, 100, 34); }

QToolButton { background: transparent; border: none; }
Tile {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #1C1C22, stop:1 #17171C);
    border: 1px solid rgba(255, 255, 255, 14); border-top-color: rgba(255, 255, 255, 26);
    border-radius: 14px; padding: 6px 4px 5px 4px; color: #E6E6EE; font-weight: 500;
}
Tile:hover {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #23222C, stop:1 #1D1C26);
    border: 1px solid rgba(169, 155, 255, 95);
}
Tile:pressed { background: #131317; border: 1px solid rgba(169, 155, 255, 150); padding-top: 8px; padding-bottom: 3px; }
Tile[role="danger"]:hover { border: 1px solid rgba(240, 140, 140, 130); }
Tile[role="danger"]:pressed { border: 1px solid rgba(240, 140, 140, 190); }
Tile[empty=true] { background: rgba(255, 255, 255, 4); border: 1px dashed rgba(255, 255, 255, 34); color: #8A8A98; }
Tile[empty=true]:hover { background: rgba(169, 155, 255, 14); border: 1px dashed rgba(169, 155, 255, 120); color: #A99BFF; }
Tile[editing=true] { border: 1px dashed rgba(169, 155, 255, 150); }
Tile[live=true] { border: 1px solid rgba(240, 163, 242, 170); color: #FFFFFF; font-weight: 700;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 rgba(169, 155, 255, 58), stop:1 rgba(240, 163, 242, 36)); }
Tile[dropTarget=true] { border: 2px dashed #F0A3F2; background: rgba(240, 163, 242, 34); }
Tile[dragging=true] { background: rgba(255, 255, 255, 4); border: 1px dashed rgba(255, 255, 255, 50); color: #6A6A78; }
Tile[badged=true] { padding-top: 19px; }
Tile[badged=true]:pressed { padding-top: 21px; padding-bottom: 3px; }
QLabel#tileBadge { padding: 1px 8px; border-radius: 7px; font-size: @SMALL@px; font-weight: 700; }
QLabel#tileBadge[tone="pink"]     { color: #121218; background: #F0A3F2; }
QLabel#tileBadge[tone="mint"]     { color: #121218; background: #8EDDB8; }
QLabel#tileBadge[tone="butter"]   { color: #121218; background: #EDD48A; }
QLabel#tileBadge[tone="lavender"] { color: #121218; background: #A99BFF; }
QLabel#tileBadge[tone="coral"]    { color: #121218; background: #F07A7A; }

QToolButton#small { color: #9C9CAA; padding: 0 5px; min-width: 20px; min-height: 20px; border-radius: 7px; }
QToolButton#small:hover { color: #F2F2F7; background: rgba(255, 255, 255, 16); }
QToolButton#small[kind="close"]:hover { color: #121218; background: #F08C8C; }
QToolButton#pageArrow { color: #9C9CAA; min-width: 38px; min-height: 24px; padding: 0 5px;
    border-radius: 9px; font-size: 22px; font-weight: 500; }
QToolButton#pageArrow:hover { color: #A99BFF; background: rgba(169, 155, 255, 22); }
QToolButton#dot { background: rgba(255, 255, 255, 40); border-radius: 3px; margin: 8px 6px; }
QToolButton#dot:hover { background: rgba(169, 155, 255, 130); }
QToolButton#dot[active=true] { background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #A99BFF, stop:1 #F0A3F2); }

QLabel#pulse { font-size: 9px; color: #6A6A78; }
QLabel#pulse[mode="busy"] { color: #A99BFF; }
QLabel#pulse[mode="alert"] { color: #F08C8C; }
QLabel#activity { color: #D2D2DC; }
QLabel#count { color: #AFAFBC; font-weight: 600; }
QProgressBar { background: rgba(255, 255, 255, 14); border: none; border-radius: 2px; }
QProgressBar::chunk { border-radius: 2px;
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #A99BFF, stop:1 #F0A3F2); }

QFrame#metricCard { background: rgba(255, 255, 255, 7); border: 1px solid rgba(255, 255, 255, 12); border-radius: 11px; }
QLabel#metricLabel { color: #8A8A98; font-size: @SMALL@px; font-weight: 600; }
QLabel#metricValue { color: #F2F2F7; font-size: @VALUE@px; font-weight: 700; }
QLabel#metricRate { color: #A99BFF; font-size: @SMALL@px; font-weight: 600; }
QSizeGrip { width: 12px; height: 12px; }

QToolTip { color: #E8E8EF; background: #1A1A20; border: 1px solid rgba(169, 155, 255, 90);
    border-radius: 6px; padding: 5px 8px; }
QMenu { background: #18181E; border: 1px solid rgba(255, 255, 255, 26); border-radius: 12px; padding: 6px; }
QMenu::item { padding: 6px 22px 6px 12px; border-radius: 7px; color: #DEDEE7; }
QMenu::item:selected { background: rgba(169, 155, 255, 38); color: #F3F0FF; }
QMenu::separator { height: 1px; background: rgba(255, 255, 255, 18); margin: 5px 8px; }

QDialog, QMessageBox, QFileDialog { background: #141418; }
QDialog QLabel { color: #D2D2DC; }
QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; border: none; }
QFileDialog QAbstractItemView { background: #0F0F13; alternate-background-color: #141418; }
QLineEdit, QComboBox, QSpinBox, QListWidget {
    background: #0F0F13; border: 1px solid rgba(255, 255, 255, 30); border-radius: 8px;
    padding: 5px 8px; selection-background-color: rgba(169, 155, 255, 110); selection-color: #121218;
}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QListWidget:focus { border: 1px solid #A99BFF; }
QComboBox::drop-down { border: none; width: 20px; }
QComboBox QAbstractItemView { background: #18181E; border: 1px solid rgba(255, 255, 255, 26);
    selection-background-color: rgba(169, 155, 255, 50); outline: none; }
QListWidget::item { padding: 5px 6px; border-radius: 6px; }
QListWidget::item:selected { background: rgba(169, 155, 255, 45); color: #F3F0FF; }
QCheckBox { spacing: 8px; }
QCheckBox::indicator { width: 16px; height: 16px; border-radius: 5px;
    border: 1px solid rgba(255, 255, 255, 60); background: #0F0F13; }
QCheckBox::indicator:checked { background: #A99BFF; border: 1px solid #A99BFF; }
QPushButton { background: rgba(255, 255, 255, 12); border: 1px solid rgba(255, 255, 255, 28);
    border-radius: 9px; padding: 6px 14px; color: #E8E8EF; }
QPushButton:hover { background: rgba(169, 155, 255, 30); border: 1px solid rgba(169, 155, 255, 110); }
QPushButton:pressed { background: rgba(169, 155, 255, 50); }
QPushButton:default { background: #A99BFF; color: #121218; border: 1px solid #A99BFF; font-weight: 700; }
QPushButton:default:hover { background: #BBB0FF; }
QPushButton:disabled { color: #6A6A78; background: rgba(255, 255, 255, 5); border-color: rgba(255, 255, 255, 12); }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: rgba(255, 255, 255, 40); border-radius: 3px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: rgba(169, 155, 255, 120); }
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page { height: 0; background: none; }
"""


def default_pages():
    def entries(group):
        return [dict(label=label, icon=image, action=action) for label, image, action in group]
    return [dict(name="로컬 스튜디오", slots=entries(BASE)),
            dict(name="시스템 제어", preset="system", slots=entries(SYSTEM)),
            dict(name="사용자 지정", preset="system", slots=[])]


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(DATA / "deck.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")],
    )
    sys.excepthook = lambda kind, error, trace: logging.error("Unhandled error", exc_info=(kind, error, trace))
    smoke = "--smoke" in sys.argv
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    font = QFont()
    font.setFamilies(["Pretendard", "Pretendard Variable", "Malgun Gothic"])
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)
    cfg = read(ROOT / "defaults.json")
    cfg.update(read(SETTINGS, {}))
    cfg["_auto"] = False
    if cfg.get("cpu_temp") and not smoke and not windows.shell32.IsUserAnAdmin():
        try:
            if windows.elevate():
                return 0
        except OSError as error:
            QMessageBox.warning(None, APP_NAME, f"{error}\nCPU 온도 없이 켭니다.")
    lock = QLockFile(str(DATA / "instance.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(None, APP_NAME, "덱이 이미 켜져 있습니다. 트레이 아이콘이나 Ctrl+Alt+L 로 여세요.")
        return 0
    if not cfg["pages"]:
        cfg["pages"] = default_pages()
    if smoke:
        cfg["hotkey"] = "Ctrl+Alt+F10"
        cfg["pages"] = default_pages()
    deck = Deck(cfg)
    if not smoke:
        deck.save_settings()
    else:
        def check():
            deck.go(0)
            QApplication.processEvents()
            report = {"connected": deck.backend.connected, "gpu": deck.backend.sensors.get("gpu_temp"),
                      "queue": deck.info.get("queue_count"), "slow": deck.backend.slow,
                      "status": deck.status.text(), "activity": deck.activity.text(), "count": deck.count.text(),
                      "labels": [tile.text() for tile in deck.tiles()], "hotkey": deck.hotkey_ok,
                      "size": deck.size().toTuple()}
            print(json.dumps(report, ensure_ascii=False), flush=True)
            if os.environ.get("LISDECK_SCREENSHOT"):
                deck.grab().save(os.environ["LISDECK_SCREENSHOT"])
            assert deck.grid.count() == 12
            fake = {"engine": {"state": "ready"}, "busy": True, "queue_count": 857, "loaded": "",
                    "current": {"id": "x", "model": "Anima", "size": "832×1248", "message": "샘플링 2/16",
                                "progress": {"value": 2, "max": 16}, "prompt": "1girl"},
                    "queue_head": [{"id": "y", "model": "Anima", "size": "832×1248", "prompt": "1girl, solo"}],
                    "batch": {"total": 1000, "done": 142, "failed": 0, "remaining": 858, "per_min": 6.33,
                              "sec_per_image": 9.5, "eta_sec": 8130, "estimated": False}}
            deck.timer.stop()
            deck.update_display(True, fake, deck.backend.sensors, {"state": "ready"}, {}, None)
            tiles = {tile.data["action"]: tile for tile in deck.tiles() if tile.data}
            assert "142 / 1,000" in deck.count.text(), deck.count.text()
            assert deck.metrics["생성 속도"].text() == "9.5초/장"
            assert deck.metrics["남은 시간"].text() == "02:15:30"
            assert deck.iteration_rate.text() == "6.3장/분"
            assert deck.status.property("state") == "busy"
            assert tiles["llm"].text() == "LLM 끄기"
            assert tiles["queue"].badge.text() == "대기 857"
            assert tiles["launch"].text() == "앱 열기"
            assert "샘플링 2/16" in deck.activity.text()
            if os.environ.get("LISDECK_SCREENSHOT"):
                deck.grab().save(os.environ["LISDECK_SCREENSHOT"].replace(".png", "_busy.png"))
            deck.update_display(False, {}, deck.backend.sensors, {}, {}, None)
            assert tiles["launch"].text() == "앱 켜기"
            assert tiles["llm"].text() == "LLM 켜기"
            assert deck.status.property("state") == "off"
            deck.switch(1)
            assert deck.grid.count() == 6
            deck.switch(-1)
            for opener in (lambda: deck.queue_dialog(fake), deck.settings):
                QTimer.singleShot(200, lambda: QApplication.activeModalWidget().reject())
                opener()
            print("SMOKE OK", flush=True)
            deck.quit()
        QTimer.singleShot(int(os.environ.get("LISDECK_SMOKE_WAIT", "4000")), check)
        QTimer.singleShot(30000, lambda: app.exit(1))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
